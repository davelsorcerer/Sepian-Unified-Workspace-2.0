#!/usr/bin/env python3
"""Layer Cam: a standalone camera with a movable crop and video recording.

The camera is read through OpenCV so the same crop is used for the preview,
photos, and video. The UI is GTK 4 and deliberately contains no Sepian imports.
"""

from __future__ import annotations

import argparse
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import cairo
import cv2
import numpy as np

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

try:
    from .crop import (
        CropRect,
        clamp_crop,
        default_crop,
        fit_rect,
        hit_test,
        map_rect,
        move_crop,
        resize_crop,
        zoom_crop,
    )
except ImportError:  # running as a script: python3 layer_cam/app.py
    from crop import (  # type: ignore[no-redef]
        CropRect,
        clamp_crop,
        default_crop,
        fit_rect,
        hit_test,
        map_rect,
        move_crop,
        resize_crop,
        zoom_crop,
    )


APP_NAME = "Layer Cam"
APP_ID = "io.github.layercam.LayerCam"
DISPLAY_RATIO = 9.0 / 16.0
RECORD_SIZE = (720, 1280)
PHOTO_SIZE = (1080, 1920)
FPS = 15
TICK_MS = 1000 // FPS
HANDLE_TOLERANCE = 30.0


def rotate_frame(frame: np.ndarray, angle: int) -> np.ndarray:
    """Rotate a BGR frame clockwise by the requested right angle."""
    angle %= 360
    if angle == 90:
        return cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
    if angle == 180:
        return cv2.rotate(frame, cv2.ROTATE_180)
    if angle == 270:
        return cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return frame


def crop_frame(frame: np.ndarray, crop: CropRect) -> np.ndarray:
    """Extract a normalized crop from a BGR frame."""
    height, width = frame.shape[:2]
    x0 = max(0, min(width - 1, int(round(crop.x * width))))
    y0 = max(0, min(height - 1, int(round(crop.y * height))))
    x1 = max(x0 + 1, min(width, int(round((crop.x + crop.w) * width))))
    y1 = max(y0 + 1, min(height, int(round((crop.y + crop.h) * height))))
    return frame[y0:y1, x0:x1]


def render_crop(
    frame: np.ndarray,
    crop: CropRect,
    size: tuple[int, int],
    fit: str = "contain",
) -> np.ndarray:
    """Render a crop into an exact BGR output canvas, preserving its aspect."""
    out_w, out_h = size
    sub = crop_frame(frame, crop)
    if sub.size == 0:
        return np.zeros((out_h, out_w, 3), dtype=np.uint8)

    source_h, source_w = sub.shape[:2]
    if fit == "cover":
        scale = max(out_w / source_w, out_h / source_h)
    else:
        scale = min(out_w / source_w, out_h / source_h)
    new_w = max(1, int(round(source_w * scale)))
    new_h = max(1, int(round(source_h * scale)))
    resized = cv2.resize(sub, (new_w, new_h), interpolation=cv2.INTER_LINEAR)

    canvas = np.zeros((out_h, out_w, 3), dtype=np.uint8)
    x = (out_w - new_w) // 2
    y = (out_h - new_h) // 2
    canvas[y : y + new_h, x : x + new_w] = resized
    return canvas


