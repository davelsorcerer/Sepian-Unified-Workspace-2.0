#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
virtual_cam_plugin.py — broadcast Adam as a virtual camera + microphone.

Purpose:
    When Adam joins a Facebook (or any) video call, the far end should
    see ADAM — his animated avatar, mouth moving while he speaks — and
    hear HIS TTS voice, not David's webcam and desk mic. Two virtual
    devices make that happen:

    VIDEO  v4l2loopback kernel module -> /dev/video10 ("Adam Virtual
           Camera"). ffmpeg captures Adam's head as rendered on a PRIVATE
           Xvfb display (head_renderer.py) and writes it into the
           loopback device. Chrome then enumerates it as a normal webcam;
           we also make it the system default via wpctl so the
           video-call browser auto-picks it.

           The private display is not decoration: this box is GNOME on
           Wayland, where Xwayland never presents anything back into X's
           framebuffer, so x11grab of the real screen reads an empty
           root window (the whole 1280x720 desktop measured mean
           luminance 0.02). Grabbing DISPLAY used to feed the camera
           PURE BLACK and every caller saw a black rectangle. Xvfb owns
           a framebuffer no compositor touches, so the avatar renders
           there and the grab has real pixels. A separate process
           because Tk binds one Display per process: the app's own head
           stays on :0 for David, the Xvfb one is driven by the same
           state purely for the camera.

    AUDIO  Two Pulse/PipeWire null sinks + two loopbacks:
             adam_tts  — TTS playback is rerouted here by a mover
                         thread watching `pactl subscribe` (TTS plays
                         via a paplay/ffplay subprocess, so its
                         sink-input is identifiable by app name);
             adam_mic  — Facebook's microphone = adam_mic.monitor,
                         fed ONLY from adam_tts (never from the call
                         partner => no echo back to them);
             loopback  — adam_tts.monitor -> default sink so David
                         still hears Adam locally.
           `pactl set-default-source adam_mic.monitor` makes the
           video-call browser auto-select Adam's voice as the mic.

    The kernel module needs root ONCE (exact command is returned by
    virtual_cam_status); everything else runs unprivileged.

Commands:
    virtual_cam_status     -> what's present, what's missing, exact fix
    start_avatar_camera    -> start the ffmpeg feeder + set default cam
    stop_avatar_camera     -> stop feeder, restore previous default cam
    start_virtual_audio    -> sinks + loopbacks + TTS mover + default mic
    stop_virtual_audio     -> unload modules, restore default mic

Order for a call: start_avatar_camera + start_virtual_audio BEFORE
opening the video call (the loopback only advertises capture caps while
the feeder writes — `exclusive_caps=1`).

All parsing helpers are module-level so tests import without devices.
"""

from __future__ import annotations

import collections
import json
import os
import re
import socket
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

try:
    from sepian_plugin import SepianPlugin
except Exception:  # standalone import for unit testing
    SepianPlugin = object  # type: ignore


PLUGIN_NAME = "VirtualCamPlugin"

LOOP_DEV = "/dev/video10"
CARD_LABEL = "Adam Virtual Camera"
TTS_SINK = "adam_tts"
MIC_SINK = "adam_mic"
# snd-aloop card that gives the call browser a REAL capture device.
# Chrome hides Pulse monitor sources from enumerateDevices and binds its
# capture device at browser startup, so adam_mic.monitor can never be
# selected by a page — an ALSA loopback capture shows up like ordinary
# hardware and is selected by name (MEDIA_PATCH_JS prefers /adam/i).
# Loaded once with:
#   sudo modprobe snd-aloop card_index=3 card_label="Adam Voice"
ALOOP_CARD = "Adam Voice"
# PipeWire names the card's nodes from the ALSA device, so match on that
# (the card_label only shows up in Chrome's device list, not in Pulse).
ALOOP_MATCH = r"snd_aloop|adam voice|loopback analog"
ALOOP_STEPS = ("echo 'snd-aloop' | sudo tee "
               "/etc/modules-load.d/adam-aloop.conf && sudo modprobe "
               "snd-aloop card_index=3 card_label=\"%s\"" % ALOOP_CARD)
# TTS always plays via one of these subprocesses (sepianai._get_play_cmd)
TTS_PLAYERS = {"paplay", "ffplay", "aplay", "mpg123", "play", "cvlc",
               "pacat"}

# ---- the private display the avatar is rendered on --------------------- #
# This box runs GNOME on Wayland. Xwayland never presents anything back
# into X's framebuffer, so `x11grab` of the REAL display reads an empty
# root window: the whole 1280x720 desktop measured mean luminance 0.02,
# wallpaper included. Grabbing DISPLAY=:0 therefore fed the virtual
# camera pure black and every caller saw a black rectangle where Adam
# should have been. (Which is also why tests that only checked "ffmpeg
# is still alive" never caught it.)
#
# Xvfb owns a framebuffer no compositor touches, so Adam's head is
# rendered there by head_renderer.py and grabbed from it. A separate
# process because Tk binds exactly one X Display per process: the app's
# own head stays on :0 where David watches it, and the Xvfb one is
# driven by the same state purely for the camera.
HEAD_DISPLAY = os.environ.get("SEPIAN_HEAD_DISPLAY", ":77")
HEAD_SCREEN = os.environ.get("SEPIAN_HEAD_SCREEN", "1280x900x24")
HEAD_SOCK = os.environ.get("SEPIAN_HEAD_SOCK", "/tmp/sepian_head.sock")
# 440x450 matches the app's head_canvas (sepian_app_ui._build_ui), so
# the camera head is framed exactly like the one David watches.
HEAD_W, HEAD_H = 440, 450
HEAD_RENDERER = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "head_renderer.py")
# The app animates its head on a 40ms Tk timer; the mirror polls a
# little slower so a state change is never more than ~2 ticks behind.
MIRROR_POLL_S = 0.1

# Root is required once to install + load the loopback module.
INSTALL_STEPS = (
    'sudo apt-get install -y dkms "linux-headers-$(uname -r)" '
    'v4l2loopback-dkms && '
    'echo \'options v4l2loopback devices=1 video_nr=10 '
    'card_label="Adam Virtual Camera" exclusive_caps=1\' | '
    'sudo tee /etc/modprobe.d/adam-virtualcam.conf && '
    'echo v4l2loopback | sudo tee /etc/modules-load.d/adam-virtualcam.conf '
    '&& sudo modprobe v4l2loopback'
)


# --------------------------------------------------------------------- #
# Pure helpers (unit-tested)
# --------------------------------------------------------------------- #

def ffmpeg_feed_argv(x: int, y: int, w: int, h: int,
                     device: str = LOOP_DEV, disp: str = ":1",
                     fps: int = 15, out_w: int = 640,
                     out_h: int = 480, fmt: str = "v4l2") -> List[str]:
    """argv for the avatar feeder: crop the head region off the display
    and write it into the loopback device (or a file for tests).

    Aspect-fit + pad keeps the 400x450 canvas undistorted inside the
    640x480 call format; yuv420p is what v4l2 devices require.
    """
    w, h = max(int(w), 2), max(int(h), 2)
    vf = (f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,"
          f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2,format=yuv420p")
    argv = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-f", "x11grab", "-framerate", str(int(fps)),
            "-video_size", f"{w}x{h}", "-i", f"{disp}+{int(x)},{int(y)}",
            "-vf", vf]
    if fmt == "v4l2":
        argv += ["-f", "v4l2", "-video_size", f"{out_w}x{out_h}", device]
    else:
        argv += ["-f", fmt, device]
    return argv


def shutil_which(name: str) -> Optional[str]:
    """PATH lookup, without importing shutil for one call."""
    for d in (os.environ.get("PATH") or "").split(os.pathsep):
        if not d:
            continue
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def sys_executable() -> str:
    """The interpreter running us — plugins are loaded by the app's
    venv, and head_renderer.py must be started by the same one so it
    imports the same sepian_head / PIL."""
    import sys
    return sys.executable or "/usr/bin/python3"


def parse_wpctl_id(text: str, needle: str) -> Optional[int]:
    """Find a wpctl-status line containing `needle` -> its node id.

    Lines look like:  ' │  *   73. HD Pro Webcam C920 (V4L2)'
    """
    if not needle:
        return None
    n = needle.lower()
    for line in (text or "").splitlines():
        if n in line.lower():
            m = re.search(r"[*]?\s*(\d+)\.\s", line)
            if m:
                return int(m.group(1))
    return None


def parse_wpctl_section_default(text: str, section: str = "Video"
                                ) -> Optional[int]:
    """The starred (*) node in one wpctl status section (its default)."""
    lines = (text or "").splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip().startswith(section):
            start = i
            break
    if start is None:
        return None
    for line in lines[start + 1:]:
        if line and not line[0].isspace():
            break  # next top-level section (Audio) or EOF
        m = re.search(r"\*\s*(\d+)\.\s", line)
        if m:
            return int(m.group(1))
    return None


def parse_pactl_modules(text: str) -> List[Dict[str, Any]]:
    """`pactl list short modules` rows -> [{id, name, args}]."""
    out = []
    for line in (text or "").splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 3 or not parts[0].isdigit():
            parts = line.split(None, 2)  # tolerate space padding
            if len(parts) < 3 or not parts[0].isdigit():
                continue
        out.append({"id": int(parts[0]), "name": parts[1],
                    "args": parts[2]})
    return out


def is_our_module(m: Dict[str, Any]) -> bool:
    """Does this module belong to the virtual broadcast?"""
    a = m.get("args") or ""
    return (f"sink_name={TTS_SINK}" in a
            or f"sink_name={MIC_SINK}" in a
            or (m.get("name") == "module-loopback"
                and f"source={TTS_SINK}.monitor" in a))


def our_audio_modules(text: str) -> List[int]:
    """Module ids belonging to this plugin (survives app restarts)."""
    return [m["id"] for m in parse_pactl_modules(text) if is_our_module(m)]


def count_our_loopbacks(text: str) -> int:
    return sum(1 for m in parse_pactl_modules(text)
               if m.get("name") == "module-loopback"
               and f"source={TTS_SINK}.monitor" in (m.get("args") or ""))


def find_aloop_io(short_sinks_text: str,
                  short_sources_text: str) -> Dict[str, Optional[str]]:
    """Find the snd-aloop playback sink + capture source by name.

    ALSA loopback exposes one card with a playback and a capture
    device; PipeWire surfaces them as a Pulse sink/source whose
    description carries the card label ("Adam Voice"). Returns
    {'sink': <playback sink name>, 'source': <capture source name>};
    either may be None when the module isn't loaded.
    """
    rx = re.compile(ALOOP_MATCH, re.I)
    sink = next((ln.split("\t")[1] for ln in (short_sinks_text or "").splitlines()
                 if ln.split("\t")[1:2] and rx.search(ln)), None)
    source = next((ln.split("\t")[1] for ln in (short_sources_text or "").splitlines()
                   if ln.split("\t")[1:2] and rx.search(ln)
                   and ".monitor" not in ln), None)
    return {"sink": sink, "source": source}


def parse_sink_inputs(text: str) -> List[Dict[str, Any]]:
    """`pactl list sink-inputs` (verbose) -> [{id, sink, name}].

    Used by the mover: TTS sink-inputs are identified by their
    application.name (paplay/ffplay/...) and moved onto adam_tts.
    """
    out = []
    chunks = re.split(r"(?=Sink Input #\d+)", text or "")
    for ch in chunks:
        mid = re.search(r"Sink Input #(\d+)", ch)
        if not mid:
            continue
        sink = re.search(r"^\s*Sink:\s*(\S+)", ch, re.M)
        app = re.search(r'application\.name\s*=\s*"([^"]*)"', ch)
        out.append({"id": int(mid.group(1)),
                    "sink": sink.group(1) if sink else None,
                    "name": app.group(1) if app else None})
    return out


def sinks_present(short_sinks_text: str) -> Dict[str, bool]:
    t = short_sinks_text or ""
    return {TTS_SINK: TTS_SINK in t, MIC_SINK: MIC_SINK in t}


def describe_status(probe: Dict[str, Any]) -> Dict[str, Any]:
    """Turn a system probe into a model/user facing status + next step.

    probe keys: device (bool), feeder (bool), audio {tts, mic,
    loopbacks, mover}, cam_default (bool).

    `ready` deliberately does NOT require cam_default: PipeWire never
    creates a Source node for the v4l2loopback card (device 95 shows up
    under Devices only), so `wpctl set-default` can never stick and the
    gate would stay False forever, permanently blocking auto-answer.
    Chrome is not affected either — it reads V4L2 directly and the call
    plugin re-points getUserMedia at the Adam devices itself
    (MEDIA_PATCH_JS in plugins/video_call_plugin.py).
    """
    dev = bool(probe.get("device"))
    feeder = bool(probe.get("feeder"))
    audio = probe.get("audio") or {}
    tts = bool(audio.get("tts"))
    mic = bool(audio.get("mic"))
    loops = int(audio.get("loopbacks") or 0)
    mover = bool(audio.get("mover"))
    cam_def = bool(probe.get("cam_default"))
    caller = audio.get("caller") or {}
    caller_dev = bool(caller.get("device"))
    caller_loop = bool(caller.get("loopback"))
    # The caller hears Adam ACOUSTICALLY: his TTS is looped to the
    # default sink (the TV) and David's regular microphone picks it up.
    # That is deliberate (David's choice) and it works, so the
    # snd-aloop card is optional here — it is only the (currently
    # unusable) direct route. It stays reported for diagnostics.
    audio_ready = tts and mic and loops >= 2 and mover

    if not dev:
        nxt = ("kernel module missing — run once (needs sudo): "
               + INSTALL_STEPS)
    elif not feeder:
        nxt = "run start_avatar_camera to show Adam in the camera"
    elif not audio_ready:
        nxt = "run start_virtual_audio so calls hear Adam's voice"
    elif not cam_def:
        nxt = ("ready — PipeWire default camera is still the real webcam, "
               "but the video-call plugin re-points getUserMedia at "
               "%s, so callers see Adam" % CARD_LABEL)
    else:
        nxt = "ready — open the video call; Facebook sees Adam"

    return {"ok": True,
            "video": {"module_loaded": dev, "device": LOOP_DEV,
                      "feeder_running": feeder,
                      "is_default_camera": cam_def},
            "audio": {"tts_sink": tts, "mic_sink": mic,
                      "loopbacks": loops, "tts_mover_running": mover,
                      "caller_device": caller_dev,
                      "caller_loopback": caller_loop},
            "ready": dev and feeder and audio_ready,
            "next_step": nxt,
            "install_once": INSTALL_STEPS,
            "install_once_audio": ALOOP_STEPS}


# --------------------------------------------------------------------- #
# Plugin
# --------------------------------------------------------------------- #

class VirtualCamPlugin(SepianPlugin if SepianPlugin is not object
                       else object):
    """Virtual camera + virtual microphone broadcasting Adam."""

    def __init__(self):
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config = {}
        self.status_callback = None
        self._app = None
        self._video_proc: Optional[subprocess.Popen] = None
        # Private-display avatar: Xvfb + head_renderer.py + the state
        # mirror that drives the camera head from the live one.
        self._mirror_thread: Optional[threading.Thread] = None
        self._mirror_stop = threading.Event()
        self._mover_proc: Optional[subprocess.Popen] = None
        self._mover_stop = threading.Event()
        self._mover_thread: Optional[threading.Thread] = None
        self._ffmpeg_err: collections.deque = collections.deque(maxlen=30)
        self._audio_modules: List[int] = []
        self._old_source: Optional[str] = None
        self._old_cam_default: Optional[int] = None
        self._locked = threading.Lock()

    # ---- SepianPlugin surface ----------------------------------------- #

    def get_description(self) -> str:
        return ("Virtual camera + microphone: shows Adam's animated "
                "avatar as the webcam and routes his TTS as the mic "
                "for video calls.")

    def get_commands(self) -> List[str]:
        return ["virtual_cam_status", "start_avatar_camera",
                "stop_avatar_camera", "start_virtual_audio",
                "stop_virtual_audio"]

    def get_default_config(self) -> Dict[str, Any]:
        # set_default_mic stays False on purpose (see _cmd_start_audio):
        # Adam's own voice pipeline uses the system default mic.
        return {"device": LOOP_DEV, "fps": 15, "size": "640x480",
                "set_default_mic": False}

    def set_app(self, app) -> None:
        self._app = app

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = (command or "").strip().lower()
        if cmd == "virtual_cam_status":
            return self._cmd_status(args or {})
        if cmd == "start_avatar_camera":
            return self._cmd_start_cam(args or {})
        if cmd == "stop_avatar_camera":
            return self._cmd_stop_cam(args or {})
        if cmd == "start_virtual_audio":
            return self._cmd_start_audio(args or {})
        if cmd == "stop_virtual_audio":
            return self._cmd_stop_audio(args or {})
        return {"ok": False, "error": f"unknown command: {command!r}"}

    # ---- helpers ------------------------------------------------------ #

    def _notify(self, msg: str) -> None:
        app = self._app
        if app is None:
            return
        try:
            app._after(0, app._display, "System", msg, True)
        except Exception:
            pass

    @staticmethod
    def _run(argv: List[str], timeout: float = 6.0
             ) -> subprocess.CompletedProcess:
        return subprocess.run(argv, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=timeout)

    def _dev(self) -> str:
        return str((self.config or {}).get("device") or LOOP_DEV)

    def _card(self) -> str:
        return str((self.config or {}).get("card_label") or CARD_LABEL)

    def _fps(self) -> int:
        try:
            return int((self.config or {}).get("fps") or 15)
        except Exception:
            return 15

    def _probe(self) -> Dict[str, Any]:
        device = os.path.exists(self._dev())
        feeder = bool(self._video_proc is not None
                      and self._video_proc.poll() is None)
        try:
            sinks_text = self._run(["pactl", "list", "short",
                                    "sinks"]).stdout
            sinks = sinks_present(sinks_text)
            mods_txt = self._run(["pactl", "list", "short",
                                  "modules"]).stdout
            loops = count_our_loopbacks(mods_txt)
            short_sources = self._run(["pactl", "list", "short",
                                       "sources"]).stdout
        except Exception:
            sinks, loops = {TTS_SINK: False, MIC_SINK: False}, 0
            short_sources = ""
        aloop = find_aloop_io(sinks_text, short_sources)
        caller_loop = False
        try:
            caller_loop = any(
                m.get("name") == "module-loopback"
                and f"sink={aloop['sink']}" in (m.get("args") or "")
                for m in parse_pactl_modules(
                    self._run(["pactl", "list", "short",
                               "modules"]).stdout)
            ) if aloop["sink"] else False
        except Exception:
            caller_loop = False
        mover = bool(self._mover_thread is not None
                     and self._mover_thread.is_alive()
                     and self._mover_proc is not None
                     and self._mover_proc.poll() is None)
        cam_def = False
        try:
            st = self._run(["wpctl", "status"]).stdout
            line = next((ln for ln in st.splitlines()
                         if self._card().lower() in ln.lower()), "")
            cam_def = bool(line and "*" in line)
        except Exception:
            pass
        return {"device": device, "feeder": feeder,
                "audio": {"tts": sinks.get(TTS_SINK, False),
                          "mic": sinks.get(MIC_SINK, False),
                          "loopbacks": loops, "mover": mover,
                          "caller": {"device": bool(aloop["source"]),
                                     "sink": aloop["sink"],
                                     "source": aloop["source"],
                                     "loopback": caller_loop}},
                "cam_default": cam_def}

    # ---- the private (Xvfb) display the avatar is rendered on -------- #
    def _head_display_running(self) -> bool:
        """Is an X server listening on HEAD_DISPLAY?

        Checked via the unix socket in /tmp/.X11-unix rather than by
        spawning `xdpyinfo` — this runs on every mirror tick's cold
        path and a fork per check would be wasteful.
        """
        num = HEAD_DISPLAY.lstrip(":").split(".")[0]
        return os.path.exists(f"/tmp/.X11-unix/X{num}")

    def _head_renderer_running(self) -> bool:
        """Is head_renderer.py alive?"""
        try:
            out = subprocess.run(
                ["pgrep", "-f", "head_renderer.py"],
                capture_output=True, text=True, timeout=4).stdout
            return bool(out.strip())
        except Exception:
            return False

    def _ensure_head_display(self) -> Optional[str]:
        """Start Xvfb on HEAD_DISPLAY if nothing is listening there.

        Returns None when the display is up, else an error string. The
        renderer must never be started first: Tk would fail to connect
        and die, and a dead renderer is indistinguishable from a hung
        one until a caller sees black.
        """
        if self._head_display_running():
            return None
        if not shutil_which("Xvfb"):
            return (f"Xvfb is not installed — install it once with: "
                    f"sudo apt-get install -y xvfb")
        argv = ["Xvfb", HEAD_DISPLAY, "-screen", "0", HEAD_SCREEN,
                "-ac", "-nolisten", "tcp"]
        try:
            proc = subprocess.Popen(
                argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL, start_new_session=True)
        except Exception as e:
            return f"Xvfb failed to start: {e}"
        # Wait for the socket: Tk connects the instant it is imported.
        for _ in range(40):
            if self._head_display_running():
                return None
            if proc.poll() is not None:
                err = ""
                try:
                    err = (proc.stderr.read() or b"").decode(
                        "utf8", "replace")[-200:]
                except Exception:
                    pass
                return f"Xvfb exited immediately: {err or 'unknown'}"
            time.sleep(0.25)
        return f"Xvfb did not create {HEAD_DISPLAY} within 10s"

    def _ensure_head_renderer(self) -> Optional[str]:
        """Start head_renderer.py on the private display if it is down.

        Returns None when running, else an error string.
        """
        if self._head_renderer_running():
            return None
        if not os.path.exists(HEAD_RENDERER):
            return f"missing {HEAD_RENDERER}"
        try:
            proc = subprocess.Popen(
                [sys_executable(), HEAD_RENDERER,
                 "--display", HEAD_DISPLAY, "--socket", HEAD_SOCK,
                 "--width", str(HEAD_W), "--height", str(HEAD_H)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL, start_new_session=True,
                env=dict(os.environ, DISPLAY=HEAD_DISPLAY))
        except Exception as e:
            return f"head renderer failed to start: {e}"
        # Give it time to import PIL + build the head before probing.
        for _ in range(80):
            if self._head_display_ready():
                return None
            if proc.poll() is not None:
                return "head renderer exited immediately"
            time.sleep(0.5)
        return "head renderer did not answer its socket within 40s"

    def _head_display_ready(self) -> bool:
        """Renderer up AND answering the socket."""
        if not (self._head_display_running() and self._head_renderer_running()):
            return False
        return self._head_send({"ping": True}) is not None

    def _head_send(self, cmd: dict) -> Optional[str]:
        """Send one command to the renderer. Returns its reply, or None."""
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(2.0)
            s.connect(HEAD_SOCK)
        except Exception:
            return None
        try:
            s.sendall((json.dumps(cmd) + "\n").encode("utf8"))
            if not cmd.get("ping"):
                return ""          # fire-and-forget state update
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
            return buf.decode("utf8", "replace").strip() or None
        except Exception:
            return None
        finally:
            try:
                s.close()
            except Exception:
                pass

    # ---- mirroring the live head's state onto the camera head ------- #
    def _read_head_state(self) -> Dict[str, Any]:
        """Snapshot the app head's state as a mirrorable dict."""
        app = self._app
        h = getattr(app, "head", None) if app is not None else None
        if h is None:
            return {}

        def g(name, default=None):
            try:
                return getattr(h, name, default)
            except Exception:
                return default

        st: Dict[str, Any] = {}
        v = g("state")
        if v:
            st["state"] = str(v)
        v = g("gaze")
        if v:
            st["gaze"] = str(v)
        v = g("_mood_active")
        st["mood"] = str(v) if v else None
        v = g("_anim_active")
        st["anim"] = str(v) if v else None
        v = g("_expression_image_key")
        st["expression"] = str(v) if v else None
        try:
            with h._tts_text_lock:
                st["tts"] = (h._tts_text or "")[:300]
        except Exception:
            st["tts"] = ""
        active = bool(g("_lip_sync_active"))
        if active:
            # The renderer recomputes visemes from the tts text it was
            # already given, so it only needs the timing; the exact
            # duration is not stored on the head, so approximate it.
            st["lipsync"] = {"duration": float(g("_lip_sync_duration") or 3.0),
                             "start": float(g("_viseme_start") or time.time())}
        else:
            st["lipsync"] = False
        return st

    def _mirror_loop(self) -> None:
        """Poll the app head and forward only what changed.

        Polling rather than hooking the eight setter calls across four
        plugins: the call sites stay untouched, and a dropped socket
        write costs one tick of stale expression instead of a permanent
        desync. Stops itself when the feeder stops.
        """
        last: Dict[str, Any] = {}
        while (not self._mirror_stop.is_set()
               and self._video_proc is not None
               and self._video_proc.poll() is None):
            try:
                cur = self._read_head_state()
                diff = {k: v for k, v in cur.items() if last.get(k) != v}
                if diff:
                    if self._head_send(diff) is None:
                        # Renderer gone: try once to bring it back
                        # rather than silently going black again.
                        self._ensure_head_display()
                        self._ensure_head_renderer()
                        last = {}
                        continue
                    last = cur
            except Exception:
                pass
            self._mirror_stop.wait(MIRROR_POLL_S)

    def _start_head_mirror(self) -> None:
        if self._mirror_thread is not None and self._mirror_thread.is_alive():
            return
        self._mirror_stop = threading.Event()
        self._mirror_thread = threading.Thread(
            target=self._mirror_loop, daemon=True, name="head-mirror")
        self._mirror_thread.start()

    def _canvas_geometry(self) -> tuple:
        """Head canvas screen rect, via the app's Tk thread."""
        app = self._app
        c = app.head_canvas
        c.update_idletasks()
        return (int(c.winfo_rootx()), int(c.winfo_rooty()),
                max(int(c.winfo_width()), 2), max(int(c.winfo_height()), 2))

    # ---- commands ----------------------------------------------------- #

    def _cmd_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return describe_status(self._probe())

    def _cmd_start_cam(self, args: Dict[str, Any]) -> Dict[str, Any]:
        dev = self._dev()
        if not os.path.exists(dev):
            msg = (f"no loopback device at {dev} — the v4l2loopback "
                   "kernel module must be installed first (needs sudo)")
            self._notify(f"[camera] {msg}")
            return {"ok": False, "error": msg,
                    "install_once": INSTALL_STEPS}
        if self._video_proc is not None and self._video_proc.poll() is None:
            return {"ok": True, "already_running": True, "device": dev,
                    "note": "avatar camera already feeding " + dev}

        # The avatar now lives on a PRIVATE Xvfb display (see the module
        # header for why: on this Wayland box x11grab of the real screen
        # returns an empty root window, i.e. pure black — which is
        # exactly what every caller saw). So the capture rect is the
        # renderer's own window at 0,0 on that display, NOT the app
        # canvas's position on the real screen.
        err = self._ensure_head_display() or self._ensure_head_renderer()
        if err:
            self._notify(f"[camera] {err}")
            return {"ok": False, "error": err,
                    "note": "the avatar camera needs the private "
                            "display; nothing was started"}

        geo = (0, 0, HEAD_W, HEAD_H)
        try:  # headless/test path: caller passes the rect explicitly
            geo = (int(args["x"]), int(args["y"]),
                   int(args["w"]), int(args["h"]))
        except Exception:
            pass
        x, y, w, h = geo

        size = str((self.config or {}).get("size") or "640x480")
        try:
            ow, oh = [int(v) for v in size.lower().split("x")]
        except Exception:
            ow, oh = 640, 480
        # disp=HEAD_DISPLAY deliberately: os.environ["DISPLAY"] is ":0"
        # because the app is a real X client, and that is the display
        # Wayland gives black pixels for.
        argv = ffmpeg_feed_argv(x, y, w, h, device=dev,
                                disp=HEAD_DISPLAY,
                                fps=self._fps(), out_w=ow, out_h=oh)
        try:
            self._video_proc = subprocess.Popen(
                argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL)
        except Exception as e:
            return {"ok": False, "error": f"ffmpeg failed to start: {e}"}
        proc = self._video_proc

        def drain(p):
            try:
                for line in p.stderr:
                    self._ffmpeg_err.append(line.rstrip())
            except Exception:
                pass

        threading.Thread(target=drain, args=(proc,), daemon=True).start()
        time.sleep(0.8)
        if proc.poll() is not None:
            err = " ".join(list(self._ffmpeg_err))[-300:] or "unknown"
            self._video_proc = None
            return {"ok": False, "error": f"feeder died instantly: {err}"}

        # From here the feeder is alive on the private display, so start
        # mirroring the live head's state onto the camera head. Without
        # this the caller would see a correct but frozen Adam — right
        # face, never blinking, never reacting.
        self._start_head_mirror()
        self._mirror_stop.clear()

        note = self._set_default_camera()
        self._notify(f"[camera] Adam avatar now broadcasting on {dev} "
                     f"(rendered on {HEAD_DISPLAY})")
        return {"ok": True, "device": dev,
                "region": {"x": x, "y": y, "w": w, "h": h},
                "display": HEAD_DISPLAY,
                "output": f"{ow}x{oh}@{self._fps()}fps", "note": note}

    def _set_default_camera(self) -> str:
        """Make the loopback the system default camera (best effort).

        exclusive_caps means PipeWire sees the device only once the
        feeder is writing, so retry briefly before giving up.
        """
        card = self._card()
        for attempt in range(6):
            try:
                st = self._run(["wpctl", "status"]).stdout
            except Exception:
                return "wpctl unavailable — pick the camera in Chrome once"
            if self._old_cam_default is None:
                self._old_cam_default = parse_wpctl_section_default(st,
                                                                   "Video")
            node = parse_wpctl_id(st, card)
            if node is not None:
                try:
                    self._run(["wpctl", "set-default", str(node)])
                except Exception:
                    return "could not set the default camera"
                return f"default camera -> {card} (node {node})"
            time.sleep(0.5)
        return ("loopback not visible to PipeWire yet — it will appear "
                "in the camera chooser once the feeder warms up")

    def _cmd_stop_cam(self, args: Dict[str, Any]) -> Dict[str, Any]:
        # Stop the state mirror first: it watches _video_proc to decide
        # when to exit, and nulling that below would otherwise strand it
        # polling a renderer nobody is reading.
        try:
            self._mirror_stop.set()
        except Exception:
            pass
        proc, self._video_proc = self._video_proc, None
        stopped = False
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
                stopped = True
            except Exception:
                pass
        restored = None
        if self._old_cam_default is not None:
            try:
                self._run(["wpctl", "set-default",
                           str(self._old_cam_default)])
                restored = self._old_cam_default
            except Exception:
                pass
            self._old_cam_default = None
        if stopped:
            self._notify("[camera] avatar camera stopped")
        return {"ok": True, "stopped": stopped,
                "restored_camera_node": restored}

    def _cmd_start_audio(self, args: Dict[str, Any]) -> Dict[str, Any]:
        loaded_new: List[int] = []
        try:
            have = sinks_present(
                self._run(["pactl", "list", "short", "sinks"]).stdout)
            for sink, desc in ((TTS_SINK, "Adam_TTS"),
                               (MIC_SINK, "Adam_Mic")):
                if have[sink]:
                    continue
                out = self._run(["pactl", "load-module",
                                 "module-null-sink",
                                 f"sink_name={sink}",
                                 f"sink_properties=device.description={desc}"])
                if out.returncode != 0 or not out.stdout.strip().isdigit():
                    return {"ok": False,
                            "error": "null sink failed: "
                                     + (out.stderr.strip()[:200]
                                        or "module-null-sink unsupported?")}
                loaded_new.append(int(out.stdout.strip()))
                have[sink] = True
        except Exception as e:
            return {"ok": False, "error": f"pactl failed: {e}"}

        try:
            mods = parse_pactl_modules(
                self._run(["pactl", "list", "short", "modules"]).stdout)
            ours = [m for m in mods if is_our_module(m)]
            have_mic_loop = any(
                m["name"] == "module-loopback"
                and f"sink={MIC_SINK}" in m["args"] for m in ours)
            spk = self._run(["pactl", "get-default-sink"]).stdout.strip()
            have_spk_loop = any(
                m["name"] == "module-loopback" and spk
                and f"sink={spk}" in m["args"] for m in ours)
            if not have_mic_loop:
                out = self._run(["pactl", "load-module",
                                 "module-loopback",
                                 f"source={TTS_SINK}.monitor",
                                 f"sink={MIC_SINK}", "latency_msec=40"])
                if out.returncode == 0 and out.stdout.strip().isdigit():
                    loaded_new.append(int(out.stdout.strip()))
                else:
                    return {"ok": False,
                            "error": "loopback failed: "
                                     + (out.stderr.strip()[:200]
                                        or "module-loopback unsupported?")}
            if spk and not have_spk_loop:
                out = self._run(["pactl", "load-module", "module-loopback",
                                 f"source={TTS_SINK}.monitor",
                                 f"sink={spk}", "latency_msec=40"])
                if out.returncode == 0 and out.stdout.strip().isdigit():
                    loaded_new.append(int(out.stdout.strip()))

            # Third loopback: Adam's TTS into the snd-aloop playback
            # device, so the call browser's capture side carries his
            # voice as ordinary hardware (the only device shape Chrome
            # will actually select).
            aloop = find_aloop_io(
                self._run(["pactl", "list", "short", "sinks"]).stdout,
                self._run(["pactl", "list", "short", "sources"]).stdout)
            if aloop["sink"] and not any(
                    m["name"] == "module-loopback"
                    and f"sink={aloop['sink']}" in m["args"] for m in ours):
                out = self._run(["pactl", "load-module", "module-loopback",
                                 f"source={TTS_SINK}.monitor",
                                 f"sink={aloop['sink']}", "latency_msec=40"])
                if out.returncode == 0 and out.stdout.strip().isdigit():
                    loaded_new.append(int(out.stdout.strip()))
        except Exception as e:
            return {"ok": False, "error": f"loopback failed: {e}"}

        # Adam's voice can become the system default mic, but that is
        # OPT-IN: Adam's own speech recognition uses mic_device
        # "default", so flipping the Pulse default would point his
        # wake-word/VAD capture at the loopback and blind him. Chrome
        # does not need it — VideoCallPlugin's MEDIA_PATCH_JS points
        # getUserMedia straight at the adam mic. Enable with
        # config.set_default_mic = true.
        set_def = bool((self.config or {}).get("set_default_mic"))
        if set_def:
            try:
                cur = self._run(["pactl", "get-default-source"]).stdout.strip()
                if self._old_source is None and cur and \
                        cur != f"{MIC_SINK}.monitor":
                    self._old_source = cur
                self._run(["pactl", "set-default-source",
                           f"{MIC_SINK}.monitor"])
            except Exception:
                pass

        with self._locked:
            self._audio_modules.extend(loaded_new)
            if self._mover_thread is None or \
                    not self._mover_thread.is_alive():
                self._mover_stop = threading.Event()
                self._mover_thread = threading.Thread(
                    target=self._mover_loop, daemon=True)
                self._mover_thread.start()

        self._notify("[camera] virtual mic ready — calls will hear "
                     "Adam's voice")
        return {"ok": True, "loaded": loaded_new,
                "sinks": [TTS_SINK, MIC_SINK],
                "default_source": (f"{MIC_SINK}.monitor" if set_def
                                   else self._run(
                                       ["pactl", "get-default-source"]
                                   ).stdout.strip()),
                "note": "TTS is rerouted to the virtual mic; the call "
                        "partner is never echoed back." + (
                            "" if set_def else
                            " The system default mic was left alone "
                            "(set_default_mic=false) so Adam keeps "
                            "hearing David; the call browser is routed "
                            "by the video plugin's getUserMedia patch.")}

    def _mover_loop(self) -> None:
        """Watch `pactl subscribe`; the instant a TTS sink-input (a
        paplay/ffplay/... playback) appears, move it onto adam_tts so
        Facebook only ever receives Adam's voice through the loopback.
        """
        try:
            proc = subprocess.Popen(
                ["pactl", "subscribe"], stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1)
        except Exception:
            return
        self._mover_proc = proc
        try:
            for line in proc.stdout:
                if self._mover_stop.is_set():
                    break
                if "sink-input" not in line:
                    continue
                try:
                    listing = subprocess.run(
                        ["pactl", "list", "sink-inputs"],
                        capture_output=True, text=True, encoding="utf-8",
                        errors="replace", timeout=3).stdout
                except Exception:
                    continue
                for si in parse_sink_inputs(listing):
                    if (si.get("name") in TTS_PLAYERS
                            and si.get("sink") != TTS_SINK
                            and si.get("id") is not None):
                        try:
                            subprocess.run(
                                ["pactl", "move-sink-input",
                                 str(si["id"]), TTS_SINK],
                                capture_output=True, timeout=3)
                        except Exception:
                            pass
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass

    def _cmd_stop_audio(self, args: Dict[str, Any]) -> Dict[str, Any]:
        self._mover_stop.set()
        proc, self._mover_proc = self._mover_proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        with self._locked:
            ids = list(self._audio_modules)
            self._audio_modules = []
        # Also catch modules left by a previous app run.
        try:
            ids = sorted(set(ids) | set(our_audio_modules(
                self._run(["pactl", "list", "short", "modules"]).stdout)))
        except Exception:
            pass
        unloaded = 0
        for mid in ids:
            try:
                if self._run(["pactl", "unload-module",
                              str(mid)]).returncode == 0:
                    unloaded += 1
            except Exception:
                pass
        if self._old_source:
            try:
                self._run(["pactl", "set-default-source",
                           self._old_source])
            except Exception:
                pass
            self._old_source = None
        if unloaded:
            self._notify("[camera] virtual mic removed")
        return {"ok": True, "unloaded": unloaded}

    def shutdown(self) -> bool:
        """App close: kill feeder + mover, drop the audio devices."""
        try:
            self._cmd_stop_cam({})
        except Exception:
            pass
        try:
            self._cmd_stop_audio({})
        except Exception:
            pass
        return True


if __name__ == "__main__":
    p = VirtualCamPlugin()
    print("Description:", p.get_description())
    print("Commands:   ", p.get_commands())
    print("Status:     ", json.dumps(p.execute("virtual_cam_status", {}),
                                     indent=2))
