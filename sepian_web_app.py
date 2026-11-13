"""Headless web bridge for Sepian.

The Tk interface is the *view*: everything interesting (the send path,
tool calls, memory, approvals, plugins, TTS, voice, the Boundary Layer)
already lives in mixins that never touch a widget in their core logic.
This module replaces only that view:

    WebRoot     a scheduler that stands in for the Tk root + main loop
    WebHead     a small state object standing in for VisualHead
    WebBridge   web versions of every Tk-facing method in the app

`SepianWebApp` is `SepianApp` with `WebBridge` in front of the MRO, so the
model path, plugin wiring, approvals and config code are the same code the
Tk app runs — the browser is just another way to see and drive it.
"""

import base64
import heapq
import io
import json
import mimetypes
import os
import pty
import subprocess
import sys
import threading
import time
import uuid

from sepian_app_approval import AppApproval
from sepian_app_console import AppConsole
from sepian_app_core import AppCore
from sepian_app_llm import AppLLM
from sepian_app_ui import AppUI
from sepian_app_voice import AppVoice
from sepian_audio import _safe_enumerate_microphones
from sepian_defaults import DEFAULT_CONFIG
from sepian_env import (BASE_DIR, PIL_AVAILABLE, WHISPER_AVAILABLE, XENON_URL,
                        Image, load_whisper_model, resolve_whisper_device,
                        whisper, whisper_fp16)
from sepian_head import _natural_key
from sepian_tts import text_to_viseme_sequence
import stt_utils
from sepian_llm import _scan_for_ollama, test_server_connection

try:
    from sepian_env import CHAT_HISTORY_FILE
except Exception:                                    # pragma: no cover
    CHAT_HISTORY_FILE = None


# ---------------------------------------------------------------------------
# Tk stand-ins
# ---------------------------------------------------------------------------

class WebRoot:
    """A thread-based stand-in for `tk.Tk`.

    The app schedules everything with `master.after(...)`: the UI pump, the
    head animation, the pending-approval refresh, the startup checks. One
    scheduler thread runs those callbacks in order, which is exactly the
    serialisation guarantee Tk's main loop provides — minus the widgets.
    """

    def __init__(self):
        self._cv = threading.Condition()
        self._timers = []
        self._seq = 0
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="sepian-web-loop")
        self._thread.start()

    # -- scheduling ---------------------------------------------------------
    def after(self, ms, fn=None, *args):
        if fn is None or self._stop:
            return None
        with self._cv:
            self._seq += 1
            due = time.time() + max(0.0, float(ms or 0) / 1000.0)
            heapq.heappush(self._timers, (due, self._seq, fn, args))
            self._cv.notify_all()
        return self._seq

    def after_cancel(self, _id):
        return None

    def after_idle(self, fn=None, *args):
        return self.after(0, fn, *args)

    def _run(self):
        while True:
            with self._cv:
                while not self._stop and not self._timers:
                    self._cv.wait(0.5)
                if self._stop:
                    return
                due, _seq, fn, args = self._timers[0]
                now = time.time()
                if due > now:
                    self._cv.wait(min(due - now, 0.5))
                    continue
                heapq.heappop(self._timers)
            try:
                fn(*args)
            except Exception as e:
                print(f"[WEB] callback {getattr(fn, '__name__', fn)} "
                      f"failed: {e}", flush=True)

    def destroy(self):
        with self._cv:
            self._stop = True
            self._timers = []
            self._cv.notify_all()

    def mainloop(self):
        # The HTTP server owns the main thread in web mode.
        return None

    def wait_window(self, _w=None):
        return None

    def quit(self):
        self.destroy()

    # -- window API the app touches (all harmless no-ops) -------------------
    def configure(self, *a, **k):
        return None

    config = configure

    def protocol(self, *a, **k):
        return None

    def title(self, *a, **k):
        return None

    def geometry(self, *a, **k):
        return None

    def minsize(self, *a, **k):
        return None

    def maxsize(self, *a, **k):
        return None

    def resizable(self, *a, **k):
        return None

    def wm_state(self, *a, **k):
        return None

    def update(self, *a, **k):
        return None

    def update_idletasks(self, *a, **k):
        return None

    def bind(self, *a, **k):
        return None

    def bind_all(self, *a, **k):
        return None

    def unbind_all(self, *a, **k):
        return None

    def lift(self, *a, **k):
        return None

    def focus_force(self, *a, **k):
        return None

    def deiconify(self, *a, **k):
        return None

    def grab_set(self, *a, **k):
        return None

    def grab_release(self, *a, **k):
        return None

    def attributes(self, *a, **k):
        return None

    def winfo_exists(self):
        return 0

    def winfo_width(self):
        return 0

    def winfo_height(self):
        return 0

    def winfo_rootx(self):
        return 0

    def winfo_rooty(self):
        return 0

    def winfo_id(self):
        return 0

    def winfo_screenwidth(self):
        return 1920

    def winfo_screenheight(self):
        return 1080

    def winfo_viewable(self):
        return 0

    def winfo_children(self):
        return []


class _ChatSink:
    """Stands in for the Tk chat widget.

    Most output goes through `_display`/`_display_chunk`, but streamed
    replies and a few notices call `self.chat.insert(...)` directly. This
    forwards those writes into the browser transcript instead of dropping
    them on the floor.
    """

    def __init__(self, app):
        self._app = app

    def insert(self, _index=None, text=None, tags=None):
        app = self._app
        chunk = "" if text is None else str(text)
        if not chunk.strip():
            return
        if isinstance(tags, str):
            tag = tags
        elif isinstance(tags, (list, tuple)) and tags:
            tag = str(tags[0])
        else:
            tag = "ai"
        if tag == "terminal":
            for line in chunk.rstrip("\n").split("\n"):
                app._display_terminal(line)
        elif tag == "thinking":
            app._display_thinking_chunk(chunk)
        elif tag == "internal":
            app._display_internal_chunk(chunk)
        elif tag == "user":
            app._add_item("User", chunk.strip(), "user")
        elif tag == "system":
            app._add_item("System", chunk.strip(), "system")
        else:
            app._display_chunk(chunk)

    def configure(self, *a, **k):
        return None

    config = configure

    def see(self, *a, **k):
        return None

    def delete(self, *a, **k):
        return None

    def image_create(self, *a, **k):
        return None

    def tag_config(self, *a, **k):
        return None

    def tag_add(self, *a, **k):
        return None

    def yview(self, *a, **k):
        return None

    def update_idletasks(self):
        return None

    def grid(self, *a, **k):
        return None

    def pack(self, *a, **k):
        return None

    def pack_forget(self, *a, **k):
        return None

    def winfo_exists(self):
        return 0

    def get(self, *a, **k):
        return ""


class _WidgetShim:
    """Anything Tk-ish the shared code pokes at that has no web equivalent."""

    def __init__(self, *a, **k):
        pass

    def configure(self, *a, **k):
        return None

    config = configure

    def cget(self, *a, **k):
        return ""

    def pack(self, *a, **k):
        return None

    def pack_forget(self, *a, **k):
        return None

    def grid(self, *a, **k):
        return None

    def grid_remove(self, *a, **k):
        return None

    def place(self, *a, **k):
        return None

    def bind(self, *a, **k):
        return None

    def destroy(self):
        return None

    def focus_set(self, *a, **k):
        return None

    def winfo_exists(self):
        return 0

    def winfo_width(self):
        return 0

    def winfo_height(self):
        return 0

    def winfo_rootx(self):
        return 0

    def winfo_rooty(self):
        return 0

    def winfo_id(self):
        return 0

    def winfo_viewable(self):
        return 0

    def update_idletasks(self):
        return None

    def create_image(self, *a, **k):
        return None

    def create_text(self, *a, **k):
        return None

    def itemconfig(self, *a, **k):
        return None

    def itemconfigure(self, *a, **k):
        return None

    def delete(self, *a, **k):
        return None


class _VarShim:
    """`tk.BooleanVar`/`StringVar` replacement."""

    def __init__(self, value=None):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


class _EntryShim:
    """The chat input box.

    `_send()` reads the text from `self.input_entry`; giving it this object
    means the browser reuses the real send path — slash commands, the
    boundary gate, attachments and terminal-chat routing included.
    """

    def __init__(self, text=""):
        self._text = text

    def set(self, text):
        self._text = text or ""

    def get(self):
        return self._text

    def delete(self, *a):
        self._text = ""

    def bind(self, *a, **k):
        return None

    def focus_set(self, *a, **k):
        return None

    def configure(self, *a, **k):
        return None

    config = configure

    def grid(self, *a, **k):
        return None

    def pack(self, *a, **k):
        return None


FACE_ASSET_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")


