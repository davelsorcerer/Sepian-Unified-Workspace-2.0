"""The animated head: frame naming/ordering helpers and the
VisualHead canvas widget (base face, gaze, moods, folder
animations, chair tool-wait sequence).
"""

import asyncio
import os
import random
import re
import threading
import time

from sepian_env import BASE_DIR, Image, ImageTk, PIL_AVAILABLE, XENON_URL
from sepian_link_client import SepianLinkClient
from sepian_tts import text_to_viseme_sequence

def _natural_key(name):
    """Sort key where digits compare as numbers: turn2 < turn10.

    Each part is tagged so text and numbers never compare against each
    other (Python can't order str against int)."""
    return [(1, int(p)) if p.isdigit() else (0, p.lower())
            for p in re.split(r"(\d+)", str(name))]

def _picture_names(folder):
    """Picture filenames in a folder, in natural order (READMEs skipped)."""
    exts = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
    try:
        entries = os.listdir(folder)
    except OSError:
        return []
    return sorted([n for n in entries
                   if os.path.splitext(n)[1].lower() in exts
                   and os.path.isfile(os.path.join(folder, n))],
                  key=_natural_key)

def _anim_key(name):
    """Normalise an animation tool name the same way both sides do:
    'turn', 'turn/', 'Turn.png' and ' turn' all mean the folder 'turn'."""
    return os.path.splitext(str(name or "").strip().rstrip("/"))[0].lower()

