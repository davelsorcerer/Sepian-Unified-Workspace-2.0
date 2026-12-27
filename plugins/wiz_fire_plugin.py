#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wiz_fire_plugin.py - a flickering fire on the WiZ lights.

Every tick (150 ms by default) each bulb is given its own random ember
colour - deep red through red, orange and amber - plus a random brightness,
so the lights flicker independently like coals and flame. A slow per-bulb
"heat" drift makes bulbs glow up and gutter down over a few seconds instead
of chattering evenly, and every so often one drops to a dim ember.

Commands
--------
start          begin flickering (args: devices, tick_ms, brightness,
               colors, order, depth, dry_run)
stop           stop and leave the lights as they are
status         running state, each bulb's current colour, tick, uptime
step           send exactly one flicker frame (works while stopped)
set_speed      tick_ms between frames, live while running
set_brightness brightness ceiling 10-100, live while running

Config lives in plugins/plugin_config.json under "WizFirePlugin":

  "WizFirePlugin": {
    "enabled": true,
    "config": {
      "devices": ["all"],
      "order": ["041a", "7cca", "d052", "e08d", "a61e"],
      "tick_ms": 150,
      "brightness": 100,
      "depth": 0.35,
      "colors": ["#b30000", "#e01b00", "#ff3c00", "#ff6a00", "#ff9500"]
    }
  }

