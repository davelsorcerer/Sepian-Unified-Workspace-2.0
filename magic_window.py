#!/usr/bin/env python3
"""
magic_window.py - a "magic window": a Wyze camera behind a painted window,
with the local time, temperature and precipitation on the glass.

One file, the Python standard library and ffmpeg. Cameras come from the
local Wyze bridge (go2rtc), so no Wyze account, API key or password is
needed here; the bridge already holds the camera session.

    magic-window                        # first Wyze camera, colonial window
    magic-window --style gothic         # a different window
    magic-window --styles               # every window style
    magic-window --list                 # cameras on the bridge
    magic-window --camera garage_cam --style farmhouse --open

Window styles: colonial, gothic, victorian, modern, farmhouse, barn.
In the page W cycles the window style, P cycles the pane grid, T turns the
picture a quarter turn, L switches the camera's light, F is fullscreen, R
reconnects, and left/right switch cameras. The weather comes from wttr.in
(no key) for this machine's location, refreshed every ten minutes; the
clock is the browser's local time.

Motion is watched on a small copy of the stream and shown as a badge. The
light uses the Wyze sign-in already saved by the Sepian Wyze page; Wyze does
not report the light back, so the button shows what it last sent.

While the window runs the camera is held awake: the stream is pulled from
launch rather than only while a page is open, and if the picture stays gone
for a while the bridge is asked to redial the camera. Pass --no-keep-awake
to let the camera idle instead.

Options:
  --style NAME      window style to start with (default: colonial)
  --styles          list the window styles and exit
  --list            list the cameras on the bridge and exit
  --camera SLUG     camera to show first (default: first on the bridge)
  --source URL      use this stream instead (repeatable: --source name=url)
  --title TEXT      a fixed title instead of the camera name
  --panes RxC       pane grid to start with (default: the style's own)
  --rotate DEG      turn the picture right: 0, 90, 180 or 270
  --no-motion       do not watch the stream for movement
  --motion-sensitivity PCT  share of the picture that must change (default 2)
  --wyze-token FILE the Wyze sign-in used for the camera light
                    (default ~/sepian_server_mount/wyze_token.json)
  --bridge URL      bridge WebUI API (default http://127.0.0.1:5080)
  --no-light        do not offer the camera light
  --no-keep-awake   let the camera go idle when nothing is watching
  --where PLACE     weather location (default: guessed from the network)
  --units {c,f}     temperature and precipitation units (default: c)
  --no-weather      do not fetch the weather
  --port N          port to serve on (default 8772)
  --host ADDR       bind address (default 127.0.0.1; 0.0.0.0 exposes it)
  --rtsp-base URL   bridge RTSP base (default rtsp://127.0.0.1:8554)
  --go2rtc URL      bridge go2rtc API (default http://127.0.0.1:1984)
  --width PX        downscale wider frames to this width (0 = native)
  --fps N           frames per second sent to the browser (default 15)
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

DEFAULT_RTSP = "rtsp://127.0.0.1:8554"
DEFAULT_GO2RTC = "http://127.0.0.1:1984"
DEFAULT_BRIDGE = "http://127.0.0.1:5080"
DEFAULT_TOKEN = "~/sepian_server_mount/wyze_token.json"
BOUNDARY = "magicwindow"
VERSION = "1.2"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")

# The Wyze cloud, as the Sepian Wyze page already signs in to it. The camera
# spotlight and floodlight share this property: 1 turns it on, 2 turns it off.
WYZE_API = "https://api.wyzecam.com"
WYZE_SC = "a626948714654991afd3c0dbd7cdb901"
WYZE_SV_REFRESH = "d91914dd28b7492ab9dd17f7707d35a3"
WYZE_SV_SET = "44b6d5640c4d4978baba65c8ab9a6d6e"
WYZE_APP_VER = "com.hualai___2.19.14"
WYZE_LIGHT_PID = "P1056"

# Each style paints the frame differently and starts with its own panes.
# "tall" is the same style on a screen held upright.
STYLES = {
    "colonial": {
        "label": "Colonial",
        "blurb": "cream painted wood, four deep panes",
        "panes": (2, 2),
        "tall": (2, 3),
    },
    "gothic": {
        "label": "Gothic",
        "blurb": "dark walnut, an arched head, three tall lights",
        "panes": (1, 3),
        "tall": (1, 3),
    },
    "victorian": {
        "label": "Victorian",
        "blurb": "bottle green and brass, six panes",
        "panes": (3, 2),
        "tall": (2, 3),
    },
    "modern": {
        "label": "Modern",
        "blurb": "slim charcoal steel, a wide four-pane ribbon",
        "panes": (4, 1),
        "tall": (2, 2),
    },
    "farmhouse": {
        "label": "Farmhouse",
        "blurb": "whitewashed timber, two low panes",
        "panes": (2, 1),
        "tall": (1, 2),
    },
    "barn": {
        "label": "Barn",
        "blurb": "weathered red board and iron, four panes",
        "panes": (2, 2),
        "tall": (2, 2),
    },
}
DEFAULT_STYLE = "colonial"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def camera_slug(name: str) -> str:
    """A safe stream id: 'Garage Cam' -> 'garage_cam'."""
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


def port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def mask_url(url: str) -> str:
    """The address without any user:password, for the log and the page."""
    match = re.match(r"^(?P<scheme>[A-Za-z0-9+.-]+)://(?:[^@/]*@)?(?P<rest>.+)$", url)
    if not match:
        return url
    return f"{match.group('scheme')}://{match.group('rest')}"


def parse_panes(text: str):
    match = re.fullmatch(r"\s*(\d+)\s*[x×]\s*(\d+)\s*", text or "")
    if not match:
        return None
    cols, rows = int(match.group(1)), int(match.group(2))
    if not (1 <= cols <= 6 and 1 <= rows <= 6):
        return None
    return cols, rows


def layout_payload(grid) -> list[int]:
    return [int(grid[0]), int(grid[1])]


# ---------------------------------------------------------------------------
# Weather (wttr.in, no key, cached)
# ---------------------------------------------------------------------------

class Weather:
    """The local conditions, refreshed in the background every ten minutes.

    Nothing here may hold up the page: a failed fetch leaves the last good
    reading in place, and before the first success the widget simply stays
    hidden.
    """

    def __init__(self, where: str = "", units: str = "c",
                 enabled: bool = True, verbose: bool = False) -> None:
        self.where = where.strip()
        self.units = "f" if units == "f" else "c"
        self.enabled = enabled
        self.verbose = verbose
        self.lock = threading.Lock()
        self.snapshot = {"ok": False, "error": "" if enabled else "weather is off"}
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True,
                                       name="weather")

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        if self.enabled:
            self.thread.start()

    def stop(self) -> None:
        self.stopped.set()

    def as_dict(self) -> dict:
        with self.lock:
            return dict(self.snapshot)

    def run(self) -> None:
        delay = 0.0
        while not self.stopped.wait(delay):
            ok = self.refresh()
            delay = 600.0 if ok else 90.0

    # -- the fetch ------------------------------------------------------
    def refresh(self) -> bool:
        location = urllib.parse.quote(self.where) if self.where else ""
        url = "https://wttr.in/" + location + "?format=j1"
        request = urllib.request.Request(
            url, headers={
                "User-Agent": "magic-window/1.0 (local window view)",
                "Accept": "application/json",
            })
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
            snapshot = self.parse(payload)
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            if self.verbose:
                sys.stderr.write("weather: %s\n" % message)
            with self.lock:
                # Keep showing the last good reading; only record the fault.
                self.snapshot = dict(self.snapshot, error=message)
            return False
        with self.lock:
            self.snapshot = snapshot
        return True

    def parse(self, payload: dict) -> dict:
        current = ((payload.get("current_condition") or [{}])[0]) or {}

        def named(container, key):
            items = container.get(key) or [{}]
            first = items[0] if items else {}
            return ((first.get("value") if isinstance(first, dict) else "") or "").strip()

        def number(value, default=0.0):
            try:
                return float(value)
            except (TypeError, ValueError):
                return default

        imperial = self.units == "f"
        temp = number(current.get("temp_F" if imperial else "temp_C"))
        feels = number(current.get("FeelsLikeF" if imperial else "FeelsLikeC"))
        precip = number(current.get("precipInches" if imperial else "precipMM"))
        humidity = number(current.get("humidity"))

        area = ((payload.get("nearest_area") or [{}])[0]) or {}
        place = named(area, "areaName") or self.where

        # wttr's hourly blocks are three hours apart: use the one we are in.
        chance = 0.0
        days = payload.get("weather") or []
        hourly = (days[0].get("hourly") if days else None) or []
        if hourly:
            index = min(len(hourly) - 1, max(0, time.localtime().tm_hour // 3))
            chance = number((hourly[index] or {}).get("chanceofrain"))

        return {
            "ok": True,
            "place": place,
            "temp": round(temp) if temp else 0,
            "feels": round(feels) if feels else 0,
            "unit": "F" if imperial else "C",
            "desc": named(current, "weatherDesc") or "Weather",
            "precip": round(precip, 2),
            "precip_unit": "in" if imperial else "mm",
            "chance": round(chance),
            "humidity": round(humidity),
            "observed": current.get("observation_time", ""),
            "updated": time.time(),
            "error": "",
        }


# ---------------------------------------------------------------------------
# Motion detection
# ---------------------------------------------------------------------------

class MotionDetector:
    """Watches a small grey copy of the stream for movement.

    The camera is decoded a second time at 96x54, five times a second, so the
    cost stays tiny next to the full-size stream. A frame counts as motion
    when enough pixels differ from the one before it; the badge then stays
    lit for a few seconds so a quick passer-by is still visible.
    """

    WIDTH, HEIGHT, FPS = 96, 54, 5
    HOLD = 4.0

    def __init__(self, owner: "Viewer", source: str, url: str,
                 sensitivity: float, verbose: bool = False) -> None:
        self.owner = owner
        self.source = source
        self.url = url
        self.threshold = max(0.001, min(0.5, sensitivity / 100.0))
        self.verbose = verbose
        self.lock = threading.Lock()
        self.closed = False
        self.active = False
        self.last = 0.0
        self.count = 0
        self.level = 0.0
        self.frames = 0
        self.error = ""
        self.thread = threading.Thread(target=self.run, daemon=True,
                                       name=f"motion-{source}")
        self.thread.start()

    def close(self) -> None:
        self.closed = True

    def as_dict(self) -> dict:
        with self.lock:
            return {
                "ok": True, "src": self.source, "active": self.active,
                "last": self.last, "count": self.count,
                "level": round(self.level, 1), "frames": self.frames,
                "sensitivity": round(self.threshold * 100, 1),
                "error": self.error,
            }

    def run(self) -> None:
        backoff = 0.5
        while not self.closed:
            seen = self.session()
            if self.closed:
                return
            time.sleep(backoff)
            backoff = 0.5 if seen else min(backoff * 1.8, 8.0)

    def command(self) -> list[str]:
        command = [shutil.which("ffmpeg") or "ffmpeg",
                   "-hide_banner", "-loglevel", "error", "-nostdin"]
        if self.url.startswith("rtsp://"):
            command += ["-rtsp_transport", "tcp"]
        command += [
            "-i", self.url, "-an",
            "-vf", f"scale={self.WIDTH}:{self.HEIGHT}",
            "-pix_fmt", "gray", "-r", str(self.FPS),
            "-f", "rawvideo", "pipe:1",
        ]
        return command

    def session(self) -> bool:
        size = self.WIDTH * self.HEIGHT
        if self.verbose:
            sys.stderr.write("motion ffmpeg %s\n" % " ".join(self.command()))
        try:
            producer = subprocess.Popen(
                self.command(), stdout=subprocess.PIPE, bufsize=0,
                stderr=None if self.verbose else subprocess.DEVNULL)
        except OSError as exc:
            with self.lock:
                self.error = str(exc)
            return False
        previous = b""
        buffer = b""
        produced = False
        last_frame = time.time()
        try:
            while not self.closed:
                ready, _, _ = select.select([producer.stdout], [], [], 0.5)
                if not ready:
                    if producer.poll() is not None:
                        break
                    if time.time() - last_frame > 12.0:
                        with self.lock:
                            self.error = "the detector stopped seeing frames"
                        break
                    continue
                chunk = producer.stdout.read(size)
                if not chunk:
                    break
                last_frame = time.time()
                buffer += chunk
                while len(buffer) >= size:
                    frame, buffer = buffer[:size], buffer[size:]
                    if previous:
                        self.compare(previous, frame)
                    previous = frame
                    produced = True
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
        return produced

    def compare(self, previous: bytes, frame: bytes) -> None:
        changed = 0
        for before, after in zip(previous, frame):
            if abs(before - after) > 16:
                changed += 1
        ratio = changed / float(len(frame) or 1)
        now = time.time()
        with self.lock:
            self.frames += 1
            self.level = self.level * 0.7 + ratio * 100.0 * 0.3
            self.error = ""
            if ratio >= self.threshold:
                self.last = now
                if not self.active:
                    self.active = True
                    self.count += 1
            elif self.active and now - self.last > self.HOLD:
                self.active = False


# ---------------------------------------------------------------------------
# The camera light (Wyze cloud, through the saved Sepian sign-in)
# ---------------------------------------------------------------------------

class CameraLight:
    """The camera's spotlight, switched through the Wyze cloud.

    Wyze gives no readback for it, so "on" means Wyze accepted the last
    command rather than a state the camera reported. Tokens rotate on every
    refresh and are written straight back to the sign-in file, mode 0600; no
    token, password or API key is ever logged.
    """

    def __init__(self, token_path: str, bridge: str, camera: str,
                 enabled: bool = True, verbose: bool = False) -> None:
        self.token_path = os.path.expanduser(token_path)
        self.bridge = (bridge or DEFAULT_BRIDGE).rstrip("/")
        self.camera = camera
        self.enabled = enabled
        self.verbose = verbose
        # Re-entrant: a result is built while the lock is held.
        self.lock = threading.RLock()
        self.on = None
        self.error = ""
        self.at = 0.0
        self.device_cache: tuple[float, tuple[str, str] | None] = (0.0, None)

    # -- what the page sees ---------------------------------------------
    def available(self) -> bool:
        return bool(self.enabled and os.path.exists(self.token_path))

    def as_dict(self) -> dict:
        with self.lock:
            return {
                "ok": self.available(),
                "available": self.available(),
                "name": pretty_name(self.camera),
                "on": self.on,
                "at": self.at,
                "error": self.error,
            }

    # -- the Wyze calls -------------------------------------------------
    def device(self):
        """(mac, model) for this camera, from the bridge's own camera list."""
        cached_at, cached = self.device_cache
        if cached and time.time() - cached_at < 300:
            return cached
        try:
            url = self.bridge + "/api/cameras"
            with urllib.request.urlopen(url, timeout=6) as response:
                cameras = json.load(response)
        except Exception:
            return cached
        for item in cameras if isinstance(cameras, list) else []:
            if str(item.get("name")) == self.camera and item.get("mac"):
                found = (str(item["mac"]), str(item.get("model") or ""))
                self.device_cache = (time.time(), found)
                return found
        self.device_cache = (time.time(), None)
        return None

    def load(self) -> dict:
        with open(self.token_path) as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}

    def save(self, data: dict) -> None:
        tmp = self.token_path + ".tmp"
        with open(tmp, "w") as handle:
            json.dump(data, handle, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.token_path)

    def envelope(self, token: str, extra: dict) -> dict:
        body = {
            "access_token": token or "",
            "app_name": "com.hualai",
            "app_ver": WYZE_APP_VER,
            "app_version": "2.19.14",
            "phone_id": "8f1b8a2f-2b3a-4a4a-9a9a-3a2b1c4d5e6f",
            "phone_system_type": "2",
            "sc": WYZE_SC,
            "ts": int(time.time() * 1000),
        }
        body.update(extra)
        return body

    def post(self, path: str, body: dict) -> dict:
        request = urllib.request.Request(
            WYZE_API + path, data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     "Connection": "keep-alive"})
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)

    def refresh(self, data: dict) -> dict:
        answer = self.post("/app/user/refresh_token", self.envelope(
            data.get("token", ""), {
                "refresh_token": data.get("refresh_token", ""),
                "sv": WYZE_SV_REFRESH,
            }))
        payload = answer.get("data") or {}
        token = payload.get("access_token") or ""
        # Wyze sends "1" as a string, not a number.
        if not token or str(answer.get("code")) != "1":
            raise RuntimeError("the Wyze sign-in has expired; sign in again on the Sepian Wyze page")
        data = dict(data, token=token,
                    refresh_token=payload.get("refresh_token") or data.get("refresh_token", ""),
                    saved_at=time.time())
        self.save(data)
        return data

    def switches(self, token: str, mac: str, model: str, on: bool) -> dict:
        return self.post("/app/v2/device/set_property", self.envelope(token, {
            "device_mac": mac, "device_model": model,
            "pid": WYZE_LIGHT_PID, "pvalue": "1" if on else "2",
            "sv": WYZE_SV_SET,
        }))

    def set(self, on: bool) -> dict:
        if not self.available():
            return self.fail("No Wyze sign-in found at %s" % self.token_path)
        device = self.device()
        if not device:
            return self.fail("The bridge does not list this camera")
        mac, model = device
        try:
            data = self.load()
            answer = self.switches(data.get("token", ""), mac, model, on)
            if str(answer.get("code")) != "1":
                # The access token usually just went stale; refresh once.
                data = self.refresh(data)
                answer = self.switches(data["token"], mac, model, on)
        except Exception as exc:
            return self.fail(str(exc) or exc.__class__.__name__)
        if str(answer.get("code")) != "1":
            return self.fail("Wyze refused it (%s)" % answer.get("code"))
        with self.lock:
            self.on = bool(on)
            self.error = ""
            self.at = time.time()
            return dict(self.as_dict())

    def fail(self, message: str) -> dict:
        if self.verbose:
            sys.stderr.write("light: %s\n" % message)
        with self.lock:
            self.error = message
            self.at = time.time()
            return dict(self.as_dict())