def audio_source_available() -> bool:
    """Whether PulseAudio/PipeWire exposes a default recording source."""
    if shutil.which("pactl") is None:
        return False
    try:
        result = subprocess.run(
            ["pactl", "get-default-source"],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


class CameraCapture:
    """Continuously read a V4L2 camera on a background thread."""

    def __init__(self, index: int) -> None:
        self.requested_index = index
        self.index: Optional[int] = None
        self.error = ""
        self._cap: Optional[cv2.VideoCapture] = None
        self._thread: Optional[threading.Thread] = None
        self._running = threading.Event()
        self._lock = threading.Lock()
        self._frame: Optional[np.ndarray] = None
        self.size = (0, 0)

    def start(self) -> None:
        candidates = [self.requested_index, 1, 2, 0]
        tried: set[int] = set()
        for index in candidates:
            if index in tried or index < 0:
                continue
            tried.add(index)
            cap = cv2.VideoCapture(index, cv2.CAP_V4L2)
            if not cap.isOpened():
                cap.release()
                continue
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_FPS, 30)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            ok, frame = cap.read()
            if not ok or frame is None:
                cap.release()
                continue
            self._cap = cap
            self.index = index
            self.size = (frame.shape[1], frame.shape[0])
            with self._lock:
                self._frame = frame
            self._running.set()
            self._thread = threading.Thread(
                target=self._read_loop, name="layer-cam-capture", daemon=True
            )
            self._thread.start()
            print(
                f"Layer Cam camera opened: index={index} "
                f"size={self.size[0]}x{self.size[1]}",
                flush=True,
            )
            return
        self.error = "Camera unavailable — close Snapshot or another camera app."

    def _read_loop(self) -> None:
        cap = self._cap
        if cap is None:
            return
        while self._running.is_set():
            ok, frame = cap.read()
            if ok and frame is not None:
                with self._lock:
                    self._frame = frame
                    self.size = (frame.shape[1], frame.shape[0])
            else:
                time.sleep(0.02)

    def latest(self) -> Optional[np.ndarray]:
        with self._lock:
            if self._frame is None:
                return None
            return self._frame.copy()

    def stop(self) -> None:
        self._running.clear()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None
        cap = self._cap
        self._cap = None
        if cap is not None:
            cap.release()


class Recorder:
    """Feed cropped frames and microphone audio to ffmpeg."""

    def __init__(self, path: Path, size: tuple[int, int], with_audio: bool) -> None:
        self.path = path
        self.size = size
        self.with_audio = with_audio
        self.error = ""
        self._accepting = True
        self._queue: queue.Queue[Optional[np.ndarray]] = queue.Queue(maxsize=3)
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._last_write = 0.0

        width, height = size
        if shutil.which("ffmpeg") is None:
            self.error = "ffmpeg is not installed"
            return
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{width}x{height}",
            "-r",
            str(FPS),
            "-i",
            "pipe:0",
        ]
        if with_audio:
            command += [
                "-f",
                "pulse",
                "-i",
                "default",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-shortest",
            ]
        command += [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(path),
        ]
        try:
            self._proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            self.error = f"Could not start recording: {exc}"
            return
        self._thread = threading.Thread(
            target=self._write_loop, name="layer-cam-encoder", daemon=True
        )
        self._thread.start()

    def _write_loop(self) -> None:
        while True:
            frame = self._queue.get()
            if frame is None:
                return
            proc = self._proc
            if proc is None or proc.stdin is None:
                return
            try:
                proc.stdin.write(frame.tobytes())
            except (BrokenPipeError, OSError):
                self.error = "Recording encoder stopped"
                return

    def check(self) -> str:
        if self.error:
            return self.error
        proc = self._proc
        if proc is not None and proc.poll() is not None:
            self.error = "Recording encoder exited"
        return self.error

    def write(self, frame: np.ndarray) -> None:
        if not self._accepting or self.error or self._proc is None:
            return
        if self._proc.poll() is not None:
            self.error = "Recording encoder exited"
            return
        now = time.monotonic()
        if now - self._last_write < 1.0 / FPS:
            return
        self._last_write = now
        try:
            if self._queue.full():
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
            self._queue.put_nowait(frame.copy())
        except queue.Full:
            pass

    def stop(self) -> str:
        self._accepting = False
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

        proc = self._proc
        self._proc = None
        if proc is None:
            return self.error
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            # A live PulseAudio input will keep ffmpeg alive after the video
            # pipe closes. SIGINT lets it write the MP4 trailer and exit.
            try:
                proc.send_signal(signal.SIGINT)
            except OSError:
                pass
            try:
                proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()

        if self.error:
            return self.error
        if proc.returncode not in (0, 255, None):
            self.error = f"Recording failed (ffmpeg exit {proc.returncode})"
        return self.error


