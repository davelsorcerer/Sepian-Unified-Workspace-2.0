# -*- coding: utf-8 -*-
"""Adam on the desktop: his body alone, on a clear background.

Desktop mode puts the portrait body in a small window that has no frame and
no background. The window is cut to the shape of the body with the X11 shape
extension, so only Adam is on the screen, and it stays above other windows.
It is a quarter of the screen high by default. There is no title bar to grab,
so a press and drag on the body moves him; the drag stops at the screen edge.

The body follows to every screen (workspace): the window asks the window
manager to keep it on all desktops, so switching to another desktop does
not leave Adam behind. A quick double tap on the body takes him off view;
he stays hidden until someone turns desktop mode on again.

The mouth, the mood and the blink come from the same VisualHead the app
draws, so the desktop body and the head in the app always agree: the same
viseme at the same moment, the same mood, the same blink.
"""

import argparse
import ctypes
import ctypes.util
import json
import os
import random
import threading
import time
import tkinter as tk
import urllib.parse
import urllib.request

from sepian_env import BASE_DIR, Image, ImageTk, PIL_AVAILABLE

# The portrait art is one shared canvas, so every frame lines up.
ART_W, ART_H = 1536, 2304
# The still mood pictures the body art ships. The page has more moods than
# this (laugh, shocked, uncertain...), so the rest map to the nearest one.
MOODS = ("happy", "sad", "angry", "surprised", "stressed", "shrug")
MOOD_ALIASES = {
    "laugh": "happy", "excited": "happy", "wave": "happy",
    "shocked": "surprised", "uncertain": "shrug", "sarcastic": "shrug",
    "bow": "sad", "shakehead": "sad", "slap": "angry",
}
# The browser's viseme names to the mouth files the body art ships.
MOUTH_SHAPES = {
    "AEI": "open", "O": "round", "U": "funnel", "E": "wide",
    "F": "fv", "K": "kg", "L": "l", "M": "closed",
    "S": "wide", "SH": "funnel", "TH": "l", "R": "round",
}
SHAPE_BOUNDING = 0
SHAPE_INPUT = 2
SHAPE_SET = 0


def _x11():
    """The X11 and Xext libraries, or (None, None) when they are missing."""
    try:
        x11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        xext = ctypes.CDLL(ctypes.util.find_library("Xext") or "libXext.so.6")
    except OSError:
        return None, None
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XCreateBitmapFromData.restype = ctypes.c_ulong
    x11.XCreateBitmapFromData.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                          ctypes.c_char_p, ctypes.c_uint,
                                          ctypes.c_uint]
    x11.XFreePixmap.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x11.XFlush.argtypes = [ctypes.c_void_p]
    x11.XInternAtom.restype = ctypes.c_ulong
    x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x11.XChangeProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                    ctypes.c_ulong, ctypes.c_ulong,
                                    ctypes.c_int, ctypes.c_int,
                                    ctypes.POINTER(ctypes.c_ulong),
                                    ctypes.c_int]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XQueryTree.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                               ctypes.POINTER(ctypes.c_ulong),
                               ctypes.POINTER(ctypes.c_ulong),
                               ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
                               ctypes.POINTER(ctypes.c_uint)]
    xext.XShapeCombineMask.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                       ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_ulong,
                                       ctypes.c_int]
    return x11, xext