# ---------------------------------------------------------------------------
# Keeping the camera awake
# ---------------------------------------------------------------------------

class KeepAwake:
    """Hold the camera's stream open for as long as the window runs.

    The bridge only dials a camera while something is pulling its stream, and
    an idle WebRTC session is dropped, so this starts the relay from launch
    rather than waiting for a page. If the picture stays gone for IDLE
    seconds it asks the bridge to redial the camera - the same call the
    bridge's own Restart button makes - at most once every COOLDOWN.
    """

    IDLE = 45.0
    COOLDOWN = 180.0

    def __init__(self, owner: "Viewer", verbose: bool = False) -> None:
        self.owner = owner
        self.verbose = verbose
        self.lock = threading.Lock()
        self.since = time.time()
        self.gains = {source: self.since for source in owner.sources}
        self.restarts = {source: 0 for source in owner.sources}
        self.poked = {source: 0.0 for source in owner.sources}
        self.error = ""
        self.closed = False
        threading.Thread(target=self.run, daemon=True,
                         name="keep-awake").start()

    def as_dict(self) -> dict:
        now = time.time()
        with self.lock:
            age = min((now - at for at in self.gains.values()), default=0.0)
            return {
                "on": True,
                "since": self.since,
                "lastFrame": max(0.0, age),
                "restarts": sum(self.restarts.values()),
                "error": self.error,
            }

    def close(self) -> None:
        self.closed = True

    def run(self) -> None:
        counts = {source: self.owner.frame_count(source)
                  for source in self.owner.sources}
        while not self.closed:
            for source in list(self.owner.sources):
                if self.closed:
                    return
                # A window launched with --no-open has no page pulling yet;
                # start the relay here so the camera is never left idle.
                self.owner.relay_for(source)
                count = self.owner.frame_count(source)
                now = time.time()
                with self.lock:
                    if count != counts.get(source):
                        counts[source] = count
                        self.gains[source] = now
                        self.error = ""
                        continue
                    if now - self.gains.get(source, now) < self.IDLE:
                        continue
                    if now - self.poked.get(source, 0.0) < self.COOLDOWN:
                        continue
                    self.poked[source] = now
                if self.poke(source):
                    with self.lock:
                        self.restarts[source] += 1
                        self.gains[source] = time.time()
            time.sleep(5.0)

    def poke(self, source: str) -> bool:
        """Ask the bridge to redial this camera; True when it accepted."""
        url = self.owner.url_for(source)
        stream = f"{self.owner.rtsp_base}/{source}"
        if not url or url.rstrip("/") != stream:
            return False
        target = f"{self.owner.bridge}/api/cameras/{source}/restart"
        request = urllib.request.Request(target, data=b"", method="POST")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                response.read(1)
        except Exception as exc:
            message = "could not wake %s: %s" % (pretty_name(source), exc)
            with self.lock:
                self.error = message
            if self.verbose:
                sys.stderr.write("keep-awake: %s\n" % message)
            return False
        print("The camera went quiet; asked the bridge to wake %s."
              % pretty_name(source), flush=True)
        return True


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