class FaceAssets:
    """The same art VisualHead loads, offered to the browser.

    The web character can be either the wide FireSepianHead set or the
    portrait AdamBody set. Each file is a full frame that shares one
    canvas, and the browser stacks the raw PNGs at (0,0), so nothing has
    to be composited or re-encoded server-side — the page shows the real
    character, not a stand-in drawing.

    AdamBody/base.png is preferred when that folder exists. If it is
    missing, the first compatible baseN.png is promoted to the primary
    body, so overlays still have a canvas to sit on. Overlay art whose
    aspect ratio does not match the body is ignored, so the old wide head
    frames cannot accidentally paint over the portrait body.
    """

    # New portrait mouths are preferred; the old FireSepianHead names remain
    # as fallbacks so replacing the body art does not silently kill lip sync.
    VISEME_ASSETS = {
        "AEI": ("mouth-open.png", "aei.png"),
        "O": ("mouth-round.png", "o.png"),
        "U": ("mouth-funnel.png", "uhu.png"),
        "E": ("mouth-wide.png", "ee.png"),
        "F": ("mouth-fv.png", "fv.png"),
        "K": ("mouth-kg.png", "dgknstxyz.png"),
        "L": ("mouth-l.png", "l.png"),
        "M": ("mouth-closed.png", "bmp.png"),
        "S": ("mouth-kg.png", "dgknstxyz.png"),
        "SH": ("mouth-funnel.png", "chjsh.png"),
        "TH": ("mouth-open.png", "th.png"),
        "R": ("mouth-round.png", "r.png"),
    }
    # The middle detector zones move only the eyes. The far zones use a
    # turned head on its own layer above the centered mouth art. `center`
    # needs no overlay because the base art already faces forward.
    GAZE_ASSETS = {
        "middleleft": "eyes_left.png",
        "middleright": "eyes_right.png",
    }
    HEAD_ASSETS = {
        "left": "turn_left.png",
        "right": "turn_right.png",
    }

    def __init__(self, base_dir, cfg=None, generation=0):
        self.cfg = cfg or {}
        # Bumped on every re-scan. The browser caches frames by URL and the
        # key counter restarts at a1, so without this a reload would hand
        # out a link that still resolves to the previous picture.
        self.generation = int(generation or 0)
        body_cfg = str(self.cfg.get("face_body_dir") or "").strip()
        if body_cfg:
            self.dir = (body_cfg if os.path.isabs(body_cfg)
                        else os.path.join(base_dir, body_cfg))
        else:
            preferred = os.path.join(base_dir, "AdamBody")
            self.dir = (preferred if os.path.isdir(preferred)
                        else os.path.join(base_dir, "FireSepianHead"))
        if not os.path.isdir(self.dir):
            self.dir = os.path.join(base_dir, "AdamLegionApple")
        mood_cfg = str(self.cfg.get("face_mood_dir") or "").strip()
        self.mood_dir = mood_cfg or os.path.join(base_dir, "sepianfacemood")
        self._files = {}
        self._by_path = {}
        self._counter = 0
        self._base_size = None
        # Source art is 1380x752 RGBA (~1.8 MB a frame). The page draws it
        # at a few hundred pixels, so frames are scaled once and kept,
        # otherwise a 12-frame animation would ship ~30 MB over the wire.
        self._scaled = {}
        self.manifest = self._build()

    def _url(self, path):
        key = self._by_path.get(path)
        if key is None:
            self._counter += 1
            key = f"a{self._counter}"
            self._files[key] = path
            self._by_path[path] = key
        # A replaced base keeps the same filename and key. Include its
        # mtime/size so a browser cannot reuse the previous image after a
        # server restart with generation=0.
        try:
            stat = os.stat(path)
            stamp = f"{stat.st_mtime_ns}-{stat.st_size}"
        except OSError:
            stamp = "0-0"
        return (f"/api/face/asset?k={key}&w=880&v={self.generation}-{stamp}")

    @staticmethod
    def _images(folder):
        try:
            names = [n for n in os.listdir(folder)
                     if os.path.splitext(n)[1].lower() in FACE_ASSET_EXTS
                     and os.path.isfile(os.path.join(folder, n))]
        except OSError:
            return []
        return [os.path.join(folder, n)
                for n in sorted(names, key=_natural_key)]

    def _here(self, name):
        path = os.path.join(self.dir, name)
        return path if os.path.isfile(path) else ""

    def _compatible(self, path):
        """True when an overlay shares the body's aspect ratio.

        The Tk head and the portrait web body are different art boards;
        stacking a wide head frame over a tall body looks like a second
        character. A missing/odd image is skipped rather than guessed at.
        """
        if not self._base_size:
            return True
        try:
            with Image.open(path) as im:
                width, height = im.size
            base_w, base_h = self._base_size
            return (height > 0 and base_h > 0 and
                    abs(width / height - base_w / base_h) <= 0.02)
        except Exception:
            return False

    def _build(self):
        manifest = {"base": {}, "base_variants": [], "gaze": {}, "head": {},
                    "visemes": {}, "turn": {}, "moods": {}, "anims": {},
                    "base_anims": [], "combo_bases": {},
                    "combo_durations": {}, "combo_viseme_offsets": {},
                    "combo_stills": [], "combo_once": [], "blink": "",
                    "teleport": [],
                    "size": [1380, 752], "dir": os.path.basename(self.dir)}
        # base.png is the preferred resting body, but it is optional. If it
        # is absent, promote base1.png/base2.png so the portrait still has
        # a base for overlays instead of an empty manifest.
        base_files = []
        for path in self._images(self.dir):
            stem = os.path.splitext(os.path.basename(path))[0]
            if stem.lower() == "base" or (
                    stem.lower().startswith("base") and stem[4:].isdigit()):
                base_files.append(path)
        if not base_files:
            return manifest
        base_path = next(
            (p for p in base_files
             if os.path.splitext(os.path.basename(p))[0].lower() == "base"),
            base_files[0])
        try:
            with Image.open(base_path) as im:
                manifest["size"] = list(im.size)
                self._base_size = tuple(im.size)
        except Exception:
            self._base_size = None
        manifest["base"]["center"] = self._url(base_path)
        # Every other full-body frame with the primary's art board is an
        # alternate resting body; the browser swaps among them by turn.
        base_variants = [manifest["base"]["center"]]
        for path in base_files:
            if os.path.normpath(path) == os.path.normpath(base_path):
                continue
            if self._compatible(path):
                base_variants.append(self._url(path))
        manifest["base_variants"] = base_variants
        # Full-frame teleport bodies use the same canvas but are not resting
        # variants; the stage plays them only during a room change.
        for name in ("teleportA.png", "teleport.png"):
            path = self._here(name)
            if path and self._compatible(path):
                manifest["teleport"].append(self._url(path))
        for variant, name in (("left", "lookleft.png"),
                              ("right", "lookright.png")):
            path = self._here(name)
            if path:
                manifest["base"][variant] = self._url(path)
        for gaze, name in self.GAZE_ASSETS.items():
            path = self._here(name)
            if path:
                manifest["gaze"][gaze] = self._url(path)
        for gaze, name in self.HEAD_ASSETS.items():
            path = self._here(name)
            if path:
                manifest["head"][gaze] = self._url(path)
        for viseme, names in self.VISEME_ASSETS.items():
            for name in names:
                path = self._here(name)
                if path:
                    manifest["visemes"][viseme] = self._url(path)
                    break
        blink = self._here("eyes_closed.png")
        if blink:
            manifest["blink"] = self._url(blink)
        turn = self._here("lookright.png")
        if turn:
            for stage in (1, 2, 3):
                manifest["turn"][str(stage)] = self._url(turn)
        for path in self._images(self.mood_dir):
            stem = os.path.splitext(os.path.basename(path))[0].lower()
            # The Tk head and the portrait web body use different art
            # boards. A same-named picture in the active body folder is the
            # web version of that mood; the legacy picture stays untouched
            # for the Tk head. `wink` uses this to share one command name.
            portrait = self._here(f"{stem}.png")
            if portrait and self._compatible(portrait):
                path = portrait
            elif not self._compatible(path):
                continue
            manifest["moods"][stem] = self._url(path)
        try:
            for entry in sorted(os.listdir(self.mood_dir)):
                sub = os.path.join(self.mood_dir, entry)
                if not os.path.isdir(sub):
                    continue
                paths = self._images(sub)
                combo_path = os.path.join(sub, "combo.json")
                combo = {}
                if os.path.isfile(combo_path):
                    try:
                        with open(combo_path, "r", encoding="utf-8") as f:
                            combo = json.load(f)
                    except (OSError, ValueError):
                        combo = {}
                    if not isinstance(combo, dict):
                        combo = {}

                # A combo can name a full-body base to hold under its
                # frames. wave/ uses this for the bodywave torso/legs while
                # the arm frames are painted above it.
                base_path = ""
                base_name = str(combo.get("base") or "").strip()
                if base_name:
                    candidate = os.path.normpath(os.path.join(sub, base_name))
                    if (os.path.dirname(candidate) == os.path.normpath(sub)
                            and os.path.isfile(candidate)
                            and self._compatible(candidate)):
                        base_path = candidate
                if base_path:
                    paths = [p for p in paths
                             if os.path.normpath(p) != base_path]

                frames = [self._url(p) for p in paths
                          if self._compatible(p)]
                if not frames:
                    continue
                key = entry.lower()
                manifest["anims"][key] = frames
                if base_path:
                    manifest["combo_bases"][key] = self._url(base_path)
                # A combo animation swaps the bottom body frame instead of
                # floating a second torso over it. The marker keeps the
                # distinction in the art folder, where the frames live.
                if os.path.isfile(combo_path):
                    manifest["base_anims"].append(key)
                    duration = combo.get("duration")
                    if duration not in (None, ""):
                        try:
                            seconds = float(duration)
                        except (TypeError, ValueError):
                            seconds = 0.0
                        if seconds > 0:
                            manifest["combo_durations"][key] = seconds
                    offset = combo.get("viseme_offset")
                    if isinstance(offset, (list, tuple)) and len(offset) >= 2:
                        try:
                            dx, dy = float(offset[0]), float(offset[1])
                        except (TypeError, ValueError):
                            pass
                        else:
                            manifest["combo_viseme_offsets"][key] = [dx, dy]
                    if combo.get("still"):
                        manifest["combo_stills"].append(key)
                    if combo.get("once"):
                        manifest["combo_once"].append(key)
        except OSError:
            pass
        return manifest

    def asset_path(self, key):
        return self._files.get(str(key or ""))

    def has_face(self):
        return bool(self.manifest.get("base"))

    def asset_bytes(self, key, width=0):
        """(bytes, mime) for one frame, downscaled on first request."""
        path = self.asset_path(key)
        if not path:
            return None, None
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        width = int(width or 0)
        if width <= 0 or not PIL_AVAILABLE:
            try:
                with open(path, "rb") as f:
                    return f.read(), mime
            except OSError:
                return None, None
        cache_key = (path, width)
        cached = self._scaled.get(cache_key)
        if cached is not None:
            return cached
        try:
            with Image.open(path) as im:
                im = im.convert("RGBA")
                height = max(1, round(width * im.height / im.width))
                im = im.resize((width, height), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                try:
                    # WebP is ~12x smaller than PNG for this art (64 KB vs
                    # 792 KB at 880px), which is what makes 12 fps lip
                    # sync cheap enough to animate at all.
                    im.save(buf, "WEBP", quality=82, method=4)
                    out_mime = "image/webp"
                except Exception:
                    buf = io.BytesIO()
                    im.save(buf, "PNG", optimize=True)
                    out_mime = "image/png"
            data = buf.getvalue()
        except Exception as e:
            print(f"[WEB] could not scale face frame {path}: {e}", flush=True)
            return None, None
        self._scaled[cache_key] = (data, out_mime)
        return data, out_mime


class WebHead:
    """The face, as state instead of PhotoImages.

    VisualHead bakes a pile of PIL layers onto a Tk canvas. The browser
    draws its own face from this state, so all that has to survive are the
    transitions the rest of the app drives: state (IDLE/THINKING/SPEAKING/
    LISTENING), gaze zone, mood overlay and lip-sync windows.
    """

    GAZE_OFFSETS = {
        "center": (0, 0),
        "middleleft": (-4, 1),
        "middleright": (4, 1),
        "left": (-8, 2),
        "right": (8, 2),
    }

    def __init__(self, cfg=None, publish=None):
        self.cfg = cfg or {}
        self._publish = publish or (lambda _e: None)
        self._lock = threading.RLock()
        self.state = "IDLE"
        self.gaze = "center"
        self._mood = None
        self._mood_until = None
        self._anim = None
        self._anim_until = None
        self.face_assets = None
        self._tts_text = ""
        self._lip_until = 0.0
        self._lip_active = False
        self._viseme_seq = []
        self._viseme_start = 0.0
        self._tool_wait = False
        self._last_sent = None
        self._last_sent_at = 0.0

    # -- state the app sets --------------------------------------------------
    def set_state(self, state):
        with self._lock:
            self.state = state or "IDLE"
        self.publish(force=True)

    def set_gaze(self, gaze):
        if gaze not in self.GAZE_OFFSETS:
            gaze = "center"
        with self._lock:
            self.gaze = gaze
        self.publish(force=True)

    def set_mood(self, name, duration=None):
        if not name:
            return False
        key = str(name).strip().lower()
        assets = getattr(self, "face_assets", None)
        if assets is not None and key not in (assets.manifest.get("moods") or {}):
            return False
        try:
            dur = float(duration) if duration not in (None, "") else 0.0
        except (TypeError, ValueError):
            dur = 0.0
        with self._lock:
            self._mood = key
            self._mood_until = (time.time() + dur) if dur > 0 else None
            self._anim = None
            self._anim_until = None
        print(f"[HEAD] Mood: {key}", flush=True)
        self.publish(force=True)
        return True

    def clear_mood(self):
        with self._lock:
            self._mood = None
            self._mood_until = None
        self.publish(force=True)

    def set_anim(self, name, duration=None):
        """Play a folder sequence.

        A base combo (a folder carrying combo.json) replaces or overlays
        the body frame, so it defaults to one short run rather than a 30 s
        overlay loop.
        An ordinary overlay animation keeps the old 30 s default.
        """
        if not name:
            return False
        key = str(name).strip().rstrip("/").lower()
        assets = getattr(self, "face_assets", None)
        anims = (assets.manifest.get("anims") or {}) if assets else {}
        if assets is not None and key not in anims:
            return False
        try:
            dur = float(duration) if duration not in (None, "") else 0.0
        except (TypeError, ValueError):
            dur = 0.0
        base_anims = (assets.manifest.get("base_anims") or []) if assets else []
        combo_durations = ((assets.manifest.get("combo_durations") or {})
                           if assets else {})
        if dur <= 0:
            default = combo_durations.get(key)
            if default in (None, ""):
                default = 3.0 if key in base_anims else 30.0
            dur = float(default)
        with self._lock:
            self._anim = key
            self._anim_until = time.time() + dur
            self._mood = None
            self._mood_until = None
        print(f"[HEAD] Animation: {key} ({dur:.1f}s)", flush=True)
        self.publish(force=True)
        return True

    def clear_anim(self):
        with self._lock:
            self._anim = None
            self._anim_until = None
        self.publish(force=True)

    def anim_key_now(self, now=None):
        with self._lock:
            key, until = self._anim, self._anim_until
        if key is None:
            return None
        if until is not None and (now if now is not None else time.time()) >= until:
            self.clear_anim()
            return None
        return key

    def mood_key_now(self, now=None):
        with self._lock:
            key, until = self._mood, self._mood_until
        if key is None:
            return None
        if until is not None and (now if now is not None else time.time()) >= until:
            self.clear_mood()
            return None
        return key

    def mood_names(self):
        assets = getattr(self, "face_assets", None)
        if assets is None:
            return []
        return sorted((assets.manifest.get("moods") or {}).keys())

    def anim_names(self):
        assets = getattr(self, "face_assets", None)
        if assets is None:
            return []
        return sorted((assets.manifest.get("anims") or {}).keys())

    def anim_state(self, now=None):
        return self.anim_key_now(now)

    def anim_frame_count(self, name):
        assets = getattr(self, "face_assets", None)
        if assets is None:
            return 0
        key = str(name or "").strip().rstrip("/").lower()
        return len((assets.manifest.get("anims") or {}).get(key) or [])

    def set_tts_text(self, text):
        with self._lock:
            self._tts_text = text or ""
            try:
                self._viseme_seq = text_to_viseme_sequence(self._tts_text) or []
            except Exception:
                self._viseme_seq = []

    def get_tts_text(self):
        with self._lock:
            return self._tts_text

    def clear_tts_text(self):
        with self._lock:
            self._tts_text = ""

    def begin_tool_wait(self):
        with self._lock:
            self._tool_wait = True
        self.publish(force=True)

    def end_tool_wait(self):
        with self._lock:
            self._tool_wait = False
        self.publish(force=True)

    def tool_anim_frame_index(self, now=None):
        return None

    def start_lip_sync(self, duration_seconds=0.0, playback_start_time=None):
        now = time.time()
        with self._lock:
            self._lip_until = now + max(0.4, float(duration_seconds or 0))
            self._viseme_start = float(playback_start_time or now)
            self._lip_active = True
        self.publish(force=True)

    def stop_lip_sync(self):
        with self._lock:
            self._lip_until = 0.0
            self._lip_active = False
        self.publish(force=True)

    def _current_viseme(self, now):
        """Same walk VisualHead does, against the playback clock."""
        with self._lock:
            seq = list(self._viseme_seq)
            start = self._viseme_start
            active = self._lip_active
        if not active or not seq:
            return None
        position_ms = (now - start) * 1000.0
        if position_ms < 0:
            return None
        cumulative = 0.0
        for viseme, duration in seq:
            cumulative += float(duration or 0)
            if position_ms < cumulative:
                return viseme
        return seq[-1][0]

    def start_link_client(self, message_handler=None):
        # The browser is the display now; there is no remote head to feed.
        return None

    def update_animation(self):
        self.publish()

    # -- state the browser gets ---------------------------------------------
    def snapshot(self):
        now = time.time()
        with self._lock:
            speaking = self.state == "SPEAKING" or now < self._lip_until
            mood = self.mood_key_now(now)
            anim = self.anim_key_now(now)
            viseme = self._current_viseme(now)
            tool_wait = self._tool_wait
            snap = {
                "state": self.state,
                "gaze": self.gaze,
                "mood": mood,
                "anim": anim,
                "speaking": bool(speaking),
                "viseme": viseme,
                "tool_wait": bool(tool_wait),
                "offset": self.GAZE_OFFSETS.get(self.gaze, (0, 0)),
                "tts_chars": len(self._tts_text),
            }
        return snap

    def publish(self, force=False):
        now = time.time()
        if not force and now - self._last_sent_at < 0.1:
            return
        snap = self.snapshot()
        if not force and snap == self._last_sent:
            return
        self._last_sent = snap
        self._last_sent_at = now
        try:
            self._publish({"type": "head", "head": snap})
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Settings model
# ---------------------------------------------------------------------------

SETTINGS_GROUPS = [
    {
        "title": "LLM server and model",
        "keys": ["server_url", "server_type", "model", "request_timeout",
                 "stream_chunk_timeout", "num_ctx", "temperature",
                 "keep_alive", "max_retries", "retry_backoff",
                 "stream_fallback", "suppress_thinking",
                 "show_thinking_to_user", "force_non_streaming",
                 "preload_on_start", "preload_prompt",
                 "max_tool_calls_per_turn"],
        "help": "Where the model is served and how a turn is requested.",
    },
    {
        "title": "Voice input",
        "keys": ["wake_word", "wake_sensitivity", "wake_check_interval",
                 "wake_mode", "wake_ack_tone", "wake_ack_volume",
                 "mic_device", "mic_gain", "energy_threshold",
                 "pause_threshold", "phrase_time_limit_cmd", "sample_rate",
                 "channels", "whisper_model", "whisper_device",
                 "barge_mode", "barge_in_enabled", "echo_suppression",
                 "echo_buffer_seconds"],
        "help": "Wake word, microphone and speech-to-text. 'Listen' in the "
                "composer starts this listener.",
    },
    {
        "title": "Speech output",
        "keys": ["tts_voice", "tts_backend", "tts_debug",
                 "tts_audio_latency_offset"],
        "help": "Spoken replies play on the machine running Sepian. The "
                "browser can read them aloud too (see Display).",
    },
    {
        "title": "Vision and images",
        "keys": ["image_max_size", "image_jpeg_quality",
                 "save_images_in_history", "attach_max_bytes"],
        "help": "Image attachments use the same vision path as the Tk app.",
    },
    {
        "title": "Context and memory",
        "keys": ["enable_context_capping", "max_history_messages",
                 "max_history_chars", "inject_history_into_context",
                 "recent_context_max_messages", "recent_context_max_chars",
                 "auto_recall_enabled", "auto_recall_k",
                 "auto_recall_max_chars", "auto_recall_mode",
                 "auto_recall_tag_only", "embeddings_url",
                 "notebook_max_chars", "dont_forget_max_chars",
                 "log_enabled", "log_max_days"],
        "help": "How much history is sent per turn, and what recall injects.",
    },
    {
        "title": "Identity and Boundary Layer",
        "keys": ["boundary_enabled", "boundary_user",
                 "boundary_require_identity", "boundary_local_face_enabled",
                 "boundary_face_url", "boundary_face_camera"],
        "help": "Sepian answers people it knows. With 'Require a name' on, an "
                "unidentified speaker is asked who they are instead of "
                "getting an answer.",
    },
    {
        "title": "Self-development mode",
        "keys": ["dev_mode_enabled", "dev_allowed_paths",
                 "dev_chat_fallback_enabled"],
        "help": "Lets Sepian propose file edits. Every edit, test run and "
                "restore still waits for your approval in this browser.",
    },
    {
        "title": "Person detector",
        "keys": ["person_detector_enabled", "person_mode"],
        "help": "The OpenCV detector is the heaviest process on this box; "
                "turn it off to free CPU.",
    },
    {
        "title": "Messenger and links",
        "keys": ["video_auto_answer", "peer_relay_enabled"],
        "help": "Messenger calls drive the real messenger.com page in Chrome.",
    },
]

SETTINGS_SELECTS = {
    "server_type": ["ollama", "openai"],
    "tts_backend": ["auto", "paplay", "aplay", "ffplay", "mpg123",
                    "pico2wave"],
    "whisper_device": ["auto", "cpu", "cuda", "cuda:0"],
    "person_mode": ["wake", "follow"],
    "wake_mode": ["acknowledge", "command", "conversation"],
    "wake_ack_tone": ["off", "chime", "soft", "bright"],
    "auto_recall_mode": ["hybrid", "tag"],
}

LIST_KEYS = {"dev_allowed_paths"}


# ---------------------------------------------------------------------------
# Browser voice input: recorded clip -> text
# ---------------------------------------------------------------------------

_STT_LOCK = threading.Lock()
_STT_MODEL = None
_STT_MODEL_KEY = None


def _shared_whisper_model(cfg):
    """Load Whisper once per model/device and share it between presses.

    The listener's own model is preferred when it is already loaded (two
    copies of `base` on CPU is real memory for no gain); this is only the
    fallback for a host whose wake-word listener is off.
    """
    global _STT_MODEL, _STT_MODEL_KEY
    if not WHISPER_AVAILABLE or whisper is None:
        return None
    name = str(cfg.get("whisper_model", "base") or "base")
    device = resolve_whisper_device(cfg.get("whisper_device", "auto"))
    key = (name, device)
    with _STT_LOCK:
        if _STT_MODEL is not None and _STT_MODEL_KEY == key:
            return _STT_MODEL
        try:
            model, actual_device = load_whisper_model(name, device)
        except Exception as e:
            print(f"[WEB] whisper load failed: {e}", flush=True)
            return None
        _STT_MODEL, _STT_MODEL_KEY = model, key
        if actual_device != device:
            print(f"[WEB] whisper using {actual_device} "
                  f"(requested {device})", flush=True)
        return model


def transcribe_audio_bytes(data, cfg, voice_manager=None, timeout=45):
    """Decode a browser recording and transcribe it.

    Browsers hand us WebM/Opus (or Ogg where WebM is unsupported), so the
    clip goes through ffmpeg to 16 kHz mono WAV — the same shape the
    wake-word listener records — and then through Whisper. Module level so
    it can be exercised without building the whole application.
    """
    import shutil
    import subprocess
    import tempfile

    if not data:
        return {"ok": False, "error": "empty recording"}
    if not WHISPER_AVAILABLE or whisper is None:
        return {"ok": False,
                "error": "speech recognition (Whisper) is not available on "
                         "the machine running Sepian"}
    if shutil.which("ffmpeg") is None:
        return {"ok": False, "error": "ffmpeg is needed to decode browser audio"}

    tmpdir = tempfile.mkdtemp(prefix="sepian_voice_")
    try:
        src = os.path.join(tmpdir, "record.bin")
        with open(src, "wb") as fh:
            fh.write(data)
        wav = os.path.join(tmpdir, "record.wav")
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-i", src, "-ac", "1", "-ar", "16000", "-f", "wav", wav],
            capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0 or not os.path.exists(wav):
            detail = (proc.stderr or "").strip().splitlines()
            return {"ok": False,
                    "error": "could not decode the recording"
                             + (f": {detail[-1][:180]}" if detail else "")}

        # A muted or blocked phone microphone still uploads a valid clip that
        # decodes to silence; Whisper then returns "" and the only message
        # would be "nothing recognised". Measure the level so the real cause
        # (muted mic) is named instead of guessed at.
        mean_db = None
        try:
            probe = subprocess.run(
                ["ffmpeg", "-hide_banner", "-nostats", "-i", wav,
                 "-af", "volumedetect", "-f", "null", "-"],
                capture_output=True, text=True, timeout=timeout)
            for line in (probe.stderr or "").splitlines():
                if "mean_volume:" in line:
                    mean_db = float(
                        line.split("mean_volume:", 1)[1].split("dB")[0].strip())
                    break
        except Exception:
            mean_db = None

        model = getattr(voice_manager, "whisper_model", None)
        if model is None:
            model = _shared_whisper_model(cfg)
        if model is None:
            return {"ok": False, "error": "speech recognition is not loaded"}

        try:
            result = model.transcribe(wav, fp16=whisper_fp16(model),
                                      language="en")
        except Exception as e:
            return {"ok": False, "error": f"transcription failed: {e}"}
        text = str(result.get("text", "") or "").strip()
        try:
            text = stt_utils.clean_stt_text(text)
        except Exception:
            pass
        if not text:
            if mean_db is not None and mean_db <= -45:
                return {"ok": False,
                        "error": "the recording was silent "
                                 f"({mean_db:.0f} dB) — the microphone was "
                                 "muted, or another app is holding it"}
            return {"ok": False, "error": "nothing was recognised in that clip"}
        # Use the same lazy speaker model as the hardware microphone while
        # the decoded WAV is still on disk. A failure here is not a failed
        # voice command; it only means this turn has no known speaker.
        speaker = None
        try:
            identify = getattr(voice_manager, "identify_wav", None)
            if identify is not None:
                speaker = identify(wav)
        except Exception as e:
            print(f"[WEB] speaker ID unavailable: {e}", flush=True)
        return {"ok": True, "text": text, "speaker": speaker}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "decoding the recording timed out"}
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _coerce(key, value, default):
    """Turn a JSON value from the browser into the config's own type."""
    if key in LIST_KEYS:
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        return [ln.strip() for ln in str(value or "").splitlines() if ln.strip()]
    if isinstance(default, bool):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if isinstance(default, int) and not isinstance(default, bool):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default
    if isinstance(default, float):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
    if isinstance(default, str):
        return "" if value is None else str(value)
    return value


