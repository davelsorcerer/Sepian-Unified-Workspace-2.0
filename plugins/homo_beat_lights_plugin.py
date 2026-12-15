#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_beat_lights_plugin.py - WiZ lights that pulse to the beat of music.

Listens to audio (the default output monitor when music plays on this
machine, or the microphone when the music is in the room), detects onsets
with an adaptive-energy beat detector, and pushes a colour step to the
configured WiZ bulbs on every beat through the existing WizPlugin backend.

Commands
--------
start   args: device(s), sensitivity, brightness, palette, audio_source,
               dry_run
stop    stop listening and leave the lights as they are
status  running state, beats, BPM, audio source, target lights
pulse   send exactly one beat step (args: device, dry_run) - a test that
        needs no audio
sample  read the screen once and report the colour it found; send=true
        also applies it to the lights (a test for screen mode)

Modes
-----
colour  step the palette on every beat (default)
pulse   lights off and on to the beat
screen  follow the screen's background colour: grim reads the screen
        through wlr-screencopy and the bulbs track its average colour.
        Needs a wlroots compositor (labwc, sway). GNOME's mutter does not
        implement screencopy, so there is nothing to read there.

Config lives in plugins/plugin_config.json under "HomoBeatLightsPlugin".
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from collections import deque
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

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

DEFAULT_PALETTE = [
    "#ff2d2d",  # red
    "#ff8a00",  # orange
    "#ffe600",  # yellow
    "#39ff14",  # green
    "#00e5ff",  # cyan
    "#3d5afe",  # blue
    "#c400ff",  # violet
    "#ff2ea6",  # magenta
]


class BeatDetector:
    """Adaptive-energy onset detector.

    A frame counts as a beat when its RMS is several times the recent
    median and enough time has passed since the previous beat. The median
    baseline follows the music, so a loud chorus does not retrigger on
    every frame.
    """

    def __init__(self, sample_rate: int = 44100, frame_size: int = 1024,
                 sensitivity: float = 1.8, min_gap_ms: int = 220,
                 min_rms: float = 0.012, history_s: float = 1.5) -> None:
        self.sample_rate = max(8000, int(sample_rate))
        self.frame_size = max(128, int(frame_size))
        self.sensitivity = max(1.05, float(sensitivity))
        self.min_gap_s = max(0.05, float(min_gap_ms) / 1000.0)
        self.min_rms = max(0.0, float(min_rms))
        frames = int((self.sample_rate / self.frame_size) * history_s)
        self._history: deque = deque(maxlen=max(8, frames))
        self._last_beat = 0.0
        self._intervals: deque = deque(maxlen=12)
        self.beats = 0
        self.last_rms = 0.0
        self.last_ratio = 0.0

    def push(self, samples: np.ndarray, now: Optional[float] = None) -> bool:
        now = time.monotonic() if now is None else now
        if samples is None or len(samples) == 0:
            return False
        rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float32))))
        self.last_rms = rms
        baseline = float(np.median(self._history)) if len(self._history) >= 5 else rms
        if baseline > 1e-6:
            ratio = rms / baseline
        else:
            # Digital silence has no meaningful ratio; any real signal is
            # an onset rather than a division by zero.
            ratio = float("inf") if rms > 0 else 0.0
        self.last_ratio = ratio
        self._history.append(rms)

        if rms < self.min_rms:
            return False
        if ratio < self.sensitivity:
            return False
        if now - self._last_beat < self.min_gap_s:
            return False

        if self._last_beat:
            gap = now - self._last_beat
            if 0.05 <= gap <= 2.0:
                self._intervals.append(gap)
        self._last_beat = now
        self.beats += 1
        return True

    @property
    def bpm(self) -> int:
        # Two intervals (three beats) is the first honest readout.
        if len(self._intervals) < 2:
            return 0
        return int(round(60.0 / float(np.median(self._intervals))))


class HomoBeatLightsPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Beat detector that drives WiZ lights through WizPlugin."""

    def __init__(self) -> None:
        if SepianPlugin is not object:
            super().__init__()
        self.name = "HomoBeatLightsPlugin"
        self._app = None
        self._wiz = None
        self.config: Dict[str, Any] = {}
        self.on_config_update()

        self._running = False
        self._stop = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._capture: Optional[threading.Thread] = None
        self._worker: Optional[threading.Thread] = None
        self._beats: "deque[int]" = deque(maxlen=64)
        self._targets: List[dict] = []
        # NOTE: _palette is built by on_config_update above; do not reset
        # it here or every beat would index an empty list.
        self._beat_index = 0
        self._started_at = 0.0
        self._source = ""
        self._last_error = ""
        self._dry_run = False
        self._brightness = 100
        self._detector: Optional[BeatDetector] = None
        self._screen: Optional[threading.Thread] = None
        self._screen_colour: Optional[Tuple[int, int, int]] = None
        self._last_colour: Optional[Tuple[int, int, int]] = None
        if SepianPlugin is object:
            self.enabled = True

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return ("Drives WiZ lights from music or the screen: detects beats "
                "and steps the bulbs through a palette, or follows the "
                "background colour of the screen through grim/screencopy.")

    def get_commands(self) -> List[str]:
        return ["start", "stop", "status", "pulse", "set_mode", "sample"]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "devices": ["all"],
            "palette": list(DEFAULT_PALETTE),
            "sensitivity": 1.8,
            "min_gap_ms": 220,
            "brightness": 100,
            "audio_source": "monitor",
            "sample_rate": 44100,
            "frame_size": 1024,
            "min_rms": 0.012,
            "restore_on_stop": False,
            "dry_run": False,
            "mode": "colour",  # "colour" steps the palette; "pulse" blinks
                               # on/off; "screen" follows the screen colour
            "screen_fps": 4,           # samples per second in screen mode
            "screen_smoothing": 0.55,  # 0 = instant, 0.95 = very gradual
            "screen_boost": 1.25,      # lifts a flat or dark average
            "screen_region": "",       # grim -g geometry; empty = whole screen
        }

    MODE_ALIASES = {
        "colour": "colour", "color": "colour", "step": "colour",
        "steps": "colour", "palette": "colour",
        "pulse": "pulse", "flash": "pulse", "blink": "pulse",
        "onoff": "pulse", "on_off": "pulse", "offon": "pulse",
        "screen": "screen", "ambient": "screen", "ambilight": "screen",
        "sync": "screen", "follow": "screen", "mirror": "screen",
        "display": "screen",
    }

    @classmethod
    def _normalise_mode(cls, value: Any) -> str:
        return cls.MODE_ALIASES.get(str(value or "").strip().lower(), "colour")

    def on_config_update(self) -> None:
        merged = self.get_default_config()
        if isinstance(self.config, dict):
            merged.update(self.config)
        self.config = merged

        self._mode = self._normalise_mode(merged.get("mode"))

        raw_palette = merged.get("palette") or DEFAULT_PALETTE
        if isinstance(raw_palette, str):
            raw_palette = [raw_palette]
        palette = [self._rgb(item) for item in raw_palette]
        palette = [item for item in palette if item is not None]
        self._palette = palette or [self._rgb(item) for item in DEFAULT_PALETTE]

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
            "pulse": self._cmd_pulse,
            "set_mode": self._cmd_set_mode,
            "sample": self._cmd_sample,
        }.get(cmd)
        if handler is None:
            return {
                "ok": False,
                "error": (f"Unknown HomoBeatLightsPlugin command {command!r}. "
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

        sensitivity = self._float(args.get("sensitivity"),
                                  self.config["sensitivity"], 1.05, 20.0)
        brightness = self._int(args.get("brightness"),
                               self.config["brightness"], 10, 100)
        min_gap = self._int(args.get("min_gap_ms"),
                            self.config["min_gap_ms"], 60, 2000)
        rate = self._int(self.config.get("sample_rate"), 44100, 8000, 192000)
        frame = self._int(self.config.get("frame_size"), 1024, 128, 8192)
        dry_run = bool(args.get("dry_run", self.config.get("dry_run", False)))
        mode = self._normalise_mode(args.get("mode", self._mode))
        self._mode = mode

        if mode == "screen":
            return self._start_screen(args, targets, brightness, dry_run)

        palette = args.get("palette")
        if palette:
            if isinstance(palette, str):
                palette = [palette]
            parsed = [self._rgb(item) for item in palette]
            parsed = [item for item in parsed if item is not None]
            if parsed:
                self._palette = parsed

        source = str(args.get("audio_source", "") or "").strip()
        resolved, error = self._resolve_source(source or self.config["audio_source"])
        if error:
            return {"ok": False, "error": error}

        self._detector = BeatDetector(
            sample_rate=rate, frame_size=frame, sensitivity=sensitivity,
            min_gap_ms=min_gap,
            min_rms=self._float(self.config.get("min_rms"), 0.012, 0.0, 0.5))
        self._targets = targets
        self._beat_index = 0
        self._beats.clear()
        self._started_at = time.time()
        self._last_error = ""
        self._dry_run = dry_run
        self._brightness = brightness
        self._source = resolved or "default input"
        self._stop.clear()
        self._running = True

        self._capture = threading.Thread(
            target=self._capture_loop, name="beat-capture", daemon=True)
        self._worker = threading.Thread(
            target=self._beat_loop, name="beat-lights", daemon=True)
        self._capture.start()
        self._worker.start()

        names = ", ".join(str(t.get("name") or t.get("ip")) for t in targets)
        self.notify_status(f"Beat lights: listening on {self._source}")
        print(f"[BeatLights] started: {len(targets)} light(s) ({names}), "
              f"source={self._source}, sensitivity={sensitivity}, "
              f"min_gap={min_gap}ms, mode={mode}, dry_run={dry_run}", flush=True)
        return {"ok": True, "status": self._snapshot()}

    def _cmd_stop(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self._running:
            return {"ok": True, "already_stopped": True, "status": self._snapshot()}

        self._stop.set()
        self._running = False
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        for thread in (self._capture, self._worker):
            if thread is not None and thread.is_alive():
                thread.join(timeout=2)
        self._proc = None
        self._capture = None
        self._worker = None
        screen = self._screen
        if screen is not None and screen.is_alive():
            screen.join(timeout=3)
        self._screen = None

        restored = None
        if bool(self.config.get("restore_on_stop")):
            restored = self._restore_lights()
        self.notify_status("Beat lights stopped")
        print(f"[BeatLights] stopped after {self._beat_count()} beat(s); "
              f"restored={bool(restored)}", flush=True)
        return {"ok": True, "restored": bool(restored), "status": self._snapshot()}

    def _cmd_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, **self._snapshot()}

    def _cmd_set_mode(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = args.get("mode", args.get("value"))
        key = str(raw or "").strip().lower()
        if not key:
            return {"ok": False, "error": "mode is required (colour or pulse)"}
        if key not in self.MODE_ALIASES:
            return {"ok": False,
                    "error": (f"Unknown mode {raw!r}; use 'colour', "
                              "'pulse' or 'screen'")}
        mode = self.MODE_ALIASES[key]
        was_running = self._running
        self._mode = mode
        self.config["mode"] = mode
        print(f"[BeatLights] mode -> {mode}", flush=True)
        if was_running:
            # colour/pulse run on the audio capture thread and screen runs on
            # the grim sampler, so a live switch restarts the right one.
            self._cmd_stop({})
            started = self._cmd_start({"mode": mode})
            if not started.get("ok"):
                return {"ok": False, "mode": mode, "running": False,
                        "error": started.get("error", "could not restart")}
            return {"ok": True, "mode": mode, "running": True,
                    "restarted": True}
        return {"ok": True, "mode": mode, "running": False}

    def _cmd_pulse(self, args: Dict[str, Any]) -> Dict[str, Any]:
        targets, error = self._resolve_targets(args)
        if error:
            return {"ok": False, "error": error}
        dry_run = bool(args.get("dry_run", self.config.get("dry_run", False)))
        self._targets = targets
        self._dry_run = dry_run
        self._send_beat(self._beat_index)
        self._beat_index += 1
        return {
            "ok": True,
            "sent": 0 if dry_run else len(targets),
            "devices": [t.get("name") for t in targets],
            "colour": self._palette[(self._beat_index - 1) % len(self._palette)],
            "dry_run": dry_run,
        }

    # ------------------------------------------------------------------
    # Screen mode: grim reads the screen, the bulbs follow its colour
    # ------------------------------------------------------------------

    def _screen_source(self, region: Optional[str] = None) -> str:
        area = self.config.get("screen_region") if region is None else region
        area = str(area or "").strip()
        return f"grim -g {area}" if area else "grim (whole screen)"

    def _start_screen(self, args: Dict[str, Any], targets: List[dict],
                      brightness: int, dry_run: bool) -> Dict[str, Any]:
        if shutil.which("grim") is None:
            return {
                "ok": False,
                "error": ("Screen mode needs grim: sudo apt-get install grim. "
                          "It reads the screen through wlr-screencopy, which "
                          "GNOME's mutter does not offer - run this inside "
                          "the labwc session."),
            }
        # One probe before the thread starts: without it a compositor that
        # cannot screencopy (mutter) would look like a successful start and
        # only fail three samples later, with the lights already claimed on.
        region = str(self.config.get("screen_region") or "").strip()
        probe, probe_error = self._sample_screen(region)
        if probe_error:
            return {"ok": False, "error": probe_error}

        self._detector = None
        self._targets = targets
        self._beat_index = 0
        self._beats.clear()
        self._started_at = time.time()
        self._last_error = ""
        self._screen_colour = tuple(probe) if probe else None
        self._last_colour = self._screen_colour
        self._dry_run = dry_run
        self._brightness = brightness
        self._source = self._screen_source()
        self._stop.clear()
        self._running = True
        self._screen = threading.Thread(target=self._screen_loop,
                                        name="beat-screen", daemon=True)
        self._screen.start()
        self.notify_status("Beat lights: following the screen colour")
        print(f"[BeatLights] screen mode: {self._source}, "
              f"fps={self.config.get('screen_fps')}, dry_run={dry_run}",
              flush=True)
        return {"ok": True, "status": self._snapshot()}

    def _screen_loop(self) -> None:
        interval = 1.0 / self._float(self.config.get("screen_fps"),
                                     4.0, 0.5, 15.0)
        smoothing = self._float(self.config.get("screen_smoothing"),
                                0.55, 0.0, 0.95)
        boost = self._float(self.config.get("screen_boost"), 1.25, 1.0, 2.0)
        region = str(self.config.get("screen_region") or "").strip()
        colour: Optional[Tuple[float, float, float]] = None
        failures = 0
        while not self._stop.is_set():
            started = time.monotonic()
            rgb, error = self._sample_screen(region)
            if error:
                failures += 1
                self._last_error = error
                if failures >= 3:
                    print(f"[BeatLights] {error}", flush=True)
                    self._running = False
                    self._stop.set()
                    break
                time.sleep(max(0.2, interval))
                continue
            failures = 0
            target = self._boost(rgb, boost)
            if colour is None:
                colour = (float(target[0]), float(target[1]), float(target[2]))
            else:
                colour = tuple(colour[i] * smoothing + target[i] * (1.0 - smoothing)
                               for i in range(3))
            self._last_colour = tuple(
                int(round(max(0, min(255, value)))) for value in colour)
            self._screen_colour = self._last_colour
            self._send_colour(self._last_colour)
            time.sleep(max(0.0, interval - (time.monotonic() - started)))

    def _sample_screen(self, region: str = ""):
        """One grim capture, averaged. Returns (rgb, error)."""
        path = os.path.join(tempfile.gettempdir(),
                            f"homo_beat_screen_{os.getpid()}.ppm")
        cmd = ["grim", "-t", "ppm"]
        if region:
            cmd.extend(["-g", region])
        cmd.append(path)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=10)
        except FileNotFoundError:
            return None, ("grim is not installed; screen mode needs it "
                          "(sudo apt-get install grim).")
        except subprocess.TimeoutExpired:
            return None, "grim timed out while reading the screen."
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip() or f"exit {proc.returncode}"
            return None, ("grim could not read the screen: " + detail +
                          " (screencopy needs a wlroots compositor such as labwc)")
        try:
            mean = self._ppm_mean(path)
        except Exception as exc:
            return None, f"could not read the screen capture: {exc}"
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        if mean is None:
            return None, "the screen capture was empty."
        return mean, None

    @staticmethod
    def _ppm_mean(path: str, step: int = 8) -> Optional[Tuple[int, int, int]]:
        """Average colour of a binary PPM, subsampled by `step`.

        numpy over the raw bytes is far cheaper than decoding the whole
        frame: a 2446x1920 capture is 14 MB and only the mean is wanted.
        """
        with open(path, "rb") as handle:
            blob = handle.read()
        if not blob.startswith(b"P6"):
            raise ValueError("not a binary PPM")
        fields: List[int] = []
        index = 2
        length = len(blob)
        while len(fields) < 3 and index < length:
            if blob[index:index + 1].isspace():
                index += 1
                continue
            if blob[index:index + 1] == b"#":
                while index < length and blob[index:index + 1] != b"\n":
                    index += 1
                continue
            start = index
            while index < length and not blob[index:index + 1].isspace():
                index += 1
            fields.append(int(blob[start:index]))
        index += 1
        width, height, _maxval = fields
        raw = blob[index:index + width * height * 3]
        pixels = np.frombuffer(raw, dtype=np.uint8)
        if pixels.size < width * height * 3:
            return None
        pixels = pixels.reshape(height, width, 3)[::step, ::step]
        means = pixels.reshape(-1, 3).mean(axis=0)
        return tuple(int(round(float(value))) for value in means)

    @staticmethod
    def _boost(rgb: Tuple[int, int, int],
               factor: float) -> Tuple[int, int, int]:
        return tuple(max(0, min(255, int(round(channel * factor))))
                     for channel in rgb)

    def _send_colour(self, rgb: Tuple[int, int, int],
                     sock: Optional[socket.socket] = None) -> None:
        if not self._targets:
            return
        owns_socket = sock is None
        if sock is None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setblocking(False)
        try:
            for device in self._targets:
                if self._dry_run:
                    continue
                packet = json.dumps({
                    "method": "setPilot",
                    "params": {"state": True, "r": rgb[0], "g": rgb[1],
                               "b": rgb[2], "dimming": self._brightness},
                }).encode("utf-8")
                try:
                    port = (getattr(self._wiz, "port", 38899)
                            if self._wiz else 38899)
                    sock.sendto(packet, (device["ip"], port))
                except OSError:
                    continue
        finally:
            if owns_socket:
                sock.close()
        self._last_colour = tuple(int(channel) for channel in rgb)

    def _cmd_sample(self, args: Dict[str, Any]) -> Dict[str, Any]:
        region = str(args.get("region",
                              self.config.get("screen_region") or "")).strip()
        rgb, error = self._sample_screen(region)
        if error:
            return {"ok": False, "error": error}
        boost = self._float(args.get("boost", self.config.get("screen_boost")),
                            1.25, 1.0, 2.0)
        colour = self._boost(rgb, boost)
        result = {"ok": True, "sampled": list(rgb), "colour": list(colour),
                  "source": self._screen_source(region), "sent": 0}
        if args.get("send"):
            targets, target_error = self._resolve_targets(args)
            if target_error:
                return {"ok": False, "error": target_error,
                        "sampled": list(rgb)}
            self._targets = targets
            self._dry_run = bool(args.get("dry_run",
                                          self.config.get("dry_run", False)))
            self._brightness = self._int(args.get("brightness"),
                                         self.config["brightness"], 10, 100)
            self._send_colour(colour)
            result["sent"] = 0 if self._dry_run else len(targets)
        return result

    # ------------------------------------------------------------------
    # Audio capture + beat loop
    # ------------------------------------------------------------------

    def _resolve_source(self, value: Any) -> Tuple[str, Optional[str]]:
        text = str(value or "").strip()
        if text.lower() in ("", "default", "input", "mic", "microphone"):
            return "", None
        if text.lower() in ("monitor", "sink", "system", "output"):
            try:
                sink = subprocess.check_output(
                    ["pactl", "get-default-sink"], text=True,
                    timeout=3).strip()
            except Exception as exc:
                return "", (f"Could not read the default output sink for "
                            f"'monitor' ({exc}). Set audio_source to a "
                            "PulseAudio source name, or leave it empty for "
                            "the microphone.")
            if not sink:
                return "", ("No default output sink is set; set audio_source "
                            "to a PulseAudio source name or leave it empty "
                            "for the microphone.")
            return f"{sink}.monitor", None
        return text, None

    def _capture_loop(self) -> None:
        rate = self._detector.sample_rate if self._detector else 44100
        frame = self._detector.frame_size if self._detector else 1024
        frame_bytes = frame * 2  # s16le mono
        cmd = ["parec", "--format=s16le", f"--rate={rate}",
               "--channels=1", "--latency-msec=40"]
        if self._source and self._source != "default input":
            cmd.extend(["-d", self._source])

        try:
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                bufsize=0)
        except Exception as exc:
            self._last_error = f"Could not start audio capture: {exc}"
            print(f"[BeatLights] {self._last_error}", flush=True)
            self._running = False
            self._stop.set()
            return

        stream = self._proc.stdout
        assert stream is not None
        try:
            while not self._stop.is_set():
                raw = self._read_exact(stream, frame_bytes)
                if raw is None:
                    break
                samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                if self._detector is not None and self._detector.push(samples):
                    if len(self._beats) == self._beats.maxlen:
                        self._beats.popleft()
                    self._beats.append(self._beat_index)
                    self._beat_index += 1
        except Exception as exc:
            if not self._stop.is_set():
                self._last_error = f"Audio capture failed: {exc}"
                print(f"[BeatLights] {self._last_error}", flush=True)
        finally:
            if not self._stop.is_set():
                self._running = False
                self._stop.set()

    @staticmethod
    def _read_exact(stream, size: int) -> Optional[bytes]:
        buf = bytearray()
        while len(buf) < size:
            chunk = stream.read(size - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _beat_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        # Nothing has been beaten yet; start from the current index so the
        # plugin does not flash once the moment it starts listening.
        sent = self._beat_index
        try:
            while not self._stop.is_set():
                current = self._beat_index
                if current == sent:
                    time.sleep(0.01)
                    continue
                # Collapse bursts: only the newest pending beat is drawn.
                sent = current
                self._send_beat(sent, sock=sock)
        finally:
            sock.close()

    def _send_beat(self, index: int, sock: Optional[socket.socket] = None) -> None:
        if not self._targets:
            return
        colour = self._palette[index % len(self._palette)]
        brightness = self._brightness
        # Pulse mode is the literal "lights off and on to the beat": one
        # beat lights them, the next one kills them, over and over.
        pulse_on = None
        if self._mode == "pulse":
            pulse_on = (index % 2 == 0)
        owns_socket = sock is None
        if sock is None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setblocking(False)
        try:
            for i, device in enumerate(self._targets):
                if pulse_on is False:
                    params = {"state": False}
                else:
                    rgb = (colour if pulse_on else
                           self._palette[(index + i * 2) % len(self._palette)])
                    params = {
                        "state": True,
                        "r": rgb[0], "g": rgb[1], "b": rgb[2],
                        "dimming": brightness,
                    }
                if self._dry_run:
                    continue
                packet = json.dumps({"method": "setPilot",
                                     "params": params}).encode("utf-8")
                try:
                    port = getattr(self._wiz, "port", 38899) if self._wiz else 38899
                    sock.sendto(packet, (device["ip"], port))
                except OSError:
                    continue
        finally:
            if owns_socket:
                sock.close()
        self._last_colour = colour

    def _restore_lights(self) -> bool:
        if self._dry_run or not self._targets:
            return False
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        try:
            for device in self._targets:
                packet = json.dumps({
                    "method": "setPilot",
                    "params": {"state": True, "temp": 2700, "dimming": 80},
                }).encode("utf-8")
                try:
                    port = getattr(self._wiz, "port", 38899) if self._wiz else 38899
                    sock.sendto(packet, (device["ip"], port))
                except OSError:
                    continue
        finally:
            sock.close()
        return True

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
        return targets, None

    def _beat_count(self) -> int:
        return self._beat_index

    def _snapshot(self) -> Dict[str, Any]:
        detector = self._detector
        return {
            "running": self._running,
            "beats": self._beat_index,
            "bpm": detector.bpm if detector else 0,
            "sensitivity": detector.sensitivity if detector else self.config.get("sensitivity"),
            "mode": self._mode,
            "audio_source": self._source,
            "devices": [t.get("name") for t in self._targets],
            "dry_run": self._dry_run,
            "uptime_s": round(time.time() - self._started_at, 1) if self._started_at else 0,
            "last_error": self._last_error,
            "colour": list(self._last_colour) if self._last_colour else None,
            "screen": self._screen_source() if self._mode == "screen" else None,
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
                return (int(value.get("r", 255)), int(value.get("g", 255)),
                        int(value.get("b", 255)))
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
    plugin = HomoBeatLightsPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    print(plugin.get_default_config())
    print(plugin.execute("status", {}))