class Viewer:
    """Settings shared by every request, plus the live frame counters."""

    def __init__(self, args: argparse.Namespace, sources: dict[str, str],
                 style: str, panes, title: str, custom_title: bool,
                 weather: Weather) -> None:
        self.sources = sources
        self.style = style
        self.panes = panes
        self.title = title
        self.custom_title = custom_title
        self.weather = weather
        self.width = max(0, int(args.width))
        self.fps = max(1, min(30, int(args.fps)))
        self.quality = max(1, min(31, int(args.quality)))
        self.rotate = int(args.rotate) % 360
        self.rotate_lock = threading.Lock()
        self.verbose = bool(args.verbose)
        self.frames = defaultdict(int)
        self.lock = threading.Lock()
        self.relays: dict[str, Relay] = {}
        self.relay_lock = threading.Lock()
        self.motion_enabled = not bool(getattr(args, "no_motion", False))
        self.motion_sensitivity = float(getattr(args, "motion_sensitivity", 2.0))
        self.motion: dict[str, MotionDetector] = {}
        self.motion_lock = threading.Lock()
        self.bridge = (getattr(args, "bridge", DEFAULT_BRIDGE)
                       or DEFAULT_BRIDGE).rstrip("/")
        self.rtsp_base = (getattr(args, "rtsp_base", "")
                          or DEFAULT_RTSP).rstrip("/")
        self.keeper = None
        if not bool(getattr(args, "no_keep_awake", False)):
            self.keeper = KeepAwake(self, bool(getattr(args, "verbose", False)))
        self.light = CameraLight(
            getattr(args, "wyze_token", DEFAULT_TOKEN),
            getattr(args, "bridge", DEFAULT_BRIDGE),
            next(iter(sources)) if sources else "",
            enabled=not bool(getattr(args, "no_light", False)),
            verbose=bool(args.verbose))

    def url_for(self, source: str) -> str:
        return self.sources.get(source, "")

    def ffmpeg_command(self, url: str) -> list[str]:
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
            # The escaped comma keeps ffmpeg's filter parser out of min().
            filters.append(f"scale=min({self.width}\\,iw):-2")
        if filters:
            command += ["-vf", ",".join(filters)]
        command += [
            "-pix_fmt", "yuvj420p",
            "-f", "mjpeg", "-q:v", str(self.quality),
            "-r", str(self.fps), "pipe:1",
        ]
        return command

    def set_rotation(self, degrees: int) -> bool:
        """Turn the picture; every open stream restarts on the new filter."""
        try:
            wanted = int(degrees) % 360
        except (TypeError, ValueError):
            return False
        if wanted not in (0, 90, 180, 270):
            return False
        with self.rotate_lock:
            if wanted == self.rotate:
                return True
            self.rotate = wanted
        self.stop_all()
        with self.lock:
            self.frames.clear()
        return True

    def motion_for(self, source: str):
        if not self.motion_enabled or not self.url_for(source):
            return None
        with self.motion_lock:
            detector = self.motion.get(source)
            if detector is None:
                detector = MotionDetector(self, source, self.url_for(source),
                                          self.motion_sensitivity, self.verbose)
                self.motion[source] = detector
            return detector

    def count_frame(self, source: str) -> None:
        with self.lock:
            self.frames[source] += 1

    def frame_count(self, source: str) -> int:
        with self.lock:
            return self.frames.get(source, 0)

    def awake_payload(self) -> dict:
        if self.keeper is None:
            return {"on": False, "since": 0.0, "lastFrame": 0.0,
                    "restarts": 0, "error": ""}
        return self.keeper.as_dict()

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
        with self.motion_lock:
            detectors = list(self.motion.values())
            self.motion.clear()
        for detector in detectors:
            detector.close()


