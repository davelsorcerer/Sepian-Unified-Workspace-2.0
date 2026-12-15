#!/usr/bin/env python3
"""
blink_window.py - a "magic window" for Blink cameras.

The same painted window as magic_window.py, with the local time, the weather,
and a Blink camera behind the glass. Blink cameras sleep between views and
Blink ends a live view after a short while, so the window reopens it by itself
after a few seconds while the page is on screen, and only falls back to the
camera's latest still when it cannot; nothing is faked, and the page says
which of the two it is showing.

It reuses Sepian's Blink plugin (plugins/blink_cam_plugin.py), so the sign-in,
token file, camera list, snapshots and live session are exactly the ones the
/blink page uses. The window styles and weather code come from magic_window.py
so both windows look and read alike.

    blink-window                        # first Blink camera, colonial window
    blink-window --style gothic         # a different window
    blink-window --styles               # every window style
    blink-window --camera "Front Door"  # a particular camera
    blink-window --no-autolive          # open stills; press L for live

In the page W cycles the window style, P cycles the pane grid, T turns the
picture, L starts or stops Blink's live view, A arms or disarms the camera,
R takes a fresh snapshot, F is fullscreen, and left/right switch cameras.
Blink ends a live view after a short while (normally well under two minutes),
so the page reopens it after a short pause and shows a reconnecting state in
the meantime. A hidden page, or --no-reconnect, lets the camera sleep.

Options:
  --style NAME      window style to start with (default: colonial)
  --styles          list the window styles and exit
  --camera NAME     camera to show first (default: first on the account)
  --title TEXT      a fixed title instead of the camera name
  --panes RxC       pane grid to start with (default: the style's own)
  --rotate DEG      turn the picture right: 0, 90, 180 or 270
  --no-autolive     do not start a live view when the page opens
  --live-max SEC    reopen the live view after this long (default 120)
  --no-reconnect    stay on the last still when Blink ends the live view
  --where PLACE     weather location (default: guessed from the network)
  --units {c,f}     temperature and precipitation units (default: c)
  --no-weather      do not fetch the weather
  --port N          port to serve on (default 8773)
  --host ADDR       bind address (default 127.0.0.1)
  --width PX        downscale live frames to this width (0 = native)
  --fps N           frames per second sent to the browser (default 12)
  --quality N       MJPEG quality, 1 best .. 31 smallest (default 6)
  --open            open the page (the default)
  --no-open         do not open a browser
  --verbose         log requests and ffmpeg commands
"""
from __future__ import annotations

import argparse
import json
import os
import re
import select
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# The window itself is shared with the Wyze app: same styles, same weather.
from magic_window import (STYLES, Weather, camera_slug, parse_panes,
                          port_open, pretty_name)

try:
    from plugins.blink_cam_plugin import BLINKPY_AVAILABLE, BlinkCamPlugin
    BLINK_IMPORT_ERROR = ""
except Exception as exc:  # blinkpy or the plugin is missing
    BlinkCamPlugin = None  # type: ignore[assignment]
    BLINKPY_AVAILABLE = False
    BLINK_IMPORT_ERROR = str(exc)

VERSION = "1.1"
DEFAULT_PORT = 8773
BOUNDARY = "blinkwindow"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


def styles_payload():
    return [
        {
            "slug": slug,
            "label": item["label"],
            "blurb": item["blurb"],
            "panes": list(item["panes"]),
            "tall": list(item["tall"]),
        }
        for slug, item in STYLES.items()
    ]


def print_styles() -> None:
    print("Window styles:")
    for slug, item in STYLES.items():
        cols, rows = item["panes"]
        print("  %-10s %-11s %s  (%dx%d panes)" % (
            slug, item["label"], item["blurb"], cols, rows))
    print("\nLaunch one with:  blink-window --style gothic")


# ---------------------------------------------------------------------------
# The Blink account, shared by every request
# ---------------------------------------------------------------------------

class BlinkBridge:
    """The Blink plugin, the camera list, and the one live session allowed.

    Blink is slow and its calls must not run on the request thread unless the
    request is waiting for them, so a background thread keeps the camera list
    and battery/motion status fresh; the page only ever reads that snapshot.
    """

    REFRESH = 60.0

    def __init__(self, verbose: bool = False) -> None:
        self.verbose = verbose
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.connecting = False
        # One silent attempt to reuse a saved token. After it fails, wait for
        # the sign-in form: retrying on a timer earns a 429 from Blink and
        # would block the real sign-in.
        self.auto_connect = True
        self.error = ""
        self.state: dict = {
            "ok": True,
            "connected": False,
            "needs_code": False,
            "cameras": [],
            "error": "",
        }
        self.state_at = 0.0
        self.refreshed_at = 0.0
        self.plugin = None
        if BlinkCamPlugin is not None:
            try:
                self.plugin = BlinkCamPlugin()
            except Exception as exc:
                self.error = "could not start the Blink plugin: %s" % exc
        self.live = LiveSession(self)
        threading.Thread(target=self.run, daemon=True,
                         name="blink-state").start()

    # -- status ----------------------------------------------------------
    def ready(self) -> bool:
        return self.plugin is not None

    def run(self) -> None:
        while not self.stopped.is_set():
            if not self.connecting:
                self.refresh()
                self.live.watch()
            self.stopped.wait(4.0)

    def refresh(self) -> None:
        plugin = self.plugin
        if plugin is None:
            return
        with self.lock:
            auto = self.auto_connect
        try:
            state = plugin.web_state() if auto else plugin.status()
        except Exception as exc:
            state = None
            if self.verbose:
                sys.stderr.write("blink state: %s\n" % exc)
        if isinstance(state, dict):
            with self.lock:
                if auto:
                    self.state = state
                else:
                    merged = dict(self.state)
                    merged.update(state)
                    self.state = merged
                self.state_at = time.time()
                if auto and not state.get("connected"):
                    self.auto_connect = False
        now = time.time()
        if (self.connected() and now - self.refreshed_at > self.REFRESH):
            self.refreshed_at = now
            try:
                plugin.web_refresh()
            except Exception:
                pass

    def connected(self) -> bool:
        with self.lock:
            return bool(self.state.get("connected"))

    def payload(self) -> dict:
        with self.lock:
            state = dict(self.state)
            live = self.live.as_dict()
        cameras = []
        for item in state.get("cameras") or []:
            name = str(item.get("name") or "")
            if not name:
                continue
            cameras.append({
                "slug": camera_slug(name),
                "name": name,
                "online": bool(item.get("online")),
                "armed": bool(item.get("armed")),
                "motion": bool(item.get("motion")),
                "battery": item.get("battery"),
                "voltage": item.get("battery_voltage"),
                "temperature": item.get("temperature_c"),
                "wifi": item.get("wifi"),
                "lastMotion": item.get("last_motion") or 0,
            })
        setup = state.get("setup") or {}
        return {
            "ok": True,
            "connected": bool(state.get("connected")),
            "connecting": self.connecting,
            "needsCode": bool(state.get("needs_code")),
            "cameras": cameras,
            "live": live,
            "error": str(state.get("error") or self.error or ""),
            "setup": {
                "blinkpy": bool(setup.get("blinkpy", BLINKPY_AVAILABLE)),
                "importError": BLINK_IMPORT_ERROR,
                "tokenFile": setup.get("token_file") or "",
            },
            "updated": self.state_at,
        }

    def camera_name(self, slug: str) -> str:
        for camera in self.payload()["cameras"]:
            if camera["slug"] == slug:
                return camera["name"]
        return ""

    # -- actions ---------------------------------------------------------
    def connect(self, email: str = "", password: str = "",
                code: str = "") -> dict:
        plugin = self.plugin
        if plugin is None:
            return {"ok": False, "connected": False, "needsCode": False,
                    "cameras": [], "error": BLINK_IMPORT_ERROR or
                    "blinkpy is not available"}
        with self.lock:
            if self.connecting:
                return {"ok": False, "connected": False, "needsCode": False,
                        "cameras": [], "error": "Already connecting to Blink."}
            self.connecting = True
            self.auto_connect = True
        state = {}
        try:
            state = plugin.web_connect(str(email or ""), str(password or ""),
                                       str(code or ""))
        except Exception as exc:
            state = {"ok": False, "error": str(exc)}
        finally:
            with self.lock:
                self.connecting = False
                if not state.get("connected"):
                    self.auto_connect = False
        if isinstance(state, dict):
            with self.lock:
                self.state = dict(state)
                self.state_at = time.time()
        payload = self.payload()
        payload["ok"] = bool(payload["connected"])
        payload["error"] = str(state.get("error") or payload["error"] or "")
        return payload

    def image(self, name: str, force: bool = False):
        plugin = self.plugin
        if plugin is None or not name:
            return None
        with self.lock:
            try:
                return plugin.web_image(name, bool(force))
            except Exception as exc:
                self.error = str(exc)
                return None

    def snapshot(self, name: str) -> dict:
        plugin = self.plugin
        if plugin is None or not name:
            return {"ok": False, "error": "Blink is not connected."}
        with self.lock:
            try:
                return plugin.web_snapshot(name)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

    def arm(self, on: bool, name: str = "") -> dict:
        plugin = self.plugin
        if plugin is None:
            return {"ok": False, "error": "Blink is not connected."}
        with self.lock:
            try:
                return plugin.web_arm(bool(on), name)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

    def close(self) -> None:
        self.stopped.set()
        self.live.stop("")


# ---------------------------------------------------------------------------
# One Blink live view, with ffmpeg turning its immis stream into MJPEG
# ---------------------------------------------------------------------------

