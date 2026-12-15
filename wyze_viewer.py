#!/usr/bin/env python3
"""
wyze_viewer.py - a standalone, fullscreen live viewer for Wyze cameras.

This is the Live view from Sepian's Wyze page, standing on its own: one file,
the Python standard library and ffmpeg. It does not import Sepian and never
touches Wyze's cloud API, so it needs no account, API key or password - only
the local Wyze bridge, which already holds the camera session.

    ./wyze_bridge.sh start              # once, if it is not already running
    python3 wyze_viewer.py              # http://127.0.0.1:8770
    python3 wyze_viewer.py --open       # ...and open the browser
    python3 wyze_viewer.py --list       # camera names on the bridge
    python3 wyze_viewer.py --camera garage_cam --port 8770

The page is edge-to-edge video. F or the button enters real fullscreen,
left/right switch cameras, R reconnects, and the controls fade out when the
mouse is still. Each browser tab pulls one RTSP consumer from go2rtc and
ffmpeg turns it into MJPEG; go2rtc shares the camera session between them.

The bridge publishes each camera as rtsp://127.0.0.1:8554/<camera_slug>, the
same URL Sepian's plugin uses. The stream is video only (MJPEG carries no
audio); Adam's two-way audio stays in Sepian's speak tool.

Options:
  --camera SLUG     camera to show first (default: first on the bridge)
  --port N          port to serve on (default 8770)
  --host ADDR       bind address (default 127.0.0.1; 0.0.0.0 exposes it)
  --rtsp-base URL   bridge RTSP base (default rtsp://127.0.0.1:8554)
  --go2rtc URL      bridge go2rtc API (default http://127.0.0.1:1984)
  --width PX        downscale wider frames to this width (0 = native)
  --fps N           frames per second sent to the browser (default 15)
  --quality N       MJPEG quality, 1 best .. 31 smallest (default 5)
  --open            open the page in the default browser
  --list            print the cameras on the bridge and exit
  --verbose         log requests and ffmpeg errors
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
DEFAULT_RTSP = "rtsp://127.0.0.1:8554"
DEFAULT_GO2RTC = "http://127.0.0.1:1984"
BOUNDARY = "wyzeframe"
VERSION = "1.0"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def camera_slug(name: str) -> str:
    """The bridge's stream name for a camera: 'Garage Cam' -> 'garage_cam'."""
    slug = re.sub(r"[^a-z0-9]+", "_", str(name or "").lower()).strip("_")
    return slug or "camera"


def pretty_name(slug: str) -> str:
    return re.sub(r"[_-]+", " ", slug).strip().title()


def plugin_rtsp_base() -> str:
    """Reuse the bridge base Sepian's plugin already points at, if present."""
    try:
        data = json.loads(
            (APP_DIR / "plugins" / "plugin_config.json").read_text())
    except (OSError, ValueError):
        return ""
    config = ((data.get("WyzeCamPlugin") or {}).get("config") or {})
    base = str(config.get("rtsp_base") or "").strip()
    return base if base.startswith("rtsp://") else ""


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


def port_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