class Relay:
    """One connection to one camera, shared by every viewer page."""

    def __init__(self, owner: "Viewer", source: str, url: str) -> None:
        self.owner = owner
        self.source = source
        self.url = url
        self.condition = threading.Condition()
        self.frame = b""
        self.seq = 0
        self.error = ""
        self.closed = False
        threading.Thread(target=self.run, daemon=True,
                         name=f"relay-{source}").start()

    # -- the page side --------------------------------------------------
    def wait_for_frame(self, timeout: float) -> bool:
        with self.condition:
            self.condition.wait_for(lambda: bool(self.frame), timeout)
            return bool(self.frame)

    def wait_next(self, seen: int, timeout: float):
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
    def run(self) -> None:
        backoff = 0.4
        while not self.closed:
            produced = self.session()
            if self.closed:
                return
            if produced:
                backoff = 0.4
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
                    # session; reconnect rather than show a frozen picture.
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
                self.error = "the bridge is not sending frames"
        return produced


VIEWER: Viewer | None = None


class Handler(BaseHTTPRequestHandler):
    server_version = f"MagicWindow/{VERSION}"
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
        if path == "/api/weather":
            return self.send_json(VIEWER.weather.as_dict())
        if path == "/api/rotate":
            return self.send_json(self.rotate_payload(query))
        if path == "/api/motion":
            return self.send_json(self.motion_payload(query))
        if path == "/api/light":
            return self.send_json(self.light_payload(query))
        if path == "/api/health":
            return self.send_json({
                "ok": True, "version": VERSION,
                "style": VIEWER.style,
                "rotate": VIEWER.rotate,
                "motion": VIEWER.motion_enabled,
                "light": VIEWER.light.available(),
                "keepAwake": VIEWER.awake_payload(),
                "sources": sorted(VIEWER.sources),
                "weather": VIEWER.weather.as_dict().get("ok", False),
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
            "customTitle": VIEWER.custom_title,
            "style": VIEWER.style,
            "panes": "%dx%d" % VIEWER.panes,
            "styles": [
                {
                    "slug": slug,
                    "label": item["label"],
                    "blurb": item["blurb"],
                    "panes": layout_payload(item["panes"]),
                    "tall": layout_payload(item["tall"]),
                }
                for slug, item in STYLES.items()
            ],
            "sources": sources,
            "selected": sources[0]["slug"] if sources else "",
            "rotate": VIEWER.rotate,
            "motion": VIEWER.motion_enabled,
            "light": VIEWER.light.as_dict(),
            "weather": VIEWER.weather.as_dict(),
            "error": "" if sources else (
                "No camera stream yet. Start the bridge, or launch with "
                "--source rtsp://<camera-ip>/live"
            ),
        }

    def rotate_payload(self, query):
        wanted = (query.get("deg") or [""])[0].strip()
        if wanted:
            try:
                degrees = int(wanted)
            except ValueError:
                degrees = None
            if degrees is None or not VIEWER.set_rotation(degrees):
                return {"ok": False, "rotate": VIEWER.rotate,
                        "error": "deg must be 0, 90, 180 or 270"}
        return {"ok": True, "rotate": VIEWER.rotate}

    def motion_payload(self, query):
        source = (query.get("src") or [""])[0].strip()
        if not SLUG_RE.match(source):
            return {"ok": False, "error": "bad source name"}
        detector = VIEWER.motion_for(source)
        if detector is None:
            return {"ok": False, "enabled": False, "src": source,
                    "active": False, "last": 0, "count": 0}
        return detector.as_dict()

    def light_payload(self, query):
        wanted = (query.get("on") or [""])[0].strip().lower()
        if wanted in ("1", "0", "on", "off", "true", "false"):
            return VIEWER.light.set(wanted in ("1", "on", "true"))
        return VIEWER.light.as_dict()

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
                                       "?src=garage_cam")
        if not VIEWER.url_for(source):
            return self.send_text(404, "No such source")
        if not shutil.which("ffmpeg"):
            return self.send_text(500, "ffmpeg is not installed. Add it with: "
                                       "sudo apt-get install -y ffmpeg")

        relay = VIEWER.relay_for(source)
        # Every page reads the one relay, so a reconnecting tab never opens
        # a second capture of the same camera.
        if not relay.wait_for_frame(12.0):
            return self.send_text(503, "The camera has not sent a frame yet; "
                                       "this page keeps trying.")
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
<meta name="theme-color" content="#08090a">
<title>Magic Window</title>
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
/* ---- the room the window is set into ------------------------------- */
.wall{position:fixed;inset:0;z-index:0;
  background:radial-gradient(78% 62% at 50% 26%,var(--wall-a) 0%,var(--wall-b) 54%,var(--wall-c) 100%);}
