#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_wm.py - HoMo Window Manager.

A small X11 window manager: the job gnome-shell does when it decides where
windows go. It reparents every window into a frame with a title bar, drags to
move, the bottom-right corner resizes, clicking focuses and raises, and a few
global shortcuts open the things this machine needs.

    Super+Return   HoMo Sepian Manager
    Super+t        a terminal
    Alt+Tab        next window                (Super+Tab too)
    Super+w        close the focused window      (Alt+F4 too)
    Super+f        toggle fullscreen
    Super+h        minimise the focused window
    Super+1…4      go to a desktop
    Super+Shift+1…4  move the focused window to a desktop
    Super+q        quit the window manager

Run it inside an X session (Xorg, Xephyr or Xvfb):

    DISPLAY=:1 ./venv/bin/python homo_wm.py

It is a window manager, not a compositor and not a login greeter: it does no
off-screen compositing, so transparency and shadows are whatever the X server
draws, and X itself still has to be started (see start_homo_x11.sh).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path

import Xlib.display
import Xlib.error
import Xlib.XK
from Xlib import X
from Xlib import Xatom as XA
from Xlib.protocol import event as xevent

TITLE_HEIGHT = 24
BORDER = 2
CORNER = 18
CLOSE_WIDTH = 22

COLOR_TITLE = 0x1A1F2A
COLOR_TITLE_FOCUS = 0x2C3E5C
COLOR_TEXT = 0xE6E8EE
COLOR_CLOSE = 0xC4483F
COLOR_FRAME = 0x0D1016

ROOT = Path(__file__).resolve().parent
DEBUG = bool(os.environ.get("HOMO_WM_DEBUG"))


@dataclass
class Client:
    win: object
    frame: object
    title: str = ""
    fullscreen: bool = False
    min_w: int = 80
    min_h: int = 60
    desktop: int = 0
    hidden: bool = False

    @property
    def width(self) -> int:
        return self.win.get_geometry().width

    @property
    def height(self) -> int:
        return self.win.get_geometry().height


