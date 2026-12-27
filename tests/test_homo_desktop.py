#!/usr/bin/env python3
"""tests/test_homo_desktop.py - the desktop shell itself.

Checks the parts that make HoMo Sepian Manager the desktop shell:
the system menus along the top, only HoMo plugins on offer, the greeter covering
the whole screen, and the manager opening full screen under homo_wm.

Runs on its own nested X server (Xephyr), so the real session is untouched:

    ./venv/bin/python tests/test_homo_desktop.py
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DISPLAY = ":7"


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


def menu_labels(menu) -> list[str]:
    labels = []
    for index in range(menu.index("end") + 1):
        if menu.type(index) == "separator":
            labels.append("---")
        else:
            labels.append(menu.entrycget(index, "label"))
    return labels


def main() -> int:
    failures = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        print(f"[{'PASS' if condition else 'FAIL'}] {name}")
        if not condition:
            failures.append(name)
        if detail:
            print(f"        {detail}")

    if not shutil.which("Xephyr"):
        print("SKIP: Xephyr is missing; the desktop test needs it (xserver-xephyr).")
        return 0

    log = Path("/tmp/homo_desktop_test.log").open("w", encoding="utf-8")
    xephyr = subprocess.Popen(
        ["Xephyr", DISPLAY, "-screen", "1280x800", "-ac", "-br", "-noreset"],
        stdout=log, stderr=subprocess.STDOUT)
    wm = None
    try:
        if not wait_for_x(DISPLAY):
            print("the nested X server did not start; see /tmp/homo_desktop_test.log")
            return 1
        os.environ["DISPLAY"] = DISPLAY

        import tkinter as tk
        sys.path.insert(0, str(ROOT))
        import homo_sepian_manager as app_module
        import homo_greeter as greeter_module

        # ---------------------------------------------------------- menus
        window = app_module.Manager(kiosk=False)
        window.withdraw()
        window.update()
        bar = window.nametowidget(window["menu"])
        top = menu_labels(bar)
        check("the desktop has system menus along the top",
              top[:4] == ["Sepian", "Plugins", "Settings", "Session"], str(top))

        plugin_labels = menu_labels(window.plugins_menu)
        check("the Plugins menu lists the HoMo plugins",
              plugin_labels[:6] == ["HoMo Browser", "HoMo Coder", "HoMo Gary",
                                    "HoMo Heal", "HoMo Tunes", "HoMo Vision"],
              str(plugin_labels))
        check("only HoMo plugins launch from the desktop",
              not any(name in plugin_labels for name in ("Sepian Web", "File Roller")),
              str(plugin_labels))
        check("the Plugins menu ends with the plugin settings",
              plugin_labels[-1] == "Plugin settings…", str(plugin_labels))

        window.show("sound")
        window.update()
        sink_choices = window.sound_widgets["sink"]["combo"].cget("values")
        mic_choices = window.sound_widgets["source"]["combo"].cget("values")
        check("the Sound page offers output devices", bool(sink_choices),
              str(sink_choices)[:90])
        check("the Sound page offers input devices", bool(mic_choices),
              str(mic_choices)[:90])
        window.show("sepian")
        settings = bar.nametowidget(bar.entrycget(2, "menu"))
        check("Settings reaches display, network, sound and services",
              menu_labels(settings)[:4] == ["Display", "Network", "Sound",
                                            "Services"],
              str(menu_labels(settings)))
        session = bar.nametowidget(bar.entrycget(3, "menu"))
        check("the Session menu can lock the screen",
              "Lock screen" in menu_labels(session), str(menu_labels(session)))
        sepian = bar.nametowidget(bar.entrycget(0, "menu"))
        check("the Sepian menu starts and stops Sepian",
              {"Start Sepian", "Stop Sepian"} <= set(menu_labels(sepian)),
              str(menu_labels(sepian)))
        window.destroy()

        # -------------------------------------------------- greeter coverage
        greeter = greeter_module.Greeter()
        greeter.update()
        width, height = greeter.winfo_width(), greeter.winfo_height()
        screen_w, screen_h = greeter.winfo_screenwidth(), greeter.winfo_screenheight()
        check("the greeter covers the whole screen before any WM exists",
              (width, height) == (screen_w, screen_h),
              f"{width}x{height} on a {screen_w}x{screen_h} screen")
        greeter.destroy()

        # ---------------------------------------- the manager as the desktop
        wm = subprocess.Popen([sys.executable, str(ROOT / "homo_wm.py")],
                              stdout=log, stderr=subprocess.STDOUT)
        time.sleep(1.5)
        desktop = app_module.Manager(kiosk=True)
        deadline = time.time() + 8
        size = (0, 0)
        while time.time() < deadline:
            desktop.update()
            # Measure the real X window: winfo on a window with a menubar
            # reports the menu-less interior, not what is on screen.
            import Xlib.display as xdisplay
            connection = xdisplay.Display(DISPLAY)
            root = connection.screen().root
            for frame in root.query_tree().children:
                for child in frame.query_tree().children:
                    try:
                        name = child.get_wm_name()
                    except Exception:
                        continue
                    if name == "HoMo Sepian Manager":
                        geometry = child.get_geometry()
                        size = (geometry.width, geometry.height)
            connection.close()
            if size == (1280, 800):
                break
            time.sleep(0.3)
        check("the desktop fills the screen under the window manager",
              size == (1280, 800), f"{size[0]}x{size[1]} on a 1280x800 screen")
        # The Preview screen shows the frame the detector publishes.
        fake_preview = Path("/tmp") / f"homo_preview_test_{os.getpid()}.png"
        app_module.tk.PhotoImage(master=desktop, width=64, height=48).write(
            str(fake_preview), format="png")
        real_preview = app_module.PREVIEW_FILE
        app_module.PREVIEW_FILE = fake_preview
        desktop.show("preview")
        desktop.refresh_preview()
        check("the preview screen loads the detector's frame",
              desktop.preview_image is not None
              and int(desktop.preview_image.width()) == 64,
              str(desktop.preview_image))
        check("the preview screen reports the live frame",
              "live" in desktop.preview_source.cget("text"),
              desktop.preview_source.cget("text"))
        app_module.PREVIEW_FILE = real_preview
        fake_preview.unlink(missing_ok=True)

        desktop.destroy()

        check("the window manager survived the desktop",
              wm.poll() is None)
    finally:
        for process in (wm, xephyr):
            if process and process.poll() is None:
                process.send_signal(signal.SIGTERM)
        time.sleep(0.5)
        for process in (wm, xephyr):
            if process and process.poll() is None:
                process.kill()
        log.close()

    print()
    if failures:
        print(f"{len(failures)} failure(s): {', '.join(failures)}")
        return 1
    print("all desktop checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