.wall::after{content:"";position:absolute;inset:0;opacity:.4;
  background-image:repeating-linear-gradient(0deg,rgba(255,255,255,.02) 0 1px,transparent 1px 4px);}
.spill{position:absolute;left:6%;right:6%;bottom:-6%;height:34vh;filter:blur(12px);
  background:radial-gradient(55% 90% at 50% 0,rgba(255,196,128,.12),transparent 72%);}
/* ---- the window ---------------------------------------------------- */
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
#feed{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block;
  background:#030405;user-select:none;-webkit-user-drag:none}
.vignette{position:absolute;inset:0;pointer-events:none;
  background:radial-gradient(120% 90% at 50% 50%,transparent 52%,rgba(0,0,0,.4) 100%)}
/* muntin bars */
.muntins{position:absolute;inset:0;pointer-events:none;z-index:2}
.muntin{position:absolute;box-shadow:0 0 16px rgba(0,0,0,.6);border-radius:1px}
.muntin.v{top:0;bottom:0;width:var(--bar);transform:translateX(-50%);
  background:linear-gradient(90deg,var(--bar-hi),var(--bar-mid) 46%,var(--bar-lo) 80%,var(--bar-hi));}
.muntin.h{left:0;right:0;height:var(--bar);transform:translateY(-50%);
  background:linear-gradient(180deg,var(--bar-hi),var(--bar-mid) 46%,var(--bar-lo) 80%,var(--bar-hi));}
/* glass: a soft daylight sheen over the panes and the bars */
.glass{position:absolute;inset:0;pointer-events:none;mix-blend-mode:screen;z-index:3;
  background:
    linear-gradient(114deg,
      rgba(255,255,255,.09) 0%, rgba(255,255,255,.03) 18%,
      rgba(255,255,255,0) 42%, rgba(160,190,255,.04) 66%,
      rgba(255,255,255,.07) 88%, rgba(255,255,255,.02) 100%),
    radial-gradient(75% 55% at 16% 4%, rgba(255,255,255,.10), transparent 62%);}
.glass::after{content:"";position:absolute;inset:0;background:var(--glass)}
/* the sill */
.sill{position:absolute;left:calc(var(--frame) * -1 - 2.6vmin);right:calc(var(--frame) * -1 - 2.6vmin);
  bottom:calc(var(--frame) * -1 - 3.4vmin);height:3.4vmin;border-radius:3px;z-index:3;
  background:linear-gradient(180deg,var(--sill-hi) 0%,var(--sill-mid) 42%,var(--sill-lo) 100%);
  box-shadow:0 22px 38px rgba(0,0,0,.6),inset 0 1px 0 rgba(255,255,255,.55),inset 0 -1px 0 rgba(0,0,0,.35);}
/* ---- the painted styles -------------------------------------------- */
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
/* ---- HUD ----------------------------------------------------------- */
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
/* ---- time, temperature, precipitation ------------------------------ */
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
/* ---- the message card ---------------------------------------------- */
.message{position:fixed;inset:0;z-index:9;display:grid;place-items:center;padding:6vmin;
  background:radial-gradient(60% 60% at 50% 45%,rgba(8,7,5,.5),rgba(0,0,0,.84))}
.message[hidden]{display:none}
.card{max-width:440px;text-align:center;padding:26px 26px 22px;border-radius:18px;
  background:var(--panel);border:1px solid var(--line);
  box-shadow:0 24px 60px rgba(0,0,0,.55);backdrop-filter:blur(8px)}
