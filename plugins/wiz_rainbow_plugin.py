#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wiz_rainbow_plugin.py - rainbow colour rotation for the WiZ lights.

Walks the rainbow around the bulbs: every interval_s seconds (three by
default) exactly ONE light moves on to its next colour of the rainbow -
red, orange, yellow, green, blue, indigo, violet, then back to red - while
the other lights hold the colour they are on. So the change travels from
bulb to bulb instead of the whole room changing at once.

Commands
--------
start   args: devices, interval_s, brightness, mode, dry_run - begin
stop    stop rotating and leave every light on the colour it reached
status  running state, each light's colour, next light, interval, uptime
step    move exactly one light on to its next colour (works while stopped)
set_interval  seconds between single-light changes; live while running

Modes
-----
chase  (default) one light changes per tick, the rest hold
all    every light changes together, the whole room one colour at a time

Order
-----
"order" lists the bulbs in the sequence the change should walk: 041a,
7cca, d052, e08d, a61e. Each entry is matched against the bulb's name or
IP, so the walk is Light 1 -> 5 no matter the order of WizPlugin's device
list. Bulbs left out of "order" follow the listed ones.

Config lives in plugins/plugin_config.json under "WizRainbowPlugin":

  "WizRainbowPlugin": {
    "enabled": true,
    "config": {
      "devices": ["all"],
      "interval_s": 3.0,
      "brightness": 100,
      "mode": "chase",
      "order": ["041a", "7cca", "d052", "e08d", "a61e"],
      "colors": ["#ff0000", "#ff7f00", "#ffff00", "#00ff00",
                 "#0000ff", "#4b0082", "#9400d3"]
    }
  }