class HomoWindowManager:
    """A deliberately small EWMH-ish window manager."""

    def __init__(self, display_name: str | None = None, desktops: int = 4):
        self.display = Xlib.display.Display(display_name)
        self.screen = self.display.screen()
        self.root = self.screen.root
        self.screen_w = self.screen.width_in_pixels
        self.screen_h = self.screen.height_in_pixels
        self.clients: list[Client] = []
        self.desktops = max(1, int(desktops))
        self.current_desktop = 0
        # Docked panels: mapped without a frame and kept above the windows, so
        # the desktop has a bar the windows cannot bury.
        self.docks: list = []
        # Space left over by the docks, as (x, y, width, height).
        self.workarea = (0, 0, self.screen_w, self.screen_h)
        # full screen asked for before the window was mapped
        self.pending_fullscreen: set[int] = set()
        self.drag: dict | None = None
        self.running = True
        # Clients die while we are talking to them (an xterm exits, a menu
        # closes); those BadWindow replies must not stop the event loop.
        self.display.set_error_handler(lambda *args: None)
        self.font = self.display.open_font("fixed")
        self.gc_root = self.root.create_gc(foreground=COLOR_TEXT)
        self.gc_frame = self.root.create_gc(foreground=COLOR_TEXT)
        self.atoms = {}
        for name in ("_NET_SUPPORTED", "_NET_SUPPORTING_WM_CHECK",
                     "_NET_CLIENT_LIST", "_NET_ACTIVE_WINDOW",
                     "_NET_CLOSE_WINDOW", "_NET_WM_NAME", "_NET_WM_STATE",
                     "_NET_WM_STATE_FULLSCREEN", "UTF8_STRING",
                     "_NET_NUMBER_OF_DESKTOPS", "_NET_CURRENT_DESKTOP",
                     "_NET_DESKTOP_NAMES", "_NET_WM_DESKTOP",
                     "_NET_WM_STATE_HIDDEN", "_NET_WM_WINDOW_TYPE",
                     "_NET_WM_WINDOW_TYPE_DOCK", "_NET_WORKAREA",
                     "_NET_WM_STRUT_PARTIAL", "_NET_WM_STRUT",
                     "WM_DELETE_WINDOW", "WM_PROTOCOLS", "_MOTIF_WM_HINTS"):
            self.atoms[name] = self.display.intern_atom(name)
        self.keycodes = self._build_keybindings()
        self._claim_selection()
        self._select_root_events()
        self._grab_keys()

    # ---------------------------------------------------------- setup bits
    def _build_keybindings(self) -> dict[tuple[int, int], str]:
        bindings = {}
        wanted = {
            ("Mod4", "Return"): "manager",
            ("Mod4", "t"): "terminal",
            ("Mod4", "Tab"): "cycle",
            ("Mod1", "Tab"): "cycle",
            ("Mod4", "w"): "close",
            ("Mod1", "F4"): "close",
            ("Mod4", "f"): "fullscreen",
            ("Mod4", "q"): "quit",
            ("Mod4", "h"): "minimise",
        }
        for desktop in range(1, 5):
            wanted[(f"Mod4", str(desktop))] = f"desktop:{desktop - 1}"
            wanted[("Mod4+Shift", str(desktop))] = f"move:{desktop - 1}"
        for (modifier, key), action in wanted.items():
            keysym = Xlib.XK.string_to_keysym(key)
            if not keysym or keysym == X.NoSymbol:
                continue
            keycode = self.display.keysym_to_keycode(keysym)
            if modifier == "Mod4+Shift":
                mod_mask = X.Mod4Mask | X.ShiftMask
            elif modifier == "Mod4":
                mod_mask = X.Mod4Mask
            else:
                mod_mask = X.Mod1Mask
            bindings[(keycode, mod_mask)] = action
        return bindings

    def _grab_keys(self):
        grabbed = 0
        for keycode, mask in self.keycodes:
            try:
                self.root.grab_key(keycode, mask, True, X.GrabModeAsync,
                                   X.GrabModeAsync)
                grabbed += 1
            except Xlib.error.BadAccess:
                if DEBUG:
                    print(f"[wm] key {keycode}/{mask:#x} already grabbed",
                          flush=True)
        if DEBUG:
            print(f"[wm] grabbed {grabbed} of {len(self.keycodes)} shortcuts",
                  flush=True)

    def _claim_selection(self):
        self.root.change_property(self.atoms["_NET_SUPPORTING_WM_CHECK"],
                                  XA.WINDOW, 32, [self.root.id])
        self.root.change_property(
            self.atoms["_NET_SUPPORTED"], XA.ATOM, 32,
            [self.atoms[name] for name in
             ("_NET_CLIENT_LIST", "_NET_ACTIVE_WINDOW", "_NET_CLOSE_WINDOW",
              "_NET_WM_STATE", "_NET_WM_STATE_FULLSCREEN", "_NET_WM_NAME",
              "_NET_NUMBER_OF_DESKTOPS", "_NET_CURRENT_DESKTOP",
              "_NET_DESKTOP_NAMES", "_NET_WM_DESKTOP",
              "_NET_WM_STATE_HIDDEN", "_NET_WM_WINDOW_TYPE",
              "_NET_WM_WINDOW_TYPE_DOCK", "_NET_WORKAREA",
              "_NET_WM_STRUT_PARTIAL")])
        self.root.change_property(self.atoms["_NET_WM_NAME"],
                                  self.atoms["UTF8_STRING"], 8,
                                  b"HoMo Window Manager")
        self.root.change_property(self.atoms["_NET_NUMBER_OF_DESKTOPS"],
                                  XA.CARDINAL, 32, [self.desktops])
        self.root.change_property(self.atoms["_NET_CURRENT_DESKTOP"],
                                  XA.CARDINAL, 32, [self.current_desktop])
        names = "\0".join(f"Desktop {index + 1}"
                           for index in range(self.desktops))
        self.root.change_property(self.atoms["_NET_DESKTOP_NAMES"],
                                  self.atoms["UTF8_STRING"], 8,
                                  names.encode("utf-8"))
        self._publish_workarea()
        self._set_client_list()

    def _select_root_events(self):
        self.root.change_attributes(
            event_mask=(X.SubstructureRedirectMask | X.SubstructureNotifyMask
                        | X.ButtonPressMask | X.PointerMotionMask
                        | X.KeyPressMask | X.StructureNotifyMask))

    # ------------------------------------------------------------ helpers
    # ----------------------------------------------------------- desktops
    def place_dock(self, dock) -> None:
        """Give a dock its strip: full width along the bottom, strut high."""
        try:
            prop = dock.get_full_property(self.atoms["_NET_WM_STRUT_PARTIAL"],
                                          X.AnyPropertyType)
            if not prop or len(prop.value) < 4:
                prop = dock.get_full_property(self.atoms["_NET_WM_STRUT"],
                                              X.AnyPropertyType)
        except Xlib.error.XError:
            return
        if not prop or len(prop.value) < 4:
            return
        height = int(prop.value[3] or prop.value[2])
        if height <= 0:
            return
        try:
            dock.configure(x=0, y=self.screen_h - height, width=self.screen_w,
                           height=height)
            for child in dock.query_tree().children:
                child.configure(x=0, y=0, width=self.screen_w, height=height)
        except Xlib.error.XError:
            pass
        print(f"[wm] dock placed {self.screen_w}x{height}", flush=True)

    def _publish_workarea(self):
        """Tell toolkits which part of the screen the docks have not taken."""
        self.root.change_property(
            self.atoms["_NET_WORKAREA"], XA.CARDINAL, 32,
            [self.workarea[0], self.workarea[1], self.workarea[2],
             self.workarea[3]] * self.desktops)

    def _dock_strut(self) -> int:
        """How much height the docks have reserved at the bottom."""
        reserved = 0
        for dock in self.docks:
            for atom in ("_NET_WM_STRUT_PARTIAL", "_NET_WM_STRUT"):
                try:
                    prop = dock.get_full_property(self.atoms[atom],
                                                  X.AnyPropertyType)
                except Xlib.error.XError:
                    continue
                if prop and len(prop.value) >= 4:
                    reserved = max(reserved, int(prop.value[3]))
        return reserved

    def _update_workarea(self):
        reserved = self._dock_strut()
        height = max(120, self.screen_h - reserved)
        new = (0, 0, self.screen_w, height)
        if new != self.workarea:
            self.workarea = new
            self._publish_workarea()
        return new

    def visible_clients(self) -> list:
        return [client for client in self.clients
                if client.desktop == self.current_desktop
                and not client.hidden]

    def set_desktop(self, index: int):
        """Show one desktop's windows and hide every other one."""
        index = max(0, min(self.desktops - 1, int(index)))
        self.current_desktop = index
        self.root.change_property(self.atoms["_NET_CURRENT_DESKTOP"],
                                  XA.CARDINAL, 32, [index])
        for client in list(self.clients):
            self._apply_visibility(client)
        visible = self.visible_clients()
        if visible:
            self.focus(visible[-1])
        else:
            self._set_active(None)
        print(f"[wm] desktop {index + 1}/{self.desktops} "
              f"({len(visible)} window(s))", flush=True)

    def move_to_desktop(self, client: Client, index: int):
        client.desktop = max(0, min(self.desktops - 1, int(index)))
        try:
            client.win.change_property(self.atoms["_NET_WM_DESKTOP"],
                                       XA.CARDINAL, 32, [client.desktop])
        except Xlib.error.XError:
            pass
        self._apply_visibility(client)

    def _apply_visibility(self, client: Client):
        """Map or unmap a client for the current desktop, keeping focus sane."""
        wanted = client.desktop == self.current_desktop and not client.hidden
        try:
            state = client.frame.get_attributes().map_state
        except Xlib.error.XError:
            return
        try:
            if wanted and state == X.IsUnmapped:
                client.frame.map()
                client.win.map()
            elif not wanted and state != X.IsUnmapped:
                client.frame.unmap()
                client.win.unmap()
        except Xlib.error.XError:
            pass
        try:
            client.win.change_property(
                self.atoms["_NET_WM_STATE"], XA.ATOM, 32,
                [self.atoms["_NET_WM_STATE_HIDDEN"]] if client.hidden else [])
        except Xlib.error.XError:
            pass

    def minimize(self, client: Client):
        client.hidden = True
        self._apply_visibility(client)
        if self.clients and self.clients[-1] is client:
            remaining = self.visible_clients()
            if remaining:
                self.focus(remaining[-1])
        print(f"[wm] minimise {client.title!r}", flush=True)

    def restore(self, client: Client):
        if not client.hidden and client.desktop == self.current_desktop:
            return
        client.hidden = False
        if client.desktop != self.current_desktop:
            self.current_desktop = client.desktop
            self.root.change_property(self.atoms["_NET_CURRENT_DESKTOP"],
                                      XA.CARDINAL, 32, [client.desktop])
            for other in list(self.clients):
                self._apply_visibility(other)
        self._apply_visibility(client)

    def _raise_docks(self):
        for dock in self.docks:
            try:
                dock.configure(stack_mode=X.Above)
            except Xlib.error.XError:
                pass

    def _window_type(self, window) -> str:
        try:
            prop = window.get_full_property(self.atoms["_NET_WM_WINDOW_TYPE"],
                                            X.AnyPropertyType)
        except Xlib.error.XError:
            return ""
        if not prop:
            return ""
        names = {self.atoms["_NET_WM_WINDOW_TYPE_DOCK"]: "dock"}
        for atom in prop.value:
            if atom in names:
                return names[atom]
        return ""

    def _set_client_list(self):
        self.root.change_property(self.atoms["_NET_CLIENT_LIST"], XA.WINDOW,
                                  32, [c.win.id for c in self.clients])

    def _set_active(self, client: Client | None):
        value = [client.win.id] if client else []
        self.root.change_property(self.atoms["_NET_ACTIVE_WINDOW"], XA.WINDOW,
                                  32, value)

    def by_window(self, window):
        for client in self.clients:
            if client.win.id == window.id or client.frame.id == window.id:
                return client
        return None

    def titled(self, window) -> str:
        """The name to draw on the title bar."""
        try:
            name = window.get_wm_name()
            if name:
                return str(name)[:80]
            prop = window.get_full_property(self.atoms["_NET_WM_NAME"],
                                            self.atoms["UTF8_STRING"])
            if prop and prop.value:
                raw = prop.value
                return (raw.decode("utf-8", "replace") if isinstance(raw, bytes)
                        else str(raw))[:80]
        except Xlib.error.XError:
            pass
        return "(untitled)"

    # ----------------------------------------------------------- managing
    def manage(self, window):
        if self.by_window(window) is not None:
            return
        try:
            attrs = window.get_attributes()
            geometry = window.get_geometry()
        except Xlib.error.XError:
            return
        if attrs.override_redirect:
            window.map()
            return
        if self._window_type(window) == "dock":
            # A panel: no frame, never focused, always above the windows, and
            # sized by the strip it asks for. Toolkits leave a dock at 1x1 and
            # expect the manager to size it, so do that here.
            self.docks.append(window)
            try:
                window.map()
                window.configure(stack_mode=X.Above)
                window.change_attributes(event_mask=X.PropertyChangeMask)
            except Xlib.error.XError:
                pass
            self.place_dock(window)
            self._update_workarea()
            print(f"[wm] dock {window.id:#x} mapped, workarea {self.workarea}",
                  flush=True)
            return

        # Toolkits map their toplevel at 1x1 and wait for the window manager to
        # give it a size (a terminal needs a real grid before it can draw), so
        # a degenerate window gets a usable default rather than a 1x1 frame.
        width = geometry.width
        height = geometry.height
        if width <= 2 or height <= 2:
            width = min(900, int(self.screen_w * 0.7))
            height = min(640, int(self.screen_h * 0.7))
        width = max(120, width)
        height = max(90, height)
        hints = self._size_hints(window)
        client = Client(window, frame=None, title=self.titled(window),
                        min_w=hints[0], min_h=hints[1],
                        desktop=self.current_desktop)

        self._update_workarea()
        x = geometry.x if geometry.x > 0 else 60 + 26 * len(self.clients)
        y = geometry.y if geometry.y > 0 else 60 + 26 * len(self.clients)
        # never open a window under the panel
        y = min(y, max(0, self.workarea[3] - 90))
        frame = self.root.create_window(
            x, y, width + BORDER * 2, height + TITLE_HEIGHT + BORDER * 2, 0,
            self.screen.root_depth, X.InputOutput, X.CopyFromParent,
            background_pixel=COLOR_FRAME,
            event_mask=(X.SubstructureRedirectMask | X.SubstructureNotifyMask
                        | X.ButtonPressMask | X.ButtonReleaseMask
                        | X.PointerMotionMask | X.ExposureMask))
        client.frame = frame
        # Watch the client's own size: most toolkits map a 1x1 window and
        # resize themselves afterwards, and a frame that ignores that leaves
        # the window invisible inside a tiny box.
        window.change_attributes(event_mask=X.StructureNotifyMask)
        window.reparent(frame, BORDER, TITLE_HEIGHT)
        window.configure(width=width, height=height)
        window.map()
        frame.map()
        print(f"[wm] manage {window.id:#x} {width}x{height} {client.title!r}",
              flush=True)
        self.clients.append(client)
        self._set_client_list()
        try:
            window.change_property(self.atoms["_NET_WM_DESKTOP"],
                                   XA.CARDINAL, 32, [client.desktop])
        except Xlib.error.XError:
            pass
        self.focus(client)
        self.draw_frame(client)
        # A toolkit may ask for full screen before its window exists, so the
        # request arrives for a window we had not seen yet: apply it here.
        if window.id in self.pending_fullscreen or self._wants_fullscreen(window):
            self.pending_fullscreen.discard(window.id)
            client.fullscreen = True
            self._set_fullscreen(client, True)

    def _wants_fullscreen(self, window) -> bool:
        try:
            prop = window.get_full_property(self.atoms["_NET_WM_STATE"],
                                            X.AnyPropertyType)
        except Xlib.error.XError:
            return False
        return bool(prop and self.atoms["_NET_WM_STATE_FULLSCREEN"] in prop.value)

    def fit_frame_to_client(self, client: Client):
        """Match the frame to whatever size the client has just taken."""
        if client.fullscreen:
            return                       # the screen owns its size, not the frame
        try:
            geometry = client.win.get_geometry()
            frame = client.frame.get_geometry()
        except Xlib.error.XError:
            return
        if DEBUG:
            print(f"[wm] fit {client.title!r} client "
                  f"{geometry.width}x{geometry.height} frame "
                  f"{frame.width}x{frame.height}", flush=True)
        want_w = max(client.min_w, geometry.width) + BORDER * 2
        want_h = max(client.min_h, geometry.height) + TITLE_HEIGHT + BORDER * 2
        if (frame.width, frame.height) == (want_w, want_h):
            return
        try:
            client.frame.configure(width=want_w, height=want_h)
        except Xlib.error.XError:
            return
        self.draw_frame(client)

    def _size_hints(self, window) -> tuple[int, int]:
        try:
            normal = window.get_wm_normal_hints()
        except (Xlib.error.XError, AttributeError):
            return (80, 60)
        if not normal:
            return (80, 60)
        return (max(40, normal.min_width or 40), max(40, normal.min_height or 40))

    def unmanage(self, window):
        client = self.by_window(window)
        if client is None:
            return
        # Put the client back on the root before destroying its frame: a frame
        # owns its children, so destroying it first would kill the window.
        try:
            client.win.reparent(self.root, 0, 0)
        except Xlib.error.XError:
            pass
        try:
            client.frame.destroy()
        except Xlib.error.XError:
            pass
        print(f"[wm] unmanage {client.win.id:#x} {client.title!r}", flush=True)
        self.clients = [c for c in self.clients if c is not client]
        self._set_client_list()
        if self.clients:
            self.focus(self.clients[-1])
        else:
            self._set_active(None)

    # ------------------------------------------------------------- frames
    def draw_frame(self, client: Client):
        frame = client.frame
        focused = bool(self.clients) and self.clients[-1] is client
        try:
            gc = frame.create_gc(foreground=COLOR_TITLE_FOCUS if focused
                                 else COLOR_TITLE,
                                 background=COLOR_TITLE_FOCUS if focused
                                 else COLOR_TITLE)
            frame.fill_rectangle(gc, 0, 0, frame.get_geometry().width,
                                 TITLE_HEIGHT)
            width = frame.get_geometry().width
            # resize grip left of the close button: the client covers the frame
            # corner and takes its own button events, so the grip has to live
            # on the title bar where the frame does get them
            gc.change(foreground=COLOR_TITLE_FOCUS if focused else COLOR_TITLE)
            frame.fill_rectangle(gc, width - CLOSE_WIDTH * 2, 6,
                                 CLOSE_WIDTH - 8, TITLE_HEIGHT - 12)
            gc.change(foreground=COLOR_TEXT)
            frame.draw_text(gc, width - CLOSE_WIDTH * 2 + 5, TITLE_HEIGHT - 8,
                            b"v")
            gc.change(foreground=COLOR_CLOSE)
            frame.fill_rectangle(gc, width - CLOSE_WIDTH,
                                 4, CLOSE_WIDTH - 8, TITLE_HEIGHT - 8)
            gc.change(foreground=COLOR_TEXT, font=self.font)
            frame.draw_text(gc, 8, TITLE_HEIGHT - 7, client.title.encode(
                "utf-8", "replace"))
            gc.free()
            # a one-pixel line keeps the title bar readable against the frame
            border = frame.create_gc(foreground=COLOR_TITLE,
                                     background=COLOR_TITLE)
            frame.fill_rectangle(border, 0, TITLE_HEIGHT, frame.get_geometry().width, 1)
            border.free()
        except Xlib.error.XError:
            pass

    def redraw_all(self):
        for client in self.clients:
            self.draw_frame(client)

    # -------------------------------------------------------------- focus
    def focus(self, client: Client):
        if client not in self.clients:
            return
        if client.hidden or client.desktop != self.current_desktop:
            self.restore(client)
        if self.clients and self.clients[-1] is not client:
            self.clients.remove(client)
            self.clients.append(client)
        try:
            client.frame.configure(stack_mode=X.Above)
            client.win.set_input_focus(X.RevertToPointerRoot, X.CurrentTime)
            client.win.configure(stack_mode=X.Above)
        except Xlib.error.XError:
            return
        self._set_active(client)
        self.redraw_all()
        self._raise_docks()

    def cycle(self):
        if len(self.clients) < 2:
            return
        # The list is oldest .. newest; send the newest to the back.
        oldest = self.clients[0]
        self.clients.remove(oldest)
        self.clients.append(oldest)
        self.focus(oldest)

    def close_focused(self):
        if not self.clients:
            return
        self.close(self.clients[-1])

    def close(self, client: Client):
        try:
            protocols = client.win.get_wm_protocols() or []
            if self.atoms["WM_DELETE_WINDOW"] in protocols:
                message = xevent.ClientMessage(
                    window=client.win,
                    client_type=self.atoms["WM_PROTOCOLS"],
                    data=(32, [self.atoms["WM_DELETE_WINDOW"], X.CurrentTime,
                               0, 0, 0]))
                client.win.send_event(message)
            else:
                client.win.kill_client()
        except Xlib.error.XError:
            pass

    def toggle_fullscreen(self, client: Client):
        client.fullscreen = not client.fullscreen
        if client.fullscreen:
            self._set_fullscreen(client, True)
        else:
            self._set_fullscreen(client, False)

    def _set_fullscreen(self, client: Client, on: bool):
        if DEBUG:
            print(f"[wm] fullscreen {on} for {client.title!r} "
                  f"(screen {self.screen_w}x{self.screen_h})", flush=True)
        try:
            if on:
                # Fullscreen fills the workarea, not the screen: the panel is
                # part of the desktop and a fullscreen app must not bury it.
                self._update_workarea()
                x, y, width, height = self.workarea
                client.frame.configure(x=x, y=y, width=width, height=height)
                client.win.configure(x=0, y=0, width=width, height=height)
            else:
                geometry = client.win.get_geometry()
                client.frame.configure(x=60, y=60,
                                       width=geometry.width + BORDER * 2,
                                       height=geometry.height + TITLE_HEIGHT
                                       + BORDER * 2)
                client.win.configure(x=BORDER, y=TITLE_HEIGHT)
        except Xlib.error.XError:
            pass
        self.draw_frame(client)
        self._raise_docks()

    # ------------------------------------------------------------- moving
    def start_drag(self, client: Client, event, mode: str):
        try:
            geometry = client.frame.get_geometry()
        except Xlib.error.XError:
            return
        self.drag = {"client": client, "mode": mode,
                     "pointer": (event.root_x, event.root_y),
                     "origin": (geometry.x, geometry.y),
                     "size": (geometry.width, geometry.height)}
        # grab_pointer is a method of the grabbing window, not of the display.
        client.frame.grab_pointer(
            True,
            X.ButtonPressMask | X.ButtonReleaseMask | X.PointerMotionMask,
            X.GrabModeAsync, X.GrabModeAsync, X.NONE, X.NONE, X.CurrentTime)

    def do_drag(self, event):
        if not self.drag:
            return
        client = self.drag["client"]
        dx = event.root_x - self.drag["pointer"][0]
        dy = event.root_y - self.drag["pointer"][1]
        try:
            if self.drag["mode"] == "move":
                x = max(0, self.drag["origin"][0] + dx)
                y = max(0, self.drag["origin"][1] + dy)
                client.frame.configure(x=x, y=y)
            else:
                width = max(client.min_w, self.drag["size"][0] + dx)
                height = max(client.min_h, self.drag["size"][1] + dy)
                client.frame.configure(width=width, height=height)
                client.win.configure(width=width - BORDER * 2,
                                     height=height - TITLE_HEIGHT - BORDER * 2)
        except Xlib.error.XError:
            pass
        self.display.sync()

    def end_drag(self):
        if self.drag:
            self.drag = None
            try:
                self.display.ungrab_pointer(X.CurrentTime)
            except Xlib.error.XError:
                pass

    # -------------------------------------------------------------- events
    def handle(self, event):
        kind = event.type
        if kind == X.MapRequest:
            self.manage(event.window)
        elif kind == X.ConfigureRequest:
            client = self.by_window(event.window)
            if client is None:
                try:
                    event.window.configure(
                        x=event.x, y=event.y,
                        width=event.width, height=event.height,
                        border_width=event.border_width,
                        sibling=event.sibling, stack_mode=event.stack_mode)
                except Xlib.error.XError:
                    pass
            elif client.fullscreen:
                if DEBUG:
                    print(f"[wm] configure request while fullscreen "
                          f"{event.width}x{event.height} mask={event.value_mask}",
                          flush=True)
                self._set_fullscreen(client, True)      # ignore the request
            else:
                if DEBUG:
                    print(f"[wm] configure request {event.width}x{event.height} "
                          f"mask={event.value_mask}", flush=True)
                # The request carries the client's own size, so the frame has
                # to grow by the decorations around it.
                geometry = client.frame.get_geometry()
                width = (event.width if event.value_mask & X.CWWidth
                         else geometry.width - BORDER * 2)
                height = (event.height if event.value_mask & X.CWHeight
                          else geometry.height - TITLE_HEIGHT - BORDER * 2)
                width = max(client.min_w, width)
                height = max(client.min_h, height)
                client.frame.configure(width=width + BORDER * 2,
                                       height=height + TITLE_HEIGHT + BORDER * 2)
                client.win.configure(width=width, height=height)
        elif kind == X.UnmapNotify:
            client = self.by_window(event.window)
            if client is None:
                return
            # Reparenting the window ourselves raises an UnmapNotify that we
            # must not act on; only the client unmapping itself counts.
            if event.event.id != client.win.id:
                return
            try:
                state = client.win.get_attributes().map_state
            except Xlib.error.XError:
                return
            if DEBUG:
                print(f"[wm] unmap {client.title!r} state={state}", flush=True)
            if state != X.IsUnmapped:
                return
            if client.hidden or client.desktop != self.current_desktop:
                # We unmapped it ourselves to hide it; the window is still
                # managed and comes back with its desktop or from the panel.
                return
            self.unmanage(client.win)
        elif kind == X.DestroyNotify:
            if self.by_window(event.window) is not None:
                self.unmanage(event.window)
        elif kind == X.ButtonPress:
            # python-xlib names the local coordinates event_x / event_y, and
            # the receiving window is `window` (the frame, after propagation).
            client = self.by_window(event.window)
            if client is None:
                return
            if DEBUG:
                print(f"[wm] press on {client.title!r} at "
                      f"{event.event_x},{event.event_y}", flush=True)
            if event.detail != 1:
                return
            self.focus(client)
            if event.window.id != client.frame.id:
                return
            geometry = client.frame.get_geometry()
            if event.event_y < TITLE_HEIGHT:
                if event.event_x >= geometry.width - CLOSE_WIDTH:
                    self.close(client)
                    return
                if event.event_x >= geometry.width - CLOSE_WIDTH * 2:
                    self.start_drag(client, event, "resize")
                    return
                self.start_drag(client, event, "move")
            elif (event.event_x >= geometry.width - CORNER
                  and event.event_y >= geometry.height - CORNER):
                self.start_drag(client, event, "resize")
        elif kind == X.MotionNotify:
            self.do_drag(event)
        elif kind == X.ButtonRelease:
            self.end_drag()
        elif kind == X.Expose:
            client = self.by_window(event.window)
            if client is not None and event.window.id == client.frame.id:
                self.draw_frame(client)
        elif kind in (X.MapNotify, X.ConfigureNotify):
            client = self.by_window(event.window)
            if client is not None and event.window.id == client.win.id:
                self.fit_frame_to_client(client)
        elif kind == X.PropertyNotify:
            if event.atom in (self.atoms["_NET_WM_STRUT_PARTIAL"],
                              self.atoms["_NET_WM_STRUT"]):
                for dock in self.docks:
                    if dock.id == event.window.id:
                        self.place_dock(dock)
                self._update_workarea()
        elif kind == X.KeyPress:
            self.on_key(event)
        elif kind == X.ClientMessage:
            self.on_client_message(event)

    def on_key(self, event):
        state = event.state & ~(X.LockMask | X.Mod2Mask)
        action = self.keycodes.get((event.detail, state))
        if DEBUG:
            print(f"[wm] key code={event.detail} state={event.state:#x} "
                  f"action={action}", flush=True)
        if action is None:
            return
        if action == "manager":
            self.spawn([str(ROOT / "launch_homo_sepian_manager.sh")])
        elif action == "terminal":
            self.spawn(["xterm", "-bg", "#0d1016", "-fg", "#e6e8ee"])
        elif action == "cycle":
            self.cycle()
        elif action == "close":
            self.close_focused()
        elif action == "fullscreen" and self.clients:
            self.toggle_fullscreen(self.clients[-1])
        elif action == "minimise" and self.visible_clients():
            self.minimize(self.visible_clients()[-1])
        elif action.startswith("desktop:"):
            self.set_desktop(int(action.split(":", 1)[1]))
        elif action.startswith("move:") and self.visible_clients():
            self.move_to_desktop(self.visible_clients()[-1],
                                 int(action.split(":", 1)[1]))
        elif action == "quit":
            self.running = False

    def on_client_message(self, event):
        if event.client_type == self.atoms["_NET_CLOSE_WINDOW"]:
            client = self.by_window_id(event.window.id)
            if client:
                self.close(client)
        elif event.client_type == self.atoms["_NET_WM_STATE"]:
            action = event.data[1][0]
            target = event.data[1][1]
            client = self.by_window_id(event.window.id)
            if client is None:
                # asked for before the window was mapped: remember it
                if target == self.atoms["_NET_WM_STATE_FULLSCREEN"] and action == 1:
                    self.pending_fullscreen.add(event.window.id)
                return
            if target == self.atoms["_NET_WM_STATE_FULLSCREEN"]:
                want = action == 1 or (action == 2 and not client.fullscreen)
                if want != client.fullscreen:
                    self._set_fullscreen(client, want)
                    client.fullscreen = want
            elif target == self.atoms["_NET_WM_STATE_HIDDEN"]:
                want = action == 1 or (action == 2 and not client.hidden)
                if want:
                    self.minimize(client)
                else:
                    self.restore(client)
                    self.focus(client)
        elif event.client_type == self.atoms["_NET_ACTIVE_WINDOW"]:
            client = self.by_window_id(event.window.id)
            if client:
                self.focus(client)
            else:
                self._raise_docks()
        elif event.client_type == self.atoms["_NET_CURRENT_DESKTOP"]:
            self.set_desktop(int(event.data[1][0]))
        elif event.client_type == self.atoms["_NET_WM_DESKTOP"]:
            client = self.by_window_id(event.window.id)
            if client is not None:
                wanted = int(event.data[1][0])
                if wanted == 0xFFFFFFFF:
                    wanted = self.current_desktop
                self.move_to_desktop(client, wanted)

    def by_window_id(self, window_id: int):
        for client in self.clients:
            if client.win.id == window_id:
                return client
        return None

    def spawn(self, command):
        try:
            subprocess.Popen(command, cwd=str(ROOT), start_new_session=True,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError as exc:
            print(f"[wm] could not start {command[0]}: {exc}", flush=True)

    # ---------------------------------------------------------------- run
    def run(self):
        print(f"[wm] HoMo Window Manager on {self.display.get_display_name()} "
              f"({self.screen_w}x{self.screen_h})", flush=True)
        self.root.change_property(self.atoms["_NET_CLIENT_LIST"], XA.WINDOW, 32, [])
        while self.running:
            try:
                event = self.display.next_event()
            except Xlib.error.ConnectionClosedError:
                break
            try:
                self.handle(event)
            except Exception:                    # a bad window must not kill us
                traceback.print_exc()
        print("[wm] stopped", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="HoMo X11 window manager")
    parser.add_argument("--display", default=None,
                        help="X display to manage (default: $DISPLAY)")
    parser.add_argument("--desktops", type=int, default=4,
                        help="number of desktops (default: 4)")
    args = parser.parse_args()
    wm = HomoWindowManager(args.display, desktops=args.desktops)
    try:
        wm.run()
    finally:
        try:
            wm.display.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