class Viewer:
    """Settings shared by every request, plus the live frame counters."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.rtsp_base = str(args.rtsp_base).rstrip("/")
        self.go2rtc = str(args.go2rtc).rstrip("/")
        self.camera = camera_slug(args.camera) if args.camera else ""
        self.width = max(0, int(args.width))
        self.fps = max(1, min(30, int(args.fps)))
        self.quality = max(1, min(31, int(args.quality)))
        self.verbose = bool(args.verbose)
        self.frames = defaultdict(int)
        self.lock = threading.Lock()
        self.processes = set()
        self.slots = threading.BoundedSemaphore(6)

    # -- stream ---------------------------------------------------------
    def stream_url(self, camera: str) -> str:
        return f"{self.rtsp_base}/{camera}"

    def ffmpeg_command(self, camera: str):
        command = [
            shutil.which("ffmpeg") or "ffmpeg",
            "-hide_banner", "-loglevel", "error", "-nostdin",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-rtsp_transport", "tcp",
            "-i", self.stream_url(camera),
            "-an",
        ]
        if self.width:
            command += ["-vf", f"scale='min({self.width},iw)':-2"]
        command += [
            "-f", "mjpeg", "-q:v", str(self.quality),
            "-r", str(self.fps), "pipe:1",
        ]
        return command

    # -- stats ----------------------------------------------------------
    def count_frame(self, camera: str) -> None:
        with self.lock:
            self.frames[camera] += 1

    def frame_count(self, camera: str) -> int:
        with self.lock:
            return self.frames.get(camera, 0)

    def track(self, process: subprocess.Popen) -> None:
        with self.lock:
            self.processes.add(process)

    def untrack(self, process: subprocess.Popen) -> None:
        with self.lock:
            self.processes.discard(process)

    def stop_all(self) -> None:
        with self.lock:
            running = list(self.processes)
            self.processes.clear()
        for process in running:
            try:
                process.kill()
            except OSError:
                pass


VIEWER: Viewer | None = None


class Handler(BaseHTTPRequestHandler):
    server_version = f"WyzeViewer/{VERSION}"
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
        if path == "/api/cameras":
            return self.send_json(self.cameras_payload())
        if path == "/api/frames":
            return self.send_json(self.frames_payload(query))
        if path == "/api/health":
            return self.send_json({
                "ok": True, "version": VERSION,
                "go2rtc": VIEWER.go2rtc, "rtsp": VIEWER.rtsp_base,
                "camera": VIEWER.camera,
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
    def cameras_payload(self):
        cameras = list_cameras(VIEWER.go2rtc)
        if cameras is None:
            return {
                "ok": False,
                "cameras": [],
                "selected": "",
                "error": (
                    f"The bridge is not answering at {VIEWER.go2rtc}. On the "
                    "computer, run  ./wyze_bridge.sh start  and reload."
                ),
            }
        if not cameras:
            return {
                "ok": False,
                "cameras": [],
                "selected": "",
                "error": (
                    "The bridge is running but has no camera streams yet. It "
                    "may still be waking the camera; give it a moment and "
                    "reload."
                ),
            }
        slugs = {camera["slug"] for camera in cameras}
        selected = VIEWER.camera if VIEWER.camera in slugs else cameras[0]["slug"]
        return {"ok": True, "cameras": cameras, "selected": selected}

    def frames_payload(self, query):
        camera = (query.get("camera") or [VIEWER.camera or ""])[0].strip()
        if not SLUG_RE.match(camera):
            return {"ok": False, "error": "bad camera name"}
        return {
            "ok": True,
            "camera": camera,
            "frames": VIEWER.frame_count(camera),
            "at": time.time(),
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
        camera = (query.get("camera") or [VIEWER.camera or ""])[0].strip()
        if not SLUG_RE.match(camera):
            return self.send_text(400, "Give a camera name, for example "
                                       "?camera=garage_cam")

        if not VIEWER.slots.acquire(blocking=False):
            return self.send_text(503, "Too many streams open; close another "
                                       "viewer tab and try again.")
        process = None
        try:
            command = VIEWER.ffmpeg_command(camera)
            if VIEWER.verbose:
                sys.stderr.write("ffmpeg %s\n" % " ".join(command))
            try:
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=None if VIEWER.verbose else subprocess.DEVNULL,
                    bufsize=0,
                )
            except OSError as exc:
                return self.send_text(
                    500, f"Could not start ffmpeg: {exc}. Install it with: "
                         "sudo apt-get install -y ffmpeg")
            VIEWER.track(process)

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

            buffer = b""
            while True:
                chunk = process.stdout.read(65536)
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
                    frame = buffer[start:end + 2]
                    buffer = buffer[end + 2:]
                    self.wfile.write(
                        b"--" + BOUNDARY.encode() + b"\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: " + str(len(frame)).encode() + b"\r\n"
                        b"\r\n" + frame + b"\r\n")
                    self.wfile.flush()
                    VIEWER.count_frame(camera)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if process is not None:
                if process.poll() is None:
                    try:
                        process.kill()
                    except OSError:
                        pass
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
                VIEWER.untrack(process)
            VIEWER.slots.release()


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#000000">
<title>Wyze Live</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='5' fill='%23ff4d5e'/%3E%3C/svg%3E">
<style>
:root{--ink:#eef2ff;--dim:#9fb0d0;--accent:#7ea6ff;--live:#ff4d5e;--line:rgba(255,255,255,.11);--panel:rgba(10,14,24,.78)}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:#000;color:var(--ink);overflow:hidden;-webkit-font-smoothing:antialiased;font:15px/1.4 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
.stage{position:fixed;inset:0;background:#000;isolation:isolate}
#feed{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;background:#000;display:block}
.shade{position:absolute;left:0;right:0;height:130px;pointer-events:none;z-index:1}
.top-shade{top:0;background:linear-gradient(180deg,rgba(0,0,0,.68),rgba(0,0,0,0))}
.bottom-shade{bottom:0;background:linear-gradient(0deg,rgba(0,0,0,.58),rgba(0,0,0,0))}
.bar{position:absolute;left:0;right:0;z-index:2;display:flex;align-items:center;justify-content:space-between;gap:16px;padding:16px 20px;transition:opacity .3s ease,transform .3s ease}
.top{top:0}
.bottom{bottom:0;font-size:13px;color:var(--dim)}
body.idle .bar{opacity:0;pointer-events:none}
body.idle .top{transform:translateY(-8px)}
body.idle .bottom{transform:translateY(8px)}
body.idle{cursor:none}
.ident{display:flex;align-items:center;gap:12px;min-width:0}
.badge{display:inline-flex;align-items:center;gap:7px;padding:5px 10px;border-radius:999px;background:rgba(255,77,94,.13);border:1px solid rgba(255,77,94,.34);color:#ff8d99;font-size:10.5px;font-weight:700;letter-spacing:.13em;text-transform:uppercase;white-space:nowrap}
.badge .dot{width:7px;height:7px;border-radius:50%;background:var(--live);animation:pulse 1.8s infinite}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(255,77,94,.5)}70%{box-shadow:0 0 0 9px rgba(255,77,94,0)}100%{box-shadow:0 0 0 0 rgba(255,77,94,0)}}
.badge.connecting,.badge.reconnecting{background:rgba(255,255,255,.07);border-color:var(--line);color:var(--dim)}
.badge.connecting .dot,.badge.reconnecting .dot{background:var(--dim);animation:none}
.badge.error{background:rgba(255,176,32,.12);border-color:rgba(255,176,32,.35);color:#ffc266}
.badge.error .dot{background:#ffb020;animation:none}
h1{font-size:17px;font-weight:600;margin:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;letter-spacing:.01em}
.tools{display:flex;align-items:center;gap:10px;flex-shrink:0}
.picker{display:inline-flex}
.picker[hidden]{display:none}
select{appearance:none;background-color:rgba(10,14,24,.72);color:var(--ink);border:1px solid var(--line);border-radius:9px;padding:9px 30px 9px 11px;font:inherit;font-size:13px;cursor:pointer;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 12 12'%3E%3Cpath d='M2.5 4.5 6 8l3.5-3.5' fill='none' stroke='%239fb0d0' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");background-repeat:no-repeat;background-position:right 9px center;background-size:12px}
select:hover{border-color:rgba(255,255,255,.24)}
.clock{font-variant-numeric:tabular-nums;font-size:13px;color:var(--dim);letter-spacing:.07em}
.icon{display:grid;place-items:center;width:38px;height:38px;border-radius:9px;border:1px solid var(--line);background:rgba(10,14,24,.72);color:var(--ink);cursor:pointer;padding:0}
.icon:hover{background:rgba(30,40,60,.85)}
.icon svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.stats{display:flex;align-items:center;gap:9px;font-variant-numeric:tabular-nums;white-space:nowrap}
.pulse{width:6px;height:6px;border-radius:50%;background:var(--live)}
.pulse.stale{background:var(--dim)}
.hint{display:flex;align-items:center;gap:6px;opacity:.85;white-space:nowrap}
kbd{font:inherit;font-size:11px;padding:2px 5px;border:1px solid var(--line);border-radius:5px;background:rgba(255,255,255,.05);color:var(--ink)}
.sep{opacity:.4;margin:0 2px}
.message{position:absolute;inset:0;z-index:4;display:grid;place-items:center;padding:24px;background:radial-gradient(60% 60% at 50% 45%,rgba(10,16,30,.5),rgba(0,0,0,.86))}
.message[hidden]{display:none}
.card{max-width:430px;text-align:center;padding:26px 26px 22px;border-radius:18px;background:var(--panel);border:1px solid var(--line);box-shadow:0 24px 60px rgba(0,0,0,.5)}
.card h2{margin:0 0 8px;font-size:19px;font-weight:600}
.card p{margin:0 0 18px;color:var(--dim);font-size:14px;line-height:1.6;white-space:pre-line}
.card button{font:inherit;font-size:14px;font-weight:600;color:#08112a;background:var(--accent);border:0;border-radius:10px;padding:10px 18px;cursor:pointer}
.card button:hover{filter:brightness(1.08)}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
@media (max-width:640px){.hint,.clock{display:none}h1{font-size:15px}.bar{padding:12px 14px}.badge{padding:4px 8px}}
</style>
</head>
<body>
<div class="stage" id="stage">
  <img id="feed" alt="Live camera feed" decoding="async">
  <div class="shade top-shade"></div>
  <div class="shade bottom-shade"></div>

  <header class="bar top">
    <div class="ident">
      <span class="badge connecting" id="badge"><span class="dot"></span><span id="badgeText">CONNECTING</span></span>
      <h1 id="camName">Camera</h1>
    </div>
    <div class="tools">
      <label class="picker" id="picker" hidden>
        <span class="sr">Camera</span>
        <select id="camSelect"></select>
      </label>
      <span class="clock" id="clock">--:--:--</span>
      <button class="icon" id="fsBtn" type="button" aria-label="Fullscreen" title="Fullscreen (F)">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/></svg>
      </button>
    </div>
  </header>

  <footer class="bar bottom">
    <div class="stats"><span class="pulse" id="pulse"></span><span id="stats">connecting…</span></div>
    <div class="hint"><kbd>F</kbd> fullscreen<span class="sep">·</span><kbd>←</kbd><kbd>→</kbd> cameras<span class="sep">·</span><kbd>R</kbd> reconnect</div>
  </footer>

  <div class="message" id="message" hidden>
    <div class="card">
      <h2 id="msgTitle">No signal</h2>
      <p id="msgBody"></p>
      <button id="retryBtn" type="button">Try again</button>
    </div>
  </div>
</div>

<script>
(() => {
"use strict";
const $ = (id) => document.getElementById(id);
const feed = $("feed"), stage = $("stage"), select = $("camSelect"), picker = $("picker");
const badge = $("badge"), badgeText = $("badgeText"), camName = $("camName");
const stats = $("stats"), pulse = $("pulse"), clock = $("clock");
const message = $("message"), msgTitle = $("msgTitle"), msgBody = $("msgBody"), retryBtn = $("retryBtn");
const fsBtn = $("fsBtn");
const params = new URLSearchParams(location.search);

const state = {
  cameras: [], current: "", generation: 0, lastCount: 0, lastAt: 0,
  fps: 0, stalls: 0, retries: 0, watch: 0, retryTimer: 0,
};

const pretty = (slug) => slug.replace(/[_-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
const currentName = () => (state.cameras.find((c) => c.slug === state.current) || {}).name || state.current || "Camera";

async function api(path) {
  const response = await fetch(path, { cache: "no-store" });
  if (!response.ok) throw new Error((await response.text()).slice(0, 200) || response.statusText);
  return response.json();
}

function setBadge(kind) {
  badge.className = "badge " + kind;
  badgeText.textContent = kind === "live" ? "LIVE" : kind === "connecting" ? "CONNECTING" :
    kind === "reconnecting" ? "RECONNECTING" : "NO SIGNAL";
  pulse.classList.toggle("stale", kind !== "live");
}

function showMessage(title, body) {
  msgTitle.textContent = title;
  msgBody.textContent = body;
  message.hidden = false;
}
function hideMessage() { message.hidden = true; }

function schedule(fn, ms) {
  clearTimeout(state.retryTimer);
  const wait = Math.min(ms * Math.pow(1.6, state.retries), 8000);
  state.retries = Math.min(state.retries + 1, 6);
  state.retryTimer = setTimeout(fn, wait);
}

function updateName() {
  camName.textContent = currentName();
  document.title = currentName() + " — Live";
}

function play() {
  clearTimeout(state.retryTimer);
  const mine = ++state.generation;
  state.stalls = 0;
  setBadge("connecting");
  feed.onload = () => {
    if (mine !== state.generation) return;
    state.retries = 0;
    setBadge("live");
    hideMessage();
    renderStats();
  };
  feed.onerror = () => {
    if (mine !== state.generation) return;
    setBadge("reconnecting");
    showMessage("Reconnecting…", "The bridge is not sending frames yet. It may still be waking the camera.");
    schedule(play, 1200);
  };
  updateName();
  feed.src = "/stream.mjpeg?camera=" + encodeURIComponent(state.current) + "&t=" + Date.now();
  history.replaceState(null, "", "?camera=" + encodeURIComponent(state.current));
}

function selectCamera(slug) {
  if (!slug) return;
  state.current = slug;
  state.lastCount = 0;
  state.lastAt = 0;
  state.fps = 0;
  state.retries = 0;
  select.value = slug;
  play();
}

function buildSelect() {
  select.innerHTML = "";
  for (const camera of state.cameras) {
    const option = document.createElement("option");
    option.value = camera.slug;
    option.textContent = camera.name;
    select.append(option);
  }
  picker.hidden = state.cameras.length < 2;
  select.value = state.current;
}

function cycle(step) {
  if (state.cameras.length < 2) return;
  const index = state.cameras.findIndex((c) => c.slug === state.current);
  const next = state.cameras[(index + step + state.cameras.length) % state.cameras.length];
  selectCamera(next.slug);
}

function renderStats() {
  const bits = [];
  if (feed.naturalWidth) bits.push(feed.naturalWidth + "×" + feed.naturalHeight);
  if (state.fps) bits.push(state.fps + " fps");
  if (state.current) bits.push("MJPEG");
  stats.textContent = bits.join(" · ") || "connecting…";
}

async function watch() {
  if (document.hidden || !state.current) return;
  try {
    const data = await api("/api/frames?camera=" + encodeURIComponent(state.current));
    const now = performance.now();
    if (state.lastCount && data.frames > state.lastCount && state.lastAt) {
      const seconds = (now - state.lastAt) / 1000;
      if (seconds > 0.4) state.fps = Math.round((data.frames - state.lastCount) / seconds);
      state.stalls = 0;
    } else if (state.lastCount) {
      state.stalls += 1;
      if (state.stalls >= 4) { state.stalls = 0; play(); }
    }
    state.lastCount = data.frames;
    state.lastAt = now;
    renderStats();
  } catch (error) { /* the server went away; the page will retry on reload */ }
}

function tickClock() {
  clock.textContent = new Date().toLocaleTimeString([], { hour12: false });
}

async function toggleFullscreen() {
  try {
    if (!document.fullscreenElement) await stage.requestFullscreen();
    else await document.exitFullscreen();
  } catch (error) { /* the browser may refuse without a gesture */ }
}

let idleTimer = 0;
function wake() {
  document.body.classList.remove("idle");
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => document.body.classList.add("idle"), 3400);
}

async function boot() {
  clearInterval(state.watch);
  try {
    const data = await api("/api/cameras");
    state.cameras = data.cameras || [];
    if (!state.cameras.length) {
      setBadge("error");
      camName.textContent = "Wyze Live";
      document.title = "Wyze Live";
      showMessage("No camera on the bridge", data.error || "On the computer, run  ./wyze_bridge.sh start  and reload this page.");
      schedule(boot, 4000);
      return;
    }
    const wanted = (params.get("camera") || "").toLowerCase();
    state.current = (state.cameras.find((c) => c.slug === wanted) || state.cameras[0]).slug;
    buildSelect();
    updateName();
    hideMessage();
    play();
    state.watch = setInterval(watch, 2000);
    setTimeout(watch, 600);
  } catch (error) {
    setBadge("error");
    showMessage("Cannot reach the viewer", String(error && error.message ? error.message : error));
  }
}

select.addEventListener("change", () => selectCamera(select.value));
fsBtn.addEventListener("click", toggleFullscreen);
feed.addEventListener("dblclick", toggleFullscreen);
retryBtn.addEventListener("click", () => { hideMessage(); boot(); });
document.addEventListener("fullscreenchange", () => { wake(); });
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) { state.stalls = 0; state.lastCount = 0; watch(); }
});
window.addEventListener("keydown", (event) => {
  if (event.target instanceof HTMLSelectElement) return;
  const key = String(event.key || "").toLowerCase();
  if (key === "f") { event.preventDefault(); toggleFullscreen(); }
  else if (key === "r") { event.preventDefault(); play(); }
  else if (event.key === "ArrowRight") { event.preventDefault(); cycle(1); }
  else if (event.key === "ArrowLeft") { event.preventDefault(); cycle(-1); }
});
["mousemove", "pointerdown", "touchstart", "keydown", "wheel"].forEach((name) =>
  window.addEventListener(name, wake, { passive: true }));

tickClock();
setInterval(tickClock, 1000);
wake();
boot();
})();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Start-up
# ---------------------------------------------------------------------------

def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="wyze_viewer.py",
        description="Standalone fullscreen live viewer for cameras on the "
                    "local Wyze bridge.")
    parser.add_argument("--camera", default="",
                        help="camera slug to show first (default: first on the bridge)")
    parser.add_argument("--port", type=int, default=8770,
                        help="port to serve on (default 8770)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="bind address (default 127.0.0.1; 0.0.0.0 exposes it)")
    parser.add_argument("--rtsp-base", default="",
                        help=f"bridge RTSP base (default {DEFAULT_RTSP})")
    parser.add_argument("--go2rtc", default="",
                        help=f"bridge go2rtc API (default {DEFAULT_GO2RTC})")
    parser.add_argument("--width", type=int, default=1920,
                        help="downscale wider frames to this width; 0 keeps native")
    parser.add_argument("--fps", type=int, default=15,
                        help="frames per second sent to the browser (default 15)")
    parser.add_argument("--quality", type=int, default=5,
                        help="MJPEG quality, 1 best .. 31 smallest (default 5)")
    parser.add_argument("--open", action="store_true",
                        help="open the page in the default browser")
    parser.add_argument("--list", action="store_true",
                        help="print the cameras on the bridge and exit")
    parser.add_argument("--verbose", action="store_true",
                        help="log requests and ffmpeg errors")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    global VIEWER
    args = parse_args(argv)

    base = (args.rtsp_base or os.environ.get("WYZE_RTSP_BASE")
            or plugin_rtsp_base() or DEFAULT_RTSP).rstrip("/")
    go2rtc = (args.go2rtc or os.environ.get("WYZE_GO2RTC")
              or DEFAULT_GO2RTC).rstrip("/")
    args.rtsp_base = base
    args.go2rtc = go2rtc

    if args.list:
        cameras = list_cameras(go2rtc)
        if cameras is None:
            print(f"The bridge's go2rtc is not answering at {go2rtc}.")
            print("Start it with: ./wyze_bridge.sh start")
            return 1
        if not cameras:
            print("The bridge is running but has no camera streams yet.")
            print("It may still be waking the camera; try again in a moment.")
            return 1
        for camera in cameras:
            print(f"{camera['slug']:<24} {camera['name']:<24} "
                  f"{'streaming' if camera['online'] else 'idle'}")
        return 0

    if not shutil.which("ffmpeg"):
        print("ffmpeg is needed to turn the bridge stream into video.", file=sys.stderr)
        print("Install it with: sudo apt-get install -y ffmpeg", file=sys.stderr)
        return 1

    VIEWER = Viewer(args)

    if not VIEWER.camera:
        cameras = list_cameras(go2rtc)
        if cameras:
            VIEWER.camera = cameras[0]["slug"]

    parsed = urllib.parse.urlsplit(base)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8554
    if not port_open(host, port):
        print(f"Note: the bridge's RTSP port {host}:{port} is not open yet.",
              file=sys.stderr)
        print("      Start it with ./wyze_bridge.sh start.", file=sys.stderr)

    try:
        server = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as exc:
        print(f"Could not listen on {args.host}:{args.port}: {exc}", file=sys.stderr)
        return 1
    server.daemon_threads = True

    url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}/"
    print(f"Wyze live viewer  {url}")
    if VIEWER.camera:
        print(f"camera: {VIEWER.camera}  ·  {VIEWER.width or 'native'}px  ·  "
              f"{VIEWER.fps} fps")
    else:
        print("No camera streams on the bridge yet; the page will say so.")
    print("Ctrl+C stops it.")

    def stop(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    if args.open:
        threading.Timer(0.9, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        server.server_close()
        VIEWER.stop_all()
    return 0


if __name__ == "__main__":
    sys.exit(main())
