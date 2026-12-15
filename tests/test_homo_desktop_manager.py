#!/usr/bin/env python3
"""tests/test_homo_desktop_manager.py - the desktop, not just a window list.

Starts a nested X server, HoMo Window Manager, the HoMo panel and two xterms,
then checks the things that make it a desktop: windows appear in the panel,
clicking a task focuses it, clicking it again minimises it, right-click closes
it, the four desktops really hide and show windows, and the panel's strut keeps
windows out of its strip along the bottom.

    ./venv/bin/python tests/test_homo_desktop_manager.py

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

DISPLAY = ":8"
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
        done = subprocess.run(["xdpyinfo"],
                              env={**os.environ, "DISPLAY": display},
                              capture_output=True, text=True)
        if done.returncode == 0:
            return True
        time.sleep(0.3)
    return False


def wait_until(condition, timeout=10.0, interval=0.2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if condition():
                return True
        except Exception:                    # a property may not exist yet
            pass
        time.sleep(interval)
    return False


def main() -> int:
    if not shutil.which("Xephyr") or not shutil.which("xterm"):
        print("SKIP: Xephyr or xterm is not installed")
        return 0
    if Path(f"/tmp/.X11-unix/X{DISPLAY.lstrip(':')}").exists():
        print(f"SKIP: display {DISPLAY} is already in use")
        return 0

    xephyr = spawn(["Xephyr", DISPLAY, "-screen", "1000x680", "-ac", "-br",
                    "-noreset"])
    processes = [xephyr]
    try:
        if not wait_for_display(DISPLAY):
            print("FAIL: the nested X server did not start")
            return 1
        os.environ["DISPLAY"] = DISPLAY

        wm_log_path = Path("/tmp/homo_wm_desktop.log")
        wm_log = open(wm_log_path, "w")
        wm = subprocess.Popen([sys.executable, "homo_wm.py",
                               "--display", DISPLAY, "--desktops", "4"],
                              env=dict(os.environ), cwd=str(BASE),
                              stdout=wm_log, stderr=subprocess.STDOUT,
                              start_new_session=True)
        processes.append(wm)

        import Xlib.display
        import Xlib.error
        from Xlib import X

        display = Xlib.display.Display(DISPLAY)
        root = display.screen().root
        atoms = {name: display.intern_atom(name) for name in
                 ("_NET_CLIENT_LIST", "_NET_ACTIVE_WINDOW",
                  "_NET_CURRENT_DESKTOP", "_NET_NUMBER_OF_DESKTOPS",
                  "_NET_WORKAREA", "_NET_WM_STATE",
                  "_NET_WM_STATE_HIDDEN", "_NET_CLOSE_WINDOW")}

        def cardinal(atom):
            prop = root.get_full_property(atoms[atom], X.AnyPropertyType)
            return prop.value[0] if prop and prop.value else None

        def windows():
            prop = root.get_full_property(atoms["_NET_CLIENT_LIST"],
                                          X.AnyPropertyType)
            return [int(w) for w in prop.value] if prop else []

        def handle(window):
            return display.create_resource_object("window", window)

        def mapped(window):
            try:
                return handle(window).get_attributes().map_state == X.IsViewable
            except Xlib.error.XError:
                return False

        def minimized(window):
            prop = handle(window).get_full_property(atoms["_NET_WM_STATE"],
                                                    X.AnyPropertyType)
            return bool(prop and atoms["_NET_WM_STATE_HIDDEN"] in prop.value)

        from homo_panel import Desktop           # noqa: E402  (needs DISPLAY)
        desktop = Desktop(DISPLAY)

        # ---------------------------------------------------------- desktops
        check("the window manager starts",
              wait_until(lambda: cardinal("_NET_NUMBER_OF_DESKTOPS") is not None),
              "no _NET_NUMBER_OF_DESKTOPS")
        check("the desktop has four desktops",
              cardinal("_NET_NUMBER_OF_DESKTOPS") == 4,
              f"{cardinal('_NET_NUMBER_OF_DESKTOPS')}")
        check("the first desktop is current",
              cardinal("_NET_CURRENT_DESKTOP") == 0,
              f"{cardinal('_NET_CURRENT_DESKTOP')}")

        # ------------------------------------------------------------- panel
        panel_log_path = Path("/tmp/homo_panel_test.log")
        panel_log = open(panel_log_path, "w")
        panel = subprocess.Popen([sys.executable, "homo_panel.py",
                                  "--display", DISPLAY, "--height", "34"],
                                 env=dict(os.environ), cwd=str(BASE),
                                 stdout=panel_log, stderr=subprocess.STDOUT,
                                 start_new_session=True)
        processes.append(panel)
        time.sleep(2.0)

        def workarea():
            prop = root.get_full_property(atoms["_NET_WORKAREA"],
                                          X.AnyPropertyType)
            return tuple(prop.value[:4]) if prop else None

        check("the panel reserves the bottom of the screen",
              wait_until(lambda: workarea() is not None
                         and workarea()[3] == 680 - 34, timeout=8.0),
              f"workarea {workarea()} for a 1000x680 screen and a 34px panel")
        check("the window manager treats the panel as a dock",
              "[wm] dock" in wm_log_path.read_text(errors="replace"))
        check("the panel is still running", panel.poll() is None,
              panel_log_path.read_text(errors="replace")[-400:])

        # ------------------------------------------------------------ xterms
        for title in ("HoMo A", "HoMo B"):
            processes.append(spawn(["xterm", "-T", title, "-e", "sleep", "300"],
                                   display=DISPLAY))
        check("two windows open",
              wait_until(lambda: len(windows()) == 2, timeout=12.0),
              f"{len(windows())} window(s)")

        first, second = windows()[0], windows()[1]

        listed = subprocess.run([sys.executable, "homo_panel.py",
                                 "--display", DISPLAY, "--self-test"],
                                env=dict(os.environ), cwd=str(BASE),
                                capture_output=True, text=True, timeout=30)
        check("the panel lists the open windows",
              listed.returncode == 0 and "windows: 2" in listed.stdout,
              listed.stdout.strip().replace("\n", " | ")[:300])
        check("the panel shows their titles",
              "HoMo A" in listed.stdout and "HoMo B" in listed.stdout,
              listed.stdout.strip().replace("\n", " | ")[:300])
        check("the panel reads the desktop set from the window manager",
              "desktops: 1/4" in listed.stdout, listed.stdout.splitlines()[0]
              if listed.stdout else "")

        # -------------------------------------------------- click a task button
        desktop.activate(first)
        check("clicking a task focuses that window",
              wait_until(lambda: cardinal("_NET_ACTIVE_WINDOW") == first,
                         timeout=6.0),
              f"active {cardinal('_NET_ACTIVE_WINDOW')} wanted {first}")

        desktop.minimize(first)
        check("clicking the focused task minimises it",
              wait_until(lambda: not mapped(first), timeout=6.0))
        check("the minimised window is marked hidden", minimized(first))
        check("the other window takes the focus",
              wait_until(lambda: cardinal("_NET_ACTIVE_WINDOW") == second,
                         timeout=6.0),
              f"active {cardinal('_NET_ACTIVE_WINDOW')}")

        desktop.activate(first)
        check("activating a minimised window restores it",
              wait_until(lambda: mapped(first) and not minimized(first),
                         timeout=6.0))

        # --------------------------------------------------------- desktops
        desktop.switch_desktop(1)
        check("the desktop switch reaches the window manager",
              wait_until(lambda: cardinal("_NET_CURRENT_DESKTOP") == 1,
                         timeout=6.0),
              f"current {cardinal('_NET_CURRENT_DESKTOP')}")
        check("windows on another desktop are hidden",
              wait_until(lambda: not mapped(first) and not mapped(second),
                         timeout=6.0))
        check("no window takes the focus on an empty desktop",
              wait_until(lambda: cardinal("_NET_ACTIVE_WINDOW") in (None, 0),
                         timeout=6.0),
              f"active {cardinal('_NET_ACTIVE_WINDOW')}")

        desktop.switch_desktop(0)
        check("coming back shows the windows again",
              wait_until(lambda: mapped(first) and mapped(second), timeout=6.0))
        check("the first desktop is current again",
              cardinal("_NET_CURRENT_DESKTOP") == 0)

        # ------------------------------------------------------------- close
        desktop.close(first)
        check("right-clicking a task closes the window",
              wait_until(lambda: len(windows()) == 1, timeout=8.0),
              f"{len(windows())} window(s) left")
        check("the panel follows the close",
              wait_until(lambda: desktop.clients() == [second], timeout=6.0),
              f"panel sees {desktop.clients()}")

        display.close()
    finally:
        for process in reversed(processes):
            try:
                process.terminate()
                process.wait(timeout=5)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass

    print()
    if results:
        print(f"{len(results)} failure(s): {', '.join(results)}")
        return 1
    print("all desktop checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
