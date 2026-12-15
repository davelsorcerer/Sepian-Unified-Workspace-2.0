#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hand_mouse_plugin.py - let Sepian turn your hand into the mouse.

When Sepian's person detector has recognised you, pointing at the screen moves
the pointer and a fist clicks. With nobody recognised the hand is ignored.

The work happens in plugins/hand_mouse.py, which runs as its own process so a
camera stall can never block a Sepian turn. This plugin is the switch:

    hand_mouse_on      start pointing with your hand
    hand_mouse_off     stop and let go of the button
    hand_mouse_status  is it running, and who is it waiting for
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

try:
    from sepian_plugin import SepianPlugin
except ImportError:                                   # run from the folder
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from sepian_plugin import SepianPlugin

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins" / "hand_mouse.py"
LOG = ROOT / "logs" / "hand_mouse.log"
PID_FILE = ROOT / "logs" / "hand_mouse.pid"


def live_pointer_pid():
    """The pid of a pointer started by anyone, including another Sepian."""
    try:
        pid = int(PID_FILE.read_text().strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return pid


class HandMousePlugin(SepianPlugin):
    """Runs the hand pointer, gated by the person detector."""

    def __init__(self):
        super().__init__()
        self.app = None
        self.process: subprocess.Popen | None = None

    def set_app(self, app):
        self.app = app

    def get_description(self):
        return ("Turns a recognised person's hand into the mouse pointer: "
                "point to move, close the hand to click. Only active while "
                "the person detector recognises someone.")

    def get_commands(self):
        return ["hand_mouse_on", "hand_mouse_off", "hand_mouse_status"]

    # ------------------------------------------------------------------
    def _running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def _command(self) -> list:
        """The pointer command, from this plugin's configured settings.

        It follows the person detector's frames: the detector already owns
        the camera, and the webcams refuse a second reader.
        """
        config = getattr(self, "config", None) or {}
        # Camera mode: the pointer waits for the detector to hand the camera
        # over in a session (SEPIAN_HAND_SESSION_SECONDS, 5 min by default).
        command = [sys.executable, str(SCRIPT)]
        signal_file = config.get("signal_file")
        if signal_file:
            command += ["--signal", str(signal_file)]
        fps = config.get("poll_fps")
        if fps:
            command += ["--fps", str(fps)]
        return command

    def _start(self) -> dict:
        if self._running():
            return {"ok": True, "running": True, "message": "already pointing"}
        if not SCRIPT.exists():
            return {"ok": False, "error": f"{SCRIPT.name} is missing"}
        try:
            self.process = subprocess.Popen(
                self._command(), cwd=str(ROOT),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
        except OSError as exc:
            return {"ok": False, "error": f"could not start the pointer: {exc}"}
        time.sleep(0.4)
        if self.process.poll() is not None:
            other = live_pointer_pid()
            if other:
                # hand_mouse.py refuses to run twice; that is not a failure.
                return {"ok": True, "running": True,
                        "message": f"already pointing (pid {other})"}
            return {"ok": False,
                    "error": "the pointer stopped at once; see logs/hand_mouse.log"}
        return {"ok": True, "running": True,
                "message": "point with your hand; close it to click"}

    def _stop(self) -> dict:
        if not self._running():
            self.process = None
            other = live_pointer_pid()
            if other:
                # Started by another instance: stop it by its pid file.
                try:
                    os.kill(other, 15)
                except OSError:
                    pass
                for _ in range(30):
                    if live_pointer_pid() is None:
                        break
                    time.sleep(0.1)
                return {"ok": True, "running": False,
                        "message": f"stopped the pointer running as pid {other}"}
            return {"ok": True, "running": False, "message": "was not running"}
        try:
            self.process.terminate()
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
        except OSError:
            pass
        self.process = None
        return {"ok": True, "running": False, "message": "hand pointer stopped"}

    def _who(self) -> str:
        try:
            import json
            signal_file = Path(os.environ.get(
                "SEPIAN_PERSON_SIGNAL",
                "/home/davel/Sepian-Unified-Workspace/sepian_person_signal"))
            payload = json.loads(signal_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "nobody seen yet"
        if not payload.get("known"):
            return "an unrecognised face"
        return str(payload.get("name") or "someone")

    # ------------------------------------------------------------------
    def execute(self, command, args):
        command = str(command or "").strip().lower()
        if command == "hand_mouse_on":
            return self._start()
        if command == "hand_mouse_off":
            return self._stop()
        if command == "hand_mouse_status":
            # A pointer may have been started by another Sepian instance, so
            # the pid file is the truth, not just this plugin's own handle.
            from plugins import hand_session
            pid = self.process.pid if self._running() else live_pointer_pid()
            session = hand_session.read_session()
            return {"ok": True, "running": pid is not None, "pid": pid,
                    "waiting_for": self._who(), "log": str(LOG),
                    "session": ({"name": session.get("name"),
                                 "camera": session.get("camera"),
                                 "seconds_left": round(session["left"])}
                                if session else None)}
        return {"ok": False, "error": f"unknown command '{command}'",
                "available": self.get_commands()}
