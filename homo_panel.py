#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_panel.py - the HoMo desktop panel.

The bar along the bottom of the HoMo desktop: the HoMo menu, a button for
every open window, the four desktops, and the clock. It is a real EWMH panel,
so it talks to HoMo Window Manager (homo_wm.py) through the same properties
and messages every other desktop uses:

    _NET_CLIENT_LIST        the windows to put in the bar
    _NET_CLIENT_LIST        click a button  -> _NET_ACTIVE_WINDOW
    _NET_WM_STATE_HIDDEN    click the active button again -> minimise
    _NET_CLOSE_WINDOW       right-click a button -> close
    _NET_CURRENT_DESKTOP    the desktop buttons
    _NET_WM_STRUT_PARTIAL   tells the window manager to keep windows clear

Run it after the window manager:

    ./venv/bin/python homo_panel.py

    ./venv/bin/python homo_panel.py --self-test    # print what the bar sees
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

import tkinter as tk
from tkinter import messagebox

import Xlib.display
import Xlib.error
from Xlib import X
from Xlib import Xatom as XA
from Xlib.protocol import event as xevent

ROOT = Path(__file__).resolve().parent

BG = "#0d1016"
PANEL = "#151b26"
PANEL_EDGE = "#222a38"
ACCENT = "#5fc8ff"
TEXT = "#e6e8ee"
MUTED = "#8b94a7"
DANGER = "#c4483f"

ATOM_NAMES = (
    "_NET_CLIENT_LIST", "_NET_ACTIVE_WINDOW", "_NET_CLOSE_WINDOW",
    "_NET_CURRENT_DESKTOP", "_NET_NUMBER_OF_DESKTOPS", "_NET_WM_DESKTOP",
    "_NET_WM_STATE", "_NET_WM_STATE_HIDDEN", "_NET_WM_NAME",
    "_NET_WM_WINDOW_TYPE", "_NET_WM_WINDOW_TYPE_DOCK",
    "_NET_WM_STRUT_PARTIAL", "UTF8_STRING", "WM_NAME",
)


