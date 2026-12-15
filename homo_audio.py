#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Speaker and microphone volume for the HoMo desktop.

The Sepian web interface shows a Speaker slider and a Mic slider. They talk
to the default PipeWire/PulseAudio sink and source through `pactl`, so they
move the same volume the system mixer does, not a copy kept in a file.

    >>> import homo_audio
    >>> homo_audio.state()
    {'ok': True, 'speaker': {'percent': 66, 'muted': False}, ...}
"""

from __future__ import annotations

import re
import shutil
import subprocess

SPEAKER = "speaker"
MIC = "mic"
# name -> (pactl device, the word pactl uses in its subcommands)
TARGETS = {
    SPEAKER: ("@DEFAULT_SINK@", "sink"),
    MIC: ("@DEFAULT_SOURCE@", "source"),
}
_PERCENT = re.compile(r"(\d+)%")
_TIMEOUT = 4.0


class AudioError(RuntimeError):
    """pactl is missing, or it could not read or set the level."""


def available() -> bool:
    """Is there a mixer this module can talk to?"""
    return shutil.which("pactl") is not None


def _pactl(*args: str) -> str:
    if not available():
        raise AudioError("pactl is not installed, so the volume cannot be changed.")
    try:
        done = subprocess.run(
            ["pactl", *args], capture_output=True, text=True, timeout=_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AudioError(f"pactl failed: {exc}") from exc
    if done.returncode != 0:
        message = (done.stderr or done.stdout or "").strip()
        raise AudioError(message or f"pactl {args[0]} failed")
    return done.stdout


def _percent(text: str) -> int | None:
    """The loudest channel in `Volume: front-left: … / 66% / …`."""
    values = [int(match) for match in _PERCENT.findall(text or "")]
    return max(values) if values else None


def _muted(text: str) -> bool:
    return (text or "").strip().lower().endswith("yes")


def _read(target: str) -> dict:
    address, kind = TARGETS[target]
    percent = _percent(_pactl(f"get-{kind}-volume", address))
    muted = _muted(_pactl(f"get-{kind}-mute", address))
    if percent is None:
        raise AudioError(f"Could not read the {target} volume.")
    return {"percent": percent, "muted": muted}


def state() -> dict:
    """Both levels, or an error string the page can show."""
    try:
        return {"ok": True, SPEAKER: _read(SPEAKER), MIC: _read(MIC)}
    except AudioError as exc:
        return {"ok": False, "error": str(exc)}


def set_level(target: str, percent=None, muted=None) -> dict:
    """Set one level (0-100) and/or its mute state, then return the new state."""
    if target not in TARGETS:
        return {"ok": False, "error": f"Unknown volume target {target!r}."}
    address, kind = TARGETS[target]
    try:
        if percent is not None:
            try:
                value = int(round(float(percent)))
            except (TypeError, ValueError):
                return {"ok": False,
                        "error": "The volume must be a number from 0 to 100."}
            value = max(0, min(value, 100))
            _pactl(f"set-{kind}-volume", address, f"{value}%")
        if muted is not None:
            _pactl(f"set-{kind}-mute", address, "1" if muted else "0")
        return {"ok": True, target: _read(target)}
    except AudioError as exc:
        return {"ok": False, "error": str(exc)}
