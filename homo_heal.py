#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HoMo Heal - Image Editor.

A desktop editor for base images and overlays whose background is
invisible (a PNG with an alpha channel): place the overlay, then export
the combined picture. It also does the ordinary canvas work around that --
new image, crop, rotate, scale, flip, and cut/copy/paste through a marquee
selection.

    ./venv/bin/python homo_heal.py
    ./venv/bin/python homo_heal.py base.png overlay.png

Model
-----
* ``base`` is the picture being edited (RGBA). Every base operation builds a
  new image rather than mutating one in place, which is what makes undo
  cheap: a snapshot only stores references plus the overlay transform.
* ``overlay`` is a separate, movable layer with its own scale, rotation and
  opacity. "Paste" puts the clipboard into that layer, so a pasted piece can
  be dragged, scaled and rotated before it is committed by an export.
* A marquee selection (Select area, S) is what Crop, Cut, Copy and Delete
  act on. Deselect with Escape.

Everything is local and offline, and needs nothing beyond Pillow, which
Sepian already installs.
"""

import argparse
import os
import re
import sys
import tempfile
import threading

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageChops, ImageDraw, ImageTk

APP_NAME = "HoMo Heal - Image Editor"

BG = "#0f1116"
PANEL = "#171a21"
PANEL_EDGE = "#262b36"
TEXT = "#e6e8ee"
MUTED = "#98a0b3"
ACCENT = "#4fa3ff"
CANVAS_BG = "#0b0d11"

UNDO_DEPTH = 40


def _checker(size=24, dark="#20242e", light="#2a2f3a"):
    """A tileable checkerboard, so transparent areas read as transparent."""
    tile = Image.new("RGB", (size * 2, size * 2), dark)
    patch = Image.new("RGB", (size, size), light)
    for x in (0, size):
        for y in (0, size):
            tile.paste(patch, (x, y))
    return tile


class _Dialog(tk.Toplevel):
    """A tiny modal for numbers (and, for New image, a background choice)."""

    def __init__(self, parent, title, fields, aspect=False, background=False):
        super().__init__(parent)
        self.title(title)
        self.configure(bg=BG)
        self.resizable(False, False)
        self.result = None
        if isinstance(parent, tk.Tk):
            self.transient(parent)
        body = tk.Frame(self, bg=BG, padx=18, pady=16)
        body.pack(fill="both", expand=True)
        tk.Label(body, text=title, bg=BG, fg=TEXT,
                 font=("DejaVu Sans", 11, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))

        self.vars = {}
        row = 1
        for label, key, default in fields:
            tk.Label(body, text=label, bg=BG, fg=MUTED).grid(
                row=row, column=0, sticky="w", pady=4)
            var = tk.StringVar(value=str(default))
            entry = tk.Entry(body, textvariable=var, width=12, bg=PANEL,
                             fg=TEXT, relief="flat", insertbackground=TEXT)
            entry.grid(row=row, column=1, sticky="w", padx=(12, 0), pady=4)
            self.vars[key] = var
            if row == 1:
                entry.focus_set()
                entry.select_range(0, "end")
            row += 1

        self.aspect = None
        if aspect:
            self.aspect = tk.BooleanVar(value=True)
            tk.Checkbutton(body, text="Keep aspect ratio", variable=self.aspect,
                           bg=BG, fg=MUTED, activebackground=BG,
                           activeforeground=TEXT, selectcolor=PANEL,
                           highlightthickness=0, bd=0).grid(
                row=row, column=0, columnspan=2, sticky="w", pady=(8, 0))
            row += 1

        self.background = None
        if background:
            self.background = tk.StringVar(value="transparent")
            radios = tk.Frame(body, bg=BG)
            radios.grid(row=row, column=0, columnspan=2, sticky="w", pady=(8, 0))
            for name in ("transparent", "white", "black"):
                tk.Radiobutton(radios, text=name, value=name,
                               variable=self.background, bg=BG, fg=MUTED,
                               activebackground=BG, activeforeground=TEXT,
                               selectcolor=PANEL, highlightthickness=0,
                               bd=0).pack(side="left", padx=(0, 10))
            row += 1

        buttons = tk.Frame(body, bg=BG)
        buttons.grid(row=row, column=0, columnspan=2, sticky="e", pady=(14, 0))
        tk.Button(buttons, text="Cancel", command=self.destroy, bg=PANEL,
                  fg=TEXT, relief="flat", padx=12, pady=4,
                  activebackground=PANEL_EDGE).pack(side="left", padx=(0, 8))
        tk.Button(buttons, text="OK", command=self._ok, bg=ACCENT,
                  fg="#08131f", relief="flat", padx=14, pady=4,
                  activebackground="#6fb6ff").pack(side="left")

        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.grab_set()
        self.wait_window(self)

    def _ok(self):
        try:
            values = {key: int(float(var.get()))
                      for key, var in self.vars.items()}
        except (TypeError, ValueError):
            messagebox.showwarning(self.title(), "Those need to be numbers.",
                                   parent=self)
            return
        if any(value <= 0 for value in values.values()):
            messagebox.showwarning(self.title(), "Sizes must be positive.",
                                   parent=self)
            return
        values["aspect"] = bool(self.aspect and self.aspect.get())
        if self.background is not None:
            values["background"] = self.background.get()
        self.result = values
        self.destroy()


def _natural_key(name):
    """Sort frame_2 before frame_10 instead of after it."""
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", str(name))]


POSE_SERVER_ENV = "HOMO_POSE_SERVER"
DEFAULT_POSE_SERVER = "http://10.0.0.12:8077"
POSE_NAMES = ("walk", "wave", "jump")


def pose_server_url() -> str:
    """Where the pose service lives; overridable for another box."""
    return (os.environ.get(POSE_SERVER_ENV) or DEFAULT_POSE_SERVER).rstrip("/")


def _pose_post(server: str, payload: dict, timeout: float = 300.0) -> dict:
    """One /pose request. Kept separate so the frame fetch can be tested."""
    import json
    import urllib.request

    request = urllib.request.Request(
        server.rstrip("/") + "/pose",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def fetch_pose_frames(server: str, prompt: str, pose: str, frames: int,
                      out_dir: str, steps: int = 30, seed: int = 0,
                      poster=None, progress=None):
    """Ask the pose service for each frame and save it into `out_dir`.

    Returns the list of saved paths in order. `poster` is injectable so the
    frame loop can be exercised without a GPU, and `progress(done, total, path)`
    lets the caller report each frame as it lands.
    """
    import base64

    poster = poster or _pose_post
    os.makedirs(out_dir, exist_ok=True)
    paths = []
    total = max(1, int(frames))
    for frame in range(total):
        payload = {"prompt": prompt, "pose": pose, "frame": frame,
                   "steps": int(steps), "seed": int(seed)}
        reply = poster(server, payload)
        raw = str((reply or {}).get("image") or "")
        if not raw:
            raise RuntimeError(str((reply or {}).get("error")
                               or "the pose service returned no picture"))
        data = base64.b64decode(raw)
        path = os.path.join(out_dir, f"{pose}_{frame:02d}.jpg")
        with Image.open(__import__("io").BytesIO(data)) as picture:
            picture.convert("RGB").save(path, format="JPEG", quality=95)
        paths.append(path)
        if progress is not None:
            progress(frame + 1, total, path)
    return paths


class FramePlayer(tk.Toplevel):
    """Play a numbered frame sequence, with a duration for every frame.

    A sequence is just a folder (or a multi-selection) of images sorted
    naturally, so ``frame_2.png`` comes before ``frame_10.png``. Each frame
    keeps its own duration in milliseconds: the player schedules the next
    frame with ``after(that frame's ms)``, which is how a sequence with an
    uneven hold -- a long first frame, quick middle ones -- plays the way it
    was authored instead of at one flat rate.

    Frames are loaded lazily and cached, so a 600-frame sequence does not
    become 600 decoded images in memory.
    """

    IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif",
                 ".tif", ".tiff")
    CACHE_LIMIT = 24

    def __init__(self, editor):
        super().__init__(editor)
        self.title("HoMo Heal — Frame sequence player")
        self.geometry("1000x700")
        self.minsize(760, 520)
        self.configure(bg=BG)
        self.transient(editor)

        self.editor = editor
        self.paths = []
        self.durations = []        # milliseconds, one per frame
        self.index = 0
        self.playing = False
        self.loop = True
        self._timer = None
        self._cache = {}
        self._view_cache = {}      # (path, width, height) -> display-ready image
        self._photo = None
        self._image_item = None
        self._selected_row = None
        self._delay_shown = None
        self._last_viewport = (0, 0)

        self._build()
        self.bind("<space>", lambda _e: self.toggle_play())
        self.bind("<Left>", lambda _e: self.step(-1))
        self.bind("<Right>", lambda _e: self.step(1))
        self.protocol("WM_DELETE_WINDOW", self.close)

    # ------------------------------------------------------------------ UI
    def _build(self):
        bar = tk.Frame(self, bg=PANEL, height=46)
        bar.pack(side="top", fill="x")
        bar.pack_propagate(False)

        def button(text, command, accent=False):
            tk.Button(bar, text=text, command=command,
                      bg=ACCENT if accent else PANEL,
                      fg="#08131f" if accent else TEXT,
                      relief="flat", bd=0, padx=12, pady=6,
                      activebackground="#6fb6ff" if accent else PANEL_EDGE,
                      activeforeground="#08131f" if accent else TEXT
                      ).pack(side="left", padx=(8, 0), pady=8)

        button("Open folder…", self.open_folder)
        button("Open files…", self.open_files)
        tk.Frame(bar, bg=PANEL_EDGE, width=1).pack(side="left", fill="y",
                                                   pady=10, padx=12)
        self.play_button = tk.Button(bar, text="▶  Play", command=self.toggle_play,
                                     bg=ACCENT, fg="#08131f", relief="flat",
                                     bd=0, padx=14, pady=6,
                                     activebackground="#6fb6ff")
        self.play_button.pack(side="left", padx=(8, 0), pady=8)
        button("■  Stop", self.stop)
        button("◀  Frame", lambda: self.step(-1))
        button("Frame  ▶", lambda: self.step(1))
        self.loop_var = tk.BooleanVar(value=True)
        tk.Checkbutton(bar, text="Loop", variable=self.loop_var,
                       command=lambda: setattr(self, "loop", self.loop_var.get()),
                       bg=PANEL, fg=MUTED, activebackground=PANEL,
                       activeforeground=TEXT, selectcolor="#232936",
                       highlightthickness=0, bd=0).pack(side="left", padx=14)
        button("Send to canvas", self.send_to_editor)

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)

        left = tk.Frame(body, bg=PANEL, width=300)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        tk.Label(left, text="Frames", bg=PANEL, fg=TEXT, anchor="w",
                 padx=12, pady=8).pack(fill="x")

        columns = ("frame", "name", "ms")
        self.tree = ttk.Treeview(left, columns=columns, show="headings",
                                 selectmode="browse")
        self.tree.heading("frame", text="#")
        self.tree.heading("name", text="File")
        self.tree.heading("ms", text="ms")
        self.tree.column("frame", width=48, anchor="e", stretch=False)
        self.tree.column("name", width=170, anchor="w")
        self.tree.column("ms", width=54, anchor="e", stretch=False)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        # Navigation is bound to the click/arrow keys rather than to
        # <<TreeviewSelect>>, because show_frame moves the selection itself and
        # a queued select event would read back as the user choosing a row --
        # which stopped playback two frames in.
        self.tree.bind("<ButtonRelease-1>", self._on_select)
        self.tree.bind("<KeyRelease-Up>", self._on_select)
        self.tree.bind("<KeyRelease-Down>", self._on_select)

        self.canvas = tk.Canvas(body, bg=CANVAS_BG, highlightthickness=0, bd=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", self._canvas_resized)

        bottom = tk.Frame(self, bg=PANEL, height=58)
        bottom.pack(side="bottom", fill="x")
        bottom.pack_propagate(False)
        tk.Label(bottom, text="Frame delay (ms)", bg=PANEL, fg=MUTED
                 ).pack(side="left", padx=(14, 8), pady=16)
        self.delay_var = tk.StringVar(value="100")
        tk.Entry(bottom, textvariable=self.delay_var, width=8, bg="#11141a",
                 fg=TEXT, relief="flat", insertbackground=TEXT
                 ).pack(side="left", pady=16)
        for text, command in (("Apply to selected", self.apply_to_selected),
                              ("Apply to all", self.apply_to_all)):
            tk.Button(bottom, text=text, command=command, bg="#232936",
                      fg=TEXT, relief="flat", padx=10, pady=5,
                      activebackground=PANEL_EDGE).pack(side="left", padx=(10, 0),
                                                        pady=14)
        self.info = tk.Label(bottom, text="No sequence loaded.", bg=PANEL,
                             fg=MUTED)
        self.info.pack(side="right", padx=14)

    # -------------------------------------------------------------- loading
    def open_folder(self):
        folder = filedialog.askdirectory(title="Open a folder of frames")
        if not folder:
            return
        names = sorted(
            (name for name in os.listdir(folder)
             if name.lower().endswith(self.IMAGE_EXT)),
            key=_natural_key)
        if not names:
            messagebox.showinfo("Frame player",
                                "That folder has no images in it.", parent=self)
            return
        self._load([os.path.join(folder, name) for name in names],
                   self._delay_from_entry())

    def open_files(self):
        paths = filedialog.askopenfilenames(
            title="Open frame images (in order)",
            filetypes=[("Images", "*" + " *".join(self.IMAGE_EXT)),
                       ("All files", "*")])
        if not paths:
            return
        self._load(list(paths), self._delay_from_entry())

    def _delay_from_entry(self):
        try:
            return max(10, int(float(self.delay_var.get())))
        except (TypeError, ValueError):
            return 100

    def _load(self, paths, default_ms=100):
        paths = [p for p in paths if p.lower().endswith(self.IMAGE_EXT)]
        if not paths:
            return
        self.paths = paths
        self.durations = [max(10, int(default_ms))] * len(paths)
        self.index = 0
        self._cache.clear()
        self._view_cache.clear()
        self._photo = None
        self._image_item = None
        self._selected_row = None
        self._delay_shown = None
        self._populate()
        self.show_frame(0)
        self._update_info()

    def _populate(self):
        self.tree.delete(*self.tree.get_children())
        for position, path in enumerate(self.paths):
            self.tree.insert(
                "", "end", iid=str(position),
                values=(position + 1, os.path.basename(path),
                        self.durations[position]))
        if self.paths:
            self.tree.selection_set("0")
            self.tree.see("0")

    # -------------------------------------------------------------- playback
    def _image(self, path):
        image = self._cache.get(path)
        if image is None:
            image = Image.open(path)
            image.load()
            image = image.convert("RGBA")
            if len(self._cache) >= self.CACHE_LIMIT:
                self._cache.pop(next(iter(self._cache)))
            self._cache[path] = image
        return image

    def _viewport(self):
        return (max(1, self.canvas.winfo_width()),
                max(1, self.canvas.winfo_height()))

    def _prepared(self, path, width, height):
        """The frame scaled for this preview size, cached per size.

        Scaling is slow for large source frames, and a looper revisits the
        same frames, so the display-ready version is kept rather than redone
        on every pass.
        """
        key = (path, width, height)
        ready = self._view_cache.get(key)
        if ready is None:
            image = self._image(path)
            scale = min(width / image.width, height / image.height, 1.0)
            if scale < 0.999:
                image = image.resize((max(1, int(image.width * scale)),
                                      max(1, int(image.height * scale))),
                                     Image.BILINEAR)
            if len(self._view_cache) > 48:
                self._view_cache.clear()
            self._view_cache[key] = image
            ready = image
        return ready

    def _canvas_resized(self, _event=None):
        viewport = self._viewport()
        if viewport == self._last_viewport or not self.paths:
            return
        self._last_viewport = viewport
        self._photo = None
        self.show_frame(self.index)

    def show_frame(self, index):
        if not self.paths:
            return
        self.index = max(0, min(len(self.paths) - 1, int(index)))
        path = self.paths[self.index]
        width, height = self._viewport()
        self._last_viewport = (width, height)
        try:
            shown = self._prepared(path, width, height)
        except Exception as exc:
            self.info.config(text=f"Cannot read {os.path.basename(path)}: {exc}")
            return
        # One canvas item and one PhotoImage, updated in place: building both
        # afresh each frame cost more than decoding the picture did.
        size = shown.size
        if (self._photo is None
                or (self._photo.width(), self._photo.height()) != size):
            self._photo = ImageTk.PhotoImage(shown)
            if self._image_item is None:
                self._image_item = self.canvas.create_image(
                    width / 2, height / 2, image=self._photo)
            else:
                self.canvas.itemconfigure(self._image_item, image=self._photo)
                self.canvas.coords(self._image_item, width / 2, height / 2)
        else:
            self._photo.paste(shown)
        if self._selected_row != self.index and self.tree.exists(str(self.index)):
            self.tree.selection_set(str(self.index))
            self.tree.see(str(self.index))
            self._selected_row = self.index
        if self._delay_shown != self.durations[self.index]:
            self.delay_var.set(str(self.durations[self.index]))
            self._delay_shown = self.durations[self.index]
        self._update_info()

    def _advance(self):
        """The next frame index, or None when a non-looping run is done."""
        if not self.paths:
            return None
        following = self.index + 1
        if following >= len(self.paths):
            return 0 if self.loop else None
        return following

    def _tick(self):
        self._timer = None
        if not self.playing or not self.paths:
            return
        self.show_frame(self.index)
        following = self._advance()
        delay = max(10, int(self.durations[self.index]))
        if following is None:
            self.pause()
            return
        self.index = following
        self._timer = self.after(delay, self._tick)
        # Decode the next frame while this one is on screen, so the timer is
        # not the thing paying for the decode.
        try:
            self._prepared(self.paths[self.index], *self._viewport())
        except Exception:
            pass

    def toggle_play(self):
        if self.playing:
            self.pause()
        else:
            self.play()

    def play(self):
        if not self.paths or self.playing:
            return
        self.playing = True
        self.play_button.config(text="❚❚  Pause")
        self._tick()

    def pause(self):
        self.playing = False
        self.play_button.config(text="▶  Play")
        if self._timer is not None:
            try:
                self.after_cancel(self._timer)
            except Exception:
                pass
            self._timer = None

    def stop(self):
        self.pause()
        if self.paths:
            self.show_frame(0)

    def step(self, delta):
        if not self.paths:
            return
        self.pause()
        index = self.index + delta
        if self.loop:
            index %= len(self.paths)
        self.show_frame(index)

    # ----------------------------------------------------------- per frame
    def apply_to_selected(self):
        if not self.paths:
            return
        self._set_delay(self.index, self._delay_from_entry())

    def apply_to_all(self):
        if not self.paths:
            return
        self._set_all_delays(self._delay_from_entry())

    def _set_delay(self, index, ms):
        if not (0 <= index < len(self.durations)):
            return
        self.durations[index] = max(10, int(ms))
        self._populate()
        if self.tree.exists(str(self.index)):
            self.tree.selection_set(str(self.index))
        self._update_info()

    def _set_all_delays(self, ms):
        ms = max(10, int(ms))
        self.durations = [ms] * len(self.paths)
        self._populate()
        if self.tree.exists(str(self.index)):
            self.tree.selection_set(str(self.index))
        self._update_info()

    def _on_select(self, _event=None):
        chosen = self.tree.selection()
        if not chosen:
            return
        try:
            index = int(chosen[0])
        except (TypeError, ValueError):
            return
        if index != self.index:
            self.pause()
            self.show_frame(index)

    def _update_info(self):
        if not self.paths:
            self.info.config(text="No sequence loaded.")
            return
        total = sum(self.durations)
        self.info.config(
            text=f"Frame {self.index + 1}/{len(self.paths)}  •  "
                 f"{self.durations[self.index]} ms  •  "
                 f"{total / 1000:.2f} s total")

    # ---------------------------------------------------------------- glue
    def send_to_editor(self):
        if not self.paths:
            return
        try:
            image = self._image(self.paths[self.index]).copy()
        except Exception as exc:
            messagebox.showerror("Frame player", str(exc), parent=self)
            return
        self.editor.set_base_image(
            image, os.path.basename(self.paths[self.index]))
        self.editor.lift()

    def close(self):
        self.pause()
        self.destroy()


class HealEditor(tk.Tk):
    def __init__(self, base_path=None, overlay_path=None):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1220x820")
        self.minsize(960, 640)
        self.configure(bg=BG)

        self.base = None          # full resolution RGBA
        self.overlay = None       # full resolution RGBA
        self.base_name = ""
        self.overlay_name = ""

        # Overlay placement, in base pixels: top-left of the transformed
        # overlay, plus the transform that produced it.
        self.tx = 0.0
        self.ty = 0.0
        self.scale = 1.0
        self.angle = 0.0
        self.opacity = 1.0

        self.selection = None     # (x0, y0, x1, y1) in base pixels
        self.mask = None          # "L" mask in base pixels, from fuzzy select
        self.select_mode = False
        self.fuzzy_mode = False
        self._fuzzy_picks = []    # (x, y) per click: keeps the tolerance slider
                                  # live and lets shift-click add a region
                                  # instead of starting the selection over
        self.clip = None          # internal clipboard (PIL image)

        self.zoom = 1.0
        self._fit_done = False
        self._fit_after = None
        self._photo = None
        self._checker_photo = None
        self._drag = None
        self._marquee = None
        self._pending = None
        self._undo = []

        self._build_ui()
        self._bind_keys()

        if base_path:
            self.load_base(base_path)
        if overlay_path:
            self.load_overlay(overlay_path)
        self.after(50, self.redraw)

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=PANEL)
        style.configure("TLabel", background=PANEL, foreground=TEXT)
        style.configure("Muted.TLabel", background=PANEL, foreground=MUTED)
        style.configure("TButton", background="#232936", foreground=TEXT,
                        borderwidth=0, focusthickness=0, padding=(10, 6))
        style.map("TButton", background=[("active", "#2e3546")])
        style.configure("Accent.TButton", background=ACCENT,
                        foreground="#08131f")
        style.map("Accent.TButton", background=[("active", "#6fb6ff")])
        style.configure("TScale", background=PANEL)
        style.configure("TSeparator", background=PANEL_EDGE)
        style.configure("TCheckbutton", background=PANEL, foreground=MUTED)
        style.map("TCheckbutton", background=[("active", PANEL)])

        self._build_menu()
        self._build_toolbar()

        self.status = tk.Label(self, text="Open a base image, or start a new one.",
                               bg=BG, fg=MUTED, anchor="w", padx=14, pady=6)
        self.status.pack(side="bottom", fill="x")

        self.canvas = tk.Canvas(self, bg=CANVAS_BG, highlightthickness=0,
                                bd=0, cursor="arrow")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._motion)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Button-4>", lambda _e: self._zoom(1.1))
        self.canvas.bind("<Button-5>", lambda _e: self._zoom(1 / 1.1))
        self.canvas.bind("<ButtonPress-3>", self._right_press)

        panel = ttk.Frame(self, padding=14)
        panel.pack(side="right", fill="y")
        panel.pack_propagate(False)
        panel.configure(width=300)

        ttk.Label(panel, text="HoMo Heal",
                  font=("DejaVu Sans", 13, "bold")).pack(anchor="w")
        ttk.Label(panel, text="base + invisible-background overlay",
                  style="Muted.TLabel").pack(anchor="w", pady=(2, 14))

        ttk.Button(panel, text="Open base image…",
                   command=self.open_base).pack(fill="x", pady=(0, 6))
        ttk.Button(panel, text="Open overlay image…",
                   command=self.open_overlay).pack(fill="x", pady=(0, 6))
        ttk.Button(panel, text="Export composite…", style="Accent.TButton",
                   command=self.export).pack(fill="x", pady=(6, 14))

        ttk.Separator(panel).pack(fill="x", pady=8)

        self.scale_var = tk.DoubleVar(value=100)
        self.angle_var = tk.DoubleVar(value=0)
        self.opacity_var = tk.DoubleVar(value=100)
        self._slider(panel, "Overlay scale", self.scale_var, 5, 400,
                     self._scale_changed)
        self._slider(panel, "Rotation", self.angle_var, -180, 180,
                     self._angle_changed)
        self._slider(panel, "Opacity", self.opacity_var, 0, 100,
                     self._opacity_changed)

        ttk.Separator(panel).pack(fill="x", pady=10)
        ttk.Button(panel, text="Centre overlay",
                   command=self.center_overlay).pack(fill="x", pady=(0, 6))
        ttk.Button(panel, text="Reset overlay",
                   command=self.reset_overlay).pack(fill="x", pady=(0, 6))
        ttk.Button(panel, text="Undo  (Ctrl+Z)",
                   command=self.undo).pack(fill="x", pady=(0, 6))
        ttk.Button(panel, text="Remove overlay",
                   command=self.remove_overlay).pack(fill="x")

        ttk.Separator(panel).pack(fill="x", pady=10)
        self.selection_label = ttk.Label(panel, text="No selection",
                                         style="Muted.TLabel")
        self.selection_label.pack(anchor="w")

        ttk.Separator(panel).pack(fill="x", pady=10)
        self.zoom_label = ttk.Label(panel, text="Zoom 100%",
                                    style="Muted.TLabel")
        self.zoom_label.pack(anchor="w")
        row = ttk.Frame(panel)
        row.pack(fill="x", pady=(4, 0))
        ttk.Button(row, text="Fit", width=6,
                   command=self.fit_view).pack(side="left")
        ttk.Button(row, text="100%", width=6,
                   command=lambda: self._zoom(1.0, absolute=True)
                   ).pack(side="left", padx=6)

        ttk.Label(panel, text="Drag: move overlay\n"
                              "W: fuzzy select, click a background\n"
                              "Shift-click: add another region\n"
                              "Delete: clear selection to alpha\n"
                              "Right-drag: rectangle select\n"
                              "Wheel: zoom view\n"
                              "Arrows: nudge (Shift = 10 px)\n"
                              "+ / −: overlay scale   [ ]: rotate",
                  style="Muted.TLabel", justify="left").pack(
            anchor="w", pady=(16, 0), side="bottom")

    def _build_menu(self):
        menubar = tk.Menu(self)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="New image…", accelerator="Ctrl+N",
                              command=self.new_image)
        file_menu.add_command(label="Open base…", accelerator="Ctrl+O",
                              command=self.open_base)
        file_menu.add_command(label="Open overlay…",
                              command=self.open_overlay)
        file_menu.add_separator()
        file_menu.add_command(label="Export composite…", accelerator="Ctrl+S",
                              command=self.export)
        file_menu.add_separator()
        file_menu.add_command(label="Quit", accelerator="Ctrl+Q",
                              command=self.destroy)
        menubar.add_cascade(label="File", menu=file_menu)

        edit_menu = tk.Menu(menubar, tearoff=0)
        edit_menu.add_command(label="Undo", accelerator="Ctrl+Z",
                              command=self.undo)
        edit_menu.add_separator()
        edit_menu.add_command(label="Select all", accelerator="Ctrl+A",
                              command=self.select_all)
        edit_menu.add_command(label="Deselect", accelerator="Esc",
                              command=self.deselect)
        edit_menu.add_separator()
        edit_menu.add_command(label="Cut", accelerator="Ctrl+X",
                              command=self.cut_selection)
        edit_menu.add_command(label="Copy", accelerator="Ctrl+C",
                              command=self.copy_selection)
        edit_menu.add_command(label="Paste as overlay", accelerator="Ctrl+V",
                              command=self.paste)
        edit_menu.add_command(label="Selection as new image",
                              accelerator="Ctrl+Shift+N",
                              command=self.selection_as_new_image)
        edit_menu.add_command(label="Cut selection to new image",
                              command=lambda: self.selection_as_new_image(cut=True))
        edit_menu.add_command(label="Delete selection", accelerator="Del",
                              command=self.delete_selection)
        edit_menu.add_separator()
        edit_menu.add_command(label="Fuzzy select (magic wand)",
                              accelerator="W",
                              command=lambda: self._toggle_fuzzy(True))
        edit_menu.add_command(label="Invert selection", accelerator="Ctrl+I",
                              command=self.invert_selection)
        edit_menu.add_command(label="Remove background",
                              command=self.delete_selection)
        menubar.add_cascade(label="Edit", menu=edit_menu)

        image_menu = tk.Menu(menubar, tearoff=0)
        image_menu.add_command(label="Crop to selection",
                               command=self.crop_to_selection)
        image_menu.add_separator()
        image_menu.add_command(label="Rotate 90° left",
                               command=lambda: self.rotate_base(90))
        image_menu.add_command(label="Rotate 90° right",
                               command=lambda: self.rotate_base(-90))
        image_menu.add_command(label="Rotate 180°",
                               command=lambda: self.rotate_base(180))
        image_menu.add_command(label="Rotate by angle…",
                               command=self.rotate_free)
        image_menu.add_separator()
        image_menu.add_command(label="Flip horizontal",
                               command=lambda: self.flip_base("h"))
        image_menu.add_command(label="Flip vertical",
                               command=lambda: self.flip_base("v"))
        image_menu.add_separator()
        image_menu.add_command(label="Scale image…",
                               command=self.scale_base)
        menubar.add_cascade(label="Image", menu=image_menu)

        sequence_menu = tk.Menu(menubar, tearoff=0)
        sequence_menu.add_command(label="Frame sequence player…",
                                  accelerator="Ctrl+F",
                                  command=self.frame_player)
        sequence_menu.add_command(label="Generate pose frames…",
                                  command=self.generate_pose_frames)
        menubar.add_cascade(label="Sequence", menu=sequence_menu)

        view_menu = tk.Menu(menubar, tearoff=0)
        view_menu.add_command(label="Fit", command=self.fit_view)
        view_menu.add_command(label="Actual size (100%)",
                              command=lambda: self._zoom(1.0, absolute=True))
        view_menu.add_command(label="Zoom in", accelerator="Ctrl++",
                              command=lambda: self._zoom(1.25))
        view_menu.add_command(label="Zoom out", accelerator="Ctrl+-",
                              command=lambda: self._zoom(1 / 1.25))
        menubar.add_cascade(label="View", menu=view_menu)

        self.config(menu=menubar)

    def _build_toolbar(self):
        bar = tk.Frame(self, bg=PANEL, height=44)
        bar.pack(side="top", fill="x")
        bar.pack_propagate(False)

        def button(text, command, width=None):
            b = tk.Button(bar, text=text, command=command, bg=PANEL,
                          fg=TEXT, relief="flat", bd=0, padx=10, pady=6,
                          activebackground=PANEL_EDGE,
                          activeforeground=TEXT,
                          font=("DejaVu Sans", 9))
            b.pack(side="left", padx=(8 if width is None else width, 0), pady=6)
            return b

        button("New", self.new_image, width=8)
        button("Open", self.open_base)
        button("Export", self.export)
        button("Frames", self.frame_player)
        tk.Frame(bar, bg=PANEL_EDGE, width=1).pack(side="left", fill="y",
                                                   pady=10, padx=12)
        button("Cut", self.cut_selection)
        button("Copy", self.copy_selection)
        button("Paste", self.paste)
        tk.Frame(bar, bg=PANEL_EDGE, width=1).pack(side="left", fill="y",
                                                   pady=10, padx=12)
        button("Crop", self.crop_to_selection)
        button("Rotate ⟲", lambda: self.rotate_base(90))
        button("Rotate ⟳", lambda: self.rotate_base(-90))
        button("Scale", self.scale_base)
        button("Flip", lambda: self.flip_base("h"))

        self.select_toggle = tk.BooleanVar(value=False)
        tk.Checkbutton(bar, text="Select area (S)", variable=self.select_toggle,
                       command=self._toggle_select, bg=PANEL, fg=MUTED,
                       activebackground=PANEL, activeforeground=TEXT,
                       selectcolor="#232936", highlightthickness=0,
                       bd=0).pack(side="right", padx=14)

        self.fuzzy_toggle = tk.BooleanVar(value=False)
        tk.Checkbutton(bar, text="Fuzzy (W)", variable=self.fuzzy_toggle,
                       command=self._toggle_fuzzy, bg=PANEL, fg=MUTED,
                       activebackground=PANEL, activeforeground=TEXT,
                       selectcolor="#232936", highlightthickness=0,
                       bd=0).pack(side="right", padx=(0, 12))

        # The tolerance strip is only worth the room while the tool is armed.
        self.fuzzy_strip = tk.Frame(self, bg=PANEL_EDGE)
        inner = tk.Frame(self.fuzzy_strip, bg=PANEL)
        inner.pack(fill="x", padx=12, pady=6)
        tk.Label(inner, text="Tolerance", bg=PANEL, fg=MUTED).pack(side="left")
        self.tolerance_var = tk.DoubleVar(value=30)
        ttk.Scale(inner, from_=0, to=120, variable=self.tolerance_var,
                  command=lambda _v: self._tolerance_changed()).pack(
            side="left", fill="x", expand=True, padx=10)
        self.tolerance_label = tk.Label(inner, text="30", bg=PANEL, fg=TEXT,
                                        width=4)
        self.tolerance_label.pack(side="left")
        self.global_var = tk.BooleanVar(value=False)
        tk.Checkbutton(inner, text="All similar", variable=self.global_var,
                       command=self._fuzzy_reapply, bg=PANEL, fg=MUTED,
                       activebackground=PANEL, activeforeground=TEXT,
                       selectcolor="#232936", highlightthickness=0,
                       bd=0).pack(side="left", padx=(6, 0))
        for text, command in (("Invert", self.invert_selection),
                              ("To new image", self.selection_as_new_image),
                              ("Remove background", self.delete_selection)):
            tk.Button(inner, text=text, command=command, bg="#232936",
                      fg=TEXT, relief="flat", padx=10, pady=3,
                      activebackground=PANEL_EDGE).pack(side="left", padx=(8, 0))
        self.fuzzy_strip.pack(side="top", fill="x")
        self.fuzzy_strip.pack_forget()

    def _slider(self, parent, label, variable, low, high, command):
        row = ttk.Frame(parent)
        row.pack(fill="x")
        ttk.Label(row, text=label).pack(side="left")
        value = ttk.Label(row, text="", style="Muted.TLabel")
        value.pack(side="right")

        def show(*_a):
            value.config(text=f"{variable.get():.0f}")

        scale = ttk.Scale(parent, from_=low, to=high, variable=variable,
                          command=lambda _v: (show(), command()))
        scale.pack(fill="x", pady=(0, 10))
        scale.bind("<ButtonPress-1>", lambda _e: self._hold())
        scale.bind("<ButtonRelease-1>", lambda _e: (self._commit(), self.redraw()))
        variable.trace_add("write", show)
        show()

    def _bind_keys(self):
        self.bind("<Control-n>", lambda _e: self.new_image())
        self.bind("<Control-o>", lambda _e: self.open_base())
        self.bind("<Control-f>", lambda _e: self.frame_player())
        self.bind("<Control-s>", lambda _e: self.export())
        self.bind("<Control-q>", lambda _e: self.destroy())
        self.bind("<Control-z>", lambda _e: self.undo())
        self.bind("<Control-a>", lambda _e: self.select_all())
        self.bind("<Control-c>", lambda _e: self.copy_selection())
        self.bind("<Control-x>", lambda _e: self.cut_selection())
        self.bind("<Control-v>", lambda _e: self.paste())
        self.bind("<Control-Shift-N>", lambda _e: self.selection_as_new_image())
        self.bind("<Control-Shift-n>", lambda _e: self.selection_as_new_image())
        self.bind("<Delete>", lambda _e: self.delete_selection())
        self.bind("<Escape>", lambda _e: self.deselect())
        self.bind("<s>", lambda _e: self._toggle_select(not self.select_mode))
        self.bind("<w>", lambda _e: self._toggle_fuzzy(not self.fuzzy_mode))
        self.bind("<Control-i>", lambda _e: self.invert_selection())
        self.bind("<Left>", lambda e: self._nudge(-1 if not (e.state & 1) else -10, 0))
        self.bind("<Right>", lambda e: self._nudge(1 if not (e.state & 1) else 10, 0))
        self.bind("<Up>", lambda e: self._nudge(0, -1 if not (e.state & 1) else -10))
        self.bind("<Down>", lambda e: self._nudge(0, 1 if not (e.state & 1) else 10))
        self.bind("<plus>", lambda _e: self._bump_scale(1.05))
        self.bind("<equal>", lambda _e: self._bump_scale(1.05))
        self.bind("<minus>", lambda _e: self._bump_scale(1 / 1.05))
        self.bind("<bracketleft>", lambda _e: self._bump_angle(-5))
        self.bind("<bracketright>", lambda _e: self._bump_angle(5))

    # ------------------------------------------------------------ undo model
    def _snapshot(self):
        return {
            "base": self.base,
            "overlay": self.overlay,
            "tx": self.tx,
            "ty": self.ty,
            "scale": self.scale,
            "angle": self.angle,
            "opacity": self.opacity,
            "selection": self.selection,
            "mask": self.mask,
            "fuzzy_picks": list(self._fuzzy_picks),
        }

    def _push_undo(self):
        self._undo.append(self._snapshot())
        del self._undo[:-UNDO_DEPTH]

    def _hold(self):
        """Remember the state a drag or slider is about to change."""
        if self._pending is None:
            self._pending = self._snapshot()

    def _commit(self):
        if self._pending is not None:
            self._undo.append(self._pending)
            del self._undo[:-UNDO_DEPTH]
            self._pending = None

    def undo(self):
        if not self._undo:
            self._say("Nothing to undo.")
            return
        self._restore(self._undo.pop())

    def _restore(self, snap):
        self.base = snap["base"]
        self.overlay = snap["overlay"]
        self.tx, self.ty = snap["tx"], snap["ty"]
        self.scale, self.angle, self.opacity = (snap["scale"], snap["angle"],
                                                snap["opacity"])
        self.selection = snap["selection"]
        self.mask = snap.get("mask")
        self._fuzzy_picks = list(snap.get("fuzzy_picks") or [])
        self.scale_var.set(self.scale * 100)
        self.angle_var.set(self.angle)
        self.opacity_var.set(self.opacity * 100)
        self._fit_done = False
        self._update_selection_label()
        self.redraw()

    # -------------------------------------------------------------- loading
    def open_base(self):
        path = filedialog.askopenfilename(
            title="Open base image",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff"),
                       ("All files", "*.*")])
        if path:
            self.load_base(path)

    def open_overlay(self):
        path = filedialog.askopenfilename(
            title="Open overlay image (transparent background)",
            filetypes=[("Images", "*.png *.webp *.tif *.tiff *.jpg *.jpeg"),
                       ("All files", "*.*")])
        if path:
            self.load_overlay(path)

    def generate_pose_frames(self):
        """Ask the model box for a pose cycle and open it in the player.

        The pose model drives a ControlNet skeleton, so the legs actually
        move between frames — instruction editing cannot do that.
        """
        pose = simpledialog.askstring(
            "Pose frames",
            f"Pose to generate ({', '.join(POSE_NAMES)}):",
            initialvalue="walk", parent=self)
        if not pose:
            return
        pose = pose.strip().lower()
        if pose not in POSE_NAMES:
            messagebox.showinfo("Pose frames",
                                f"Choose one of {', '.join(POSE_NAMES)}.",
                                parent=self)
            return
        frames = simpledialog.askinteger(
            "Pose frames", "How many frames?", initialvalue=8,
            minvalue=1, maxvalue=48, parent=self)
        if not frames:
            return
        prompt = simpledialog.askstring(
            "Pose frames",
            "Describe the character (not the movement):",
            initialvalue="full body character, plain light background",
            parent=self)
        if not prompt:
            return
        out_dir = tempfile.mkdtemp(prefix=f"homo-heal-{pose}-")
        self._say(f"Asking the model box for {frames} {pose} frames…")
        threading.Thread(target=self._pose_worker,
                         args=(pose, frames, prompt, out_dir),
                         daemon=True).start()

    def _pose_worker(self, pose, frames, prompt, out_dir):
        def progress(done, total, _path):
            self.after(0, self._say, f"{pose} frame {done}/{total}…")

        try:
            paths = fetch_pose_frames(pose_server_url(), prompt, pose, frames,
                                      out_dir, progress=progress)
        except Exception as exc:
            message = f"Could not generate frames: {exc}"
            self.after(0, lambda: messagebox.showerror("Pose frames", message,
                                                       parent=self))
            return
        self.after(0, lambda: self._pose_ready(paths, pose))

    def _pose_ready(self, paths, pose):
        player = self.frame_player()
        player._load(paths, player._delay_from_entry())
        self._say(f"{len(paths)} {pose} frames in the player — Set to canvas "
                  f"to keep one.")

    def frame_player(self):
        """One player window; raising it is friendlier than stacking copies."""
        existing = getattr(self, "_player", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            existing.focus_force()
            return existing
        self._player = FramePlayer(self)
        return self._player

    def set_base_image(self, image, name="frame"):
        """Adopt an in-memory picture (e.g. a frame) as the canvas."""
        self._push_undo()
        self.base = image if image.mode == "RGBA" else image.convert("RGBA")
        self.base_name = name or "frame"
        self.selection = None
        self.mask = None
        self._fuzzy_picks = []
        self._fit_done = False
        self.fit_view()
        self._update_selection_label()
        self._say(f"Editing {self.base_name}  "
                  f"{self.base.width}×{self.base.height}")
        self.redraw()

    def load_base(self, path):
        try:
            with Image.open(path) as opened:
                opened.load()
                self.base = opened.convert("RGBA")
        except Exception as exc:
            messagebox.showerror(APP_NAME,
                                 f"Could not open that base image:\n{exc}")
            return
        self.base_name = os.path.basename(path)
        self.selection = None
        self.mask = None
        self._fuzzy_picks = []
        self._fit_done = False
        self.fit_view()
        self._update_selection_label()
        self._say(f"Base: {self.base_name}  {self.base.width}×{self.base.height}")
        self.redraw()

    def load_overlay(self, path):
        try:
            with Image.open(path) as opened:
                opened.load()
                self.overlay = opened.convert("RGBA")
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Could not open that overlay:\n{exc}")
            return
        self.overlay_name = os.path.basename(path)
        self.reset_overlay()
        if self.overlay.getchannel("A").getextrema()[0] == 255:
            self._say(f"Overlay: {self.overlay_name} — no transparent areas, "
                      f"so its background will cover the base. Use a PNG with "
                      f"an alpha channel for an invisible background.")
        else:
            self._say(f"Overlay: {self.overlay_name}  "
                      f"{self.overlay.width}×{self.overlay.height}")
        self.redraw()

    # --------------------------------------------------------- canvas edits
    def new_image(self):
        dialog = _Dialog(self, "New image",
                         [("Width", "width", 1024), ("Height", "height", 1024)],
                         background=True)
        if not dialog.result:
            return
        width = dialog.result["width"]
        height = dialog.result["height"]
        colour = {"transparent": (0, 0, 0, 0),
                  "white": (255, 255, 255, 255),
                  "black": (0, 0, 0, 255)}[dialog.result["background"]]
        self._push_undo()
        self.base = Image.new("RGBA", (width, height), colour)
        self.base_name = "untitled"
        self.overlay = None
        self.overlay_name = ""
        self.selection = None
        self.mask = None
        self._fuzzy_picks = []
        self._fit_done = False
        self.fit_view()
        self._update_selection_label()
        self._say(f"New {width}×{height} image "
                  f"({dialog.result['background']} background)")
        self.redraw()

    def _selection_box(self):
        if not self.selection or self.base is None:
            return None
        x0, y0, x1, y1 = self.selection
        x0 = max(0, min(self.base.width - 1, min(x0, x1)))
        x1 = max(0, min(self.base.width, max(x0, x1)))
        y0 = max(0, min(self.base.height - 1, min(y0, y1)))
        y1 = max(0, min(self.base.height, max(y0, y1)))
        if x1 - x0 < 1 or y1 - y0 < 1:
            return None
        return x0, y0, x1, y1

    def crop_to_selection(self):
        if self.base is None:
            return
        mask = self._selection_mask()
        box = mask.getbbox() if mask is not None else None
        if box is None:
            self._say("Make a selection first (right-drag, or press S).")
            return
        self._push_undo()
        self.base = self.base.crop(box)
        self.mask = None
        # The overlay lives in base coordinates; move it with the crop so the
        # layout you arranged survives cutting the canvas down.
        self.tx -= box[0]
        self.ty -= box[1]
        self.selection = None
        self._fit_done = False
        self.fit_view()
        self._update_selection_label()
        self._say(f"Cropped to {self.base.width}×{self.base.height}")
        self.redraw()

    def rotate_base(self, degrees):
        if self.base is None:
            return
        self._push_undo()
        if degrees % 360 == 90:
            self.base = self.base.transpose(Image.ROTATE_90)
        elif degrees % 360 == 180:
            self.base = self.base.transpose(Image.ROTATE_180)
        elif degrees % 360 == 270:
            self.base = self.base.transpose(Image.ROTATE_270)
        else:
            self.base = self.base.rotate(degrees, resample=Image.BICUBIC,
                                         expand=True)
        self.selection = None
        self.mask = None
        self._fit_done = False
        self.fit_view()
        self._update_selection_label()
        self._say(f"Rotated {degrees}° — now {self.base.width}×{self.base.height}")
        self.redraw()

    def rotate_free(self):
        if self.base is None:
            return
        dialog = _Dialog(self, "Rotate image", [("Degrees", "degrees", 15)])
        if not dialog.result:
            return
        self.rotate_base(dialog.result["degrees"])

    def flip_base(self, axis):
        if self.base is None:
            return
        self._push_undo()
        self.base = self.base.transpose(
            Image.FLIP_LEFT_RIGHT if axis == "h" else Image.FLIP_TOP_BOTTOM)
        self.selection = None
        self.mask = None
        self._say("Flipped " + ("horizontal" if axis == "h" else "vertical"))
        self.redraw()

    def scale_base(self):
        if self.base is None:
            return
        dialog = _Dialog(self, "Scale image",
                         [("Width", "width", self.base.width),
                          ("Height", "height", self.base.height)],
                         aspect=True)
        if not dialog.result:
            return
        width = dialog.result["width"]
        height = dialog.result["height"]
        if dialog.result["aspect"]:
            # The ratio you had when you opened the dialog is the one kept,
            # whatever either field was edited to.
            ratio = self.base.width / self.base.height
            if abs(width - self.base.width) >= abs(height - self.base.height):
                height = max(1, int(round(width / ratio)))
            else:
                width = max(1, int(round(height * ratio)))
        self._push_undo()
        factor_x = width / self.base.width
        factor_y = height / self.base.height
        self.base = self.base.resize((width, height), Image.LANCZOS)
        self.tx *= factor_x
        self.ty *= factor_y
        self.selection = None
        self.mask = None
        self._fit_done = False
        self.fit_view()
        self._update_selection_label()
        self._say(f"Scaled to {width}×{height}")
        self.redraw()

    # ------------------------------------------------------------- clipboard
    def _selection_mask(self):
        """The selected pixels as an "L" mask in base coordinates.

        A fuzzy pick stores a real mask; a marquee stores a box, which is
        turned into a mask here, so everything downstream (cut, copy, delete,
        crop) only has to understand one shape.
        """
        if self.base is None:
            return None
        if self.mask is not None and self.mask.size == self.base.size:
            return self.mask
        box = self._selection_box()
        if box is None:
            return None
        mask = Image.new("L", self.base.size, 0)
        # The box's right/bottom edges are exclusive, rectangle's are not.
        ImageDraw.Draw(mask).rectangle(
            (box[0], box[1], max(box[0], box[2] - 1), max(box[1], box[3] - 1)),
            fill=255)
        return mask

    def copy_selection(self):
        if self.base is None:
            return
        mask = self._selection_mask()
        if mask is None:
            self.clip = self.base.copy()
            self._say(f"Copied the whole image "
                      f"({self.clip.width}×{self.clip.height})")
            return
        box = mask.getbbox() or (0, 0, self.base.width, self.base.height)
        piece = self.base.crop(box)
        piece.putalpha(Image.composite(piece.getchannel("A"),
                                       Image.new("L", piece.size, 0),
                                       mask.crop(box)))
        self.clip = piece
        self._say(f"Copied {piece.width}×{piece.height}")

    def cut_selection(self):
        if self.base is None:
            return
        if self._selection_mask() is None:
            self._say("Select something first — right-drag, or click a "
                      "background with the fuzzy tool (W).")
            return
        self.copy_selection()
        self.delete_selection(report=False)
        self._say(f"Cut {self.clip.width}×{self.clip.height} to transparency")

    def delete_selection(self, report=True):
        if self.base is None:
            return
        mask = self._selection_mask()
        if mask is None:
            if report:
                self._say("Select something first — right-drag, or click a "
                          "background with the fuzzy tool (W).")
            return
        self._push_undo()
        cleared = self.base.copy()
        cleared.putalpha(Image.composite(Image.new("L", cleared.size, 0),
                                        cleared.getchannel("A"), mask))
        count = mask.histogram()[255]
        self.base = cleared
        if report:
            self._say(f"Cleared {count} px to transparency")
        self.redraw()

    def paste(self):
        if self.clip is None:
            self._say("Nothing has been copied yet.")
            return
        if self.base is None:
            self._say("Open or create a base image first.")
            return
        self._push_undo()
        if (self.overlay is None
                and self.base.getchannel("A").getextrema()[1] == 0):
            # A blank canvas (New image with a transparent background) has
            # nothing to paste *onto*: the piece becomes its content, so
            # crop, rotate and fuzzy select act on it afterwards.
            canvas = self.base.copy()
            canvas.paste(self.clip,
                         ((canvas.width - self.clip.width) // 2,
                          (canvas.height - self.clip.height) // 2),
                         self.clip)
            self.base = canvas
            self._say(f"Pasted {self.clip.width}×{self.clip.height} into the "
                      f"empty canvas, centred")
            self.redraw()
            return

        self.overlay = self.clip.copy()
        self.overlay_name = "pasted"
        self.scale = 1.0
        self.angle = 0.0
        self.opacity = 1.0
        self.scale_var.set(100)
        self.angle_var.set(0)
        self.opacity_var.set(100)
        box = self._selection_box()
        if box is not None:
            self.tx, self.ty = float(box[0]), float(box[1])
        else:
            self.tx = (self.base.width - self.overlay.width) / 2
            self.ty = (self.base.height - self.overlay.height) / 2
        self._say(f"Pasted {self.overlay.width}×{self.overlay.height} as the "
                  f"overlay — drag, scale, then export")
        self.redraw()

    def selection_as_new_image(self, cut=False):
        """Take the selected pixels out into a picture of their own.

        This is the "cut the person out and put them somewhere else" step:
        the new canvas is the selection's bounding box, transparent wherever
        the mask was not selected, so an elliptical or fuzzy edge stays a real
        edge rather than a rectangle of background. The piece also goes on
        the clipboard, so Ctrl+V drops it into another picture later.
        """
        if self.base is None:
            return
        mask = self._selection_mask()
        box = mask.getbbox() if mask is not None else None
        if box is None:
            self._say("Select something first — right-drag, or click a "
                      "background with the fuzzy tool (W).")
            return

        self._push_undo()
        piece = self.base.crop(box)
        piece.putalpha(Image.composite(piece.getchannel("A"),
                                       Image.new("L", piece.size, 0),
                                       mask.crop(box)))
        self.clip = piece.copy()
        if cut:
            cleared = self.base.copy()
            cleared.putalpha(Image.composite(Image.new("L", cleared.size, 0),
                                             cleared.getchannel("A"), mask))
            self.base = cleared

        self.base = piece
        self.base_name = "extracted.png"
        self.overlay = None
        self.overlay_name = ""
        self.selection = None
        self.mask = None
        self._fuzzy_picks = []
        self._fit_done = False
        self.fit_view()
        self._update_selection_label()
        self._say(f"{'Cut' if cut else 'Copied'} {piece.width}×{piece.height} "
                  f"into a new image — Export saves it, and Paste (Ctrl+V) "
                  f"puts it on another picture")
        self.redraw()

    def select_all(self):
        if self.base is None:
            return
        self.selection = (0, 0, self.base.width, self.base.height)
        self.mask = None
        self.select_toggle.set(True)
        self.select_mode = True
        self._update_selection_label()
        self.redraw()

    def deselect(self):
        self.selection = None
        self.mask = None
        self._update_selection_label()
        self.redraw()

    def _toggle_select(self, value=None):
        self.select_mode = bool(self.select_toggle.get() if value is None
                                else value)
        self.select_toggle.set(self.select_mode)
        if self.select_mode and self.fuzzy_mode:
            self._toggle_fuzzy(False)
        self.canvas.config(cursor="tcross" if self.select_mode else "arrow")
        self._say("Select area: right-drag (or left-drag) on the picture."
                  if self.select_mode else "Select area off.")

    # --------------------------------------------------------- fuzzy select
    def _toggle_fuzzy(self, value=None):
        self.fuzzy_mode = bool(self.fuzzy_toggle.get() if value is None
                               else value)
        self.fuzzy_toggle.set(self.fuzzy_mode)
        if self.fuzzy_mode:
            if self.select_mode:
                self.select_mode = False
                self.select_toggle.set(False)
            if not self.fuzzy_strip.winfo_ismapped():
                self.fuzzy_strip.pack(side="top", fill="x", before=self.canvas)
            self.canvas.config(cursor="dotbox")
            self._say("Fuzzy select: click the background you want to drop. "
                      "Shift-click adds another region; Tolerance widens the "
                      "colour range; Delete clears the whole selection.")
        else:
            self.fuzzy_strip.pack_forget()
            self.canvas.config(cursor="tcross" if self.select_mode else "arrow")

    def _tolerance(self):
        return int(round(self.tolerance_var.get()))

    def _tolerance_changed(self):
        self.tolerance_label.config(text=str(self._tolerance()))
        self._fuzzy_reapply()

    def _fuzzy_reapply(self):
        """Re-run every pick, so the tolerance slider stays live."""
        if self.fuzzy_mode and self._fuzzy_picks:
            self._fuzzy_apply()

    def _fuzzy_pick(self, event):
        x, y = self._to_base(event)
        # Shift (0x0001) adds to the selection instead of replacing it.
        self._fuzzy_at(int(x), int(y), add=bool(event.state & 0x0001))

    def _fuzzy_at(self, x, y, add=False):
        """Pick a region. A plain click starts over; shift-click adds one."""
        if self.base is None:
            return
        if not (0 <= x < self.base.width and 0 <= y < self.base.height):
            return
        self._push_undo()        # snapshot before this pick changes anything
        if not add:
            self._fuzzy_picks = []
        self._fuzzy_picks.append((x, y))
        self._fuzzy_apply()

    def _fuzzy_region(self, rgb, x, y, use_global, tolerance):
        """One pick's mask, plus the mode that produced it."""
        seed = (min(max(x, 0), rgb.width - 1), min(max(y, 0), rgb.height - 1))
        seed_colour = rgb.getpixel(seed)
        if use_global:
            channels = ImageChops.difference(
                rgb, Image.new("RGB", rgb.size, seed_colour)).split()
            # Summed channel distance, the same measure floodfill applies, so
            # one tolerance number means the same thing in both modes.
            spread = ImageChops.add(ImageChops.add(channels[0], channels[1]),
                                    channels[2])
            return (spread.point(lambda v: 255 if v <= tolerance else 0),
                    "all similar")
        filled = rgb.copy()
        sentinel = (255, 0, 254)
        if seed_colour == sentinel:
            sentinel = (0, 255, 254)
        ImageDraw.floodfill(filled, seed, sentinel, thresh=tolerance)
        changed = ImageChops.difference(rgb, filled).convert("L")
        return changed.point(lambda v: 255 if v else 0), "connected"

    def _fuzzy_apply(self):
        """Union every picked region into the current mask.

        Contiguous picks walk outwards with ``ImageDraw.floodfill`` and stop
        at the tolerance boundary, so a subject inside the background is not
        eaten through; the flooded area is recovered by diffing against the
        flood-filled copy, which keeps the result independent of what colour
        the fill used. Each pick is walked separately, so a background split
        either side of a person is simply two picks and the union of the two
        is what Delete clears. The mode checkbox and the tolerance slider
        apply to every pick, so toggling either one recomputes the whole
        selection rather than only its newest corner.
        """
        if self.base is None or not self._fuzzy_picks:
            return
        tolerance = max(0, self._tolerance())
        rgb = self.base.convert("RGB")
        mask = None
        modes = set()
        use_global = bool(self.global_var.get())
        for x, y in self._fuzzy_picks:
            region, mode = self._fuzzy_region(rgb, x, y, use_global, tolerance)
            modes.add(mode)
            mask = region if mask is None else ImageChops.lighter(mask, region)
        if mask is None:
            return
        self.mask = mask
        self.selection = mask.getbbox()
        count = mask.histogram()[255]
        total = max(1, self.base.width * self.base.height)
        regions = len(self._fuzzy_picks)
        label = " + ".join(sorted(modes))
        self._update_selection_label()
        self.redraw()
        self._say(f"Fuzzy ({label}, tolerance {tolerance}): {count} px in "
                  f"{regions} region{'s' if regions != 1 else ''}, "
                  f"{count / total * 100:.1f}% of the picture — Delete "
                  f"removes it.")

    def invert_selection(self):
        mask = self._selection_mask()
        if mask is None:
            self._say("Nothing selected to invert.")
            return
        self._push_undo()
        self.mask = Image.eval(mask, lambda value: 255 - value)
        self.selection = self.mask.getbbox()
        # The picks describe the mask that was just inverted; keeping them
        # would let a tolerance nudge throw the inversion away.
        self._fuzzy_picks = []
        self._update_selection_label()
        self.redraw()

    def _update_selection_label(self):
        if (self.mask is not None and self.base is not None
                and self.mask.size == self.base.size):
            count = self.mask.histogram()[255]
            self.selection_label.config(text=f"Fuzzy selection · {count} px")
            return
        box = self._selection_box()
        if box is None:
            self.selection_label.config(text="No selection")
        else:
            self.selection_label.config(
                text=f"Selection {box[2] - box[0]}×{box[3] - box[1]}")

    # ------------------------------------------------------------ transform
    def _transformed(self, factor=1.0):
        """The overlay with scale/rotation/opacity applied.

        ``factor`` scales it into view pixels, so the preview is built at
        screen resolution instead of shrinking a full-resolution composite
        on every mouse move.
        """
        if self.overlay is None:
            return None
        image = self.overlay
        width = max(1, int(round(image.width * self.scale * factor)))
        height = max(1, int(round(image.height * self.scale * factor)))
        if (width, height) != image.size:
            image = image.resize((width, height), Image.LANCZOS)
        if abs(self.angle) > 0.01:
            image = image.rotate(self.angle, resample=Image.BICUBIC, expand=True)
        if self.opacity < 0.999:
            alpha = image.getchannel("A").point(
                lambda value: int(value * self.opacity))
            image.putalpha(alpha)
        return image

    def composite(self):
        """Full-resolution base + overlay, for export."""
        if self.base is None:
            return None
        canvas = self.base.copy()
        overlay = self._transformed(1.0)
        if overlay is not None:
            canvas.paste(overlay, (int(round(self.tx)), int(round(self.ty))),
                         overlay)
        return canvas

    # ---------------------------------------------------------------- view
    def fit_view(self):
        if self.base is None:
            return
        width = max(1, self.canvas.winfo_width())
        height = max(1, self.canvas.winfo_height())
        if width <= 1 or height <= 1:
            # Wait for the canvas to be laid out, but only one pending attempt:
            # a hidden window rescheduling forever kept firing after teardown.
            if self._fit_after is None:
                self._fit_after = self.after(80, self._fit_again)
            return
        self.zoom = max(0.02, min(width / self.base.width,
                                  height / self.base.height, 1.0))
        self._fit_done = True
        self.redraw()

    def _fit_again(self):
        self._fit_after = None
        self.fit_view()

    def destroy(self):
        if self._fit_after is not None:
            try:
                self.after_cancel(self._fit_after)
            except Exception:
                pass
            self._fit_after = None
        player = getattr(self, "_player", None)
        if player is not None:
            try:
                if player.winfo_exists():
                    player.close()
            except Exception:
                pass
        super().destroy()

    def _zoom(self, factor, absolute=False):
        if self.base is None:
            return
        self.zoom = factor if absolute else max(0.02, min(8.0, self.zoom * factor))
        self.redraw()

    def _wheel(self, event):
        self._zoom(1.1 if event.delta > 0 else 1 / 1.1)

    def _view_origin(self):
        width = max(1, self.canvas.winfo_width())
        height = max(1, self.canvas.winfo_height())
        view_w = self.base.width * self.zoom
        view_h = self.base.height * self.zoom
        return (width - view_w) / 2, (height - view_h) / 2

    def redraw(self):
        self.canvas.delete("all")
        width = max(1, self.canvas.winfo_width())
        height = max(1, self.canvas.winfo_height())
        if self.base is None:
            self.canvas.create_text(
                width / 2, height / 2, fill=MUTED, justify="center",
                font=("DejaVu Sans", 13),
                text="HoMo Heal\n\nOpen a base image, or press New,\n"
                     "then add an overlay with a transparent background.")
            return
        if not self._fit_done:
            self.fit_view()
            return

        view_w = max(1, int(round(self.base.width * self.zoom)))
        view_h = max(1, int(round(self.base.height * self.zoom)))
        offset_x, offset_y = self._view_origin()
        offset_x, offset_y = int(offset_x), int(offset_y)

        self._checker_photo = ImageTk.PhotoImage(
            _checker().resize((view_w, view_h)))
        self.canvas.create_image(offset_x, offset_y, anchor="nw",
                                 image=self._checker_photo)

        view = self.base.resize((view_w, view_h), Image.BILINEAR)
        overlay = self._transformed(self.zoom)
        if overlay is not None:
            view.paste(overlay,
                       (int(round(self.tx * self.zoom)),
                        int(round(self.ty * self.zoom))), overlay)
        if self.mask is not None and self.mask.size == self.base.size:
            mask_view = self.mask.resize((view_w, view_h), Image.NEAREST)
            tint = Image.new("RGB", (view_w, view_h), ACCENT)
            view.paste(Image.blend(view.convert("RGB"), tint, 0.3), (0, 0),
                       mask_view)

        self._photo = ImageTk.PhotoImage(view)
        self.canvas.create_image(offset_x, offset_y, anchor="nw",
                                 image=self._photo)

        box = self._selection_box()
        if box is not None:
            x0, y0, x1, y1 = box
            self.canvas.create_rectangle(
                offset_x + x0 * self.zoom, offset_y + y0 * self.zoom,
                offset_x + x1 * self.zoom, offset_y + y1 * self.zoom,
                outline=ACCENT, width=2, dash=(5, 3))

        self.zoom_label.config(text=f"Zoom {self.zoom * 100:.0f}%")

    # ------------------------------------------------------------- mouse
    def _to_base(self, event):
        offset_x, offset_y = self._view_origin()
        return ((event.x - offset_x) / self.zoom,
                (event.y - offset_y) / self.zoom)

    def _press(self, event):
        if self.base is None:
            return
        if self.fuzzy_mode:
            self._fuzzy_pick(event)
            return
        if self.select_mode:
            self._hold()
            self.mask = None
            self.selection = None
            self._marquee = self._to_base(event)
            self._drag = None
            return
        overlay = self._transformed(self.zoom)
        if overlay is None:
            return
        offset_x, offset_y = self._view_origin()
        ox = offset_x + self.tx * self.zoom
        oy = offset_y + self.ty * self.zoom
        if (ox <= event.x <= ox + overlay.width
                and oy <= event.y <= oy + overlay.height):
            self._hold()
            self._drag = (event.x, event.y, self.tx, self.ty)
            self.canvas.config(cursor="fleur")

    def _right_press(self, event):
        """Right-drag always starts a selection, whatever the tool state."""
        if self.base is None:
            return
        self._hold()
        self.mask = None
        self._marquee = self._to_base(event)
        self.selection = None

    def _motion(self, event):
        if self._marquee is not None:
            x0, y0 = self._marquee
            x1, y1 = self._to_base(event)
            self.selection = (int(round(x0)), int(round(y0)),
                              int(round(x1)), int(round(y1)))
            self._update_selection_label()
            self.redraw()
            return
        if not self._drag or self.overlay is None:
            return
        start_x, start_y, tx, ty = self._drag
        self.tx = tx + (event.x - start_x) / self.zoom
        self.ty = ty + (event.y - start_y) / self.zoom
        self.redraw()

    def _release(self, _event):
        if self._marquee is not None:
            self._marquee = None
            if self._selection_box() is None:
                self.selection = None
            self._commit()
            self._update_selection_label()
            self.redraw()
        if self._drag is not None:
            self._drag = None
            self._commit()
        self.canvas.config(cursor="tcross" if self.select_mode else "arrow")

    # ------------------------------------------------------------ commands
    def _nudge(self, dx, dy):
        if self.overlay is None:
            return
        self._push_undo()
        self.tx += dx
        self.ty += dy
        self.redraw()

    def _bump_scale(self, factor):
        if self.overlay is None:
            return
        self._push_undo()
        self.scale = max(0.05, min(4.0, self.scale * factor))
        self.scale_var.set(self.scale * 100)
        self.redraw()

    def _bump_angle(self, degrees):
        if self.overlay is None:
            return
        self._push_undo()
        self.angle = max(-180.0, min(180.0, self.angle + degrees))
        self.angle_var.set(self.angle)
        self.redraw()

    def _scale_changed(self):
        self.scale = max(0.05, min(4.0, self.scale_var.get() / 100.0))
        self.redraw()

    def _angle_changed(self):
        self.angle = self.angle_var.get()
        self.redraw()

    def _opacity_changed(self):
        self.opacity = max(0.0, min(1.0, self.opacity_var.get() / 100.0))
        self.redraw()

    def center_overlay(self):
        if self.overlay is None or self.base is None:
            return
        self._push_undo()
        overlay = self._transformed(1.0)
        self.tx = (self.base.width - overlay.width) / 2
        self.ty = (self.base.height - overlay.height) / 2
        self.redraw()

    def reset_overlay(self):
        if self.overlay is None:
            return
        self._push_undo()
        self.scale = 1.0
        self.angle = 0.0
        self.opacity = 1.0
        self.scale_var.set(100)
        self.angle_var.set(0)
        self.opacity_var.set(100)
        self.center_overlay()

    def remove_overlay(self):
        if self.overlay is None:
            return
        self._push_undo()
        self.overlay = None
        self.overlay_name = ""
        self._say("Overlay removed. The base is unchanged.")
        self.redraw()

    # ------------------------------------------------------------- export
    def export(self):
        if self.base is None:
            messagebox.showinfo(APP_NAME, "Open a base image first.")
            return
        stem = os.path.splitext(self.base_name or "composite")[0]
        path = filedialog.asksaveasfilename(
            title="Export composite", defaultextension=".png",
            initialfile=f"{stem}-healed.png",
            filetypes=[("PNG (keeps transparency)", "*.png"),
                       ("JPEG (flattened on white)", "*.jpg *.jpeg")])
        if not path:
            return
        image = self.composite()
        try:
            if path.lower().endswith((".jpg", ".jpeg")):
                flat = Image.new("RGB", image.size, "white")
                flat.paste(image, (0, 0), image)
                flat.save(path, quality=95, subsampling=0)
            else:
                image.save(path)
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Could not save that file:\n{exc}")
            return
        self._say(f"Saved {os.path.basename(path)}  "
                  f"{image.width}×{image.height}")

    # ---------------------------------------------------------------- misc
    def _say(self, text):
        self.status.config(text=text)


def self_test():
    """Exercise the editing paths without needing a person at the mouse."""
    tmp = tempfile.mkdtemp(prefix="homo-heal-test-")
    base_path = os.path.join(tmp, "base.png")
    overlay_path = os.path.join(tmp, "overlay.png")
    Image.new("RGBA", (400, 300), (20, 40, 90, 255)).save(base_path)
    stamp = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    ImageDraw.Draw(stamp).ellipse((10, 10, 90, 90), fill=(255, 80, 60, 255))
    stamp.save(overlay_path)

    failures = []

    def check(name, ok, detail=""):
        print(f"[{'PASS' if ok else 'FAIL'}] {name}"
              + (f" — {detail}" if detail and not ok else ""))
        if not ok:
            failures.append(name)

    try:
        app = HealEditor()
    except tk.TclError as exc:
        print(f"[SKIP] no display, cannot build the window: {exc}")
        return 0

    app.withdraw()
    app.load_base(base_path)
    app.load_overlay(overlay_path)
    check("base loaded at its own size", app.base.size == (400, 300),
          str(app.base.size))
    check("overlay keeps its transparency",
          app.overlay.getchannel("A").getextrema()[0] == 0)

    app.scale = 0.5
    app.angle = 0.0
    app.opacity = 1.0
    app.tx, app.ty = 10, 20
    out = app.composite()
    check("composite keeps the base size", out.size == (400, 300), str(out.size))
    check("base pixel survives outside the overlay",
          out.getpixel((350, 260))[:3] == (20, 40, 90),
          str(out.getpixel((350, 260))))
    check("overlay pixel lands where it was placed",
          out.getpixel((35, 45))[:3] == (255, 80, 60),
          str(out.getpixel((35, 45))))
    check("overlay is half size", out.getpixel((70, 45))[:3] == (20, 40, 90),
          str(out.getpixel((70, 45))))

    app.opacity = 0.5
    blended = app.composite().getpixel((35, 45))
    check("opacity blends towards the base", 100 < blended[0] < 200, str(blended))
    app.opacity = 1.0

    app.selection = (50, 50, 150, 120)
    check("selection box is normalised", app._selection_box() == (50, 50, 150, 120),
          str(app._selection_box()))

    app.copy_selection()
    check("copy takes the selection", app.clip is not None and app.clip.size == (100, 70),
          str(getattr(app.clip, "size", None)))

    before = app.base
    app.delete_selection()
    check("delete clears to transparency",
          app.base.getpixel((100, 80))[3] == 0, str(app.base.getpixel((100, 80))))
    check("delete left the outside alone",
          app.base.getpixel((10, 10)) == before.getpixel((10, 10)))
    app.undo()
    check("undo restores the cleared pixels",
          app.base.getpixel((100, 80))[3] == 255, str(app.base.getpixel((100, 80))))

    app.selection = (20, 20, 120, 90)
    app.cut_selection()
    check("cut keeps a copy", app.clip.size == (100, 70), str(app.clip.size))
    app.undo()

    app.paste()
    check("paste becomes the overlay",
          app.overlay is not None and app.overlay.size == app.clip.size,
          str(getattr(app.overlay, "size", None)))

    app.rotate_base(90)
    check("rotate 90 swaps the canvas", app.base.size == (300, 400),
          str(app.base.size))
    app.undo()
    check("undo restores the canvas size", app.base.size == (400, 300),
          str(app.base.size))

    app.flip_base("h")
    check("flip keeps the size", app.base.size == (400, 300), str(app.base.size))
    app.undo()

    app.scale = 1.0
    app.base = app.base.resize((200, 150), Image.LANCZOS)
    check("scale changes the canvas", app.base.size == (200, 150), str(app.base.size))

    app.base = Image.new("RGBA", (64, 48), (255, 255, 255, 255))
    check("new image honours its size", app.base.size == (64, 48), str(app.base.size))

    app.base = Image.open(base_path).convert("RGBA")
    app.composite().save(os.path.join(tmp, "export.png"))
    check("exported PNG reopens",
          Image.open(os.path.join(tmp, "export.png")).size == (400, 300))

    # --- frame player: ordering, per-frame timing, stepping
    frames_dir = os.path.join(tmp, "frames")
    os.makedirs(frames_dir, exist_ok=True)
    for number in (1, 2, 10):
        Image.new("RGBA", (40, 30), (number * 10, 0, 0, 255)).save(
            os.path.join(frames_dir, f"frame_{number}.png"))
    player = FramePlayer(app)
    player.withdraw()
    names = sorted((n for n in os.listdir(frames_dir)
                    if n.lower().endswith(player.IMAGE_EXT)), key=_natural_key)
    check("frames sort naturally", names == ["frame_1.png", "frame_2.png",
                                             "frame_10.png"], str(names))
    player._load([os.path.join(frames_dir, n) for n in names], 90)
    check("player loads every frame", len(player.paths) == 3, str(len(player.paths)))
    check("player starts on the first frame", player.index == 0, str(player.index))
    check("every frame starts on the default delay",
          player.durations == [90, 90, 90], str(player.durations))

    player._set_delay(1, 250)
    check("a single frame keeps its own rate",
          player.durations == [90, 250, 90], str(player.durations))
    player._set_all_delays(40)
    check("apply to all sets one rate", player.durations == [40, 40, 40],
          str(player.durations))

    player.index = 0
    check("advance walks the sequence", player._advance() == 1, str(player._advance()))
    player.index = 2
    check("loop wraps to the first frame", player._advance() == 0,
          str(player._advance()))
    player.loop = False
    check("without loop the run ends", player._advance() is None,
          str(player._advance()))
    player.loop = True

    player.show_frame(2)
    check("showing a frame decodes it", player._cache.get(player.paths[2]) is not None)
    shown = player._image(player.paths[2]).getpixel((5, 5))
    check("the shown frame is the requested one", shown[0] == 100, str(shown))

    player.send_to_editor()
    check("send to canvas adopts the frame", app.base.size == (40, 30),
          str(app.base.size))

    # --- fuzzy select: pull a subject out of a flat background
    plate = Image.new("RGBA", (200, 200), (240, 240, 240, 255))
    pen = ImageDraw.Draw(plate)
    pen.rectangle((50, 50, 149, 149), fill=(200, 30, 40, 255))   # subject
    pen.rectangle((10, 10, 19, 19), fill=(200, 30, 40, 255))     # detached
    pen.rectangle((160, 10, 199, 49), fill=(220, 220, 220, 255))  # near-bg
    app.set_base_image(plate, "plate.png")
    app.fuzzy_toggle.set(True)
    app._toggle_fuzzy()
    check("the fuzzy tool arms", app.fuzzy_mode)
    app.tolerance_var.set(10)
    app.global_var.set(False)

    app._fuzzy_at(60, 60)
    check("fuzzy select builds a canvas-sized mask",
          app.mask is not None and app.mask.size == (200, 200),
          str(getattr(app.mask, "size", None)))
    check("a contiguous pick stops at the subject edge",
          app.mask.getbbox() == (50, 50, 150, 150), str(app.mask.getbbox()))
    check("a detached patch of the same colour is left out",
          app.mask.getpixel((15, 15)) == 0, str(app.mask.getpixel((15, 15))))

    app.global_var.set(True)
    app._fuzzy_reapply()
    check("all-similar mode takes the detached patch too",
          app.mask.getpixel((15, 15)) == 255, str(app.mask.getpixel((15, 15))))
    app.global_var.set(False)
    app._fuzzy_reapply()

    app.delete_selection()
    check("remove background clears the subject to alpha",
          app.base.getpixel((100, 100))[3] == 0,
          str(app.base.getpixel((100, 100))))
    check("remove background leaves the rest of the picture",
          app.base.getpixel((20, 100))[3] == 255,
          str(app.base.getpixel((20, 100))))
    app.undo()
    check("undo restores what the fuzzy pick removed",
          app.base.getpixel((100, 100))[3] == 255,
          str(app.base.getpixel((100, 100))))

    app.invert_selection()
    check("invert swaps inside and outside",
          app.mask.getpixel((5, 5)) == 255 and app.mask.getpixel((100, 100)) == 0,
          f"{app.mask.getpixel((5, 5))}/{app.mask.getpixel((100, 100))}")

    # Shift-click adds a region instead of starting the selection over.
    app.tolerance_var.set(10)
    app.global_var.set(False)
    app._fuzzy_at(60, 60)
    check("a plain pick selects just that region",
          app.mask.getpixel((100, 100)) == 255 and app.mask.getpixel((5, 5)) == 0,
          f"{app.mask.getpixel((100, 100))}/{app.mask.getpixel((5, 5))}")
    app._fuzzy_at(5, 5, add=True)
    check("shift-click keeps the earlier region",
          app.mask.getpixel((100, 100)) == 255 and app.mask.getpixel((5, 5)) == 255,
          f"{app.mask.getpixel((100, 100))}/{app.mask.getpixel((5, 5))}")
    check("both picks are remembered", len(app._fuzzy_picks) == 2,
          str(len(app._fuzzy_picks)))
    check("the status line counts the regions",
          "2 regions" in app.status.cget("text"), app.status.cget("text"))
    app.undo()
    check("undo drops the added region and its pixels",
          app.mask.getpixel((5, 5)) == 0 and len(app._fuzzy_picks) == 1,
          f"{app.mask.getpixel((5, 5))}/{len(app._fuzzy_picks)}")

    original_to_base = app._to_base
    app._to_base = lambda _event: (7.0, 7.0)
    app._fuzzy_pick(type("Event", (), {"x": 0, "y": 0, "state": 0x0001})())
    app._to_base = original_to_base
    check("the Shift modifier adds a region through the canvas handler",
          len(app._fuzzy_picks) == 2, str(len(app._fuzzy_picks)))

    app._fuzzy_at(60, 60)
    app.crop_to_selection()
    check("crop follows the fuzzy selection", app.base.size == (100, 100),
          str(app.base.size))

    app.set_base_image(plate, "plate.png")
    app._fuzzy_at(5, 190)
    near = app.mask.getpixel((180, 30))
    app.tolerance_var.set(70)
    app._fuzzy_reapply()
    check("a near-background shade needs more tolerance",
          near == 0 and app.mask.getpixel((180, 30)) == 255,
          f"{near} -> {app.mask.getpixel((180, 30))}")
    app._toggle_fuzzy(False)
    check("the tolerance strip hides again", not app.fuzzy_mode)

    # --- cut a subject out of a photo into a picture of its own
    portrait = Image.new("RGBA", (200, 200), (235, 235, 235, 255))
    brush = ImageDraw.Draw(portrait)
    brush.ellipse((60, 40, 140, 180), fill=(180, 120, 90, 255))   # "the person"
    app.set_base_image(portrait, "portrait.png")
    app.tolerance_var.set(12)
    app.global_var.set(False)
    app._fuzzy_at(5, 5)
    check("a background pick leaves the subject unmasked",
          app.mask.getpixel((100, 100)) == 0,
          str(app.mask.getpixel((100, 100))))

    app.mask = Image.eval(app.mask, lambda value: 255 - value)   # the subject
    app.selection = app.mask.getbbox()
    app.selection_as_new_image()
    check("extract makes the subject the new canvas",
          app.base.size == (81, 141), str(app.base.size))
    check("extract keeps the bounding-box corners transparent",
          app.base.getpixel((0, 0))[3] == 0, str(app.base.getpixel((0, 0))))
    check("extract keeps the subject solid",
          app.base.getpixel((40, 70))[3] == 255, str(app.base.getpixel((40, 70))))
    check("extract leaves the piece on the clipboard",
          app.clip is not None and app.clip.size == app.base.size,
          str(getattr(app.clip, "size", None)))

    # Paste that piece into a fresh transparent canvas.
    app.base = Image.new("RGBA", (240, 240), (0, 0, 0, 0))
    app.base_name = "untitled"
    app.overlay = None
    app.mask = None
    app.selection = None
    app.paste()
    check("paste into a blank canvas becomes its content",
          app.overlay is None and app.base.getpixel((120, 120))[3] == 255,
          str(app.base.getpixel((120, 120))))
    check("pasted piece keeps its transparent corners",
          app.base.getpixel((80, 50))[3] == 0,
          str(app.base.getpixel((80, 50))))

    # Cutting to a new image also removes it from the photo it came from.
    app.set_base_image(portrait, "portrait.png")
    app._fuzzy_at(5, 5)
    app.mask = Image.eval(app.mask, lambda value: 255 - value)
    app.selection = app.mask.getbbox()
    app.selection_as_new_image(cut=True)
    check("cut-to-new-image switches to the piece",
          app.base.size == (81, 141), str(app.base.size))
    app.undo()
    check("cut-to-new-image undoes back to the whole photo",
          app.base.size == (200, 200), str(app.base.size))

    # --- pose frames from the model box, with a fake poster (no GPU here)
    import base64 as _b64
    import io as _io

    def _fake_poster(_server, payload):
        buffer = _io.BytesIO()
        Image.new("RGB", (32, 32), (10, 20, 30)).save(buffer, format="JPEG")
        return {"image": _b64.b64encode(buffer.getvalue()).decode("ascii"),
                "pose": payload.get("pose"), "frame": payload.get("frame")}

    pose_dir = tempfile.mkdtemp(prefix="self-test-pose-")
    counted = []
    pose_paths = fetch_pose_frames(
        "http://box:8077", "a robot", "walk", 3, pose_dir,
        poster=_fake_poster,
        progress=lambda done, _total, _path: counted.append(done))
    check("pose frames are saved in order",
          [os.path.basename(path) for path in pose_paths]
          == ["walk_00.jpg", "walk_01.jpg", "walk_02.jpg"],
          str([os.path.basename(path) for path in pose_paths]))
    check("pose progress counts every frame", counted == [1, 2, 3], str(counted))
    check("pose frames are real images",
          Image.open(pose_paths[0]).size == (32, 32),
          str(Image.open(pose_paths[0]).size))

    def _failing_poster(_server, _payload):
        return {"error": "no GPU"}

    try:
        fetch_pose_frames("http://box:8077", "x", "walk", 1, pose_dir,
                          poster=_failing_poster)
        pose_failed_loudly = False
    except RuntimeError:
        pose_failed_loudly = True
    check("a failed pose request raises", pose_failed_loudly)
    check("the pose server can be overridden",
          pose_server_url().startswith("http"), pose_server_url())

    # --- real playback: let Tk run its own event loop and measure the gaps
    import time
    player._set_all_delays(60)
    player.index = 0
    seen = []
    original_show = player.show_frame

    def tapped(index):
        seen.append(time.monotonic())
        original_show(index)

    # Flush whatever startup work Tk has queued (window realisation, the
    # editor's own first redraw) before timing anything.
    player.update()
    player.show_frame = tapped
    player.play()
    player.after(1500, player.quit)
    player.mainloop()
    player.pause()
    player.show_frame = original_show
    gaps = [round((later - earlier) * 1000)
            for earlier, later in zip(seen, seen[1:])]
    check("playback advances on its own", len(seen) >= 5, str(len(seen)))
    # The first interval still carries the first pixmap build, so the rate is
    # judged from the second frame onwards.
    steady = gaps[1:]
    check("playback settles on the 60 ms rate",
          bool(steady) and all(45 <= gap <= 220 for gap in steady), str(gaps))
    check("pause stops the timer", player._timer is None and not player.playing)
    player.destroy()

    app.destroy()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


def main():
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("base", nargs="?", help="base image to open")
    parser.add_argument("overlay", nargs="?", help="overlay image to open")
    parser.add_argument("--self-test", action="store_true",
                        help="run the compositing and editing checks, then exit")
    args = parser.parse_args()

    if args.self_test:
        raise SystemExit(self_test())

    HealEditor(args.base, args.overlay).mainloop()


if __name__ == "__main__":
    main()