class DesktopAvatar:
    """The body-only window. One instance per app."""

    DOUBLE_TAP_S = 0.45      # two taps closer in time than this hide Adam
    TAP_SLOP = 24            # and closer in space than this many pixels

    def __init__(self, master, cfg=None, head=None, on_close=None):
        if not PIL_AVAILABLE:
            raise RuntimeError("PIL is not available")
        self.cfg = cfg or {}
        self.head = head
        self.tick_ms = 40
        self._scaled = {}
        self._missing = set()
        self._last_lift = 0.0
        self._key = None
        self._shape_key = None
        self._photo = None
        self._shaped = False
        self._shape_warned = False
        self._sticky_set = False
        self._closed = False
        self._drag = None
        self._last_tap = 0.0
        self._tapped = None
        self.on_close = on_close
        self.art_dir = self._art_dir()
        self.width, self.height = self._size(master)
        self.bg = str(self.cfg.get("desktop_bg") or "#101014")

        self.win = tk.Toplevel(master)
        self.win.title("Adam")
        self.win.overrideredirect(True)
        try:
            self.win.attributes("-topmost", True)
        except tk.TclError:
            pass
        self.win.configure(bg=self.bg)
        self.canvas = tk.Canvas(self.win, width=self.width,
                                height=self.height, bg=self.bg,
                                highlightthickness=0, bd=0)
        self.canvas.pack()
        # A window with no frame cannot be moved by its title bar, so the
        # body itself is the handle: press on Adam and drag him anywhere.
        self.canvas.configure(cursor="fleur")
        self.canvas.bind("<ButtonPress-1>", self._drag_start)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._drag_end)
        self._place(master)
        self.win.update_idletasks()
        self._follow_everywhere()
        self._item = self.canvas.create_image(0, 0, anchor="nw")
        self._tick()

    # ---- geometry ---------------------------------------------------- #
    def _art_dir(self):
        cfg_dir = str(self.cfg.get("face_body_dir") or "").strip()
        if cfg_dir:
            path = (cfg_dir if os.path.isabs(cfg_dir)
                    else os.path.join(BASE_DIR, cfg_dir))
        else:
            path = os.path.join(BASE_DIR, "AdamBody")
        if not os.path.isfile(os.path.join(path, "base.png")):
            raise RuntimeError(f"no body art in {path}")
        return path

    def _size(self, master):
        try:
            screen_h = int(master.winfo_screenheight())
        except tk.TclError:
            screen_h = 1080
        try:
            scale = float(self.cfg.get("desktop_scale") or 0.25)
        except (TypeError, ValueError):
            scale = 0.25
        scale = min(0.9, max(0.08, scale))
        height = max(160, int(screen_h * scale))
        width = max(1, round(height * ART_W / ART_H))
        return width, height

    def _place(self, master):
        try:
            screen_w = int(master.winfo_screenwidth())
            screen_h = int(master.winfo_screenheight())
        except tk.TclError:
            screen_w, screen_h = 1920, 1080
        margin = 24
        corner = str(self.cfg.get("desktop_corner") or "bottomright").lower()
        x = screen_w - self.width - margin
        y = screen_h - self.height - margin
        if corner in ("bottomleft", "left", "bl"):
            x = margin
        elif corner in ("topright", "tr"):
            y = margin
        elif corner in ("topleft", "tl"):
            x, y = margin, margin
        self.win.geometry(
            f"{self.width}x{self.height}+{max(0, x)}+{max(0, y)}")

    # ---- moving the body --------------------------------------------- #
    def _drag_start(self, event):
        """Remember where the pointer sits; a quick second tap hides Adam."""
        now = time.time()
        last = getattr(self, "_last_tap", 0.0)
        tapped = getattr(self, "_tapped", None)
        if (tapped is not None and 0 <= now - last <= self.DOUBLE_TAP_S
                and abs(event.x_root - tapped[0]) <= self.TAP_SLOP
                and abs(event.y_root - tapped[1]) <= self.TAP_SLOP):
            self._last_tap = 0.0
            self._tapped = None
            self._drag = None
            print("[DESKTOP] double tap: Adam is off view", flush=True)
            self.close()
            return
        self._last_tap = now
        self._tapped = (event.x_root, event.y_root)
        self._drag = (event.x_root - self.win.winfo_x(),
                      event.y_root - self.win.winfo_y())
        try:
            self.win.lift()
        except tk.TclError:
            pass

    def _drag_move(self, event):
        """Follow the pointer, but keep part of Adam on the screen."""
        if self._drag is None:
            return
        # A real drag is not a tap: cancel the half-finished double tap.
        self._last_tap = 0.0
        self._tapped = None
        inside_x, inside_y = self._drag
        x, y = self._clamp(event.x_root - inside_x, event.y_root - inside_y)
        try:
            self.win.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass

    def _drag_end(self, event=None):
        self._drag = None

    def _clamp(self, x, y):
        """A drag cannot push the body off the screen."""
        try:
            screen_w = int(self.win.winfo_screenwidth())
            screen_h = int(self.win.winfo_screenheight())
        except tk.TclError:
            return max(0, int(x)), max(0, int(y))
        x = min(max(int(x), 0), max(0, screen_w - self.width))
        y = min(max(int(y), 0), max(0, screen_h - self.height))
        return x, y

    # ---- art --------------------------------------------------------- #
    def _layer(self, name):
        """One art file, scaled to the window. Cached by name."""
        if name in self._scaled:
            return self._scaled[name]
        if name in self._missing:
            return None
        path = os.path.join(self.art_dir, name)
        try:
            image = Image.open(path).convert("RGBA")
        except OSError:
            self._scaled[name] = None
            self._missing.add(name)
            return None
        image = image.resize((self.width, self.height), Image.LANCZOS)
        self._scaled[name] = image
        return image

    def _compose(self, mood, viseme, blink):
        """The body with this mood, this mouth and this blink, or None."""
        mood = (mood or "").lower()
        mood = MOOD_ALIASES.get(mood, mood)
        base_name = f"{mood}.png" if mood in MOODS else "base.png"
        base = self._layer(base_name) or self._layer("base.png")
        if base is None:
            return None
        frame = base.copy()
        # A mood picture carries its own eyes, so a blink is only laid on
        # the plain body. The closed-eye frame is the whole head.
        if not mood and blink:
            eyes = self._layer("eyes_closed.png")
            if eyes is not None:
                frame.alpha_composite(eyes)
        mouth = ""
        if viseme:
            shape = MOUTH_SHAPES.get(str(viseme).upper(), "")
            if shape:
                if mood in MOODS:
                    mouth = f"mouth-{shape}-{mood}.png"
                    if (mouth in self._missing
                            or not os.path.isfile(
                                os.path.join(self.art_dir, mouth))):
                        self._missing.add(mouth)
                        mouth = ""
                if not mouth:
                    mouth = f"mouth-{shape}.png"
        # At rest the photo smile shows with no mouth layer on top.
        if mouth:
            layer = self._layer(mouth)
            if layer is not None:
                frame.alpha_composite(layer)
        return frame

    # ---- state ------------------------------------------------------- #
    def set_state(self, viseme="", mood=None, blink=False):
        """Show one frame. Cheap when nothing changed."""
        key = (mood or "", str(viseme or "").upper(), bool(blink))
        if key == self._key:
            return
        self._key = key
        frame = self._compose(mood, viseme, blink)
        if frame is None:
            return
        self._photo = ImageTk.PhotoImage(frame)
        self.canvas.itemconfig(self._item, image=self._photo)
        if (mood or "") != self._shape_key:
            self._shape_key = mood or ""
            self._apply_shape(frame)

    def _tick(self):
        if self._closed:
            return
        viseme, mood, blink = "", None, False
        head = self.head
        if head is not None and getattr(head, "gone", False):
            self.close()
            return
        if head is not None:
            try:
                viseme = head._get_current_viseme() or ""
            except Exception:
                viseme = ""
            try:
                mood = (head.mood_key_now()
                        if hasattr(head, "mood_key_now") else None)
            except Exception:
                mood = None
            if hasattr(head, "blink_now"):
                blink = bool(head.blink_now())
            else:
                blink = bool(getattr(head, "_blink_active", False))
        self.set_state(viseme=viseme, mood=mood, blink=blink)
        # Wayland does not always honour -topmost for an X window, so raise
        # the body once a second: he must not end up behind the browser.
        now = time.time()
        if now - self._last_lift > 1.0:
            self._last_lift = now
            try:
                self.win.lift()
            except tk.TclError:
                pass
        try:
            self.win.after(self.tick_ms, self._tick)
        except tk.TclError:
            self._closed = True

    # ---- the clear background ---------------------------------------- #
    @staticmethod
    def _parent_window(x11, display, window):
        """The wrapper window Tk puts around a toplevel, or 0."""
        root = ctypes.c_ulong()
        parent = ctypes.c_ulong()
        children = ctypes.POINTER(ctypes.c_ulong)()
        count = ctypes.c_uint()
        try:
            x11.XQueryTree(display, window, ctypes.byref(root),
                           ctypes.byref(parent), ctypes.byref(children),
                           ctypes.byref(count))
        except Exception:
            return 0
        return int(parent.value or 0)

    def _warn_shape(self, why):
        if self._shape_warned:
            return
        self._shape_warned = True
        print(f"[DESKTOP] window shape not applied ({why}); "
              f"the background stays {self.bg}", flush=True)

    def _apply_shape(self, frame):
        """Cut the window to the body, so the background is clear."""
        x11, xext = _x11()
        if x11 is None or xext is None:
            self._warn_shape("the X11 shape library is missing")
            return
        display = x11.XOpenDisplay(None)
        if not display:
            self._warn_shape("no X display")
            return
        try:
            width, height = frame.size
            pixels = frame.getchannel("A").load()
            row_bytes = (width + 7) // 8
            data = bytearray(row_bytes * height)
            for y in range(height):
                row = y * row_bytes
                for x in range(width):
                    if pixels[x, y] >= 128:
                        data[row + (x >> 3)] |= 1 << (x & 7)
            # Tk puts the toplevel inside a wrapper window, and the
            # compositor draws the wrapper: both need the shape, or the
            # rectangle stays behind the body.
            window = int(self.win.winfo_id())
            targets = [window]
            parent = self._parent_window(x11, display, window)
            if parent and parent not in targets:
                targets.append(parent)
            for target in targets:
                bitmap = x11.XCreateBitmapFromData(display, target,
                                                   bytes(data), width, height)
                if not bitmap:
                    self._warn_shape("the shape bitmap was refused")
                    return
                xext.XShapeCombineMask(display, target, SHAPE_BOUNDING, 0, 0,
                                       bitmap, SHAPE_SET)
                xext.XShapeCombineMask(display, target, SHAPE_INPUT, 0, 0,
                                       bitmap, SHAPE_SET)
                x11.XFreePixmap(display, bitmap)
            x11.XFlush(display)
            if not self._shaped:
                print("[DESKTOP] window cut to the body: clear background",
                      flush=True)
            self._shaped = True
        except Exception as exc:
            self._warn_shape(str(exc))
        finally:
            x11.XCloseDisplay(display)

    # ---- follow to every screen -------------------------------------- #
    def _follow_everywhere(self):
        """Keep Adam on every workspace (virtual desktop / screen).

        Override-redirect windows are shown on all workspaces by some
        window managers (GNOME) and pinned to one by others, so the EWMH
        hints are set too: _NET_WM_DESKTOP 0xFFFFFFFF means all desktops,
        and the sticky state asks the manager to treat him as a panel-like
        window. Best effort: a window manager that ignores the hints still
        gets the body, just on one workspace.
        """
        if getattr(self, "_sticky_set", False):
            return
        x11, _ = _x11()
        if x11 is None:
            return
        display = x11.XOpenDisplay(None)
        if not display:
            return
        try:
            window = int(self.win.winfo_id())
            targets = [window]
            parent = self._parent_window(x11, display, window)
            if parent and parent not in targets:
                targets.append(parent)
            desktop = x11.XInternAtom(display, b"_NET_WM_DESKTOP", 0)
            state = x11.XInternAtom(display, b"_NET_WM_STATE", 0)
            cardinal = x11.XInternAtom(display, b"CARDINAL", 0)
            atom = x11.XInternAtom(display, b"ATOM", 0)
            states = (ctypes.c_ulong * 4)(
                x11.XInternAtom(display, b"_NET_WM_STATE_STICKY", 0),
                x11.XInternAtom(display, b"_NET_WM_STATE_ABOVE", 0),
                x11.XInternAtom(display, b"_NET_WM_STATE_SKIP_TASKBAR", 0),
                x11.XInternAtom(display, b"_NET_WM_STATE_SKIP_PAGER", 0))
            all_desktops = (ctypes.c_ulong * 1)(0xFFFFFFFF)
            for target in targets:
                x11.XChangeProperty(display, target, desktop, cardinal,
                                    32, 0, all_desktops, 1)
                x11.XChangeProperty(display, target, state, atom,
                                    32, 0, states, 4)
            x11.XFlush(display)
            self._sticky_set = True
        except Exception:
            pass
        finally:
            x11.XCloseDisplay(display)

    # ---- teardown ---------------------------------------------------- #
    def close(self):
        """Take Adam off view (double tap, the menu, or a lost server)."""
        if getattr(self, "_closed", False):
            return
        self._closed = True
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        callback = getattr(self, "on_close", None)
        if callable(callback):
            try:
                callback()
            except Exception:
                pass