class LiveSession:
    """Blink's live view lasts only as long as Blink allows, so this owns it.

    The plugin opens the session and serves it on a loopback TCP port. ffmpeg
    reads that port (Blink sends MPEG-TS) and this app republishes JPEG frames.
    When the session ends, when the video goes quiet, when the time limit is
    reached, or when no page is watching, the session is closed and the camera
    is left to sleep. The page decides whether to open a new one; this class
    only records why the session ended.
    """

    def __init__(self, bridge: BlinkBridge) -> None:
        self.bridge = bridge
        self.viewer = None
        self.lock = threading.RLock()
        self.relay = None
        self.slug = ""
        self.camera = ""
        self.url = ""
        self.started = 0.0
        self.ended = ""
        self.ended_at = 0.0
        self.starting = False
        self.max_seconds = 120.0
        self.viewers = 0
        self.last_viewer = 0.0

    def active(self) -> bool:
        with self.lock:
            return bool(self.relay is not None and not self.relay.done)

    def as_dict(self) -> dict:
        with self.lock:
            active = bool(self.relay is not None and not self.relay.done)
            return {
                "active": active,
                "starting": self.starting,
                "slug": self.slug if active else "",
                "camera": self.camera if active else "",
                "started": self.started,
                "ended": self.ended,
                "endedAt": self.ended_at,
                "frames": self.relay.frames if self.relay is not None else 0,
            }

    def start(self, slug: str, name: str) -> dict:
        plugin = self.bridge.plugin
        if plugin is None:
            return {"ok": False, "error": "Blink is not available."}
        with self.lock:
            if self.starting:
                return {"ok": False,
                        "error": "Blink is already opening a live view."}
            if (self.relay is not None and not self.relay.done
                    and self.slug == slug):
                return {"ok": True, **self.as_dict()}
            self.starting = True
        self.stop("", quiet=True)
        try:
            answer = plugin.web_live_start(name)
        except Exception as exc:
            answer = {"ok": False, "error": str(exc)}
        if not isinstance(answer, dict):
            answer = {"ok": False, "error": "Blink sent no answer."}
        if not answer.get("ok"):
            message = str(answer.get("error") or
                          "Blink would not open a live view.")
            with self.lock:
                self.starting = False
                self.ended = message
                self.ended_at = time.time()
            return {"ok": False, "error": message}
        url = plugin.live_url()
        if not url:
            try:
                plugin.web_live_stop()
            except Exception:
                pass
            with self.lock:
                self.starting = False
                self.ended = "Blink opened no stream for that camera."
                self.ended_at = time.time()
            return {"ok": False, "error": self.ended}
        with self.lock:
            self.slug = slug
            self.camera = str(answer.get("camera") or name)
            self.url = url
            self.started = time.time()
            self.ended = ""
            self.ended_at = 0.0
            self.last_viewer = time.time()
            self.relay = Relay(self, url)
            self.starting = False
            return {"ok": True, **self.as_dict()}

    def stop(self, reason: str = "Live view stopped.",
             quiet: bool = False) -> dict:
        with self.lock:
            relay, self.relay = self.relay, None
            self.url = ""
            self.slug = ""
            self.camera = ""
            if not quiet:
                self.ended = reason
                self.ended_at = time.time()
            state = self.as_dict()
        if relay is not None:
            relay.close()
        plugin = self.bridge.plugin
        if plugin is not None:
            try:
                plugin.web_live_stop()
            except Exception:
                pass
        return {"ok": True, **state}

    def finish(self, reason: str) -> None:
        self.stop(reason)

    def viewer_added(self) -> None:
        with self.lock:
            self.viewers += 1
            self.last_viewer = time.time()

    def viewer_removed(self) -> None:
        with self.lock:
            self.viewers = max(0, self.viewers - 1)
            self.last_viewer = time.time()

    def watch(self) -> None:
        with self.lock:
            relay = self.relay
            if relay is None:
                return
            now = time.time()
            reason = ""
            if relay.done:
                reason = "Blink ended the live view."
            elif self.started and now - self.started > self.max_seconds:
                reason = "The live view reached its time limit."
            elif relay.frames and now - relay.last_frame > 15.0:
                reason = "The live view went quiet."
            elif not relay.frames and now - self.started > 25.0:
                reason = relay.error or "Blink did not send any video."
            elif self.viewers <= 0 and now - self.last_viewer > 25.0:
                reason = ""
            else:
                return
        self.stop(reason)


class Relay:
    """ffmpeg reading Blink's loopback stream, republished as JPEG frames."""

    def __init__(self, live: LiveSession, url: str) -> None:
        self.live = live
        self.url = url
        self.condition = threading.Condition()
        self.frame = b""
        self.seq = 0
        self.frames = 0
        self.last_frame = 0.0
        self.done = False
        self.error = ""
        self.closed = False
        self.producer = None
        threading.Thread(target=self.run, daemon=True,
                         name="blink-live").start()

    def publish(self, frame: bytes) -> None:
        with self.condition:
            self.frame = frame
            self.seq += 1
            self.frames += 1
            self.last_frame = time.time()
            self.condition.notify_all()

    def finish(self) -> None:
        with self.condition:
            self.done = True
            self.condition.notify_all()

    def close(self) -> None:
        self.closed = True
        producer = self.producer
        if producer is not None and producer.poll() is None:
            try:
                producer.kill()
            except OSError:
                pass
        with self.condition:
            self.condition.notify_all()

    def wait_frame(self, timeout: float) -> bool:
        with self.condition:
            self.condition.wait_for(
                lambda: bool(self.frame) or self.done, timeout)
            return bool(self.frame)

    def wait_next(self, seen: int, timeout: float):
        with self.condition:
            self.condition.wait_for(
                lambda: self.seq != seen or self.done, timeout)
            return self.frame, self.seq, self.done

    def run(self) -> None:
        viewer = self.live.viewer
        if viewer is None:
            self.error = "the window is not ready"
            self.finish()
            return
        command = viewer.ffmpeg_command(self.url)
        if viewer.verbose:
            sys.stderr.write("ffmpeg %s\n" % " ".join(command))
        try:
            producer = subprocess.Popen(
                command, stdout=subprocess.PIPE, bufsize=0,
                stderr=None if viewer.verbose else subprocess.DEVNULL)
        except OSError as exc:
            self.error = str(exc)
            self.finish()
            return
        self.producer = producer
        buffer = b""
        try:
            while not self.closed:
                ready, _, _ = select.select([producer.stdout], [], [], 0.5)
                if not ready:
                    if producer.poll() is not None:
                        break
                    continue
                chunk = producer.stdout.read(65536)
                if not chunk:
                    break
                buffer += chunk
                while True:
                    start = buffer.find(b"\xff\xd8")
                    if start < 0:
                        buffer = buffer[-2:]
                        break
                    end = buffer.find(b"\xff\xd9", start + 2)
                    if end < 0:
                        buffer = buffer[start:]
                        break
                    self.publish(buffer[start:end + 2])
                    buffer = buffer[end + 2:]
        finally:
            if producer.poll() is None:
                try:
                    producer.kill()
                except OSError:
                    pass
            try:
                producer.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            try:
                producer.stdout.close()
            except OSError:
                pass
            if not self.frames and not self.error:
                self.error = "Blink sent no video."
            self.finish()


# ---------------------------------------------------------------------------
# The window's settings
# ---------------------------------------------------------------------------

class Viewer:
    def __init__(self, args: argparse.Namespace, bridge: BlinkBridge,
                 weather: Weather, panes=None) -> None:
        self.bridge = bridge
        self.weather = weather
        self.width = max(0, int(args.width))
        self.fps = max(1, min(30, int(args.fps)))
        self.quality = max(1, min(31, int(args.quality)))
        self.rotate = int(args.rotate) % 360
        self.panes = panes or STYLES[args.style]["panes"]
        self.autolive = not bool(args.no_autolive)
        self.reconnect = not bool(args.no_reconnect)
        self.camera = str(args.camera or "").strip()
        self.title = str(args.title or "").strip()
        self.verbose = bool(args.verbose)
        bridge.live.viewer = self
        bridge.live.max_seconds = max(20.0, float(args.live_max))

    def camera_name(self, slug: str) -> str:
        return self.bridge.camera_name(slug)

    def selected(self, cameras) -> str:
        wanted = camera_slug(self.camera) if self.camera else ""
        for camera in cameras:
            if wanted and camera["slug"] == wanted:
                return camera["slug"]
        for camera in cameras:
            if wanted and wanted in camera["slug"]:
                return camera["slug"]
        return cameras[0]["slug"] if cameras else ""

    def state_payload(self) -> dict:
        payload = self.bridge.payload()
        cameras = payload["cameras"]
        selected = self.selected(cameras)
        name = ""
        for camera in cameras:
            if camera["slug"] == selected:
                name = camera["name"]
                break
        payload.update({
            "styles": styles_payload(),
            "selected": selected,
            "title": self.title or name,
            "customTitle": bool(self.title),
            "autolive": self.autolive,
            "reconnect": self.reconnect,
            "rotate": self.rotate,
            "panes": "%dx%d" % self.panes,
            "weather": self.weather.as_dict(),
        })
        return payload

    def ffmpeg_command(self, url: str) -> list[str]:
        command = [
            shutil.which("ffmpeg") or "ffmpeg",
            "-hide_banner", "-loglevel", "error", "-nostdin",
            # No -fflags nobuffer: with Blink's MPEG-TS over TCP it decodes
            # no frames at all (checked against a local TCP mpegts source).
            "-flags", "low_delay",
            # The payload is raw MPEG-TS, so name it: probing a bare TCP stream
            # with no container hint can give up before the first frame.
            "-f", "mpegts",
            "-i", url, "-an",
        ]
        if self.width:
            command += ["-vf", "scale=min(%d\\,iw):-2" % self.width]
        command += [
            "-pix_fmt", "yuvj420p",
            "-f", "mjpeg", "-q:v", str(self.quality),
            "-r", str(self.fps), "pipe:1",
        ]
        return command


VIEWER: "Viewer | None" = None


