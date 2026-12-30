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
import re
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
from sepian_turn_session import NO_ORIGIN
import sepian_web_accounts as web_accounts
from sepian_audio import _safe_enumerate_microphones, get_audio_duration
from sepian_defaults import DEFAULT_CONFIG
from sepian_env import (BASE_DIR, PIL_AVAILABLE, WHISPER_AVAILABLE,
                        Image, load_whisper_model, resolve_whisper_device,
                        whisper, whisper_fp16)
from sepian_head import _natural_key
from sepian_text import find_guest_name
from sepian_tts import contains_wake_word, text_to_viseme_sequence
import stt_utils
from sepian_llm import _scan_for_ollama, test_server_connection

try:
    from sepian_env import CHAT_HISTORY_FILE
except Exception:                                    # pragma: no cover
    CHAT_HISTORY_FILE = None


# The local uncensored model, used by the Quick Settings "Uncensored Model"
# toggle. The toggle changes Adam's main model only; the Supervisor keeps its
# own model.
UNCENSORED_MODEL = ("aiconjured/Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-"
                    "MTP-GGUF-NVFP4:latest")
UNCENSORED_MODEL_URL = "http://127.0.0.1:11434"


def uncensored_model_on(cfg):
    """True when the main model is the local uncensored Qwen model."""
    cfg = cfg if isinstance(cfg, dict) else {}
    model = str(cfg.get("model") or "").strip()
    url = str(cfg.get("server_url") or "").strip().rstrip("/").lower()
    return model == UNCENSORED_MODEL and url == UNCENSORED_MODEL_URL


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
        "S": ("mouth-wide.png", "ee.png"),
        "SH": ("mouth-funnel.png", "chjsh.png"),
        "TH": ("mouth-l.png", "th.png"),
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
    # Expression frames drawn for this portrait board. The pictures in
    # sepianfacemood/ are head-only art on the wide Tk canvas, so the moods
    # they name were dropped here; these are full frames of the body's own
    # board and are what set_mood() validates a name against.
    EXPRESSION_FILES = ("happy", "sad", "angry", "surprised", "stressed",
                        "shrug", "excited", "uncertain", "sarcastic",
                        "singing", "wink")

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
        manifest = {"base": {}, "base_variants": [], "base_idle": {},
                    "gaze": {}, "head": {},
                    "visemes": {}, "mood_visemes": {}, "turn": {},
                    "moods": {}, "anims": {},
                    "base_anims": [], "combo_bases": {},
                    "combo_durations": {}, "combo_viseme_offsets": {},
                    "combo_stills": [], "combo_once": [],
                    "combo_holds": [], "kit": {}, "blink": "",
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
        # In-place breathing twins: a rest body pairs with a near-identical
        # frame whose arms sit a little differently (base.png with
        # base_idle.png, base1.png with base1_idle.png, and so on). The
        # browser cross-fades the two so Adam moves while he stands still.
        for path in base_files:
            stem = os.path.splitext(os.path.basename(path))[0]
            twin = self._here(f"{stem}_idle.png")
            if twin and self._compatible(twin):
                manifest["base_idle"][self._url(path)] = self._url(twin)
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
        # Per-mood mouths: the mood's own head with each viseme. A mood
        # picture carries a whole face, so the shared mouth frame cannot go
        # over it. With these the mood stays on screen while the lips move.
        mouth_shapes = {}
        for viseme, names in self.VISEME_ASSETS.items():
            for name in names:
                if name.startswith("mouth-") and name.endswith(".png"):
                    mouth_shapes[viseme] = name[len("mouth-"):-len(".png")]
                    break
        for mood in self.EXPRESSION_FILES:
            found = {}
            for viseme, shape in mouth_shapes.items():
                path = self._here(f"mouth-{shape}-{mood}.png")
                if path and self._compatible(path):
                    found[viseme] = self._url(path)
            if found:
                manifest["mood_visemes"][mood] = found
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
        # Expression frames shipped in the body folder. A sepianfacemood
        # picture of the same name already won above, so these fill the gaps
        # (happy/sad never had a file at all).
        for name in self.EXPRESSION_FILES:
            path = self._here(f"{name}.png")
            if path and self._compatible(path):
                manifest["moods"].setdefault(name, self._url(path))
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
                    # A worn kit pose stays until a take-off command, not
                    # until a timer runs out.
                    if combo.get("hold"):
                        manifest["combo_holds"].append(key)
        except OSError:
            pass
        # The kit is four transparent layers on the same board: one picture
        # per item, laid over any body or mood by the page.
        for key, name in (("hat", "kit_hat.png"), ("coat", "kit_coat.png"),
                          ("keys", "kit_keys.png"),
                          ("staff", "kit_staff.png")):
            path = self._here(name)
            if path:
                manifest["kit"][key] = self._url(path)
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

    # A one-picture expression (a mood with no frames) holds this long.
    # Ten seconds shows the face and then lets it fall back to rest.
    MOOD_HOLD_S = 10.0

    GAZE_OFFSETS = {
        "center": (0, 0),
        "middleleft": (-4, 1),
        "middleright": (4, 1),
        "left": (-8, 2),
        "right": (8, 2),
    }

    # When set by the app, held props survive a server restart.
    STAGE_FILE = ""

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
        # The last held kit pose. A mood or one-shot animation replaces it
        # for its run; this is put back afterwards unless a take-off or
        # clear ends the kit.
        self._worn_anim = None
        # Cartoon stage: a moving background behind the body and a looping
        # body motion. These are stage settings, not expressions, so a new
        # turn or a mood does not clear them; the tools set and stop them.
        self._scene = None
        self._scene_speed = 1.0
        self._scene_until = None
        self._motion = None
        self._motion_speed = 1.0
        self._motion_frames = 24
        self._motion_until = None
        # The cartoon cast: three side characters that are NOT on stage by
        # default. Only a tool call puts them there, moves them and gives
        # them lines. The page draws them on their own canvas and plays the
        # script; the head holds the state so a reload keeps the same show.
        self._cast = []
        self._cast_place = {}
        self._leash = True
        # Adam can step out of a cartoon, so only the other characters act.
        self._adam = True
        self._script = []
        self._script_id = 0
        self._script_until = None
        # True for a show started by a chat turn: the page hides that
        # turn's written reply. False for a show started by a page button.
        self._script_hold = True
        # Stage faces and props set by the standalone tools. A script
        # carries its own `feel` and `item` per step; these hold the rest,
        # so a reload keeps the face and the prop where they were.
        self._feel = {}
        self._feel_until = {}
        self._items = []
        # Prop and character pictures Adam made: name -> {name,url,prompt}.
        # These are assets, not stage state, so clear does not drop them.
        self._custom_props = {}
        self._custom_chars = {}
        # Tables that hold props: one per place, with a style name. A prop
        # with the holder "table" sits on the table of that place.
        self._tables = {}
        # The kitchen stage: a sink that runs water, a stove with lit
        # burners and an oven whose door opens for baking. These belong to
        # the "kitchen" scene and are stage settings, like the tables.
        self._kitchen = {
            "sink": False,
            "stove": False,
            "oven": False,      # True while the oven door is open
            "baking": False,
            "bake_until": None,
            "bake_seconds": 0.0,
            "wash_until": None,
        }
        # A chalkboard for lessons. It is its own DOM panel over the stage,
        # so the writing stays sharp and readable. The page also shows the
        # current question and answer there while a script waits.
        self._board = {"title": "", "lines": [], "visible": False}
        # Cartoon mode: the stage fills the page width and the chat panel
        # steps aside. Kept here so every open page agrees.
        self._wide = False
        self.equipment = set()
        self._queue = []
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
        # THINKING is also set when the model is asked again after a tool
        # round. Do not drop the face here: a FaceMoodPlugin call made in
        # that round must stay on screen. A new user turn clears it through
        # SepianApp._begin_user_turn -> reset_face_actions().
        with self._lock:
            self.state = state or "IDLE"
        self.publish(force=True)

    def reset_face_actions(self):
        """Stop the current face action and drop the waiting chain.

        Called at the start of a new user turn. The clothes stay on: this
        only ends expressions and actions.
        """
        with self._lock:
            self._queue.clear()
            self._mood = None
            self._mood_until = None
            self._anim = None
            self._anim_until = None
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
        if dur <= 0:
            dur = self.MOOD_HOLD_S
        with self._lock:
            self._mood = key
            self._mood_until = time.time() + dur
            self._anim = None
            self._anim_until = None
            # Last call wins: this face replaces a stage face on Adam,
            # so the browser does not keep painting the older one over it.
            self._feel.pop("adam", None)
            self._feel_until.pop("adam", None)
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
        combo_holds = ((assets.manifest.get("combo_holds") or [])
                       if assets else [])
        if dur <= 0:
            default = combo_durations.get(key)
            if default in (None, ""):
                default = 3.0 if key in base_anims else 30.0
            dur = float(default)
        hold = key in combo_holds
        take_off = key.startswith("take_off_") or key == "put_down_staff"
        with self._lock:
            self._anim = key
            # A hold combo has no end time: the browser keeps the worn kit
            # on until a take-off tool or clear replaces it.
            self._anim_until = None if hold else time.time() + dur
            if hold:
                self._worn_anim = key
            elif take_off:
                self._worn_anim = None
            self._mood = None
            self._mood_until = None
            # Last call wins: this face replaces a stage face on Adam.
            self._feel.pop("adam", None)
            self._feel_until.pop("adam", None)
        print(f"[HEAD] Animation: {key} ({'held' if hold else '%.1fs' % dur})",
              flush=True)
        self.publish(force=True)
        return True

    def clear_anim(self):
        with self._lock:
            self._anim = None
            self._anim_until = None
        self.publish(force=True)

    # -- cartoon stage (moving background and body motion) -------------------
    @staticmethod
    def _rate(value, default=1.0):
        """A speed multiplier the page can use: 0.1 to 4.0."""
        try:
            rate = float(value) if value not in (None, "") else default
        except (TypeError, ValueError):
            rate = default
        return min(4.0, max(0.1, rate))

    @staticmethod
    def _until(duration):
        """End time for a stage setting, or None to keep it until cleared."""
        try:
            seconds = float(duration) if duration not in (None, "") else 0.0
        except (TypeError, ValueError):
            seconds = 0.0
        return time.time() + seconds if seconds > 0 else None

    def set_scene(self, name, speed=None, duration=None):
        """Draw a moving background behind the body.

        The browser paints it on a canvas, so a scene ships no picture:
        `name` is one of the stage scenes, `speed` scales the movement
        (1.0 = normal) and `duration` stops it after that many seconds
        (omit it to keep the scene until clear_scene or another scene).
        """
        key = str(name or "").strip().lower().replace(" ", "_")
        if not key:
            return False
        if key in ("none", "off", "clear", "plain"):
            self.clear_scene()
            return True
        with self._lock:
            self._scene = key
            self._scene_speed = self._rate(speed)
            self._scene_until = self._until(duration)
        print(f"[HEAD] Scene: {key} x{self._scene_speed:g}", flush=True)
        self.publish(force=True)
        return True

    def clear_scene(self):
        with self._lock:
            self._scene = None
            self._scene_until = None
        self.publish(force=True)

    def set_motion(self, name, speed=None, frames=None, duration=None):
        """Loop a body motion: breathing, walking, hopping, dancing...

        `frames` is how many drawn steps the loop uses: 1 is smooth motion
        and 24 is a film-like frame rate. `duration` stops the motion after
        that many seconds (omit it to keep it until clear_motion).
        """
        key = str(name or "").strip().lower().replace(" ", "_")
        if not key:
            return False
        if key in ("none", "off", "clear", "stop"):
            self.clear_motion()
            return True
        try:
            steps = int(round(float(frames))) if frames not in (None, "") else 24
        except (TypeError, ValueError):
            steps = 24
        steps = min(60, max(1, steps))
        with self._lock:
            self._motion = key
            self._motion_speed = self._rate(speed)
            self._motion_frames = steps
            self._motion_until = self._until(duration)
        print(f"[HEAD] Motion: {key} x{self._motion_speed:g} "
              f"({steps} frames)", flush=True)
        self.publish(force=True)
        return True

    def clear_motion(self):
        with self._lock:
            self._motion = None
            self._motion_until = None
        self.publish(force=True)

    # -- cartoon cast (Puff, The Sorceress and Chef Wardo) ------------------
    CAST_NAMES = ("pet", "sorceress", "chef")
    CAST_HOMES = {"pet": "left", "sorceress": "right", "chef": "left"}

    def _cast_known(self, key):
        return key in self.CAST_NAMES or key in self._custom_chars

    def _cast_home(self, name, used=()):
        """Where a character stands when the caller does not pick a place."""
        if name in self.CAST_HOMES:
            return self.CAST_HOMES[name]
        if name in self._custom_chars:
            taken = set(used)
            for place in ("right", "left", "center"):
                if place not in taken:
                    return place
        return "center"

    def _cast_names(self, names):
        """Clean a cast list: known names only, no duplicates, in order."""
        if isinstance(names, str):
            names = names.replace(",", " ").replace(";", " ").split()
        out = []
        for raw in names or []:
            key = str(raw).strip().lower()
            if key.startswith("the "):
                key = key[4:]
            if self._cast_known(key) and key not in out:
                out.append(key)
        return out

    def set_cast(self, names, place=None, leash=None, replace=False):
        """Put side characters on stage. Nothing shows until this is called.

        A call adds to the cast; `replace` clears the others first, which
        is how a one-character scene starts fresh.
        """
        wanted = self._cast_names(names)
        with self._lock:
            if replace:
                self._cast = list(wanted)
            else:
                self._cast = list(self._cast) + [n for n in wanted
                                                 if n not in self._cast]
            places = {k: v for k, v in self._cast_place.items()
                      if k in self._cast}
            for name in wanted:
                if name in self._cast:
                    places.setdefault(name,
                                      self._cast_home(name, places.values()))
            if place and len(wanted) == 1:
                key = str(place).strip().lower()
                if key in ("left", "center", "right", "middle"):
                    places[wanted[0]] = ("center" if key == "middle"
                                         else key)
            self._cast_place = places
            if leash is not None:
                self._leash = bool(leash)
            wanted = list(self._cast)
        print(f"[HEAD] Cast: {', '.join(wanted) or 'empty'}", flush=True)
        self.publish(force=True)
        return list(self._cast)

    def set_adam(self, on=True):
        """Show Adam on stage, or hide him so the others act alone."""
        with self._lock:
            self._adam = bool(on)
        print(f"[HEAD] Adam on stage: {'yes' if self._adam else 'no'}",
              flush=True)
        self.publish(force=True)
        return self._adam

    def dismiss(self, name=None):
        """Take one side character off stage, or all of them.

        An unknown name changes nothing: a typo must not clear the stage.
        """
        key = None if name is None else str(name).strip().lower()
        with self._lock:
            if key is not None and not self._cast_known(key):
                return list(self._cast)
            if key is not None:
                self._cast = [c for c in self._cast if c != key]
                self._cast_place.pop(key, None)
            else:
                self._cast = []
                self._cast_place = {}
                self._adam = True
            # A face or a prop belongs to the actor holding it.
            everyone = tuple(self.CAST_NAMES) + tuple(self._custom_chars)
            for name in (everyone if key is None else (key,)):
                self._feel.pop(name, None)
                self._feel_until.pop(name, None)
            if key is None:
                self._items = []
                self._tables = {}
            else:
                self._items = [it for it in self._items
                               if it["who"] != key]
                if key == "table":
                    self._tables = {}
            # A script with a missing actor is over: stop it in the page.
            self._script = []
            self._script_until = None
            self._script_id += 1
        self.publish(force=True)
        return list(self._cast)

    STEP_DURATIONS = {
        "idle": 1.5, "walk": 1.9, "run": 1.3, "float": 5.0, "hop": 1.3,
        "jump": 1.4, "wave": 1.6, "dance": 2.4, "sit": 2.6,
        "lie": 2.6, "sleep": 4.0, "kneel": 2.2, "crouch": 2.2,
        "stretch": 2.2, "fly": 4.0, "swim": 2.4, "sneak": 2.0,
        "clap": 1.8, "cheer": 1.6, "nod": 1.4, "kick": 1.4,
        "cast": 2.4, "bow": 1.6, "bark": 1.3, "spin": 1.7,
        "stir": 2.6, "add_egg": 2.4, "pour": 2.6,
        "reach": 1.6, "blow": 1.8, "taste": 1.8, "wipe": 2.0,
    }
    SCRIPT_MAX_SECONDS = 900.0     # 15 minutes of cartoon
    STEP_MAX_SECONDS = 60.0        # one scene can hold for a minute

    @classmethod
    def _step_seconds(cls, step):
        """How long one script step runs, matching the page's estimate."""
        try:
            seconds = float(step.get("seconds") or 0)
        except (TypeError, ValueError):
            seconds = 0.0
        if seconds > 0:
            return min(cls.STEP_MAX_SECONDS, max(0.4, seconds))
        base = cls.STEP_DURATIONS.get(str(step.get("do") or "idle"), 1.5)
        # A spoken line needs about 17 characters a second. The old
        # 20-a-second guess cut long lines off before the voice finished.
        return min(cls.STEP_MAX_SECONDS,
                   max(base, 1.2 + len(str(step.get("say") or "")) * 0.07))

    @staticmethod
    def _step_wait(step):
        """How long a quiz step waits for an answer, in seconds."""
        try:
            wait = float(step.get("wait") or 0)
        except (TypeError, ValueError):
            wait = 0.0
        return min(120.0, max(5.0, wait)) if wait > 0 else 90.0

    def play_script(self, steps, hold_reply=True):
        """Run an ordered list of moves and lines on the cast.

        Each step is a plain dict: who (adam/pet/sorceress), do (an
        action), say (a line), to (left/center/right) and seconds. The
        browser plays it; a new script replaces the one running. The
        script expires after its own run time, so a page that connects
        later does not replay a finished show. Set hold_reply to False
        when a page button starts the show, so no chat reply is held.
        """
        clean = [dict(step) for step in steps or []
                 if isinstance(step, dict)]
        if not clean:
            return False
        actors = []
        adam_in_show = False
        for step in clean:
            who = str(step.get("who") or "adam").strip().lower()
            step["who"] = who
            if who == "adam":
                adam_in_show = True
            if self._cast_known(who) and who not in actors:
                actors.append(who)
            # A prop can be in another actor's hand; that actor must join
            # the stage even when every step is Adam's.
            holder = str(step.get("item_who") or step.get("give")
                         or "").strip().lower()
            if holder == "adam":
                adam_in_show = True
            if self._cast_known(holder) and holder not in actors:
                actors.append(holder)
        total = sum(self._step_seconds(step) for step in clean)
        if total > self.SCRIPT_MAX_SECONDS:
            print(f"[HEAD] Script refused: {total:.0f}s is over the limit",
                  flush=True)
            return False
        # A quiz step waits for a person, so the planned run time is not
        # the wall-clock time. Keep the script alive through the answers.
        quizzes = sum(max(20.0, self._step_wait(step) + 20.0)
                      for step in clean
                      if str(step.get("ask") or "").strip())
        hold = total + quizzes
        with self._lock:
            for name in actors:
                if name not in self._cast:
                    self._cast.append(name)
                self._cast_place.setdefault(
                    name, self._cast_home(name, self._cast_place.values()))
            # Adam is on stage only when the show gives him a part: a
            # cartoon with only the other characters leaves him out.
            self._adam = adam_in_show
            self._script = clean
            self._script_hold = bool(hold_reply)
            # The page can stretch a step when a voice line runs longer
            # than the estimate, so keep the show alive a little longer
            # than its planned time.
            self._script_until = time.time() + hold + 20.0
            self._script_id += 1
        print(f"[HEAD] Script: {len(clean)} steps ({total:.0f}s), "
              f"cast {', '.join(self._cast) or 'none'}", flush=True)
        self.publish(force=True)
        return True

    # -- stage faces and props ----------------------------------------------
    STAGE_FEEL_ACTORS = ("adam", "pet", "sorceress", "chef")

    def set_expression(self, who, feel, duration=None):
        """Give one actor a face, or clear it with an empty name."""
        key = str(who or "adam").strip().lower()
        if key not in self.STAGE_FEEL_ACTORS and key not in self._custom_chars:
            return dict(self._feel)
        name = str(feel or "").strip().lower()
        with self._lock:
            if name and key in self.CAST_NAMES + tuple(self._custom_chars) \
                    and key not in self._cast:
                # A face on a side character needs that character on stage.
                self._cast.append(key)
                self._cast_place.setdefault(
                    key, self._cast_home(key, self._cast_place.values()))
            if not name:
                self._feel.pop(key, None)
                self._feel_until.pop(key, None)
            else:
                self._feel[key] = name
                self._feel_until[key] = self._until(duration)
                if key == "adam":
                    # Last call wins: the stage face replaces a running
                    # FaceMoodPlugin face on Adam.
                    self._mood = None
                    self._mood_until = None
                    self._anim = None
                    self._anim_until = None
                    self._queue.clear()
        print(f"[HEAD] Face: {key} {name or 'rest'}", flush=True)
        self.publish(force=True)
        return dict(self._feel)

    def clear_expression(self, who=None):
        with self._lock:
            if who is None:
                self._feel.clear()
                self._feel_until.clear()
            else:
                key = str(who).strip().lower()
                self._feel.pop(key, None)
                self._feel_until.pop(key, None)
        self.publish(force=True)

    def clear_expressions(self):
        self.clear_expression(None)

    # Tables a show can bring out: a plain one, a school desk or a picnic
    # table. One table per place, so a prop can name the table it sits on.
    TABLE_STYLES = ("wood", "school", "picnic")
    TABLE_PLACES = ("left", "center", "right")
    TABLE_SLOTS = 5          # how many props one table holds side by side
    # Stage spots for props and actors, from far left (0.0) to far right
    # (1.0). The page paints the same map, so a step and a prop agree.
    STAGE_SPOTS = {
        "far_left": 0.08, "left": 0.16, "mid_left": 0.32,
        "center": 0.50, "mid_right": 0.68, "right": 0.84,
        "far_right": 0.92,
    }

    @classmethod
    def _table_place(cls, place):
        key = str(place or "center").strip().lower()
        return key if key in cls.TABLE_PLACES else "center"

    @classmethod
    def _stage_place(cls, place):
        key = str(place or "center").strip().lower().replace(" ", "_")
        if key in ("middle", "centre", "mid"):
            key = "center"
        return key if key in cls.STAGE_SPOTS else "center"

    def set_table(self, place="center", style=None):
        """Bring a table out at one place; returns every table showing."""
        where = self._table_place(place)
        key = str(style or "wood").strip().lower()
        if key not in self.TABLE_STYLES:
            key = "wood"
        with self._lock:
            self._tables[where] = key
            tables = dict(self._tables)
        print(f"[HEAD] Table: {key} ({where})", flush=True)
        self.publish(force=True)
        return tables

    def clear_table(self, place=None):
        """Put one table away, or every table, and its props with it."""
        with self._lock:
            if place is None:
                self._tables = {}
                self._items = [it for it in self._items
                               if it["who"] != "table"]
            else:
                where = self._table_place(place)
                self._tables.pop(where, None)
                self._items = [it for it in self._items
                               if not (it["who"] == "table"
                                       and it.get("place") == where)]
            tables = dict(self._tables)
        self.publish(force=True)
        return tables

    # -- the kitchen stage (sink, stove and oven) --------------------------
    KITCHEN_HOLDERS = ("sink", "stove", "oven")
    KITCHEN_SLOTS = {"sink": 3, "stove": 2, "oven": 3}
    BAKE_DEFAULT_SECONDS = 8.0
    WASH_SECONDS = 2.0

    @staticmethod
    def _kitchen_holder(who):
        """The kitchen part a holder name means, or an empty string."""
        key = str(who or "").strip().lower()
        if key in ("faucet", "tap", "basin"):
            return "sink"
        if key in ("hob", "cooktop", "cooker", "burner", "range"):
            return "stove"
        if key in ("sink", "stove", "oven"):
            return key
        return ""

    def _kitchen_finish(self, now):
        """Advance the kitchen timers: washing in the sink and baking."""
        k = self._kitchen
        if k["baking"] and k["bake_until"] is not None \
                and now >= k["bake_until"]:
            k["baking"] = False
            k["bake_until"] = None
            for it in self._items:
                if it.get("who") == "oven":
                    it["baked"] = True
        if not k["sink"]:
            k["wash_until"] = None
        else:
            if k["wash_until"] is not None and now >= k["wash_until"]:
                k["wash_until"] = None
                for it in self._items:
                    if it.get("who") == "sink":
                        it["clean"] = True
            if k["wash_until"] is None and any(
                    it.get("who") == "sink" and not it.get("clean")
                    for it in self._items):
                k["wash_until"] = now + self.WASH_SECONDS

    def _public_kitchen(self, now=None):
        now = time.time() if now is None else now
        k = self._kitchen
        left = 0.0
        if k["baking"] and k["bake_until"] is not None:
            left = max(0.0, k["bake_until"] - now)
        return {"sink": bool(k["sink"]), "stove": bool(k["stove"]),
                "oven": bool(k["oven"]), "baking": bool(k["baking"]),
                "bake_left": round(left, 1),
                "bake_seconds": float(k.get("bake_seconds") or 0.0)}

    def set_kitchen(self, sink=None, stove=None, oven=None, bake=None):
        """Work the kitchen: water in the sink, stove burners, oven door.

        `sink` and `stove` turn the water and the burners on or off.
        `oven` opens (True) or closes (False) the oven door. `bake` true
        starts baking at the default time, a number sets the seconds and
        closes the door first; false stops it.
        """
        now = time.time()
        with self._lock:
            self._kitchen_finish(now)
            k = self._kitchen
            if sink is not None:
                k["sink"] = bool(sink)
                if k["sink"] and any(
                        it.get("who") == "sink" and not it.get("clean")
                        for it in self._items):
                    k["wash_until"] = now + self.WASH_SECONDS
                elif not k["sink"]:
                    k["wash_until"] = None
            if stove is not None:
                k["stove"] = bool(stove)
            if oven is not None:
                k["oven"] = bool(oven)
                if k["oven"] and k["baking"]:
                    # Opening the door lets the heat out: stop baking.
                    k["baking"] = False
                    k["bake_until"] = None
            if bake is not None:
                if bake is True:
                    seconds = self.BAKE_DEFAULT_SECONDS
                elif bake is False or bake in ("", 0, 0.0, "0", "off"):
                    seconds = 0.0
                else:
                    try:
                        seconds = float(bake)
                    except (TypeError, ValueError):
                        seconds = 0.0
                if seconds > 0:
                    k["oven"] = False
                    k["baking"] = True
                    k["bake_seconds"] = min(60.0, max(1.0, seconds))
                    k["bake_until"] = now + k["bake_seconds"]
                else:
                    k["baking"] = False
                    k["bake_until"] = None
            state = self._public_kitchen(now)
        self._save_stage_items()
        print(f"[HEAD] Kitchen: sink={'on' if state['sink'] else 'off'} "
              f"stove={'on' if state['stove'] else 'off'} "
              f"oven={'open' if state['oven'] else 'closed'}"
              f"{' baking' if state['baking'] else ''}", flush=True)
        self.publish(force=True)
        return state

    def clear_kitchen(self):
        """Turn the kitchen off and take its sink, stove and oven props."""
        with self._lock:
            self._kitchen = {
                "sink": False, "stove": False, "oven": False,
                "baking": False, "bake_until": None, "bake_seconds": 0.0,
                "wash_until": None,
            }
            self._items = [it for it in self._items
                           if it.get("who") not in self.KITCHEN_HOLDERS]
            state = self._public_kitchen(time.time())
        self._save_stage_items()
        self.publish(force=True)
        return state

    def _public_items(self):
        out = []
        for it in self._items:
            entry = {"item": it["item"], "who": it["who"],
                     "place": it.get("place", "center"),
                     "slot": int(it.get("slot", 0))}
            if it.get("who") == "sink":
                entry["clean"] = bool(it.get("clean"))
            if it.get("who") == "oven":
                entry["baked"] = bool(it.get("baked"))
            out.append(entry)
        return out

    def set_item(self, item, who="stage", place="center", duration=None):
        """Put one item in an actor's hand, or on the stage."""
        name = str(item or "").strip().lower()
        holder = str(who or "stage").strip().lower()
        if holder in ("desk", "bench"):
            holder = "table"
        kitchen_holder = self._kitchen_holder(holder)
        if kitchen_holder:
            holder = kitchen_holder
        if holder not in ("adam", "stage", "table") \
                and holder not in self.KITCHEN_HOLDERS \
                and not self._cast_known(holder):
            holder = "stage"
        if holder == "table":
            where = self._table_place(place)
        else:
            where = self._stage_place(place)
        with self._lock:
            if name and holder in self.CAST_NAMES + tuple(self._custom_chars) \
                    and holder not in self._cast:
                # An item in a hand needs its actor on stage to hold it.
                self._cast.append(holder)
                self._cast_place.setdefault(
                    holder, self._cast_home(holder, self._cast_place.values()))
            if name:
                # A prop is one object on the stage. Giving it to another
                # character, putting it on the ground or setting it on a
                # table moves it there: the old holder lets go of it.
                self._items = [it for it in self._items
                               if it["item"] != name]
            if holder in self.KITCHEN_HOLDERS:
                # The sink, the stove and the oven each hold a few things
                # side by side, like a table holds its props.
                cap = self.KITCHEN_SLOTS.get(holder, 3)
                taken = {int(it.get("slot", 0)) for it in self._items
                         if it["who"] == holder}
                if name:
                    slot = 0
                    while slot in taken and slot < cap - 1:
                        slot += 1
                    self._items = [it for it in self._items
                                   if not (it["who"] == holder
                                           and int(it.get("slot", 0)) == slot)]
                    entry = {"item": name, "who": holder, "place": where,
                             "slot": slot, "_until": self._until(duration)}
                    if holder == "sink":
                        entry["clean"] = False
                    if holder == "oven":
                        entry["baked"] = False
                    self._items.append(entry)
                else:
                    self._items = [it for it in self._items
                                   if it["who"] != holder]
            elif holder == "table":
                # A table holds several props side by side. A named item
                # also brings its table out, so the prop is never lost.
                self._tables.setdefault(where, "wood")
                taken = {int(it.get("slot", 0)) for it in self._items
                         if it["who"] == "table"
                         and it.get("place") == where}
                if name:
                    slot = 0
                    while slot in taken and slot < self.TABLE_SLOTS - 1:
                        slot += 1
                    self._items.append({"item": name, "who": "table",
                                        "place": where, "slot": slot,
                                        "_until": self._until(duration)})
                else:
                    self._items = [it for it in self._items
                                   if not (it["who"] == "table"
                                           and it.get("place") == where)]
            else:
                # One item per holder: a new prop replaces the old one.
                self._items = [it for it in self._items
                               if it["who"] != holder]
                if name:
                    self._items.append({"item": name, "who": holder,
                                        "place": where,
                                        "_until": self._until(duration)})
        self._save_stage_items()
        print(f"[HEAD] Item: {name or 'none'} ({holder})", flush=True)
        self.publish(force=True)
        return self._public_items()

    def clear_item(self, who=None):
        with self._lock:
            if who is None:
                self._items = []
            else:
                key = str(who).strip().lower()
                self._items = [it for it in self._items if it["who"] != key]
        self._save_stage_items()
        self.publish(force=True)

    def _save_stage_items(self):
        """Write held props to disk so a restart keeps them on stage."""
        path = self.STAGE_FILE
        if not path:
            return
        try:
            with self._lock:
                data = {"items": [dict(it) for it in self._items]}
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, path)
        except Exception as exc:
            print(f"[HEAD] stage save failed: {exc}", flush=True)

    def load_stage_items(self):
        """Put back the held props saved before the last restart."""
        path = self.STAGE_FILE
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        now = time.time()
        items = []
        for it in data.get("items", []):
            if not isinstance(it, dict):
                continue
            name = str(it.get("item") or "").strip().lower()
            who = str(it.get("who") or "").strip().lower()
            if not name or who not in ("adam", "stage", "table") \
                    and who not in self.KITCHEN_HOLDERS \
                    and not self._cast_known(who):
                continue
            until = it.get("_until")
            if until is not None:
                try:
                    until = float(until)
                except (TypeError, ValueError):
                    until = None
                if until is not None and until <= now:
                    continue
            place_raw = it.get("place") or "center"
            entry = {"item": name, "who": who,
                     "place": (self._table_place(place_raw)
                               if who == "table"
                               else self._stage_place(place_raw)),
                     "slot": int(it.get("slot", 0) or 0)}
            if who == "sink":
                entry["clean"] = bool(it.get("clean"))
            if who == "oven":
                entry["baked"] = bool(it.get("baked"))
            if until is not None:
                entry["_until"] = until
            items.append(entry)
            if who in self.CAST_NAMES + tuple(self._custom_chars) \
                    and who not in self._cast:
                self._cast.append(who)
                self._cast_place.setdefault(
                    who, self._cast_home(who, self._cast_place.values()))
            if who == "table":
                self._tables.setdefault(entry["place"], "wood")
        with self._lock:
            self._items = items

    def clear_items(self):
        self.clear_item(None)

    def set_custom_prop(self, name, url=None, prompt=""):
        """Remember a picture Adam made for a cartoon prop."""
        key = str(name or "").strip().lower()
        if not key:
            return {k: dict(v) for k, v in self._custom_props.items()}
        with self._lock:
            self._custom_props[key] = {
                "name": key,
                "url": str(url or ""),
                "prompt": str(prompt or "")[:200],
            }
            props = {k: dict(v) for k, v in self._custom_props.items()}
        self.publish(force=True)
        return props

    def clear_custom_props(self):
        with self._lock:
            self._custom_props = {}
        self.publish(force=True)

    def set_custom_character(self, name, url=None, prompt=""):
        """Remember a character picture Adam made for the stage."""
        key = str(name or "").strip().lower()
        if not key:
            return {k: dict(v) for k, v in self._custom_chars.items()}
        with self._lock:
            self._custom_chars[key] = {
                "name": key,
                "url": str(url or ""),
                "prompt": str(prompt or "")[:200],
            }
            chars = {k: dict(v) for k, v in self._custom_chars.items()}
        self.publish(force=True)
        return chars

    def clear_custom_chars(self):
        with self._lock:
            self._custom_chars = {}
        self.publish(force=True)

    def remove_custom_character(self, name):
        """Forget one character Adam made and take it off stage."""
        key = str(name or "").strip().lower()
        if key in self._custom_chars:
            self.dismiss(key)
            with self._lock:
                self._custom_chars.pop(key, None)
            self.publish(force=True)
        return {k: dict(v) for k, v in self._custom_chars.items()}

    def clear_cast(self):
        with self._lock:
            self._cast = []
            self._cast_place = {}
            self._adam = True
            self._script = []
            self._script_until = None
            self._script_id += 1
            self._feel.clear()
            self._feel_until.clear()
            self._items = []
            self._tables = {}
            self._kitchen.update({
                "sink": False, "stove": False, "oven": False,
                "baking": False, "bake_until": None, "bake_seconds": 0.0,
                "wash_until": None,
            })
        self.publish(force=True)

    def end_cartoon(self):
        """A show is over: put its props, tables and characters away.

        The page calls this when the last step finishes, so every open
        page sees the same empty stage and a reload shows nothing left
        over from the show.
        """
        self.clear_cast()
        return True

    BOARD_MAX_LINES = 12
    BOARD_LINE_CHARS = 90

    def set_board(self, title=None, lines=None, add=False, show=True):
        """Write on the chalkboard. `lines=None` keeps the old writing."""
        with self._lock:
            if title is not None:
                self._board["title"] = " ".join(str(title).split())[:60]
            clean = []
            for line in (lines or []):
                text = " ".join(str(line).split())[:self.BOARD_LINE_CHARS]
                if text:
                    clean.append(text)
            clean = clean[:self.BOARD_MAX_LINES]
            if add:
                merged = list(self._board["lines"]) + clean
                self._board["lines"] = merged[-self.BOARD_MAX_LINES:]
            elif lines is not None:
                self._board["lines"] = clean
            self._board["visible"] = bool(show)
            board = {"title": self._board["title"],
                     "lines": list(self._board["lines"]),
                     "visible": self._board["visible"]}
        self.publish(force=True)
        return board

    def clear_board(self):
        with self._lock:
            self._board = {"title": "", "lines": [], "visible": False}
        self.publish(force=True)

    def set_wide(self, on=True):
        """Cartoon mode: make the stage fill the page width."""
        with self._lock:
            self._wide = bool(on)
        self.publish(force=True)
        return self._wide

    def _cartoon_now(self, now):
        """The scene and motion that are still running at `now`."""
        scene = self._scene
        if scene is not None and self._scene_until is not None \
                and now >= self._scene_until:
            self._scene = None
            self._scene_until = None
            scene = None
        motion = self._motion
        if motion is not None and self._motion_until is not None \
                and now >= self._motion_until:
            self._motion = None
            self._motion_until = None
            motion = None
        return scene, motion

    def clear_worn(self):
        """Forget the held kit pose as well as the picture on screen."""
        with self._lock:
            self._worn_anim = None
        self.publish(force=True)

    KIT_ITEMS = ("hat", "coat", "keys", "staff")

    def wear_kit(self, item=None, on=True):
        """Add or remove a kit overlay and return the worn set.

        The four overlays are independent, so any combination works. The
        staff is the one item that needs a body pose: its plain staff-pose
        frame puts the hand round the shaft the overlay draws.
        """
        with self._lock:
            if item in (None, "undress"):
                self.equipment.clear()
            elif item in ("all", "dress"):
                self.equipment.update(self.KIT_ITEMS)
            else:
                key = str(item).strip().lower()
                if key not in self.KIT_ITEMS:
                    return sorted(self.equipment)
                if on:
                    self.equipment.add(key)
                else:
                    self.equipment.discard(key)
            staff_on = "staff" in self.equipment
            if not staff_on:
                if self._worn_anim == "staff_body":
                    self._worn_anim = None
                if self._anim == "staff_body":
                    self._anim = None
                    self._anim_until = None
            grip = staff_on and item in ("staff", "all", "dress")
        self.publish(force=True)
        if grip:
            with self._lock:
                busy = (self._mood is not None or
                        (self._anim is not None and
                         self._anim not in ("staff_body", "wear_speedo")))
                if busy:
                    self._worn_anim = "staff_body"
            if not busy:
                self.set_anim("staff_body")
        return sorted(self.equipment)

    def wear_speedo(self, on=True):
        """Put the speedo body look on or off without breaking a chain."""
        with self._lock:
            if on:
                self._worn_anim = "wear_speedo"
                idle = self._mood is None and self._anim is None
            else:
                idle = False
                if self._worn_anim == "wear_speedo":
                    self._worn_anim = None
                if self._anim == "wear_speedo":
                    self._anim = None
                    self._anim_until = None
        self.publish(force=True)
        if on and idle:
            self.set_anim("wear_speedo")
        return on

    def play_sequence(self, faces):
        """Queue several face/body actions and play them in order.

        The actions run one after another, each for its own usual time. A
        new sequence replaces any chain still waiting; the current action
        finishes first. A worn kit pose has no end, so the sequence
        replaces it and the pose comes back when the last action ends.
        """
        if isinstance(faces, str):
            faces = [faces]
        assets = getattr(self, "face_assets", None)
        anims = (assets.manifest.get("anims") or {}) if assets else {}
        moods = (assets.manifest.get("moods") or {}) if assets else {}
        steps = []
        for raw in faces or []:
            name = str(raw).strip().lower()
            if not name:
                continue
            # A mood picture wins over a folder of the same name, so a
            # sequence step such as `happy` shows the same mood face as a
            # direct call. The two holds are body looks, not steps, so
            # they are skipped.
            if name in moods:
                steps.append(("mood", name))
            elif name in anims and name not in ("staff_body", "wear_speedo"):
                steps.append(("anim", name))
        with self._lock:
            self._queue = steps[:24]
            if self._anim in ("staff_body", "wear_speedo"):
                self._worn_anim = self._anim
                self._anim = None
                self._anim_until = None
            if self._mood is None and self._anim is None:
                self._start_next_locked()
        self.publish(force=True)
        return [f"{kind}:{name}" for kind, name in steps]

    def _start_next_locked(self):
        """Start the first queued action when nothing is playing."""
        if self._mood is not None or self._anim is not None or not self._queue:
            return
        kind, name = self._queue.pop(0)
        if kind == "mood":
            self.set_mood(name)
        else:
            self.set_anim(name)

    def _advance(self, now=None):
        """End an expired action, then start the next queued one."""
        now = time.time() if now is None else now
        with self._lock:
            if (self._mood is not None and self._mood_until is not None
                    and now >= self._mood_until):
                self._mood = None
                self._mood_until = None
            if (self._anim is not None and self._anim_until is not None
                    and now >= self._anim_until):
                self._anim = None
                self._anim_until = None
            for key, until in list(self._feel_until.items()):
                if until is not None and now >= until:
                    self._feel.pop(key, None)
                    self._feel_until.pop(key, None)
            if self._items:
                self._items = [it for it in self._items
                               if it.get("_until") is None
                               or now < it["_until"]]
            if self._mood is None and self._anim is None and self._queue:
                self._start_next_locked()

    def clear_queue(self):
        """Drop the actions waiting behind the current one."""
        with self._lock:
            self._queue.clear()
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

    def start_lip_sync(self, duration_seconds=0.0, playback_start_time=None,
                       viseme_seq=None):
        now = time.time()
        duration = float(duration_seconds or 0)
        with self._lock:
            if viseme_seq:
                self._viseme_seq = list(viseme_seq)
            else:
                # Fit the mouth track to the clip that is playing, like
                # VisualHead.start_lip_sync does, so the lips stop with the
                # audio instead of holding the last shape.
                target_ms = duration * 1000.0 if duration > 0 else None
                try:
                    self._viseme_seq = text_to_viseme_sequence(
                        self._tts_text, target_ms) or []
                except Exception:
                    self._viseme_seq = []
            self._lip_until = now + max(0.4, duration)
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
        # Past the end of the track the mouth rests closed instead of
        # freezing on the last open shape.
        return None

    def update_animation(self):
        self.publish()

    # -- state the browser gets ---------------------------------------------
    def snapshot(self):
        now = time.time()
        with self._lock:
            self._advance(now)
            self._kitchen_finish(now)
            speaking = self.state == "SPEAKING" or now < self._lip_until
            mood = self.mood_key_now(now)
            anim = self.anim_key_now(now)
            anim_left = 0.0
            if anim is not None and self._anim_until is not None:
                anim_left = max(0.0, self._anim_until - now)
            # A mood or one-shot picture sits over the worn kit for its run.
            # When it ends, put the kit back instead of silently undressing
            # him. A take-off or clear has already emptied _worn_anim.
            if mood is None and anim is None and self._worn_anim:
                self._anim = self._worn_anim
                self._anim_until = None
                anim = self._worn_anim
            viseme = self._current_viseme(now)
            tool_wait = self._tool_wait
            if self._script and self._script_until is not None \
                    and now >= self._script_until:
                # The show is over with no page to report it: clear its
                # script, props, tables and characters away as well.
                self._script = []
                self._script_until = None
                self._cast = []
                self._cast_place = {}
                self._adam = True
                self._items = []
                self._tables = {}
                self._kitchen.update({
                    "sink": False, "stove": False, "oven": False,
                    "baking": False, "bake_until": None,
                    "bake_seconds": 0.0, "wash_until": None,
                })
                self._feel.clear()
                self._feel_until.clear()
                self._script_id += 1
            scene, motion = self._cartoon_now(now)
            snap = {
                "board": {"title": self._board["title"],
                          "lines": list(self._board["lines"]),
                          "visible": bool(self._board["visible"])},
                "wide": bool(self._wide),
                "state": self.state,
                "gaze": self.gaze,
                "mood": mood,
                "anim": anim,
                "anim_left": round(anim_left, 2),
                "speaking": bool(speaking),
                "viseme": viseme,
                "tool_wait": bool(tool_wait),
                "equipment": sorted(self.equipment),
                "offset": self.GAZE_OFFSETS.get(self.gaze, (0, 0)),
                "tts_chars": len(self._tts_text),
                "scene": scene,
                "scene_speed": self._scene_speed,
                "motion": motion,
                "motion_speed": self._motion_speed,
                "motion_frames": self._motion_frames,
                "cast": list(self._cast),
                "cast_place": dict(self._cast_place),
                "leash": bool(self._leash),
                "adam": bool(self._adam),
                "script": [dict(step) for step in self._script],
                "script_id": self._script_id,
                "script_hold": bool(self._script_hold),
                "feel": dict(self._feel),
                "items": self._public_items(),
                "custom_props": {k: dict(v)
                                 for k, v in self._custom_props.items()},
                "custom_chars": {k: dict(v)
                                 for k, v in self._custom_chars.items()},
                "tables": dict(self._tables),
                "kitchen": self._public_kitchen(now),
            }
        return snap

    def publish(self, force=False):
        now = time.time()
        # While the lips move, send the mouth shape about 25 times a second
        # so the page shows every speech step; idle updates stay slow.
        min_gap = 0.03 if self._lip_active else 0.1
        if not force and now - self._last_sent_at < min_gap:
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
                 "stt_url", "stt_timeout_s",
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
                 "save_images_in_history", "send_images_to_model",
                 "attach_max_bytes",
                 "camera_context_enabled", "camera_context_interval_s",
                 "camera_context_history", "camera_context_max_chars",
                 "camera_react_enabled", "camera_watch_items",
                 "camera_react_cooldown_s", "camera_react_repeat_s"],
        "help": "Image attachments use the same vision path as the Tk app. "
                "Untick send_images_to_model to send text only while a "
                "provider's image screening is down; stored pictures stay "
                "in the chat for local image tools. Background camera view: "
                "while image generation is idle, the small local vision "
                "model evaluates the camera every camera_context_interval_s "
                "seconds and its newest view is added to Adam's prompt. "
                "People are always watched: when the camera shows a person, "
                "Adam checks who is around and finds out who it is. Watch "
                "list: when the camera description also shows one of these "
                "items (for example fire or a parcel), Adam reacts to it. "
                "Put one item per line; commas separate alternative words "
                "for the same item.",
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
        "keys": ["dev_mode_enabled", "game_mode_enabled",
                 "dev_allowed_paths", "dev_chat_fallback_enabled"],
        "help": "Lets Sepian propose file edits; Game Mode tunes him for "
                "building complete games. Every edit, test run and restore "
                "still waits for your approval in this browser.",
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