class VisualHead:
    def __init__(self, canvas, cfg=None):
        self.link_client = SepianLinkClient(XENON_URL)
        self.xenon_sender = self.link_client
        self._link_connected = False
        self._link_connect_thread = None
        # Set on shutdown so the reconnect supervisor exits instead of
        # reconnecting forever during teardown.
        self._link_stop = False
        # Defer connection until start_link_client() is called (after mainloop starts)
        self.last_xenon_viseme = None
        self.canvas = canvas
        self.state = "IDLE"
        self.gaze = "center"
        self._blink_active = False
        self._next_blink_at = time.time() + random.uniform(2.5, 5.0)
        self._blink_until = 0.0
        self.images = {}
        self.gaze_images = {}
        self.expression_images = {}
        # PIL copies of the loaded layers, keyed the same as the PhotoImage
        # dicts above. Other views of the head (e.g. the fullscreen head
        # plugin) re-scale these instead of re-opening the legacy
        # top-level PNGs, which are a different size and art style.
        self.head_pil = {}
        self.head_pil_gaze = {}
        self.head_pil_expression = {}
        # Base-face variants: "center" is base.png, "left"/"right" are the
        # look pictures used as the BOTTOM layer while the person detector
        # has someone on that side (see set_gaze). Defaults live here so
        # the head still behaves when PIL isn't available.
        self._base_variants = {}
        self._base_variant = "center"
        self._pending_base_variant = None  # set by set_gaze, applied on Tk thread
        self._raw_overlays = {}   # unscaled-by-composite overlay copies
        self._retired_images = [] # parked PhotoImages during a base swap
        self._pil_version = 0     # bumped when the baked layers change
        self.viseme_files = ["AEI", "O", "U", "E", "F", "K", "L", "M", "S",
                             "SH", "TH", "R"]
        self.layer_gaze = None
        self.layer_blink = None
        self.layer_overlay = None
        self.layer_expression = None
        self._layer_base = None
        # Tool-wait head turn: epoch time the first blocking tool call
        # started (None = no wait in progress). The head steps through
        # head_turn_1/2/3 like he's turned toward the chat, then returns
        # to the default face when his next turn finalizes.
        self._tool_wait_start = None
        # Tool-call animation (chair1..chair7): epoch the first tool call of
        # the turn started, None = not playing. Steps frames every
        # tool_anim_frame_seconds, then holds the last one until
        # end_tool_wait() clears it (i.e. until his reply is about to land).
        self.cfg = cfg or {}
        self._tool_anim_start = None
        self.tool_anim_frames = []     # PhotoImage, main (small) canvas
        self.tool_anim_pil = []        # PIL copies, for re-scaling elsewhere
        self.layer_tool_anim = None
        # Face-mood overlays: any picture in sepianfacemood/ is an overlay,
        # keyed by filename stem (that stem is the tool name the model
        # calls). Own layer ABOVE gaze/blink/expression/viseme/turn so the
        # mood is visible in every head state — except while he is actually
        # speaking, where lip sync wins. The chair animation layer is
        # created later and still covers it.
        self.mood_images = {}           # stem (lower) -> PhotoImage
        self.head_pil_mood = {}         # stem (lower) -> PIL, for scaling
        self.layer_mood = None
        self._mood_active = None
        self._mood_until = None
        # Folder animations: a SUBFOLDER of the mood folder is a sequence
        # tool (turn/ holding turn1.png, turn2.png, turn3.png). Its frames
        # step one every face_anim_frame_seconds, loop, and run for
        # face_anim_duration seconds by default. Own layer just above the
        # mood overlay (same hide-while-speaking rule), below the chair.
        self.anim_images = {}           # folder stem -> [PhotoImage, ...]
        self.head_pil_anim = {}         # folder stem -> [PIL, ...]
        self.layer_anim = None
        self._anim_active = None
        self._anim_start = None
        self._anim_until = None
        self.turn_images = {}
        self.layer_turn = None
        self._state_lock = threading.Lock()
        self._viseme_seq = []
        self._viseme_idx = 0
        self._viseme_start = 0.0
        self._tts_text = ""
        self._tts_text_lock = threading.Lock()
        self._lip_sync_active = False
        self._lip_sync_duration = 0.0
        # Expression override state
        self._expression_active = False
        self._expression_until = 0.0
        self._expression_image = None
        # Key of the active expression, so other views of the head (e.g. the
        # fullscreen head plugin) can look up their own scaled copy.
        self._expression_image_key = None

        if not PIL_AVAILABLE: return
        # FireSepianHead: new character set, all frames authored on ONE
        # shared 1380x752 canvas. base.png is the full opaque face; every
        # other file is a transparent full-head overlay that stacks on top
        # of base at (0, 0). Because they share a canvas there is no
        # per-file offset — just composite over base and scale down.
        HEAD_ASSETS_DIR = os.path.join(BASE_DIR, "FireSepianHead")
        if not os.path.isdir(HEAD_ASSETS_DIR):
            # Fallback to the legacy square asset set if the new one is
            # missing, so the head still renders instead of crashing.
            HEAD_ASSETS_DIR = os.path.join(BASE_DIR, "AdamLegionApple")

        SRC_W, SRC_H = 1380, 752
        base_img = Image.open(os.path.join(HEAD_ASSETS_DIR, "base.png")).convert("RGBA")
        SRC_W, SRC_H = base_img.size

        # Final display size for the Tk canvas — preserve the source aspect
        # ratio (this set is wide, ~1.835:1) so the face is not distorted.
        HEAD_W = 440
        HEAD_H = max(1, round(HEAD_W * SRC_H / SRC_W))
        HEAD_SIZE = (HEAD_W, HEAD_H)

        def load_layer(fname, composite=True, directory=None):
            """Open a frame at its native canvas, composite over base, then
            scale to display size. If composite=False just scale itself.
            directory overrides HEAD_ASSETS_DIR (used for the tool-call
            animation frames, which live outside the head asset set)."""
            img = Image.open(os.path.join(directory or HEAD_ASSETS_DIR,
                                           fname)).convert("RGBA")
            if img.size != (SRC_W, SRC_H):
                img = img.resize((SRC_W, SRC_H), Image.Resampling.LANCZOS)
            if composite:
                img = Image.alpha_composite(base_img, img)
            img = img.resize(HEAD_SIZE, Image.Resampling.LANCZOS)
            return img

        # Final base composite at display size — load base through the same
        # load_layer() as every overlay (composite=False since base is the
        # bottom layer, nothing beneath it).
        base_disp = load_layer("base.png", composite=False)
        self.head_pil['base'] = base_disp
        self.images['base'] = ImageTk.PhotoImage(base_disp)
        self.canvas.config(width=HEAD_W, height=HEAD_H)
        # Kept as an item id so a base-face swap can re-point it.
        self._layer_base = self.canvas.create_image(
            0, 0, image=self.images['base'], anchor="nw")

        # Base-face variants. lookleft.png / lookright.png are full frames
        # (like base.png), so they can simply take its place as the bottom
        # layer EVERYWHERE — thinking face, visemes, blink, head turn,
        # expressions — which is what keeps him looking at someone who is
        # detected on one side through every head state, instead of a gaze
        # layer that the thinking/speaking overlay paints straight over.
        # They're run through load_layer() like any other art so any
        # transparency they gain later still inherits base's background.
        self._base_variants = {"center": base_disp}
        for _vn, _vf in (("left", "lookleft.png"),
                          ("right", "lookright.png")):
            if os.path.isfile(os.path.join(HEAD_ASSETS_DIR, _vf)):
                try:
                    self._base_variants[_vn] = load_layer(_vf)
                except Exception as e:
                    print(f"[HEAD] Could not load base variant {_vf}: {e}",
                          flush=True)

        # Viseme keys -> overlay filename. Filenames are phoneme groups:
        #   aei=A/E/I open, bmp=B/M/P closed, chjsh=CH/J/SH rounded,
        #   dgknstxyz=D/G/K/N/S/T/X/Y/Z teeth, douw=D/O/U/W, ee=EE wide,
        #   fv=F/V, l=L tongue, o=O, r=R, th=TH, uhu=UH/U relaxed
        viseme_assets = {
            "AEI": "aei.png",          # open "ah/eh/ee"
            "O":   "o.png",            # rounded "oh"
            "U":   "uhu.png",          # relaxed "uh/oo"
            "E":   "ee.png",           # wide "ee"
            "F":   "fv.png",           # lower lip under teeth
            "K":   "dgknstxyz.png",    # teeth slightly open
            "L":   "l.png",            # tongue up
            "M":   "bmp.png",          # lips closed
            "S":   "dgknstxyz.png",    # teeth together
            "SH":  "chjsh.png",        # rounded forward
            "TH":  "th.png",           # tongue at teeth
            "R":   "r.png",            # r rounded
        }
        # Gaze states. center = base itself (neutral face); the two look
        # pictures are full-frame art and are also what the base face is
        # swapped to while a person is detected on that side.
        gaze_assets = {
            "left": "lookleft.png",
            "middleleft": "lookleft.png",
            "center": "base.png",
            "middleright": "lookright.png",
            "right": "lookright.png",
        }
        # No dedicated happy/sad frames in this set; fall back to neutral.
        expression_assets = {
            "happy": "base.png",
            "sad": "base.png",
        }

        try:
            # 'ai' (THINKING) and 'blink' reuse neutral/wink; visemes use
            # the phoneme-group overlays mapped above.
            for name in ['ai', 'blink'] + self.viseme_files:
                if name == 'ai': fname = 'base.png'
                elif name == 'blink': fname = 'eyes_closed.png'
                else: fname = viseme_assets.get(name)
                if not fname:
                    continue

                try:
                    layer = load_layer(fname)
                    self.head_pil[name] = layer
                    self.images[name] = ImageTk.PhotoImage(layer)
                    # Unscaled copy so a base swap can rebake this layer
                    # over a different bottom face.
                    self._raw_overlays[name] = load_layer(
                        fname, composite=False)
                except Exception as e:
                    print(f"[HEAD] Could not load {fname}: {e}", flush=True)
            for gaze, fname in gaze_assets.items():
                try:
                    layer = load_layer(fname)
                    self.head_pil_gaze[gaze] = layer
                    self.gaze_images[gaze] = ImageTk.PhotoImage(layer)
                except Exception as e:
                    print(f"[HEAD] Could not load gaze {fname}: {e}", flush=True)
            for expr, fname in expression_assets.items():
                try:
                    layer = load_layer(fname)
                    self.head_pil_expression[expr] = layer
                    self.expression_images[expr] = ImageTk.PhotoImage(layer)
                    print(f"[HEAD] Loaded expression: {expr} from {fname}", flush=True)
                except Exception as e:
                    print(f"[HEAD] Could not load expression {fname}: {e}", flush=True)

            # All layers are full-canvas, so they all stack from the origin.
            self.layer_gaze = self.canvas.create_image(0, 0, image=None, anchor="nw")
            self.layer_blink = self.canvas.create_image(0, 0, image=None, anchor="nw")
            self.layer_expression = self.canvas.create_image(0, 0, image=None, anchor="nw")
            self.layer_overlay = self.canvas.create_image(0, 0, image=None, anchor="nw")
            # Tool-wait "turned toward the chat" overlays. This set ships
            # no dedicated head_turn frames, so the look art stands in —
            # lookright.png while he's neutral, and whichever side he is
            # already tracking when the person detector has him turned.
            for _n in (1, 2, 3):
                try:
                    _layer = load_layer("lookright.png")
                    self.head_pil[f"turn_{_n}"] = _layer
                    self.turn_images[_n] = ImageTk.PhotoImage(_layer)
                except Exception as e:
                    print(f"[HEAD] Could not load turn overlay: {e}", flush=True)
            if self.turn_images:
                try:
                    self._raw_overlays["turn"] = load_layer(
                        "lookright.png", composite=False)
                except Exception as e:
                    print(f"[HEAD] Could not load turn raw: {e}", flush=True)
                self.layer_turn = self.canvas.create_image(0, 0, image=None, anchor="nw")

            # Face-mood overlays: every picture in sepianfacemood/ goes
            # through the same composite/scale path as the other head
            # layers, keyed by its filename stem. Created BEFORE the chair
            # animation layer so a running tool animation still covers it.
            _mood_dir = (self.cfg.get("face_mood_dir") or "").strip() or \
                os.path.join(BASE_DIR, "sepianfacemood")
            if os.path.isdir(_mood_dir):
                for _f in _picture_names(_mood_dir):
                    _stem = os.path.splitext(_f)[0]
                    if not _stem:
                        continue  # READMEs and other non-pictures
                    try:
                        _layer = load_layer(_f, directory=_mood_dir)
                        _key = _stem.lower()
                        self.head_pil_mood[_key] = _layer
                        self.mood_images[_key] = ImageTk.PhotoImage(_layer)
                    except Exception as e:
                        print(f"[HEAD] Could not load mood {_f}: {e}",
                              flush=True)
                if self.mood_images:
                    self.layer_mood = self.canvas.create_image(
                        0, 0, image="", anchor="nw")
                    print(f"[HEAD] Face moods: {len(self.mood_images)} "
                          f"from {_mood_dir}", flush=True)

                # Animation tools: any SUBFOLDER here is a frame sequence,
                # loaded in natural filename order (turn/turn1.png,
                # turn2.png, turn3.png). Same composite/scale path, own
                # layer directly above the mood overlay.
                for _sub in sorted(os.listdir(_mood_dir)):
                    _sub_dir = os.path.join(_mood_dir, _sub)
                    if not os.path.isdir(_sub_dir):
                        continue
                    _key = _anim_key(_sub)
                    _pils, _imgs = [], []
                    for _f in _picture_names(_sub_dir):
                        try:
                            _layer = load_layer(_f, directory=_sub_dir)
                            _pils.append(_layer)
                            _imgs.append(ImageTk.PhotoImage(_layer))
                        except Exception as e:
                            print(f"[HEAD] Could not load anim {_sub}/{_f}: "
                                  f"{e}", flush=True)
                    if not _imgs:
                        continue
                    self.head_pil_anim[_key] = _pils
                    self.anim_images[_key] = _imgs
                    if self.layer_anim is None:
                        self.layer_anim = self.canvas.create_image(
                            0, 0, image="", anchor="nw")
                    print(f"[HEAD] Face animation: {_key} "
                          f"({len(_imgs)} frame(s)) from {_sub_dir}",
                          flush=True)

            # Tool-call animation: chair1..chair7 are full-canvas frames on
            # the same 1380x752 art board as base.png, so they go through
            # the identical composite/scale path and sit on their own layer
            # ABOVE everything else (they are opaque scenes that replace the
            # face while a tool call is in flight).
            if self.cfg.get("tool_anim_enabled", True):
                _anim_dirs = [
                    self.cfg.get("tool_anim_dir") or "",
                    os.path.join(BASE_DIR, "readyfire"),
                ]
                _anim_dir = next((d for d in _anim_dirs
                                  if d and os.path.isdir(d)), None)
                if _anim_dir is None:
                    print("[HEAD] Tool animation dir not found: "
                          f"{_anim_dirs[0] or _anim_dirs[1]}", flush=True)
                else:
                    for _i in range(1, 8):
                        _f = f"chair{_i}.png"
                        if not os.path.isfile(os.path.join(_anim_dir, _f)):
                            print(f"[HEAD] Tool animation missing {_f} "
                                  f"in {_anim_dir}", flush=True)
                            continue
                        try:
                            _layer = load_layer(_f, directory=_anim_dir)
                            self.tool_anim_pil.append(_layer)
                            self.tool_anim_frames.append(
                                ImageTk.PhotoImage(_layer))
                        except Exception as e:
                            print(f"[HEAD] Could not load {_f}: {e}",
                                  flush=True)
                    if self.tool_anim_frames:
                        # Created last => topmost layer.
                        self.layer_tool_anim = self.canvas.create_image(
                            0, 0, image="", anchor="nw")
                        print(f"[HEAD] Tool animation loaded: "
                              f"{len(self.tool_anim_frames)} frame(s) "
                              f"from {_anim_dir}", flush=True)
        except Exception as e:
            print(f"Head init: {e}")


    def start_link_client(self, message_handler=None):
        """Start the SepianLinkClient connection in a background thread.

        The connection is supervised: if the link drops (SepianLink
        restarts, the network blips, the app is restarted under a stale
        socket) this reconnects on a backoff instead of staying
        permanently deaf. Without the retry, every satellite query is
        silently dropped by SepianLink as "no controller connected" and
        the node just stops responding to voice with no error anywhere.
        """
        if self._link_connected or self._link_connect_thread is not None:
            return
        if message_handler:
            self.link_client.set_message_handler(message_handler)
        self._link_stop = False

        def run_loop():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            backoff = 2.0
            try:
                while not self._link_stop:
                    try:
                        ok = loop.run_until_complete(
                            self.link_client.connect())
                    except Exception as e:
                        ok = False
                        print(f"[VisualHead] SepianLinkClient error: {e}",
                              flush=True)

                    if ok and self.link_client.is_running:
                        self._link_connected = True
                        backoff = 2.0
                        print("[VisualHead] SepianLinkClient connected",
                              flush=True)
                        # Park the loop until _listen() ends, which happens
                        # when the socket dies.
                        loop.run_until_complete(
                            self.link_client.wait_disconnected())
                        self._link_connected = False
                        if self._link_stop:
                            break
                        print("[VisualHead] SepianLink dropped; "
                              f"reconnecting in {backoff:.0f}s", flush=True)
                    else:
                        self._link_connected = False
                        if self._link_stop:
                            break
                        print(f"[VisualHead] SepianLink connect failed; "
                              f"retrying in {backoff:.0f}s", flush=True)

                    time.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
            finally:
                self._link_connected = False
                loop.close()

        self._link_connect_thread = threading.Thread(target=run_loop,
                                                    daemon=True)
        self._link_connect_thread.start()

    def set_state(self, state):
        with self._state_lock:
            self.state = state
            if state != "SPEAKING":
                self._viseme_seq = []
                self._viseme_idx = 0
                self._lip_sync_active = False

    def begin_tool_wait(self):
        """Called on the query worker thread when a tool call starts
        blocking (or keeps blocking). Idempotent: later tools in the
        same round keep the original start time so the turn
        progression spans the whole wait."""
        with self._state_lock:
            if self._tool_wait_start is None:
                self._tool_wait_start = time.time()
                # First tool call of this turn: kick off the chair
                # animation (frames step at tool_anim_frame_seconds, then
                # hold on the last one until end_tool_wait()).
                self._tool_anim_start = self._tool_wait_start

    def end_tool_wait(self):
        """Back to the default face — his next turn has started, or
        the turn was interrupted. Safe to call when no wait is active."""
        with self._state_lock:
            self._tool_wait_start = None
            self._tool_anim_start = None

    def tool_anim_frame_index(self, now=None):
        """0-based index of the chair frame on screen right now, or None
        when the tool-call animation isn't running.

        Frames step every tool_anim_frame_seconds from the first tool call
        of the turn; the last frame is then held until end_tool_wait()
        clears the wait. Shared by the main canvas and any other view of
        the head (fullscreen head plugin) so every view runs off the same
        clock — it reads state under the lock and returns a plain int."""
        with self._state_lock:
            start = self._tool_anim_start
            count = len(self.tool_anim_frames)
        if start is None or count <= 0:
            return None
        try:
            step = float(self.cfg.get("tool_anim_frame_seconds", 0.75))
        except (TypeError, ValueError):
            step = 0.75
        step = max(0.05, step)
        if now is None:
            now = time.time()
        idx = int(max(0.0, now - start) / step)
        return min(idx, count - 1)

    # ------------------------------------------------------------------
    # Face-mood overlays (sepianfacemood/ — cosmetic expression tools)
    # ------------------------------------------------------------------
    def mood_names(self):
        """Available moods: picture filenames minus extension, lowercased.
        These are exactly the tool names FaceMoodPlugin advertises."""
        return sorted(self.mood_images.keys())

    def set_mood(self, name, duration=None):
        """Show a face-mood overlay until cleared (or for `duration` seconds).

        `name` is a picture filename from sepianfacemood/, with or without
        its extension, in any case. Called from the query worker thread via
        the plugin, so it only mutates state under the lock — the canvas is
        repainted by update_animation() on the Tk thread. Returns True when
        that picture is loaded."""
        if not name:
            return False
        key = os.path.splitext(str(name).strip())[0].lower()
        try:
            dur = float(duration) if duration not in (None, "") else 0.0
        except (TypeError, ValueError):
            dur = 0.0
        with self._state_lock:
            if key not in self.mood_images:
                return False
            self._mood_active = key
            self._mood_until = (time.time() + dur) if dur > 0 else None
            # Last expression wins: a still picture replaces a running
            # folder animation (the plugin clears both on "clear", but a
            # fresh mood shouldn't sit invisibly under one).
            self._anim_active = None
            self._anim_start = None
            self._anim_until = None
        print(f"[HEAD] Mood: {key}"
              + (f" for {dur:g}s" if dur > 0 else " (sticky)"), flush=True)
        return True

    def clear_mood(self):
        """Back to the normal face. Safe to call when nothing is showing."""
        with self._state_lock:
            if self._mood_active is not None:
                print(f"[HEAD] Mood cleared (was {self._mood_active})",
                      flush=True)
            self._mood_active = None
            self._mood_until = None

    def mood_key_now(self, now=None):
        """Key of the mood overlay that should be on screen right now
        (expiry handled), or None. Shared with the fullscreen head view so
        both canvases always agree."""
        with self._state_lock:
            key = self._mood_active
            until = self._mood_until
        if key is None:
            return None
        if until is not None and (now if now is not None
                                  else time.time()) >= until:
            self.clear_mood()
            return None
        return key

    # ------------------------------------------------------------------
    # Folder animations (sepianfacemood/<folder>/ — sequence tools)
    # ------------------------------------------------------------------
    def anim_names(self):
        """Available animation tools: subfolder names, normalised the same
        way FaceMoodPlugin advertises them (extension stripped, lowercased).
        These are the extra tool names alongside mood_names()."""
        return sorted(self.anim_images.keys())

    def anim_frame_seconds(self):
        """Seconds each frame of a folder animation is shown."""
        try:
            step = float(self.cfg.get("face_anim_frame_seconds", 0.75))
        except Exception:
            step = 0.75
        return max(0.05, step)

    def set_anim(self, name, duration=None):
        """Play a folder's frames one per 0.75 s, looping, for `duration`
        seconds (default: cfg face_anim_duration = 30). duration <= 0 means
        until cleared.

        Like set_mood() this is called from the query worker thread, so it
        only mutates state under the lock — update_animation() on the Tk
        thread repaints. Returns True when that folder is loaded."""
        if not name:
            return False
        key = _anim_key(name)
        if duration in (None, ""):
            try:
                dur = float(self.cfg.get("face_anim_duration", 30.0))
            except Exception:
                dur = 30.0
        else:
            try:
                dur = float(duration)
            except (TypeError, ValueError):
                dur = 0.0
        with self._state_lock:
            if key not in self.anim_images:
                return False
            now = time.time()
            self._anim_active = key
            self._anim_start = now
            self._anim_until = (now + dur) if dur > 0 else None
            # Last expression wins: the sequence covers a still mood.
            self._mood_active = None
            self._mood_until = None
        print(f"[HEAD] Animation: {key} "
              f"({len(self.anim_images[key])} frame(s), "
              f"{self.anim_frame_seconds():g}s/frame)"
              + (f" for {dur:g}s" if dur > 0 else " (until clear)"),
              flush=True)
        return True

    def clear_anim(self):
        """Stop a running folder animation. Safe when nothing is playing."""
        with self._state_lock:
            if self._anim_active is not None:
                print(f"[HEAD] Animation stopped "
                      f"(was {self._anim_active})", flush=True)
            self._anim_active = None
            self._anim_start = None
            self._anim_until = None

    def anim_state(self, now=None):
        """(folder key, frame index) of the animation that should be on
        screen right now (expiry handled), or None. Shared with the
        fullscreen view so both canvases always show the same frame."""
        with self._state_lock:
            key = self._anim_active
            start = self._anim_start
            until = self._anim_until
            count = len(self.anim_images.get(key) or ())
        if key is None or not count or start is None:
            return None
        if now is None:
            now = time.time()
        if until is not None and now >= until:
            self.clear_anim()
            return None
        idx = int(max(0.0, now - start) / self.anim_frame_seconds())
        return (key, idx % count)

    @staticmethod
    def _turn_stage(elapsed):
        """Seconds waited -> overlay step: 0 = default (no overlay),
        then head_turn_1, _2, _3 which he holds until his next turn."""
        if elapsed >= 2.4:
            return 3
        if elapsed >= 1.6:
            return 2
        if elapsed >= 0.8:
            return 1
        return 0

    def set_tts_text(self, text):
        with self._tts_text_lock:
            self._tts_text = text

    def set_gaze(self, gaze):
        """Where he's looking: center, middleleft, middleright, left, right.

        The two extreme look pictures are not a fading overlay — they
        SWAP THE BASE FACE, so a person standing on that side keeps him
        looking that way through thinking, speaking and idle until the
        detector reports another side (or nobody at all). Swapping the
        base means re-baking several full-head layers, which only the Tk
        thread may do, so this records the zone and schedules the rebuild
        — and does nothing at all when the zone hasn't changed.

        Called from the manager plugin's monitor thread."""
        if gaze not in ("center", "middleleft", "middleright", "left", "right"):
            gaze = "center"
        variant = self._gaze_variant(gaze)
        with self._state_lock:
            changed = self.gaze != gaze
            self.gaze = gaze
        if changed:
            print(f"[HEAD] Gaze: {gaze}", flush=True)
        if self._base_variants and variant != self._base_variant:
            self._schedule_base_variant(variant)

    @staticmethod
    def _gaze_variant(zone):
        """Gaze zone -> base-face variant ('left', 'center' or 'right').

        The in-between zones follow their side: middleleft still counts
        as looking left, so the far-left/far-right art is what he turns
        to as soon as the person crosses that line."""
        if zone in ("left", "middleleft"):
            return "left"
        if zone in ("right", "middleright"):
            return "right"
        return "center"

    def _schedule_base_variant(self, variant):
        """Request a base-face swap for the Tk thread.

        set_gaze() runs on the detector's monitor thread and Tk may only
        be touched by the main thread, so all this does is raise a
        pending flag — update_animation() (driven every 40ms by the app's
        animation loop) is what actually performs the rebuild. The flag
        is read/written as a single reference, so no locking is needed."""
        if variant not in self._base_variants:
            return
        self._pending_base_variant = variant

    def _apply_base_variant(self, variant):
        """Rebuild the baked face layers over a different bottom face.

        Runs on the Tk thread only. The visemes, blink and head-turn
        frames are full-head redraws, so they all have to be re-composited
        over the new base (~17 PhotoImages) — which is why this only
        happens when the side the person is on actually changes, never on
        every detector tick."""
        src = self._base_variants.get(variant)
        if self._pending_base_variant == variant:
            self._pending_base_variant = None
        if src is None or variant == self._base_variant:
            return
        try:
            # Park the outgoing images: canvas items may still point at
            # them until update_animation() re-points everything below,
            # and a PhotoImage deletes its Tk image when it's collected.
            retired = [self.images.get(k) for k in ("base", "ai", "blink")]
            retired += [self.images.get(n) for n in self.viseme_files]
            retired += list(self.turn_images.values())
            retired += list(self.expression_images.values())
            retired = [im for im in retired if im is not None]

            self._base_variant = variant
            self.head_pil["base"] = src
            self.images["base"] = ImageTk.PhotoImage(src)
            # The thinking face is the base face itself, so it follows.
            self.head_pil["ai"] = src
            self.images["ai"] = ImageTk.PhotoImage(src)

            # Blink + visemes, rebaked over the new base.
            for name in ["blink"] + self.viseme_files:
                raw = self._raw_overlays.get(name)
                if raw is None:
                    continue
                baked = Image.alpha_composite(src, raw)
                self.head_pil[name] = baked
                self.images[name] = ImageTk.PhotoImage(baked)

            # Head-turn overlays (same art for all three stages). He only
            # glances toward the chat from a neutral face — if he's already
            # tracking someone on one side, the tool-wait turn keeps him on
            # that side instead of snapping him the other way.
            raw_turn = self._raw_overlays.get("turn")
            for stage in list(self.turn_images):
                baked = (Image.alpha_composite(src, raw_turn)
                         if variant == "center" and raw_turn is not None
                         else src)
                self.head_pil[f"turn_{stage}"] = baked
                self.turn_images[stage] = ImageTk.PhotoImage(baked)

            # Expressions are base.png stand-ins, so they follow the base,
            # and an active one must immediately show the new face.
            for expr in list(self.expression_images):
                self.head_pil_expression[expr] = src
                self.expression_images[expr] = ImageTk.PhotoImage(src)
            if self._expression_active and self._expression_image_key:
                self._expression_image = self.expression_images.get(
                    self._expression_image_key)

            self.canvas.itemconfig(self._layer_base, image=self.images["base"])
            self._pil_version += 1
            print(f"[HEAD] Base face -> {variant}", flush=True)
            # One pass re-points overlay/blink/gaze/turn/mood/chair items.
            self.update_animation()
            retired.clear()
        except Exception as e:
            print(f"[HEAD] Base face {variant} failed: {e}", flush=True)

    def pil_version(self):
        """Counter bumped whenever the baked face layers are rebuilt, so
        other views of the head (fullscreen) know when to re-scale."""
        return self._pil_version

    def set_expression(self, expression, duration_seconds=60.0):
        with self._state_lock:
            if expression == "neutral":
                # Clear expression
                self._expression_active = False
                self._expression_image = None
                self._expression_image_key = None
                print(f"[HEAD] Expression cleared", flush=True)
            elif expression in self.expression_images:
                self._expression_active = True
                self._expression_until = time.time() + duration_seconds
                self._expression_image = self.expression_images[expression]
                self._expression_image_key = expression
                print(f"[HEAD] Expression set: {expression} for {duration_seconds}s", flush=True)
            else:
                print(f"[HEAD] Unknown expression: {expression}", flush=True)

    def start_lip_sync(self, duration_seconds=0.0, playback_start_time=None,
                       viseme_seq=None):
        with self._tts_text_lock:
            text = self._tts_text
        target_ms = duration_seconds * 1000.0 if duration_seconds > 0 else None
        # Use the actual playback start time if provided, otherwise fall back to now
        start_time = playback_start_time if playback_start_time is not None else time.time()
        with self._state_lock:
            if viseme_seq:
                self._viseme_seq = list(viseme_seq)
            else:
                self._viseme_seq = text_to_viseme_sequence(text, target_ms)
            self._viseme_idx = 0
            self._viseme_start = start_time
            self._lip_sync_active = True
            self._lip_sync_duration = duration_seconds
        print(f"[HEAD] Lip sync: {len(self._viseme_seq)} visemes, dur={duration_seconds:.2f}s, start_time={start_time:.3f}", flush=True)

    def stop_lip_sync(self):
        with self._state_lock:
            self._lip_sync_active = False
            self._viseme_seq = []
            self._viseme_idx = 0
        print(f"[HEAD] Lip sync stopped", flush=True)

    def clear_tts_text(self):
        with self._tts_text_lock: self._tts_text = ""
        with self._state_lock:
            self._viseme_seq = []
            self._viseme_idx = 0
            self._lip_sync_active = False

    def _get_current_viseme(self):
        with self._state_lock:
            seq = self._viseme_seq
            idx = self._viseme_idx
            start = self._viseme_start
            active = self._lip_sync_active
            duration = self._lip_sync_duration

        if not seq or not active:
            return None

        now = time.time()
        # Use actual elapsed time since playback start (no hardcoded offset needed)
        elapsed_ms = (now - start) * 1000.0

        if duration > 0 and elapsed_ms >= duration * 1000.0:
            return None

        total_seq_ms = sum(d for _, d in seq)
        if total_seq_ms <= 0:
            return seq[0][0] if seq else None

        # Past the end of the fitted track the mouth rests closed instead
        # of freezing open on the last viseme.
        if elapsed_ms >= total_seq_ms:
            return None

        position_ms = elapsed_ms

        cumulative = 0
        for i, (viseme, dur) in enumerate(seq):
            cumulative += dur
            if position_ms < cumulative:
                if i != idx:
                    with self._state_lock:
                        self._viseme_idx = i
                return viseme

        return None

    def update_animation(self):
        if not self.images or self.layer_overlay is None: return
        with self._state_lock:
            state = self.state
            gaze = self.gaze
            expr_active = self._expression_active
            expr_until = self._expression_until
            expr_image = self._expression_image
            turn_wait = self._tool_wait_start
        now = time.time()
        # A base-face swap requested from another thread (the person
        # detector saying "someone's on the left/right") lands here —
        # this loop is the Tk thread, so it's the safe place for it.
        pending = self._pending_base_variant
        if pending is not None and pending != self._base_variant:
            self._apply_base_variant(pending)
        # Check if expression has expired
        if expr_active and now >= expr_until:
            with self._state_lock:
                self._expression_active = False
                self._expression_image = None
                self._expression_image_key = None
            expr_active = False
            expr_image = None
            print(f"[HEAD] Expression expired, returning to normal", flush=True)
        if state == "SPEAKING":
            self._blink_active = False
            self._blink_until = 0.0
            self._next_blink_at = now + random.uniform(2.5, 5.0)
        elif now >= self._next_blink_at:
            self._blink_active = True
            self._blink_until = now + 0.16
            self._next_blink_at = now + random.uniform(2.5, 5.0)
        if self._blink_active and now >= self._blink_until:
            self._blink_active = False
        current = None
        viseme_name = None
        if state == "THINKING": current = self.images.get('ai')
        elif state == "SPEAKING":
            viseme_name = self._get_current_viseme()
            if viseme_name:
                if viseme_name in self.images: current = self.images.get(viseme_name)
                # Send viseme to remote head via SepianLink
                if hasattr(self, 'link_client') and self.link_client:
                    try:
                        # Use threadsafe call since update_animation is sync
                        asyncio.run_coroutine_threadsafe(
                            self.link_client.send({"type": "viseme", "id": viseme_name}),
                            self.link_client_loop
                        )
                    except Exception:
                        pass
        try:
            # Expression layer overrides gaze when active
            if self.layer_expression is not None:
                if expr_active and expr_image:
                    self.canvas.itemconfig(self.layer_expression, image=expr_image)
                    # Hide gaze layer when expression is active
                    self.canvas.itemconfig(self.layer_gaze, image="")
                else:
                    self.canvas.itemconfig(self.layer_expression, image="")
                    if self.layer_gaze is not None:
                        self.canvas.itemconfig(
                            self.layer_gaze, image=self.gaze_images.get(gaze)
                        )
            if self.layer_blink is not None:
                self.canvas.itemconfig(
                    self.layer_blink,
                    image=self.images.get("blink") if self._blink_active else "",
                )
            self.canvas.itemconfig(self.layer_overlay, image=current)
            # Tool-wait head turn: step default -> turn_1 -> turn_2 ->
            # turn_3 while the worker is blocked inside a tool call.
            # Cleared -> empty string, i.e. back to the default face.
            if self.layer_turn is not None:
                turn_img = ""
                if turn_wait is not None:
                    stage = self._turn_stage(now - turn_wait)
                    if stage:
                        turn_img = self.turn_images.get(stage, "")
                self.canvas.itemconfig(self.layer_turn, image=turn_img)
            # Tool-call animation: chair1..chair7 played one frame every
            # tool_anim_frame_seconds from the first tool call of the turn,
            # then the last frame is held until end_tool_wait() fires (the
            # model is about to deliver its reply).
            if self.layer_tool_anim is not None:
                _idx = self.tool_anim_frame_index(now)
                frame_img = (self.tool_anim_frames[_idx]
                             if _idx is not None else "")
                self.canvas.itemconfig(self.layer_tool_anim, image=frame_img)
            # Face-mood overlay: on top of every head layer except the
            # chair animation, in every state — except while a viseme is
            # actively rendering, so his mouth keeps moving when he talks.
            if self.layer_mood is not None:
                mood_key = self.mood_key_now(now)
                mood_img = ""
                if mood_key and not (state == "SPEAKING" and viseme_name):
                    mood_img = self.mood_images.get(mood_key, "")
                self.canvas.itemconfig(self.layer_mood, image=mood_img)
            # Folder animation: same rules as the mood overlay one layer
            # up — above it, below the chair, hidden while a viseme renders.
            # anim_state() owns the clock (frame every face_anim_frame_seconds,
            # looping) so the fullscreen view picks the identical frame.
            if self.layer_anim is not None:
                anim_img = ""
                _st = self.anim_state(now)
                if _st and not (state == "SPEAKING" and viseme_name):
                    anim_img = self.anim_images[_st[0]][_st[1]]
                self.canvas.itemconfig(self.layer_anim, image=anim_img)
        except Exception as e:
            print(f"[HEAD] Animation Error: {e}", flush=True)