class Handler(BaseHTTPRequestHandler):
    server_version = "BlinkWindow/%s" % VERSION
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        if VIEWER and VIEWER.verbose:
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    # -- routing ---------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            return self.send_html(INDEX_HTML)
        if path == "/stream.mjpeg":
            return self.send_stream(query)
        if path == "/still":
            return self.send_still(query)
        if path == "/api/state":
            return self.send_json(VIEWER.state_payload())
        if path == "/api/live":
            return self.send_json(self.live_payload(query))
        if path == "/api/arm":
            return self.send_json(self.arm_payload(query))
        if path == "/api/snapshot":
            return self.send_json(self.snapshot_payload(query))
        if path == "/api/rotate":
            return self.send_json(self.rotate_payload(query))
        if path == "/api/weather":
            return self.send_json(VIEWER.weather.as_dict())
        if path == "/api/health":
            payload = VIEWER.bridge.payload()
            return self.send_json({
                "ok": True,
                "version": VERSION,
                "connected": payload["connected"],
                "cameras": len(payload["cameras"]),
                "live": payload["live"]["active"],
                "liveCamera": payload["live"]["camera"],
                "rotate": VIEWER.rotate,
            })
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        return self.send_text(404, "Not found")

    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/api/connect":
            body = self.read_json()
            return self.send_json(VIEWER.bridge.connect(
                str(body.get("email") or ""),
                str(body.get("password") or ""),
                str(body.get("code") or "")))
        return self.send_text(404, "Not found")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()

    # -- payloads --------------------------------------------------------
    def live_payload(self, query):
        wanted = (query.get("on") or [""])[0].strip().lower()
        source = (query.get("src") or [""])[0].strip()
        live = VIEWER.bridge.live
        if wanted in ("0", "off", "false"):
            return live.stop("Live view stopped.")
        if wanted not in ("1", "on", "true"):
            return {"ok": True, **live.as_dict()}
        if not SLUG_RE.match(source):
            return {"ok": False, "error": "bad camera name"}
        name = VIEWER.camera_name(source)
        if not name:
            return {"ok": False, "error": "Blink does not list that camera"}
        return live.start(source, name)

    def arm_payload(self, query):
        wanted = (query.get("on") or [""])[0].strip().lower()
        source = (query.get("src") or [""])[0].strip()
        if wanted not in ("0", "1", "on", "off", "true", "false"):
            return {"ok": False, "error": "on must be 0 or 1"}
        name = VIEWER.camera_name(source) if source else ""
        if source and not name:
            return {"ok": False, "error": "Blink does not list that camera"}
        answer = VIEWER.bridge.arm(wanted in ("1", "on", "true"), name)
        answer.setdefault("ok", False)
        return answer

    def snapshot_payload(self, query):
        source = (query.get("src") or [""])[0].strip()
        name = VIEWER.camera_name(source) if source else ""
        if not name:
            return {"ok": False, "error": "Blink does not list that camera"}
        return VIEWER.bridge.snapshot(name)

    def rotate_payload(self, query):
        wanted = (query.get("deg") or [""])[0].strip()
        if wanted:
            try:
                degrees = int(wanted) % 360
            except ValueError:
                degrees = None
            if degrees not in (0, 90, 180, 270):
                return {"ok": False, "rotate": VIEWER.rotate,
                        "error": "deg must be 0, 90, 180 or 270"}
            VIEWER.rotate = degrees
        return {"ok": True, "rotate": VIEWER.rotate}

    # -- the picture -----------------------------------------------------
    def send_stream(self, query):
        source = (query.get("src") or [""])[0].strip()
        if not SLUG_RE.match(source):
            return self.send_text(400, "Give a camera name, for example ?src=front_door")
        live = VIEWER.bridge.live
        with live.lock:
            relay = live.relay
        if relay is None or not live.active():
            return self.send_text(409, "Blink is not showing a live view.")
        live.viewer_added()
        try:
            if not relay.wait_frame(15.0):
                return self.send_text(503, relay.error or
                                      "Blink has not sent a frame yet.")
            self.send_response(200)
            self.send_header(
                "Content-Type",
                "multipart/x-mixed-replace; boundary=%s" % BOUNDARY)
            self.send_header("Cache-Control",
                             "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.connection.settimeout(15.0)
            seen = -1
            while True:
                frame, seq, done = relay.wait_next(seen, 15.0)
                if seq == seen:
                    return
                seen = seq
                self.wfile.write(
                    b"--" + BOUNDARY.encode() + b"\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Content-Length: " + str(len(frame)).encode() + b"\r\n"
                    b"\r\n" + frame + b"\r\n")
                self.wfile.flush()
                if done and seq == seen:
                    return
        except (OSError, ValueError):
            pass
        finally:
            live.viewer_removed()

    def send_still(self, query):
        source = (query.get("src") or [""])[0].strip()
        force = (query.get("force") or [""])[0].lower() in ("1", "true", "yes")
        name = VIEWER.camera_name(source) if source else ""
        if not name:
            return self.send_text(404, "Blink does not list that camera.")
        path = VIEWER.bridge.image(name, force)
        if path is None:
            return self.send_text(404, "Blink has no picture for that camera yet.")
        try:
            data = path.read_bytes()
        except OSError:
            return self.send_text(404, "The picture is not readable.")
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # -- responses -------------------------------------------------------
    def send_html(self, text: str):
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_text(self, status: int, text: str):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if length <= 0 or length > 65536:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#08090a">
<title>Blink Window</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Crect x='1.5' y='1.5' width='13' height='13' rx='1.2' fill='%23efe9dc'/%3E%3Cpath d='M8 1.5v13M1.5 8h13' stroke='%23202622' stroke-width='1.4'/%3E%3C/svg%3E">
<style>
:root{
  --bar: clamp(7px, 1.1vmin, 16px);
  --frame: clamp(16px, 2.6vmin, 40px);
  --radius: 10px;
  --ink:#f5f1e8;
  --dim:#a8a294;
  --live:#ff6a5e;
  --line:rgba(255,255,255,.12);
  --panel:rgba(15,14,12,.74);
  --wx:#ffc279;
}
*{box-sizing:border-box}
html,body{height:100%;height:100dvh}
body{
  margin:0;overflow:hidden;color:var(--ink);background:#08090a;
  font:15px/1.45 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  -webkit-font-smoothing:antialiased;
  --frame-hi:#fcf9f2;--frame-mid:#e6e0d3;--frame-lo:#bcb5a5;
  --bar-hi:#f9f6ef;--bar-mid:#ded9cc;--bar-lo:#8f887a;
  --sill-hi:#f1ede3;--sill-mid:#d5cec0;--sill-lo:#a9a294;
  --glass:rgba(255,244,220,.05);
  --edge:rgba(255,255,255,.55);
  --wall-a:#26231d;--wall-b:#121210;--wall-c:#080807;
}
.wall{position:fixed;inset:0;z-index:0;
  background:radial-gradient(78% 62% at 50% 26%,var(--wall-a) 0%,var(--wall-b) 54%,var(--wall-c) 100%);}
.wall::after{content:"";position:absolute;inset:0;opacity:.4;
  background-image:repeating-linear-gradient(0deg,rgba(255,255,255,.02) 0 1px,transparent 1px 4px);}
.spill{position:absolute;left:6%;right:6%;bottom:-6%;height:34vh;filter:blur(12px);
  background:radial-gradient(55% 90% at 50% 0,rgba(255,196,128,.12),transparent 72%);}
.window{position:absolute;inset:5vmin 5vmin 10vmin 5vmin;z-index:2}
.frame{position:relative;width:100%;height:100%;padding:var(--frame);border-radius:var(--radius);
  background:linear-gradient(152deg,var(--frame-hi) 0%,var(--frame-mid) 26%,var(--frame-lo) 60%,var(--frame-mid) 82%,var(--frame-hi) 100%);
  box-shadow:
    inset 0 2px 0 var(--edge),
    0 0 0 1px rgba(0,0,0,.62),
    0 0 0 7px rgba(0,0,0,.22),
    0 44px 80px rgba(0,0,0,.72);}
.frame::before{content:"";position:absolute;inset:0;border-radius:inherit;pointer-events:none}
.frame::after{content:"";position:absolute;inset:calc(var(--frame) * -0.5);
  border-radius:calc(var(--radius) + 6px);pointer-events:none;
  box-shadow:inset 0 0 0 1px rgba(255,255,255,.08)}
.opening{position:relative;width:100%;height:100%;overflow:hidden;border-radius:2px;background:#030405;
  box-shadow:inset 0 0 0 2px rgba(0,0,0,.75),inset 0 0 90px rgba(0,0,0,.72)}
#feed,#still{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block;
  background:#030405;user-select:none;-webkit-user-drag:none;
  transform-origin:50% 50%;transition:opacity .35s ease,filter .4s ease}
#feed[hidden],#still[hidden]{display:none}
#still{opacity:.98}
.vignette{position:absolute;inset:0;pointer-events:none;
  background:radial-gradient(120% 90% at 50% 50%,transparent 52%,rgba(0,0,0,.4) 100%)}
.muntins{position:absolute;inset:0;pointer-events:none;z-index:2}
.muntin{position:absolute;box-shadow:0 0 16px rgba(0,0,0,.6);border-radius:1px}
.muntin.v{top:0;bottom:0;width:var(--bar);transform:translateX(-50%);
  background:linear-gradient(90deg,var(--bar-hi),var(--bar-mid) 46%,var(--bar-lo) 80%,var(--bar-hi));}
.muntin.h{left:0;right:0;height:var(--bar);transform:translateY(-50%);
  background:linear-gradient(180deg,var(--bar-hi),var(--bar-mid) 46%,var(--bar-lo) 80%,var(--bar-hi));}
.glass{position:absolute;inset:0;pointer-events:none;mix-blend-mode:screen;z-index:3;
  background:
    linear-gradient(114deg,
      rgba(255,255,255,.09) 0%, rgba(255,255,255,.03) 18%,
      rgba(255,255,255,0) 42%, rgba(160,190,255,.04) 66%,
      rgba(255,255,255,.07) 88%, rgba(255,255,255,.02) 100%),
    radial-gradient(75% 55% at 16% 4%, rgba(255,255,255,.10), transparent 62%);}
.glass::after{content:"";position:absolute;inset:0;background:var(--glass)}
.reconnect{position:absolute;inset:0;z-index:4;display:grid;place-items:center;
  pointer-events:none;padding:6%;
  background:radial-gradient(62% 62% at 50% 52%,rgba(5,5,6,.55),rgba(5,5,6,.1) 72%,transparent 100%)}
.reconnect[hidden]{display:none}
.reconnectCard{display:flex;align-items:center;gap:13px;max-width:min(420px,92%);
  padding:13px 18px 14px;border-radius:14px;background:rgba(15,14,12,.84);
  border:1px solid rgba(255,196,128,.34);box-shadow:0 18px 44px rgba(0,0,0,.55);
  backdrop-filter:blur(8px);text-align:left}