class WebHead:
    """The head state the web page polls, so the desktop body matches it.

    The browser gets one snapshot of the head from /api/head; this reads the
    same snapshot on a short timer. The snapshot has no blink, so the body
    blinks on its own, at the rhythm VisualHead uses.
    """

    def __init__(self, base_url, token="", interval=0.06):
        self.url = base_url.rstrip("/") + "/api/head"
        if token:
            self.url += "?t=" + urllib.parse.quote(token)
        self.interval = max(0.03, float(interval))
        self._lock = threading.Lock()
        self._head = {}
        self._stop = threading.Event()
        self._next_blink = time.time() + random.uniform(2.5, 5.0)
        self._blink_until = 0.0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        misses = 0
        while not self._stop.is_set():
            try:
                with urllib.request.urlopen(self.url, timeout=2.0) as reply:
                    data = json.loads(reply.read().decode("utf-8"))
                head = data.get("head") or {}
                with self._lock:
                    self._head = head
                misses = 0
            except Exception:
                misses += 1
                # Half a minute with no server: the body has nothing left to
                # follow, so it leaves the desktop instead of freezing.
                if misses > 500:
                    self.gone = True
                    return
            self._stop.wait(self.interval)

    def _get_current_viseme(self):
        with self._lock:
            head = dict(self._head)
        if not head.get("speaking"):
            return ""
        return head.get("viseme") or ""

    def mood_key_now(self):
        with self._lock:
            return self._head.get("mood") or None

    def blink_now(self):
        now = time.time()
        if now >= self._next_blink:
            self._blink_until = now + 0.22
            self._next_blink = now + random.uniform(2.5, 5.0)
        return now < self._blink_until

    def close(self):
        self._stop.set()


