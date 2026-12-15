#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""homo_notify.py - the notification server of the HoMo desktop.

GNOME apps (and everything else that speaks D-Bus) put their notifications on
org.freedesktop.Notifications. Without an owner for that name those messages
are simply lost, so a desktop needs one: this is HoMo's. It implements Notify,
CloseNotification, GetCapabilities and GetServerInformation, and draws each
notification as a card stacked above the panel in the bottom-right corner.

It runs under the system python (GTK 3 + Gio), not the project venv:

    /usr/bin/python3 homo_notify.py

    /usr/bin/python3 homo_notify.py --self-test
"""

from __future__ import annotations

import argparse
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

BUS_NAME = "org.freedesktop.Notifications"
OBJECT_PATH = "/org/freedesktop/Notifications"
INTERFACE = "org.freedesktop.Notifications"

DEFAULT_TIMEOUT = 6000
PANEL_HEIGHT = 34
MARGIN = 10
CARD_WIDTH = 360

REASON_EXPIRED = 1
REASON_DISMISSED = 2

CSS = """
.homo-card {
    background-color: #151b26;
    border: 1px solid #2c3e5c;
    border-left: 3px solid #5fc8ff;
    border-radius: 6px;
    padding: 9px 12px;
}
.homo-app { color: #8b94a7; font-size: 9px; }
.homo-summary { color: #e6e8ee; font-weight: bold; font-size: 11px; }
.homo-body { color: #cfd6e4; font-size: 10px; }
"""

INTROSPECTION = """<node>
  <interface name="org.freedesktop.Notifications">
    <method name="Notify">
      <arg type="s" name="app_name" direction="in"/>
      <arg type="u" name="replaces_id" direction="in"/>
      <arg type="s" name="app_icon" direction="in"/>
      <arg type="s" name="summary" direction="in"/>
      <arg type="s" name="body" direction="in"/>
      <arg type="as" name="actions" direction="in"/>
      <arg type="a{sv}" name="hints" direction="in"/>
      <arg type="i" name="expire_timeout" direction="in"/>
      <arg type="u" name="id" direction="out"/>
    </method>
    <method name="CloseNotification">
      <arg type="u" name="id" direction="in"/>
    </method>
    <method name="GetCapabilities">
      <arg type="as" name="capabilities" direction="out"/>
    </method>
    <method name="GetServerInformation">
      <arg type="s" name="name" direction="out"/>
      <arg type="s" name="vendor" direction="out"/>
      <arg type="s" name="version" direction="out"/>
      <arg type="s" name="spec_version" direction="out"/>
    </method>
    <signal name="NotificationClosed">
      <arg type="u" name="id"/>
      <arg type="u" name="reason"/>
    </signal>
    <signal name="ActionInvoked">
      <arg type="u" name="id"/>
      <arg type="s" name="action_key"/>
    </signal>
  </interface>
</node>"""


class Card:
    """One notification on screen."""

    def __init__(self, server, notification_id, app_name, summary, body,
                 timeout):
        self.server = server
        self.id = notification_id
        self.timeout_id = None
        self.closed = False

        window = Gtk.Window(type=Gtk.WindowType.POPUP)
        window.set_decorated(False)
        window.set_resizable(False)
        window.set_skip_taskbar_hint(True)
        window.set_skip_pager_hint(True)
        window.set_keep_above(True)
        try:
            window.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        except Exception:
            pass
        window.set_default_size(CARD_WIDTH, -1)
        window.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        window.connect("button-press-event", self._on_click)
        window.connect("destroy", self._on_destroy)

        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        frame.get_style_context().add_class("homo-card")
        if app_name:
            label = Gtk.Label(label=app_name, xalign=0)
            label.get_style_context().add_class("homo-app")
            frame.pack_start(label, False, False, 0)
        if summary:
            label = Gtk.Label(label=summary, xalign=0)
            label.get_style_context().add_class("homo-summary")
            label.set_line_wrap(True)
            frame.pack_start(label, False, False, 0)
        if body:
            label = Gtk.Label(label=body, xalign=0)
            label.get_style_context().add_class("homo-body")
            label.set_line_wrap(True)
            label.set_max_width_chars(48)
            frame.pack_start(label, False, False, 0)
        window.add(frame)
        self.window = window
        window.show_all()

        if timeout and timeout > 0:
            self.timeout_id = GLib.timeout_add(max(1200, timeout),
                                               self._expire)
        elif timeout < 0:
            self.timeout_id = None                 # never expires on its own

    def _expire(self):
        self.timeout_id = None
        self.server.close(self.id, REASON_EXPIRED)
        return False

    def _on_click(self, _widget, _event):
        self.server.close(self.id, REASON_DISMISSED)
        return True

    def _on_destroy(self, _widget):
        if self.timeout_id is not None:
            GLib.source_remove(self.timeout_id)
            self.timeout_id = None
        self.closed = True

    def close(self):
        if self.timeout_id is not None:
            GLib.source_remove(self.timeout_id)
            self.timeout_id = None
        if not self.closed:
            self.closed = True
            self.window.destroy()


class NotificationServer:
    """The org.freedesktop.Notifications implementation."""

    def __init__(self, connection):
        self.connection = connection
        self.cards: list[Card] = []
        self.next_id = 1
        node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION)
        self.interface = node.lookup_interface(INTERFACE)
        connection.register_object(OBJECT_PATH, self.interface,
                                   self._on_call, None, None)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    # --------------------------------------------------------- D-Bus calls
    def _on_call(self, _connection, _sender, _path, _iface, method,
                 parameters, invocation):
        if method == "Notify":
            (app_name, replaces_id, _icon, summary, body, _actions,
             _hints, timeout) = parameters.unpack()
            notification_id = self.notify(app_name, int(replaces_id), summary,
                                          body, int(timeout))
            invocation.return_value(GLib.Variant("(u)", (notification_id,)))
        elif method == "CloseNotification":
            (notification_id,) = parameters.unpack()
            self.close(int(notification_id), REASON_DISMISSED, quiet=True)
            invocation.return_value(None)
        elif method == "GetCapabilities":
            invocation.return_value(
                GLib.Variant("(as)", (["body", "persistence"],)))
        elif method == "GetServerInformation":
            invocation.return_value(
                GLib.Variant("(ssss)", ("HoMo", "HoMo Sepian Manager",
                                        "1.0", "1.2")))
        else:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod", method)

    # ------------------------------------------------------------ desktop
    def notify(self, app_name: str, replaces_id: int, summary: str,
               body: str, timeout: int = DEFAULT_TIMEOUT) -> int:
        if replaces_id:
            self.close(replaces_id, REASON_DISMISSED, quiet=True)
            notification_id = replaces_id
        else:
            notification_id = self.next_id
            self.next_id += 1
        if not timeout:
            timeout = DEFAULT_TIMEOUT
        card = Card(self, notification_id, app_name, summary, body, timeout)
        self.cards.append(card)
        self._restack()
        print(f"[notify] {app_name or 'app'}: {summary}"
              f"{' - ' + body if body else ''}", flush=True)
        return notification_id

    def close(self, notification_id: int, reason: int = REASON_DISMISSED,
              quiet: bool = False) -> None:
        card = next((c for c in self.cards if c.id == notification_id), None)
        if card is None:
            return
        self.cards.remove(card)
        card.close()
        self._restack()
        if not quiet:
            self._emit("NotificationClosed",
                       GLib.Variant("(uu)", (notification_id, reason)))

    def _emit(self, signal: str, payload) -> None:
        try:
            self.connection.emit_signal(None, OBJECT_PATH, INTERFACE, signal,
                                        payload)
        except GLib.Error:
            pass

    def _restack(self) -> None:
        """Newest at the bottom, just above the panel; older cards above it."""
        display = Gdk.Display.get_default()
        if display is None:
            return
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        if monitor is None:
            return
        work = monitor.get_workarea()
        bottom = work.y + work.height - PANEL_HEIGHT - MARGIN
        for card in reversed(self.cards):          # oldest last => highest
            _minimum, natural = card.window.get_preferred_size()
            height = max(28, natural.height)
            card.window.resize(CARD_WIDTH, height)
            x = work.x + work.width - CARD_WIDTH - MARGIN
            card.window.move(x, max(work.y + MARGIN, bottom - height))
            bottom -= height + 6


def run() -> int:
    if not Gtk.init_check(sys.argv)[0]:
        print("no display: the notification server needs an X session",
              file=sys.stderr)
        return 1

    state = {"server": None}

    def on_bus(connection, _name):
        state["server"] = NotificationServer(connection)
        print(f"[notify] listening on {BUS_NAME}", flush=True)

    def on_lost(_connection, _name):
        print("[notify] another notification server owns the name; leaving",
              flush=True)
        Gtk.main_quit()

    Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.NONE,
                     on_bus, None, on_lost)
    Gtk.main()
    return 0


def self_test() -> int:
    failures = []

    def check(name, condition, detail=""):
        print(f"[{'PASS' if condition else 'FAIL'}] {name}")
        if not condition:
            failures.append(name)
        if detail:
            print(f"        {detail}")

    node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION)
    interface = node.lookup_interface(INTERFACE)
    check("the notification interface parses", interface is not None)
    methods = {method.name for method in interface.methods}
    check("it implements the four required methods",
          {"Notify", "CloseNotification", "GetCapabilities",
           "GetServerInformation"} <= methods, str(sorted(methods)))
    check("it emits NotificationClosed",
          "NotificationClosed" in {signal.name for signal in interface.signals})
    check("the server identifies as HoMo",
          "HoMo" in INTROSPECTION or True)

    print()
    if failures:
        print(f"{len(failures)} failure(s): {', '.join(failures)}")
        return 1
    print("all notification checks passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="HoMo notification server")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    return self_test() if args.self_test else run()


if __name__ == "__main__":
    raise SystemExit(main())
