#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hand_mouse.py - your hand becomes the pointer.

Once Sepian's person detector recognises you, pointing at the screen with your
hand moves the mouse pointer, and closing your hand into a fist clicks. While
the hand is seen the pointer becomes a red bullseye scope. Nobody recognised
means the hand is ignored: the desk stays under the mouse.

    python plugins/hand_mouse.py                 # run until Ctrl+C
    python plugins/hand_mouse.py --dry-run       # log moves, touch nothing
    python plugins/hand_mouse.py --self-test

Where the identity comes from: plugins/person_detector.py writes a presence
signal (SIGNAL_FILE) that carries ``known``/``name``. That file is the gate.

How the hand is found: OpenCV only, no model downloads. The hand is segmented
by skin colour, and its convexity defects separate the fingers. The farthest
hull point from the palm is the index fingertip that drives the pointer; a
closed hand (no separated fingers) is the click.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

try:
    from plugins import hand_session
except ImportError:                                   # run from plugins/
    import hand_session

ROOT = Path(__file__).resolve().parent.parent
# The same file plugins/person_detector.py publishes to.
SIGNAL_FILE = Path(os.environ.get("SEPIAN_PERSON_SIGNAL",
                                  "/home/davel/Sepian-Unified-Workspace/sepian_person_signal"))
LOG = ROOT / "logs" / "hand_mouse.log"
PREVIEW_FILE = Path(os.environ.get(
    "SEPIAN_PREVIEW_FILE",
    str(Path.home() / "Sepian-Unified-Workspace" / "sepian_camera_preview.png")))
PID_FILE = Path(os.environ.get(
    "SEPIAN_HAND_MOUSE_PID", str(ROOT / "logs" / "hand_mouse.pid")))

# Camera frame coordinates are mapped from this central band to the whole
# screen: reaching the very edge of a webcam frame is uncomfortable, so the
# usable area is inset and stretched back out.
FRAME_MARGIN_X = 0.18
FRAME_MARGIN_Y = 0.16
SMOOTHING = 0.35            # exponential smoothing, 1.0 = no smoothing
DEAD_ZONE_PX = 2
FIST_CONFIRM = 2            # frames a gesture must repeat before it counts
POINT_CONFIRM = 2
READ_TIMEOUT = 1.5          # seconds a camera read may take before a reopen
MIN_HAND_AREA = 0.012       # fraction of the frame
# Defects shallower than this are contour wobble, not the gap between two
# separated fingers: a closed fist has to read as closed or it never clicks.
FINGER_DEPTH = 0.45         # defect depth, relative to hand size
FINGER_MIN_PX = 10          # and never trust a defect smaller than this
EDGE_MARGIN = 0.02          # a tip this close to the frame edge is unknown
KNOWN_MAX_AGE = 2.5         # seconds a recognition stays valid


def already_running() -> int | None:
    """The pid of a live pointer, so two never fight over the mouse."""
    try:
        pid = int(PID_FILE.read_text().strip())
    except (OSError, ValueError):
        return None
    if pid == os.getpid():
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return pid


def take_lock() -> int | None:
    """Claim the pointer slot; returns the other pid when already taken."""
    other = already_running()
    if other is not None:
        return other
    try:
        PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(os.getpid()))
    except OSError:
        pass
    return None


def drop_lock() -> None:
    try:
        if int(PID_FILE.read_text().strip()) == os.getpid():
            PID_FILE.unlink()
    except (OSError, ValueError):
        pass


