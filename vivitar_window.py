#!/usr/bin/env python3
"""
vivitar_window.py - a fullscreen "window view" for a smart camera.

The live feed sits behind a painted window frame with muntin bars, glass
glare and a sill, edge to edge on screen. One file, the Python standard
library and ffmpeg: no cloud account, no API key, no credentials.

    ./vivitar_window.py                          # pick up a bridge camera
    ./vivitar_window.py --open                   # ...and open the browser
    ./vivitar_window.py --source rtsp://192.168.1.40:5544/11 --open
    ./vivitar_window.py --find                   # look for a Vivitar on the LAN
    ./vivitar_window.py --title "Front Room"

Vivitar's smart cameras usually speak RTSP on port 5544 (sometimes 554 or
8554) with the path /11, /live.sdp or /cam1/h264. `--find` sweeps the local
network for exactly those and prints any URL that answers, which you can then
hand to --source. Everything else it can read (HTTP/MJPEG, HLS, a video file,
a webcam) works through --source too.

Options:
  --source URL      the stream to show (repeatable: --source name=url)
  --title TEXT      the name on screen (default: Vivitar Smart Cam)
  --panes RxC       pane grid to start with: 2x2, 3x2, 3x3, 2x3, 1x2 or 1x1
  --rotate DEG      turn the picture right: 0, 90, 180 or 270
  --port N          port to serve on (default 8771)
  --host ADDR       bind address (default 127.0.0.1; 0.0.0.0 exposes it)
  --rtsp-base URL   bridge RTSP base for auto-listed cameras
  --go2rtc URL      bridge go2rtc API used to list cameras
  --width PX        downscale wider frames to this width (0 = native)
  --fps N           frames per second sent to the browser (default 15)
  --quality N       MJPEG quality, 1 best .. 31 smallest (default 5)
  --find            scan the LAN for Vivitar-style RTSP cameras and exit
  --user NAME       user for --find / source URLs that need one
  --pass PASS       password for --find / source URLs that need one
  --open            open the page in the default browser
  --verbose         log requests and ffmpeg errors
"""
from __future__ import annotations

import argparse
import json
import re
import select
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DEFAULT_RTSP = "rtsp://127.0.0.1:8554"
DEFAULT_GO2RTC = "http://127.0.0.1:1984"
BOUNDARY = "windowframe"
VERSION = "1.0"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")

# What a Vivitar smart camera tends to answer on, and where it keeps its stream.
VIVITAR_PORTS = (5544, 554, 8554)
VIVITAR_PATHS = ("/11", "/live.sdp", "/cam1/h264")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def camera_slug(name: str) -> str:
    """A safe stream id: 'Front Room' -> 'front_room'."""
    slug = re.sub(r"[^a-z0-9]+", "_", str(name or "").lower()).strip("_")
    return slug or "camera"


def pretty_name(slug: str) -> str:
    return re.sub(r"[_-]+", " ", slug).strip().title()