Driven through WiZ's local UDP setPilot, same as WizPlugin, so no cloud
account or extra package is needed.
"""

from __future__ import annotations

import json
import random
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

# Embers at the bottom, flame at the top: deep red -> red -> orange -> amber.
FIRE: List[Tuple[str, Tuple[int, int, int]]] = [
    ("deep red", (179, 0, 0)),
    ("red", (224, 27, 0)),
    ("red orange", (255, 60, 0)),
    ("orange", (255, 106, 0)),
    ("amber", (255, 149, 0)),
]

FIRE_HEX = ["#%02x%02x%02x" % rgb for _name, rgb in FIRE]
DEFAULT_TICK_MS = 150


class WizFirePlugin(SepianPlugin if SepianPlugin is not object else object):
    """Flicker the WiZ bulbs like a fire, red and orange."""

    def __init__(self) -> None:
        if SepianPlugin is not object:
            super().__init__()
        self.name = "WizFirePlugin"
        self._app = None
        self._wiz = None
        self.config: Dict[str, Any] = {}
        self.on_config_update()

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._palette: List[Tuple[str, Tuple[int, int, int]]] = list(FIRE)
        self._targets: List[dict] = []
        self._heat: Dict[str, float] = {}     # bulb ip -> 0..1 brightness bias
        self._current: Dict[str, Tuple[str, Tuple[int, int, int], int]] = {}
        self._tick_ms = DEFAULT_TICK_MS
        self._depth = 0.35
        self._brightness = 100
        self._dry_run = False
        self._frames = 0
        self._started_at = 0.0
        self._last_error = ""
        self._listener = None
        self._beat_mode = False
        self._flare_boost = 0.0
        self._random = random.Random()
        if SepianPlugin is object:
            self.enabled = True

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return ("Flickers the WiZ lights like a fire: each bulb picks its own "
                "red, red-orange and amber shades with a guttering "
                "brightness several times a second.")

    def get_commands(self) -> List[str]:
        return ["start", "stop", "status", "step", "set_speed",
                "set_brightness"]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "devices": ["all"],
            "order": [],
            "tick_ms": DEFAULT_TICK_MS,
            "brightness": 100,
            "depth": 0.35,
            "beat": False,
            "colors": list(FIRE_HEX),
            "dry_run": False,
        }

    def on_config_update(self) -> None:
        merged = self.get_default_config()
        if isinstance(self.config, dict):
            merged.update(self.config)
        self.config = merged

        raw = merged.get("colors") or FIRE_HEX
        if isinstance(raw, str):
            raw = [raw]
        palette: List[Tuple[str, Tuple[int, int, int]]] = []
        for position, entry in enumerate(raw):
            rgb = self._rgb(entry)
            if rgb is None:
                continue
            name = str(entry).strip()
            if name.startswith("#") or "," in name:
                name = (FIRE[position][0] if position < len(FIRE)
                        else f"ember {position + 1}")
            palette.append((name, rgb))
        self._palette = palette or list(FIRE)

        self._tick_ms = self._int(merged.get("tick_ms"), DEFAULT_TICK_MS, 50, 5000)
        self._depth = self._float(merged.get("depth"), 0.35, 0.0, 0.9)
        self._beat = bool(merged.get("beat", False))
        self._brightness = self._int(merged.get("brightness"), 100, 10, 100)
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
            "set_speed": self._cmd_set_speed,
            "set_brightness": self._cmd_set_brightness,
        }.get(cmd)
        if handler is None:
            return {
                "ok": False,
                "error": (f"Unknown WizFirePlugin command {command!r}. "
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
        self._tick_ms = self._int(args.get("tick_ms", args.get("speed_ms")),
                                  self._tick_ms, 50, 5000)
        self._brightness = self._int(args.get("brightness"),
                                     self._brightness, 10, 100)
        self._depth = self._float(args.get("depth"), self._depth, 0.0, 0.9)
        self._dry_run = bool(args.get("dry_run", self._dry_run))
        if "beat" in args:
            self._beat = bool(args.get("beat"))
        self._beat_mode = self._beat
        self._flare_boost = 0.0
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
        self._heat = {device["ip"]: self._random.uniform(0.55, 0.9)
                      for device in self._targets}
        self._current = {}
        self._frames = 0
        self._last_error = ""
        self._started_at = time.time()
        self._stop.clear()
        self._running = True
        self._quiet_other_colour_plugins()
        self._thread = threading.Thread(
            target=self._loop, name="wiz-fire", daemon=True)
        self._thread.start()
        self.notify_status("Fire lights on")
        print(f"[Fire] started on {len(self._targets)} light(s), "
              f"tick={self._tick_ms}ms, brightness<={self._brightness}, "
              f"depth={self._depth:g}", flush=True)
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
        self.notify_status("Fire lights off")
        print(f"[Fire] stopped after {self._frames} frame(s)", flush=True)
        return {"ok": True, "status": self._snapshot()}

    def _cmd_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, **self._snapshot()}

    def _cmd_step(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if args.get("devices") or args.get("device") or not self._targets:
            targets, error = self._resolve_targets(args)
            if error:
                return {"ok": False, "error": error}
            self._targets = targets
            self._heat = {device["ip"]: self._random.uniform(0.55, 0.9)
                          for device in self._targets}
            self._current = {}
        if args.get("dry_run") is not None:
            self._dry_run = bool(args.get("dry_run"))
        frame = self._frame()
        frame.update({"ok": True, "dry_run": self._dry_run,
                      "sent": 0 if self._dry_run else len(self._targets)})
        return frame

    def _cmd_set_speed(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = args.get("tick_ms", args.get("speed_ms", args.get("speed")))
        if raw is None:
            return {"ok": False, "error": "tick_ms is required"}
        try:
            tick = int(float(str(raw).strip().rstrip("ms")))
        except (TypeError, ValueError):
            return {"ok": False, "error": "tick_ms must be a number of milliseconds"}
        if not 50 <= tick <= 5000:
            return {"ok": False, "error": "tick_ms must be between 50 and 5000"}
        self._tick_ms = tick
        self.config["tick_ms"] = tick
        return {"ok": True, "tick_ms": tick, "running": self._running}

    def _cmd_set_brightness(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = args.get("brightness")
        if raw is None:
            return {"ok": False, "error": "brightness (10-100) is required"}
        value = self._int(raw, -1, 10, 100)
        if value < 0 or value > 100 or str(raw).strip() == "":
            return {"ok": False, "error": "brightness must be between 10 and 100"}
        self._brightness = value
        self.config["brightness"] = value
        return {"ok": True, "brightness": value, "running": self._running}

    # ------------------------------------------------------------------
    # Flicker loop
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
            print(f"[Fire] {self._last_error}", flush=True)
        finally:
            sock.close()
            self._running = False

    def _frame(self, sock: Optional[socket.socket] = None) -> Dict[str, Any]:
        """Choose and send one set of ember colours, one per bulb."""
        if not self._targets:
            return {"ok": False, "error": "No lights are selected"}
        palette = self._palette
        # A beat flares the fire: the boost raises every bulb's heat for a
        # frame or two, then decays back into the normal flicker.
        boost = self._flare_boost
        if boost > 0.0:
            self._flare_boost = max(0.0, boost - 0.16)
        lights = []
        for device in self._targets:
            ip = device["ip"]
            heat = self._heat.get(ip, 0.7)
            # Heat wanders so a bulb glows up and gutters down over a couple
            # of seconds rather than hopping evenly, and is pulled gently
            # back towards the middle so it never sits dark for long.
            heat += (0.72 - heat) * 0.12
            heat += self._random.uniform(-0.25, 0.25) * self._depth
            if self._random.random() < 0.05:
                heat -= self._random.uniform(0.3, 0.55)   # a sudden dip
            heat = max(0.3, min(1.0, heat + boost))
            self._heat[ip] = heat

            # Hotter bulbs sit further up the ember palette.
            span = len(palette) - 1
            position = int(round(min(1.0, heat) * span))
            position = max(0, min(span, position + self._random.choice((-1, 0, 0, 1))))
            name, rgb = palette[position]
            dimming = int(max(25, min(self._brightness,
                                       heat * self._brightness + boost * 25)))
            self._send(rgb, dimming, [device], sock=sock)
            self._current[ip] = (name, rgb, dimming)
            lights.append({"name": device.get("name"), "ip": ip,
                           "colour": name, "rgb": list(rgb),
                           "dimming": dimming})
        self._frames += 1
        if self._frames % 40 == 0:
            summary = ", ".join(f"{l['colour']}@{l['dimming']}%" for l in lights[:3])
            print(f"[Fire] frame {self._frames}: {summary} ...", flush=True)
        return {"frames": self._frames, "lights": lights,
                "tick_ms": self._tick_ms}

    def _on_beat(self) -> None:
        """One beat of the music: flare the fire a little brighter."""
        if not self._running:
            return
        self._flare_boost = min(0.7, self._flare_boost + 0.3)

    def _send(self, rgb: Tuple[int, int, int], dimming: int,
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
                               "b": rgb[2], "dimming": dimming},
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
                               "b": rgb[2], "dimming": dimming},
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
        """Stop the rainbow rotation if it is running, so they don't fight."""
        manager = getattr(self._app, "plugin_manager", None)
        if manager is None:
            return
        for name in ("WizRainbowPlugin", "HomoBeatLightsPlugin"):
            plugin = manager.get_plugin(name) if hasattr(manager, "get_plugin") else None
            if plugin is None:
                continue
            try:
                status = plugin.execute("status", {})
                if isinstance(status, dict) and status.get("running"):
                    plugin.execute("stop", {})
                    print(f"[Fire] stopped {name} so the fire has the lights",
                          flush=True)
            except Exception as exc:
                print(f"[Fire] could not stop {name}: {exc}", flush=True)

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
            entry = self._current.get(device["ip"])
            lights.append({
                "name": device.get("name"),
                "ip": device.get("ip"),
                "colour": entry[0] if entry else None,
                "rgb": list(entry[1]) if entry else None,
                "dimming": entry[2] if entry else None,
            })
        return {
            "running": self._running,
            "frames": self._frames,
            "tick_ms": self._tick_ms,
            "brightness": self._brightness,
            "depth": self._depth,
            "lights": lights,
            "colors": [name for name, _rgb in self._palette],
            "devices": [t.get("name") for t in self._targets],
            "beat": self._beat_mode,
            "beats": self._listener.beats if self._listener else 0,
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
    plugin = WizFirePlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    print(plugin.get_default_config())
    print(plugin.execute("status", {}))