.card .mark{width:52px;height:52px;margin:0 auto 14px}
.card .mark svg{width:100%;height:100%}
.card h2{margin:0 0 8px;font-size:17px;font-weight:600;letter-spacing:.01em}
.card p{margin:0;color:var(--dim);font-size:14px;line-height:1.55}
.card code{font-size:12.5px;color:#e2d9c8;background:rgba(255,255,255,.06);
  border:1px solid var(--line);border-radius:6px;padding:2px 6px}
/* ---- portrait and small screens ------------------------------------ */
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
}
@media (max-width: 760px){
  .hint{display:none}
  .stats{display:none}
  select{max-width:118px}
}
</style>
</head>
<body data-style="colonial">
<div class="wall"><div class="spill"></div></div>

<div class="window">
  <div class="frame">
    <div class="opening">
      <img id="feed" alt="Live camera view">
      <div class="muntins" id="muntins"></div>
      <div class="glass"></div>
      <div class="vignette"></div>
    </div>
    <div class="sill"></div>
  </div>
</div>

<div class="bar top">
  <div class="ident">
    <span class="badge waiting" id="badge"><span class="dot"></span><span id="badgeText">Connecting</span></span>
    <h1 id="title">Magic Window</h1>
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
    <button class="icon" id="lightBtn" title="Camera light (L)" aria-label="Camera light" hidden>
      <svg viewBox="0 0 24 24"><path d="M9.5 18h5M10.5 21h3"/><path d="M12 3a6 6 0 0 0-3.6 10.8c.5.4.9 1 1.06 1.6l.24 1.6h4.6l.24-1.6c.16-.6.56-1.2 1.06-1.6A6 6 0 0 0 12 3z"/></svg>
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
      <span id="stats">waiting for frames</span>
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
    <kbd>L</kbd> light <span class="sep">·</span>
    <kbd>R</kbd> reconnect
  </div>
</div>

<div class="message" id="message" hidden>
  <div class="card">
    <div class="mark">
      <svg viewBox="0 0 24 24" fill="none" stroke="#a8a294" stroke-width="1.2">
        <path d="M4 20V8.5L12 3l8 5.5V20z"/>
        <path d="M12 3v17M4 12h16"/>
      </svg>
    </div>
    <h2 id="msgTitle">Waiting for the camera</h2>
    <p id="msgBody">The stream is not answering yet.</p>
  </div>
</div>