# ---------------------------------------------------------------------------
# The bridge
# ---------------------------------------------------------------------------

class WebBridge:
    """Web implementations of the Tk-facing members of `SepianApp`."""

    # ---- lifecycle --------------------------------------------------------
    def _web_init(self, hub):
        self.hub = hub
        self._web_lock = threading.RLock()
        self._transcript = []
        self._transcript_id = 0
        self._stream_item = None
        self._stream_tag = None
        self._status_text = "Ready"
        self._pending_approvals = {}
        self._pending_choices = {}
        self._term_master_fd = None
        self._term_proc = None
        self._term_cmd = ""
        self._term_busy = False

    def publish(self, event):
        try:
            self.hub.publish(event)
        except Exception as e:
            print(f"[WEB] publish failed: {e}", flush=True)

    # ---- view construction ------------------------------------------------
    def _setup_theme(self):
        self.bg = "#0d1220"
        self.panel = "#0a0f1c"
        self.user_col = "#ff9aa2"
        self.ai_col = "#9fd0ff"
        self.sys_col = "#ffd27a"
        self.fg = "#eef2ff"
        self.font_chat = None

    def _build_ui(self):
        # Widget stand-ins. Anything the shared code reads as a value gets a
        # shim; anything it only styles gets a no-op.
        self.input_entry = _EntryShim()
        self.chat = _ChatSink(self)
        self.main_pane = _WidgetShim()
        self.left_panel = _WidgetShim()
        self.right_panel = _WidgetShim()
        self.status_label = _WidgetShim()
        self.head_canvas = _WidgetShim()
        self._bottom_frame = _WidgetShim()
        self._image_preview_frame = _WidgetShim()
        self._image_preview_label = _WidgetShim()
        self._image_preview_caption = _WidgetShim()
        self._pending_btn = _WidgetShim()
        self._barge_mode_btn = _WidgetShim()
        self._dev_mode_btn = _WidgetShim()
        self._restart_hint_label = _WidgetShim()

        self._terminal_chat_var = _VarShim(bool(self.cfg.get("terminal_chat", False)))
        _pm = str(self.cfg.get("person_mode", "wake") or "wake").lower()
        self._person_mode_var = _VarShim("wake" if _pm != "follow" else "follow")
        self._person_det_var = _VarShim(
            bool(self.cfg.get("person_detector_enabled", True)))
        self._video_auto_var = _VarShim(
            bool(self.cfg.get("video_auto_answer", False)))
        self._var_qs_dev = _VarShim(bool(self.cfg.get("dev_mode_enabled", False)))

        self.head = WebHead(self.cfg, self.publish)
        try:
            self.face_assets = FaceAssets(BASE_DIR, self.cfg)
        except Exception as e:
            print(f"[WEB] face art unavailable: {e}", flush=True)
            self.face_assets = None
        self.head.face_assets = self.face_assets
        self._refresh_pending_badge()
        self.publish({"type": "flags", "flags": self._web_flags()})

    def reload_face_assets(self):
        """Re-scan the face art folders without a restart.

        The manifest is built once at boot, so a picture or animation folder
        copied in afterwards stays invisible. Rebuilding it is only a
        listdir plus an attribute swap (no image is read here — frames are
        still scaled lazily), so this runs inline and reports what it found.
        """
        old = getattr(self, "face_assets", None)
        generation = getattr(old, "generation", 0) + 1
        try:
            assets = FaceAssets(BASE_DIR, self.cfg, generation=generation)
        except Exception as e:
            print(f"[WEB] face art reload failed: {e}", flush=True)
            return {"ok": False, "error": str(e)}
        self.face_assets = assets
        self.head.face_assets = assets
        # The system prompt lists FaceMoodPlugin's current commands. Rebuild
        # it here so a newly copied picture is callable immediately, not
        # only after the next restart.
        rebuild_prompt = getattr(self, "_rebuild_system_prompt", None)
        if callable(rebuild_prompt):
            rebuild_prompt()
        manifest = assets.manifest
        moods = len(manifest.get("moods") or {})
        anims = manifest.get("anims") or {}
        frames = sum(len(v) for v in anims.values())
        message = (f"Face art reloaded: {moods} pictures, {len(anims)} "
                   f"animations ({frames} frames).")
        print(f"[WEB] {message}", flush=True)
        self.publish({"type": "face", "face": manifest})
        return {"ok": True, "message": message, "moods": moods,
                "anims": len(anims), "frames": frames}

    def _setup_emotion_ui(self):
        return None

    def _update_emotion_visuals(self):
        if getattr(self, "_shutting_down", False):
            return
        try:
            state = self.emotion_engine.get_current_state()
            self.publish({"type": "mood", "mood": {
                k: float(state.get(k, 0.0)) for k in
                ("stability", "valence", "arousal", "curiosity", "trust")
            }})
        except Exception as e:
            print(f"[WEB] mood publish failed: {e}", flush=True)
        try:
            self.master.after(500, self._update_emotion_visuals)
        except Exception:
            pass

    def _web_flags(self):
        try:
            source, name = self.boundary.identity_state()
        except Exception:
            source, name = "", ""
        return {
            "terminal_chat": bool(self.terminal_chat),
            "barge_mode": bool(self.barge_mode),
            "barge_in_enabled": bool(self.cfg.get("barge_in_enabled", False)),
            "dev_mode": bool(self.cfg.get("dev_mode_enabled", False)),
            "person_detector": bool(self.cfg.get("person_detector_enabled", True)),
            "person_mode": str(self.cfg.get("person_mode", "wake")),
            "video_auto": bool(self.cfg.get("video_auto_answer", False)),
            "wake_word": self.cfg.get("wake_word", ""),
            "identity": name,
            "identity_source": source,
            "require_identity": bool(self.cfg.get("boundary_require_identity", True)),
            "model": self.cfg.get("model", ""),
            "server_url": self.cfg.get("server_url", ""),
        }

    # ---- transcript -------------------------------------------------------
    def _add_item(self, sender, text, tag, **extra):
        text = "" if text is None else str(text)
        with self._web_lock:
            self._transcript_id += 1
            item = {"id": self._transcript_id, "sender": sender or "System",
                    "text": text, "tag": tag, "ts": time.time()}
            item.update(extra)
            self._transcript.append(item)
            if len(self._transcript) > 600:
                self._transcript = self._transcript[-500:]
            # A fresh block of text ends any open streaming answer.
            self._stream_item = None
            self._stream_tag = None
        self.publish({"type": "chat", "item": item})
        return item

    def _stream(self, text, tag, sender):
        if not text:
            return
        with self._web_lock:
            if self._stream_item is None or self._stream_tag != tag:
                self._transcript_id += 1
                item = {"id": self._transcript_id, "sender": sender,
                        "text": "", "tag": tag, "ts": time.time(),
                        "streaming": True}
                self._transcript.append(item)
                self._stream_item = item
                self._stream_tag = tag
                self.publish({"type": "chat", "item": item})
            item = self._stream_item
            item["text"] = (item.get("text") or "") + text
        self.publish({"type": "stream", "id": item["id"], "text": text,
                      "tag": tag})

    # ---- display ----------------------------------------------------------
    def _display(self, sender, msg, system=False):
        if self._shutting_down:
            return
        tag = "system" if system else ("user" if sender == "User" else "ai")
        if sender in ("Adam -> Eva", "Eva"):
            tag = "system"
        self._add_item(sender, msg, tag)

    def _display_chunk(self, text):
        """Append streamed text, then flush it to the browser.

        The buffer is the shared code's contract: `_display_chunk` fills it
        and `_flush_chunks` drains it. Draining must actually *emit* — an
        earlier version cleared it, so every streamed reply disappeared.
        """
        if self._shutting_down:
            return
        self._chunk_buffer = (getattr(self, "_chunk_buffer", "") or "") + (text or "")
        self._flush_chunks()

    def _flush_chunks(self):
        buffered = getattr(self, "_chunk_buffer", "") or ""
        self._chunk_buffer = ""
        self._chunk_flush_id = None
        if buffered and not self._shutting_down:
            self._stream(buffered, "ai", "Sepian")
        self._flush_thinking()
        self._flush_internal()

    def _display_thinking_chunk(self, text):
        if self._shutting_down:
            return
        self._thinking_buffer = (getattr(self, "_thinking_buffer", "") or "") + (text or "")
        self._flush_thinking()

    def _flush_thinking(self):
        buffered = getattr(self, "_thinking_buffer", "") or ""
        self._thinking_buffer = ""
        self._thinking_flush_id = None
        if buffered and not self._shutting_down:
            self._stream(buffered, "thinking", "Thinking")

    def _display_internal_chunk(self, text):
        if self._shutting_down:
            return
        self._internal_buffer = (getattr(self, "_internal_buffer", "") or "") + (text or "")
        self._flush_internal()

    def _flush_internal(self):
        buffered = (getattr(self, "_internal_buffer", "") or "").strip()
        self._internal_buffer = ""
        self._internal_flush_id = None
        if buffered and not self._shutting_down:
            self._stream(buffered, "internal", "Internal")

    def _display_terminal(self, line):
        if self._shutting_down:
            return
        self._add_item("Terminal", line, "terminal")

    def _display_user_with_image(self, text, img):
        extra = {}
        if PIL_AVAILABLE and img is not None:
            try:
                thumb = img.copy()
                thumb.thumbnail((220, 220))
                buf = io.BytesIO()
                thumb.convert("RGB").save(buf, format="JPEG", quality=80)
                extra["img"] = ("data:image/jpeg;base64,"
                                + base64.b64encode(buf.getvalue()).decode("ascii"))
            except Exception as e:
                print(f"[WEB] thumbnail failed: {e}", flush=True)
        self._add_item("User", text or "(image attached)", "user", **extra)

    def _show_generated_image(self, path, prompt="", edited=False, caption=""):
        """Put a plugin-generated, camera, or locally edited image in chat.

        `buildItem` already knows how to render an `img` field. The extra
        `img_large` flag lets generated art use more of the panel than a
        normal attachment thumbnail. Camera snapshots pass an explicit
        caption so they are not labelled as generated art.
        """
        if self._shutting_down:
            return
        prefix = "Edited image: " if edited else "Generated image: "
        label = (str(caption).strip()[:240] if caption else
                 (prefix + str(prompt).strip()[:240]
                  if prompt else ("Edited image" if edited else "Generated image")))
        if not PIL_AVAILABLE:
            self._add_item("Adam", f"{label} (saved at {path})", "system")
            return
        try:
            with Image.open(path) as source:
                source.load()
                thumb = source.copy()
            thumb.thumbnail((720, 720))
            buf = io.BytesIO()
            thumb.convert("RGB").save(buf, format="JPEG", quality=88)
            data_uri = ("data:image/jpeg;base64,"
                        + base64.b64encode(buf.getvalue()).decode("ascii"))
            self._add_item("Adam", label, "ai", img=data_uri,
                           img_large=True, image_path=path)
        except Exception as e:
            print(f"[WEB] generated image display failed: {e}", flush=True)
            self._add_item("Adam", f"{label} (saved at {path})", "system")

    def _set_status(self, text):
        if self._shutting_down:
            return
        self._status_text = str(text or "")
        self.publish({"type": "status", "text": self._status_text})

    def _set_head_state(self, state):
        try:
            self.head.set_state(state)
        except Exception:
            pass

    def web_tts_clip(self, key):
        """(bytes, mime) for one reply clip, or (None, None)."""
        return getattr(self, "_web_tts_clips", {}).get(key) or (None, None)

    def _web_tts_clip(self, text):
        """The reply as the host's offline TTS says it, for this device.

        The Tk app plays speech through paplay on the machine; a phone
        listening there hears the computer's speakers over the room. Making
        the same espeak-ng audio available over HTTP lets the page play it
        on whatever device is looking at it.
        """
        try:
            audio_file, _duration = self.tts._generate_audio(text)
        except Exception as e:
            print(f"[WEB] tts clip failed: {e}", flush=True)
            return None
        if not audio_file:
            return None
        try:
            with open(audio_file, "rb") as fh:
                data = fh.read()
        except Exception as e:
            print(f"[WEB] tts clip unreadable: {e}", flush=True)
            return None
        finally:
            try:
                os.unlink(audio_file)
            except Exception:
                pass
        mime = "audio/mpeg" if audio_file.endswith(".mp3") else "audio/wav"
        return data, mime

    def _speak_reply(self, full):
        # Give the browser the full sentence so it can read it aloud with
        # its own speech engine when the user asks it to.
        if full:
            event = {"type": "speak", "text": full}
            clip = self._web_tts_clip(full)
            if clip:
                import uuid
                key = uuid.uuid4().hex[:16]
                clips = getattr(self, "_web_tts_clips", None)
                if clips is None:
                    clips = self._web_tts_clips = {}
                clips[key] = clip
                while len(clips) > 8:            # keep the last few replies
                    clips.pop(next(iter(clips)))
                event["url"] = f"/api/tts?k={key}"
                event["mime"] = clip[1]
                print(f"[WEB] tts clip: {len(clip[0])} bytes as {clip[1]}"
                      f" -> {event['url']}", flush=True)
            self.publish(event)
        super()._speak_reply(full)

    def _bind_push_to_talk(self):
        # The browser owns the keyboard now; these are wired in app.js.
        self._ptt_bound = True

    # Push-to-talk, driven by the browser's Ctrl+Shift+Space. Mirrors the
    # Tk binding: pressing interrupts anything speaking, releasing records
    # one utterance and sends it.
    def _ptt_down(self):
        try:
            if self.voice is not None and self.voice._tts_active.is_set():
                self._interrupt()
            self._set_status("Listening — release to send")
        except Exception as e:
            print(f"[WEB] ptt down failed: {e}", flush=True)

    def _ptt_up(self):
        self._set_status("Listening...")
        self._after(300, self._capture_and_send_ptt)

    # ---- approvals --------------------------------------------------------
    def _approval_dto(self, entry):
        p = entry.get("payload") or {}
        kind = p.get("kind", "")
        dto = {"id": entry["id"], "owner": entry["owner"],
               "created": entry.get("created", time.time())}
        if entry["owner"] == "shell":
            sticky_on = False
            sticky_secs = 300
            try:
                shell = self.plugin_manager.get_plugin("ApprovedShellPlugin")
                if shell is not None:
                    sticky_on = bool(shell.config.get("sticky_enabled", False))
                    sticky_secs = int(shell.config.get("sticky_window_seconds", 300))
            except Exception:
                pass
            dto.update({
                "kind": "shell", "cmd": p.get("cmd", ""),
                "cwd": p.get("cwd") or "(default)",
                "timeout": p.get("timeout", "?"),
                "reason": p.get("reason", ""),
                "sticky_enabled": sticky_on,
                "sticky_seconds": sticky_secs,
            })
            return dto
        body = ""
        if kind in ("propose_edit", "approve_edit"):
            body = p.get("diff", "(no diff)")
        elif kind == "propose_new_file":
            body = (f"# NEW FILE: {p.get('path', '?')}\n\n"
                    + (p.get("new_text") or ""))
        elif kind == "run_test":
            argv = p.get("argv") or []
            body = " ".join(argv) if argv else p.get("cmd", "")
        elif kind == "snapshot_restore":
            body = "\n".join(p.get("files") or []) or "(empty)"
        elif kind == "desktop_input":
            body = p.get("cmd", "")
        elif kind == "homo_coder":
            body = "Open this file in HoMo Coder:\n" + str(p.get("path", "?"))
        elif kind == "homo_vision":
            body = "Play this media in HoMo Vision:\n" + str(p.get("path", "?"))
        elif kind == "homo_tunes":
            track = p.get("track") if isinstance(p.get("track"), dict) else {}
            label = " — ".join(str(part) for part in (
                track.get("title"), track.get("artist")) if part)
            body = "Play this song in HoMo Tunes:\n" + (label or "(unknown track)")
            if track.get("preview"):
                body += "\n\nThis is a 30-second iTunes preview."
        dto.update({
            "kind": kind or "dev", "path": p.get("path", ""),
            "track": p.get("track") if isinstance(p.get("track"), dict) else {},
            "edit_id": p.get("edit_id", ""),
            "rationale": p.get("rationale", ""),
            "cmd": p.get("cmd", ""), "cwd": p.get("cwd", ""),
            "timeout": p.get("timeout", "?"),
            "snapshot": p.get("snapshot", ""),
            "files": p.get("files") or [],
            "body": body,
            "warn_running_script": bool(
                kind in ("propose_edit", "approve_edit")
                and str(p.get("path", "")).endswith("sepianai.py")),
        })
        return dto

    def _web_approval(self, payload, owner):
        """Block the caller until the browser answers — like the Tk modal.

        Deliberately not run through `master.after`: the caller may already
        be the scheduler thread, and scheduling a blocking modal from there
        is the deadlock the Tk version had to be rewritten to avoid.
        """
        aid = uuid.uuid4().hex[:8]
        entry = {"id": aid, "owner": owner, "payload": payload,
                 "event": threading.Event(), "decision": None,
                 "created": time.time()}
        with self._web_lock:
            self._pending_approvals[aid] = entry
        self.publish({"type": "approval", "approval": self._approval_dto(entry)})
        self._refresh_pending_badge()
        while not entry["event"].wait(1.0):
            if getattr(self, "_shutting_down", False):
                with self._web_lock:
                    self._pending_approvals.pop(aid, None)
                self.publish({"type": "approval_done", "id": aid,
                              "decision": "deny"})
                return {"ok": False, "decision": "deny",
                        "error": "shutting down"}
        with self._web_lock:
            self._pending_approvals.pop(aid, None)
        decision = entry.get("decision") or "deny"
        if decision == "sticky" and entry["owner"] != "shell":
            decision = "approve"
        self.publish({"type": "approval_done", "id": aid, "decision": decision})
        self._display("System", f"Approval {aid}: {decision}.", system=True)
        self._refresh_pending_badge()
        return {"ok": decision in ("approve", "sticky"), "decision": decision}

    def resolve_approval(self, aid, decision):
        with self._web_lock:
            entry = self._pending_approvals.get(aid)
        if entry is None:
            return False
        if decision not in ("approve", "deny", "sticky"):
            decision = "deny"
        entry["decision"] = decision
        entry["event"].set()
        return True

    def _shell_approval_request(self, payload):
        # Desktop input uses the browser's generic approval dialog, not the
        # sticky shell path: every pointer or key action needs fresh consent.
        owner = "shell" if payload.get("kind") == "shell_command" else "dev"
        return self._web_approval(payload, owner)

    def _dev_approval_request(self, payload):
        return self._web_approval(payload, "dev")

    def _approval_modal_visible(self):
        with self._web_lock:
            return "visible" if self._pending_approvals else "none"

    def _raise_pending_modal(self):
        with self._web_lock:
            entries = list(self._pending_approvals.values())
        if not entries:
            self._say("No approval modal to raise.")
            return
        newest = max(entries, key=lambda e: e.get("created", 0))
        self.publish({"type": "approval", "approval": self._approval_dto(newest)})
        self._say("Approval raised — approve or deny it in the dialog.")

    def _pending_button_label(self):
        n_dev = self._count_pending_dev()
        n_shell = self._count_pending_shell()
        with self._web_lock:
            n_wait = len(self._pending_approvals)
        total = n_dev + n_shell
        if n_wait:
            return f"Pending: ⚠ {n_wait} awaiting you"
        if total <= 0:
            return "Pending: 0"
        parts = []
        if n_dev:
            parts.append(f"{n_dev} edit")
        if n_shell:
            parts.append(f"{n_shell} sticky")
        return f"Pending: {total} ({' + '.join(parts)})"

    def _refresh_pending_badge(self):
        if getattr(self, "_shutting_down", False):
            return
        try:
            label = self._pending_button_label()
            n_total = self._count_pending_dev() + self._count_pending_shell()
            with self._web_lock:
                n_wait = len(self._pending_approvals)
            self.publish({"type": "pending", "label": label, "total": n_total,
                          "awaiting": n_wait,
                          "modal": "visible" if n_wait else "none"})
        except Exception:
            pass
        try:
            self.master.after(1500, self._refresh_pending_badge)
        except Exception:
            pass

    def pending_snapshot(self):
        dev = []
        try:
            if self._dev_plugin is not None and self._dev_plugin.enabled:
                r = self._dev_plugin.execute("list_pending", {})
                if isinstance(r, dict):
                    dev = r.get("pending") or []
        except Exception as e:
            print(f"[WEB] list_pending failed: {e}", flush=True)
        shell = {}
        try:
            plug = self.plugin_manager.get_plugin("ApprovedShellPlugin")
            if plug is not None:
                shell = plug.list_sticky() or {}
        except Exception:
            pass
        with self._web_lock:
            waiting = [self._approval_dto(e)
                       for e in self._pending_approvals.values()]
        return {"dev": dev, "shell": shell, "waiting": waiting,
                "label": self._pending_button_label()}

    def _show_pending_approvals(self):
        if self._shutting_down:
            return
        snap = self.pending_snapshot()
        if not (snap["dev"] or snap["shell"] or snap["waiting"]):
            self._say("No pending approvals.")
            return
        self.publish({"type": "pending_dialog", "pending": snap})

    def decide_dev_pending(self, edit_id, decision):
        try:
            if self._dev_plugin is None:
                return {"ok": False, "error": "SelfDevPlugin not loaded"}
            cmd = "apply_pending" if decision == "approve" else "reject_edit"
            res = self._dev_plugin.execute(cmd, {"edit_id": edit_id})
            self._display("System", f"Pending edit {edit_id}: {cmd} -> {res}",
                          system=True)
            self._refresh_pending_badge()
            self.publish({"type": "pending_dialog", "pending": self.pending_snapshot()})
            return {"ok": True, "result": res}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def clear_shell_pending(self):
        try:
            plug = self.plugin_manager.get_plugin("ApprovedShellPlugin")
            if plug is None:
                return {"ok": False, "error": "ApprovedShellPlugin not loaded"}
            n = plug.clear_sticky()
            self._say(f"Cleared {n} sticky shell approval(s).")
            self._refresh_pending_badge()
            self.publish({"type": "pending_dialog", "pending": self.pending_snapshot()})
            return {"ok": True, "cleared": n}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _shell_quick_list(self):
        super()._shell_quick_list()
        self._refresh_pending_badge()

    # ---- chat input -------------------------------------------------------
    def submit_text(self, text):
        """Feed the browser's text through the real `_send` path."""
        if getattr(self, "_shutting_down", False):
            return
        turn = self.turn_state()
        if turn["active"]:
            # `_send` would silently drop this. Say why, and how to recover.
            age = int(turn.get("age_seconds") or 0)
            self._display(
                "System",
                f"A turn is already running ({age}s). If that is wrong, use "
                f"Menu -> Reset stuck turn.", system=True)
            self.publish({"type": "turn", "turn": turn})
            return
        self._web_turn_started = time.time()
        self.input_entry.set(text or "")
        self._send()

    # ---- turn health ------------------------------------------------------
    def _turn_limit(self):
        try:
            return (float(self.cfg.get("request_timeout", 90))
                    + float(self.cfg.get("stream_chunk_timeout", 60)) + 60.0)
        except Exception:
            return 240.0

    def turn_state(self):
        active = bool(getattr(self, "_turn_active", False))
        started = float(getattr(self, "_web_turn_started", 0) or 0)
        if not active:
            self._web_turn_started = 0
            started = 0.0
        elif not started:
            started = self._web_turn_started = time.time()
        age = (time.time() - started) if active else 0.0
        return {"active": active, "age_seconds": round(age, 1),
                "stuck": bool(active and age > self._turn_limit()),
                "limit_seconds": self._turn_limit()}

    def reset_turn(self):
        """Escape hatch for a wedged turn: stop it and reopen the input.

        A turn can hang on a stalled stream, and the shared `_send` then
        refuses every new message — the app looks dead while the model is
        fine. This clears the flag the same way a finished turn would.
        """
        print("[WEB] turn reset requested", flush=True)
        try:
            self.cancel_event.set()
        except Exception:
            pass
        try:
            if self.tts is not None:
                self.tts.stop()
        except Exception:
            pass
        self._turn_active = False
        self._web_turn_started = 0
        self._empty_replies = 0
        self._claim_retry_used = 0
        self._relay_followup = False
        self._set_status("Ready")
        self._set_head_state("IDLE")
        self._display("System", "Stopped the running turn. You can send again.",
                      system=True)
        self.publish({"type": "turn", "turn": self.turn_state()})
        return {"ok": True}

    def diagnostics(self):
        voice = getattr(self, "voice", None)
        return {
            "turn": self.turn_state(),
            "status": self._status_text,
            "model": self.cfg.get("model"),
            "server_url": self.cfg.get("server_url"),
            "voice_running": bool(getattr(voice, "running", False)),
            "voice_mode": getattr(voice, "mode", None),
            "voice_whisper": bool(getattr(voice, "whisper_model", None)),
            "tts_backend": getattr(getattr(self, "tts", None),
                                   "_active_backend", None),
            "whisper_available": bool(WHISPER_AVAILABLE),
            "approvals_waiting": len(self._pending_approvals),
            "shutting_down": bool(getattr(self, "_shutting_down", False)),
        }

    def clear_chat(self):
        with self._web_lock:
            self._transcript = []
            self._transcript_id = 0
            self._stream_item = None
        self.messages = []
        self._chat_image_refs = []
        self._pending_image = None
        self._pending_files = []
        self._last_user_image_b64 = None
        self._save_chat_history()
        self.publish({"type": "clear"})
        self.publish({"type": "attachments", "attachments": []})
        self._say("Chat cleared.")

    def _clear_chat(self):
        self.clear_chat()

    # ---- attachments ------------------------------------------------------
    def _attach_from_file(self):
        self.publish({"type": "need_file"})

    def _on_ctrl_v(self, event=None):
        self.publish({"type": "need_file", "clipboard": True})
        return None

    def _update_attach_preview(self):
        items = []
        if self._pending_image is not None:
            try:
                w, h = self._pending_image.size
                items.append({"name": f"Image ({w}x{h})", "size": 0,
                              "kind": "image"})
            except Exception:
                items.append({"name": "Image", "size": 0, "kind": "image"})
        for f in self._pending_files:
            items.append({"name": f.get("name", "file"),
                          "size": f.get("size", 0),
                          "truncated": bool(f.get("truncated")),
                          "kind": "file"})
        self.publish({"type": "attachments", "attachments": items})

    def _set_pending_image(self, img):
        if not PIL_AVAILABLE or img is None:
            return
        self._pending_image = img
        self._update_attach_preview()

    def _clear_pending_image(self):
        self._pending_image = None
        self._pending_image_thumb = None
        self._pending_files = []
        self._update_attach_preview()

    def attach_upload(self, name, data):
        """A file chosen in the browser: write it out, reuse `_attach_one`.

        The temp file keeps the browser's filename because `_attach_one`
        and `_append_text_file` label the attachment from `basename(path)`
        — a `sepian_attach_xxx` name would reach the model instead.
        """
        import shutil
        import tempfile
        tmpdir = None
        try:
            tmpdir = tempfile.mkdtemp(prefix="sepian_attach_")
            base = os.path.basename(name or "upload.bin") or "upload.bin"
            path = os.path.join(tmpdir, base)
            with open(path, "wb") as f:
                f.write(data)
            self._attach_one(path)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}
        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)

    def attach_image_b64(self, data_b64):
        if not PIL_AVAILABLE:
            return {"ok": False, "error": "Pillow not installed"}
        try:
            raw = base64.b64decode(data_b64.split(",")[-1])
            img = Image.open(io.BytesIO(raw))
            img.load()
            self._set_pending_image(img)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- terminal ---------------------------------------------------------
    def _run_terminal_line(self, line):
        # Batch command: the inherited implementation is Tk-free and reports
        # through _display_terminal, so run it off the pump thread.
        threading.Thread(
            target=super(WebBridge, self)._run_terminal_line,
            args=(line,), daemon=True).start()

    def _run_interactive_terminal(self, line):
        self.terminal_run(line)

    def terminal_run(self, line):
        cmd = line[2:].strip() if line.startswith("T>") else line.strip()
        if not cmd:
            return {"ok": False, "error": "empty command"}
        if self._term_proc is not None and self._term_proc.poll() is None:
            return {"ok": False, "error": "a terminal session is already open"}
        try:
            master_fd, slave_fd = pty.openpty()
            proc = subprocess.Popen(
                ["/bin/bash", "-lc", cmd],
                stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
                cwd=os.getcwd(), env=os.environ.copy(),
                start_new_session=True, close_fds=True)
            os.close(slave_fd)
        except Exception as e:
            self._display("System", f"Could not open terminal: {e}", system=True)
            return {"ok": False, "error": str(e)}
        self._term_proc = proc
        self._term_master_fd = master_fd
        self._term_cmd = f"T> {cmd}"
        self.publish({"type": "terminal", "op": "start", "cmd": cmd})
        self._display_terminal(f"$ {cmd}")
        threading.Thread(target=self._term_reader, args=(proc, master_fd),
                         daemon=True).start()
        return {"ok": True}

    def _term_reader(self, proc, fd):
        while True:
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                break
            self.publish({"type": "terminal", "op": "data",
                          "data": data.decode("utf-8", "replace")})
        try:
            rc = proc.wait(timeout=5)
        except Exception:
            rc = -1
        try:
            os.close(fd)
        except OSError:
            pass
        self._term_proc = None
        self._term_master_fd = None
        cmd, self._term_cmd = self._term_cmd, ""
        self.publish({"type": "terminal", "op": "exit", "code": rc})
        self._display_terminal(f"[interactive session ended: exit code {rc}]")
        try:
            self.messages.append({
                "role": "user",
                "content": (f"{cmd}\n[terminal result]\n"
                            "[interactive session: ran in the web terminal; "
                            f"live output is not captured] exit code {rc}")})
            self._save_chat_history()
        except Exception:
            pass
        self._refresh_pending_badge()

    def terminal_input(self, data):
        fd = self._term_master_fd
        if fd is None:
            return {"ok": False, "error": "no terminal open"}
        try:
            os.write(fd, data.encode("utf-8", "replace"))
            return {"ok": True}
        except OSError as e:
            return {"ok": False, "error": str(e)}

    def terminal_resize(self, cols, rows):
        fd = self._term_master_fd
        if fd is None:
            return {"ok": False}
        try:
            import fcntl
            import struct
            import termios
            cols = max(20, min(int(cols), 400))
            rows = max(5, min(int(rows), 200))
            fcntl.ioctl(fd, termios.TIOCSWINSZ,
                        struct.pack("HHHH", rows, cols, 0, 0))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def kill_terminal(self):
        try:
            if self._term_proc is not None and self._term_proc.poll() is None:
                self._term_proc.terminate()
        except Exception:
            pass
        return {"ok": True}

    def _kill_terminal(self):
        self.kill_terminal()

    # ---- video call dialogs ----------------------------------------------
    def _video_pane_geometry(self):
        return None

    def _video_pane_show(self):
        return None

    def _video_pane_hide(self):
        return None

    def _video_contacts_dialog(self, contacts, pick_cb):
        rid = uuid.uuid4().hex[:8]
        with self._web_lock:
            self._pending_choices[rid] = {"kind": "contacts",
                                          "contacts": contacts,
                                          "cb": pick_cb}
        self.publish({"type": "contacts", "req": rid,
                      "contacts": [{"name": (c.get("name") or c.get("url") or "?"),
                                    "url": c.get("url", "")} for c in contacts]})

    def _video_confirm_call(self, name, cb):
        rid = uuid.uuid4().hex[:8]
        with self._web_lock:
            self._pending_choices[rid] = {"kind": "confirm", "name": name,
                                          "cb": cb}
        self.publish({"type": "confirm_call", "req": rid, "name": name})

    def pick_contact(self, rid, index):
        with self._web_lock:
            entry = self._pending_choices.pop(rid, None)
        if not entry:
            return {"ok": False, "error": "expired"}
        contacts = entry.get("contacts") or []
        try:
            contact = contacts[int(index)]
        except Exception:
            return {"ok": False, "error": "no such contact"}
        self._after(0, entry["cb"], contact)
        return {"ok": True}

    def confirm_call(self, rid, ok):
        with self._web_lock:
            entry = self._pending_choices.pop(rid, None)
        if not entry:
            return {"ok": False, "error": "expired"}
        if ok:
            self._after(0, entry["cb"])
        else:
            self._after(0, self._display, "System",
                        f"Call to {entry.get('name', 'contact')} cancelled.",
                        True)
        return {"ok": True}

    # ---- settings ---------------------------------------------------------
    def settings_snapshot(self):
        cfg = {}
        for group in SETTINGS_GROUPS:
            for key in group["keys"]:
                if key in self.cfg:
                    cfg[key] = self.cfg[key]
                elif key in DEFAULT_CONFIG:
                    cfg[key] = DEFAULT_CONFIG[key]
        return {
            "groups": SETTINGS_GROUPS,
            "selects": SETTINGS_SELECTS,
            "config": cfg,
            "defaults": {k: DEFAULT_CONFIG[k] for k in DEFAULT_CONFIG},
            "mic_devices": self._mic_devices(),
            "identity": self._web_flags(),
        }

    @staticmethod
    def _mic_devices():
        if os.environ.get("SEPIAN_SKIP_AUDIO_ENUM") == "1":
            return ["default"]
        try:
            names = _safe_enumerate_microphones()
            return names or ["default"]
        except Exception:
            return ["default"]

    def apply_settings(self, incoming):
        if not isinstance(incoming, dict):
            return {"ok": False, "error": "bad payload"}
        # Identity is the one required field, checked before anything is
        # written — same rule as the Tk dialog.
        name = str(incoming.get("boundary_user", self.cfg.get("boundary_user", ""))).strip()
        require = incoming.get("boundary_require_identity",
                               self.cfg.get("boundary_require_identity", True))
        require = (str(require).lower() in ("1", "true", "yes", "on")
                   if isinstance(require, str) else bool(require))
        if require and not name:
            return {"ok": False,
                    "error": ("A name is required. Sepian answers people it "
                              "knows — type your name, or untick 'Require a "
                              "name' to allow strangers.")}
        clean = {}
        for key, value in incoming.items():
            default = DEFAULT_CONFIG.get(key, self.cfg.get(key))
            clean[key] = _coerce(key, value, default)
        clean["boundary_user"] = name
        clean["boundary_require_identity"] = require
        if "dev_allowed_paths" in clean and not clean["dev_allowed_paths"]:
            clean["dev_allowed_paths"] = ["/home/davel/Sepian-Unified-Workspace"]

        dev_before = bool(self.cfg.get("dev_mode_enabled", False))
        self.cfg.update(clean)
        self._save_config()

        # Live-apply the members the running app holds copies of.
        try:
            self.server_url = self.cfg.get("server_url", self.server_url)
            self.model_name = self.cfg.get("model", self.model_name)
            self.server_type = self.cfg.get("server_type", self.server_type)
            self.wake_word = self.cfg.get("wake_word", self.wake_word)
        except Exception:
            pass
        try:
            if self.tts is not None:
                self.tts.voice = self.cfg.get("tts_voice", getattr(self.tts, "voice", ""))
        except Exception:
            pass
        try:
            if self.voice is not None:
                self.voice._mic_device = self.cfg.get("mic_device", "default")
                self.voice._energy_threshold = int(
                    self.cfg.get("energy_threshold", 300))
        except Exception:
            pass
        try:
            if self._dev_plugin is not None:
                self._dev_plugin.enabled = bool(self.cfg.get("dev_mode_enabled", False))
                if hasattr(self._dev_plugin, "set_config"):
                    self._dev_plugin.set_config(
                        {"allowed_paths": self.cfg.get("dev_allowed_paths") or []})
        except Exception as e:
            print(f"[WEB] dev plugin apply failed: {e}", flush=True)
        if bool(self.cfg.get("dev_mode_enabled", False)) != dev_before:
            try:
                self._rebuild_dev_workflow_prompt()
            except Exception:
                pass
        try:
            self._var_qs_dev.set(bool(self.cfg.get("dev_mode_enabled", False)))
            self._terminal_chat_var.set(bool(self.cfg.get("terminal_chat", False)))
            self._person_det_var.set(bool(self.cfg.get("person_detector_enabled", True)))
            self._person_mode_var.set(str(self.cfg.get("person_mode", "wake")))
            self._video_auto_var.set(bool(self.cfg.get("video_auto_answer", False)))
        except Exception:
            pass
        self.barge_mode = bool(self.cfg.get("barge_mode", self.barge_mode))
        barge_in = bool(self.cfg.get("barge_in_enabled", False))
        # apply_settings used to update only self.barge_mode; the live
        # VoiceManager and AecVadPlugin kept their old flags, so turning
        # Barge off in Settings left the wake worker armed. Push both
        # switches to both consumers, and update the toolbar label.
        try:
            if getattr(self, "voice", None) is not None:
                self.voice.barge_mode = self.barge_mode
                self.voice._barge_in_enabled = barge_in
            _pm = getattr(self, "plugin_manager", None)
            _aec = _pm.get_plugin("AecVadPlugin") if _pm is not None else None
            if _aec is not None:
                _aec.barge_wake_check = self.barge_mode and barge_in
            _barge_on = self.barge_mode and barge_in
            self._barge_mode_btn.config(
                text="Barge: " + ("On" if _barge_on else "Off"),
                state=("normal" if barge_in else "disabled"))
        except Exception as e:
            print(f"[WEB] barge settings apply failed: {e}", flush=True)
        print(f"[Sepian] Barge mode {'enabled' if self.barge_mode else 'disabled'} "
              f"(settings; barge-in {'enabled' if barge_in else 'disabled'})",
              flush=True)
        self.terminal_chat = bool(self.cfg.get("terminal_chat", self.terminal_chat))
        self.publish({"type": "flags", "flags": self._web_flags()})
        self.publish({"type": "settings_saved",
                      "settings": self.settings_snapshot()})
        self._say("Settings saved.")
        return {"ok": True}

    # ---- voice input from the browser ------------------------------------
    def transcribe_voice(self, data, direct=True):
        """A clip recorded in the page becomes a spoken turn.

        It goes through `_on_command`, the same entry point the wake-word
        listener uses, so the boundary gate, the transcript, the peer relay
        and the reply path are identical to real speech. ``direct=False``
        is the continuous phone-conversation mode: the Conversation
        Supervisor decides whether the utterance was addressed to Adam.
        """
        if getattr(self, "_shutting_down", False):
            return {"ok": False, "error": "shutting down"}
        if self._turn_active:
            return {"ok": False,
                    "error": "a reply is still running — wait for it to finish"}
        label = "push-to-talk" if direct else "conversation"
        print(f"[WEB] voice clip ({label}): {len(data)} bytes", flush=True)
        result = transcribe_audio_bytes(
            data, self.cfg, getattr(self, "voice", None))
        result["direct"] = bool(direct)
        if result.get("ok"):
            print(f"[WEB] voice ({label}): {result['text'][:90]!r}",
                  flush=True)
            # Pass an empty dict on no match, not None: None means "use the
            # hardware result" to _on_command, which would be stale here.
            self._after(0, self._on_command, result["text"],
                        result.get("speaker") or {}, direct)
        else:
            print(f"[WEB] voice failed ({label}): {result.get('error')}",
                  flush=True)
        return result

    def _show_settings(self):
        self.publish({"type": "open_settings",
                      "settings": self.settings_snapshot()})

    def _save_settings(self):
        self.server_url = self.cfg.get("server_url", getattr(self, "server_url", ""))
        self.wake_word = self.cfg.get("wake_word", getattr(self, "wake_word", ""))
        self._save_config()
        self._say("Settings saved.")

    def _toggle_dev_mode_quick(self):
        super()._toggle_dev_mode_quick()
        try:
            self._var_qs_dev.set(bool(self.cfg.get("dev_mode_enabled", False)))
        except Exception:
            pass
        self.publish({"type": "flags", "flags": self._web_flags()})

    def _toggle_terminal_chat(self):
        super()._toggle_terminal_chat()
        self.publish({"type": "flags", "flags": self._web_flags()})

    def _toggle_barge_mode(self):
        super()._toggle_barge_mode()
        self.publish({"type": "flags", "flags": self._web_flags()})

    def _toggle_person_detector(self):
        super()._toggle_person_detector()
        self.publish({"type": "flags", "flags": self._web_flags()})

    def _set_person_mode(self, mode):
        super()._set_person_mode(mode)
        self.publish({"type": "flags", "flags": self._web_flags()})

    def _toggle_video_auto_answer(self):
        super()._toggle_video_auto_answer()
        self.publish({"type": "flags", "flags": self._web_flags()})

    # ---- setup wizard -----------------------------------------------------
    def _check_connectivity_and_setup(self):
        if self._shutting_down:
            return
        url = self.server_url
        try:
            ok, msg = test_server_connection(
                url, self.server_type, options=self.cfg)
        except Exception as e:
            ok, msg = False, str(e)
        if ok:
            self._display(
                "System",
                f"Sepian ready. Server: {self.server_type} @ {self.server_url}",
                system=True)
            self._set_status("Ready")
            self.publish({"type": "setup", "open": False})
            self.publish({"type": "flags", "flags": self._web_flags()})
            return
        print(f"[Sepian] Server unreachable at {url}: {msg}", flush=True)
        self._set_status("Server unreachable — setup wizard is open")
        self._show_setup_wizard(reason=msg, attempted_url=url)

    def _show_setup_wizard(self, reason="", attempted_url=""):
        if self._shutting_down:
            return
        self.publish({"type": "setup", "open": True, "reason": reason,
                      "url": attempted_url or self.cfg.get("server_url", ""),
                      "server_type": self.cfg.get("server_type", "ollama"),
                      "mic": self.cfg.get("mic_device", "default"),
                      "mic_devices": self._mic_devices(),
                      "types": ["ollama", "openai"]})

    def setup_test(self, url, server_type):
        try:
            ok, msg = test_server_connection(
                url, server_type, options=self.cfg)
        except Exception as e:
            ok, msg = False, str(e)
        return {"ok": bool(ok), "message": str(msg)}

    def setup_scan(self):
        try:
            found = _scan_for_ollama(timeout_per_host=0.4)
        except Exception as e:
            return {"ok": False, "error": str(e), "found": []}
        if found:
            return {"ok": True, "found": found,
                    "message": f"Found: {found[0]}  (also: {', '.join(found[1:3])})"}
        return {"ok": True, "found": [],
                "message": ("No Ollama server found on the local network. "
                            "Enter the URL manually if your server is elsewhere.")}

    def setup_apply(self, url, server_type, mic):
        self.cfg["server_url"] = (url or "").strip() or self.cfg["server_url"]
        self.cfg["server_type"] = (server_type or "ollama").strip()
        self.cfg["mic_device"] = (mic or "default").strip() or "default"
        self.server_url = self.cfg["server_url"]
        self.server_type = self.cfg["server_type"]
        if self.voice is not None:
            try:
                self.voice._mic_device = self.cfg["mic_device"]
            except Exception:
                pass
        self._save_config()
        self._display(
            "System",
            f"Sepian ready. Server: {self.server_type} @ {self.server_url}",
            system=True)
        self._set_status("Ready")
        self.publish({"type": "setup", "open": False})
        self.publish({"type": "flags", "flags": self._web_flags()})
        return {"ok": True}

    def setup_skip(self):
        self._display(
            "System",
            f"Setup skipped. Server still set to {self.server_url}. "
            "You can change it later in Settings.",
            system=True)
        self._set_status("Setup skipped — server unreachable")
        self.publish({"type": "setup", "open": False})
        return {"ok": True}

    # ---- boundary ---------------------------------------------------------
    def boundary_snapshot(self):
        text = ""
        try:
            text = self.boundary.snapshot()
        except Exception as e:
            text = f"(boundary unavailable: {e})"
        try:
            source, name = self.boundary.identity_state()
        except Exception:
            source, name = "", ""
        return {"text": text, "name": name, "source": source,
                "flags": self._web_flags()}

    def _show_boundary(self):
        snap = self.boundary_snapshot()
        self.publish({"type": "boundary", "boundary": snap})
        if not snap["name"]:
            self._say("Nobody is identified. Set your name in Settings, or "
                      "claim it here.")
        else:
            self._say(f"You are {snap['name']}. Trust map written to "
                      "social_affinity.json.")

    def _whoami(self, name):
        name = (name or "").strip()
        if not name:
            return {"ok": False, "error": "a name is required"}
        try:
            claimed = self.boundary.identify(name)
            self.cfg["boundary_user"] = claimed
            self._save_config()
        except Exception as e:
            return {"ok": False, "error": str(e)}
        self._say(f"Alright, {claimed}. I will answer you.")
        self.publish({"type": "flags", "flags": self._web_flags()})
        self.publish({"type": "boundary", "boundary": self.boundary_snapshot()})
        return {"ok": True, "name": claimed}

    def _pardon(self, name=""):
        try:
            self.boundary.clear_refusals(name or None)
        except Exception as e:
            return {"ok": False, "error": str(e)}
        who = name or "everyone"
        self._say(f"Forgiven. {who} may speak again.")
        self.publish({"type": "boundary", "boundary": self.boundary_snapshot()})
        return {"ok": True}

    # ---- process ----------------------------------------------------------
    def _dev_restart(self):
        script = os.path.join(BASE_DIR, "sepian_web.py")
        try:
            subprocess.Popen(
                [sys.executable, script] + sys.argv[1:],
                cwd=BASE_DIR, start_new_session=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL)
            self._display("System",
                          "Relaunched Sepian (web). Exiting current process.",
                          system=True)
            self._after(300, self._on_close)
        except Exception as e:
            self._display("System", f"Failed to relaunch: {e}", system=True)

    def _on_close(self):
        if getattr(self, "_web_closing", False):
            return
        self._web_closing = True
        # Release any approval waiting on a browser that just went away.
        with self._web_lock:
            for entry in self._pending_approvals.values():
                entry["decision"] = "deny"
                entry["event"].set()
            self._pending_approvals.clear()
        try:
            super()._on_close()
        except Exception as e:
            print(f"[WEB] close error: {e}", flush=True)
        try:
            self.hub.close()
        except Exception:
            pass

    # ---- state for the browser -------------------------------------------
    def snapshot(self):
        with self._web_lock:
            transcript = list(self._transcript)
        return {
            "transcript": transcript,
            "status": self._status_text,
            "head": self.head.snapshot() if hasattr(self, "head") else {},
            "face": (self.face_assets.manifest
                     if getattr(self, "face_assets", None) else {}),
            "flags": self._web_flags(),
            "pending": {"label": self._pending_button_label()},
            "approvals": [self._approval_dto(e)
                          for e in self._pending_approvals.values()],
        }


class SepianWebApp(WebBridge, AppApproval, AppVoice, AppLLM, AppConsole,
                   AppUI, AppCore):
    """`SepianApp` with a browser instead of Tk for a view."""

    def __init__(self, hub):
        # Plugins check this before installing Tk menus or Tk timers; WebRoot
        # has neither, and retrying a missing menubar would spin the scheduler.
        self.web_ui = True
        self._web_init(hub)
        self.root = WebRoot()
        AppCore.__init__(self, self.root)