PID_FILE = "/tmp/sepian_desktop_avatar.pid"


def _token():
    """The web token, so the body can read the head state."""
    path = os.path.expanduser("~/sepian_server_mount/web_token")
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _is_avatar(pid):
    """True when this PID really is a desktop body, not a reused number."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as handle:
            return b"desktop_avatar" in handle.read()
    except OSError:
        return False


def _already_running():
    """One body on the desktop at a time."""
    try:
        with open(PID_FILE, encoding="utf-8") as handle:
            pid = int(handle.read().strip() or 0)
    except (OSError, ValueError):
        pid = 0
    if pid and pid != os.getpid():
        try:
            os.kill(pid, 0)
            if _is_avatar(pid):
                return True
        except OSError:
            pass
    try:
        with open(PID_FILE, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
    except OSError:
        pass
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(description="Adam's body on the desktop")
    ap.add_argument("--url", default="http://127.0.0.1:8765")
    ap.add_argument("--scale", type=float, default=0.25)
    ap.add_argument("--corner", default="bottomright")
    ap.add_argument("--interval", type=float, default=0.06)
    ap.add_argument("--token", default="")
    args = ap.parse_args(argv)
    if _already_running():
        print("[DESKTOP] Adam is already on the desktop", flush=True)
        return 0
    head = WebHead(args.url, args.token or _token(), args.interval)
    root = tk.Tk()
    root.withdraw()
    avatar = DesktopAvatar(root, {"desktop_scale": args.scale,
                                  "desktop_corner": args.corner}, head)
    print(f"[DESKTOP] body on the desktop: {avatar.width}x{avatar.height} "
          f"at {args.corner}", flush=True)

    def watch():
        # The body closes itself when the server goes away; without this the
        # hidden root would keep the process (and the PID file) alive.
        if avatar._closed:
            root.quit()
            return
        root.after(200, watch)

    root.after(200, watch)
    try:
        root.mainloop()
    finally:
        head.close()
        try:
            os.unlink(PID_FILE)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
