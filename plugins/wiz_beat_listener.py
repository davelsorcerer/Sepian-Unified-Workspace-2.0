#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wiz_beat_listener.py - shared music beat detection for the WiZ plugins.

Captures audio with parec (PulseAudio/PipeWire), runs the same
adaptive-energy onset detector as HomoBeatLightsPlugin, and calls a
callback once per detected beat. The rainbow, fire and fade plugins each
use it for their beat mode, so the detection lives in one place.

    listener = BeatListener(on_beat, source="monitor")
    error = listener.start()
    if error: ...
    listener.beats, listener.bpm, listener.last_error
    listener.stop()

source: "monitor" (default output sink, i.e. the music this machine plays),
"mic"/empty (the default input), or an explicit PulseAudio source name.
"""

from __future__ import annotations

import subprocess
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Optional

import numpy as np

DEFAULT_SENSITIVITY = 1.8
DEFAULT_MIN_GAP_MS = 220
DEFAULT_MIN_RMS = 0.012
DEFAULT_SAMPLE_RATE = 44100
DEFAULT_FRAME_SIZE = 1024


class BeatDetector:
    """Adaptive-energy onset detector.

    A frame counts as a beat when its RMS is several times the recent
    median and enough time has passed since the previous beat. The median
    baseline follows the music, so a loud chorus does not retrigger on
    every frame.
    """

    def __init__(self, sample_rate: int = DEFAULT_SAMPLE_RATE,
                 frame_size: int = DEFAULT_FRAME_SIZE,
                 sensitivity: float = DEFAULT_SENSITIVITY,
                 min_gap_ms: int = DEFAULT_MIN_GAP_MS,
                 min_rms: float = DEFAULT_MIN_RMS,
                 history_s: float = 1.5) -> None:
        self.sample_rate = max(8000, int(sample_rate))
        self.frame_size = max(128, int(frame_size))
        self.sensitivity = max(1.05, float(sensitivity))
        self.min_gap_s = max(0.05, float(min_gap_ms) / 1000.0)
        self.min_rms = max(0.0, float(min_rms))
        frames = int((self.sample_rate / self.frame_size) * history_s)
        self._history: Deque[float] = deque(maxlen=max(8, frames))
        self._last_beat = 0.0
        self._intervals: Deque[float] = deque(maxlen=12)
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


def resolve_source(value: Any) -> tuple[str, Optional[str]]:
    """Turn "monitor"/"mic"/a name into a parec device. (source, error)."""
    text = str(value or "").strip()
    lowered = text.lower()
    if lowered in ("", "default", "input", "mic", "microphone"):
        return "", None
    if lowered in ("monitor", "sink", "system", "output"):
        try:
            sink = subprocess.check_output(
                ["pactl", "get-default-sink"], text=True, timeout=3).strip()
        except Exception as exc:
            return "", (f"Could not read the default output sink for "
                        f"'monitor' ({exc}). Set audio_source to a "
                        "PulseAudio source name, or leave it empty for the "
                        "microphone.")
        if not sink:
            return "", ("No default output sink is set; set audio_source to a "
                        "PulseAudio source name or leave it empty for the "
                        "microphone.")
        return f"{sink}.monitor", None
    return text, None


class BeatListener:
    """parec capture plus onset detection, calling on_beat per beat."""

    def __init__(self, on_beat: Callable[[], None], *,
                 source: Any = "monitor",
                 sensitivity: float = DEFAULT_SENSITIVITY,
                 min_gap_ms: int = DEFAULT_MIN_GAP_MS,
                 min_rms: float = DEFAULT_MIN_RMS,
                 sample_rate: int = DEFAULT_SAMPLE_RATE,
                 frame_size: int = DEFAULT_FRAME_SIZE) -> None:
        self._on_beat = on_beat
        self._wanted_source = source
        self.detector = BeatDetector(
            sample_rate=sample_rate, frame_size=frame_size,
            sensitivity=sensitivity, min_gap_ms=min_gap_ms, min_rms=min_rms)
        self.source = str(source or "monitor")
        self.last_error = ""
        self._stop = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False

    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._running

    @property
    def beats(self) -> int:
        return self.detector.beats

    @property
    def bpm(self) -> int:
        return self.detector.bpm

    def start(self) -> Optional[str]:
        """Begin listening. Returns an error string, or None on success."""
        if self._running:
            return None
        resolved, error = resolve_source(self._wanted_source)
        if error:
            return error
        self.source = resolved or "default input"
        self._stop.clear()
        self.last_error = ""
        self._running = True
        self._thread = threading.Thread(
            target=self._capture_loop, name="wiz-beat-listener", daemon=True)
        self._thread.start()
        return None

    def stop(self) -> None:
        self._stop.set()
        self._running = False
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)

    # ------------------------------------------------------------------

    def _capture_loop(self) -> None:
        rate = self.detector.sample_rate
        frame = self.detector.frame_size
        frame_bytes = frame * 2  # s16le mono
        cmd = ["parec", "--format=s16le", f"--rate={rate}",
               "--channels=1", "--latency-msec=40"]
        if self.source and self.source != "default input":
            cmd.extend(["-d", self.source])

        try:
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                bufsize=0)
        except Exception as exc:
            self.last_error = f"Could not start audio capture: {exc}"
            self._running = False
            self._stop.set()
            return

        stream = self._proc.stdout
        if stream is None:
            self.last_error = "Audio capture produced no stream."
            self._running = False
            self._stop.set()
            return
        try:
            while not self._stop.is_set():
                raw = self._read_exact(stream, frame_bytes)
                if raw is None:
                    break
                samples = (np.frombuffer(raw, dtype="<i2").astype(np.float32)
                           / 32768.0)
                if not self.detector.push(samples):
                    continue
                try:
                    self._on_beat()
                except Exception as exc:
                    self.last_error = f"on_beat failed: {exc}"
        except Exception as exc:
            if not self._stop.is_set():
                self.last_error = f"Audio capture failed: {exc}"
        finally:
            if not self._stop.is_set():
                self._stop.set()
            self._running = False

    @staticmethod
    def _read_exact(stream, size: int) -> Optional[bytes]:
        buf = bytearray()
        while len(buf) < size:
            chunk = stream.read(size - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)


if __name__ == "__main__":  # smoke test: synthetic click track
    rate = 44100
    detector = BeatDetector(sample_rate=rate, frame_size=1024,
                            sensitivity=1.8, min_gap_ms=220)
    beats = 0
    now = 0.0
    for block in range(int(rate * 4 / 1024)):
        samples = np.zeros(1024, dtype=np.float32)
        if block % 21 == 0:      # a click every ~0.49 s
            samples[:256] = 0.6
        now += 1024 / rate
        if detector.push(samples, now=now):
            beats += 1
    print("synthetic clicks detected:", beats, "bpm:", detector.bpm)
