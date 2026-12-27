#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wiz_fade_plugin.py - fade the WiZ lights through a list of colours.

Default effect: blue (#0000ff) fading smoothly into magenta (#ff00ff) and
back again, six seconds each way. The colour is interpolated every tick
(100 ms by default) with a sine ease, so the lights drift rather than step,
and the ends of each pass are slow and gentle - a slow breath of colour.

Both stops and timing are configurable: give "colors" any list of hex
values and it fades between them in order.

Commands
--------
start          begin fading (args: devices, colors, duration_s, tick_ms,
               brightness, spread_s, mode, order, dry_run)
stop           stop and leave the lights on the colour they reached
status         running state, current colour, progress, duration, uptime
step           send one frame (args.u = 0..1 to render a specific point)
set_duration   seconds for one pass, blue to magenta, live while running

Modes
-----
pingpong  (default) forward then back again, no jump
loop      forward only, restarting at the first colour

spread_s staggers the bulbs: 0 fades them all together, 0.5 gives each the
next bulb's colour half a second behind the last, so the fade travels.

Config lives in plugins/plugin_config.json under "WizFadePlugin":

  "WizFadePlugin": {
    "enabled": true,
    "config": {
      "devices": ["all"],
      "order": ["041a", "7cca", "d052", "e08d", "a61e"],
      "colors": ["#0000ff", "#ff00ff"],
      "duration_s": 6.0,
      "tick_ms": 100,
      "brightness": 100,
      "spread_s": 0.0,
      "mode": "pingpong"
    }
  }

Driven through WiZ's local UDP setPilot, same as WizPlugin, so no cloud
account or extra package is needed.
"""

from __future__ import annotations

import json
import math
import socket
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - standalone import fallback
    SepianPlugin = object

try:  # package import (plugin manager) first, plain import second
    from .wiz_plugin import WizPlugin, NAMED_COLORS, _norm_name
except Exception:  # pragma: no cover
    try:
        from wiz_plugin import WizPlugin, NAMED_COLORS, _norm_name
    except Exception:
        WizPlugin = object
        NAMED_COLORS = {}
        _norm_name = lambda value: str(value or "").strip().lower()

try:  # shared music beat listener (parec + onset detection)
    from .wiz_beat_listener import BeatListener
except Exception:  # pragma: no cover
    try:
        from wiz_beat_listener import BeatListener
    except Exception:
        BeatListener = None

# blue into magenta, the fade this plugin was written for
DEFAULT_COLORS: List[Tuple[str, Tuple[int, int, int]]] = [
    ("blue", (0, 0, 255)),
    ("magenta", (255, 0, 255)),
]
DEFAULT_DURATION_S = 6.0
DEFAULT_TICK_MS = 100


class WizFadePlugin(SepianPlugin if SepianPlugin is not object else object):
    """Fade the WiZ bulbs from blue into magenta and back."""

    def __init__(self) -> None:
        if SepianPlugin is not object:
            super().__init__()
        self.name = "WizFadePlugin"
        self._app = None
        self._wiz = None
        self.config: Dict[str, Any] = {}
        self.on_config_update()

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._targets: List[dict] = []
        self._palette: List[Tuple[str, Tuple[int, int, int]]] = list(DEFAULT_COLORS)
        self._duration = DEFAULT_DURATION_S
        self._tick_ms = DEFAULT_TICK_MS
        self._brightness = 100
        self._spread_s = 0.0
        self._mode = "pingpong"
        self._dry_run = False
        self._frames = 0
        self._started_at = 0.0
        self._progress = 0.0
        self._current: Dict[str, Tuple[int, int, int]] = {}
        self._last_error = ""
        self._listener = None
        self._beat_mode = False
        self._beat_offset = 0.0
        self._beat_step = 0.08
        self._beats = 0
        if SepianPlugin is object:
            self.enabled = True

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return ("Fades the WiZ lights smoothly from blue into magenta and "
                "back again, a slow drift rather than a jump.")

    def get_commands(self) -> List[str]:
        return ["start", "stop", "status", "step", "set_duration"]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "devices": ["all"],
            "order": [],
            "colors": ["#%02x%02x%02x" % rgb for _name, rgb in DEFAULT_COLORS],
            "duration_s": DEFAULT_DURATION_S,
            "tick_ms": DEFAULT_TICK_MS,
            "brightness": 100,
            "spread_s": 0.0,
            "mode": "pingpong",
            "beat": False,
            "beat_step": 0.08,
            "dry_run": False,
        }

    def on_config_update(self) -> None:
        merged = self.get_default_config()
        if isinstance(self.config, dict):
            merged.update(self.config)
        self.config = merged

        raw = merged.get("colors") or self.get_default_config()["colors"]
        if isinstance(raw, str):
            raw = [raw]
        palette: List[Tuple[str, Tuple[int, int, int]]] = []
        for position, entry in enumerate(raw):
            rgb = self._rgb(entry)
            if rgb is None:
                continue
            name = str(entry).strip()
            if name.startswith("#") or "," in name:
                name = (DEFAULT_COLORS[position][0]
                        if position < len(DEFAULT_COLORS) else f"stop {position + 1}")
            palette.append((name, rgb))
        self._palette = palette if len(palette) >= 2 else list(DEFAULT_COLORS)

        self._duration = self._float(merged.get("duration_s"),
                                     DEFAULT_DURATION_S, 0.5, 3600.0)
        self._tick_ms = self._int(merged.get("tick_ms"), DEFAULT_TICK_MS, 50, 5000)
        self._brightness = self._int(merged.get("brightness"), 100, 10, 100)
        self._spread_s = self._float(merged.get("spread_s"), 0.0, 0.0, 600.0)
        self._beat = bool(merged.get("beat", False))
        self._beat_step = self._float(merged.get("beat_step"), 0.08, 0.0, 0.5)
        self._mode = ("loop" if str(merged.get("mode") or "pingpong").strip().lower()
                      in ("loop", "cycle", "wrap", "forward") else "pingpong")
        self._dry_run = bool(merged.get("dry_run", False))

    def set_app(self, app) -> None:
        self._app = app

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        args = args if isinstance(args, dict) else {}
        handler = {
            "start": self._cmd_start,
            "stop": self._cmd_stop,
            "status": self._cmd_status,
            "step": self._cmd_step,
            "set_duration": self._cmd_set_duration,
        }.get(cmd)
        if handler is None:
            return {
                "ok": False,
                "error": (f"Unknown WizFadePlugin command {command!r}. "
                          f"Available: {', '.join(self.get_commands())}"),
            }
        try:
            return handler(args)
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _cmd_start(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if self._running:
            return {"ok": True, "already_running": True, "status": self._snapshot()}

        targets, error = self._resolve_targets(args)
        if error:
            return {"ok": False, "error": error}

        self._targets = targets
        self._duration = self._float(args.get("duration_s", args.get("duration")),
                                     self._duration, 0.5, 3600.0)
        self._tick_ms = self._int(args.get("tick_ms"), self._tick_ms, 50, 5000)
        self._brightness = self._int(args.get("brightness"),
                                     self._brightness, 10, 100)
        self._spread_s = self._float(args.get("spread_s"),
                                     self._spread_s, 0.0, 600.0)
        if args.get("mode"):
            self._mode = ("loop" if str(args.get("mode")).strip().lower()
                          in ("loop", "cycle", "wrap", "forward") else "pingpong")
        if args.get("colors"):
            temporary = dict(self.config, colors=args["colors"])
            previous, self.config = self.config, temporary
            self.on_config_update()
            self.config = previous
        if "beat_step" in args:
            self._beat_step = self._float(args.get("beat_step"),
                                          self._beat_step, 0.0, 0.5)
        self._dry_run = bool(args.get("dry_run", self._dry_run))
        if "beat" in args:
            self._beat = bool(args.get("beat"))
        self._beat_mode = self._beat
        self._beat_offset = 0.0
        self._beats = 0
        self._listener = None
        if self._beat_mode:
            if BeatListener is None:
                return {"ok": False, "error": "The beat listener module is unavailable."}
            listener = BeatListener(
                self._on_beat,
                source=args.get("audio_source", "monitor"),
                sensitivity=self._float(args.get("sensitivity"), 1.8, 1.05, 20.0),
                min_gap_ms=self._int(args.get("min_gap_ms"), 220, 60, 2000))
            error = listener.start()
            if error:
                return {"ok": False, "error": error}
            self._listener = listener
        self._current = {}
        self._progress = 0.0
        self._frames = 0
        self._last_error = ""
        self._started_at = time.time()
        self._stop.clear()
        self._running = True
        self._quiet_other_colour_plugins()
        self._thread = threading.Thread(
            target=self._loop, name="wiz-fade", daemon=True)
        self._thread.start()
        self.notify_status("Blue to magenta fade on")
        print(f"[Fade] started on {len(self._targets)} light(s), "
              f"{' <-> '.join(name for name, _rgb in self._palette)}, "
              f"{self._duration:g}s each way, tick={self._tick_ms}ms, "
              f"brightness<={self._brightness}, mode={self._mode}", flush=True)
        return {"ok": True, "status": self._snapshot()}

    def _cmd_stop(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self._running:
            return {"ok": True, "already_stopped": True, "status": self._snapshot()}
        self._stop.set()
        self._running = False
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3)
        self._thread = None
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.stop()
        self._beat_mode = False
        self.notify_status("Fade off")
        print(f"[Fade] stopped after {self._frames} frame(s)", flush=True)
        return {"ok": True, "status": self._snapshot()}

    def _cmd_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, **self._snapshot()}

    def _cmd_step(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if args.get("devices") or args.get("device") or not self._targets:
            targets, error = self._resolve_targets(args)
            if error:
                return {"ok": False, "error": error}
            self._targets = targets
            self._current = {}
        if args.get("dry_run") is not None:
            self._dry_run = bool(args.get("dry_run"))
        explicit = args.get("u")
        if explicit is not None:
            u = self._float(explicit, 0.0, 0.0, 1.0)
            lights = self._render(u)
            frame = {"ok": True, "u": round(u, 3), "lights": lights,
                     "dry_run": self._dry_run,
                     "sent": 0 if self._dry_run else len(self._targets)}
            return frame
        frame = self._frame()
        frame.update({"ok": True, "dry_run": self._dry_run,
                      "sent": 0 if self._dry_run else len(self._targets)})
        return frame

    def _cmd_set_duration(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = args.get("duration_s", args.get("duration", args.get("seconds")))
        if raw is None:
            return {"ok": False, "error": "duration_s (seconds per pass) is required"}
        try:
            seconds = float(str(raw).strip().rstrip("s"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "duration_s must be a number of seconds"}
        if not 0.5 <= seconds <= 3600.0:
            return {"ok": False, "error": "duration_s must be between 0.5 and 3600"}
        self._duration = seconds
        self.config["duration_s"] = seconds
        return {"ok": True, "duration_s": seconds, "running": self._running}

    # ------------------------------------------------------------------
    # Fade loop
    # ------------------------------------------------------------------

    def _loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        try:
            while not self._stop.is_set():
                self._frame(sock=sock)
                if self._stop.wait(self._tick_ms / 1000.0):
                    break
        except Exception as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            print(f"[Fade] {self._last_error}", flush=True)
        finally:
            sock.close()
            self._running = False

    def _frame(self, sock: Optional[socket.socket] = None) -> Dict[str, Any]:
        """Work out where the fade is now and send that colour."""
        if not self._targets:
            return {"ok": False, "error": "No lights are selected"}
        elapsed = time.time() - self._started_at + self._beat_offset
        lights = []
        for index, device in enumerate(self._targets):
            offset = index * self._spread_s
            u = self._position(elapsed + offset)
            name, rgb = self._colour_at(u)
            self._send(rgb, [device], sock=sock)
            self._current[device["ip"]] = rgb
            self._progress = u
            lights.append({"name": device.get("name"), "ip": device.get("ip"),
                           "colour": name, "rgb": list(rgb),
                           "u": round(u, 3)})
        self._frames += 1
        if self._frames % 60 == 0:
            print(f"[Fade] {lights[0]['colour']} rgb{tuple(lights[0]['rgb'])} "
                  f"u={lights[0]['u']:.2f} frame {self._frames}", flush=True)
        return {"frames": self._frames, "progress": round(self._progress, 3),
                "lights": lights, "tick_ms": self._tick_ms}

    def _on_beat(self) -> None:
        """One beat of the music: nudge the fade on, so tempo drives it."""
        if not self._running:
            return
        self._beat_offset += self._beat_step * self._duration
        self._beats += 1

    def _render(self, u: float) -> List[Dict[str, Any]]:
        """Colour every bulb at one specific point of the fade."""
        name, rgb = self._colour_at(u)
        lights = []
        for device in self._targets:
            self._send(rgb, [device])
            self._current[device["ip"]] = rgb
            lights.append({"name": device.get("name"), "ip": device.get("ip"),
                           "colour": name, "rgb": list(rgb), "u": round(u, 3)})
        return lights

    def _position(self, moment: float) -> float:
        """0 at the first colour, 1 at the last, eased at both ends."""
        cycle = 2.0 if self._mode == "pingpong" else 1.0
        phase = (moment / self._duration) % cycle
        u = phase if phase <= 1.0 else 2.0 - phase
        u = max(0.0, min(1.0, u))
        # sine ease: slow at both stops, quickest at the midpoint, so the
        # fade breathes instead of starting and stopping abruptly
        return 0.5 - 0.5 * math.cos(math.pi * u)

    def _colour_at(self, u: float) -> Tuple[str, Tuple[int, int, int]]:
        palette = self._palette
        if len(palette) == 1:
            return palette[0]
        span = len(palette) - 1
        position = max(0.0, min(1.0, u)) * span
        index = min(span - 1, int(position))
        frac = position - index
        first_name, first = palette[index]
        last_name, last = palette[index + 1]
        rgb = tuple(int(round(first[channel] + (last[channel] - first[channel]) * frac))
                    for channel in range(3))
        if frac < 0.5:
            name = first_name
        else:
            name = last_name
        return str(name), rgb  # type: ignore[return-value]

    def _send(self, rgb: Tuple[int, int, int],
              devices: Optional[List[dict]] = None,
              sock: Optional[socket.socket] = None) -> None:
        targets = devices if devices is not None else self._targets
        if not targets or self._dry_run:
            return
        # A house-helper Wiz facade carries send_packets(); local bulbs keep
        # using the direct UDP socket below.
        transport = getattr(self._wiz, "send_packets", None)
        if callable(transport):
            packets = []
            for device in targets:
                packets.append((device["ip"], json.dumps({
                    "method": "setPilot",
                    "params": {"state": True, "r": rgb[0], "g": rgb[1],
                               "b": rgb[2], "dimming": self._brightness},
                }).encode("utf-8")))
            try:
                transport(packets)
            except Exception as exc:
                self._last_error = f"send to helper: {exc}"
            return
        owns_socket = sock is None
        if sock is None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setblocking(False)
        try:
            for device in targets:
                packet = json.dumps({
                    "method": "setPilot",
                    "params": {"state": True, "r": rgb[0], "g": rgb[1],
                               "b": rgb[2], "dimming": self._brightness},
                }).encode("utf-8")
                try:
                    port = (getattr(self._wiz, "port", 38899)
                            if self._wiz else 38899)
                    sock.sendto(packet, (device["ip"], port))
                except OSError as exc:
                    self._last_error = f"send to {device.get('ip')}: {exc}"
        finally:
            if owns_socket:
                sock.close()

    def _quiet_other_colour_plugins(self) -> None:
        """Stop the rainbow or fire if either is running, so they don't fight."""
        manager = getattr(self._app, "plugin_manager", None)
        if manager is None:
            return
        for name in ("WizRainbowPlugin", "WizFirePlugin", "HomoBeatLightsPlugin"):
            plugin = manager.get_plugin(name) if hasattr(manager, "get_plugin") else None
            if plugin is None:
                continue
            try:
                status = plugin.execute("status", {})
                if isinstance(status, dict) and status.get("running"):
                    plugin.execute("stop", {})
                    print(f"[Fade] stopped {name} so the fade has the lights",
                          flush=True)
            except Exception as exc:
                print(f"[Fade] could not stop {name}: {exc}", flush=True)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _wiz_plugin(self):
        if self._wiz is not None:
            return self._wiz
        manager = getattr(self._app, "plugin_manager", None)
        shared = manager.get_plugin("WizPlugin") if manager is not None else None
        if shared is not None:
            self._wiz = shared
            return self._wiz
        if WizPlugin is object:
            return None
        self._wiz = WizPlugin()
        return self._wiz

    def _resolve_targets(self, args: Dict[str, Any]) -> Tuple[List[dict], Optional[str]]:
        wiz = self._wiz_plugin()
        if wiz is None:
            return [], "WizPlugin backend is not available."

        raw = args.get("devices", args.get("device"))
        if raw is None:
            raw = self.config.get("devices") or ["all"]
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, (list, tuple)) or not raw:
            raw = ["all"]

        targets: List[dict] = []
        errors: List[str] = []
        for entry in raw:
            resolved, error = wiz._resolve_targets({"device": str(entry)})
            if error:
                errors.append(error)
                continue
            for device in resolved:
                if device.get("type") == "plug":
                    continue
                if all(device.get("ip") != known.get("ip") for known in targets):
                    targets.append(device)

        if not targets:
            detail = " ".join(errors) if errors else "No WiZ lights were resolved."
            return [], (
                f"{detail} Configure the bulbs under WizPlugin in "
                "plugins/plugin_config.json or run WizPlugin.discover first.")
        return self._apply_order(targets, args.get("order")), None

    def _apply_order(self, targets: List[dict], order: Any = None) -> List[dict]:
        keys = self.config.get("order") if order is None else order
        if isinstance(keys, str):
            keys = keys.replace(",", " ").split()
        if not isinstance(keys, (list, tuple)):
            return targets
        keys = [str(key).strip().lower() for key in keys if str(key).strip()]
        if not keys:
            return targets

        def rank(device: dict) -> int:
            ip = str(device.get("ip") or "").lower()
            name = str(device.get("name") or "").lower()
            for position, key in enumerate(keys):
                if key == ip or key in name:
                    return position
            return len(keys)

        return sorted(targets, key=rank)

    def _snapshot(self) -> Dict[str, Any]:
        lights = []
        for device in self._targets:
            rgb = self._current.get(device["ip"])
            lights.append({
                "name": device.get("name"),
                "ip": device.get("ip"),
                "rgb": list(rgb) if rgb else None,
            })
        return {
            "running": self._running,
            "frames": self._frames,
            "progress": round(self._progress, 3),
            "duration_s": self._duration,
            "tick_ms": self._tick_ms,
            "brightness": self._brightness,
            "spread_s": self._spread_s,
            "mode": self._mode,
            "colours": [name for name, _rgb in self._palette],
            "lights": lights,
            "devices": [t.get("name") for t in self._targets],
            "beat": self._beat_mode,
            "beat_step": self._beat_step,
            "beats": self._listener.beats if self._listener else self._beats,
            "bpm": self._listener.bpm if self._listener else 0,
            "audio_source": self._listener.source if self._listener else None,
            "dry_run": self._dry_run,
            "uptime_s": round(time.time() - self._started_at, 1) if self._started_at else 0,
            "last_error": self._last_error,
        }

    @staticmethod
    def _rgb(value: Any) -> Optional[Tuple[int, int, int]]:
        if isinstance(value, (list, tuple)) and len(value) >= 3:
            try:
                return tuple(max(0, min(255, int(v))) for v in value[:3])
            except (TypeError, ValueError):
                return None
        if isinstance(value, dict):
            try:
                return (max(0, min(255, int(value.get("r", 0)))),
                        max(0, min(255, int(value.get("g", 0)))),
                        max(0, min(255, int(value.get("b", 0)))))
            except (TypeError, ValueError):
                return None
        text = str(value or "").strip()
        if not text:
            return None
        named = NAMED_COLORS.get(_norm_name(text)) if NAMED_COLORS else None
        if named:
            return tuple(named)
        hex_text = text.lstrip("#")
        if len(hex_text) == 3 and all(ch in "0123456789abcdefABCDEF" for ch in hex_text):
            hex_text = "".join(ch * 2 for ch in hex_text)
        if len(hex_text) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in hex_text):
            return tuple(int(hex_text[i:i + 2], 16) for i in (0, 2, 4))
        if "," in text:
            try:
                parts = [int(part.strip()) for part in text.split(",")]
                if len(parts) >= 3:
                    return tuple(max(0, min(255, part)) for part in parts[:3])
            except ValueError:
                return None
        return None

    @staticmethod
    def _float(value, default, low, high) -> float:
        try:
            return max(low, min(high, float(value)))
        except (TypeError, ValueError):
            return float(default)

    @staticmethod
    def _int(value, default, low, high) -> int:
        try:
            return max(low, min(high, int(value)))
        except (TypeError, ValueError):
            return int(default)


if __name__ == "__main__":  # smoke test
    plugin = WizFadePlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    print(plugin.get_default_config())
    print(plugin.execute("status", {}))
