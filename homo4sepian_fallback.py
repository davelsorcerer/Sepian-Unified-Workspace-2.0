#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo4sepian_fallback.py - the screen that stands in for Sepian's view.

When Sepian's web view dies (WebKit missing, server down, a crash) the
session must not drop straight back to the login screen. start_homo_wayland.sh
keeps labwc running and shows this panel instead: what happened, the way back
(relaunch), a terminal, and a clean exit.

Exit codes are the protocol with the session script:

    0   relaunch the view
    10  end the session
    anything else  end the session

Buttons and keys do the same thing:
    F5 / Return   relaunch
    Escape        end the session

GTK3 on the system python, because that is what the compositor and the rest
of the session already use; no Tk, no venv packages.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import gi

# Both pins are required: GNOME defaults Gdk to 4.0, and importing that
# alongside GTK 3.0 fails with "Requiring namespace 'Gdk' version '3.0', but
# '4.0' is already loaded" - which would kill the fallback panel itself.
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

ROOT = Path(__file__).resolve().parent
TERMINAL = ROOT / "homo4sepian_terminal.sh"

EXIT_RELAUNCH = 0
EXIT_SESSION = 10

# Closing the window and Escape end the session; the Relaunch button and
# F5/Return leave the main loop with EXIT_RELAUNCH instead. The session script
# watches that number to decide whether to start the view again.
RELAUNCH = {"value": False}

SHORTCUTS = (
    ("F5 / Return", "relaunch Sepian's view"),
    ("Super + Return", "a terminal (works from anywhere)"),
    ("Super + Shift + R", "relaunch Sepian's view (works from anywhere)"),
    ("Super + Shift + Q", "end the session and return to the login screen"),
)

CSS = b"""
window { background-color: #0b0e14; }
label { color: #e6e8ee; }
.title { font-size: 26px; font-weight: bold; color: #ff2d5e; }
.subtitle { color: #9aa4b8; font-size: 13px; }
.reason { color: #ffb020; font-size: 13px; }
button { padding: 10px 18px; font-size: 14px; }
"""


def build(reason: str) -> Gtk.Window:
    window = Gtk.Window(title="HoMo 4 Sepian")
    window.set_default_size(760, 460)
    window.set_position(Gtk.WindowPosition.CENTER)
    window.connect("destroy", Gtk.main_quit)

    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    box.set_border_width(28)

    title = Gtk.Label(label="Sepian's view is not running", xalign=0)
    title.get_style_context().add_class("title")
    box.pack_start(title, False, False, 0)

    subtitle = Gtk.Label(
        label=("The compositor is still up, so nothing was lost. "
               "Relaunch the view, open a terminal, or leave the session."),
        xalign=0)
    subtitle.set_line_wrap(True)
    subtitle.get_style_context().add_class("subtitle")
    box.pack_start(subtitle, False, False, 0)

    detail = Gtk.Label(label=reason or "the view exited unexpectedly", xalign=0)
    detail.set_line_wrap(True)
    detail.set_selectable(True)
    detail.get_style_context().add_class("reason")
    box.pack_start(detail, False, False, 0)

    shortcuts = Gtk.Label(xalign=0)
    shortcuts.set_markup("\n".join(
        f"<b>{key}</b>  —  {what}" for key, what in SHORTCUTS))
    shortcuts.set_line_wrap(True)
    shortcuts.get_style_context().add_class("subtitle")
    box.pack_start(shortcuts, False, False, 8)

    buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)

    relaunch = Gtk.Button(label="Relaunch Sepian")
    relaunch.connect("clicked", lambda _b: relaunch_view())
    buttons.pack_start(relaunch, False, False, 0)

    terminal = Gtk.Button(label="Terminal")
    terminal.connect("clicked", lambda _b: open_terminal())
    buttons.pack_start(terminal, False, False, 0)

    leave = Gtk.Button(label="Exit session")
    leave.connect("clicked", lambda _b: exit_session())
    buttons.pack_end(leave, False, False, 0)

    box.pack_start(buttons, False, False, 0)
    window.add(box)

    window.connect("key-press-event", _on_key)
    window.show_all()
    return window


def open_terminal() -> None:
    try:
        subprocess.Popen([str(TERMINAL)])
    except OSError as exc:
        print(f"[homo4sepian] terminal failed: {exc}", file=sys.stderr, flush=True)


def relaunch_view() -> None:
    RELAUNCH["value"] = True
    Gtk.main_quit()


def exit_session() -> None:
    Gtk.main_quit()
    sys.exit(EXIT_SESSION)


def _on_key(_widget, event) -> bool:
    if event.keyval in (Gdk.KEY_F5, Gdk.KEY_Return, Gdk.KEY_KP_Enter):
        relaunch_view()
        return True
    if event.keyval == Gdk.KEY_Escape:
        exit_session()
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="HoMo 4 Sepian fallback panel")
    parser.add_argument("--reason", default="")
    args = parser.parse_args()
    if not Gtk.init_check(sys.argv)[0]:
        print("[homo4sepian] no display for the fallback panel", file=sys.stderr,
              flush=True)
        return EXIT_SESSION
    build(args.reason)
    Gtk.main()
    # A window close is a deliberate exit, not a relaunch loop.
    return EXIT_RELAUNCH if RELAUNCH["value"] else EXIT_SESSION


if __name__ == "__main__":
    sys.exit(main())