def fetch_streams(base: str, timeout: float = 3.0):
    """The bridge's go2rtc stream map, or None when it is not answering."""
    url = base.rstrip("/") + "/api/streams"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            data = json.load(response)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def list_cameras(base: str):
    streams = fetch_streams(base)
    if streams is None:
        return None
    cameras = []
    for name in sorted(streams):
        info = streams.get(name) or {}
        cameras.append({
            "slug": name,
            "name": pretty_name(name),
            "online": bool(info.get("producers")),
        })
    return cameras


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def local_prefix() -> str:
    """The /24 this machine sits on, e.g. '10.0.0.'."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            address = probe.getsockname()[0]
    except OSError:
        return ""
    return address.rsplit(".", 1)[0] + "." if address.count(".") == 3 else ""


def ffprobe_ok(url: str, timeout: float = 6.0) -> bool:
    probe = shutil.which("ffprobe") or "ffprobe"
    command = [
        probe, "-v", "error", "-rtsp_transport", "tcp",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name", "-of", "csv=p=0", url,
    ]
    try:
        result = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def mask_url(url: str) -> str:
    """The address without any user:password, for the log and the page."""
    match = re.match(r"^(?P<scheme>[A-Za-z0-9+.-]+)://(?:[^@/]*@)?(?P<rest>.+)$", url)
    if not match:
        return url
    return f"{match.group('scheme')}://{match.group('rest')}"


def find_vivitar(prefix: str, user: str, password: str) -> list[str]:
    """Sweep the LAN for RTSP cameras on the ports Vivitar uses."""
    if not prefix:
        return []
    hosts = [f"{prefix}{i}" for i in range(1, 255)]
    with ThreadPoolExecutor(max_workers=96) as pool:
        hits = pool.map(
            lambda host: [
                (host, port) for port in VIVITAR_PORTS
                if port_open(host, port, 0.3)
            ],
            hosts,
        )
        candidates = [pair for group in hits for pair in group]
    if not candidates:
        return []
    auth = ""
    if user:
        auth = urllib.parse.quote(user, safe="")
        if password:
            auth += ":" + urllib.parse.quote(password, safe="")
        auth += "@"
    urls = [
        f"rtsp://{auth}{host}:{port}{path}"
        for host, port in candidates for path in VIVITAR_PATHS
    ]
    with ThreadPoolExecutor(max_workers=24) as pool:
        answers = pool.map(ffprobe_ok, urls)
    return [url for url, ok in zip(urls, answers) if ok]


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

class Viewer:
    """Settings shared by every request, plus the live frame counters."""

    def __init__(self, args: argparse.Namespace, sources: dict[str, str]) -> None:
        self.sources = sources
        self.title = str(args.title)
        self.width = max(0, int(args.width))
        self.fps = max(1, min(30, int(args.fps)))
        self.quality = max(1, min(31, int(args.quality)))
        self.panes = str(args.panes)
        self.rotate = int(args.rotate) % 360
        self.verbose = bool(args.verbose)
        self.frames = defaultdict(int)
        self.lock = threading.Lock()
        self.relays: dict[str, Relay] = {}
        self.relay_lock = threading.Lock()
        self.user = str(args.user)
        self.password = str(args.password)

    def url_for(self, source: str) -> str:
        return self.sources.get(source, "")

    def ffmpeg_command(self, url: str):
        command = [
            shutil.which("ffmpeg") or "ffmpeg",
            "-hide_banner", "-loglevel", "error", "-nostdin",
            "-flags", "low_delay",
        ]
        if url.startswith("rtsp://"):
            command += ["-rtsp_transport", "tcp"]
        elif "://" not in url:
            command += ["-re", "-stream_loop", "-1"]
        command += ["-i", url, "-an"]
        filters = []
        if self.rotate == 180:
            filters.append("hflip,vflip")
        elif self.rotate == 90:
            filters.append("transpose=1")
        elif self.rotate == 270:
            filters.append("transpose=2")
        if self.width:
            # The escaped comma keeps ffmpeg from splitting the expression.
            filters.append(f"scale=min({self.width}\\,iw):-2")
        if filters:
            command += ["-vf", ",".join(filters)]
        command += [
            "-pix_fmt", "yuvj420p",
            "-f", "mjpeg", "-q:v", str(self.quality),
            "-r", str(self.fps), "pipe:1",
        ]
        return command

    def count_frame(self, source: str) -> None:
        with self.lock:
            self.frames[source] += 1

    def frame_count(self, source: str) -> int:
        with self.lock:
            return self.frames.get(source, 0)

    def relay_for(self, source: str) -> "Relay":
        """The one camera connection every page for this source shares."""
        with self.relay_lock:
            relay = self.relays.get(source)
            if relay is None:
                relay = Relay(self, source, self.url_for(source))
                self.relays[source] = relay
            return relay

    def stop_all(self) -> None:
        with self.relay_lock:
            running = list(self.relays.values())
            self.relays.clear()
        for relay in running:
            relay.close()


class Relay:
    """One connection to one camera, shared by every viewer page.

    A Vivitar serves a single RTSP session at a time. Opening an ffmpeg per
    page meant that a page which reconnected before its old ffmpeg had died
    starved the new one: the camera handed back an empty stream and the
    picture froze for good. The relay owns the session instead, publishes the
    newest frame, and every page reads that buffer.
    """

    def __init__(self, owner: "Viewer", source: str, url: str) -> None:
        self.owner = owner
        self.source = source
        self.url = url
        self.condition = threading.Condition()
        self.frame = b""
        self.seq = 0
        self.error = ""
        self.closed = False
        self.failures = 0
        self.last_scan = 0.0
        threading.Thread(target=self.run, daemon=True,
                         name=f"relay-{source}").start()

    # -- the page side --------------------------------------------------
    def wait_for_frame(self, timeout: float) -> bool:
        with self.condition:
            self.condition.wait_for(lambda: bool(self.frame), timeout)
            return bool(self.frame)

    def wait_next(self, seen: int, timeout: float):
        """The newest frame once it differs from `seen`, else that frame."""
        with self.condition:
            self.condition.wait_for(lambda: self.seq != seen, timeout)
            return self.frame, self.seq

    def publish(self, frame: bytes) -> None:
        with self.condition:
            self.frame = frame
            self.seq += 1
            self.condition.notify_all()

    def close(self) -> None:
        self.closed = True
        with self.condition:
            self.condition.notify_all()

    # -- the camera side ------------------------------------------------
    def rediscover(self) -> bool:
        """Sweep the LAN when the address has gone stale; adopt a new one.

        A reboot or a fresh DHCP lease can move the camera, and the old
        address then answers nothing for ever. Three failed reconnects are
        the signal to go and look for it again. One sweep a minute at most.
        """
        now = time.time()
        if now - self.last_scan < 60.0:
            return False
        self.last_scan = now
        prefix = local_prefix()
        if not prefix:
            return False
        try:
            found = find_vivitar(prefix, self.owner.user, self.owner.password)
        except Exception as exc:  # a failed sweep must not kill the relay
            self.error = f"network scan failed: {exc}"
            return False
        for url in found:
            if url != self.url:
                self.url = url
                self.error = ""
                sys.stderr.write("camera moved; now using %s\n" % mask_url(url))
                return True
        return False

    def run(self) -> None:
        backoff = 0.4
        while not self.closed:
            produced = self.session()
            if self.closed:
                return
            if produced:
                backoff = 0.4
                self.failures = 0
            else:
                self.failures += 1
                if self.failures >= 3 and self.rediscover():
                    backoff = 0.4
                    self.failures = 0
            time.sleep(backoff)
            backoff = min(backoff * 1.7, 6.0)

    def session(self) -> bool:
        """Run ffmpeg until it stops; True if any frame was published."""
        command = self.owner.ffmpeg_command(self.url)
        if self.owner.verbose:
            sys.stderr.write("ffmpeg %s\n" % " ".join(command))
        try:
            producer = subprocess.Popen(
                command, stdout=subprocess.PIPE, bufsize=0,
                stderr=None if self.owner.verbose else subprocess.DEVNULL,
            )
        except OSError as exc:
            self.error = str(exc)
            return False
        produced = False
        buffer = b""
        last = time.time()
        try:
            while not self.closed:
                ready, _, _ = select.select([producer.stdout], [], [], 0.5)
                if not ready:
                    if producer.poll() is not None:
                        break
                    # A camera that goes quiet mid-stream has lost its
                    # session (often to the phone app); reconnect.
                    if time.time() - last > 10.0:
                        self.error = "the camera stopped sending"
                        break
                    continue
                chunk = producer.stdout.read(65536)
                if not chunk:
                    break
                last = time.time()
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
                    self.owner.count_frame(self.source)
                    produced = True
                    self.error = ""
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
            if not produced and not self.error:
                self.error = "the camera is not answering"
        return produced


VIEWER: Viewer | None = None


class Handler(BaseHTTPRequestHandler):
    server_version = f"VivitarWindow/{VERSION}"
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        if VIEWER and VIEWER.verbose:
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    # -- routing --------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            return self.send_html(INDEX_HTML)
        if path == "/stream.mjpeg":
            return self.send_stream(query)
        if path == "/api/sources":
            return self.send_json(self.sources_payload())
        if path == "/api/frames":
            return self.send_json(self.frames_payload(query))
        if path == "/api/health":
            return self.send_json({
                "ok": True, "version": VERSION,
                "sources": sorted(VIEWER.sources),
            })
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        return self.send_text(404, "Not found")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()

    # -- payloads -------------------------------------------------------
    def sources_payload(self):
        sources = [
            {"slug": slug, "name": pretty_name(slug)}
            for slug in VIEWER.sources
        ]
        return {
            "ok": bool(sources),
            "title": VIEWER.title,
            "panes": VIEWER.panes,
            "sources": sources,
            "selected": sources[0]["slug"] if sources else "",
            "error": "" if sources else (
                "No camera stream yet. Start the bridge, or launch with "
                "--source rtsp://<camera-ip>:5544/11"
            ),
        }

    def frames_payload(self, query):
        source = (query.get("src") or [""])[0].strip()
        if not SLUG_RE.match(source):
            return {"ok": False, "error": "bad source name"}
        relay = VIEWER.relay_for(source)
        return {
            "ok": True,
            "src": source,
            "frames": VIEWER.frame_count(source),
            "at": time.time(),
            "where": mask_url(relay.url),
            "error": relay.error,
        }

    # -- responses ------------------------------------------------------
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

    # -- the video ------------------------------------------------------
    def send_stream(self, query):
        source = (query.get("src") or [""])[0].strip()
        if not SLUG_RE.match(source):
            return self.send_text(400, "Give a source name, for example "
                                       "?src=camera")
        if not VIEWER.url_for(source):
            return self.send_text(404, "No such source")
        if not shutil.which("ffmpeg"):
            return self.send_text(500, "ffmpeg is not installed. Add it with: "
                                       "sudo apt-get install -y ffmpeg")

        relay = VIEWER.relay_for(source)
        # Every page reads the one relay, so a reconnecting tab never has to
        # beat its own old ffmpeg to the camera's single session.
        if not relay.wait_for_frame(12.0):
            return self.send_text(503, "The camera has not sent a frame yet; "
                                       "it may be busy in its phone app. "
                                       "This page keeps trying.")
        try:
            self.send_response(200)
            self.send_header(
                "Content-Type",
                f"multipart/x-mixed-replace; boundary={BOUNDARY}")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            # A viewer that stops reading must not wedge its thread forever.
            self.connection.settimeout(15.0)

            seen = -1
            while True:
                frame, seq = relay.wait_next(seen, 12.0)
                if seq == seen:
                    return  # the camera went quiet; the page will reconnect
                seen = seq
                self.wfile.write(
                    b"--" + BOUNDARY.encode() + b"\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Content-Length: " + str(len(frame)).encode() + b"\r\n"
                    b"\r\n" + frame + b"\r\n")
                self.wfile.flush()
        except (OSError, ValueError):
            pass


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#07080a">
<title>Vivitar Smart Cam</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Crect x='1.5' y='1.5' width='13' height='13' rx='1' fill='%23e6e1d6'/%3E%3Cpath d='M8 1.5v13M1.5 8h13' stroke='%23161a20' stroke-width='1.4'/%3E%3C/svg%3E">
<style>
:root{
  --bar: clamp(7px, 1.15vmin, 18px);
  --frame: clamp(16px, 2.6vmin, 42px);
  --ink:#f2f4f8;
  --dim:#9aa4b2;
  --live:#ff5566;
  --line:rgba(255,255,255,.12);
  --panel:rgba(12,15,20,.78);
}
*{box-sizing:border-box}
html,body{height:100%;height:100dvh}
body{
  margin:0;background:#06070a;color:var(--ink);overflow:hidden;
  font:15px/1.45 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  -webkit-font-smoothing:antialiased;
}
/* ---- the wall the window is set into ------------------------------- */
.wall{position:fixed;inset:0;z-index:0;
  background:
    radial-gradient(72% 58% at 50% 26%, #1a1d24 0%, #0d1015 52%, #06070a 100%);
}
.wall::after{content:"";position:absolute;inset:0;opacity:.5;
  background-image:
    repeating-linear-gradient(0deg, rgba(255,255,255,.022) 0 1px, transparent 1px 3px),
    repeating-linear-gradient(90deg, rgba(0,0,0,.10) 0 2px, transparent 2px 6px);
}
/* ---- the window ---------------------------------------------------- */
.window{position:absolute;inset:5vmin 5vmin 12vmin 5vmin;z-index:2}
.frame{
  position:relative;width:100%;height:100%;padding:var(--frame);border-radius:11px;
  background:
    linear-gradient(152deg,#fbf8f1 0%,#eee9dd 22%,#d9d3c5 46%,#c3bcac 66%,#dad4c6 86%,#f3efe6 100%);
  box-shadow:
    0 2px 0 rgba(255,255,255,.75) inset,
    0 0 0 1px rgba(0,0,0,.55),
    0 0 0 7px rgba(0,0,0,.22),
    0 42px 78px rgba(0,0,0,.72);
}
.frame::after{content:"";position:absolute;inset:calc(var(--frame) * -0.5);border-radius:16px;
  pointer-events:none;box-shadow:inset 0 0 0 1px rgba(255,255,255,.10);
}
.opening{
  position:relative;width:100%;height:100%;overflow:hidden;background:#04060a;
  border-radius:2px;
  box-shadow:
    inset 0 0 0 2px rgba(0,0,0,.72),
    inset 0 0 90px rgba(0,0,0,.78);
}
#feed{
  position:absolute;inset:0;width:100%;height:100%;object-fit:cover;
  display:block;background:#04060a;user-select:none;-webkit-user-drag:none;
}
/* glass: a soft daylight sheen across the panes */
.glass{position:absolute;inset:0;pointer-events:none;mix-blend-mode:screen;
  background:
    linear-gradient(114deg,
      rgba(255,255,255,.10) 0%, rgba(255,255,255,.035) 18%,
      rgba(255,255,255,0) 42%, rgba(150,190,255,.045) 66%,
      rgba(255,255,255,.075) 88%, rgba(255,255,255,.02) 100%),
    radial-gradient(75% 55% at 16% 4%, rgba(255,255,255,.10), transparent 62%);
}
.vignette{position:absolute;inset:0;pointer-events:none;
  background:radial-gradient(120% 90% at 50% 50%, transparent 52%, rgba(0,0,0,.42) 100%);
}
/* muntin bars */
.muntins{position:absolute;inset:0;pointer-events:none}
.muntin{position:absolute;box-shadow:0 0 16px rgba(0,0,0,.62);border-radius:1px}
.muntin.v{top:0;bottom:0;width:var(--bar);transform:translateX(-50%);
  background:linear-gradient(90deg,#f6f3ea,#ded9cc 46%,#b7b0a0 78%,#8f887a);}
.muntin.h{left:0;right:0;height:var(--bar);transform:translateY(-50%);
  background:linear-gradient(180deg,#f6f3ea,#ded9cc 46%,#b7b0a0 78%,#8f887a);}
/* the sill */
.sill{
  position:absolute;left:calc(var(--frame) * -1 - 2.8vmin);
  right:calc(var(--frame) * -1 - 2.8vmin);
  bottom:calc(var(--frame) * -1 - 3.6vmin);
  height:3.6vmin;border-radius:3px;z-index:3;
  background:linear-gradient(180deg,#f0ece2 0%,#d3ccbe 42%,#a8a193 100%);
  box-shadow:
    0 22px 38px rgba(0,0,0,.6),
    inset 0 1px 0 rgba(255,255,255,.8),
    inset 0 -1px 0 rgba(0,0,0,.35);
}
/* ---- HUD ----------------------------------------------------------- */
.bar{position:absolute;left:0;right:0;z-index:10;display:flex;align-items:center;
  justify-content:space-between;gap:16px;padding:18px 22px;
  transition:opacity .3s ease, transform .3s ease;}
.top{top:0}
.bottom{bottom:0;font-size:13px;color:var(--dim)}
body.idle .bar{opacity:0;pointer-events:none}
body.idle .top{transform:translateY(-8px)}
body.idle .bottom{transform:translateY(8px)}
body.idle{cursor:none}
.ident{display:flex;align-items:center;gap:12px;min-width:0}
.badge{display:inline-flex;align-items:center;gap:7px;padding:5px 10px;border-radius:999px;
  background:rgba(255,85,102,.13);border:1px solid rgba(255,85,102,.34);color:#ff8d99;
  font-size:10.5px;font-weight:700;letter-spacing:.13em;text-transform:uppercase;white-space:nowrap}
.badge .dot{width:7px;height:7px;border-radius:50%;background:var(--live);animation:pulse 1.8s infinite}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(255,85,102,.5)}70%{box-shadow:0 0 0 9px rgba(255,85,102,0)}100%{box-shadow:0 0 0 0 rgba(255,85,102,0)}}
.badge.waiting{background:rgba(255,255,255,.07);border-color:var(--line);color:var(--dim)}
.badge.waiting .dot{background:var(--dim);animation:none}
h1{font-size:16px;font-weight:600;margin:0;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis;letter-spacing:.02em}
.tools{display:flex;align-items:center;gap:10px;flex-shrink:0}
.picker{display:inline-flex}
.picker[hidden]{display:none}
select{appearance:none;background-color:rgba(12,15,20,.74);color:var(--ink);
  border:1px solid var(--line);border-radius:9px;padding:8px 30px 8px 11px;font:inherit;
  font-size:13px;cursor:pointer;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 12 12'%3E%3Cpath d='M2.5 4.5 6 8l3.5-3.5' fill='none' stroke='%239aa4b2' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");
  background-repeat:no-repeat;background-position:right 9px center;background-size:12px}
select:hover{border-color:rgba(255,255,255,.24)}
.clock{font-variant-numeric:tabular-nums;font-size:13px;color:var(--dim);letter-spacing:.07em}
.icon{display:grid;place-items:center;width:38px;height:38px;border-radius:9px;
  border:1px solid var(--line);background:rgba(12,15,20,.74);color:var(--ink);
  cursor:pointer;padding:0;transition:background .15s ease,border-color .15s ease}
.icon:hover{background:rgba(34,44,62,.86);border-color:rgba(255,255,255,.22)}
.icon:active{transform:translateY(1px)}
.icon svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.8;
  stroke-linecap:round;stroke-linejoin:round}
.stats{display:flex;align-items:center;gap:9px;font-variant-numeric:tabular-nums;white-space:nowrap}
.pulse{width:6px;height:6px;border-radius:50%;background:var(--live)}
.pulse.stale{background:var(--dim)}
.hint{display:flex;align-items:center;gap:6px;opacity:.85;white-space:nowrap}
kbd{font:inherit;font-size:11px;padding:2px 5px;border:1px solid var(--line);border-radius:5px;
  background:rgba(255,255,255,.05);color:var(--ink)}
.sep{opacity:.4;margin:0 2px}
/* ---- portrait ------------------------------------------------------ */
@media (orientation: portrait){
  :root{--frame: clamp(12px, 2.2vmin, 30px);--bar: clamp(6px, 0.9vmin, 13px)}
  .window{inset:4vmin 4vmin 11vmin 4vmin}
  .bar{padding:14px 16px;gap:10px}
  h1{font-size:14px}
  .clock{display:none}
  .hint{display:none}
  .stats{font-size:12px}
  .card{padding:22px 20px 18px}
}
/* ---- the message card ---------------------------------------------- */
.message{position:absolute;inset:0;z-index:9;display:grid;place-items:center;padding:24px;
  background:radial-gradient(60% 60% at 50% 45%,rgba(8,12,20,.55),rgba(0,0,0,.86))}
.message[hidden]{display:none}
.card{max-width:440px;text-align:center;padding:26px 26px 22px;border-radius:18px;
  background:var(--panel);border:1px solid var(--line);
  box-shadow:0 24px 60px rgba(0,0,0,.55);backdrop-filter:blur(8px)}
.card .mark{width:52px;height:52px;margin:0 auto 14px}
.card .mark svg{width:100%;height:100%}
.card h2{margin:0 0 8px;font-size:17px;font-weight:600;letter-spacing:.01em}
.card p{margin:0;color:var(--dim);font-size:14px;line-height:1.55}
.card code{font-size:12.5px;color:#cfd8e6;background:rgba(255,255,255,.06);
  border:1px solid var(--line);border-radius:6px;padding:2px 6px}
</style>
</head>
<body>
<div class="wall"></div>

<div class="window">
  <div class="frame">
    <div class="opening">
      <img id="feed" alt="Live camera view">
      <div class="glass"></div>
      <div class="muntins" id="muntins"></div>
      <div class="vignette"></div>
    </div>
    <div class="sill"></div>
  </div>
</div>

<div class="bar top">
  <div class="ident">
    <span class="badge waiting" id="badge"><span class="dot"></span><span id="badgeText">Connecting</span></span>
    <h1 id="title">Vivitar Smart Cam</h1>
  </div>
  <div class="tools">
    <label class="picker" id="picker" hidden><select id="sources"></select></label>
    <span class="clock" id="clock">--:--</span>
    <button class="icon" id="panesBtn" title="Change panes (P)" aria-label="Change panes">
      <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="1.5"/><path d="M12 4v16M3 12h18"/></svg>
    </button>
    <button class="icon" id="fullBtn" title="Fullscreen (F)" aria-label="Fullscreen">
      <svg viewBox="0 0 24 24"><path d="M4 9V5.5A1.5 1.5 0 0 1 5.5 4H9M15 4h3.5A1.5 1.5 0 0 1 20 5.5V9M20 15v3.5a1.5 1.5 0 0 1-1.5 1.5H15M9 20H5.5A1.5 1.5 0 0 1 4 18.5V15"/></svg>
    </button>
  </div>
</div>

<div class="bar bottom">
  <div class="stats">
    <span class="pulse stale" id="pulse"></span>
    <span id="stats">waiting for frames</span>
  </div>
  <div class="hint">
    <kbd>F</kbd> fullscreen <span class="sep">·</span>
    <kbd>P</kbd> panes <span class="sep">·</span>
    <kbd>R</kbd> reconnect
  </div>
</div>

<div class="message" id="message" hidden>
  <div class="card">
    <div class="mark">
      <svg viewBox="0 0 24 24" fill="none" stroke="#9aa4b2" stroke-width="1.2">
        <rect x="2.5" y="3.5" width="19" height="17" rx="1.5"/>
        <path d="M12 3.5v17M2.5 12h19"/>
      </svg>
    </div>
    <h2 id="msgTitle">Waiting for the camera</h2>
    <p id="msgBody">The stream is not answering yet.</p>
  </div>
</div>

<script>
(() => {
  const FEED = document.getElementById('feed');
  const TITLE = document.getElementById('title');
  const BADGE = document.getElementById('badge');
  const BADGE_TEXT = document.getElementById('badgeText');
  const CLOCK = document.getElementById('clock');
  const STATS = document.getElementById('stats');
  const PULSE = document.getElementById('pulse');
  const MESSAGE = document.getElementById('message');
  const MSG_TITLE = document.getElementById('msgTitle');
  const MSG_BODY = document.getElementById('msgBody');
  const MUNTINS = document.getElementById('muntins');
  const PICKER = document.getElementById('picker');
  const SOURCES = document.getElementById('sources');

  const LAYOUTS = [[2, 2], [3, 2], [3, 3], [2, 3], [1, 2], [1, 1]];
  let layout = 0;
  let manual = false;
  let source = '';
  let frames = -1;
  let lastChange = Date.now();
  let rate = 0;
  let retryAt = 0;
  let retries = 0;
  let where = '';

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

  function setPanes(index, fromUser) {
    layout = (index + LAYOUTS.length) % LAYOUTS.length;
    const [cols, rows] = LAYOUTS[layout];
    drawPanes(cols, rows);
    if (fromUser) {
      manual = true;
      try { localStorage.setItem('vivitar.panes', String(layout)); } catch (e) {}
    }
  }

  // A tall screen gets tall panes: two columns, three rows.
  function orientationLayout() {
    return window.innerHeight > window.innerWidth * 1.02 ? 3 : 0;
  }

  function setState(kind, text) {
    BADGE.className = 'badge ' + kind;
    BADGE_TEXT.textContent = text;
  }

  function esc(text) {
    return String(text).replace(/[&<>"]/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  }

  function showMessage(title, body) {
    MSG_TITLE.textContent = title;
    MSG_BODY.innerHTML = body;
    MESSAGE.hidden = false;
  }

  function hideMessage() { MESSAGE.hidden = true; }

  function connect() {
    const url = '/stream.mjpeg?src=' + encodeURIComponent(source) +
      '&t=' + Date.now();
    FEED.src = url;
    lastChange = Date.now();
    setState('waiting', retries ? 'Reconnecting' : 'Connecting');
  }

  function scheduleRetry() {
    const now = Date.now();
    if (now < retryAt) return;
    retries += 1;
    const delay = Math.min(8000, 900 * retries);
    retryAt = now + delay;
    setTimeout(() => { if (Date.now() >= retryAt) connect(); }, delay + 30);
  }

  async function poll() {
    if (!source) return;
    try {
      const response = await fetch('/api/frames?src=' + encodeURIComponent(source),
        { cache: 'no-store' });
      const data = await response.json();
      if (data.ok && data.where) where = data.where;
      if (data.ok && data.frames !== frames) {
        if (frames >= 0) {
          const delta = data.frames - frames;
          rate = rate ? rate * 0.6 + delta * 0.4 : delta;
        }
        frames = data.frames;
        lastChange = Date.now();
        retries = 0;
        setState('', 'Live');
        hideMessage();
      }
    } catch (e) { /* server restarting; the next tick will see it */ }

    const age = Date.now() - lastChange;
    if (source && age > 9000) {
      PULSE.classList.add('stale');
      setState('waiting', 'Reconnecting');
      if (MESSAGE.hidden) {
        showMessage('Looking for the camera', where
          ? 'No answer from <code>' + esc(where) + '</code>. It may be off, ' +
            'off Wi-Fi, or on a new address — this page keeps retrying.'
          : 'The stream is not answering yet.');
      }
      scheduleRetry();
    }

    const w = FEED.naturalWidth, h = FEED.naturalHeight;
    const bits = [];
    bits.push(age > 9000 ? 'no frames' : (Math.max(0, Math.round(rate)) + ' fps'));
    if (w && h) bits.push(w + '×' + h);
    bits.push(LAYOUTS[layout][0] + '×' + LAYOUTS[layout][1] + ' panes');
    STATS.textContent = bits.join('  ·  ');
    PULSE.classList.toggle('stale', age > 9000);
  }

  async function loadSources() {
    try {
      const response = await fetch('/api/sources', { cache: 'no-store' });
      const data = await response.json();
      TITLE.textContent = data.title || 'Vivitar Smart Cam';
      document.title = TITLE.textContent;
      if (!data.ok || !data.sources.length) {
        showMessage('No camera yet',
          'Launch the app with a stream:<br><code>--source rtsp://10.0.0.50:5544/11</code>');
        setState('waiting', 'No source');
        return;
      }
      SOURCES.textContent = '';
      data.sources.forEach(item => {
        const option = document.createElement('option');
        option.value = item.slug;
        option.textContent = item.name;
        SOURCES.appendChild(option);
      });
      PICKER.hidden = data.sources.length < 2;
      source = data.selected;
      SOURCES.value = source;
      connect();
    } catch (e) {
      showMessage('Cannot reach the app',
        'The local server stopped answering. Reload the page.');
    }
  }

  function toggleFullscreen() {
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    } else {
      document.documentElement.requestFullscreen().catch(() => {});
    }
  }

  document.getElementById('fullBtn').addEventListener('click', toggleFullscreen);
  document.getElementById('panesBtn').addEventListener('click', () => setPanes(layout + 1, true));
  SOURCES.addEventListener('change', () => {
    source = SOURCES.value;
    frames = -1; rate = 0; retries = 0; retryAt = 0;
    connect();
  });

  document.addEventListener('keydown', (event) => {
    if (event.target.tagName === 'SELECT') return;
    const key = event.key.toLowerCase();
    if (key === 'f') { event.preventDefault(); toggleFullscreen(); }
    else if (key === 'p') { event.preventDefault(); setPanes(layout + 1, true); }
    else if (key === 'r') { event.preventDefault(); retries = 0; retryAt = 0; connect(); }
  });

  // HUD fades away while the mouse is still.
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
    CLOCK.textContent = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }
  tickClock();
  setInterval(tickClock, 1000);

  let saved = null;
  try { saved = localStorage.getItem('vivitar.panes'); } catch (e) {}
  if (saved !== null && LAYOUTS[parseInt(saved, 10)]) {
    setPanes(parseInt(saved, 10), true);
  } else {
    setPanes(orientationLayout(), false);
  }

  // Turning the screen reflows the window unless panes were picked by hand.
  let resizeTimer;
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (!manual) setPanes(orientationLayout(), false);
    }, 160);
  });

  loadSources();
  setInterval(poll, 1500);
})();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def parse_sources(values: list[str]) -> dict[str, str]:
    sources: dict[str, str] = {}
    for index, value in enumerate(values or []):
        text = value.strip()
        if not text:
            continue
        name, url = "", text
        if "=" in text and not text.lower().startswith(("rtsp", "http", "rtmp")):
            name, url = text.split("=", 1)
            name, url = name.strip(), url.strip()
        slug = camera_slug(name) if name else ("camera" if not sources else f"camera{index + 1}")
        sources[slug] = url
    return sources


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="A fullscreen window view for a smart camera.",
        add_help=True,
    )
    parser.add_argument("--source", action="append", default=[],
                        help="stream URL (repeatable, optionally name=url)")
    parser.add_argument("--title", default="Vivitar Smart Cam",
                        help="the name shown on screen")
    parser.add_argument("--panes", default="2x2",
                        choices=["2x2", "3x2", "3x3", "2x1", "1x1"],
                        help="pane grid to start with")
    parser.add_argument("--rotate", type=int, default=0, choices=[0, 90, 180, 270],
                        help="turn the picture right by this many degrees")
    parser.add_argument("--port", type=int, default=8771, help="port to serve on")
    parser.add_argument("--host", default="127.0.0.1", help="bind address")
    parser.add_argument("--rtsp-base", default="", help="bridge RTSP base")
    parser.add_argument("--go2rtc", default=DEFAULT_GO2RTC,
                        help="bridge go2rtc API for listing cameras")
    parser.add_argument("--width", type=int, default=1920, help="downscale width")
    parser.add_argument("--fps", type=int, default=15, help="frames per second")
    parser.add_argument("--quality", type=int, default=5, help="MJPEG quality 1..31")
    parser.add_argument("--find", action="store_true",
                        help="scan the LAN for Vivitar RTSP cameras and exit")
    parser.add_argument("--user", default="", help="camera user for --find")
    parser.add_argument("--pass", dest="password", default="",
                        help="camera password for --find")
    parser.add_argument("--open", action="store_true", help="open the browser")
    parser.add_argument("--verbose", action="store_true", help="log requests")
    args = parser.parse_args(argv)

    if args.find:
        prefix = local_prefix()
        if not prefix:
            print("Could not work out this machine's network.", file=sys.stderr)
            return 2
        print(f"Scanning {prefix}0/24 for RTSP cameras on "
              f"{', '.join(map(str, VIVITAR_PORTS))} ...", flush=True)
        found = find_vivitar(prefix, args.user, args.password)
        if not found:
            print("No RTSP camera answered. Check that it is powered on and "
                  "joined to this Wi-Fi, then try again.")
            return 1
        for url in found:
            print(url)
        print("\nUse one with:  ./vivitar_window.py --source '<url>' --open")
        return 0

    sources = parse_sources(args.source)
    if not sources:
        cameras = list_cameras(args.go2rtc)
        for camera in cameras or []:
            sources[camera["slug"]] = f"{args.rtsp_base or DEFAULT_RTSP}/{camera['slug']}"
        if not sources:
            print("No camera found. Start the bridge, or pass a stream with "
                  "--source rtsp://<camera-ip>:5544/11", file=sys.stderr)

    host = args.host
    port = args.port
    if not port_open(host if host != "0.0.0.0" else "127.0.0.1", port, 0.6):
        pass  # free port: carry on
    else:
        print(f"Port {port} is already in use. Try --port {port + 1}.",
              file=sys.stderr)
        return 2

    global VIEWER
    VIEWER = Viewer(args, sources)
    for slug in sources:
        VIEWER.relay_for(slug)  # one camera connection, before any page asks
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True

    address = f"http://{host}:{port}/"
    if host == "0.0.0.0":
        address = f"http://127.0.0.1:{port}/"
    print(f"Window view on {address}  (Ctrl+C to stop)")
    if args.open:
        threading.Timer(0.4, lambda: webbrowser.open(address)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.shutdown()
        server.server_close()
        if VIEWER:
            VIEWER.stop_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