<script>
(() => {
  const $ = (id) => document.getElementById(id);
  const FEED = $('feed');
  const TITLE = $('title');
  const BADGE = $('badge');
  const BADGE_TEXT = $('badgeText');
  const TIME = $('time');
  const DATE = $('date');
  const STATS = $('stats');
  const PULSE = $('pulse');
  const MESSAGE = $('message');
  const MSG_TITLE = $('msgTitle');
  const MSG_BODY = $('msgBody');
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
  const LIGHT_BTN = $('lightBtn');
  const MOTION_BADGE = $('motionBadge');
  const MOTION_TEXT = $('motionText');

  const LAYOUTS = [[2, 2], [1, 3], [2, 1], [3, 2], [3, 3], [4, 1], [2, 3], [1, 2], [1, 1]];
  let layout = 0;
  let style = 'colonial';
  let styleList = [];
  let cameras = [];
  let customTitle = false;
  let manualPanes = false;
  let source = '';
  let frames = -1;
  let lastChange = Date.now();
  let rate = 0;
  let retryAt = 0;
  let retries = 0;
  let lastAttach = 0;
  let where = '';
  let lastError = '';
  let wxAt = 0;
  let shownMessage = '';
  let rotate = 0;
  let lightState = null;
  let motionTimer;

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
      save('magic.panes', String(layout));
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
      save('magic.style', def.slug);
      save('magic.panes', String(layout));
    }
  }

  function cycleStyle() {
    if (!styleList.length) return;
    const index = styleList.findIndex(s => s.slug === style);
    applyStyle(styleList[(index + 1) % styleList.length].slug, true);
  }

  function setState(kind, text) {
    BADGE.className = 'badge ' + kind;
    BADGE_TEXT.textContent = text;
  }

  function showMessage(title, body) {
    const key = title + body;
    MSG_TITLE.textContent = title;
    if (key !== shownMessage) {
      MSG_BODY.innerHTML = body;
      shownMessage = key;
    }
    MESSAGE.hidden = false;
  }
  function hideMessage() {
    MESSAGE.hidden = true;
    shownMessage = '';
  }

  function nameFor(slug) {
    const camera = cameras.find(c => c.slug === slug);
    return camera ? camera.name : slug;
  }
  function setTitle(text) {
    TITLE.textContent = text;
    document.title = text + ' · Magic Window';
  }

  function connect() {
    const url = '/stream.mjpeg?src=' + encodeURIComponent(source) +
      '&t=' + Date.now();
    FEED.src = url;
    lastAttach = Date.now();
    lastChange = Date.now();
    setState('waiting', retries ? 'Reconnecting' : 'Connecting');
  }

  // A multipart image goes quiet on sleep or after a long session and never
  // fires an error, while the badge keeps reading Live because it follows the
  // server's frame counter. Reattach on wake so the window is never left
  // holding a dead picture.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && source) connect();
  });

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
    if (FEED.complete && !FEED.naturalWidth && Date.now() - lastAttach > 5000) {
      // The element is holding nothing at all; start a fresh stream.
      connect();
      return;
    }
    try {
      const response = await fetch('/api/frames?src=' + encodeURIComponent(source),
        { cache: 'no-store' });
      const data = await response.json();
      if (data.ok && data.where) where = data.where;
      if (data.ok) lastError = data.error || '';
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
        const reason = lastError ? esc(lastError) : 'no frames are arriving';
        showMessage('Looking for the camera', where
          ? 'No answer from <code>' + esc(where) + '</code> — ' + reason +
            '. This window keeps trying.'
          : 'The stream is not answering yet.');
      }
      scheduleRetry();
    }

    const w = FEED.naturalWidth, h = FEED.naturalHeight;
    const bits = [age > 9000 ? 'no frames' : (Math.round(rate) + ' fps')];
    if (w && h) bits.push(w + '×' + h);
    if (rotate) bits.push(rotate + '°');
    bits.push(LAYOUTS[layout][0] + '×' + LAYOUTS[layout][1] + ' panes');
    STATS.textContent = bits.join('  ·  ');
    PULSE.classList.toggle('stale', age > 9000);
  }

  // ---- the weather ---------------------------------------------------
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
    try {
      const response = await fetch('/api/weather', { cache: 'no-store' });
      renderWeather(await response.json());
    } catch (e) { /* keep the last reading */ }
  }

  async function loadSources() {
    try {
      const response = await fetch('/api/sources', { cache: 'no-store' });
      const data = await response.json();
      styleList = data.styles || [];
      customTitle = !!data.customTitle;
      renderWeather(data.weather);
      if (!data.ok || !data.sources.length) {
        setState('waiting', 'No camera');
        showMessage('No camera on the bridge',
          'Start the Wyze bridge, then launch again:<br><code>./wyze_bridge.sh start</code>');
        return;
      }
      cameras = data.sources;
      source = data.selected;

      SOURCES.textContent = '';
      cameras.forEach(item => {
        const option = document.createElement('option');
        option.value = item.slug;
        option.textContent = item.name;
        SOURCES.appendChild(option);
      });
      SOURCES.value = source;
      PICKER.hidden = cameras.length < 2;

      STYLE_SELECT.textContent = '';
      styleList.forEach(item => {
        const option = document.createElement('option');
        option.value = item.slug;
        option.textContent = item.label + ' window';
        STYLE_SELECT.appendChild(option);
      });

      setTitle(customTitle ? data.title : nameFor(source));
      applyStyle(read('magic.style') || data.style || 'colonial', false);
      const savedPanes = read('magic.panes');
      if (savedPanes !== null && LAYOUTS[parseInt(savedPanes, 10)]) {
        setPanes(parseInt(savedPanes, 10), false);
      } else if (data.panesSet) {
        const grid = String(data.panes).split('x');
        setPanes(layoutIndex(parseInt(grid[0], 10), parseInt(grid[1], 10)), false);
      }
      rotate = typeof data.rotate === 'number' ? data.rotate : 0;
      paintRotate();
      renderLight(data.light);
      const savedRotate = Number(read('magic.rotate'));
      if (read('magic.rotate') !== null && [0, 90, 180, 270].includes(savedRotate)
          && savedRotate !== rotate) {
        if (!(await setRotate(savedRotate, false))) connect();
      } else {
        connect();
      }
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

  // ---- turning the picture and switching the light -------------------
  function paintRotate() {
    ROTATE_BTN.title = 'Picture turned ' + rotate + '° (T)';
    const icon = ROTATE_BTN.querySelector('svg');
    if (icon) icon.style.transform = 'rotate(' + rotate + 'deg)';
  }

  async function setRotate(degrees, persist) {
    try {
      const response = await fetch('/api/rotate?deg=' + encodeURIComponent(degrees),
        { cache: 'no-store' });
      const data = await response.json();
      if (!data.ok) return false;
      rotate = data.rotate;
      paintRotate();
      if (persist) save('magic.rotate', String(rotate));
      frames = -1; rate = 0; retries = 0; retryAt = 0;
      connect();
      return true;
    } catch (e) { return false; }
  }

  function cycleRotate() {
    setRotate((rotate + 90) % 360, true);
  }

  function renderLight(data) {
    lightState = data || null;
    if (!data || !data.available) { LIGHT_BTN.hidden = true; return; }
    LIGHT_BTN.hidden = false;
    const known = data.on === true || data.on === false;
    LIGHT_BTN.classList.toggle('on', data.on === true);
    LIGHT_BTN.classList.toggle('err', !!data.error);
    LIGHT_BTN.title = data.error ? data.error
      : (data.name || 'Camera') + ' light'
        + (known ? (data.on ? ' on' : ' off') : '') + ' (L)';
  }

  async function toggleLight() {
    if (!lightState || !lightState.available) return;
    LIGHT_BTN.classList.add('busy');
    try {
      const response = await fetch('/api/light?on=' + (lightState.on ? 0 : 1),
        { cache: 'no-store' });
      renderLight(await response.json());
    } catch (e) {
      renderLight({ available: true, on: lightState.on, name: lightState.name,
        error: 'the app did not answer' });
    } finally {
      LIGHT_BTN.classList.remove('busy');
    }
  }

  async function pollMotion() {
    if (!source) return;
    try {
      const response = await fetch('/api/motion?src=' + encodeURIComponent(source),
        { cache: 'no-store' });
      const data = await response.json();
      if (!data.ok) { MOTION_BADGE.hidden = true; return; }
      const age = data.last ? (Date.now() / 1000 - data.last) : 1e9;
      if (data.active || age < 6) {
        MOTION_BADGE.hidden = false;
        MOTION_TEXT.textContent = age < 1.5 ? 'Motion'
          : 'Motion ' + Math.max(1, Math.round(age)) + 's';
        document.body.classList.add('has-motion');
        clearTimeout(motionTimer);
        motionTimer = setTimeout(() => document.body.classList.remove('has-motion'), 2500);
      } else {
        MOTION_BADGE.hidden = true;
        document.body.classList.remove('has-motion');
      }
    } catch (e) { /* the next poll will see it */ }
  }

  document.getElementById('fullBtn').addEventListener('click', toggleFullscreen);
  ROTATE_BTN.addEventListener('click', cycleRotate);
  LIGHT_BTN.addEventListener('click', toggleLight);
  document.getElementById('panesBtn').addEventListener('click', () => setPanes(layout + 1, true));
  document.getElementById('styleBtn').addEventListener('click', cycleStyle);
  STYLE_SELECT.addEventListener('change', () => applyStyle(STYLE_SELECT.value, true));
  SOURCES.addEventListener('change', () => {
    source = SOURCES.value;
    frames = -1; rate = 0; retries = 0; retryAt = 0;
    where = ''; lastError = '';
    MOTION_BADGE.hidden = true;
    document.body.classList.remove('has-motion');
    if (!customTitle) setTitle(nameFor(source));
    connect();
  });
  FEED.addEventListener('error', scheduleRetry);

  document.addEventListener('keydown', (event) => {
    if (event.target.tagName === 'SELECT') return;
    const key = event.key.toLowerCase();
    if (key === 'f') { event.preventDefault(); toggleFullscreen(); }
    else if (key === 'p') { event.preventDefault(); setPanes(layout + 1, true); }
    else if (key === 'w') { event.preventDefault(); cycleStyle(); }
    else if (key === 't') { event.preventDefault(); cycleRotate(); }
    else if (key === 'l') { event.preventDefault(); toggleLight(); }
    else if (key === 'r') { event.preventDefault(); retries = 0; retryAt = 0; connect(); }
    else if (key === 'arrowleft' || key === 'arrowright') {
      if (cameras.length < 2) return;
      event.preventDefault();
      const index = cameras.findIndex(c => c.slug === source);
      const next = (index + (key === 'arrowright' ? 1 : -1) + cameras.length) % cameras.length;
      source = cameras[next].slug;
      SOURCES.value = source;
      frames = -1; rate = 0; retries = 0; retryAt = 0;
      where = ''; lastError = '';
      if (!customTitle) setTitle(nameFor(source));
      connect();
    }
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
    TIME.textContent = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    DATE.textContent = now.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' });
  }
  tickClock();
  setInterval(tickClock, 1000);

  // Turning the screen reflows the window unless panes were picked by hand.
  let resizeTimer;
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (!manualPanes) applyStyle(style, false);
    }, 180);
  });

  loadSources();
  setInterval(poll, 1500);
  setInterval(pollMotion, 1500);
  setInterval(() => pollWeather(false), 20000);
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