.reconnectText{display:flex;flex-direction:column;gap:2px;min-width:0;line-height:1.35}
.reconnectText b{font-size:13.5px;font-weight:600;letter-spacing:.02em;color:#ffd7a0}
.reconnectText span{font-size:12px;color:var(--dim)}
.spinner{flex-shrink:0;width:22px;height:22px;border-radius:50%;
  border:2px solid rgba(255,196,128,.2);border-top-color:#ffc279;
  animation:spin .95s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
body.reconnecting #feed{filter:saturate(.9) brightness(.72)}
.sill{position:absolute;left:calc(var(--frame) * -1 - 2.6vmin);right:calc(var(--frame) * -1 - 2.6vmin);
  bottom:calc(var(--frame) * -1 - 3.4vmin);height:3.4vmin;border-radius:3px;z-index:3;
  background:linear-gradient(180deg,var(--sill-hi) 0%,var(--sill-mid) 42%,var(--sill-lo) 100%);
  box-shadow:0 22px 38px rgba(0,0,0,.6),inset 0 1px 0 rgba(255,255,255,.55),inset 0 -1px 0 rgba(0,0,0,.35);}
body[data-style="gothic"]{
  --radius:7px;--frame:clamp(20px,3vmin,46px);
  --frame-hi:#5f4230;--frame-mid:#3b261a;--frame-lo:#1c110a;
  --bar-hi:#6d4c35;--bar-mid:#40281a;--bar-lo:#190e08;
  --sill-hi:#5f4230;--sill-mid:#3b261a;--sill-lo:#150c07;
  --edge:rgba(255,220,170,.22);--glass:rgba(130,150,190,.07);
  --wall-a:#26201a;--wall-b:#110e0b;--wall-c:#070605;
}
body[data-style="gothic"] .opening{border-radius:44% 44% 3px 3px / 20% 20% 3px 3px}
body[data-style="victorian"]{
  --radius:9px;--frame:clamp(18px,2.9vmin,44px);
  --frame-hi:#2f6a55;--frame-mid:#1a4738;--frame-lo:#0a211a;
  --bar-hi:#3f7f68;--bar-mid:#1e503f;--bar-lo:#081b15;
  --sill-hi:#2f6a55;--sill-mid:#1a4738;--sill-lo:#071a14;
  --edge:rgba(230,205,150,.22);--glass:rgba(200,220,190,.05);
  --wall-a:#20241d;--wall-b:#101310;--wall-c:#070807;
}
body[data-style="victorian"] .frame::before{
  box-shadow:
    inset 0 0 0 2px rgba(201,166,97,.55),
    inset 0 0 0 6px rgba(0,0,0,.35),
    inset 0 0 0 7px rgba(201,166,97,.28);}
body[data-style="modern"]{
  --radius:2px;--frame:clamp(9px,1.3vmin,20px);--bar:clamp(4px,.6vmin,8px);
  --frame-hi:#4c5158;--frame-mid:#2c3035;--frame-lo:#141719;
  --bar-hi:#5d636b;--bar-mid:#34393f;--bar-lo:#0f1214;
  --sill-hi:#3c4147;--sill-mid:#24282c;--sill-lo:#0d0f11;
  --edge:rgba(255,255,255,.16);--glass:rgba(160,200,255,.05);
  --wall-a:#1b1e22;--wall-b:#0d0f11;--wall-c:#060708;
}
body[data-style="modern"] .sill{height:1.4vmin;bottom:calc(var(--frame) * -1 - 1.5vmin)}
body[data-style="farmhouse"]{
  --frame-hi:#faf7ef;--frame-mid:#e9e4d8;--frame-lo:#cec7b7;
  --bar-hi:#faf7ef;--bar-mid:#e5e0d3;--bar-lo:#a9a294;
  --sill-hi:#f4f0e6;--sill-mid:#ddd7c9;--sill-lo:#b3ac9d;
  --edge:rgba(255,255,255,.7);--glass:rgba(255,250,235,.05);
  --wall-a:#27241e;--wall-b:#14120f;--wall-c:#080706;
}
body[data-style="farmhouse"] .frame::before{
  background-image:
    repeating-linear-gradient(90deg,rgba(0,0,0,.055) 0 2px,transparent 2px 42px),
    repeating-linear-gradient(0deg,rgba(255,255,255,.16) 0 1px,transparent 1px 6px);}
body[data-style="barn"]{
  --radius:4px;--frame:clamp(18px,2.8vmin,42px);
  --frame-hi:#8a3327;--frame-mid:#5c2118;--frame-lo:#2e0f0a;
  --bar-hi:#963c2e;--bar-mid:#63241a;--bar-lo:#280c08;
  --sill-hi:#7d2e23;--sill-mid:#511d15;--sill-lo:#240b07;
  --edge:rgba(255,190,160,.16);--glass:rgba(255,220,180,.04);
  --wall-a:#241d18;--wall-b:#110d0b;--wall-c:#070606;
}
body[data-style="barn"] .frame::before{
  background-image:
    repeating-linear-gradient(90deg,rgba(0,0,0,.22) 0 1px,transparent 1px 34px),
    repeating-linear-gradient(90deg,rgba(255,255,255,.05) 0 3px,transparent 3px 34px);}
.bar{position:absolute;left:0;right:0;z-index:10;display:flex;align-items:center;
  justify-content:space-between;gap:14px;padding:17px 21px;
  transition:opacity .3s ease,transform .3s ease;}
.top{top:0}
.bottom{bottom:0}
body.idle .bar{opacity:0;pointer-events:none}
body.idle .top{transform:translateY(-8px)}
body.idle .bottom{transform:translateY(8px)}
body.idle{cursor:none}
.ident{display:flex;align-items:center;gap:12px;min-width:0}
.badge{display:inline-flex;align-items:center;gap:7px;padding:5px 10px;border-radius:999px;
  background:rgba(255,106,94,.13);border:1px solid rgba(255,106,94,.34);color:#ff9a90;
  font-size:10.5px;font-weight:700;letter-spacing:.13em;text-transform:uppercase;white-space:nowrap}
.badge .dot{width:7px;height:7px;border-radius:50%;background:var(--live);animation:pulse 1.8s infinite}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(255,106,94,.5)}70%{box-shadow:0 0 0 9px rgba(255,106,94,0)}100%{box-shadow:0 0 0 0 rgba(255,106,94,0)}}
.badge.waiting{background:rgba(255,255,255,.07);border-color:var(--line);color:var(--dim)}
.badge.waiting .dot{background:var(--dim);animation:none}
.badge.reconnecting{background:rgba(255,196,128,.13);border-color:rgba(255,196,128,.4);color:#ffd7a0}
.badge.reconnecting .dot{background:#ffc279;animation:pulse-warm 1.2s infinite}
@keyframes pulse-warm{0%{box-shadow:0 0 0 0 rgba(255,194,121,.5)}70%{box-shadow:0 0 0 9px rgba(255,194,121,0)}100%{box-shadow:0 0 0 0 rgba(255,194,121,0)}}
h1{font-size:16px;font-weight:600;margin:0;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis;letter-spacing:.02em}
.tools{display:flex;align-items:center;gap:10px;flex-shrink:0}
.picker{display:inline-flex;min-width:0}
.picker[hidden]{display:none}
select{appearance:none;background-color:rgba(15,14,12,.76);color:var(--ink);
  border:1px solid var(--line);border-radius:9px;padding:8px 30px 8px 11px;font:inherit;
  font-size:13px;cursor:pointer;max-width:150px;text-overflow:ellipsis;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 12 12'%3E%3Cpath d='M2.5 4.5 6 8l3.5-3.5' fill='none' stroke='%23a8a294' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");
  background-repeat:no-repeat;background-position:right 9px center;background-size:12px}
select:hover{border-color:rgba(255,255,255,.24)}
.clock{display:flex;flex-direction:column;align-items:flex-end;line-height:1.15;
  font-variant-numeric:tabular-nums;white-space:nowrap}
.clock b{font-size:19px;font-weight:600;letter-spacing:.01em}
.clock span{font-size:10px;letter-spacing:.1em;text-transform:uppercase;color:var(--dim)}
.icon{display:grid;place-items:center;width:38px;height:38px;border-radius:9px;
  border:1px solid var(--line);background:rgba(15,14,12,.76);color:var(--ink);
  cursor:pointer;padding:0;transition:background .15s ease,border-color .15s ease}
.icon:hover{background:rgba(44,38,30,.86);border-color:rgba(255,255,255,.22)}
.icon:active{transform:translateY(1px)}
.icon svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.8;
  stroke-linecap:round;stroke-linejoin:round;transition:transform .25s ease}
.icon.on{background:rgba(255,196,128,.18);border-color:rgba(255,196,128,.5);color:#ffd7a0;
  box-shadow:0 0 20px rgba(255,196,128,.28)}
.icon.busy{opacity:.55;pointer-events:none}
.icon.err{border-color:rgba(255,106,94,.65);color:#ff9a90}
.icon[hidden]{display:none}
.motion{display:inline-flex;align-items:center;gap:7px;padding:4px 9px;border-radius:999px;
  background:rgba(255,178,92,.14);border:1px solid rgba(255,178,92,.4);color:#ffc98c;
  font-size:10.5px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;white-space:nowrap}
.motion[hidden]{display:none}
.motion .dot{width:7px;height:7px;border-radius:50%;background:#ffb25c;animation:pulse 1.4s infinite}
body.has-motion .frame{box-shadow:
  inset 0 2px 0 var(--edge),
  0 0 0 1px rgba(0,0,0,.62),
  0 0 0 7px rgba(0,0,0,.22),
  0 0 34px rgba(255,178,92,.3),
  0 44px 80px rgba(0,0,0,.72)}
.left{display:flex;align-items:center;gap:13px;min-width:0}
.wx{display:flex;align-items:center;gap:12px;padding:8px 14px 9px 13px;border-radius:13px;
  background:var(--panel);border:1px solid var(--line);backdrop-filter:blur(10px);
  box-shadow:0 12px 30px rgba(0,0,0,.32);min-width:0}
.wx[hidden]{display:none}
.wx .temp{font-size:26px;font-weight:300;letter-spacing:-.02em;line-height:1;
  font-variant-numeric:tabular-nums;color:#fffdf8}
.wx .temp sup{font-size:11px;font-weight:600;vertical-align:top;color:var(--wx);
  margin-left:3px;letter-spacing:.04em}
.wx .wxText{display:flex;flex-direction:column;line-height:1.28;min-width:0}
.wx .cond{font-size:12.5px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.wx .sub{font-size:11px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.stats{display:flex;align-items:center;gap:9px;font-variant-numeric:tabular-nums;
  white-space:nowrap;font-size:13px;color:var(--dim)}
.pulse{width:6px;height:6px;border-radius:50%;background:var(--live)}
.pulse.stale{background:var(--dim)}
.hint{display:flex;align-items:center;gap:6px;opacity:.85;white-space:nowrap;
  font-size:13px;color:var(--dim)}
kbd{font:inherit;font-size:11px;padding:2px 5px;border:1px solid var(--line);border-radius:5px;
  background:rgba(255,255,255,.05);color:var(--ink)}
.sep{opacity:.4;margin:0 2px}
.notice{position:fixed;left:50%;bottom:92px;transform:translateX(-50%);z-index:12;
  display:flex;align-items:center;gap:12px;max-width:min(720px,92vw);
  padding:10px 12px 10px 16px;border-radius:12px;background:var(--panel);
  border:1px solid var(--line);box-shadow:0 16px 40px rgba(0,0,0,.45);
  backdrop-filter:blur(10px);font-size:13px;color:var(--ink)}
.notice[hidden]{display:none}
.notice span{min-width:0}
.notice button{flex-shrink:0;padding:6px 11px;border-radius:8px;border:1px solid rgba(255,196,128,.45);
  background:rgba(255,196,128,.14);color:#ffd7a0;font:inherit;font-size:12.5px;
  font-weight:600;cursor:pointer}
.notice button:hover{background:rgba(255,196,128,.24)}
.message{position:fixed;inset:0;z-index:20;display:grid;place-items:center;padding:6vmin;
  background:radial-gradient(60% 60% at 50% 45%,rgba(8,7,5,.5),rgba(0,0,0,.84))}
.message[hidden]{display:none}
.card{max-width:460px;width:100%;text-align:center;padding:26px 26px 22px;border-radius:18px;
  background:var(--panel);border:1px solid var(--line);
  box-shadow:0 24px 60px rgba(0,0,0,.55);backdrop-filter:blur(8px)}
.card h2{margin:0 0 8px;font-size:17px;font-weight:600;letter-spacing:.01em}
.card p{margin:0;color:var(--dim);font-size:14px;line-height:1.55}
.card .mark{width:52px;height:52px;margin:0 auto 14px}
.card .mark svg{width:100%;height:100%}
.card form{margin-top:16px;text-align:left}
.card label{display:block;margin:0 0 11px;font-size:12px;font-weight:600;
  letter-spacing:.06em;text-transform:uppercase;color:var(--dim)}
.card label[hidden]{display:none}
.card input{display:block;width:100%;margin-top:5px;padding:10px 12px;border-radius:9px;
  border:1px solid var(--line);background:rgba(0,0,0,.35);color:var(--ink);
  font:inherit;font-size:14px}
.card input:focus{outline:none;border-color:rgba(255,196,128,.6)}
.card button[type="submit"]{width:100%;margin-top:4px;padding:11px 14px;border-radius:10px;
  border:1px solid rgba(255,196,128,.6);background:rgba(255,196,128,.2);
  color:#ffe3b8;font:inherit;font-size:14px;font-weight:600;cursor:pointer}
.card button[type="submit"]:hover{background:rgba(255,196,128,.3)}
.card button[type="submit"]:disabled{opacity:.5;cursor:default}
.card .error{margin:12px 0 0;color:#ff9a90;font-size:13px;text-align:center}
.card .error[hidden]{display:none}
.card .small{margin:14px 0 0;font-size:12px;color:var(--dim)}
.card code{font-size:12.5px;color:#e2d9c8;background:rgba(255,255,255,.06);
  border:1px solid var(--line);border-radius:6px;padding:2px 6px}
@media (orientation: portrait){
  :root{--frame:clamp(12px,2.2vmin,30px);--bar:clamp(6px,.9vmin,13px)}
  .window{inset:4vmin 4vmin 9vmin 4vmin}
  .bar{padding:13px 15px;gap:10px}
  h1{font-size:14px}
  .clock b{font-size:17px}
  .clock span{display:none}
  .hint{display:none}
  .stats{display:none}
  .wx .temp{font-size:23px}
  .card{padding:22px 20px 18px}
  .notice{bottom:74px;font-size:12px}
}
@media (max-width: 980px){
  .hint{display:none}
  .stats{display:none}
  select{max-width:118px}
  .tools{gap:7px}
  .icon{width:34px;height:34px}
}
</style>
</head>
<body data-style="colonial">
<div class="wall"><div class="spill"></div></div>

<div class="window">
  <div class="frame">
    <div class="opening">
      <img id="still" alt="Latest picture from the camera" hidden>
      <img id="feed" alt="Blink live view" hidden>
      <div class="muntins" id="muntins"></div>
      <div class="glass"></div>
      <div class="reconnect" id="reconnect" hidden>
        <div class="reconnectCard">
          <span class="spinner" aria-hidden="true"></span>
          <span class="reconnectText">
            <b>Reconnecting to the live view</b>
            <span id="reconnectText">Blink ended the session. Trying again…</span>
          </span>
        </div>
      </div>
      <div class="vignette"></div>
    </div>
    <div class="sill"></div>
  </div>
</div>

<div class="bar top">
  <div class="ident">
    <span class="badge waiting" id="badge"><span class="dot"></span><span id="badgeText">Connecting</span></span>
    <h1 id="title">Blink Window</h1>
  </div>
  <div class="tools">
    <label class="picker" id="picker" hidden><select id="sources" aria-label="Camera"></select></label>
    <label class="picker"><select id="styleSelect" aria-label="Window style"></select></label>
    <div class="clock"><b id="time">--:--</b><span id="date">today</span></div>
    <button class="icon" id="panesBtn" title="Change panes (P)" aria-label="Change panes">
      <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="1.5"/><path d="M12 4v16M3 12h18"/></svg>
    </button>
    <button class="icon" id="styleBtn" title="Change window style (W)" aria-label="Change window style">
      <svg viewBox="0 0 24 24"><path d="M4 20V8.5L12 3l8 5.5V20z"/><path d="M12 3v17M4 12h16"/></svg>
    </button>
    <button class="icon" id="rotateBtn" title="Turn the picture (T)" aria-label="Turn the picture">
      <svg viewBox="0 0 24 24"><path d="M20 12a8 8 0 1 1-2.34-5.66"/><path d="M20 4v5h-5"/></svg>
    </button>
    <button class="icon" id="liveBtn" title="Start the live view (L)" aria-label="Live view">
      <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="2.6" fill="currentColor" stroke="none"/></svg>
    </button>
    <button class="icon" id="armBtn" title="Arm the camera (A)" aria-label="Arm" hidden>
      <svg viewBox="0 0 24 24"><path d="M12 3.5 19 6v5.4c0 4.3-2.9 7.4-7 9.1-4.1-1.7-7-4.8-7-9.1V6z"/><path d="m9 12 2 2 4-4"/></svg>
    </button>
    <button class="icon" id="snapBtn" title="Fresh snapshot (R)" aria-label="Fresh snapshot">
      <svg viewBox="0 0 24 24"><path d="M4 8h3l1.4-2h7.2L17 8h3v11H4z"/><circle cx="12" cy="13" r="3.2"/></svg>
    </button>
    <button class="icon" id="fullBtn" title="Fullscreen (F)" aria-label="Fullscreen">
      <svg viewBox="0 0 24 24"><path d="M4 9V5.5A1.5 1.5 0 0 1 5.5 4H9M15 4h3.5A1.5 1.5 0 0 1 20 5.5V9M20 15v3.5a1.5 1.5 0 0 1-1.5 1.5H15M9 20H5.5A1.5 1.5 0 0 1 4 18.5V15"/></svg>
    </button>
  </div>
</div>

<div class="bar bottom">
  <div class="left">
    <div class="wx" id="wx" hidden>
      <span class="temp"><span id="wxTemp">--</span><sup id="wxUnit">°C</sup></span>
      <span class="wxText">
        <span class="cond" id="wxCond">Weather</span>
        <span class="sub" id="wxSub"></span>
      </span>
    </div>
    <div class="stats">
      <span class="pulse stale" id="pulse"></span>
      <span id="stats">waiting for Blink</span>
    </div>
    <span class="motion" id="motionBadge" hidden>
      <span class="dot"></span><span id="motionText">Motion</span>
    </span>
  </div>
  <div class="hint">
    <kbd>F</kbd> fullscreen <span class="sep">·</span>
    <kbd>P</kbd> panes <span class="sep">·</span>
    <kbd>W</kbd> window <span class="sep">·</span>
    <kbd>T</kbd> turn <span class="sep">·</span>
    <kbd>L</kbd> live <span class="sep">·</span>
    <kbd>A</kbd> arm <span class="sep">·</span>
    <kbd>R</kbd> snapshot
  </div>
</div>

<div class="notice" id="notice" hidden>
  <span id="noticeText"></span>
  <button id="noticeBtn" type="button">Start live</button>
</div>

<div class="message" id="login" hidden>
  <div class="card">
    <div class="mark">
      <svg viewBox="0 0 24 24" fill="none" stroke="#a8a294" stroke-width="1.2">
        <path d="M4 20V8.5L12 3l8 5.5V20z"/>
        <path d="M12 3v17M4 12h16"/>
      </svg>
    </div>
    <h2>Connect Blink</h2>
    <p>Sign in to Amazon Blink. The password is used once to get a token and is never saved; the token stays on this computer.</p>
    <form id="loginForm">
      <label>Email<input id="email" type="email" autocomplete="username" required></label>
      <label>Password<input id="password" type="password" autocomplete="current-password" required></label>
      <label id="codeRow" hidden>Two-factor code<input id="code" inputmode="numeric" autocomplete="one-time-code"></label>
      <button type="submit" id="connectBtn">Connect</button>
      <p class="error" id="loginError" hidden></p>
    </form>
    <p class="small" id="loginNote">Blink emails a code when two-factor is on. Cameras stay asleep until you watch them.</p>
  </div>
</div>

<script>
(() => {
  const $ = (id) => document.getElementById(id);
  const FEED = $('feed');
  const STILL = $('still');
  const TITLE = $('title');
  const BADGE = $('badge');
  const BADGE_TEXT = $('badgeText');
  const TIME = $('time');
  const DATE = $('date');
  const STATS = $('stats');
  const PULSE = $('pulse');
  const MUNTINS = $('muntins');
  const PICKER = $('picker');
  const SOURCES = $('sources');
  const STYLE_SELECT = $('styleSelect');
  const WX = $('wx');
  const WX_TEMP = $('wxTemp');
  const WX_UNIT = $('wxUnit');
  const WX_COND = $('wxCond');
  const WX_SUB = $('wxSub');
  const ROTATE_BTN = $('rotateBtn');
  const LIVE_BTN = $('liveBtn');
  const ARM_BTN = $('armBtn');
  const MOTION_BADGE = $('motionBadge');
  const MOTION_TEXT = $('motionText');
  const NOTICE = $('notice');
  const NOTICE_TEXT = $('noticeText');
  const NOTICE_BTN = $('noticeBtn');
  const RECONNECT = $('reconnect');
  const RECONNECT_TEXT = $('reconnectText');
  const LOGIN = $('login');
  const LOGIN_FORM = $('loginForm');
  const EMAIL = $('email');
  const PASSWORD = $('password');
  const CODE_ROW = $('codeRow');
  const CODE = $('code');
  const CONNECT_BTN = $('connectBtn');
  const LOGIN_ERROR = $('loginError');
  const LOGIN_NOTE = $('loginNote');

  const LAYOUTS = [[2, 2], [1, 3], [2, 1], [3, 2], [3, 3], [4, 1], [2, 3], [1, 2], [1, 1]];
  let layout = 0;
  let style = 'colonial';
  let styleList = [];
  let cameras = [];
  let state = null;
  let customTitle = false;
  let manualPanes = false;
  let source = '';
  let rotate = 0;
  let liveWanted = false;
  let liveActive = false;
  let autoTried = false;
  let stillAt = 0;
  let shownEndedAt = 0;
  let wxAt = 0;
  let motionTimer;
  let busy = false;
  let autoReconnect = true;
  let reconnectPending = false;
  let reconnectPaused = false;
  let reconnectAt = 0;
  let reconnectTries = 0;
  let reconnectReason = '';
  let reconnectTimer = 0;
  const RECONNECT_WAIT = 5000;
  const RECONNECT_TRIES = 3;

  function read(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }
  function save(key, value) {
    try { localStorage.setItem(key, value); } catch (e) {}
  }
  function esc(text) {
    return String(text).replace(/[&<>"]/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  }
  function isTall() { return window.innerHeight > window.innerWidth * 1.02; }
  function layoutIndex(cols, rows) {
    const found = LAYOUTS.findIndex(([c, r]) => c === cols && r === rows);
    return found >= 0 ? found : 0;
  }

  async function api(path, options) {
    const response = await fetch(path, Object.assign({ cache: 'no-store' }, options || {}));
    let data = null;
    try { data = await response.json(); } catch (e) { data = null; }
    if (!response.ok) {
      throw new Error((data && data.error) || ('request failed (HTTP ' + response.status + ')'));
    }
    return data || {};
  }

  function drawPanes(cols, rows) {
    MUNTINS.textContent = '';
    for (let c = 1; c < cols; c += 1) {
      const bar = document.createElement('div');
      bar.className = 'muntin v';
      bar.style.left = (c * 100 / cols) + '%';
      MUNTINS.appendChild(bar);
    }
    for (let r = 1; r < rows; r += 1) {
      const bar = document.createElement('div');
      bar.className = 'muntin h';
      bar.style.top = (r * 100 / rows) + '%';
      MUNTINS.appendChild(bar);
    }
  }

  function setPanes(index, manual) {
    layout = (index + LAYOUTS.length) % LAYOUTS.length;
    const [cols, rows] = LAYOUTS[layout];
    drawPanes(cols, rows);
    if (manual) {
      manualPanes = true;
      save('blink.panes', String(layout));
    }
  }

  function applyStyle(slug, fromUser) {
    const def = styleList.find(s => s.slug === slug) || styleList[0];
    if (!def) return;
    style = def.slug;
    document.body.dataset.style = def.slug;
    STYLE_SELECT.value = def.slug;
    STYLE_SELECT.title = def.blurb || def.label;
    if (fromUser || !manualPanes) {
      const grid = (isTall() && def.tall) ? def.tall : def.panes;
      setPanes(layoutIndex(grid[0], grid[1]), false);
    }
    if (fromUser) {
      save('blink.style', def.slug);
      save('blink.panes', String(layout));
    }
  }

  function cycleStyle() {
    if (!styleList.length) return;
    const index = styleList.findIndex(s => s.slug === style);
    applyStyle(styleList[(index + 1) % styleList.length].slug, true);
  }

  function setBadge(kind, text) {
    BADGE.className = 'badge ' + kind;
    BADGE_TEXT.textContent = text;
  }

  function showNotice(text, action) {
    if (!text) { NOTICE.hidden = true; return; }
    NOTICE_TEXT.textContent = text;
    NOTICE_BTN.textContent = action || 'Start live';
    NOTICE.hidden = false;
  }
  function hideNotice() { NOTICE.hidden = true; }

  function maybeEnded(live) {
    if (live && live.ended && live.endedAt && live.endedAt !== shownEndedAt) {
      shownEndedAt = live.endedAt;
      showNotice(live.ended, 'Start live');
    }
  }

  function paintReconnect() {
    if (!reconnectPending) return;
    const left = reconnectAt ? Math.ceil(Math.max(0, reconnectAt - Date.now()) / 1000) : 0;
    RECONNECT_TEXT.textContent = reconnectReason + ' ' +
      (left > 0 ? 'Trying again in ' + left + ' s…' : 'Trying again…');
  }

  function showReconnectState() {
    RECONNECT.hidden = false;
    document.body.classList.add('reconnecting');
    setBadge('reconnecting', 'Reconnecting');
    LIVE_BTN.classList.remove('on');
    LIVE_BTN.title = 'Stop the live view (L)';
  }

  function clearReconnect() {
    clearTimeout(reconnectTimer);
    reconnectTimer = 0;
    reconnectAt = 0;
    reconnectTries = 0;
    reconnectPending = false;
    reconnectPaused = false;
    RECONNECT.hidden = true;
    document.body.classList.remove('reconnecting');
  }

  function scheduleReconnect(wait) {
    if (!autoReconnect || !liveWanted || !source) return;
    clearTimeout(reconnectTimer);
    reconnectTimer = 0;
    if (document.visibilityState !== 'visible') {
      reconnectPending = true;
      reconnectPaused = true;
      reconnectAt = 0;
      RECONNECT.hidden = true;
      return;
    }
    reconnectPending = true;
    reconnectPaused = false;
    const delay = Math.max(800, Math.round(wait));
    reconnectAt = Date.now() + delay;
    showReconnectState();
    paintReconnect();
    reconnectTimer = setTimeout(attemptReconnect, delay);
  }

  function beginReconnect(reason, endedAt) {
    if (!autoReconnect || !liveWanted || !source) return;
    reconnectTries = 0;
    reconnectReason = reason || 'Blink ended the live view.';
    liveActive = false;
    holdLastFrame();
    const ended = Number(endedAt) || 0;
    scheduleReconnect(ended ? Math.max(1500, ended + RECONNECT_WAIT - Date.now())
      : RECONNECT_WAIT);
  }

  function attemptReconnect() {
    reconnectTimer = 0;
    reconnectAt = 0;
    if (!reconnectPending) return;
    if (!liveWanted || !autoReconnect) { cancelReconnect(); return; }
    if (document.visibilityState !== 'visible') {
      reconnectPaused = true;
      RECONNECT.hidden = true;
      return;
    }
    if (busy) { scheduleReconnect(1500); return; }
    startLive(true);
  }

  function retryReconnect(message) {
    reconnectTries += 1;
    if (message) reconnectReason = message;
    if (reconnectTries > RECONNECT_TRIES) {
      giveUpReconnect('Blink would not reopen the live view — ' +
        (message || 'it keeps refusing.'));
      return;
    }
    scheduleReconnect(RECONNECT_WAIT * Math.pow(1.8, reconnectTries));
  }

  function giveUpReconnect(message, action) {
    const shown = message || reconnectReason || 'Blink ended the live view.';
    clearReconnect();
    liveWanted = false;
    liveActive = false;
    detachFeed();
    refreshStill(false);
    setBadge('waiting', 'Still');
    LIVE_BTN.classList.remove('on');
    LIVE_BTN.title = 'Start the live view (L)';
    showNotice(shown, action || 'Try live again');
  }

  function cancelReconnect() {
    giveUpReconnect('Live view stopped. Blink cameras sleep between views.',
      'Start live');
  }

  function nameFor(slug) {
    const camera = cameras.find(c => c.slug === slug);
    return camera ? camera.name : slug;
  }
  function setTitle(text) {
    TITLE.textContent = text;
    document.title = text + ' · Blink Window';
  }

  function applyRotate() {
    const opening = document.querySelector('.opening');
    if (!opening) return;
    const w = opening.clientWidth || 1;
    const h = opening.clientHeight || 1;
    const scale = (rotate === 90 || rotate === 270) ? Math.max(w, h) / Math.min(w, h) : 1;
    const transform = 'rotate(' + rotate + 'deg) scale(' + scale.toFixed(4) + ')';
    FEED.style.transform = transform;
    STILL.style.transform = transform;
    ROTATE_BTN.title = 'Picture turned ' + rotate + '° (T)';
    const icon = ROTATE_BTN.querySelector('svg');
    if (icon) icon.style.transform = 'rotate(' + rotate + 'deg)';
  }

  async function setRotate(degrees) {
    try {
      const data = await api('/api/rotate?deg=' + encodeURIComponent(degrees));
      if (!data.ok) return;
      rotate = data.rotate;
      applyRotate();
      save('blink.rotate', String(rotate));
    } catch (e) {}
  }

  function cycleRotate() { setRotate((rotate + 90) % 360); }

  function stillUrl(force) {
    return '/still?src=' + encodeURIComponent(source) +
      '&t=' + Date.now() + (force ? '&force=1' : '');
  }

  function refreshStill(force) {
    if (!source) return;
    stillAt = Date.now();
    STILL.src = stillUrl(force);
    STILL.hidden = false;
  }

  function attachFeed() {
    if (!source) return;
    FEED.src = '/stream.mjpeg?src=' + encodeURIComponent(source) + '&t=' + Date.now();
    FEED.hidden = false;
    STILL.hidden = true;
  }

  function detachFeed() {
    FEED.hidden = true;
    FEED.removeAttribute('src');
    STILL.hidden = false;
  }

  // Keep the last live frame on screen (dimmed) while Blink is reopened, so the
  // window does not flash a possibly old still between sessions.
  function holdLastFrame() {
    if (!FEED.hidden && FEED.naturalWidth > 0) return;
    detachFeed();
    refreshStill(false);
  }

  async function startLive(auto) {
    if (!source || !state || !state.connected) {
      if (auto) giveUpReconnect('Blink is not connected.');
      return;
    }
    if (busy) {
      if (auto) scheduleReconnect(1500);
      return;
    }
    if (!auto) clearReconnect();
    busy = true;
    liveWanted = true;
    hideNotice();
    if (auto) { showReconnectState(); paintReconnect(); }
    else setBadge('waiting', 'Starting live');
    LIVE_BTN.classList.add('busy');
    try {
      const data = await api('/api/live?on=1&src=' + encodeURIComponent(source));
      if (!data.ok) throw new Error(data.error || 'Blink would not start the live view');
      clearReconnect();
      liveActive = true;
      attachFeed();
      setBadge('', 'Live');
      LIVE_BTN.classList.add('on');
      LIVE_BTN.title = 'Stop the live view (L)';
    } catch (error) {
      const message = error.message || 'Blink would not start the live view';
      if (auto) {
        retryReconnect(message);
      } else {
        liveActive = false;
        liveWanted = false;
        shownEndedAt = 0;
        detachFeed();
        refreshStill(false);
        setBadge('waiting', 'Still');
        showNotice(message, 'Try live again');
      }
    } finally {
      busy = false;
      LIVE_BTN.classList.remove('busy');
    }
  }

  async function stopLive(quiet) {
    clearReconnect();
    busy = true;
    liveWanted = false;
    try {
      const data = await api('/api/live?on=0&src=' + encodeURIComponent(source));
      shownEndedAt = (data.live && data.live.endedAt) || (Date.now() / 1000);
    } catch (e) {}
    finally {
      busy = false;
      liveActive = false;
      detachFeed();
      refreshStill(false);
      setBadge('waiting', 'Still');
      LIVE_BTN.classList.remove('on');
      LIVE_BTN.title = 'Start the live view (L)';
      if (!quiet) showNotice('Live view stopped. Blink cameras sleep between views.', 'Start live');
    }
  }

  function toggleLive() {
    if (liveActive) stopLive(false);
    else if (reconnectPending) cancelReconnect();
    else startLive(false);
  }

  async function snapshot() {
    if (!source) return;
    const button = $('snapBtn');
    button.classList.add('busy');
    try {
      const data = await api('/api/snapshot?src=' + encodeURIComponent(source));
      if (!data.ok) throw new Error(data.error || 'Blink did not take a picture');
      refreshStill(true);
      showNotice('Fresh snapshot taken.', 'Start live');
    } catch (error) {
      showNotice(error.message || 'Blink did not take a picture', 'Try again');
    } finally {
      button.classList.remove('busy');
    }
  }

  async function toggleArm() {
    if (!source || !state || !state.connected) return;
    const camera = cameras.find(c => c.slug === source);
    if (!camera) return;
    ARM_BTN.classList.add('busy');
    try {
      const data = await api('/api/arm?on=' + (camera.armed ? 0 : 1) +
        '&src=' + encodeURIComponent(source));
      if (!data.ok) throw new Error(data.error || 'Blink refused that');
      showNotice(nameFor(source) + (camera.armed ? ' disarmed.' : ' armed.'), 'Start live');
      await loadState();
    } catch (error) {
      showNotice(error.message || 'Blink refused that', 'Try again');
    } finally {
      ARM_BTN.classList.remove('busy');
    }
  }

  function renderCameras(data) {
    SOURCES.textContent = '';
    cameras.forEach(item => {
      const option = document.createElement('option');
      option.value = item.slug;
      option.textContent = item.name;
      SOURCES.appendChild(option);
    });
    SOURCES.value = source;
    PICKER.hidden = cameras.length < 2;
    if (!customTitle) setTitle(nameFor(source));
    if (!data) return;
    const camera = cameras.find(c => c.slug === source);
    if (!camera) return;
    ARM_BTN.hidden = !data.connected;
    ARM_BTN.classList.toggle('on', !!camera.armed);
    ARM_BTN.title = (camera.armed ? 'Disarm' : 'Arm') + ' ' + camera.name + ' (A)';
  }

  function batteryText(value) {
    if (value === null || value === undefined || value === '') return '';
    if (typeof value === 'number') return Math.round(value) + '%';
    return String(value);
  }

  function renderStats(data) {
    const camera = cameras.find(c => c.slug === source);
    const bits = [];
    bits.push(liveActive ? 'live' : (reconnectPending ? 'reconnecting' : 'still'));
    if (camera) {
      const battery = batteryText(camera.battery);
      if (battery) bits.push('battery ' + battery);
      if (camera.temperature !== null && camera.temperature !== undefined && camera.temperature !== '') {
        const unit = data && data.weather && data.weather.unit === 'F' ? '°F' : '°C';
        bits.push(Math.round(Number(camera.temperature)) + unit);
      }
      if (!camera.online) bits.push('offline');
    }
    bits.push(LAYOUTS[layout][0] + '×' + LAYOUTS[layout][1] + ' panes');
    STATS.textContent = bits.join('  ·  ');
    PULSE.classList.toggle('stale', !(liveActive || !!(camera && camera.online)));
    if (camera && camera.motion) {
      MOTION_BADGE.hidden = false;
      MOTION_TEXT.textContent = 'Motion';
      document.body.classList.add('has-motion');
      clearTimeout(motionTimer);
      motionTimer = setTimeout(() => document.body.classList.remove('has-motion'), 4000);
    }
  }

  function renderLogin(data) {
    if (data.connected) {
      LOGIN.hidden = true;
      return;
    }
    LOGIN.hidden = false;
    if (data.needsCode) {
      CODE_ROW.hidden = false;
      LOGIN_NOTE.textContent = 'Blink sent a two-factor code. Enter it to finish connecting.';
    } else {
      CODE_ROW.hidden = true;
    }
    if (data.error) {
      LOGIN_ERROR.textContent = data.error;
      LOGIN_ERROR.hidden = false;
    } else {
      LOGIN_ERROR.hidden = true;
    }
    if (!data.setup || data.setup.blinkpy === false) {
      LOGIN_ERROR.textContent = 'blinkpy is not installed. Run ./venv/bin/pip install blinkpy, then restart this window.';
      LOGIN_ERROR.hidden = false;
    }
  }

  function renderWeather(data) {
    if (!data || !data.ok) { WX.hidden = true; return; }
    WX.hidden = false;
    WX_TEMP.textContent = data.temp;
    WX_UNIT.textContent = '°' + (data.unit || 'C');
    WX_COND.textContent = data.desc || 'Weather';
    const amount = Number(data.precip || 0);
    const digits = data.precip_unit === 'in' ? 2 : 1;
    const bits = [amount.toFixed(digits) + ' ' + (data.precip_unit || 'mm')];
    if (typeof data.chance === 'number') bits.push(data.chance + '% rain');
    if (data.place) bits.push(data.place);
    WX_SUB.textContent = bits.join('  ·  ');
    WX.title = (data.feels ? 'Feels like ' + data.feels + '°' + data.unit + '. ' : '') +
      'Observed ' + (data.observed || '') + '.';
  }

  async function pollWeather(force) {
    if (!force && Date.now() - wxAt < 30000) return;
    wxAt = Date.now();
    try { renderWeather(await api('/api/weather')); } catch (e) {}
  }

  async function loadState() {
    let data;
    try {
      data = await api('/api/state');
    } catch (e) {
      setBadge('waiting', 'Offline');
      return;
    }
    state = data;
    renderWeather(data.weather);
    renderLogin(data);
    if (!data.connected) {
      clearReconnect();
      liveWanted = false;
      setBadge('waiting', 'Blink');
      liveActive = false;
      detachFeed();
      ARM_BTN.hidden = true;
      return;
    }
    cameras = data.cameras || [];
    if (!cameras.length) {
      setBadge('waiting', 'No camera');
      showNotice(data.error || 'This Blink account has no cameras.', 'Refresh');
      return;
    }
    if (!source || !cameras.some(c => c.slug === source)) {
      source = data.selected || cameras[0].slug;
      autoTried = false;
    }
    renderCameras(data);
    const live = data.live || {};
    ARM_BTN.hidden = false;
    autoReconnect = data.reconnect !== false;
    if (live.active && live.slug === source) {
      clearReconnect();
      if (!liveActive) {
        liveActive = true;
        attachFeed();
      }
      setBadge('', 'Live');
      LIVE_BTN.classList.add('on');
      LIVE_BTN.title = 'Stop the live view (L)';
    } else if (live.starting) {
      if (!reconnectPending) setBadge('waiting', 'Starting live');
    } else {
      if (liveActive) {
        liveActive = false;
        if (autoReconnect && liveWanted) {
          beginReconnect(live.ended || 'Blink ended the live view.',
            (Number(live.endedAt) || 0) * 1000);
        } else {
          detachFeed();
          refreshStill(false);
          setBadge('waiting', 'Still');
          LIVE_BTN.classList.remove('on');
          LIVE_BTN.title = 'Start the live view (L)';
          maybeEnded(live);
        }
      } else if (!reconnectPending) {
        setBadge('waiting', 'Still');
        LIVE_BTN.classList.remove('on');
        LIVE_BTN.title = 'Start the live view (L)';
        maybeEnded(live);
      }
    }
    if (!liveActive && !live.starting && !reconnectPending &&
        (!STILL.src || Date.now() - stillAt > 30000)) {
      refreshStill(false);
    }
    renderStats(data);
    if (data.autolive && !autoTried) {
      autoTried = true;
      liveWanted = true;
      if (!live.active && !live.starting) startLive(false);
    }
  }

  LOGIN_FORM.addEventListener('submit', async (event) => {
    event.preventDefault();
    CONNECT_BTN.disabled = true;
    CONNECT_BTN.textContent = 'Connecting…';
    LOGIN_ERROR.hidden = true;
    try {
      const data = await api('/api/connect', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email: EMAIL.value.trim(),
          password: PASSWORD.value,
          code: CODE.value.trim(),
        }),
      });
      if (data.needsCode) {
        CODE_ROW.hidden = false;
        LOGIN_NOTE.textContent = 'Blink sent a two-factor code. Enter it to finish connecting.';
        LOGIN_ERROR.textContent = data.error || 'Enter the code Blink just sent.';
        LOGIN_ERROR.hidden = false;
        CODE.focus();
        return;
      }
      if (!data.connected) {
        LOGIN_ERROR.textContent = data.error || 'Blink refused the sign-in.';
        LOGIN_ERROR.hidden = false;
        return;
      }
      PASSWORD.value = '';
      CODE.value = '';
      CODE_ROW.hidden = true;
      autoTried = false;
      LOGIN.hidden = true;
      await loadState();
    } catch (error) {
      LOGIN_ERROR.textContent = error.message || 'Could not reach Blink.';
      LOGIN_ERROR.hidden = false;
    } finally {
      CONNECT_BTN.disabled = false;
      CONNECT_BTN.textContent = 'Connect';
    }
  });

  function toggleFullscreen() {
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else document.documentElement.requestFullscreen().catch(() => {});
  }

  $('fullBtn').addEventListener('click', toggleFullscreen);
  $('panesBtn').addEventListener('click', () => setPanes(layout + 1, true));
  $('styleBtn').addEventListener('click', cycleStyle);
  $('snapBtn').addEventListener('click', snapshot);
  ROTATE_BTN.addEventListener('click', cycleRotate);
  LIVE_BTN.addEventListener('click', toggleLive);
  ARM_BTN.addEventListener('click', toggleArm);
  NOTICE_BTN.addEventListener('click', () => { hideNotice(); startLive(false); });
  STYLE_SELECT.addEventListener('change', () => applyStyle(STYLE_SELECT.value, true));
  SOURCES.addEventListener('change', () => {
    source = SOURCES.value;
    if (!customTitle) setTitle(nameFor(source));
    liveActive = false;
    detachFeed();
    stillAt = 0;
    if (liveWanted) startLive(false);
    else { refreshStill(true); loadState(); }
  });

  document.addEventListener('keydown', (event) => {
    if (event.target.tagName === 'SELECT' || event.target.tagName === 'INPUT') return;
    const key = event.key.toLowerCase();
    if (key === 'f') { event.preventDefault(); toggleFullscreen(); }
    else if (key === 'p') { event.preventDefault(); setPanes(layout + 1, true); }
    else if (key === 'w') { event.preventDefault(); cycleStyle(); }
    else if (key === 't') { event.preventDefault(); cycleRotate(); }
    else if (key === 'l') { event.preventDefault(); toggleLive(); }
    else if (key === 'a') { event.preventDefault(); toggleArm(); }
    else if (key === 'r') { event.preventDefault(); snapshot(); }
    else if (key === 'arrowleft' || key === 'arrowright') {
      if (cameras.length < 2) return;
      event.preventDefault();
      const index = cameras.findIndex(c => c.slug === source);
      const next = (index + (key === 'arrowright' ? 1 : -1) + cameras.length) % cameras.length;
      source = cameras[next].slug;
      SOURCES.value = source;
      if (!customTitle) setTitle(nameFor(source));
      liveActive = false;
      detachFeed();
      stillAt = 0;
      if (liveWanted) startLive(false);
      else { refreshStill(true); loadState(); }
    }
  });

  document.addEventListener('visibilitychange', () => {
    if (!reconnectPending) return;
    if (document.visibilityState !== 'visible') {
      clearTimeout(reconnectTimer);
      reconnectTimer = 0;
      reconnectAt = 0;
      reconnectPaused = true;
      RECONNECT.hidden = true;
      return;
    }
    if (reconnectPaused || !reconnectTimer) {
      reconnectPaused = false;
      scheduleReconnect(1500);
    }
  });

  let idleTimer;
  function wake() {
    document.body.classList.remove('idle');
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => document.body.classList.add('idle'), 3200);
  }
  ['mousemove', 'mousedown', 'keydown', 'touchstart'].forEach(name =>
    document.addEventListener(name, wake, { passive: true }));
  wake();

  function tickClock() {
    const now = new Date();
    TIME.textContent = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    DATE.textContent = now.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' });
  }
  tickClock();
  setInterval(tickClock, 1000);

  const savedStyle = read('blink.style');
  const savedPanes = read('blink.panes');
  const savedRotate = Number(read('blink.rotate'));

  async function boot() {
    try {
      const data = await api('/api/state');
      styleList = data.styles || [];
      customTitle = !!data.customTitle;
      STYLE_SELECT.textContent = '';
      styleList.forEach(item => {
        const option = document.createElement('option');
        option.value = item.slug;
        option.textContent = item.label + ' window';
        STYLE_SELECT.appendChild(option);
      });
      applyStyle(savedStyle || data.style || 'colonial', false);
      if (savedPanes !== null && LAYOUTS[parseInt(savedPanes, 10)]) {
        setPanes(parseInt(savedPanes, 10), false);
      } else if (data.panes) {
        const grid = String(data.panes).split('x');
        setPanes(layoutIndex(parseInt(grid[0], 10), parseInt(grid[1], 10)), false);
      }
      if (data.customTitle) setTitle(data.title);
      rotate = [0, 90, 180, 270].includes(savedRotate) ? savedRotate : (data.rotate || 0);
      applyRotate();
    } catch (e) {
      showNotice('Cannot reach the window server. Reload the page.', 'Reload');
      return;
    }
    await loadState();
  }

  window.addEventListener('resize', () => {
    applyRotate();
    if (!manualPanes) applyStyle(style, false);
  });

  boot();
  setInterval(loadState, 4000);
  setInterval(() => { paintReconnect(); }, 500);
  setInterval(() => pollWeather(false), 20000);
  setInterval(() => {
    if (!liveActive && source && document.visibilityState === 'visible') {
      refreshStill(false);
    }
  }, 30000);
})();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="A magic window for Blink cameras, with the local time and "
                    "the weather.",
        epilog="Window styles: " + ", ".join(STYLES) +
               ".  Try --styles for a description of each.",
    )
    parser.add_argument("--style", default="colonial", choices=list(STYLES),
                        help="window style to start with (default: colonial)")
    parser.add_argument("--styles", action="store_true",
                        help="list the window styles and exit")
    parser.add_argument("--camera", default="",
                        help="camera to show first (default: first on the account)")
    parser.add_argument("--title", default="",
                        help="a fixed title instead of the camera name")
    parser.add_argument("--panes", default="",
                        help="pane grid to start with, e.g. 2x2")
    parser.add_argument("--rotate", type=int, default=0,
                        choices=[0, 90, 180, 270],
                        help="turn the picture right by this many degrees")
    parser.add_argument("--no-autolive", action="store_true",
                        help="do not start a live view when the page opens")
    parser.add_argument("--live-max", type=float, default=120.0,
                        metavar="SEC",
                        help="reopen the live view after this long (default 120)")
    parser.add_argument("--no-reconnect", action="store_true",
                        help="stay on the last still when Blink ends the live "
                             "view")
    parser.add_argument("--where", default="",
                        help="weather location (default: guessed from the network)")
    parser.add_argument("--units", default="c", choices=["c", "f"],
                        help="temperature and precipitation units (default: c)")
    parser.add_argument("--no-weather", action="store_true",
                        help="do not fetch the weather")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help="port to serve on (default %d)" % DEFAULT_PORT)
    parser.add_argument("--host", default="127.0.0.1", help="bind address")
    parser.add_argument("--width", type=int, default=1920, help="downscale width")
    parser.add_argument("--fps", type=int, default=12, help="frames per second")
    parser.add_argument("--quality", type=int, default=6, help="MJPEG quality 1..31")
    parser.add_argument("--open", dest="open_browser", action="store_true",
                        default=True, help="open the page (the default)")
    parser.add_argument("--no-open", dest="open_browser", action="store_false",
                        help="do not open a browser")
    parser.add_argument("--verbose", action="store_true", help="log requests")
    args = parser.parse_args(argv)

    if args.styles:
        print_styles()
        return 0

    panes = None
    if args.panes:
        panes = parse_panes(args.panes)
        if panes is None:
            print("Panes must look like 2x2 or 3x1, between 1 and 6 each way.",
                  file=sys.stderr)
            return 2

    host = args.host
    port = args.port
    if port_open(host if host != "0.0.0.0" else "127.0.0.1", port):
        print("Port %d is already in use. Try --port %d." % (port, port + 1),
              file=sys.stderr)
        return 2

    weather = Weather(args.where, args.units,
                      enabled=not args.no_weather, verbose=args.verbose)
    weather.start()

    bridge = BlinkBridge(verbose=args.verbose)
    global VIEWER
    VIEWER = Viewer(args, bridge, weather, panes)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True

    address = "http://%s:%d/" % (host, port)
    if host == "0.0.0.0":
        address = "http://127.0.0.1:%d/" % port
    print("Blink Window — %s" % args.style)
    print("%s  (Ctrl+C to stop)" % address, flush=True)
    if not bridge.ready():
        print("The Blink plugin could not load: %s" % (
            BLINK_IMPORT_ERROR or "blinkpy is missing"), file=sys.stderr)
    if args.open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(address)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        if VIEWER is not None:
            VIEWER.bridge.close()
        weather.stop()
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