The bulbs are driven through the same UDP setPilot calls as WizPlugin, so
no Home Assistant, cloud account or extra package is needed.
"""

from __future__ import annotations

import json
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

# The seven colours of the rainbow, in order: red, orange, yellow, green,
# blue, indigo, violet. Indigo is the literal #4b0082, which reads as a
# deep blue-violet on a bulb; override "colors" if you want it brighter.
RAINBOW: List[Tuple[str, Tuple[int, int, int]]] = [
    ("red", (255, 0, 0)),
    ("orange", (255, 127, 0)),
    ("yellow", (255, 255, 0)),
    ("green", (0, 255, 0)),
    ("blue", (0, 0, 255)),
    ("indigo", (75, 0, 130)),
    ("violet", (148, 0, 211)),
]

RAINBOW_HEX = ["#%02x%02x%02x" % rgb for _name, rgb in RAINBOW]
DEFAULT_INTERVAL_S = 3.0

MODE_ALIASES = {
    "chase": "chase", "one": "chase", "one_at_a_time": "chase",
    "one at a time": "chase", "single": "chase", "walk": "chase",
    "wave": "chase", "step": "chase",
    "all": "all", "together": "all", "sweep": "all", "every": "all",
    "room": "all",
}


class WizRainbowPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Walk the rainbow around the WiZ bulbs, one light at a time."""

    def __init__(self) -> None:
        if SepianPlugin is not object:
            super().__init__()
        self.name = "WizRainbowPlugin"
        self._app = None
        self._wiz = None
        self.config: Dict[str, Any] = {}
        self.on_config_update()

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._palette: List[Tuple[str, Tuple[int, int, int]]] = list(RAINBOW)
        self._mode = "chase"
        self._indices: Dict[str, int] = {}   # bulb ip -> rainbow position
        self._cursor = 0                     # which bulb changes next
        self._all_index = 0                  # position in "all" mode
        self._last_name = ""
        self._last_rgb: Optional[Tuple[int, int, int]] = None
        self._last_light = ""
        self._targets: List[dict] = []
        self._brightness = 100
        self._interval = DEFAULT_INTERVAL_S
        self._dry_run = False
        self._started_at = 0.0
        self._steps = 0
        self._last_error = ""
        self._listener = None
        self._beat_mode = False
        if SepianPlugin is object:
            self.enabled = True

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return ("Walks the WiZ lights through the seven colours of the "
                "rainbow one bulb at a time: every three seconds a single "
                "light changes colour and the others hold.")

    def get_commands(self) -> List[str]:
        return ["start", "stop", "status", "step", "set_interval"]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "devices": ["all"],
            "interval_s": DEFAULT_INTERVAL_S,
            "brightness": 100,
            "mode": "chase",
            "order": [],
            "beat": False,
            "colors": list(RAINBOW_HEX),
            "dry_run": False,
        }

    def on_config_update(self) -> None:
        merged = self.get_default_config()
        if isinstance(self.config, dict):
            merged.update(self.config)
        self.config = merged

        raw = merged.get("colors") or RAINBOW_HEX
        if isinstance(raw, str):
            raw = [raw]
        palette: List[Tuple[str, Tuple[int, int, int]]] = []
        for position, entry in enumerate(raw):
            rgb = self._rgb(entry)
            if rgb is None:
                continue
            name = str(entry).strip()
            if name.startswith("#") or "," in name:
                name = RAINBOW[position][0] if position < len(RAINBOW) else f"colour {position + 1}"
            palette.append((name, rgb))
        self._palette = palette or list(RAINBOW)

        self._mode = MODE_ALIASES.get(
            str(merged.get("mode") or "chase").strip().lower(), "chase")
        self._interval = self._float(merged.get("interval_s"),
                                     DEFAULT_INTERVAL_S, 0.2, 3600.0)
        self._brightness = self._int(merged.get("brightness"), 100, 10, 100)
        self._beat = bool(merged.get("beat", False))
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
            "set_interval": self._cmd_set_interval,
        }.get(cmd)
        if handler is None:
            return {
                "ok": False,
                "error": (f"Unknown WizRainbowPlugin command {command!r}. "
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
        self._mode = MODE_ALIASES.get(
            str(args.get("mode") or self._mode).strip().lower(), self._mode)
        self._interval = self._float(
            args.get("interval_s", args.get("interval")),
            self._interval, 0.2, 3600.0)
        self._brightness = self._int(
            args.get("brightness"), self._brightness, 10, 100)
        self._dry_run = bool(args.get("dry_run", self._dry_run))
        if "beat" in args:
            self._beat = bool(args.get("beat"))
        self._beat_mode = self._beat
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
        self._reset_positions()
        # Put every light on the first rainbow colour so the walk starts
        # from a known state instead of whatever the bulbs held before.
        first = self._palette[0]
        for device in self._targets:
            self._send(first[1], [device])
        self._last_name, self._last_rgb = first[0], first[1]
        self._steps = 0
        self._last_error = ""
        self._started_at = time.time()
        self._stop.clear()
        self._running = True
        self._thread = threading.Thread(
            target=self._loop, name="wiz-rainbow", daemon=True)
        self._thread.start()

        names = ", ".join(str(t.get("name") or t.get("ip")) for t in targets)
        if self._beat_mode:
            self.notify_status("Rainbow lights: one bulb per beat")
        else:
            self.notify_status(
                f"Rainbow lights: one bulb every {self._interval:g}s")
        print(f"[Rainbow] started in {self._mode} mode: {len(targets)} "
              f"light(s) ({names}), interval={self._interval:g}s, "
              f"brightness={self._brightness}, dry_run={self._dry_run}",
              flush=True)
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
        self.notify_status("Rainbow lights stopped")
        print(f"[Rainbow] stopped after {self._steps} change(s)", flush=True)
        return {"ok": True, "status": self._snapshot()}

    def _cmd_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, **self._snapshot()}

    def _cmd_step(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if args.get("devices") or args.get("device") or not self._targets:
            targets, error = self._resolve_targets(args)
            if error:
                return {"ok": False, "error": error}
            self._targets = targets
            self._reset_positions()
        if args.get("mode"):
            self._mode = MODE_ALIASES.get(
                str(args.get("mode")).strip().lower(), self._mode)
        if args.get("dry_run") is not None:
            self._dry_run = bool(args.get("dry_run"))
        if args.get("brightness") is not None:
            self._brightness = self._int(args.get("brightness"),
                                         self._brightness, 10, 100)
        result = self._advance()
        result.update({
            "ok": True,
            "devices": [t.get("name") for t in self._targets],
            "sent": 0 if self._dry_run else 1,
            "dry_run": self._dry_run,
        })
        return result

    def _cmd_set_interval(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = args.get("interval_s", args.get("interval", args.get("seconds")))
        if raw is None:
            return {"ok": False, "error": "interval_s (seconds per colour) is required"}
        try:
            seconds = float(str(raw).strip().rstrip("s"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "interval_s must be a number of seconds"}
        if not 0.2 <= seconds <= 3600.0:
            return {"ok": False, "error": "interval_s must be between 0.2 and 3600 seconds"}
        self._interval = seconds
        self.config["interval_s"] = seconds
        if self._running:
            self.notify_status(f"Rainbow lights: one bulb every {seconds:g}s")
        return {"ok": True, "interval_s": seconds, "running": self._running}

    # ------------------------------------------------------------------
    # Rotation loop
    # ------------------------------------------------------------------

    def _reset_positions(self) -> None:
        self._indices = {device["ip"]: 0 for device in self._targets}
        self._cursor = 0
        self._all_index = 0
        self._last_light = ""

    def _loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        try:
            while not self._stop.is_set():
                if not self._beat_mode:
                    self._advance(sock=sock)
                if self._steps and self._steps % 60 == 0:
                    print(f"[Rainbow] {self._describe()}", flush=True)
                # Event wait so stop() wakes immediately instead of after
                # the whole interval; reading _interval each pass lets
                # set_interval change the pace live. In beat mode the
                # listener thread does the stepping, so this only idles.
                if self._stop.wait(0.2 if self._beat_mode else self._interval):
                    break
        except Exception as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            print(f"[Rainbow] {self._last_error}", flush=True)
        finally:
            sock.close()
            self._running = False

    def _advance(self, sock: Optional[socket.socket] = None) -> Dict[str, Any]:
        """Move exactly one light (chase) or all of them (all) one colour."""
        if not self._targets:
            return {"ok": False, "error": "No lights are selected"}
        palette = self._palette

        if self._mode == "all":
            name, rgb = palette[self._all_index % len(palette)]
            self._send(rgb, self._targets, sock=sock)
            self._all_index = (self._all_index + 1) % len(palette)
            for device in self._targets:
                self._indices[device["ip"]] = (
                    self._all_index - 1) % len(palette)
            self._last_name, self._last_rgb = name, rgb
            self._last_light = "all lights"
        else:
            device = self._targets[self._cursor % len(self._targets)]
            ip = device["ip"]
            position = (self._indices.get(ip, 0) + 1) % len(palette)
            self._indices[ip] = position
            name, rgb = palette[position]
            self._send(rgb, [device], sock=sock)
            self._last_name, self._last_rgb = name, rgb
            self._last_light = str(device.get("name") or ip)
            self._cursor = (self._cursor + 1) % len(self._targets)

        self._steps += 1
        print(f"[Rainbow] {self._last_light} -> {name} {rgb}", flush=True)
        return {
            "colour": name,
            "rgb": list(rgb),
            "light": self._last_light,
            "next_light": self._next_light(),
            "mode": self._mode,
        }

    def _on_beat(self) -> None:
        """One beat of the music: move the next bulb on one colour."""
        if not self._running or not self._targets:
            return
        self._advance()

    def _describe(self) -> str:
        parts = []
        for device in self._targets:
            position = self._indices.get(device["ip"], 0) % len(self._palette)
            parts.append(f"{device.get('name')}={self._palette[position][0]}")
        return "; ".join(parts)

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

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _next_light(self) -> str:
        if not self._targets:
            return ""
        if self._mode == "all":
            return "all lights"
        device = self._targets[self._cursor % len(self._targets)]
        return str(device.get("name") or device.get("ip") or "")

    def _lights(self) -> List[Dict[str, Any]]:
        lights = []
        for device in self._targets:
            position = self._indices.get(device["ip"], 0) % len(self._palette)
            name, rgb = self._palette[position]
            lights.append({"name": device.get("name"), "ip": device.get("ip"),
                           "colour": name, "rgb": list(rgb)})
        return lights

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

    def _apply_order(self, targets: List[dict],
                     order: Any = None) -> List[dict]:
        """Sort the bulbs into the rotation order from the config."""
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
        return {
            "running": self._running,
            "mode": self._mode,
            "interval_s": round(self._interval, 2),
            "colour": self._last_name or None,
            "rgb": list(self._last_rgb) if self._last_rgb else None,
            "last_changed": self._last_light or None,
            "next_light": self._next_light(),
            "lights": self._lights(),
            "colors": [name for name, _rgb in self._palette],
            "devices": [t.get("name") for t in self._targets],
            "order": [t.get("name") for t in self._targets],
            "beat": self._beat_mode,
            "beats": self._listener.beats if self._listener else 0,
            "bpm": self._listener.bpm if self._listener else 0,
            "audio_source": self._listener.source if self._listener else None,
            "brightness": self._brightness,
            "steps": self._steps,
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
    plugin = WizRainbowPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    print(plugin.get_default_config())
    print(plugin.execute("status", {}))