class Desktop:
    """The X side of the panel: what is open, focus, desktops."""

    def __init__(self, display_name: str | None = None):
        self.display = Xlib.display.Display(display_name)
        self.root = self.display.screen().root
        self.screen = self.display.screen()
        self.atoms = {name: self.display.intern_atom(name)
                      for name in ATOM_NAMES}
        # windows close under us all the time; a reply must not kill the bar
        self.display.set_error_handler(lambda *args: None)

    # -------------------------------------------------------------- read
    @staticmethod
    def _cardinal(prop) -> int | None:
        if not prop or not prop.value:
            return None
        value = prop.value[0]
        return int(value) if not isinstance(value, (bytes, str)) else None

    def clients(self) -> list[int]:
        try:
            prop = self.root.get_full_property(
                self.atoms["_NET_CLIENT_LIST"], X.AnyPropertyType)
        except Xlib.error.XError:
            return []
        return [int(window) for window in prop.value] if prop else []

    def active(self) -> int | None:
        prop = self.root.get_full_property(self.atoms["_NET_ACTIVE_WINDOW"],
                                           X.AnyPropertyType)
        return self._cardinal(prop)

    def current_desktop(self) -> int:
        prop = self.root.get_full_property(self.atoms["_NET_CURRENT_DESKTOP"],
                                           X.AnyPropertyType)
        return self._cardinal(prop) or 0

    def desktop_count(self) -> int:
        prop = self.root.get_full_property(
            self.atoms["_NET_NUMBER_OF_DESKTOPS"], X.AnyPropertyType)
        return self._cardinal(prop) or 1

    def window_desktop(self, window: int) -> int:
        try:
            handle = self.display.create_resource_object("window", window)
            prop = handle.get_full_property(self.atoms["_NET_WM_DESKTOP"],
                                            X.AnyPropertyType)
        except Xlib.error.XError:
            return 0
        return self._cardinal(prop) or 0

    def title(self, window: int) -> str:
        try:
            handle = self.display.create_resource_object("window", window)
            prop = handle.get_full_property(self.atoms["_NET_WM_NAME"],
                                            self.atoms["UTF8_STRING"])
            if prop and prop.value:
                raw = prop.value
                name = raw.decode("utf-8", "replace") if isinstance(raw, bytes) \
                    else str(raw)
                if name.strip():
                    return name.strip()[:48]
            name = handle.get_wm_name()
            return str(name).strip()[:48] if name else "(untitled)"
        except Xlib.error.XError:
            return "(gone)"

    def minimized(self, window: int) -> bool:
        try:
            handle = self.display.create_resource_object("window", window)
            prop = handle.get_full_property(self.atoms["_NET_WM_STATE"],
                                            X.AnyPropertyType)
        except Xlib.error.XError:
            return False
        return bool(prop and self.atoms["_NET_WM_STATE_HIDDEN"] in prop.value)

    # ------------------------------------------------------------- write
    def _message(self, window: int, kind: str, data: list) -> None:
        message = xevent.ClientMessage(
            window=self.display.create_resource_object("window", window),
            client_type=self.atoms[kind], data=(32, data))
        self.root.send_event(message, event_mask=(X.SubstructureRedirectMask
                                                  | X.SubstructureNotifyMask))
        self.display.flush()

    def activate(self, window: int) -> None:
        self._message(window, "_NET_ACTIVE_WINDOW", [2, X.CurrentTime, 0, 0, 0])

    def close(self, window: int) -> None:
        self._message(window, "_NET_CLOSE_WINDOW", [X.CurrentTime, 2, 0, 0, 0])

    def minimize(self, window: int) -> None:
        self._message(window, "_NET_WM_STATE",
                      [1, self.atoms["_NET_WM_STATE_HIDDEN"], 2, 1, 0])

    def switch_desktop(self, index: int) -> None:
        self._message(self.root.id, "_NET_CURRENT_DESKTOP", [index, 0, 0, 0, 0])

    def toplevel_chain(self, window: int) -> list[int]:
        """The window and its ancestors up to the root.

        Tk's `winfo_id()` is the inner window of a toplevel, and the window the
        manager actually maps is its ancestor, so the strut has to be set on
        the chain rather than on the inner window alone.
        """
        ids = []
        try:
            handle = self.display.create_resource_object("window", window)
        except Xlib.error.XError:
            return ids
        for _ in range(4):
            ids.append(handle.id)
            try:
                parent = handle.query_tree().parent
            except Xlib.error.XError:
                break
            if parent is None or parent.id == self.root.id:
                break
            handle = parent
        return ids

    def reserve_strut(self, windows, height: int) -> None:
        """Reserve `height` at the bottom so windows are never hidden by the bar."""
        partial = [0, 0, 0, height,          # left, right, top, bottom
                   0, 0, 0, 0,               # left start/end y, right …
                   0, 0,                     # top start/end x
                   0, self.screen.width_in_pixels]  # bottom start/end x
        if isinstance(windows, int):
            windows = [windows]
        for window in windows:
            try:
                handle = self.display.create_resource_object("window", window)
                handle.change_property(self.atoms["_NET_WM_STRUT_PARTIAL"],
                                       XA.CARDINAL, 32, partial)
            except Xlib.error.XError:
                pass
        self.display.flush()


