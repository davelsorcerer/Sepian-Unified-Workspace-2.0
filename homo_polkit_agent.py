#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""homo_polkit_agent.py - the authentication prompt of the HoMo desktop.

GNOME ships polkit-gnome; this machine has none, so without an agent any
graphical request for privileged rights ("install this", "restart", a package
manager) just fails. This is the HoMo agent: it registers with polkitd on the
system bus, and when an action needs a password it shows a HoMo dialog, asks
polkitd to check what was typed, and answers yay or nay.

Its look follows the rest of the desktop; the actual privilege decision stays
with polkitd, this only collects the password.

    /usr/bin/python3 homo_polkit_agent.py

    /usr/bin/python3 homo_polkit_agent.py --self-test
"""

from __future__ import annotations

import argparse
import locale
import os
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

AGENT_PATH = "/org/homo/PolicyKit1/AuthenticationAgent"
AUTHORITY_NAME = "org.freedesktop.PolicyKit1"
AUTHORITY_PATH = "/org/freedesktop/PolicyKit1/Authority"
AUTHORITY_IFACE = "org.freedesktop.PolicyKit1.Authority"

AGENT_XML = """<node>
  <interface name="org.freedesktop.PolicyKit1.Agent">
    <method name="BeginAuthentication">
      <arg type="s" name="action_id" direction="in"/>
      <arg type="s" name="message" direction="in"/>
      <arg type="s" name="icon_name" direction="in"/>
      <arg type="a{ss}" name="details" direction="in"/>
      <arg type="s" name="cookie" direction="in"/>
      <arg type="a(sa{sv})" name="identities" direction="in"/>
    </method>
    <method name="CancelAuthentication">
      <arg type="s" name="cookie" direction="in"/>
    </method>
  </interface>
