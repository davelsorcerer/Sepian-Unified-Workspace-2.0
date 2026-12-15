#!/usr/bin/env python3
"""Integration test for homo_wm.py.

Starts its own nested X server (Xephyr), the window manager, and two xterms,
then drives them with real X input: drag a title bar, drag the resize corner,
Alt+Tab, and a _NET_CLOSE_WINDOW request. Everything is cleaned up at the end,
so the machine's own session is untouched.

    ./venv/bin/python tests/test_homo_wm.py

Needs Xephyr and xterm; skips (exit 0) if either is missing.
"""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(BASE)

DISPLAY = ":9"
os.environ["HOMO_WM_DEBUG"] = "1"
results = []


def check(name, condition, detail=""):
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        results.append(name)
    if detail:
        print(f"        {detail}")


def spawn(command, display=None):
    env = dict(os.environ)
    if display:
        env["DISPLAY"] = display
    return subprocess.Popen(command, env=env, cwd=str(BASE),
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True)


def wait_for_display(display, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        done = subprocess.run(["xdpyinfo"], env={**os.environ, "DISPLAY": display},
                              capture_output=True, text=True)
        if done.returncode == 0:
            return True
        time.sleep(0.3)
    return False


def main() -> int:
    if not shutil.which("Xephyr") or not shutil.which("xterm"):
        print("SKIP: Xephyr or xterm is not installed")
        return 0
    if Path(f"/tmp/.X11-unix/X{DISPLAY.lstrip(':')}").exists():
        print(f"SKIP: display {DISPLAY} is already in use")
        return 0

    xephyr = spawn(["Xephyr", DISPLAY, "-screen", "1024x700", "-ac", "-br",
                    "-noreset"])
    processes = [xephyr]
    try:
        if not wait_for_display(DISPLAY):
            print("FAIL: the nested X server did not start")
            return 1
        wm_log = open("/tmp/homo_wm_test.log", "w")
        wm = subprocess.Popen([sys.executable, "homo_wm.py", "--display", DISPLAY],
                              env=dict(os.environ), cwd=str(BASE),
                              stdout=wm_log, stderr=subprocess.STDOUT,
                              start_new_session=True)
        processes.append(wm)
        time.sleep(1.5)

        import Xlib.display
        from Xlib import X
        from Xlib import XK
        from Xlib.ext import xtest
        from Xlib.protocol import event as xevent

        d = Xlib.display.Display(DISPLAY)
        root = d.screen().root

        def client_list():
            prop = root.get_full_property(d.intern_atom("_NET_CLIENT_LIST"),
                                          X.AnyPropertyType)
            return [int(v) for v in (prop.value if prop else [])]

        def active():
            prop = root.get_full_property(d.intern_atom("_NET_ACTIVE_WINDOW"),
                                          X.AnyPropertyType)
            return int(prop.value[0]) if prop and prop.value else 0

        processes.append(spawn(["xterm", "-T", "one", "-geometry", "70x20+80+90"],
                               DISPLAY))
        time.sleep(2.5)
        processes.append(spawn(["xterm", "-T", "two", "-geometry", "60x16+520+140"],
                               DISPLAY))

        deadline = time.time() + 12
        while time.time() < deadline and len(client_list()) < 2:
            time.sleep(0.2)
        clients = client_list()
        check("both windows are managed", len(clients) == 2, str(clients))
        if len(clients) < 2:
            return 1

        check("the WM names itself",
              root.get_full_property(
                  d.intern_atom("_NET_SUPPORTING_WM_CHECK"),
                  X.AnyPropertyType) is not None)

        framed = 0
        for cid in clients:
            window = d.create_resource_object("window", cid)
            geom = window.get_geometry()
            parent = window.query_tree().parent
            pgeom = parent.get_geometry()
            if (parent.id != root.id and pgeom.width >= geom.width
                    and pgeom.height >= geom.height):
                framed += 1
        check("every window sits inside a frame", framed == 2, f"{framed}/2")

        first = d.create_resource_object("window", clients[0])
        frame = first.query_tree().parent
        before = frame.get_geometry()

        xtest.fake_input(d, X.MotionNotify, x=before.x + 40, y=before.y + 10)
        d.sync()
        time.sleep(0.3)
        xtest.fake_input(d, X.ButtonPress, 1)
        d.sync()
        time.sleep(0.2)
        for step in range(1, 7):
            xtest.fake_input(d, X.MotionNotify, x=before.x + 40 + 20 * step,
                             y=before.y + 10 + 12 * step)
            d.sync()
            time.sleep(0.06)
        xtest.fake_input(d, X.ButtonRelease, 1)
        d.sync()
        time.sleep(0.5)
        after = frame.get_geometry()
        moved = (after.x - before.x, after.y - before.y)
        check("dragging the title bar moves the window",
              moved[0] > 100 and moved[1] > 60, str(moved))

        full = frame.get_geometry()
        # the resize grip sits on the title bar, left of the close button
        xtest.fake_input(d, X.MotionNotify, x=full.x + full.width - 33,
                         y=full.y + 12)
        d.sync()
        time.sleep(0.3)
        xtest.fake_input(d, X.ButtonPress, 1)
        d.sync()
        time.sleep(0.15)
        for step in range(1, 5):
            xtest.fake_input(d, X.MotionNotify,
                             x=full.x + full.width - 5 + 18 * step,
                             y=full.y + full.height - 5 + 12 * step)
            d.sync()
            time.sleep(0.06)
        xtest.fake_input(d, X.ButtonRelease, 1)
        d.sync()
        time.sleep(0.5)
        resized = frame.get_geometry()
        grown = (resized.width - full.width, resized.height - full.height)
        check("dragging the resize grip resizes the window",
              grown[0] > 40 and grown[1] > 25, str(grown))

        before_active = active()
        alt = d.keysym_to_keycode(XK.string_to_keysym("Alt_L"))
        tab = d.keysym_to_keycode(XK.string_to_keysym("Tab"))
        xtest.fake_input(d, X.KeyPress, alt)
        d.sync()
        time.sleep(0.05)
        xtest.fake_input(d, X.KeyPress, tab)
        d.sync()
        time.sleep(0.05)
        xtest.fake_input(d, X.KeyRelease, tab)
        d.sync()
        time.sleep(0.1)
        xtest.fake_input(d, X.KeyRelease, alt)
        d.sync()
        time.sleep(0.5)
        check("Alt+Tab changes the active window",
              active() not in (0, before_active),
              f"{hex(before_active)} -> {hex(active())}")

        message = xevent.ClientMessage(
            window=first, client_type=d.intern_atom("_NET_CLOSE_WINDOW"),
            data=(32, [0, 1, 0, 0, 0]))
        root.send_event(message, event_mask=(X.SubstructureRedirectMask
                                             | X.SubstructureNotifyMask))
        d.sync()
        deadline = time.time() + 8
        while time.time() < deadline and len(client_list()) >= len(clients):
            time.sleep(0.2)
        check("a close request removes the window",
              len(client_list()) == len(clients) - 1, str(client_list()))

        check("the window manager is still running", wm.poll() is None,
              f"exit={wm.poll()}")
    finally:
        try:
            print("--- window manager log ---")
            print(Path("/tmp/homo_wm_test.log").read_text()[-2000:])
        except OSError:
            pass
        for process in reversed(processes):
            try:
                process.terminate()
            except Exception:
                pass
        time.sleep(0.5)
        for process in reversed(processes):
            try:
                process.kill()
            except Exception:
                pass

    print()
    if results:
        print(f"{len(results)} failure(s): {', '.join(results)}")
        return 1
    print("all window manager checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
