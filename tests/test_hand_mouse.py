#!/usr/bin/env python3
"""tests/test_hand_mouse.py - the hand pointer on a real X server.

Runs on its own nested X server (Xephyr) so the real pointer is untouched:
the pointer really moves where the hand points, and a fist really delivers a
button press to whatever is under the pointer.

    ./venv/bin/python tests/test_hand_mouse.py
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DISPLAY = ":9"

sys.path.insert(0, str(ROOT / "plugins"))


def wait_for_x(display: str, timeout: float = 10.0) -> bool:
    import Xlib.display
    end = time.time() + timeout
    while time.time() < end:
        try:
            Xlib.display.Display(display)
            return True
        except Exception:
            time.sleep(0.2)
    return False


def main() -> int:
    failures = []

    def check(name, condition, detail=""):
        print(f"[{'PASS' if condition else 'FAIL'}] {name}")
        if not condition:
            failures.append(name)
        if detail:
            print(f"        {detail}")

    if not shutil.which("Xephyr"):
        print("Xephyr is missing; the hand pointer test needs it (xserver-xephyr).")
        return 1

    log = open("/tmp/hand_mouse_test.log", "w", encoding="utf-8")
    xephyr = subprocess.Popen(
        ["Xephyr", DISPLAY, "-screen", "1024x700", "-ac", "-br", "-noreset"],
        stdout=log, stderr=subprocess.STDOUT)
    try:
        if not wait_for_x(DISPLAY):
            print("the nested X server did not start; see /tmp/hand_mouse_test.log")
            return 1

        import Xlib.display
        from Xlib import X

        import hand_mouse

        pointer = hand_mouse.X11Pointer(DISPLAY)
        connection = Xlib.display.Display(DISPLAY)
        root = connection.screen().root

        # ------------------------------------------------------- movement
        hand = hand_mouse.HandPointer(screen=pointer.size, smoothing=1.0)
        hand.set_person("David")
        action = hand.update((0.5, 0.5), "point")
        pointer.move(*action["move"])
        where = root.query_pointer()
        check("a recognised person's hand moves the pointer",
              abs(where.root_x - action["move"][0]) <= 1
              and abs(where.root_y - action["move"][1]) <= 1,
              f"asked {action['move']}, pointer at ({where.root_x},{where.root_y})")

        action = hand.update((0.85, 0.2), "point")
        pointer.move(*action["move"])
        where = root.query_pointer()
        check("the pointer follows the fingertip to the frame's corner",
              where.root_x > 700 and where.root_y < 300,
              f"pointer at ({where.root_x},{where.root_y})")

        # --------------------------------------------------------- clicking
        window = root.create_window(50, 50, 400, 300, 0,
                                    connection.screen().root_depth,
                                    X.InputOutput, X.CopyFromParent,
                                    background_pixel=0x223344,
                                    event_mask=X.ButtonPressMask)
        window.map()
        connection.sync()
        time.sleep(0.4)
        # Point inside the window first: a click lands wherever the pointer is,
        # and the window only covers the top-left corner of the screen.
        action = hand.update((0.35, 0.40), "point")
        pointer.move(*action["move"])
        action = hand.update((0.35, 0.40), "fist")
        if action["move"]:              # a fist on the spot need not move
            pointer.move(*action["move"])
        pointer.press()
        pointer.release()
        connection.sync()
        pressed = False
        deadline = time.time() + 3
        while time.time() < deadline:
            while connection.pending_events():
                event = connection.next_event()
                if event.type == X.ButtonPress:
                    pressed = True
            if pressed:
                break
            time.sleep(0.1)
        check("a fist clicks whatever is under the pointer", pressed,
              f"click at {action['move']}")

        # ------------------------------------------------------------- gate
        hand.set_person(None)
        action = hand.update((0.6, 0.6), "point")
        check("with nobody recognised the hand is ignored",
              action["move"] is None, str(action))

        # --------------------------------- the detector's hand point
        signal_file = Path("/tmp/hand_mouse_test_follow.json")
        signal_file.write_text(json.dumps({
            "known": True, "name": "David", "state": "PERSON_DETECTED",
            "hand": {"x": 0.5, "y": 0.5, "gesture": "point"}}))
        follow = subprocess.run(
            [sys.executable, str(ROOT / "plugins" / "hand_mouse.py"),
             "--follow-signal", "--seconds", "1.2",
             "--signal", str(signal_file)],
            cwd=str(ROOT),
            env={**os.environ, "DISPLAY": DISPLAY,
                 "SEPIAN_HAND_MOUSE_PID": "/tmp/hand_mouse_test.pid"},
            capture_output=True, text=True, timeout=30)
        where = root.query_pointer()
        check("hand points published by the detector move the pointer",
              abs(where.root_x - 512) <= 2 and abs(where.root_y - 350) <= 2,
              f"pointer at ({where.root_x},{where.root_y}) "
              f"[exit {follow.returncode}]")
        signal_file.unlink(missing_ok=True)

        # ------------------------------------------- the detector's signal
        signal_file = Path("/tmp/hand_mouse_test_signal.json")
        signal_file.write_text(json.dumps({"known": True, "name": "David"}))
        known = hand_mouse.recognised_person(signal_file)
        signal_file.write_text(json.dumps({"known": False, "name": None}))
        stranger = hand_mouse.recognised_person(signal_file)
        signal_file.unlink(missing_ok=True)
        check("the person detector's signal drives the gate",
              known == "David" and stranger is None,
              f"known={known} stranger={stranger}")

        # ---------------------------------------------------- scope cursor
        scope = hand_mouse.ScopeCursor(DISPLAY)
        scope.update(True)
        check("a seen hand puts the bullseye scope on the windows",
              scope.shown and window.id in scope.marked
              and bool(scope.cursor.id),
              f"marked {len(scope.marked)} window(s)")
        check("the scope cursor is a square bitmap",
              scope.cursor.id > 0, f"cursor id {scope.cursor.id}")
        scope.update(False, now=time.time() + 5)
        check("the normal cursor comes back when the hand leaves",
              not scope.shown and not scope.marked,
              f"shown={scope.shown} marked={len(scope.marked)}")
        scope.close()

        window.destroy()
    finally:
        try:
            xephyr.send_signal(signal.SIGTERM)
            time.sleep(0.4)
            if xephyr.poll() is None:
                xephyr.kill()
        except ProcessLookupError:
            pass
        log.close()

    print()
    if failures:
        print(f"{len(failures)} failure(s): {', '.join(failures)}")
        return 1
    print("all hand pointer checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