class DesktopBar:
    """The panel window and its buttons."""

    POLL_MS = 400

    def __init__(self, display_name: str | None = None, height: int = 34,
                 desktops: int | None = None):
        self.desktop = Desktop(display_name)
        self.height = height
        self.desktops = desktops or self.desktop.desktop_count()
        self.window_buttons: dict[int, tk.Button] = {}
        self.desktop_buttons: dict[int, tk.Button] = {}
        self._signature = None

        self.root = tk.Tk()
        self.root.title("HoMo Panel")
        self.root.configure(bg=PANEL)
        try:
            # A dock: the window manager maps it without a frame and above
            # the windows, and reads its strut.
            self.root.wm_attributes("-type", "dock")
        except tk.TclError:
            pass
        screen_w = self.desktop.screen.width_in_pixels
        screen_h = self.desktop.screen.height_in_pixels
        self.screen_w = screen_w
        self.screen_h = screen_h
        # Withdraw while building: Tk maps a toplevel on its first idle pass,
        # and a panel that is already mapped at 1x1 stays 1x1 because the
        # manager has no frame to resize it.
        self.root.withdraw()
        self.root.geometry(f"{screen_w}x{height}+0+{screen_h - height}")
        self.root.resizable(False, False)
        self._build()

    # ------------------------------------------------------------- layout
    def _build(self):
        bar = tk.Frame(self.root, bg=PANEL, height=self.height)
        bar.pack(fill="both", expand=True)
        bar.pack_propagate(False)

        menu = tk.Button(bar, text="  HoMo  ", bg=PANEL_EDGE, fg=ACCENT,
                         bd=0, relief="flat", font=("TkDefaultFont", 9, "bold"),
                         activebackground=ACCENT, activeforeground=BG,
                         command=self.open_menu)
        menu.pack(side="left", padx=(6, 8), pady=5)

        clock = tk.Label(bar, text="", bg=PANEL, fg=MUTED,
                         font=("TkDefaultFont", 9))
        clock.pack(side="right", padx=(8, 14))
        self.clock = clock

        task_area = tk.Frame(bar, bg=PANEL)
        task_area.pack(side="left", fill="both", expand=True)
        self.tasks = tk.Frame(task_area, bg=PANEL)
        self.tasks.pack(side="left", fill="both", expand=True)

        self.desktop_area = tk.Frame(bar, bg=PANEL)
        self.desktop_area.pack(side="right", padx=6)
        for index in range(self.desktops):
            button = tk.Button(
                self.desktop_area, text=str(index + 1), width=3, bd=0,
                relief="flat", bg=PANEL, fg=MUTED,
                activebackground=PANEL_EDGE, activeforeground=TEXT,
                font=("TkDefaultFont", 9, "bold"),
                command=lambda i=index: self.switch_desktop(i))
            button.pack(side="left", padx=1)
            self.desktop_buttons[index] = button

        # No <Destroy> handler: Tk delivers that to the toplevel binding for
        # every child too, so destroying a task button would end the panel.

    # -------------------------------------------------------------- state
    def state(self) -> dict:
        active = self.desktop.active()
        current = self.desktop.current_desktop()
        windows = []
        for window in self.desktop.clients():
            windows.append({
                "id": window,
                "title": self.desktop.title(window),
                "desktop": self.desktop.window_desktop(window),
                "active": window == active,
                "minimized": self.desktop.minimized(window),
            })
        return {"windows": windows, "active": active,
                "current_desktop": current, "desktops": self.desktops}

    def _signature_of(self, state: dict):
        return (state["current_desktop"],
                tuple((w["id"], w["title"], w["desktop"], w["active"],
                       w["minimized"]) for w in state["windows"]))

    # ------------------------------------------------------------ actions
    def activate(self, window: int) -> None:
        self.desktop.activate(window)
        self.refresh(force=True)

    def minimize(self, window: int) -> None:
        self.desktop.minimize(window)
        self.refresh(force=True)

    def close(self, window: int) -> None:
        self.desktop.close(window)
        self.refresh(force=True)

    def switch_desktop(self, index: int) -> None:
        self.desktop.switch_desktop(index)
        self.refresh(force=True)

    def toggle(self, window: int) -> None:
        """A click on a task button: focus it, or minimise it if it has focus."""
        if self.desktop.active() == window:
            self.minimize(window)
        else:
            self.activate(window)

    # ------------------------------------------------------------- refresh
    def refresh(self, force: bool = False) -> dict:
        state = self.state()
        signature = self._signature_of(state)
        if force or signature != self._signature:
            self._signature = signature
            self._rebuild_tasks(state)
            self._paint_desktops(state)

        for index, button in self.desktop_buttons.items():
            on = index == state["current_desktop"]
            button.configure(bg=ACCENT if on else PANEL,
                             fg=BG if on else MUTED)
        self.clock.configure(text=time.strftime("%a %d %b  %H:%M"))
        return state

    def _rebuild_tasks(self, state: dict) -> None:
        for child in self.tasks.winfo_children():
            child.destroy()
        self.window_buttons = {}
        active = state["active"]
        for window in state["windows"]:
            elsewhere = window["desktop"] != state["current_desktop"]
            minimized = window["minimized"]
            if window["active"]:
                background, foreground = ACCENT, BG
            elif elsewhere or minimized:
                background, foreground = PANEL, MUTED
            else:
                background, foreground = PANEL_EDGE, TEXT
            label = window["title"]
            if elsewhere and not minimized:
                label = f"{label}  ·  {window['desktop'] + 1}"
            if minimized:
                label = f"({label})"
            button = tk.Button(
                self.tasks, text=label[:34], bg=background, fg=foreground,
                bd=0, relief="flat", anchor="w", padx=10,
                activebackground=PANEL_EDGE, activeforeground=TEXT,
                font=("TkDefaultFont", 9,
                      "bold" if window["id"] == active else "normal"),
                command=lambda w=window["id"]: self.toggle(w))
            button.pack(side="left", padx=2, pady=5)
            button.bind("<Button-3>",
                        lambda _event, w=window["id"]: self.close(w))
            self.window_buttons[window["id"]] = button

    def _paint_desktops(self, state: dict) -> None:
        # A window on another desktop is not a task here, but the count is
        # worth showing: the desktop button carries it as a dot.
        elsewhere: dict[int, int] = {}
        for window in state["windows"]:
            if window["desktop"] != state["current_desktop"]:
                elsewhere[window["desktop"]] = elsewhere.get(window["desktop"], 0) + 1
        for index, button in self.desktop_buttons.items():
            text = str(index + 1)
            if elsewhere.get(index):
                text += "•"
            button.configure(text=text)

    # --------------------------------------------------------------- menu
    def open_menu(self) -> None:
        menu = tk.Menu(self.root, tearoff=0, bg=PANEL, fg=TEXT,
                       activebackground=ACCENT, activeforeground=BG)
        menu.add_command(label="HoMo Sepian Manager",
                         command=lambda: self.launch(
                             ROOT / "launch_homo_sepian_manager.sh"))
        menu.add_command(label="Sepian screen",
                         command=lambda: self.launch(ROOT / "homo_sepian_view.sh"))
        menu.add_command(label="Lock screen", command=self.lock)
        menu.add_separator()
        for script in sorted(ROOT.glob("launch_homo_*.sh")):
            if script.name == "launch_homo_sepian_manager.sh":
                continue
            menu.add_command(label=script.stem.replace("launch_homo_", "")
                             .replace("_", " "),
                             command=lambda p=script: self.launch(p))
        menu.add_separator()
        menu.add_command(label="Open a terminal",
                         command=lambda: subprocess.Popen(["xterm"]))
        menu.add_separator()
        menu.add_command(label="Log out", command=self.log_out)
        menu.add_command(label="Restart", command=self.restart)
        menu.add_command(label="Shut down", command=self.shutdown)
        menu.add_separator()
        menu.add_command(label="Quit the panel", command=self.root.destroy)
        try:
            menu.tk_popup(self.root.winfo_pointerx(),
                          self.root.winfo_pointery() - 10)
        finally:
            menu.grab_release()

    def lock(self) -> None:
        greeter = ROOT / "homo_greeter.py"
        if greeter.exists():
            try:
                subprocess.Popen([sys.executable, str(greeter), "--lock"],
                                 cwd=str(ROOT), start_new_session=True)
            except OSError as exc:
                messagebox.showerror("HoMo Panel", str(exc), parent=self.root)

    def log_out(self) -> None:
        """End this session; the display manager takes the screen back."""
        session_id = os.environ.get("XDG_SESSION_ID")
        if session_id:
            subprocess.Popen(["loginctl", "terminate-session", session_id])
            return
        # Started from a tty: the session is the manager, so close it.
        subprocess.Popen(["pkill", "-f", "homo_sepian_manager.py"])

    def restart(self) -> None:
        subprocess.Popen(["systemctl", "reboot"])

    def shutdown(self) -> None:
        subprocess.Popen(["systemctl", "poweroff"])

    def launch(self, script: Path) -> None:
        if not script.exists():
            messagebox.showerror("HoMo Panel", f"{script.name} is missing.",
                                 parent=self.root)
            return
        try:
            subprocess.Popen(["bash", str(script)], cwd=str(ROOT),
                             start_new_session=True,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError as exc:
            messagebox.showerror("HoMo Panel", str(exc), parent=self.root)

    # ---------------------------------------------------------------- run
    def place(self) -> None:
        """Put the bar along the bottom and reserve its strip again.

        Tk's own geometry is advisory for a dock: the window manager never
        sees a ConfigureRequest from it, so a dock left to Tk stays 1x1. The
        size is therefore applied over X on the real toplevel windows (and Tk
        follows the resulting ConfigureNotify for its children).
        """
        self.root.geometry(
            f"{self.screen_w}x{self.height}+0+{self.screen_h - self.height}")
        self.root.update_idletasks()
        y = self.screen_h - self.height
        try:
            chain = self.desktop.toplevel_chain(self.root.winfo_id())
            for index, window in enumerate(chain):
                handle = self.desktop.display.create_resource_object(
                    "window", window)
                if index == len(chain) - 1:      # the window the manager maps
                    handle.configure(x=0, y=y, width=self.screen_w,
                                     height=self.height)
                else:                            # content inside it
                    handle.configure(x=0, y=0, width=self.screen_w,
                                     height=self.height)
            self.desktop.display.flush()
            self.desktop.reserve_strut(chain, self.height)
        except Exception as exc:                # a bar must still show up
            print(f"[panel] could not place itself: {exc}", flush=True)
        self.root.update_idletasks()

    def run(self) -> int:
        self.place()
        self.root.deiconify()
        # Once more after the manager has mapped it: Tk's geometry can be sent
        # before the window exists and the bar would stay 1x1.
        for delay in (250, 1200):
            self.root.after(delay, self.place)
        self.refresh(force=True)

        def tick():
            try:
                self.refresh()
            except Exception as exc:            # the bar must outlive a bad window
                print(f"[panel] refresh failed: {exc}", flush=True)
            self.root.after(self.POLL_MS, tick)

        self.root.after(self.POLL_MS, tick)
        self.root.mainloop()
        return 0


def self_test() -> int:
    bar = DesktopBar(height=34)
    bar.root.withdraw()
    state = bar.refresh(force=True)
    print(f"desktops: {state['current_desktop'] + 1}/{state['desktops']}")
    print(f"windows: {len(state['windows'])}")
    for window in state["windows"]:
        flag = "active" if window["active"] else ""
        flag += " minimized" if window["minimized"] else ""
        print(f"  {window['id']:#x} desktop {window['desktop'] + 1} "
              f"{window['title']!r} {flag}".rstrip())
    bar.root.destroy()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="HoMo desktop panel")
    parser.add_argument("--display", default=None,
                        help="X display to use (default: $DISPLAY)")
    parser.add_argument("--height", type=int, default=34,
                        help="panel height in pixels (default: 34)")
    parser.add_argument("--desktops", type=int, default=None,
                        help="desktop buttons (default: the window manager's)")
    parser.add_argument("--self-test", action="store_true",
                        help="print what the bar sees and exit")
    args = parser.parse_args()
    if args.display:
        import os
        os.environ["DISPLAY"] = args.display
    if args.self_test:
        return self_test()
    return DesktopBar(args.display, height=args.height,
                      desktops=args.desktops).run()


if __name__ == "__main__":
    raise SystemExit(main())
