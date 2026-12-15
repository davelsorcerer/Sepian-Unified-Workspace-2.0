#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hand_session.py - the hand-off between the person detector and the hand mouse.

There is one camera and it allows one reader. When the person detector
recognises someone it hands the camera over to the hand mouse for a session
(5 minutes by default) and stands down. When the session runs out the detector
takes the camera back, recognises again, and either starts a new session (same
person still there) or leaves the hand mouse off.

The hand-off is a small JSON file both processes read, so neither has to import
the other:

    {"name": "david", "started": 1234.5, "until": 1534.5}

    SEPIAN_HAND_SESSION          where that file lives
    SEPIAN_HAND_SESSION_SECONDS  how long a session lasts (default 300)
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

SESSION_FILE = Path(os.environ.get(
    "SEPIAN_HAND_SESSION",
    str(Path.home() / "Sepian-Unified-Workspace" / "sepian_hand_session.json")))
SESSION_SECONDS = int(os.environ.get("SEPIAN_HAND_SESSION_SECONDS", "300"))
HAND_MOUSE_PID = Path(os.environ.get(
    "SEPIAN_HAND_MOUSE_PID",
    str(Path(__file__).resolve().parent.parent / "logs" / "hand_mouse.pid")))


def start_session(name, seconds=None, path=SESSION_FILE, camera=None) -> dict:
    """Open a session for `name`; the hand mouse owns that camera until then."""
    now = time.time()
    until = now + (SESSION_SECONDS if seconds is None else float(seconds))
    payload = {"name": str(name or ""), "started": now, "until": until,
               "camera": camera}
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        temporary = str(path) + ".tmp"
        Path(temporary).write_text(json.dumps(payload), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        pass
    return payload


def read_session(path=SESSION_FILE) -> dict | None:
    """The live session, or None when there is none or it has run out."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        until = float(data["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    now = time.time()
    if now >= until:
        return None
    data["left"] = until - now
    return data


def end_session(path=SESSION_FILE) -> None:
    try:
        Path(path).unlink()
    except OSError:
        pass


def pointer_pid(pid_path=HAND_MOUSE_PID) -> int | None:
    """The pid of the running hand mouse, if there is one."""
    try:
        pid = int(Path(pid_path).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return pid


def self_test() -> int:
    import tempfile

    failures = []

    def check(name, condition, detail=""):
        print(f"[{'PASS' if condition else 'FAIL'}] {name}")
        if not condition:
            failures.append(name)
        if detail:
            print(f"        {detail}")

    path = Path(tempfile.mkdtemp()) / "session.json"
    check("no session before one starts", read_session(path) is None)

    opened = start_session("david", seconds=60, path=path)
    live = read_session(path)
    check("a session carries the recognised name",
          live is not None and live["name"] == "david",
          str(live and live["name"]))
    check("a session counts down",
          live is not None and 55 < live["left"] <= 60,
          f"{live and round(live['left'], 1)}s left")
    check("the session last the configured time",
          abs(opened["until"] - opened["started"] - 60) < 0.01)

    start_session("david", seconds=-1, path=path)
    check("an expired session is not live", read_session(path) is None)

    start_session("david", seconds=60, path=path)
    end_session(path)
    check("ending a session clears it", read_session(path) is None)

    path.write_text("not json", encoding="utf-8")
    check("a damaged session file reads as no session",
          read_session(path) is None)

    pid_file = Path(tempfile.mkdtemp()) / "pointer.pid"
    check("no pointer pid when the file is missing",
          pointer_pid(pid_file) is None)
    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    check("the pointer pid is read back", pointer_pid(pid_file) == os.getpid())
    pid_file.write_text("999999", encoding="utf-8")
    check("a dead pid is not a running pointer", pointer_pid(pid_file) is None)

    print()
    if failures:
        print(f"{len(failures)} failure(s): {', '.join(failures)}")
        return 1
    print("all hand session checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(self_test())