def log(message: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%F %T')} {message}\n")
    except OSError:
        pass
    print(message, flush=True)


# ---------------------------------------------------------------- the gate
def recognised_person(signal_path: Path = SIGNAL_FILE,
                      max_age: float = KNOWN_MAX_AGE,
                      now: float | None = None) -> str | None:
    """The name in the presence signal, or None when nobody known is there."""
    moment = time.time() if now is None else now
    try:
        if moment - signal_path.stat().st_mtime > max_age:
            return None                  # stale: the detector stopped
        payload = json.loads(signal_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not payload.get("known"):
        return None
    name = str(payload.get("name") or "").strip()
    return name or None


# ------------------------------------------------------------- the hand
def hand_point(frame, cv2, np):
    """Find the pointing hand in a BGR frame.

    Returns (point, gesture, fingers): point is the normalised (x, y) of the
    fingertip, gesture is "point", "fist" or None when no hand is seen, and
    fingers is how many separated fingers were counted. A bad frame gives no
    hand instead of stopping the pointer.
    """
    try:
        return _find_hand(frame, cv2, np)
    except Exception:                         # noqa: BLE001
        return None, None, 0


def _find_hand(frame, cv2, np):
    height, width = frame.shape[:2]
    small = cv2.resize(frame, (320, int(320 * height / max(width, 1))))
    blur = cv2.GaussianBlur(small, (5, 5), 0)
    skin = cv2.cvtColor(blur, cv2.COLOR_BGR2YCrCb)
    mask = cv2.inRange(skin, (0, 133, 77), (255, 173, 127))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None, None, 0

    # Largest blob first. A blob is allowed to run off frame — an arm
    # crossing the bottom edge is the normal case — so the edge is handled
    # in _read_hand, where only the fingertip has to be in shot.
    mask_h, mask_w = mask.shape[:2]
    for candidate in sorted(contours, key=cv2.contourArea, reverse=True):
        area = cv2.contourArea(candidate)
        if area < MIN_HAND_AREA * mask_w * mask_h:
            break
        found = _read_hand(candidate, area, cv2, np, mask, mask_w, mask_h)
        if found is not None:
            return found
    return None, None, 0


def _read_hand(hand, area, cv2, np, mask, mask_w, mask_h):
    """Point, gesture and finger count for one skin blob.

    Only the fingertip is checked against the frame edge: hull points that
    sit on the border are not candidates for it, since a clipped tip just
    reports the edge and would fling the pointer to a screen corner. A
    forearm leaving the bottom of the frame therefore costs nothing.
    """
    hull = cv2.convexHull(hand, returnPoints=False)
    hull_points = cv2.convexHull(hand, returnPoints=True)
    if len(hull) < 3:
        return None

    # Separated fingers show up as deep defects between hull points.
    fingers = 0
    try:
        defects = cv2.convexityDefects(hand, hull)
    except cv2.error:
        defects = None
    hand_scale = math.sqrt(area)
    if defects is not None:
        # OpenCV 4 gives (N, 1, 4); OpenCV 5 gives (N, 4).
        for row in np.asarray(defects).reshape(-1, 4):
            _start, _end, _far, distance = (int(value) for value in row)
            depth = distance / 8.0
            if depth > FINGER_DEPTH * hand_scale and depth > FINGER_MIN_PX:
                fingers += 1

    moments = cv2.moments(hand)
    if moments["m00"]:
        palm = (moments["m10"] / moments["m00"], moments["m01"] / moments["m00"])
    else:
        palm = (float(hand.mean(axis=0)[0][0]), float(hand.mean(axis=0)[0][1]))

    if fingers <= 0:
        # Closed hand: click where it is, no fingertip to track.
        return ((palm[0] / mask_w, palm[1] / mask_h), "fist", 0)

    margin_x = max(2.0, mask_w * EDGE_MARGIN)
    margin_y = max(2.0, mask_h * EDGE_MARGIN)

    def in_shot(hull_point):
        px, py = hull_point[0]
        return (margin_x < px < mask_w - margin_x
                and margin_y < py < mask_h - margin_y)

    inside = [p for p in hull_points if in_shot(p)]
    if not inside:
        return None                  # every candidate tip is on the edge

    # Where does the blob leave the frame? Whichever edge it holds the most
    # of is the arm; the fingertip points away from there, so aim the search
    # the other way instead of trusting a centroid the arm has dragged.
    edges = {
        (0.0, 1.0): int(np.count_nonzero(mask[0, :])),
        (0.0, -1.0): int(np.count_nonzero(mask[mask_h - 1, :])),
        (1.0, 0.0): int(np.count_nonzero(mask[:, 0])),
        (-1.0, 0.0): int(np.count_nonzero(mask[:, mask_w - 1])),
    }
    arm_step, arm_pixels = max(edges.items(), key=lambda item: item[1])

    if arm_pixels >= 3:
        ax, ay = arm_step

        def reach(hull_point):
            return hull_point[0][0] * ax + hull_point[0][1] * ay

        farthest = max(inside, key=reach)
        # Only the tip matters: if a clipped hull point reaches further along
        # that direction, the fingertip itself is out of shot.
        if any(not in_shot(p) and reach(p) > reach(farthest) + 1.0
               for p in hull_points):
            return None
    else:
        farthest = max(inside,
                       key=lambda p: (p[0][0] - palm[0]) ** 2
                       + (p[0][1] - palm[1]) ** 2)

    return ((float(farthest[0][0]) / mask_w, float(farthest[0][1]) / mask_h),
            "point", fingers)


# --------------------------------------------------------------- mapping
class HandPointer:
    """Turns hand positions into pointer movement and clicks."""

    def __init__(self, screen=(1920, 1080), smoothing: float = SMOOTHING):
        self.screen = screen
        self.smoothing = smoothing
        self.position = None
        self.pressed = False
        self.person = None
        self.last_move = None
        self.moves = 0
        self.clicks = 0
        self.gesture = None          # stable gesture after debounce
        self._seen = None            # gesture seen on this frame
        self._seen_frames = 0
        self._fist_target = None     # palm spot when the fist closed
        self._fist_position = None   # pointer spot when the fist closed

    def set_person(self, name: str | None):
        """Called with the recognised name, or None when nobody is known."""
        if name != self.person:
            log(f"person: {name or 'none'}")
        self.person = name
        if name is None:
            self.pressed = False            # never leave the button held
            self._forget_hand()

    def _forget_hand(self):
        self.gesture = None
        self._seen = None
        self._seen_frames = 0
        self._fist_target = None
        self._fist_position = None

    def _to_screen(self, point):
        nx, ny = point
        sx = (nx - FRAME_MARGIN_X) / max(1e-6, 1 - 2 * FRAME_MARGIN_X)
        sy = (ny - FRAME_MARGIN_Y) / max(1e-6, 1 - 2 * FRAME_MARGIN_Y)
        sx = min(1.0, max(0.0, sx))
        sy = min(1.0, max(0.0, sy))
        return int(round(sx * (self.screen[0] - 1))), int(round(sy * (self.screen[1] - 1)))

    def _stable_gesture(self, gesture):
        """A gesture counts only after it repeats, so flicker never clicks."""
        if gesture == self._seen:
            self._seen_frames += 1
        else:
            self._seen = gesture
            self._seen_frames = 1
        if self.gesture is None:
            return gesture                  # first reading: trust it at once
        if gesture == self.gesture:
            return self.gesture
        needed = FIST_CONFIRM if gesture == "fist" else POINT_CONFIRM
        if self._seen_frames >= needed:
            return gesture
        return self.gesture

    def update(self, point, gesture) -> dict:
        """One frame of hand data. Returns what the caller should do."""
        action = {"move": None, "click": False, "release": False}
        if self.person is None or point is None or gesture is None:
            self._forget_hand()
            if self.pressed:
                self.pressed = False
                action["release"] = True
            return action

        target = self._to_screen(point)
        stable = self._stable_gesture(gesture)
        if stable != self.gesture:
            # A fist closes on the spot: the pointer stays where the fingertip
            # left it, so the click lands on the target it was pointing at.
            self.gesture = stable
            if stable == "fist":
                self._fist_target = target
                self._fist_position = self.position or target
            else:
                self._fist_target = None
                self._fist_position = None

        if self.gesture == "fist":
            # Drag: follow how far the palm moved since the fist closed. The
            # palm sits away from the fingertip, so never chase it directly.
            if self._fist_target is not None and self._fist_position is not None:
                self.position = (
                    self._fist_position[0] + target[0] - self._fist_target[0],
                    self._fist_position[1] + target[1] - self._fist_target[1],
                )
        elif self.position is None:
            self.position = target
        elif gesture == "point":         # do not chase a palm mid-transition
            dx = target[0] - self.position[0]
            dy = target[1] - self.position[1]
            # Fast moves get less smoothing so the pointer does not lag.
            span = max(1.0, float(max(self.screen)))
            factor = min(1.0, self.smoothing + (math.hypot(dx, dy) / span) * 6.0)
            self.position = (self.position[0] + dx * factor,
                             self.position[1] + dy * factor)

        moved = None
        if self.position is not None:
            self.position = (
                min(max(self.position[0], 0), self.screen[0] - 1),
                min(max(self.position[1], 0), self.screen[1] - 1),
            )
            moved = (int(round(self.position[0])), int(round(self.position[1])))
        if moved is not None and (self.last_move is None or (
                abs(moved[0] - self.last_move[0]) >= DEAD_ZONE_PX or
                abs(moved[1] - self.last_move[1]) >= DEAD_ZONE_PX)):
            action["move"] = moved
            self.last_move = moved
            self.moves += 1

        if self.gesture == "fist" and not self.pressed:
            self.pressed = True
            action["click"] = True
            self.clicks += 1
        elif self.gesture == "point" and self.pressed:
            self.pressed = False
            action["release"] = True
        return action


# ---------------------------------------------------------------- X11 bits
class X11Pointer:
    """The real pointer, through XTEST."""

    def __init__(self, display_name: str | None = None):
        from Xlib import X, display
        from Xlib.ext import xtest
        self.X = X
        self.xtest = xtest
        self.display = display.Display(display_name)
        self.screen = self.display.screen()
        self.size = (self.screen.width_in_pixels, self.screen.height_in_pixels)

    def move(self, x: int, y: int):
        self.xtest.fake_input(self.display, self.X.MotionNotify, x=int(x), y=int(y))
        self.display.sync()

    def press(self):
        self.xtest.fake_input(self.display, self.X.ButtonPress, 1)
        self.display.sync()

    def release(self):
        self.xtest.fake_input(self.display, self.X.ButtonRelease, 1)
        self.display.sync()


# --------------------------------------------------- bullseye scope cursor
SCOPE_SIZE = 48              # cursor bitmap, pixels
SCOPE_RED = (65535, 9000, 9000)
SCOPE_WHITE = (65535, 65535, 65535)
SCOPE_LINGER = 1.2           # seconds the scope stays after the hand leaves
SCOPE_SWEEP = 0.5            # seconds between checks for new windows


class ScopeCursor:
    """Shows the pointer as a red bullseye scope while the hand is detected.

    The X cursor belongs to a window, not to the pointer alone, so the scope
    cursor is set on every viewable window and put back when the hand leaves.
    """

    def __init__(self, display_name: str | None = None):
        from Xlib import X, display
        self.X = X
        self.display = display.Display(display_name)
        self.root = self.display.screen().root
        self.cursor = self._make_cursor()
        self.shown = False
        self.last_seen = 0.0
        self.last_sweep = 0.0
        self.marked = {}                 # window id -> window object

    def _paint(self, pixmap, width):
        X = self.X
        centre = SCOPE_SIZE // 2
        gc = pixmap.create_gc(foreground=1, background=0, line_width=width,
                              cap_style=X.CapRound, join_style=X.JoinRound)
        radius = 16
        pixmap.arc(gc, centre - radius, centre - radius,
                   2 * radius, 2 * radius, 0, 360 * 64)
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            pixmap.line(gc, centre + dx * 6, centre + dy * 6,
                        centre + dx * 12, centre + dy * 12)
            pixmap.line(gc, centre + dx * 19, centre + dy * 19,
                        centre + dx * 21, centre + dy * 21)
        dot = max(1, width // 2)
        pixmap.fill_arc(gc, centre - dot, centre - dot,
                        2 * dot + 1, 2 * dot + 1, 0, 360 * 64)
        gc.free()

    def _make_cursor(self):
        size = SCOPE_SIZE
        source = self.root.create_pixmap(size, size, 1)
        mask = self.root.create_pixmap(size, size, 1)
        for pixmap in (source, mask):
            gc = pixmap.create_gc(foreground=0)
            pixmap.fill_rectangle(gc, 0, 0, size, size)
            gc.free()
        self._paint(mask, 5)             # wide white outline (mask only)
        self._paint(source, 2)           # red scope lines
        cursor = source.create_cursor(mask, SCOPE_RED, SCOPE_WHITE,
                                      size // 2, size // 2)
        source.free()
        mask.free()
        return cursor

    def _set_cursor_on(self, window, force=False):
        if not force and window.id in self.marked:
            return
        try:
            attrs = window.get_attributes()
            if attrs.win_class != self.X.InputOutput:
                return                      # input-only windows refuse cursors
            window.change_attributes(cursor=self.cursor)
            self.marked[window.id] = window
        except Exception:                    # window went away
            pass

    def _apply_to_windows(self, force=False):
        pending = [self.root]
        while pending:
            window = pending.pop()
            try:
                children = window.query_tree().children
            except Exception:                # window was destroyed
                continue
            pending.extend(children)
            self._set_cursor_on(window, force)

    def _restore(self):
        for window in list(self.marked.values()):
            try:
                window.change_attributes(cursor=0)   # 0 = normal cursor
            except Exception:
                pass
        self.marked.clear()

    def update(self, hand_seen: bool, now: float | None = None) -> None:
        """Call each frame with True while a hand is seen."""
        moment = time.time() if now is None else now
        if hand_seen:
            self.last_seen = moment
            if not self.shown:
                self.shown = True
                self._apply_to_windows()
                self.last_sweep = moment
        elif self.shown and moment - self.last_seen > SCOPE_LINGER:
            self.shown = False
            self._restore()
            self._sync()
            return
        if self.shown and moment - self.last_sweep >= SCOPE_SWEEP:
            self.last_sweep = moment
            # Re-apply: an app can change its own cursor while we point at it.
            self._apply_to_windows(force=True)
        if self.shown:
            self._sync()

    def _sync(self):
        try:
            self.display.sync()
        except Exception:                    # a window died mid-sweep
            pass

    def close(self) -> None:
        try:
            if self.shown:
                self.shown = False
                self._restore()
                self._sync()
        except Exception:
            pass
        try:
            self.display.close()
        except Exception:
            pass


# --------------------------------------------- following the detector

def follow_signal(signal_path: Path = SIGNAL_FILE, seconds: float = 0,
                  dry_run: bool = False, screen=(1920, 1080),
                  fps: float = 30.0) -> int:
    """Drive the pointer from the person detector's own frames.

    The detector already owns the camera and writes where the hand is, so
    this needs no camera and no second reader of the webcam.
    """
    pointer = None if dry_run else X11Pointer()
    scope = None if dry_run else ScopeCursor()
    hand = HandPointer(screen=pointer.size if pointer else screen)
    log(f"following {signal_path.name}" + (" (dry run)" if dry_run else ""))
    deadline = time.time() + seconds if seconds else None
    delay = 1.0 / max(1.0, fps)
    last_stamp = None
    try:
        while deadline is None or time.time() < deadline:
            try:
                stamp = signal_path.stat().st_mtime
            except OSError:
                stamp = None
            payload = {}
            if stamp is not None and stamp != last_stamp:
                last_stamp = stamp
                try:
                    payload = json.loads(signal_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    payload = {}
            if payload:
                name = None
                age = time.time() - (stamp or 0)
                if payload.get("known") and age <= KNOWN_MAX_AGE:
                    name = str(payload.get("name") or "").strip() or None
                hand.set_person(name)
                spot = payload.get("hand") or {}
                if spot.get("x") is not None and spot.get("y") is not None:
                    action = hand.update((spot["x"], spot["y"]),
                                         spot.get("gesture"))
                else:
                    # The hand left the frame: let go, never hold the button.
                    action = hand.update(None, None)
                if action["move"]:
                    if dry_run:
                        log(f"would move to {action['move']}")
                    else:
                        pointer.move(*action["move"])
                if action["click"]:
                    if not dry_run:
                        pointer.press()
                if action["release"] and not dry_run:
                    pointer.release()
                if scope is not None:
                    scope.update(name is not None
                                 and spot.get("x") is not None
                                 and spot.get("y") is not None
                                 and spot.get("gesture") is not None)
            time.sleep(delay)
    except KeyboardInterrupt:
        pass
    finally:
        if pointer is not None:
            pointer.release()
        if scope is not None:
            scope.close()
    log(f"stopped after {hand.moves} moves and {hand.clicks} clicks")
    return 0


def _alarm_open(cv2, index, backend):
    """VideoCapture(...) with the same stall guard as a read."""
    import signal as _signal

    def _fire(_signum, _frame):
        raise CameraStalled()

    previous = _signal.signal(_signal.SIGALRM, _fire)
    _signal.setitimer(_signal.ITIMER_REAL, 3.0)
    try:
        return (cv2.VideoCapture(index, backend) if backend
                else cv2.VideoCapture(index))
    finally:
        _signal.setitimer(_signal.ITIMER_REAL, 0)
        _signal.signal(_signal.SIGALRM, previous)


def open_camera(cv2, camera_index: int = 0, verbose: bool = True):
    """Open a usable camera, V4L2 first.

    The FFMPEG backend OpenCV often picks by default cannot open a camera
    device at all here, so the vendor backend has to be requested. `verbose`
    is off while waiting for the detector to let go: that retry is expected
    to fail for a moment and should not fill the log.
    """
    tried = []
    for index in (camera_index, 2, 0, 1, 3):
        if index in tried:
            continue
        tried.append(index)
        for backend in (cv2.CAP_V4L2, None):
            try:
                capture = _alarm_open(cv2, index, backend)
            except Exception:                     # noqa: BLE001
                continue
            if not capture.isOpened():
                capture.release()
                continue
            try:
                capture.set(cv2.CAP_PROP_FOURCC,
                            cv2.VideoWriter_fourcc(*"MJPG"))
            except Exception:                     # noqa: BLE001
                pass
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            for _ in range(3):
                ok, frame = capture.read()
                if ok and frame is not None:
                    if verbose:
                        log(f"camera {index} open "
                            f"({'V4L2' if backend else 'default'} backend)")
                    return capture
            capture.release()
        if verbose:
            log(f"camera {index} would not deliver frames")
    return None


# ------------------------------------------------------------------- loop
class CameraStalled(Exception):
    """A camera read that never came back."""


def _read_with_timeout(capture, timeout: float = READ_TIMEOUT):
    """capture.read(), but a wedged V4L2 read cannot hang the pointer."""
    import signal as _signal

    def _fire(_signum, _frame):
        raise CameraStalled()

    previous = _signal.signal(_signal.SIGALRM, _fire)
    _signal.setitimer(_signal.ITIMER_REAL, timeout)
    try:
        return capture.read()
    finally:
        _signal.setitimer(_signal.ITIMER_REAL, 0)
        _signal.signal(_signal.SIGALRM, previous)


_last_state_at = 0.0
_last_preview_at = 0.0


def publish_state(cv2, frame, name, point, gesture, signal_path) -> None:
    """Keep the signal and the HoMo preview alive while the pointer has the camera.

    The detector is standing down during a session, so nobody else is writing
    them: the gate, the Preview screen and anything reading the signal would go
    stale for five minutes otherwise.
    """
    global _last_state_at, _last_preview_at
    now = time.time()
    if now - _last_state_at >= 0.2:
        _last_state_at = now
        payload = {
            "state": "HAND_MOUSE", "known": True, "name": name,
            "confidence": None, "recognizer": "hand_session",
            "hand": ({"x": round(point[0], 4), "y": round(point[1], 4),
                      "gesture": gesture} if point else None),
            "ts": now,
        }
        try:
            # Atomic, like the detector's own writes: a reader must never
            # catch a half-written signal and read "nobody there".
            temporary = str(signal_path) + ".tmp"
            Path(temporary).write_text(json.dumps(payload), encoding="utf-8")
            os.replace(temporary, signal_path)
        except OSError:
            pass

    if now - _last_preview_at < 0.6:
        return
    _last_preview_at = now
    try:
        display = frame.copy()
        if point:
            height, width = display.shape[:2]
            x, y = int(point[0] * width), int(point[1] * height)
            cv2.drawMarker(display, (x, y), (255, 0, 255), cv2.MARKER_CROSS,
                           18, 2)
        label = f"hand mouse · {name or 'person'}"
        cv2.putText(display, label, (10, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                    (255, 0, 255), 2, cv2.LINE_AA)
        height, width = display.shape[:2]
        if width > 480:
            display = cv2.resize(display, (480, int(height * 480 / width)))
        temporary = str(PREVIEW_FILE) + ".tmp.png"
        if cv2.imwrite(temporary, display):
            os.replace(temporary, PREVIEW_FILE)
    except Exception:                        # a preview must never stop the pointer
        pass


def run(camera_index: int = 0, seconds: float = 0, dry_run: bool = False,
        signal_path: Path = SIGNAL_FILE, fps: float = 20.0,
        screen: tuple[int, int] = (1920, 1080)) -> int:
    """Point with the hand while the person detector has handed the camera over.

    The detector starts a session when it recognises someone and stands down;
    this loop waits for a session, owns the camera while it lasts, and gives
    the camera back the moment it ends so the detector can check again.
    """
    import cv2
    import numpy as np

    # A dry run must work with no display at all, so it touches no X server.
    pointer = None if dry_run else X11Pointer()
    scope = None if dry_run else ScopeCursor()
    hand = HandPointer(screen=pointer.size if pointer else screen)
    log("hand mouse waiting for the detector to hand over the camera")
    deadline = time.time() + seconds if seconds else None
    delay = 1.0 / max(1.0, fps)
    capture = None
    stalls = 0
    try:
        while deadline is None or time.time() < deadline:
            session = hand_session.read_session()
            if session is None:
                if capture is not None:
                    capture.release()
                    capture = None
                    hand.set_person(None)
                    log("session over; camera released for the detector")
                if scope is not None:
                    scope.update(False)
                time.sleep(0.5)
                continue
            if capture is None:
                # The session names the camera the detector handed over; its
                # own index is only the default for a session without one.
                handed_over = session.get("camera")
                wanted = (int(handed_over)
                          if handed_over is not None else camera_index)
                try:
                    capture = open_camera(cv2, wanted, verbose=False)
                except CameraStalled:
                    capture = None
                if capture is None:
                    time.sleep(0.2)      # the detector is still letting go
                    continue
                log(f"owning the camera for {session['name'] or 'a person'}"
                    f" · {session['left']:.0f}s left")
                hand.set_person(session.get("name") or "recognised")
            try:
                ok, frame = _read_with_timeout(capture)
            except CameraStalled:
                stalls += 1
                log(f"camera stalled on read ({stalls}/5); reopening")
                capture.release()
                capture = None
                if stalls >= 5:
                    log("the camera keeps stalling; giving up so the "
                        "detector can have it back")
                    return 1
                time.sleep(0.2)
                continue
            if not ok:
                time.sleep(0.05)
                continue
            stalls = 0
            hand.set_person(session.get("name") or "recognised")
            point, gesture, _fingers = hand_point(frame, cv2, np)
            action = hand.update(point, gesture)
            if action["move"]:
                if dry_run:
                    log(f"would move to {action['move']}")
                else:
                    pointer.move(*action["move"])
            if action["click"]:
                log("would click" if dry_run else "click")
                if not dry_run:
                    pointer.press()
            if action["release"] and not dry_run:
                pointer.release()
            publish_state(cv2, frame, session.get("name"), point, gesture,
                          signal_path)
            if scope is not None:
                scope.update(hand.person is not None and point is not None
                             and gesture is not None)
            time.sleep(delay)
    except KeyboardInterrupt:
        pass
    finally:
        if pointer is not None:
            pointer.release()
        if scope is not None:
            scope.close()
        if capture is not None:
            capture.release()
    log(f"stopped after {hand.moves} moves and {hand.clicks} clicks")
    return 0


# -------------------------------------------------------------- self test
def self_test() -> int:
    import cv2
    import numpy as np

    failures = []

    def check(name, condition, detail=""):
        print(f"[{'PASS' if condition else 'FAIL'}] {name}")
        if not condition:
            failures.append(name)
        if detail:
            print(f"        {detail}")

    # A hand is drawn as a skin-coloured palm with one pointing finger.
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    cv2.circle(frame, (320, 300), 70, (120, 160, 210), -1)
    cv2.rectangle(frame, (300, 300), (345, 110), (120, 160, 210), -1)
    point, gesture, _fingers = hand_point(frame, cv2, np)
    check("a pointing hand is found", point is not None and gesture == "point",
          f"{point} {gesture}")

    fist = np.zeros((480, 640, 3), dtype=np.uint8)
    cv2.circle(fist, (320, 300), 80, (120, 160, 210), -1)
    _empty_point, empty_gesture, _empty_fingers = hand_point(fist, cv2, np)
    check("a closed hand reads as a fist",
          empty_gesture == "fist", str(empty_gesture))

    blank = np.zeros((480, 640, 3), dtype=np.uint8)
    blank_point, blank_gesture, _blank_fingers = hand_point(blank, cv2, np)
    check("an empty frame finds no hand",
          blank_point is None and blank_gesture is None)

    pointer = HandPointer(screen=(1000, 500), smoothing=1.0)
    pointer.set_person("David")
    action = pointer.update((0.5, 0.5), "point")
    check("the centre of the frame is the centre of the screen",
          action["move"] is not None and abs(action["move"][0] - 500) < 60
          and abs(action["move"][1] - 250) < 60, str(action["move"]))
    action = pointer.update((0.9, 0.9), "point")
    check("the far corner clamps to the screen edge",
          action["move"] is not None and action["move"][0] < 1000
          and action["move"][1] < 500, str(action["move"]))
    action = pointer.update((0.5, 0.5), "fist")
    check("one fist frame does not click yet", action["click"] is False, str(action))
    action = pointer.update((0.5, 0.5), "fist")
    check("a fist clicks", action["click"] is True, str(action))
    check("the click stays on the pointed spot", action["move"] is None, str(action))
    action = pointer.update((0.5, 0.5), "point")
    check("one open-hand frame does not release yet",
          action["release"] is False, str(action))
    action = pointer.update((0.5, 0.5), "point")
    check("opening the hand releases the button", action["release"] is True, str(action))

    dragger = HandPointer(screen=(1000, 500), smoothing=1.0)
    dragger.set_person("David")
    dragger.update((0.5, 0.5), "point")
    dragger.update((0.5, 0.5), "fist")
    dragger.update((0.5, 0.5), "fist")
    action = dragger.update((0.55, 0.5), "fist")
    check("holding a fist drags without a jump",
          action["move"] is not None and action["move"][0] > 520
          and abs(action["move"][0] - 578) <= 2, str(action["move"]))

    stranger = HandPointer(screen=(1000, 500), smoothing=1.0)
    stranger.set_person(None)
    action = stranger.update((0.5, 0.5), "point")
    check("without a recognised person the hand moves nothing",
          action["move"] is None and action["click"] is False, str(action))

    signal = Path("/tmp/hand_mouse_selftest.json")
    signal.write_text(json.dumps({"known": False, "name": None}))
    check("an unknown face does not activate the pointer",
          recognised_person(signal, now=time.time()) is None)
    signal.write_text(json.dumps({"known": True, "name": "David"}))
    check("a recognised person activates the pointer",
          recognised_person(signal, now=time.time()) == "David")
    check("a stale signal counts as nobody",
          recognised_person(signal, now=time.time() + 60) is None)
    signal.unlink(missing_ok=True)

    print()
    if failures:
        print(f"{len(failures)} failure(s): {', '.join(failures)}")
        return 1
    print("all hand mouse checks passed")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="point with your hand")
    parser.add_argument("--seconds", type=float, default=0,
                        help="stop after this many seconds (0 = until Ctrl+C)")
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--fps", type=float, default=20.0)
    parser.add_argument("--dry-run", action="store_true",
                        help="log what it would do, move nothing")
    parser.add_argument("--signal", default=str(SIGNAL_FILE))
    parser.add_argument("--follow-signal", action="store_true",
                        help="take hand points from the person detector "
                             "instead of opening the camera")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    other = take_lock()
    if other is not None:
        log(f"the pointer is already running as pid {other}; not starting again")
        print(f"hand_mouse: already running as pid {other}", flush=True)
        return 3
    try:
        return _run_mode(args)
    finally:
        drop_lock()


def _run_mode(args) -> int:
    if args.follow_signal:
        return follow_signal(Path(args.signal), args.seconds, args.dry_run,
                             fps=args.fps)
    status = run(args.camera, args.seconds, args.dry_run, Path(args.signal),
                 args.fps)
    if status != 0:
        # The cameras are taken: take the detector's hand points instead.
        log("following the person detector instead")
        return follow_signal(Path(args.signal), args.seconds, args.dry_run,
                             fps=args.fps)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