LIST_KEYS = {"dev_allowed_paths", "camera_watch_items"}

try:
    import remote_stt
except Exception:            # module absent in an older layout
    remote_stt = None


# ---------------------------------------------------------------------------
# Browser voice input: recorded clip -> text
# ---------------------------------------------------------------------------

_STT_LOCK = threading.Lock()
_STT_MODEL = None
_STT_MODEL_KEY = None


def _container_start(data):
    """Offset where a recorded WebM/Ogg/MP4 container really starts.

    Returns 0 when the clip already starts with a known magic (or when no
    magic is found), so the caller only retries on a real offset.
    """
    if not data:
        return 0
    best = 0
    for magic in (b"\x1a\x45\xdf\xa3", b"OggS"):
        at = data.find(magic)
        if at > 0 and (best == 0 or at < best):
            best = at
    at = data.find(b"ftyp")
    if at > 4:
        candidate = at - 4
        if best == 0 or candidate < best:
            best = candidate
    return best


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

        def _decode(path):
            return subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-i", path, "-ac", "1", "-ar", "16000", "-f", "wav", wav],
                capture_output=True, text=True, timeout=timeout)

        proc = _decode(src)
        if proc.returncode != 0 or not os.path.exists(wav):
            # A browser recorder can send a few stray bytes before the
            # container starts. Find the WebM/Ogg/MP4 stream itself and try
            # again before giving up on the clip.
            start = _container_start(data)
            if start > 0:
                alt = os.path.join(tmpdir, "record2.bin")
                with open(alt, "wb") as fh:
                    fh.write(data[start:])
                try:
                    proc = _decode(alt)
                except subprocess.TimeoutExpired:
                    raise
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

        # The GPU node answers in a fraction of the time this CPU needs.
        # None means "use the local model"; "" is a real empty transcript.
        text = None
        if remote_stt is not None and remote_stt.enabled(cfg):
            text = remote_stt.transcribe(wav, cfg)
        if text is None:
            model = getattr(voice_manager, "whisper_model", None)
            if model is None:
                model = _shared_whisper_model(cfg)
            if model is None:
                return {"ok": False,
                        "error": "speech recognition is not loaded"}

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
        # One conversation per connection. A chat owns its browser
        # transcript and its model message list, so a phone and a laptop do
        # not answer into each other's conversation. "main" is the shared
        # chat for clients that send no id (old pages, polling fallback).
        self._chats = {}
        self._default_chat = "main"
        self._turn_chat = None        # chat owned by the turn running now
        self._turn_user = ""          # signed-in account that asked for it
        self._turn_public = False     # a visitor on the public sepian6.com site
        self._pending_turn_public = False
        self._turn_owner = False      # the owner on ds.sepian6.com
        self._pending_turn_owner = False
        self._last_chat = self._load_last_chat()  # chat most recently active
        self._cartoon_silent = False  # a performed script is the answer
        self._status_text = "Ready"
        self._pending_approvals = {}
        self._pending_choices = {}
        self._term_master_fd = None
        self._term_proc = None
        self._term_cmd = ""
        self._term_busy = False

    # ---- chats -----------------------------------------------------------
    MAX_IDLE_CHATS = 8

    def _normalize_chat(self, chat_id):
        text = str(chat_id or "").strip()
        return text if text and len(text) <= 64 else self._default_chat

    def _target_chat(self):
        """Chat the current output belongs to, or None for room speech.

        A turn owns the chat it was sent from. With no turn running the
        output comes from voice, the Supervisor or a plugin -- the room
        talking -- and is shared with every connection.
        """
        return self._turn_chat or None

    def _claim_background_chat(self):
        """Route an unprompted reaction to the chat the user is watching.

        A camera reaction is spoken at the same moment it is written. It
        must land in the active conversation, or the user hears Adam but
        sees no dialogue in the browser chat.
        """
        key = self._normalize_chat(
            self._last_chat or self._default_chat)
        self._turn_chat = key
        self._turn_user = ""

    def _remember_guest_name(self, chat, text):
        """Store the name a public visitor gave, for this chat only."""
        name = find_guest_name(text)
        if not name:
            return
        try:
            _key, state = self._chat_state(chat)
        except Exception:
            return
        with self._web_lock:
            if state.get("guest_name") == name:
                return
            state["guest_name"] = name
        print(f"[WEB] public visitor name recorded: {name}", flush=True)

    def _guest_name(self):
        """The name this public visitor gave earlier, or ""."""
        key = self._normalize_chat(
            self._turn_chat or self._last_chat or self._default_chat)
        with self._web_lock:
            state = self._chats.get(key)
            name = str((state or {}).get("guest_name") or "").strip()
        return name

    LAST_CHAT_FILE = os.path.expanduser(
        "~/sepian_server_mount/web_last_chat")

    @staticmethod
    def _valid_chat_id(text):
        text = str(text or "").strip()
        if not text or len(text) > 64:
            return ""
        if all(ch.isalnum() or ch in "-_" for ch in text):
            return text
        return ""

    def _load_last_chat(self):
        """The chat to use after a restart, before a browser asks for state.

        The last active chat id is kept in a small file. On first run, use
        the newest saved account or house conversation instead of the
        local main chat, so camera reactions still land where the user
        reads.
        """
        try:
            with open(self.LAST_CHAT_FILE, "r", encoding="utf-8") as f:
                key = self._valid_chat_id(f.read().strip())
            if key and (key == "main" or web_accounts.is_saved_chat(key)):
                return key
        except OSError:
            pass
        newest, newest_mtime = "", 0.0
        base = os.path.expanduser("~/sepian_server_mount")
        for folder, prefix in (("accounts", "u-"),
                               ("house_chats", "h-")):
            root = os.path.join(base, folder)
            try:
                names = os.listdir(root)
            except OSError:
                continue
            for name in names:
                path = os.path.join(root, name, "chat.json")
                try:
                    stamp = os.path.getmtime(path)
                except OSError:
                    continue
                key = self._valid_chat_id(prefix + name)
                if key and stamp > newest_mtime:
                    newest, newest_mtime = key, stamp
        return newest

    def _remember_chat(self, key):
        """Remember which conversation the user is using."""
        key = self._normalize_chat(key)
        if key == self._last_chat:
            return
        self._last_chat = key
        if key != self._default_chat and not web_accounts.is_saved_chat(key):
            return
        try:
            with self._web_lock:
                with open(self.LAST_CHAT_FILE, "w", encoding="utf-8") as f:
                    f.write(key + "\n")
            try:
                os.chmod(self.LAST_CHAT_FILE, 0o600)
            except OSError:
                pass
        except OSError:
            pass

    def _chat_state(self, chat_id=None):
        """The session dict for one chat, created on first use."""
        # With no turn asking, the conversation is the room's own (voice,
        # the Supervisor, plugins). It must never borrow a web visitor's
        # history just because that visitor spoke last.
        key = self._normalize_chat(
            chat_id or self._turn_chat or self._default_chat)
        with self._web_lock:
            state = self._chats.get(key)
            if state is None:
                state = self._new_chat_state(key)
                self._chats[key] = state
                self._prune_chats(keep=key)
            state["seen"] = time.time()
        return key, state

    def _new_chat_state(self, key):
        """A fresh conversation, or the one saved earlier for this chat.

        An anonymous connection's chat lives in memory by design; an
        account's chat and a house's shared chat are on disk
        (`sepian_web_accounts`) so they survive reloads, other devices and
        a restart.
        """
        state = {"transcript": [], "next_id": 0,
                 "stream_item": None, "stream_tag": None,
                 "messages": [], "logged_index": 0, "guest_name": "",
                 "seen": time.time()}
        saved = web_accounts.load_chat(key) if web_accounts.is_saved_chat(key) else None
        if saved:
            transcript = [item for item in saved.get("transcript") or []
                          if isinstance(item, dict)]
            messages = saved.get("messages") or []
            state["transcript"] = transcript[-500:]
            state["messages"] = messages
            state["next_id"] = max(
                (int(item.get("id") or 0) for item in transcript), default=0)
            # The saved messages already went to docs/chat_log in the run
            # that produced them; start the tail past them.
            state["logged_index"] = len(messages)
        return state

    def _prune_chats(self, keep=""):
        """Drop the oldest idle conversations once there are too many.

        A connection kept open for a week is fine; a page reloaded a
        hundred times should not pin one model history per load forever.
        """
        if len(self._chats) <= self.MAX_IDLE_CHATS:
            return
        protected = {keep, self._turn_chat or "", self._last_chat or "",
                     self._default_chat}
        ordered = sorted(self._chats.items(),
                         key=lambda kv: kv[1].get("seen", 0.0))
        for key, _state in ordered:
            if len(self._chats) <= self.MAX_IDLE_CHATS:
                break
            if key in protected:
                continue
            self._chats.pop(key, None)

    @property
    def messages(self):
        """The model history of the chat being spoken into.

        The shared turn path reads and replaces this attribute all over,
        so it is a property here: every read and write lands in the
        conversation that owns the current turn, or the room's own chat
        when voice or the Supervisor is speaking.
        """
        _key, state = self._chat_state()
        return state["messages"]

    @messages.setter
    def messages(self, value):
        _key, state = self._chat_state()
        state["messages"] = value if value is not None else []

    def _save_chat_history(self):
        # The tail index that keeps docs/chat_log free of duplicates is per
        # conversation now; without swapping it, one chat's save would log
        # the other chat's messages again.
        key, state = self._chat_state()
        self._last_logged_index = state.get("logged_index", 0)
        super()._save_chat_history()
        state["logged_index"] = getattr(self, "_last_logged_index", 0)
        if web_accounts.is_saved_chat(key):
            # An account's or house's conversation is its own file; the
            # guard above keeps it out of chat_history.json, which stays
            # the local Home chat's.
            with self._web_lock:
                web_accounts.save_chat(key, list(state["messages"]),
                                       list(state["transcript"]))

    def _write_chat_history_file(self, messages):
        """Only the local/main chat owns chat_history.json.

        An account's or house's chat is saved in its own file instead. It
        still appends to docs/chat_log (that happens before this call, for
        every chat), but it must never overwrite the conversation Eva2
        keeps in chat_history.json.
        """
        key, _state = self._chat_state()
        if key != self._default_chat:
            return
        super()._write_chat_history_file(messages)

    def _on_turn_finished(self):
        """The model path says a turn is over (see AppLLM._query_llm).

        Chunks queued before the finish still have to land in the chat the
        turn belonged to, so the target is released a moment later.
        """
        try:
            self.root.after(250, self._release_turn_chat)
        except Exception:
            self._turn_chat = None

    def _release_turn_chat(self):
        if not getattr(self, "_turn_active", False):
            self._turn_chat = None
            self._turn_user = ""
            self._turn_public = False
            self._pending_turn_public = False
            self._turn_owner = False
            self._pending_turn_owner = False

    def mark_cartoon_performance(self):
        """A script is the whole answer: drop its separate explanation.

        The page hides the chat rows and keeps their voice off. Mark the
        rows already in the transcript so a reload keeps them hidden, and
        drop the model's later text and speech for this turn at the source.
        """
        self._cartoon_silent = True
        key = self._target_chat()
        if not key:
            return
        _key, state = self._chat_state(key)
        with self._web_lock:
            items = state.get("transcript") or []
            cut = 0
            for index, item in enumerate(items):
                if item.get("tag") == "user":
                    cut = index + 1
            for item in items[cut:]:
                if item.get("tag") == "ai":
                    item["silent"] = True
            self._close_stream_locked(state)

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
        self._var_qs_game = _VarShim(
            bool(self.cfg.get("game_mode_enabled", False)))

        self.head = WebHead(self.cfg, self.publish)
        self.head.STAGE_FILE = os.path.expanduser(
            "~/sepian_server_mount/web_cartoon_stage.json")
        # Plugins bind before the head exists, so their made prop and
        # character pictures are registered again now that there is a
        # stage to draw them on. Do this before loading held props, so a
        # made character can be restored as a prop holder.
        try:
            plugin = self.plugin_manager.get_plugin("CartoonPlugin")
        except Exception:
            plugin = None
        register = getattr(plugin, "_register_assets_on_head", None)
        if callable(register):
            try:
                register(self.head)
            except Exception as exc:
                print(f"[WEB] custom props unavailable: {exc}", flush=True)
        self.head.load_stage_items()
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
                ("stability", "valence", "arousal", "curiosity", "trust",
                 "love")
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
            "game_mode": bool(self.cfg.get("game_mode_enabled", False)),
            "person_detector": bool(self.cfg.get("person_detector_enabled", True)),
            "person_mode": str(self.cfg.get("person_mode", "wake")),
            "video_auto": bool(self.cfg.get("video_auto_answer", False)),
            "wake_word": self.cfg.get("wake_word", ""),
            "identity": name,
            "identity_source": source,
            "require_identity": bool(self.cfg.get("boundary_require_identity", True)),
            "model": self.cfg.get("model", ""),
            "server_url": self.cfg.get("server_url", ""),
            "uncensored": uncensored_model_on(self.cfg),
        }

    # ---- transcript -------------------------------------------------------
    @staticmethod
    def _close_stream_locked(state):
        """Finish the open streamed answer, so the UI stops its spinner."""
        item = state.get("stream_item")
        if item is not None:
            item["streaming"] = False
        state["stream_item"] = None
        state["stream_tag"] = None

    def _add_item(self, sender, text, tag, chat=None, **extra):
        text = "" if text is None else str(text)
        target = chat if chat is not None else self._target_chat()
        # With no turn running this is room speech (voice, the Supervisor,
        # a plugin notice): every connection sees it, and the default chat
        # keeps it so a reload still shows it.
        broadcast = not target
        key, state = self._chat_state(target or self._default_chat)
        with self._web_lock:
            state["next_id"] += 1
            item = {"id": state["next_id"], "sender": sender or "System",
                    "text": text, "tag": tag, "ts": time.time()}
            item.update(extra)
            state["transcript"].append(item)
            if len(state["transcript"]) > 600:
                state["transcript"] = state["transcript"][-500:]
            # A fresh block of text ends any open streaming answer.
            self._close_stream_locked(state)
        event = {"type": "chat", "item": item}
        if not broadcast:
            event["_chat"] = key
        self.publish(event)
        return item

    def _stream(self, text, tag, sender):
        if not text:
            return
        target = self._target_chat()
        broadcast = not target
        key, state = self._chat_state(target or self._default_chat)
        with self._web_lock:
            if state["stream_item"] is None or state["stream_tag"] != tag:
                self._close_stream_locked(state)
                state["next_id"] += 1
                item = {"id": state["next_id"], "sender": sender,
                        "text": "", "tag": tag, "ts": time.time(),
                        "streaming": True}
                state["transcript"].append(item)
                state["stream_item"] = item
                state["stream_tag"] = tag
                event = {"type": "chat", "item": item}
                if not broadcast:
                    event["_chat"] = key
                self.publish(event)
            item = state["stream_item"]
            item["text"] = (item.get("text") or "") + text
        event = {"type": "stream", "id": item["id"], "text": text,
                 "tag": tag}
        if not broadcast:
            event["_chat"] = key
        self.publish(event)

    # ---- display ----------------------------------------------------------
    def _display(self, sender, msg, system=False, from_user=False):
        if self._shutting_down:
            return
        # A signed-in account is named in its own transcript, so the
        # conversation reads as theirs rather than as a bare "User".
        account = str(getattr(self, "_turn_user", "") or "").strip()
        if account and not system and sender == "User":
            sender, from_user = account, True
        # from_user keeps the user colour for a spoken turn labelled with
        # a recognised name rather than the literal "User".
        tag = "system" if system else (
            "user" if (from_user or sender == "User") else "ai")
        if sender in ("Adam -> Eva", "Eva"):
            tag = "system"
        # A new user message starts a fresh answer, so its words may show.
        # The silence belongs to the whole model turn, including tool
        # follow-ups, not to each model call inside it.
        if tag == "user":
            self._cartoon_silent = False
        # A performed cartoon does not get a chat explanation.
        if tag == "ai" and getattr(self, "_cartoon_silent", False):
            return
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
        if (buffered and not self._shutting_down
                and not getattr(self, "_cartoon_silent", False)):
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

    def _finish_internal_line(self):
        """Close an Internal line, so the next supervisor clue is a new line.

        A decided clue is a complete line, not part of the next one. Without
        closing, two decisions in a row joined into one chat item.
        """
        key, state = self._chat_state(
            self._target_chat() or self._default_chat)
        with self._web_lock:
            if state.get("stream_tag") == "internal":
                self._close_stream_locked(state)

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
        sender = str(getattr(self, "_turn_user", "") or "").strip()
        self._add_item(sender or "User", text or "(image attached)",
                       "user", **extra)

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
        """(bytes, mime) for one reply or show clip, or (None, None)."""
        found = getattr(self, "_web_tts_clips", {}).get(key)
        if found:
            return found
        return getattr(self, "_cast_clips", {}).get(key) or (None, None)

    # -- cartoon voices ------------------------------------------------------
    # Adam's lines use his own host voice. The three side characters use
    # espeak-ng on the host with their own pitch and speed, so a page on a
    # phone hears a real voice on that phone, not the computer's speakers.
    # `adam` is the backup male voice for a build where the host TTS is off;
    # the others never use it, so each keeps a voice of their own.
    CAST_VOICES = ("adam", "sorceress", "pet", "chef")
    VOICE_SETTINGS = {
        "adam": {"voice": "en+m3", "pitch": 38, "speed": 165, "gap": 2},
        "sorceress": {"voice": "en+f4", "pitch": 42, "speed": 152,
                      "gap": 2},
        "pet": {"voice": "en+f6", "pitch": 92, "speed": 180, "gap": 2},
        "chef": {"voice": "en+m3", "pitch": 74, "speed": 172, "gap": 2},
    }
    CAST_CACHE_SIZE = 64
    _voice_lock = threading.Lock()
    _clip_lock = threading.Lock()

    def _store_tts_clip(self, data, mime, cast=False):
        """Keep one clip and return its key for /api/tts.

        Show clips and reply clips have separate stores: one long show
        must not push a chat reply out, and a few large reply MP3s must not
        use up the show's room. The lock covers both the app thread and
        the web request pool.
        """
        key = uuid.uuid4().hex[:16]
        attr = "_cast_clips" if cast else "_web_tts_clips"
        with self._clip_lock:
            clips = getattr(self, attr, None)
            if clips is None:
                clips = {}
                setattr(self, attr, clips)
            clips[key] = (data, mime)
            limit = self.CAST_CACHE_SIZE if cast else 8
            while len(clips) > limit:
                clips.pop(next(iter(clips)))
        return key

    def _web_tts_clip(self, text):
        """(bytes, mime, seconds) as the host's own TTS says the line.

        The Tk app plays speech through paplay on the machine; a phone
        listening there hears the computer's speakers over the room. Making
        the same audio available over HTTP lets the page play it on
        whatever device is looking at it.
        """
        try:
            audio_file, duration = self.tts._generate_audio(text)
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
        return data, mime, float(duration or 0.0)

    @classmethod
    def _espeak_voice_clip(cls, text, who):
        """(bytes, mime, seconds) in that character's voice, or None.

        Adam uses this only when his own host voice cannot make a clip;
        the side characters always use it.
        """
        import shutil
        import tempfile
        tuning = cls.VOICE_SETTINGS.get(who)
        exe = shutil.which("espeak-ng")
        if not tuning or not exe or not text:
            return None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                txt = os.path.join(tmp, "line.txt")
                out = os.path.join(tmp, "line.wav")
                with open(txt, "w", encoding="utf-8") as fh:
                    fh.write(str(text)[:160])
                proc = subprocess.run(
                    [exe, "-v", tuning["voice"],
                     "-p", str(tuning["pitch"]),
                     "-s", str(tuning["speed"]),
                     "-g", str(tuning["gap"]), "-f", txt, "-w", out],
                    capture_output=True, timeout=25)
                if proc.returncode != 0 or not os.path.isfile(out):
                    print(f"[WEB] cast voice failed: {who}", flush=True)
                    return None
                with open(out, "rb") as fh:
                    data = fh.read()
                try:
                    seconds = float(get_audio_duration(out) or 0.0)
                except Exception:
                    # A missing ffprobe must not lose a good clip; the page
                    # falls back to its own step estimate for timing.
                    seconds = 0.0
        except (OSError, subprocess.SubprocessError) as e:
            print(f"[WEB] cast voice error: {e}", flush=True)
            return None
        if not data:
            return None
        return data, "audio/wav", seconds

    def cast_voice(self, who, text):
        """One script line as a playable clip in that character's voice.

        Adam uses his own TTS. The side characters use espeak-ng with
        separate settings. The result carries a URL and its length, and
        is cached by actor and line so a repeated show does not synth
        the same words again. When no voice can be made, the page is told
        to fall back to the browser's own speech engine.
        """
        who = str(who or "").strip().lower()
        text = " ".join(str(text or "").split())[:160]
        head = getattr(self, "head", None)
        custom_char = who in getattr(head, "_custom_chars", {})
        if (who not in self.CAST_VOICES and not custom_char) or not text:
            return {"ok": False,
                    "error": ("say needs who (adam, sorceress, pet, chef "
                              "or a made character) and a short line")}
        cache = getattr(self, "_cast_voice_cache", None)
        if cache is None:
            cache = self._cast_voice_cache = {}
        key = (who, text)
        with self._voice_lock:
            cached = cache.get(key)
            if cached:
                clip_key, seconds = cached[0], cached[1]
                kind = (cached[2] if len(cached) > 2
                        else ("adam" if who == "adam" else "espeak"))
                if clip_key in getattr(self, "_cast_clips", {}):
                    return {"ok": True, "who": who,
                            "url": f"/api/tts?k={clip_key}",
                            "seconds": seconds, "voice": kind}
            # A real host voice is best. If it is off or fails, a male
            # espeak clip keeps Adam audible instead of silent captions.
            voice_kind = "adam"
            if who == "adam":
                clip = self._web_tts_clip(text)
                if not clip:
                    clip = self._espeak_voice_clip(text, who)
                    voice_kind = "espeak"
            else:
                tuned = who if who in self.VOICE_SETTINGS else "chef"
                clip = self._espeak_voice_clip(text, tuned)
                voice_kind = "espeak"
            if not clip:
                return {"ok": False, "who": who,
                        "error": "no voice available right now",
                        "fallback": "browser"}
            data, mime, seconds = clip
            clip_key = self._store_tts_clip(data, mime, cast=True)
            seconds = round(float(seconds or 0.0), 2)
            cache[key] = (clip_key, seconds, voice_kind)
            while len(cache) > self.CAST_CACHE_SIZE:
                cache.pop(next(iter(cache)))
            url = f"/api/tts?k={clip_key}"
            print(f"[WEB] cast voice: {who}, {len(text)} chars, "
                  f"{seconds:.1f}s ({voice_kind}) -> {url}", flush=True)
        return {"ok": True, "who": who, "url": url, "seconds": seconds,
                "voice": voice_kind}

    def _speak_reply(self, full):
        # The script already performs its lines. Do not add a spoken
        # explanation from the same turn, on the host or in the browser.
        if getattr(self, "_cartoon_silent", False):
            return
        # The reply belongs to the chat that asked for it. A speak event
        # carries that chat, so only the browser having this conversation
        # plays it; other pages stay quiet even when they have sound on.
        chat = self._target_chat()
        seconds = 0.0
        if full:
            event = {"type": "speak", "text": full}
            clip = self._web_tts_clip(full)
            if clip:
                data, mime, clip_seconds = clip
                seconds = float(clip_seconds or 0.0)
                key = self._store_tts_clip(data, mime)
                event["url"] = f"/api/tts?k={key}"
                event["mime"] = mime
                # Send the mouth track with the clip so the page can run
                # the lips against the audio it is actually playing, on
                # its own clock, not the host playback clock which starts
                # after a second synthesis.
                try:
                    track = self.tts.viseme_track(full, seconds)
                    if track:
                        event["visemes"] = [[v, int(ms)] for v, ms in track]
                except Exception as e:
                    print(f"[WEB] web lip track failed: {e}", flush=True)
                print(f"[WEB] tts clip: {len(data)} bytes as {mime}"
                      f" -> {event['url']}", flush=True)
            if chat:
                event["_chat"] = chat
            self.publish(event)
        self._reply_chat = chat
        self._reply_audio_seconds = seconds
        try:
            super()._speak_reply(full)
        finally:
            self._reply_chat = None
            self._reply_audio_seconds = 0.0

    def _speak_host(self, full):
        """Keep a browser conversation's voice in that browser.

        The page plays the clip from the speak event, so the computer's
        speakers stay quiet. Room speech (the physical microphone, an
        unprompted remark with no chat open) still uses the host TTS.
        """
        if not getattr(self, "_reply_chat", None):
            super()._speak_host(full)
            return
        self._speech_token = getattr(self, "_speech_token", 0) + 1
        token = self._speech_token
        seconds = float(getattr(self, "_reply_audio_seconds", 0.0) or 0.0)
        delay_ms = (max(350, int((seconds + 0.25) * 1000))
                    if seconds > 0 else 350)

        def done():
            # A new reply or an interrupt replaces this timer's job.
            if getattr(self, "_speech_token", 0) == token:
                self._on_speech_end()

        try:
            self.root.after(delay_ms, done)
        except Exception:
            pass

    def _interrupt(self):
        self._speech_token = getattr(self, "_speech_token", 0) + 1
        super()._interrupt()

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
        elif kind == "homo_tunes_playlist":
            playlist = p.get("playlist") if isinstance(p.get("playlist"), dict) else {}
            tracks = playlist.get("tracks") if isinstance(playlist.get("tracks"), list) else []
            lines = [
                "Make this playlist in HoMo Tunes: "
                + str(playlist.get("name") or "(no name)"), "",
            ]
            for index, item in enumerate(tracks, start=1):
                if not isinstance(item, dict):
                    continue
                label = " — ".join(str(part) for part in (
                    item.get("title"), item.get("artist")) if part)
                lines.append(
                    f"{index}. {label or '(unknown track)'}"
                    + (" (30-second iTunes preview)" if item.get("preview") else ""))
            body = "\n".join(lines)
        dto.update({
            "kind": kind or "dev", "path": p.get("path", ""),
            "track": p.get("track") if isinstance(p.get("track"), dict) else {},
            "playlist": p.get("playlist") if isinstance(p.get("playlist"), dict) else {},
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
    def submit_text(self, text, origin=NO_ORIGIN, chat="", user="",
                    public=False, owner=False):
        """Feed the browser's text through the real `_send` path.

        `origin` is the unlock session of the browser that sent it ("" for
        a visitor with no password, None for this machine), so the tool
        gate can answer SelfDev and ApprovedShell for that visitor alone.
        `chat` is the connection's own conversation: the turn, its streamed
        reply and the message history it builds stay in that chat.
        `user` is the name of the account that signed in, if any, so the
        transcript and the model both know who is speaking.
        """
        if getattr(self, "_shutting_down", False):
            return
        key = self._normalize_chat(chat)
        if public:
            self._remember_guest_name(key, text)
        turn = self.turn_state()
        if turn["active"]:
            # A silent subconscious reflection must not block a real visitor.
            # Stop it and send the visitor's message as soon as it unwinds.
            if getattr(self, "_subconscious_turn", False):
                try:
                    attempt = int(getattr(self, "_web_prompt_retry", 0))
                except (TypeError, ValueError):
                    attempt = 0
                if attempt < 30:
                    self._web_prompt_retry = attempt + 1
                    try:
                        self.cancel_event.set()
                    except Exception:
                        pass
                    self.root.after(300, self.submit_text, text, origin,
                                    chat, user, public, owner)
                    return
            # `_send` would silently drop this. Say why, and how to recover
            # -- in the chat that asked, not in the one that is running.
            age = int(turn.get("age_seconds") or 0)
            self._add_item(
                "System",
                f"A turn is already running ({age}s). If that is wrong, use "
                f"Menu -> Reset stuck turn.", "system", chat=key)
            self.publish({"type": "turn", "turn": turn})
            return
        self._web_prompt_retry = 0
        self._turn_chat = key
        self._turn_user = str(user or "").strip()
        self._pending_turn_public = bool(public)
        self._pending_turn_owner = bool(owner)
        self._remember_chat(key)
        self._web_turn_started = time.time()
        self.input_entry.set(text or "")
        if origin is not NO_ORIGIN:
            self._pending_turn_origin = origin
        try:
            self._send()
        finally:
            # Commands and refusals never start a turn; only leave the
            # target set when the model worker will clear it on finish.
            if not getattr(self, "_turn_active", False):
                self._turn_chat = None
                self._turn_user = ""

    def _speaker_identity(self):
        """Who is speaking: the signed-in account, when there is one.

        A typed web turn has no voiceprint, so the physical speaker is
        unknown; the account is what Sepian can honestly know about it.
        A visitor on the public sepian6.com site is never assumed to be
        David or the owner of this computer.
        """
        if getattr(self, "_turn_public", False):
            return ("public", self._guest_name())
        if getattr(self, "_turn_owner", False):
            name = ""
            try:
                name = str(self.boundary.default_user() or "").strip()
            except Exception:
                name = ""
            return ("owner", name or "the owner")
        account = str(getattr(self, "_turn_user", "") or "").strip()
        if account:
            return ("account", account)
        return super()._speaker_identity()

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
        # A reply's finish timer must not reset the status after this stop.
        self._speech_token = getattr(self, "_speech_token", 0) + 1
        self._turn_chat = None
        self._turn_user = ""
        self._turn_public = False
        self._pending_turn_public = False
        self._turn_owner = False
        self._pending_turn_owner = False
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

    def clear_chat(self, chat=""):
        key, state = self._chat_state(chat)
        with self._web_lock:
            state["transcript"] = []
            state["next_id"] = 0
            self._close_stream_locked(state)
            state["messages"] = []
            state["logged_index"] = 0
            state["guest_name"] = ""
        if web_accounts.is_saved_chat(key):
            web_accounts.save_chat(key, [], [])
        if key == self._normalize_chat(self._turn_chat or self._last_chat):
            self._save_chat_history()
        self._chat_image_refs = []
        self._pending_image = None
        self._pending_files = []
        self._last_user_image_b64 = None
        self.publish({"type": "clear", "_chat": key})
        self.publish({"type": "attachments", "attachments": []})
        self._add_item("System", "Chat cleared.", "system", chat=key)

    def _clear_chat(self):
        self.clear_chat()

    def forget_chat(self, chat=""):
        """Drop a conversation from memory and disk when its house is deleted."""
        key = self._normalize_chat(chat)
        with self._web_lock:
            state = self._chats.pop(key, None)
            if state is not None:
                self._close_stream_locked(state)
        if key.startswith("h-"):
            web_accounts.delete_chat(key)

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
                          "kind": f.get("kind", "file")})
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
            result = self._attach_one(path)
            if isinstance(result, dict):
                return result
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
            clean["dev_allowed_paths"] = [BASE_DIR]

        modes_before = (bool(self.cfg.get("dev_mode_enabled", False)),
                        bool(self.cfg.get("game_mode_enabled", False)))
        self.cfg.update(clean)
        self._save_config()

        # Live-apply the members the running app holds copies of.
        try:
            self.server_url = self.cfg.get("server_url", self.server_url)
            self.model_name = self.cfg.get("model", self.model_name)
            try:
                self._rebuild_system_prompt()
            except Exception:
                pass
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
            self._apply_dev_plugin_state()
        except Exception as e:
            print(f"[WEB] dev plugin apply failed: {e}", flush=True)
        modes_after = (bool(self.cfg.get("dev_mode_enabled", False)),
                       bool(self.cfg.get("game_mode_enabled", False)))
        if modes_after != modes_before:
            try:
                self._rebuild_dev_workflow_prompt()
            except Exception:
                pass
        try:
            self._var_qs_dev.set(bool(self.cfg.get("dev_mode_enabled", False)))
            self._var_qs_game.set(bool(self.cfg.get("game_mode_enabled", False)))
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
    def transcribe_voice(self, data, direct=True, origin=NO_ORIGIN,
                         public=False, owner=False, chat="", wake=False):
        """A clip recorded in the page becomes a spoken turn.

        It goes through `_on_command`, the same entry point the wake-word
        listener uses, so the boundary gate, the transcript, the peer relay
        and the reply path are identical to real speech. ``direct=False``
        is the continuous phone-conversation mode: the Conversation
        Supervisor decides whether the utterance was addressed to Adam.
        ``wake=True`` is phone wake mode: the clip is ignored unless it
        contains the wake word; when it does, the rest is a direct command.
        """
        if getattr(self, "_shutting_down", False):
            return {"ok": False, "error": "shutting down"}
        # One clip at a time. Two uploads that arrive together used to both
        # pass the _turn_active check, and the second one was then lost as
        # "Query already in progress". The first clip claims the slot; a
        # later clip gets the busy answer and the page retries it.
        gate = getattr(self, "_voice_gate", None)
        if gate is None:
            gate = threading.Lock()
            self._voice_gate = gate
        with gate:
            busy = bool(self._turn_active) or bool(
                getattr(self, "_web_voice_busy", False))
            if busy:
                return {"ok": False,
                        "error": "a reply is still running — wait for it to finish"}
            self._web_voice_busy = True
        label = "wake" if wake else ("push-to-talk" if direct else "conversation")
        started = time.time()
        print(f"[WEB] voice clip ({label}): {len(data)} bytes", flush=True)
        try:
            result = transcribe_audio_bytes(
                data, self.cfg, getattr(self, "voice", None))
        except BaseException:
            self._web_voice_busy = False
            raise
        result["direct"] = bool(direct)
        elapsed = time.time() - started
        if result.get("ok"):
            spoken = result.get("text") or ""
            if wake:
                wake_word = str(
                    self.cfg.get("wake_word", "adam") or "adam").strip()
                if not contains_wake_word(spoken, self.cfg):
                    result["wake"] = False
                    self._web_voice_busy = False
                    print(f"[WEB] wake ({label}, {elapsed:.2f}s): no "
                          f"'{wake_word}' in {spoken[:90]!r}", flush=True)
                    return result
                result["wake"] = True
                command = _strip_wake_word_prefix(spoken, wake_word)
                if command:
                    spoken = command
                print(f"[WEB] wake word heard ({label}, {elapsed:.2f}s): "
                      f"{spoken[:90]!r}", flush=True)
            else:
                print(f"[WEB] voice ({label}, {elapsed:.2f}s): "
                      f"{spoken[:90]!r}", flush=True)
            # Pass an empty dict on no match, not None: None means "use the
            # hardware result" to _on_command, which would be stale here.
            if public:
                self._remember_guest_name(
                    chat or self._last_chat or self._default_chat,
                    spoken)
            self._pending_turn_public = bool(public)
            self._pending_turn_owner = bool(owner)

            def dispatch():
                try:
                    self._on_command(
                        spoken, result.get("speaker") or {},
                        True if wake else direct,
                        origin=origin, chat=chat)
                finally:
                    self._web_voice_busy = False

            self._after(0, dispatch)
        else:
            self._web_voice_busy = False
            print(f"[WEB] voice failed ({label}, {elapsed:.2f}s): "
                  f"{result.get('error')}", flush=True)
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

    def _toggle_game_mode_quick(self, value=None):
        super()._toggle_game_mode_quick(value)
        try:
            self._var_qs_game.set(
                bool(self.cfg.get("game_mode_enabled", False)))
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
    def snapshot(self, chat_id=None):
        _key, state = self._chat_state(chat_id)
        if chat_id is not None:
            # A connection asking for its state makes that chat the one
            # the user is watching, so background speech lands there.
            self._remember_chat(_key)
        with self._web_lock:
            transcript = list(state["transcript"])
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


def _strip_wake_word_prefix(text, wake_word):
    """Remove a leading wake word and punctuation from a transcript."""
    raw = str(text or "").strip()
    wake = str(wake_word or "").strip()
    if not wake:
        return raw
    pattern = (r"^(?:hey\s+|ok(?:ay)?\s+|hi\s+)?"
               + re.escape(wake) + r"\b[\s,.:;!?\-]*")
    return re.sub(pattern, "", raw, flags=re.IGNORECASE).strip()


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