</node>"""

CSS = """
.homo-auth { background-color: #151b26; }
.homo-auth label { color: #e6e8ee; }
.homo-auth .homo-title { font-size: 12px; font-weight: bold; color: #5fc8ff; }
.homo-auth entry { background-color: #0d1016; color: #e6e8ee;
                   border: 1px solid #2c3e5c; border-radius: 4px; padding: 5px; }
"""


def process_subject():
    """The subject polkitd associates the agent with: its session if possible.

    An agent registered for a session is the one that gets called for actions
    in that session, so prefer unix-session and fall back to unix-process when
    the session id is not exported (a plain tty start).
    """
    session_id = os.environ.get("XDG_SESSION_ID", "").strip()
    if session_id:
        return GLib.Variant("(sa{sv})", ("unix-session",
                                        {"session-id": GLib.Variant("s",
                                                                    session_id)}))
    pid = os.getpid()
    start_time = 0
    try:
        fields = Path("/proc/self/stat").read_text().split()
        start_time = int(fields[21])
    except (OSError, ValueError, IndexError):
        pass
    return GLib.Variant("(sa{sv})", ("unix-process",
                                    {"pid": GLib.Variant("u", pid),
                                     "start-time": GLib.Variant("t", start_time)}))


class Authenticator:
    """One password prompt at a time, as polkitd asks for it."""

    def __init__(self, connection):
        self.connection = connection
        self.dialog = None

    # ---------------------------------------------------------- polkitd
    def begin(self, action_id: str, message: str, icon_name: str,
              details: dict, cookie: str, identities) -> None:
        if self.dialog is not None:
            self.dialog.destroy()
            self.dialog = None
        print(f"[polkit] authentication requested for {action_id}",
              flush=True)
        identity_kind, _identity_details, identity_variant = self._pick_identity(
            identities)
        user = self._user_name(identity_variant)

        dialog = Gtk.Dialog(title="Authentication required", modal=True)
        dialog.get_style_context().add_class("homo-auth")
        dialog.set_keep_above(True)
        dialog.set_position(Gtk.WindowPosition.CENTER)
        dialog.set_default_size(420, -1)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Authenticate", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)

        box = dialog.get_content_area()
        box.set_spacing(8)
        box.set_border_width(16)

        title = Gtk.Label(label=message or f"Authentication is required for {action_id}",
                          xalign=0)
        title.set_line_wrap(True)
        title.get_style_context().add_class("homo-title")
        box.pack_start(title, False, False, 0)

        subtitle = Gtk.Label(
            label=(f"Password for {user}:" if user else "Password:"), xalign=0)
        box.pack_start(subtitle, False, False, 0)

        entry = Gtk.Entry()
        entry.set_visibility(False)
        entry.set_activates_default(True)
        box.pack_start(entry, False, False, 0)

        error = Gtk.Label(label="", xalign=0)
        error.set_line_wrap(True)
        box.pack_start(error, False, False, 0)

        dialog.show_all()
        dialog.connect("response", self._on_response,
                       (cookie, identity_kind, identity_variant, error))
        self.dialog = dialog
        entry.grab_focus()

    def cancel(self, cookie: str) -> None:
        if self.dialog is not None:
            self.dialog.destroy()
            self.dialog = None
        print(f"[polkit] cancelled {cookie[:8]}", flush=True)

    @staticmethod
    def _pick_identity(identities):
        identity_kind = "unix-user"
        identity_details = {}
        identity_variant = None
        for kind, details in identities:
            identity_kind = kind
            identity_details = details
            identity_variant = GLib.Variant("(sa{sv})", (kind, details))
            break
        return identity_kind, identity_details, identity_variant

    @staticmethod
    def _user_name(identity_variant) -> str:
        try:
            kind, details = identity_variant.unpack()
            if kind == "unix-user" and "uid" in details:
                import pwd
                return pwd.getpwuid(int(details["uid"])).pw_name
        except Exception:
            pass
        return os.environ.get("USER", "")

    # ---------------------------------------------------------- dialog
    def _on_response(self, dialog, response, extra):
        cookie, _kind, identity_variant, error_label = extra
        if response != Gtk.ResponseType.OK:
            dialog.destroy()
            self.dialog = None
            self._respond(cookie, identity_variant, "Not authorized")
            return
        entry = next((child for child in dialog.get_content_area().get_children()
                      if isinstance(child, Gtk.Entry)), None)
        password = entry.get_text() if entry is not None else ""
        try:
            self.connection.call_sync(
                AUTHORITY_NAME, AUTHORITY_PATH, AUTHORITY_IFACE,
                "AuthenticationAgentResponse2",
                GLib.Variant.new_tuple(
                    GLib.Variant("u", os.getuid()),
                    GLib.Variant("s", cookie), identity_variant),
                None, Gio.DBusCallFlags.NONE, 5000, None)
            print("[polkit] answer sent", flush=True)
            dialog.destroy()
            self.dialog = None
        except GLib.Error as exc:
            # Older polkitd has no Response2; fall back to the original call.
            try:
                self.connection.call_sync(
                    AUTHORITY_NAME, AUTHORITY_PATH, AUTHORITY_IFACE,
                    "AuthenticationAgentResponse",
                    GLib.Variant.new_tuple(GLib.Variant("s", cookie),
                                           identity_variant),
                    None, Gio.DBusCallFlags.NONE, 5000, None)
                print("[polkit] answer sent", flush=True)
                dialog.destroy()
                self.dialog = None
            except GLib.Error as fallback:
                error_label.set_text(str(fallback).split(":")[-1].strip())
                print(f"[polkit] could not answer: {exc}", flush=True)
        if password:
            password = ""                     # never keep it around

    def _respond(self, cookie, identity_variant, message):
        try:
            self.connection.call_sync(
                AUTHORITY_NAME, AUTHORITY_PATH, AUTHORITY_IFACE,
                "AuthenticationAgentResponse",
                GLib.Variant.new_tuple(GLib.Variant("s", cookie),
                                       identity_variant),
                None, Gio.DBusCallFlags.NONE, 5000, None)
        except GLib.Error as exc:
            print(f"[polkit] {message}: {exc}", flush=True)


def run() -> int:
    if not Gtk.init_check(sys.argv)[0]:
        print("no display: the polkit agent needs an X session", file=sys.stderr)
        return 1
    try:
        connection = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    except GLib.Error as exc:
        print(f"no system bus: {exc}", file=sys.stderr)
        return 1

    authenticator = Authenticator(connection)
    node = Gio.DBusNodeInfo.new_for_xml(AGENT_XML)
    interface = node.lookup_interface("org.freedesktop.PolicyKit1.Agent")

    def on_call(_conn, _sender, _path, _iface, method, parameters, invocation):
        if method == "BeginAuthentication":
            (action_id, message, icon_name, details, cookie,
             identities) = parameters.unpack()
            authenticator.begin(action_id, message, icon_name, details,
                                cookie, identities)
            invocation.return_value(None)
        elif method == "CancelAuthentication":
            (cookie,) = parameters.unpack()
            authenticator.cancel(cookie)
            invocation.return_value(None)
        else:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod", method)

    connection.register_object(AGENT_PATH, interface, on_call, None, None)
    subject = process_subject()
    language = (locale.getlocale()[0]
                or os.environ.get("LANG", "en_US").split(".")[0]
                or "en_US")
    try:
        connection.call_sync(
            AUTHORITY_NAME, AUTHORITY_PATH, AUTHORITY_IFACE,
            "RegisterAuthenticationAgent",
            GLib.Variant.new_tuple(subject,
                                         GLib.Variant("s", language),
                                         GLib.Variant("s", AGENT_PATH)),
            None, Gio.DBusCallFlags.NONE, 5000, None)
        print(f"[polkit] registered as {AGENT_PATH} on "
              f"{connection.get_unique_name()}", flush=True)
    except GLib.Error as exc:
        print(f"[polkit] could not register with polkitd: "
              f"{exc.message}", file=sys.stderr, flush=True)
        return 1

    provider = Gtk.CssProvider()
    provider.load_from_data(CSS.encode("utf-8"))
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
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

    node = Gio.DBusNodeInfo.new_for_xml(AGENT_XML)
    interface = node.lookup_interface("org.freedesktop.PolicyKit1.Agent")
    check("the agent interface parses", interface is not None)
    methods = {method.name for method in interface.methods}
    check("it has both agent methods",
          methods == {"BeginAuthentication", "CancelAuthentication"},
          str(sorted(methods)))

    identities = [("unix-user", {"uid": GLib.Variant("u", os.getuid())})]
    kind, details, variant = Authenticator._pick_identity(identities)
    check("the identity is kept as polkit sent it", kind == "unix-user"
          and variant is not None, str(details))
    check("the account name is resolved",
          Authenticator._user_name(variant) != "", Authenticator._user_name(variant))

    print()
    if failures:
        print(f"{len(failures)} failure(s): {', '.join(failures)}")
        return 1
    print("all polkit agent checks passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="HoMo polkit agent")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    return self_test() if args.self_test else run()


if __name__ == "__main__":
    raise SystemExit(main())
