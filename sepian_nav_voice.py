#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Adam's own voice for the driving directions.

The desktop app speaks with edge-tts as ``en-GB-RyanNeural``.  The phone
has no such engine, so the server makes a small MP3 for each turn line and
the HoMo Phone app plays it.  Clips are cached by their text, so the same
turn on the same road is made once.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
from pathlib import Path

VOICE = "en-GB-RyanNeural"
RATE = "-2%"
MAX_CHARS = 240
_LOCK = threading.Lock()


def home() -> Path:
    override = os.environ.get("SEPIAN_NAVIGATION_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(os.path.expanduser("~/sepian_server_mount"))


def cache_dir() -> Path:
    return home() / "nav_voice"


def clean(text: str) -> str:
    return " ".join(str(text or "").split())[:MAX_CHARS]


def key(text: str) -> str:
    return hashlib.sha1(clean(text).encode("utf-8")).hexdigest()


def clip_path(text: str) -> Path:
    return cache_dir() / (key(text) + ".mp3")


def _make(text: str) -> None:
    import edge_tts

    path = clip_path(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")

    async def run() -> None:
        speech = edge_tts.Communicate(clean(text), VOICE, rate=RATE)
        await speech.save(str(tmp))

    try:
        asyncio.run(run())
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    os.replace(tmp, path)


def clip(text: str) -> tuple:
    """The MP3 for one line in Adam's voice: ``(bytes, "audio/mpeg")``."""
    line = clean(text)
    if not line:
        raise ValueError("a line to speak is needed")
    path = clip_path(line)
    if not path.is_file():
        with _LOCK:
            if not path.is_file():
                _make(line)
    return path.read_bytes(), "audio/mpeg"


def warm(texts) -> None:
    """Make the clips for a new route in the background, in order."""
    pending = [t for t in (clean(x) for x in texts or []) if t]
    if not pending:
        return

    def work() -> None:
        for line in pending:
            try:
                if clip_path(line).is_file():
                    continue
                clip(line)
            except Exception:
                return

    threading.Thread(target=work, name="nav-voice-warm",
                     daemon=True).start()
