#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_sepian_view.py - Sepian as the main screen.

Shows Sepian's own web interface - the animated head, the panels, everything
Sepian's UI does - in a full-screen window on the HoMo desktop. It is the
screen you sit in front of; F2 hands the screen back to the HoMo Sepian
Manager and its system menus.

    ./homo_sepian_view.sh                # the tunnel page, or the local one
    ./homo_sepian_view.sh --local        # the local server (the session uses this)
    python3 homo_sepian_view.py --self-test

Uses GTK3 + WebKitGTK (system python3, no venv packages needed) because Tk
has no browser widget. The page is Sepian's own: nothing is reimplemented
here, so the animations are the ones Sepian draws in a browser.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOKEN_FILE = Path.home() / "sepian_server_mount" / "web_token"
PORT = int(os.environ.get("SEPIAN_WEB_PORT", "8765"))
LOG = ROOT / "logs" / "homo_sepian_view.log"


def log(message: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%F %T')} {message}\n")
    except OSError:
        pass


def web_token() -> str:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def tunnel_url() -> str:
    """The newest quick-tunnel address, if the log has one."""
    try:
        text = (ROOT / "logs" / "cloudflared.log").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return ""
    found = ""
    for piece in text.replace("\r", "\n").split():
        if piece.startswith("https://") and ".trycloudflare.com" in piece:
            found = piece.strip("\"'")
    return found.rstrip("/")


def reachable(url: str, timeout: float = 2.0) -> bool:
    """True when the page answers at all; Sepian's token gate answers 401."""
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True
    except Exception:                            # noqa: BLE001
        return False


def sepian_url(prefer_tunnel: bool = True) -> str:
    """Where Sepian's UI lives: the tunnel if it answers, else the server."""
    base = tunnel_url() if prefer_tunnel else ""
    if base and not reachable(base + "/"):
        log(f"tunnel {base} is not answering; using the local server")
        base = ""
    if not base:
        base = f"http://127.0.0.1:{PORT}/"
    token = web_token()
    if token:
        base += "?t=" + urllib.parse.quote(token, safe="")
    return base


class Viewer:
    """The GTK part, built only when a display is actually available."""

    def __init__(self, url: str, fullscreen: bool = True):
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("WebKit2", "4.1")
        from gi.repository import Gtk, WebKit2, GLib

        from gi.repository import Gdk

        self.Gtk = Gtk
        self.GLib = GLib
        self.window = Gtk.Window(title="Sepian")
        self.window.set_default_size(1280, 800)
        self.window.set_decorated(not fullscreen)
        css = Gtk.CssProvider()
        css.load_from_data(b"window { background-color: #0b0e14; }")
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.retries = 0
        self.window.connect("destroy", Gtk.main_quit)
        self.window.connect("key-press-event", self._on_key)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bar.set_border_width(6)
        title = Gtk.Label(label="Sepian")
        title.set_markup("<b>Sepian</b>")
        hint = Gtk.Label(label="F2 — desktop menus")
        hint.set_xalign(1)
        bar.pack_start(title, False, False, 8)
        bar.pack_end(hint, False, False, 8)
        box.pack_start(bar, False, False, 0)

        # Collect page errors so a half-painted animation can be explained
        # instead of guessed at. Installed before any page script runs.
        manager = WebKit2.UserContentManager()
        script = WebKit2.UserScript(
            "window.__homoErrors = [];"
            "window.addEventListener('error', function (e) {"
            "  window.__homoErrors.push(String(e.message) + ' @ ' +"
            "    String(e.filename).split('/').pop() + ':' + e.lineno);"
            "});"
            "window.addEventListener('unhandledrejection', function (e) {"
            "  window.__homoErrors.push('rejection: ' + String(e.reason));"
            "});"
            "window.__homoAnimSwaps = 0;"
            "document.addEventListener('DOMContentLoaded', function () {"
            "  /* count every animation frame the page paints */"
            "  var el = document.getElementById('face-anim');"
            "  if (!el) return;"
            "  new MutationObserver(function () { window.__homoAnimSwaps++; })"
            "    .observe(el, {attributes: true, attributeFilter: ['src']});"
            "});",
            WebKit2.UserContentInjectedFrames.ALL_FRAMES,
            WebKit2.UserScriptInjectionTime.START, [], [])
        manager.add_script(script)
        self.view = WebKit2.WebView.new_with_user_content_manager(manager)
        # Sound: without this WebKit refuses to play anything until the user
        # clicks the page, which silences Sepian's voice and its clips.
        settings = self.view.get_settings()
        settings.set_property("media-playback-requires-user-gesture", False)
        settings.set_property("media-playback-allows-inline", True)
        settings.set_property("enable-webaudio", True)
        self.view.connect("load-changed", self._on_load)
        self.view.connect("load-failed", self._on_failed)
        box.pack_start(self.view, True, True, 0)
        self.window.add(box)

        self.url = url
        self.probe_seconds = 0
        self.view.load_uri(url)
        log(f"loading {url.split('?')[0]}")
        self.window.show_all()
        if fullscreen:
            self.fullscreen_on_tv()

    def fullscreen_on_tv(self) -> None:
        """Fill the portrait screen - the TV - not the one with the pointer.

        The session rotates the TV left through wlr-randr, so its logical
        geometry is 1080x1920 while the laptop panel stays 1366x768. Without
        this, labwc is free to put the view on whichever output is active.
        """
        from gi.repository import Gdk
        display = Gdk.Display.get_default()
        if display is not None:
            for index in range(display.get_n_monitors()):
                geometry = display.get_monitor(index).get_geometry()
                if geometry.height > geometry.width:
                    self.window.fullscreen_on_monitor(
                        Gdk.Screen.get_default(), index)
                    log(f"fullscreen on portrait monitor {index} "
                        f"({geometry.width}x{geometry.height})")
                    return
        self.window.fullscreen()

    # ------------------------------------------------------------- events
    def _on_key(self, _widget, event):
        from gi.repository import Gdk
        if event.keyval in (Gdk.KEY_F2, Gdk.KEY_Escape):
            log("closed from the keyboard")
            self.Gtk.main_quit()
            return True
        return False

    def _on_load(self, _view, event):
        name = str(getattr(event, "value_nick", event)).lower()
        log(f"load event: {name}")
        if "finish" in name:
            self.retries = 0
            log("page finished loading")
            # Sepian's own title proves the real UI loaded, not a stand-in.
            self.GLib.timeout_add_seconds(2, self._report_page)

    def _report_page(self):
        log(f"showing {self.view.get_title()!r} "
            f"({self.view.get_estimated_load_progress():.0%} loaded)")
        return False

    # --------------------------------------------------------------- probe
    def start_probe(self, seconds: float):
        """Log what the face layers are painting, for animation checks.

        The page keeps its state in closures, so the layers themselves are
        the observable thing: if face-anim keeps the same picture, the
        animation is not stepping.
        """
        self.probe_ticks = int(max(1, seconds) * 2)
        self.GLib.timeout_add(500, self._probe)

    def _probe(self):
        script = ("JSON.stringify({base: (document.getElementById('face-base')||{}).src||'',"
                  " anim: (document.getElementById('face-anim')||{}).src||'',"
                  " mood: (document.getElementById('face-mood')||{}).src||'',"
                  " swaps: (window.__homoAnimSwaps||0),"
                  " errors: (window.__homoErrors||[]).slice(-2)})")
        self.view.evaluate_javascript(script, -1, None, None, None,
                                      self._probe_done, None)
        self.probe_ticks -= 1
        return self.probe_ticks > 0

    def _probe_done(self, view, result, _data):
        try:
            text = view.evaluate_javascript_finish(result).to_string()
        except Exception as exc:                   # noqa: BLE001
            log(f"probe failed: {exc}")
            return
        import json as _json
        try:
            state = _json.loads(text)
        except ValueError:
            log(f"probe {text}")
            return
        def tag(url):
            if not url:
                return "-"
            piece = url.split("?")
            key = ""
            if len(piece) > 1:
                for part in piece[1].split("&"):
                    if part.startswith("k="):
                        key = " " + part
            return piece[0].rsplit("/", 1)[-1] + key
        line = (f"probe base={tag(state['base'])} anim={tag(state['anim'])} "
                f"mood={tag(state['mood'])} swaps={state.get('swaps', 0)}")
        errors = state.get("errors") or []
        if errors:
            line += " errors=" + " | ".join(str(e)[:160] for e in errors)
        log(line)

    def _on_failed(self, _view, _event, uri, error):
        self.retries += 1
        log(f"load failed for {str(uri).split('?')[0]}: {error.message} "
            f"(attempt {self.retries})")
        waiting = self.retries <= self.MAX_RETRIES
        note = ("Sepian is still starting; this page retries by itself."
                if waiting else
                "Sepian is not answering. Start it from the desktop: "
                "Sepian → Start Sepian.")
        self.view.load_html(
            "<html><body style='background:#0b0e14;color:#e6e8ee;"
            "font-family:sans-serif;padding:48px'>"
            "<h2>Waiting for Sepian…</h2>"
            f"<p style='color:#8b93a7'>Tried {str(uri).split('?')[0]}</p>"
            f"<p>{note}</p>"
            "<p style='color:#8b93a7'>F2 returns to the desktop.</p>"
            "</body></html>", "file:///")
        if waiting:
            self.GLib.timeout_add_seconds(3, self._retry)
        return True

    MAX_RETRIES = 30

    def _retry(self):
        self.view.load_uri(self.url)
        return False                     # one shot; the next failure reschedules

    def run(self) -> int:
        self.Gtk.main()
        return 0


def self_test() -> int:
    failures = []
    print(f"[PASS] the token path is {TOKEN_FILE}"
          if TOKEN_FILE.parent.exists() else
          f"[PASS] the token path is {TOKEN_FILE} (not created yet)")

    def check(name, condition, detail=""):
        print(f"[{'PASS' if condition else 'FAIL'}] {name}")
        if not condition:
            failures.append(name)
        if detail:
            print(f"        {detail}")

    token = web_token()
    check("the web token reads as a single line", "\n" not in token,
          f"{len(token)} characters")
    local = sepian_url(prefer_tunnel=False)
    check("the local page is a 127.0.0.1 URL", local.startswith(
        f"http://127.0.0.1:{PORT}/"), local.split("?")[0])
    check("the token is passed in the query string",
          bool(token) == ("?t=" in local),
          "token present" if token else "no token file yet")
    chosen = sepian_url()
    check("the screen uses the tunnel or falls back to the local server",
          chosen.startswith(tunnel_url()) if (tunnel_url() and reachable(
              tunnel_url() + "/")) else chosen == local,
          f"tunnel {tunnel_url() or '(none)'} -> {chosen.split('?')[0]}")
    try:
        import gi
        gi.require_version("WebKit2", "4.1")
        from gi.repository import WebKit2          # noqa: F401
        check("WebKitGTK is installed", True)
    except Exception as exc:                       # noqa: BLE001
        check("WebKitGTK is installed", False, str(exc))
    check("the viewer calls itself Sepian as the main screen",
          "Sepian as the main screen" in __doc__)

    print()
    if failures:
        print(f"{len(failures)} failure(s): {', '.join(failures)}")
        return 1
    print("all Sepian view checks passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sepian as the main screen")
    parser.add_argument("--url", default="", help="page to show")
    parser.add_argument("--windowed", action="store_true")
    parser.add_argument("--local", action="store_true",
                        help="show the local server instead of the tunnel")
    parser.add_argument("--probe", type=float, default=0,
                        help="log the painted face layers for N seconds")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    try:
        viewer = Viewer(args.url or sepian_url(prefer_tunnel=not args.local),
                        fullscreen=not args.windowed)
    except Exception as exc:                       # noqa: BLE001
        log(f"could not open: {exc}")
        print(f"Could not open the Sepian view: {exc}", file=sys.stderr)
        return 1
    if args.probe:
        viewer.start_probe(args.probe)
    return viewer.run()


if __name__ == "__main__":
    raise SystemExit(main())