class LayerCamApp:
    def __init__(self, app: Gtk.Application, args: argparse.Namespace) -> None:
        self.app = app
        self.args = args
        self.rotation = args.rotation % 360
        self.capture = CameraCapture(args.camera)
        self.recorder: Optional[Recorder] = None
        self.recording = False
        self._record_started = 0.0
        self._closing = False
        self._started = False
        self._raw: Optional[np.ndarray] = None
        self.rotated: Optional[np.ndarray] = None
        self.crop: Optional[CropRect] = None
        self.editing = False
        self._last_full_rect: Optional[CropRect] = None
        self._drag_mode: Optional[str] = None
        self._drag_crop: Optional[CropRect] = None
        self._drag_rect: Optional[CropRect] = None

        self.window = Gtk.ApplicationWindow(application=app)
        self.window.set_title(APP_NAME)
        self.window.add_css_class("layer-cam")
        self.window.set_default_size(720 if args.windowed else 1080, 1280 if args.windowed else 1920)
        self._install_css()
        self._build_ui()
        self.window.connect("close-request", self._on_close)
        self.window.present()
        GLib.idle_add(self._go_fullscreen)
        self.capture.start()
        GLib.timeout_add(TICK_MS, self._tick)

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _install_css(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(
            b"""
            window.layer-cam {
                background: #000;
                color: #fff;
                font-family: "Cantarell", "DejaVu Sans", sans-serif;
            }
            .topbar {
                padding: 16px 24px 34px;
                background-image: linear-gradient(180deg, rgba(0,0,0,0.86), rgba(0,0,0,0));
            }
            .brand {
                font-size: 20px;
                font-weight: 800;
                letter-spacing: 2px;
            }
            .status {
                font-size: 13px;
                color: #d5d9e5;
            }
            .status.error { color: #ff8e8e; }
            .bottombar {
                background: rgba(10, 12, 18, 0.78);
                border: 1px solid rgba(255, 255, 255, 0.18);
                border-radius: 999px;
                padding: 8px;
            }
            button.ctl {
                padding: 10px 16px;
                border-radius: 999px;
                background: rgba(255, 255, 255, 0.12);
                color: #fff;
                border: 1px solid rgba(255, 255, 255, 0.2);
                font-weight: 600;
            }
            button.ctl:hover { background: rgba(255, 255, 255, 0.22); }
            button.ctl.active {
                background: #f0c34a;
                color: #111;
                border-color: #f0c34a;
            }
            button.record {
                background: #e5484d;
                border-color: #e5484d;
                color: #fff;
            }
            button.record:hover { background: #f05a5f; }
            button.record.recording {
                background: #7f1d1d;
                border-color: #ff8e8e;
            }
            .crophint {
                padding: 8px 14px;
                border-radius: 999px;
                background: rgba(0, 0, 0, 0.58);
                color: #eef2ff;
                font-size: 13px;
            }
            """
        )
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def _button(self, label: str, callback, css: str = "") -> Gtk.Button:
        button = Gtk.Button(label=label)
        button.add_css_class("ctl")
        if css:
            button.add_css_class(css)
        button.connect("clicked", lambda *_: callback())
        return button

    def _build_ui(self) -> None:
        self.area = Gtk.DrawingArea()
        self.area.set_hexpand(True)
        self.area.set_vexpand(True)
        self.area.set_draw_func(self._draw)

        overlay = Gtk.Overlay()
        overlay.set_child(self.area)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        top.add_css_class("topbar")
        top.set_halign(Gtk.Align.FILL)
        top.set_valign(Gtk.Align.START)
        brand = Gtk.Label(label="LAYER CAM")
        brand.add_css_class("brand")
        self.status_label = Gtk.Label(label="Starting camera…")
        self.status_label.add_css_class("status")
        self.status_label.set_halign(Gtk.Align.END)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        top.append(brand)
        top.append(spacer)
        top.append(self.status_label)
        overlay.add_overlay(top)

        self.crop_hint = Gtk.Label(
            label="Drag crop  ·  corners resize  ·  scroll to zoom"
        )
        self.crop_hint.add_css_class("crophint")
        self.crop_hint.set_visible(False)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bar.add_css_class("bottombar")
        bar.set_halign(Gtk.Align.CENTER)
        self.crop_btn = self._button("Crop", self._toggle_crop)
        self.fill_btn = self._button("Fill 9:16", self._reset_crop)
        self.fill_btn.set_visible(False)
        self.rotate_btn = self._button(f"Rotate {self.rotation}°", self._rotate)
        self.photo_btn = self._button("Photo", self._take_photo)
        self.record_btn = self._button("Record", self._toggle_record, "record")
        self.close_btn = self._button("Close", self._close)
        self.photo_btn.set_sensitive(False)
        self.record_btn.set_sensitive(False)
        bar.append(self.crop_btn)
        bar.append(self.fill_btn)
        bar.append(self.rotate_btn)
        bar.append(self.photo_btn)
        bar.append(self.record_btn)
        bar.append(self.close_btn)

        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        bottom.set_halign(Gtk.Align.CENTER)
        bottom.set_valign(Gtk.Align.END)
        bottom.set_margin_bottom(22)
        bottom.append(self.crop_hint)
        bottom.append(bar)
        overlay.add_overlay(bottom)

        self.window.set_child(overlay)

        drag = Gtk.GestureDrag.new()
        drag.set_button(1)
        drag.connect("drag-begin", self._drag_begin)
        drag.connect("drag-update", self._drag_update)
        drag.connect("drag-end", self._drag_end)
        self.area.add_controller(drag)

        scroll = Gtk.EventControllerScroll.new(
            Gtk.EventControllerScrollFlags.VERTICAL
        )
        scroll.connect("scroll", self._scroll)
        self.area.add_controller(scroll)

        keys = Gtk.EventControllerKey.new()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.window.add_controller(keys)

    def _go_fullscreen(self) -> bool:
        if not self.args.windowed:
            self.window.fullscreen()
        return False

    # ------------------------------------------------------------------
    # camera/render loop
    # ------------------------------------------------------------------
    def _tick(self) -> bool:
        if self._closing:
            return False
        raw = self.capture.latest()
        if raw is None:
            if self.capture.error and not self._started:
                self._set_status(self.capture.error, error=True)
                self.area.queue_draw()
            return True

        self._raw = raw
        self.rotated = rotate_frame(raw, self.rotation)
        if self.crop is None:
            self.crop = default_crop(
                self.rotated.shape[1], self.rotated.shape[0], DISPLAY_RATIO
            )
        if not self._started:
            self._started = True
            width, height = self.capture.size
            self._set_status(f"Live · {width}×{height}")
            self.photo_btn.set_sensitive(True)
            self.record_btn.set_sensitive(True)

        if self.recording and self.recorder is not None:
            error = self.recorder.check()
            if error:
                self._stop_recording(error)
            else:
                self.recorder.write(
                    render_crop(self.rotated, self.crop, RECORD_SIZE)
                )
                elapsed = max(0, int(time.monotonic() - self._record_started))
                self._set_status(f"REC {elapsed // 60:02d}:{elapsed % 60:02d}")
        self.area.queue_draw()
        return True

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, width: int, height: int) -> None:
        cr.set_source_rgb(0, 0, 0)
        cr.paint()
        if self.rotated is None or self.crop is None:
            message = self.capture.error or "Starting camera…"
            self._draw_message(cr, width, height, message)
            return

        if self.editing:
            full = fit_rect(
                self.rotated.shape[1], self.rotated.shape[0], width, height
            )
            self._last_full_rect = full
            self._paint_bgr(cr, self.rotated, full)
            crop_px = map_rect(self.crop, full)
            self._draw_crop_overlay(cr, width, height, crop_px)
        else:
            sub = crop_frame(self.rotated, self.crop)
            full = fit_rect(sub.shape[1], sub.shape[0], width, height)
            self._last_full_rect = full
            self._paint_bgr(cr, sub, full)

    @staticmethod
    def _paint_bgr(cr: cairo.Context, bgr: np.ndarray, rect: CropRect) -> None:
        x = int(round(rect.x))
        y = int(round(rect.y))
        width = max(1, int(round(rect.w)))
        height = max(1, int(round(rect.h)))
        if bgr.shape[1] != width or bgr.shape[0] != height:
            bgr = cv2.resize(bgr, (width, height), interpolation=cv2.INTER_LINEAR)
        bgra = np.ascontiguousarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2BGRA))
        surface = cairo.ImageSurface.create_for_data(
            bgra, cairo.FORMAT_ARGB32, width, height, bgra.strides[0]
        )
        cr.save()
        cr.rectangle(x, y, width, height)
        cr.clip()
        cr.set_source_surface(surface, x, y)
        cr.paint()
        cr.restore()

    @staticmethod
    def _draw_message(cr: cairo.Context, width: int, height: int, message: str) -> None:
        cr.select_font_face(
            "Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL
        )
        size = max(16, min(30, int(width * 0.025)))
        cr.set_font_size(size)
        extent = cr.text_extents(message)
        cr.set_source_rgba(0.88, 0.9, 0.96, 0.9)
        cr.move_to(
            (width - extent.width) / 2.0,
            (height + extent.height) / 2.0,
        )
        cr.show_text(message)

    @staticmethod
    def _draw_crop_overlay(
        cr: cairo.Context,
        width: int,
        height: int,
        crop: CropRect,
    ) -> None:
        cr.save()
        cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
        cr.rectangle(0, 0, width, height)
        cr.rectangle(crop.x, crop.y, crop.w, crop.h)
        cr.set_source_rgba(0, 0, 0, 0.58)
        cr.fill()

        cr.set_source_rgba(1, 1, 1, 0.92)
        cr.set_line_width(2)
        cr.rectangle(crop.x, crop.y, crop.w, crop.h)
        cr.stroke()

        cr.set_source_rgba(1, 1, 1, 0.34)
        cr.set_line_width(1)
        for fraction in (1.0 / 3.0, 2.0 / 3.0):
            gx = crop.x + crop.w * fraction
            gy = crop.y + crop.h * fraction
            cr.move_to(gx, crop.y)
            cr.line_to(gx, crop.bottom)
            cr.stroke()
            cr.move_to(crop.x, gy)
            cr.line_to(crop.right, gy)
            cr.stroke()

        handle = max(12.0, min(22.0, min(width, height) * 0.018))
        for hx, hy in (
            (crop.x, crop.y),
            (crop.right, crop.y),
            (crop.x, crop.bottom),
            (crop.right, crop.bottom),
        ):
            cr.rectangle(hx - handle / 2, hy - handle / 2, handle, handle)
            cr.set_source_rgba(1, 1, 1, 0.96)
            cr.fill_preserve()
            cr.set_source_rgba(0, 0, 0, 0.8)
            cr.set_line_width(2)
            cr.stroke()
        cr.restore()

    # ------------------------------------------------------------------
    # crop interactions
    # ------------------------------------------------------------------
    def _toggle_crop(self) -> None:
        if self.rotated is None:
            return
        self.editing = not self.editing
        if self.editing:
            if self.crop is None:
                self.crop = default_crop(
                    self.rotated.shape[1], self.rotated.shape[0], DISPLAY_RATIO
                )
            self.crop_btn.set_label("Apply crop")
            self.crop_btn.add_css_class("active")
            self.fill_btn.set_visible(True)
            self.crop_hint.set_visible(True)
        else:
            self.crop_btn.set_label("Crop")
            self.crop_btn.remove_css_class("active")
            self.fill_btn.set_visible(False)
            self.crop_hint.set_visible(False)
        self.area.queue_draw()

    def _reset_crop(self) -> None:
        if self.rotated is not None:
            self.crop = default_crop(
                self.rotated.shape[1], self.rotated.shape[0], DISPLAY_RATIO
            )
            self.area.queue_draw()

    def _rotate(self) -> None:
        self.rotation = (self.rotation + 90) % 360
        self.rotate_btn.set_label(f"Rotate {self.rotation}°")
        self.crop = None
        self._last_full_rect = None
        if self._raw is not None:
            self.rotated = rotate_frame(self._raw, self.rotation)
            self.crop = default_crop(
                self.rotated.shape[1], self.rotated.shape[0], DISPLAY_RATIO
            )
        self.area.queue_draw()

    def _drag_begin(self, _gesture, start_x: float, start_y: float) -> None:
        if not self.editing or self.crop is None or self._last_full_rect is None:
            return
        mode = hit_test(
            map_rect(self.crop, self._last_full_rect),
            start_x,
            start_y,
            HANDLE_TOLERANCE,
        )
        if mode is None:
            return
        self._drag_mode = mode
        self._drag_crop = self.crop
        self._drag_rect = self._last_full_rect

    def _drag_update(self, _gesture, offset_x: float, offset_y: float) -> None:
        if (
            self._drag_mode is None
            or self._drag_crop is None
            or self._drag_rect is None
        ):
            return
        dx = offset_x / max(1.0, self._drag_rect.w)
        dy = offset_y / max(1.0, self._drag_rect.h)
        if self._drag_mode == "move":
            self.crop = move_crop(self._drag_crop, dx, dy)
        else:
            self.crop = resize_crop(self._drag_crop, self._drag_mode, dx, dy)
        self.area.queue_draw()

    def _drag_end(self, _gesture, _offset_x: float, _offset_y: float) -> None:
        self._drag_mode = None
        self._drag_crop = None
        self._drag_rect = None

    def _scroll(self, _controller, _dx: float, dy: float) -> bool:
        if not self.editing or self.crop is None:
            return False
        factor = 1.08 ** (1.0 if dy > 0 else -1.0)
        self.crop = zoom_crop(self.crop, factor)
        self.area.queue_draw()
        return True

    def _key(self, _controller, keyval: int, _keycode: int, _state) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self.editing:
                self._toggle_crop()
            else:
                self._close()
            return True
        if keyval in (Gdk.KEY_c, Gdk.KEY_C):
            self._toggle_crop()
            return True
        if keyval in (Gdk.KEY_r, Gdk.KEY_R):
            self._rotate()
            return True
        if keyval in (Gdk.KEY_p, Gdk.KEY_P):
            self._take_photo()
            return True
        if keyval == Gdk.KEY_space:
            self._toggle_record()
            return True
        return False

    # ------------------------------------------------------------------
    # recording/photo
    # ------------------------------------------------------------------
    def _toggle_record(self) -> None:
        if self.recording:
            self._stop_recording()
            return
        if self.rotated is None or self.crop is None:
            self._set_status("Camera not ready", error=True)
            return
        path = self._output_path("Videos", "mp4")
        with_audio = (not self.args.no_audio) and audio_source_available()
        self.recorder = Recorder(path, RECORD_SIZE, with_audio)
        if self.recorder.error:
            self._set_status(self.recorder.error, error=True)
            self.recorder = None
            return
        self.recording = True
        self._record_started = time.monotonic()
        self.record_btn.set_label("Stop")
        self.record_btn.add_css_class("recording")
        self._set_status("REC 00:00")
        print(
            f"Layer Cam recording: {path} audio={with_audio}",
            flush=True,
        )

    def _stop_recording(self, error: str = "") -> None:
        if not self.recording and self.recorder is None:
            return
        self.recording = False
        recorder = self.recorder
        self.recorder = None
        if recorder is not None:
            self._set_status("Saving recording…")
            encoder_error = recorder.stop()
            if not error:
                error = encoder_error
            if error:
                self._set_status(error, error=True)
                print(f"Layer Cam recording failed: {error}", flush=True)
            else:
                self._set_status(f"Saved {recorder.path.name}")
                print(f"Layer Cam recording saved: {recorder.path}", flush=True)
        elif error:
            self._set_status(error, error=True)
        self.record_btn.set_label("Record")
        self.record_btn.remove_css_class("recording")
        self.area.queue_draw()

    def _take_photo(self) -> None:
        if self.rotated is None or self.crop is None:
            self._set_status("Camera not ready", error=True)
            return
        path = self._output_path("Pictures", "jpg")
        frame = render_crop(self.rotated, self.crop, PHOTO_SIZE)
        if cv2.imwrite(str(path), frame):
            self._set_status(f"Saved {path.name}")
        else:
            self._set_status("Could not save photo", error=True)

    @staticmethod
    def _output_path(folder: str, extension: str) -> Path:
        directory = Path.home() / folder / APP_NAME
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        return directory / f"{APP_NAME}_{stamp}.{extension}"

    # ------------------------------------------------------------------
    # status/shutdown
    # ------------------------------------------------------------------
    def _set_status(self, text: str, error: bool = False) -> None:
        self.status_label.set_label(text)
        if error:
            self.status_label.add_css_class("error")
        else:
            self.status_label.remove_css_class("error")

    def _close(self) -> None:
        self.window.close()

    def _on_close(self, *_args) -> bool:
        if self._closing:
            return False
        self._closing = True
        if self.recording or self.recorder is not None:
            self._stop_recording()
        self.capture.stop()
        return False


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Layer Cam — crop-capable camera")
    parser.add_argument("--camera", type=int, default=1, help="V4L2 camera index")
    parser.add_argument(
        "--rotation",
        type=int,
        default=90,
        choices=(0, 90, 180, 270),
        help="initial rotation in degrees",
    )
    parser.add_argument(
        "--windowed", action="store_true", help="do not start full-screen"
    )
    parser.add_argument(
        "--no-audio", action="store_true", help="record video without the mic"
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    GLib.set_application_name(APP_NAME)
    app = Gtk.Application(application_id=APP_ID)
    holder: dict[str, LayerCamApp] = {}

    def activate(application: Gtk.Application) -> None:
        if "app" not in holder:
            holder["app"] = LayerCamApp(application, args)
        else:
            holder["app"].window.present()

    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