def print_styles() -> None:
    print("Window styles:")
    for slug, item in STYLES.items():
        cols, rows = item["panes"]
        print("  %-10s %-11s %s  (%dx%d panes)" % (
            slug, item["label"], item["blurb"], cols, rows))
    print("\nLaunch one with:  magic-window --style gothic")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="A magic window: a Wyze camera behind a painted window, "
                    "with the local time, temperature and precipitation.",
        epilog="Window styles: " + ", ".join(STYLES) +
               ".  Try --styles for a description of each.",
    )
    parser.add_argument("--style", default=DEFAULT_STYLE, choices=list(STYLES),
                        help="window style to start with (default: colonial)")
    parser.add_argument("--styles", action="store_true",
                        help="list the window styles and exit")
    parser.add_argument("--list", action="store_true",
                        help="list the cameras on the bridge and exit")
    parser.add_argument("--camera", default="",
                        help="camera to show first (default: first on the bridge)")
    parser.add_argument("--source", action="append", default=[],
                        help="stream URL instead of the bridge (repeatable, "
                             "optionally name=url)")
    parser.add_argument("--title", default="",
                        help="a fixed title instead of the camera name")
    parser.add_argument("--panes", default="",
                        help="pane grid to start with, e.g. 2x2 (default: the "
                             "style's own)")
    parser.add_argument("--rotate", type=int, default=0,
                        choices=[0, 90, 180, 270],
                        help="turn the picture right by this many degrees")
    parser.add_argument("--no-motion", action="store_true",
                        help="do not watch the stream for movement")
    parser.add_argument("--motion-sensitivity", type=float, default=2.0,
                        metavar="PCT",
                        help="share of the picture that must change to count "
                             "as motion (default 2)")
    parser.add_argument("--wyze-token", default=DEFAULT_TOKEN,
                        metavar="FILE",
                        help="Wyze sign-in used for the camera light "
                             "(default %s)" % DEFAULT_TOKEN)
    parser.add_argument("--bridge", default=DEFAULT_BRIDGE,
                        help="bridge WebUI API (default %s)" % DEFAULT_BRIDGE)
    parser.add_argument("--no-light", action="store_true",
                        help="do not offer the camera light")
    parser.add_argument("--no-keep-awake", action="store_true",
                        help="let the camera idle when nothing is watching")
    parser.add_argument("--where", default="",
                        help="weather location (default: guessed from the network)")
    parser.add_argument("--units", default="c", choices=["c", "f"],
                        help="temperature and precipitation units (default: c)")
    parser.add_argument("--no-weather", action="store_true",
                        help="do not fetch the weather")
    parser.add_argument("--port", type=int, default=8772, help="port to serve on")
    parser.add_argument("--host", default="127.0.0.1", help="bind address")
    parser.add_argument("--rtsp-base", default="",
                        help="bridge RTSP base (default %s)" % DEFAULT_RTSP)
    parser.add_argument("--go2rtc", default=DEFAULT_GO2RTC,
                        help="bridge go2rtc API (default %s)" % DEFAULT_GO2RTC)
    parser.add_argument("--width", type=int, default=1920, help="downscale width")
    parser.add_argument("--fps", type=int, default=15, help="frames per second")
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

    go2rtc = args.go2rtc.rstrip("/")
    rtsp_base = (args.rtsp_base or DEFAULT_RTSP).rstrip("/")

    if args.list:
        cameras = list_cameras(go2rtc)
        if cameras is None:
            print(f"The bridge's go2rtc is not answering at {go2rtc}.")
            print("Start it with:  ./wyze_bridge.sh start")
            return 1
        if not cameras:
            print("The bridge is up but has no cameras.")
            return 1
        print("Cameras on the bridge:")
        for camera in cameras:
            print("  %-16s %-18s %s" % (
                camera["slug"], camera["name"],
                "streaming" if camera["online"] else "idle"))
        return 0

    sources = parse_sources(args.source)
    if not sources:
        cameras = list_cameras(go2rtc)
        if cameras is None:
            print(f"The bridge's go2rtc is not answering at {go2rtc}.",
                  file=sys.stderr)
            print("Start it with:  ./wyze_bridge.sh start", file=sys.stderr)
            return 1
        for camera in cameras:
            sources[camera["slug"]] = f"{rtsp_base}/{camera['slug']}"
        if not sources:
            print("The bridge has no cameras. Add one in its config, or pass "
                  "a stream with --source rtsp://...", file=sys.stderr)
            return 1

    if args.camera:
        wanted = camera_slug(args.camera)
        if wanted not in sources:
            print(f"No camera called {wanted!r}. On the bridge: "
                  f"{', '.join(sources)}", file=sys.stderr)
            return 2
        sources = {wanted: sources[wanted],
                   **{slug: url for slug, url in sources.items() if slug != wanted}}

    style = args.style
    if panes is None:
        panes = STYLES[style]["panes"]

    custom_title = bool(args.title.strip())
    if custom_title:
        title = args.title.strip()
    elif len(sources) == 1:
        title = pretty_name(next(iter(sources)))
    else:
        title = "Magic Window"

    host = args.host
    port = args.port
    if port_open(host if host != "0.0.0.0" else "127.0.0.1", port):
        print(f"Port {port} is already in use. Try --port {port + 1}.",
              file=sys.stderr)
        return 2

    weather = Weather(args.where, args.units,
                      enabled=not args.no_weather, verbose=args.verbose)
    weather.start()

    global VIEWER
    VIEWER = Viewer(args, sources, style, panes, title, custom_title, weather)
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True

    address = f"http://{host}:{port}/"
    if host == "0.0.0.0":
        address = f"http://127.0.0.1:{port}/"
    print("Magic Window — %s · %s · %d×%d panes" % (
        ", ".join(sources), style, panes[0], panes[1]))
    if VIEWER.keeper is not None:
        print("Keeping %s awake while this window runs."
              % ", ".join(pretty_name(slug) for slug in sources), flush=True)
    print(f"{address}  (Ctrl+C to stop)")
    if args.open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(address)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        weather.stop()
        server.shutdown()
        server.server_close()
        if VIEWER:
            if VIEWER.keeper is not None:
                VIEWER.keeper.close()
            VIEWER.stop_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
