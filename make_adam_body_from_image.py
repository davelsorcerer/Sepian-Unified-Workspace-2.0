#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_adam_body_from_image.py - rebuild AdamBody from one source picture.

The classic AdamBody set (make_adam_body.py) is drawn by a vector renderer,
so eye, mouth and head overlays line up with the drawn face. A generated
portrait picture has its own face and background, so those overlays cannot
be reused. This builder takes one full-frame source picture and rebuilds
the set from it on the same 1536x2304 board:

    base.png / base1.png / base2.png   resting bodies (scaled to fill)
    base_idle.png base1_idle.png       gentle breathing twins
    base2_idle.png
    breathing.png                      resting plate
    happy.png sad.png angry.png        full resting frames of the same
    surprised.png stressed.png         picture with a mood tone grade
    shrug.png
    teleport.png teleportA.png         resting plate with a portal flash
    eyes_closed.png wink.png           eyelid overlays on the new face
    eyes_left.png eyes_right.png       gaze overlays (iris shift in the eyes)
    mouth-*.png                        eight viseme mouth overlays
    mouth-*-<mood>.png                 the same mouths graded for a mood

The eyes are bright green: `recolor_eyes` repaints the irises at `EYE_IRIS`
before any frame is built, so the base, the moods, the overlays and the
combo folders all share the same green eyes.

The closed-eye overlay erases the eye openings with OpenCV inpainting and
draws a closed lid and lash line. The gaze overlays shift the eyes inside
those openings with a soft horizontal warp. A mouth overlay warps the
picture's own mouth
(scale and squeeze around its centre, darkened to a cavity for round
shapes), so the lips keep the photo's texture and light. Old overlay frames
drawn for the previous character are removed.

It also rebuilds every combo folder in sepianfacemood/ from the same
picture, so the mood tools (happy, sad, wave, bow, walk, turn and so on)
show the new avatar instead of the old drawn character. Frame names,
board sizes and combo.json rules stay as they are; each frame is the
picture with a small sway and breathing move so the combos still move.

Usage (needs Pillow, numpy and opencv-python):

    venv/bin/python make_adam_body_from_image.py
    venv/bin/python make_adam_body_from_image.py --target overlays
    venv/bin/python make_adam_body_from_image.py --target moods
    venv/bin/python make_adam_body_from_image.py --source path/to/pic.jpg
    venv/bin/python make_adam_body_from_image.py --out /tmp/AdamBody
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
from collections import Counter

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))
W, H = 1536, 2304
DEFAULT_SOURCE = os.path.join(
    HERE, "generated_images",
    "20261223_adam_young_friendly.jpg")

# Background removal: the source picture has its own room behind the figure,
# which would cover the room Adam stands in on the web stage. An ISNet
# segmentation model (one ONNX file, run with onnxruntime) gives an alpha
# mask, so every body frame keeps the figure only and the real room shows
# through behind him.
SEG_MODEL = os.path.join(os.path.expanduser("~"), ".cache", "sepian",
                         "isnet-general-use.onnx")
SEG_URL = ("https://github.com/danielgatis/rembg/releases/download/"
           "v0.0.0/isnet-general-use.onnx")
_CUTOUT_CACHE = {}

# Mood frames: the portrait photo has one face, so each mood is a real
# expression made by a smooth warp of that face (mouth shape, brows and
# eyelids), with only a light colour grade on top.
MOODS = {
    "happy": dict(brightness=1.03, color=1.06, contrast=1.01,
                  tint=(255, 220, 160), tint_amount=0.03),
    "sad": dict(brightness=0.95, color=0.85, contrast=0.99,
                tint=(130, 155, 200), tint_amount=0.07),
    "angry": dict(brightness=0.97, color=1.08, contrast=1.05,
                  tint=(200, 85, 60), tint_amount=0.07),
    "surprised": dict(brightness=1.05, color=1.04, contrast=1.02),
    "stressed": dict(brightness=0.96, color=0.86, contrast=1.01,
                     tint=(145, 155, 175), tint_amount=0.06),
    "shrug": dict(brightness=1.0, color=1.0, contrast=1.0),
    "excited": dict(brightness=1.04, color=1.08, contrast=1.02,
                    tint=(255, 214, 150), tint_amount=0.04),
    "uncertain": dict(brightness=0.97, color=0.90, contrast=1.01,
                      tint=(150, 160, 180), tint_amount=0.05),
    "sarcastic": dict(brightness=1.0, color=1.02, contrast=1.01),
    "singing": dict(brightness=1.03, color=1.06, contrast=1.01,
                    tint=(255, 220, 160), tint_amount=0.03),
    "wink": dict(brightness=1.03, color=1.06, contrast=1.01,
                 tint=(255, 220, 160), tint_amount=0.03),
}

# Overlay frames of the previous drawn character. They sit at its old face
# and head coordinates, so they are removed when the set is rebuilt.
STALE_PATTERNS = ("eyes_", "mouth-", "turn_", "kit_")
STALE_NAMES = ()

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")

# Face landmarks on the 512x768 source picture (source pixels): the eye
# openings, the mouth centre and the brow line that the warps move.
EYES = (
    {"key": "left", "cx": 230.3, "cy": 118.8, "rx": 10.5, "ry": 2.6},
    {"key": "right", "cx": 257.2, "cy": 115.5, "rx": 10.8, "ry": 2.5},
)
# Bright green irises: ellipses (cx, cy, rx, ry) in source pixels, one per
# eye, painted over the photo's irises by recolor_eyes(). The target colour
# follows the photo's own light, so the pupil stays dark and the catchlight
# stays white while the iris glows green.
EYE_IRIS = (
    (230.0, 118.4, 4.9, 2.5),
    (256.8, 115.9, 5.0, 2.5),
)
EYE_COLOR_DARK = np.array([0.0, 0.30, 0.05], dtype=np.float32)
EYE_COLOR_BRIGHT = np.array([0.30, 1.0, 0.42], dtype=np.float32)
EYE_COLOR_WHITE = np.array([0.96, 1.0, 0.96], dtype=np.float32)
GAZE_SHIFT = 2.4          # source pixels the iris moves left or right
GAZE_WARP_RX, GAZE_WARP_RY = 10.0, 4.4


def _smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def recolor_eyes(rgb, eyes, strength=1.0):
    """Repaint bright green irises on a uint8 RGB picture.

    `eyes` holds (cx, cy, rx, ry) ellipses in the picture's own pixels.
    """
    arr = np.asarray(rgb, dtype=np.float32) / 255.0
    h, w = arr.shape[:2]
    lum = 0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]
    out = arr.copy()
    t = np.clip(lum / 0.40, 0.0, 1.0) ** 0.55
    target = (EYE_COLOR_DARK * (1.0 - t[..., None])
              + EYE_COLOR_BRIGHT * t[..., None])
    hi = np.clip((lum - 0.45) / 0.35, 0.0, 1.0)[..., None]
    target = target * (1.0 - hi) + EYE_COLOR_WHITE * hi
    for cx, cy, rx, ry in eyes:
        x0 = max(0, int(cx - rx - 2))
        x1 = min(w, int(cx + rx + 3))
        y0 = max(0, int(cy - ry - 2))
        y1 = min(h, int(cy + ry + 3))
        yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
        r2 = ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2
        m = _smoothstep((1.0 - r2) / 0.30) * strength
        patch = out[y0:y1, x0:x1]
        patch[:] = (patch * (1.0 - m[..., None])
                    + target[y0:y1, x0:x1] * m[..., None])
    return np.clip(out * 255.0, 0, 255).astype(np.uint8)


def eye_colored_source(source_path):
    """The source picture as RGB, with bright green irises painted on."""
    with Image.open(source_path) as img:
        rgb = ImageOps.exif_transpose(img).convert("RGB")
    arr = recolor_eyes(np.asarray(rgb), EYE_IRIS)
    return Image.fromarray(arr, "RGB")

# Warp control points in source pixels: (cx, cy, dx, dy, rx, ry) moves
# pixels near (cx, cy) by (dx, dy), fading out over (rx, ry). Every mood
# has its own mouth, brow and eye-lid moves, so each reads as a real
# expression instead of a tint.
EXPRESSIONS = {
    "happy": {
        "mouth": [(232.5, 140.5, 0.6, -3.0, 4.0, 3.0),
                  (267.0, 138.5, -0.6, -3.0, 4.0, 3.0),
                  (250.0, 148.5, 0.0, 1.0, 6.0, 2.2)],
        "face": [(227.0, 132.0, 0.0, -1.4, 5.0, 4.0),
                 (273.0, 129.0, 0.0, -1.4, 5.0, 4.0),
                 (228.0, 120.5, 0.0, -1.5, 5.0, 1.7),
                 (256.6, 117.5, 0.0, -1.5, 5.0, 1.7),
                 (228.0, 114.5, 0.0, 0.9, 5.0, 1.7),
                 (256.6, 111.5, 0.0, 0.9, 5.0, 1.7)],
    },
    "sad": {
        "mouth": [(232.5, 140.5, 1.4, 3.4, 4.0, 3.2),
                  (267.0, 139.0, -1.4, 3.4, 4.0, 3.2),
                  (250.0, 148.0, 0.0, -2.4, 6.0, 2.5),
                  (250.0, 137.5, 0.0, 0.8, 6.0, 2.2)],
        "face": [(238.5, 112.0, 0.3, -2.8, 5.0, 2.4),
                 (246.5, 109.0, -0.3, -2.8, 5.0, 2.4),
                 (214.0, 113.0, 0.0, 1.2, 4.0, 2.2),
                 (272.0, 109.5, 0.0, 1.2, 4.0, 2.2),
                 (228.0, 114.5, 0.0, 1.7, 5.0, 1.7),
                 (256.6, 111.5, 0.0, 1.7, 5.0, 1.7)],
    },
    "angry": {
        "mouth": [(232.5, 140.5, 1.0, 2.8, 4.0, 3.0),
                  (267.0, 139.0, -1.0, 2.8, 4.0, 3.0),
                  (250.0, 148.0, 0.0, -2.6, 6.0, 2.5),
                  (250.0, 137.5, 0.0, 1.0, 6.0, 2.2)],
        "face": [(238.5, 112.5, 0.8, 3.0, 5.0, 2.4),
                 (246.5, 108.5, -0.8, 3.0, 5.0, 2.4),
                 (214.0, 112.5, 0.0, -1.0, 4.0, 2.2),
                 (272.0, 108.5, 0.0, -1.0, 4.0, 2.2),
                 (228.0, 114.8, 0.0, 2.0, 5.5, 1.7),
                 (256.6, 111.8, 0.0, 2.0, 5.5, 1.7)],
    },
    "surprised": {
        "mouth": [(232.5, 140.5, 3.4, 0.5, 4.0, 3.0),
                  (267.0, 138.5, -3.4, 0.5, 4.0, 3.0),
                  (250.0, 148.5, 0.0, 3.0, 6.0, 2.2),
                  (250.0, 137.5, 0.0, -1.0, 6.0, 2.0)],
        "face": [(226.0, 109.0, 0.0, -3.4, 8.0, 3.0),
                 (258.0, 105.0, 0.0, -3.4, 8.0, 3.0),
                 (228.0, 114.5, 0.0, -1.8, 5.0, 1.7),
                 (256.6, 111.5, 0.0, -1.8, 5.0, 1.7),
                 (228.0, 120.5, 0.0, 1.2, 5.0, 1.7),
                 (256.6, 117.5, 0.0, 1.2, 5.0, 1.7)],
        "cavity": [(250.0, 143.8, 6.8, 3.6, 0.65)],
    },
    "stressed": {
        "mouth": [(232.5, 140.5, -1.8, 0.8, 4.0, 3.0),
                  (267.0, 138.5, 1.8, 0.8, 4.0, 3.0),
                  (250.0, 137.5, 0.0, -1.0, 6.0, 2.0),
                  (250.0, 148.0, 0.0, 1.0, 6.0, 2.2)],
        "face": [(226.0, 109.0, 0.0, -2.4, 8.0, 3.0),
                 (258.0, 105.0, 0.0, -2.4, 8.0, 3.0),
                 (238.0, 112.0, 0.3, -3.2, 5.0, 2.4),
                 (246.0, 108.5, -0.3, -3.2, 5.0, 2.4),
                 (228.0, 114.5, 0.0, -1.0, 5.0, 1.7),
                 (256.6, 111.5, 0.0, -1.0, 5.0, 1.7)],
    },
    "shrug": {
        "mouth": [(232.5, 140.5, 1.2, 1.8, 4.0, 3.0),
                  (267.0, 139.0, -1.2, 1.8, 4.0, 3.0),
                  (250.0, 148.0, 0.0, -1.4, 6.0, 2.5),
                  (250.0, 137.5, 0.0, 0.6, 6.0, 2.2)],
        "face": [(226.0, 109.0, 0.0, -2.2, 8.0, 3.0),
                 (258.0, 105.0, 0.0, -2.2, 8.0, 3.0)],
    },
    "excited": {
        "mouth": [(232.5, 140.5, 0.8, -3.4, 4.0, 3.0),
                  (267.0, 138.5, -0.8, -3.4, 4.0, 3.0),
                  (250.0, 148.5, 0.0, 2.4, 6.0, 2.2),
                  (250.0, 137.5, 0.0, -0.8, 6.0, 2.0)],
        "face": [(227.0, 132.0, 0.0, -1.6, 5.0, 4.0),
                 (273.0, 129.0, 0.0, -1.6, 5.0, 4.0),
                 (226.0, 109.0, 0.0, -2.0, 8.0, 3.0),
                 (258.0, 105.0, 0.0, -2.0, 8.0, 3.0),
                 (228.0, 114.5, 0.0, -1.0, 5.0, 1.7),
                 (256.6, 111.5, 0.0, -1.0, 5.0, 1.7)],
        "cavity": [(250.0, 144.0, 6.4, 3.2, 0.55)],
    },
    "uncertain": {
        "mouth": [(232.5, 140.5, 1.2, 2.2, 4.0, 3.2),
                  (267.0, 139.0, -0.8, -1.2, 4.0, 3.0),
                  (250.0, 148.0, 0.0, -2.0, 6.0, 2.5)],
        "face": [(258.0, 105.0, 0.0, -3.2, 8.0, 3.0),
                 (226.0, 109.5, 0.0, 1.0, 8.0, 3.0)],
    },
    "sarcastic": {
        "mouth": [(232.5, 140.5, 1.0, 1.8, 4.0, 3.0),
                  (267.0, 139.0, -0.6, -3.0, 4.0, 3.0)],
        "face": [(258.0, 105.0, 0.0, -3.6, 8.0, 3.0),
                 (226.0, 109.5, 0.0, 1.2, 8.0, 3.0),
                 (256.6, 111.8, 0.0, 1.8, 5.0, 1.7)],
    },
    "singing": {
        "mouth": [(232.5, 140.5, 2.8, 0.0, 4.0, 3.0),
                  (267.0, 138.5, -2.8, 0.0, 4.0, 3.0),
                  (250.0, 148.5, 0.0, 3.6, 6.0, 2.4),
                  (250.0, 137.5, 0.0, -1.0, 6.0, 2.0)],
        "face": [(226.0, 109.0, 0.0, -1.4, 8.0, 3.0),
                 (258.0, 105.0, 0.0, -1.4, 8.0, 3.0),
                 (228.0, 115.2, 0.0, 3.8, 5.2, 1.9),
                 (256.6, 112.2, 0.0, 3.8, 5.2, 1.9),
                 (228.0, 120.5, 0.0, -0.9, 5.0, 1.7),
                 (256.6, 117.5, 0.0, -0.9, 5.0, 1.7)],
        "cavity": [(250.0, 144.2, 6.6, 4.4, 0.78)],
    },
    "wink": {
        "mouth": [(267.0, 139.0, -0.4, -1.8, 4.0, 3.0)],
        "face": [(228.0, 115.2, 0.0, 3.8, 5.2, 1.9),
                 (228.0, 120.5, 0.0, -0.9, 5.0, 1.7)],
    },
}

# Mouth shapes (visemes) as absolute warps of the neutral mouth:
# shape -> (ops, cavity ellipses).
SHAPES = {
    "closed": ([(250.0, 148.0, 0.0, -3.0, 6.0, 2.6),
                (232.5, 140.5, 1.8, 1.4, 4.0, 3.0),
                (267.0, 139.0, -1.8, 1.4, 4.0, 3.0),
                (250.0, 137.5, 0.0, 0.8, 6.0, 2.2)], []),
    "open": ([(250.0, 148.0, 0.0, 3.4, 6.0, 2.4),
              (250.0, 137.5, 0.0, -0.8, 6.0, 2.0),
              (232.5, 140.5, 1.2, 0.6, 4.0, 3.0),
              (267.0, 139.0, -1.2, 0.6, 4.0, 3.0)], []),
    "round": ([(232.5, 140.5, 4.4, 0.4, 4.0, 3.0),
               (267.0, 139.0, -4.4, 0.4, 4.0, 3.0),
               (250.0, 137.5, 0.0, 0.8, 6.0, 2.0),
               (250.0, 148.0, 0.0, 1.2, 6.0, 2.4)],
              [(250.0, 143.5, 5.8, 5.0, 0.85)]),
    "funnel": ([(232.5, 140.5, 5.4, 0.6, 4.0, 3.0),
                (267.0, 139.0, -5.4, 0.6, 4.0, 3.0),
                (250.0, 137.5, 0.0, 1.2, 6.0, 2.0),
                (250.0, 148.0, 0.0, 0.8, 6.0, 2.4)],
               [(250.0, 143.5, 4.6, 4.4, 0.92)]),
    "wide": ([(232.5, 140.5, -2.4, -0.6, 4.0, 3.0),
              (267.0, 139.0, 2.4, -0.6, 4.0, 3.0),
              (250.0, 137.5, 0.0, -0.4, 6.0, 2.0),
              (250.0, 148.0, 0.0, 0.6, 6.0, 2.4)], []),
    "fv": ([(250.0, 148.0, 0.0, -2.6, 6.0, 2.4),
            (250.0, 137.5, 0.0, 0.9, 6.0, 2.0),
            (232.5, 140.5, 1.2, 0.8, 4.0, 3.0),
            (267.0, 139.0, -1.2, 0.8, 4.0, 3.0)], []),
    "kg": ([(250.0, 148.0, 0.0, -1.8, 6.0, 2.4),
            (250.0, 137.5, 0.0, 0.5, 6.0, 2.0),
            (232.5, 140.5, 1.0, 0.8, 4.0, 3.0),
            (267.0, 139.0, -1.0, 0.8, 4.0, 3.0)],
           [(250.0, 143.5, 5.2, 2.4, 0.45)]),
    "l": ([(250.0, 148.0, 0.0, 1.8, 6.0, 2.4),
           (250.0, 137.5, 0.0, 0.4, 6.0, 2.0),
           (232.5, 140.5, 0.8, 0.8, 4.0, 3.0),
           (267.0, 139.0, -0.8, 0.8, 4.0, 3.0)], []),
}
MOUTH_CENTER = (250.0, 143.5)
MOUTH_MASK = (20.5, 12.0)
FACE_BOX = (195, 85, 305, 185)
CAVITY = (62, 30, 26)

# Both eyes closed, used for the blink overlay.
EYE_CLOSE_OPS = (
    (230.0, 116.8, 0.0, 3.8, 5.2, 1.9),
    (230.0, 122.1, 0.0, -0.9, 5.0, 1.7),
    (256.7, 114.3, 0.0, 3.8, 5.2, 1.9),
    (256.7, 119.6, 0.0, -0.9, 5.0, 1.7),
)

MOUTH_SHAPES = tuple(SHAPES)
MOOD_FILES = ("happy", "sad", "angry", "surprised", "stressed", "shrug",
              "excited", "uncertain", "sarcastic", "singing", "wink")

# Combo folders that match a mood use that mood's light grade; the rest
# keep the plain picture.
MOOD_ALIASES = {
    "excited": "happy",
    "laugh": "happy",
    "singing": "happy",
    "slap": "angry",
    "hellsoul": "angry",
    "shocked": "surprised",
    "uncertain": "stressed",
}


def _resize_rgba(image, size):
    """Resize RGBA art without a dark fringe around the cut-out edge."""
    if image.mode != "RGBA":
        return image.resize(size, Image.LANCZOS)
    arr = np.asarray(image, dtype=np.float32)
    alpha = arr[..., 3:4] / 255.0
    prem = np.concatenate([arr[..., :3] * alpha, arr[..., 3:4]], axis=2)
    scaled = Image.fromarray(np.clip(prem, 0, 255).astype(np.uint8),
                             "RGBA").resize(size, Image.LANCZOS)
    out = np.asarray(scaled, dtype=np.float32)
    a = out[..., 3:4] / 255.0
    rgb = np.where(a > 0, out[..., :3] / np.maximum(a, 1e-6), 0.0)
    return Image.fromarray(
        np.clip(np.concatenate([rgb, out[..., 3:4]], axis=2), 0, 255
                ).astype(np.uint8), "RGBA")


def _segment_source(image):
    """Alpha mask of the person in the source picture (ISNet model)."""
    if not os.path.isfile(SEG_MODEL):
        raise SystemExit(
            "Background removal model is missing: " + SEG_MODEL +
            "\nDownload it once with:\n  curl -L -o " + SEG_MODEL +
            " " + SEG_URL)
    import onnxruntime as ort
    session = ort.InferenceSession(SEG_MODEL,
                                   providers=["CPUExecutionProvider"])
    width, height = image.size
    small = image.convert("RGB").resize((1024, 1024), Image.LANCZOS)
    data = np.asarray(small, dtype=np.float32) / 255.0
    data = (data - 0.5).transpose(2, 0, 1)[None]
    name = session.get_inputs()[0].name
    result = session.run(None, {name: data})[0][0][0]
    span = float(result.max() - result.min()) or 1.0
    result = (result - result.min()) / span
    mask = Image.fromarray((result * 255).astype(np.uint8))
    return mask.resize((width, height), Image.LANCZOS)


def cutout_source(source_path):
    """The source picture with its own background removed (RGBA)."""
    key = (os.path.abspath(source_path), os.path.getmtime(source_path))
    if key in _CUTOUT_CACHE:
        return _CUTOUT_CACHE[key].copy()
    rgb = eye_colored_source(source_path)
    rgba = rgb.convert("RGBA")
    rgba.putalpha(_segment_source(rgb))
    _CUTOUT_CACHE[key] = rgba
    return rgba.copy()


def cover_fill(image, width=W, height=H, margin=0.0,
               shift=(0.0, 0.0)):
    """Scale and crop a picture so it fills the whole board.

    `margin` scales the picture slightly larger than the board and `shift`
    moves the crop inside that margin (pixels), so a moving frame never
    shows an empty edge. RGBA art keeps its transparent background.
    """
    image = ImageOps.exif_transpose(image)
    if image.mode != "RGBA":
        image = image.convert("RGBA")
    src_w, src_h = image.size
    big_w = round(width * (1.0 + margin))
    big_h = round(height * (1.0 + margin))
    scale = max(big_w / src_w, big_h / src_h)
    new_w = max(big_w, round(src_w * scale))
    new_h = max(big_h, round(src_h * scale))
    resized = _resize_rgba(image, (new_w, new_h))
    left = (new_w - width) // 2 + round(shift[0])
    top = (new_h - height) // 2 + round(shift[1])
    left = max(0, min(new_w - width, left))
    top = max(0, min(new_h - height, top))
    return resized.crop((left, top, left + width, top + height))


BREATH_ANCHOR_Y = 345.0   # board y of the eyes: keep the head still


def breath_twin(image, zoom=1.004):
    """The resting plate scaled slightly, anchored at the head/eye line.

    Scaling from the bottom used to lift the face about 8 board pixels,
    so the fixed blink and mouth overlays missed the eyes while this twin
    faded over the base. Anchoring at the eye line keeps the face still
    and lets only the chest and legs breathe.
    """
    width, height = image.size
    new_w, new_h = round(width * zoom), round(height * zoom)
    scaled = _resize_rgba(image, (new_w, new_h))
    left = (new_w - width) // 2
    top = max(0, round(BREATH_ANCHOR_Y * (zoom - 1.0)))
    top = min(top, new_h - height)
    return scaled.crop((left, top, left + width, top + height))


def grade(image, brightness=1.0, color=1.0, contrast=1.0,
          tint=None, tint_amount=0.0):
    alpha = image.getchannel("A") if image.mode == "RGBA" else None
    out = image.convert("RGB")
    if brightness != 1.0:
        out = ImageEnhance.Brightness(out).enhance(brightness)
    if contrast != 1.0:
        out = ImageEnhance.Contrast(out).enhance(contrast)
    if color != 1.0:
        out = ImageEnhance.Color(out).enhance(color)
    if tint and tint_amount:
        flat = Image.new("RGB", out.size, tuple(tint[:3]))
        out = Image.blend(out, flat, float(tint_amount))
    if alpha is not None:
        out = out.convert("RGBA")
        out.putalpha(alpha)
    return out


def save(image, path, compress_level=6):
    frame = image.convert("RGBA")
    tmp = path + ".tmp"
    # A full-board photo takes far longer to encode at optimize=True than
    # the old flat drawn art; a low compress level keeps the rebuild quick.
    frame.save(tmp, "PNG", compress_level=compress_level)
    os.replace(tmp, path)
    return path


def remove_stale(out_dir):
    removed = []
    for name in sorted(os.listdir(out_dir)):
        if not name.lower().endswith(".png"):
            continue
        if name in STALE_NAMES or name.startswith(STALE_PATTERNS):
            os.remove(os.path.join(out_dir, name))
            removed.append(name)
    return removed


def build(source_path, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    base = cover_fill(cutout_source(source_path))

    written = []

    def emit(name, image):
        written.append(save(image, os.path.join(out_dir, name)))

    # Resting bodies and breathing twins.
    emit("base.png", base)
    emit("base1.png", base)
    emit("base2.png", base)
    twin = breath_twin(base)
    emit("base_idle.png", twin)
    emit("base1_idle.png", twin)
    emit("base2_idle.png", twin)
    emit("breathing.png", base)

    # Mood frames: the same picture with a real expression warped into
    # its face (mouth, brows, eyelids) and a light grade on top.
    with Image.open(source_path) as src_im:
        src_w, src_h = ImageOps.exif_transpose(src_im).size
    scale = max(W / src_w, H / src_h)
    base_rgb = np.asarray(base.convert("RGB"), dtype=np.uint8)
    alpha = base.getchannel("A")
    for name in MOOD_FILES:
        warped = _expression_rgb(base_rgb, name, scale)
        warped = _grade_rgb(warped, MOODS.get(name))
        frame = Image.fromarray(warped, "RGB").convert("RGBA")
        frame.putalpha(alpha)
        emit(f"{name}.png", frame)

    # Room-change frames: the resting plate with a soft warm flash.
    flash = grade(base, brightness=1.12, color=1.04, contrast=1.01,
                  tint=(255, 236, 200), tint_amount=0.10)
    emit("teleport.png", flash)
    emit("teleportA.png", flash)

    removed = remove_stale(out_dir)
    return written, removed


def _natural_key(name):
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", name)]


def _board_size(folder, names):
    """The board a combo folder already uses; named base wins."""
    combo_path = os.path.join(folder, "combo.json")
    combo = {}
    if os.path.isfile(combo_path):
        try:
            with open(combo_path, "r", encoding="utf-8") as handle:
                combo = json.load(handle)
        except (OSError, ValueError):
            combo = {}
    base_name = str((combo or {}).get("base") or "").strip()
    if base_name and base_name in names:
        try:
            with Image.open(os.path.join(folder, base_name)) as im:
                return im.size
        except OSError:
            pass
    counts = Counter()
    for name in names:
        try:
            with Image.open(os.path.join(folder, name)) as im:
                counts[im.size] += 1
        except OSError:
            continue
    if not counts:
        return W, H
    return max(counts, key=lambda size: (counts[size], size[0] * size[1]))


def _variant_frame(source, width, height, phase, grade_options):
    """One combo frame: the picture with a gentle sway and breath."""
    margin = 0.030
    dx = math.sin(phase) * width * 0.008
    dy = math.sin(phase * 2.0) * height * 0.004
    image = cover_fill(source, width, height, margin=margin, shift=(dx, dy))
    return grade(image, **grade_options) if grade_options else image


def build_moods(source_path, moods_dir):
    """Rewrite every image directly inside each combo folder."""
    source = cutout_source(source_path)
    written = []
    for entry in sorted(os.listdir(moods_dir)):
        folder = os.path.join(moods_dir, entry)
        if not os.path.isdir(folder) or entry.startswith("."):
            continue
        names = sorted(
            (name for name in os.listdir(folder)
             if os.path.splitext(name)[1].lower() in IMAGE_EXTS
             and os.path.isfile(os.path.join(folder, name))),
            key=_natural_key)
        if not names:
            continue
        width, height = _board_size(folder, names)
        mood = entry.lower()
        grade_options = MOODS.get(MOOD_ALIASES.get(mood, mood))
        count = len(names)
        for index, name in enumerate(names):
            phase = 0.0 if count <= 1 else 2.0 * math.pi * index / count
            frame = _variant_frame(source, width, height, phase,
                                   grade_options)
            written.append(save(frame, os.path.join(folder, name),
                                compress_level=3))
    written.extend(build_gestures(source_path, moods_dir))
    return written


# ---- wave and bow gestures -----------------------------------------

# Board coordinates (1536x2304) on the cover-filled source picture.
# The right arm (viewer right) is cut out with this polygon as a seed,
# then GrabCut tightens the edge around the armor. Rotating the cutout
# around the shoulder raises the arm to wave; the old arm area is
# inpainted so no second arm shows behind it.
WAVE_ARM_POLY = (
    (880, 500), (900, 470), (1040, 480), (1140, 540), (1180, 620),
    (1150, 700), (1130, 760), (1120, 800), (1140, 850), (1165, 900),
    (1170, 1000), (1155, 1100), (1140, 1200), (1125, 1250), (1125, 1300),
    (1100, 1350), (1090, 1420), (1005, 1420), (1008, 1350), (1020, 1300),
    (990, 1250), (1005, 1200), (1010, 1150), (1005, 1100), (1000, 1050),
    (990, 1000), (1005, 950), (1000, 900), (985, 850), (975, 800),
    (930, 760), (890, 700), (875, 620), (875, 540),
)
WAVE_PIVOT = (985, 650)       # shoulder joint of the right arm
WAVE_ELBOW = (1080, 865)      # elbow joint of the right arm
WAVE_UPPER_ANGLE = 55.0       # upper arm lifts out from the body
WAVE_ELBOW_ANGLES = {
    "2-wave-a.png": 30.0,
    "3-wave-mid.png": 72.0,
    "4-wave-b.png": 38.0,
    "5-wave-mid2.png": 76.0,
}

# Left arm (viewer left) seed polygon for the pointing-left pose.
POINT_LEFT_ARM_POLY = (
    (560, 545), (635, 555), (635, 760), (620, 860), (598, 890),
    (585, 950), (568, 990), (552, 1030), (562, 1070), (555, 1100),
    (545, 1150), (510, 1200), (500, 1250), (485, 1300), (475, 1420),
    (330, 1420), (330, 640), (480, 580),
)
POINT_RIGHT_PIVOT = (985, 650)
POINT_LEFT_PIVOT = (545, 660)
# The arm hangs about 85° below level, so these turns leave it ~11° under
# level instead of sticking straight out.
POINT_RIGHT_ANGLE = 74.0
POINT_LEFT_ANGLE = -74.0
# Pointing at the viewer: the upper arm turns in a little, the forearm
# folds across the chest and shortens toward the viewer.
CENTER_PIVOT = (995, 705)
CENTER_UPPER_ANGLE = -8.0
CENTER_ELBOW_ANGLE = -100.0
CENTER_FOREARM_SCALE = 0.62

# Upper-body outline above the waist for the bow. The cutout is squeezed
# vertically toward the waist and drawn over an inpainted background, so
# he lowers from the waist while the room behind him stays in place.
BOW_BODY_POLY = (
    (600, 190), (740, 160), (830, 200), (845, 340), (820, 450),
    (830, 500), (930, 505), (1080, 520), (1160, 570), (1165, 700),
    (1135, 780), (1140, 900), (1150, 1000), (1130, 1090), (1105, 1200),
    (1080, 1330), (1060, 1400), (450, 1400), (360, 1340), (350, 1250),
    (395, 1130), (390, 1000), (380, 900), (400, 760), (395, 640),
    (430, 540), (530, 505), (610, 470),
)
BOW_SQUEEZE = 0.72
BOW_WIDEN = 1.04
BOW_WAIST_Y = 1330
BOW_CENTRE_X = 760


def _png_mask(poly):
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).polygon(poly, fill=255)
    return np.asarray(mask)


def _arm_mask(board, cv2, poly, roi_box):
    """Soft mask of one arm: its seed polygon, limited to the figure later.

    The polygon follows the arm's outline (the cut-out figure supplies the
    exact edge), so the whole glove and finger tips come with the arm and no
    sliver stays behind when it turns.
    """
    seed = Image.fromarray(_png_mask(poly)).filter(
        ImageFilter.GaussianBlur(3))
    soft = np.asarray(seed).astype(np.float32) / 255.0
    arm = (soft > 0.5).astype(np.uint8) * 255
    return arm, soft


# ---- gesture helpers on the cut-out board (RGBA) -------------------

def _ramp(value, start, stop):
    t = np.clip((value - start) / (stop - start), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _mat3(cv2, angle, center, scale=1.0):
    matrix = cv2.getRotationMatrix2D(center, angle, scale)
    return np.vstack([matrix, [0.0, 0.0, 1.0]])


def _soft_erase(board_arr, cv2, soft):
    """The body plate with the picked arm cut out (transparent hole)."""
    arm = (soft > 0.4).astype(np.uint8) * 255
    arm = cv2.dilate(arm, np.ones((13, 13), np.uint8))
    soft_erase = np.asarray(Image.fromarray(arm).filter(
        ImageFilter.GaussianBlur(3))).astype(np.float32) / 255.0
    plate = board_arr.astype(np.float32).copy()
    plate[..., 3] *= (1.0 - np.clip(soft_erase, 0.0, 1.0))
    return plate


def _over_warped(plate, src_arr, matrix, weight, cv2):
    """Draw the warped board (limited to `weight`) over an RGBA plate."""
    warped = cv2.warpAffine(src_arr, matrix, (W, H),
                            flags=cv2.INTER_CUBIC,
                            borderMode=cv2.BORDER_CONSTANT,
                            borderValue=0).astype(np.float32)
    wt = cv2.warpAffine(weight, matrix, (W, H), flags=cv2.INTER_LINEAR,
                        borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    lw = wt[..., None] * (warped[..., 3:4] / 255.0)
    pa = plate[..., 3:4] / 255.0
    out_a = lw + pa * (1.0 - lw)
    out_rgb = ((warped[..., :3] * lw + plate[..., :3] * pa * (1.0 - lw))
               / np.maximum(out_a, 1e-6))
    return np.clip(np.concatenate([out_rgb, out_a * 255.0], axis=2),
                   0, 255).astype(np.float32)


def _arm_weight(board_arr, soft):
    """Limit an arm mask to the cut-out figure (never the room)."""
    return soft * (board_arr[..., 3].astype(np.float32) / 255.0)


def _wave_frames(board_arr, board_rgb, cv2):
    """Standing body plus two-part arm frames: upper arm lifts, forearm waves.

    The arm is cut at the elbow into an upper part that turns around the
    shoulder and a forearm/hand part that turns around the elbow. Only
    those parts move; the room behind, legs and torso stay still.
    """
    arm, soft = _arm_mask(board_rgb, cv2, WAVE_ARM_POLY,
                          (780, 440, 1300, 1420))
    soft = _arm_weight(board_arr, soft)
    plate = _soft_erase(board_arr, cv2, soft)
    yy = np.mgrid[0:H, 0:W][0].astype(np.float32)
    upper_w = soft * (1.0 - _ramp(yy, 845.0, 905.0))
    fore_w = soft * _ramp(yy, 820.0, 880.0)

    shoulder = _mat3(cv2, WAVE_UPPER_ANGLE, WAVE_PIVOT)
    # The named base under the wave frames is the body with the arm already
    # removed. The browser paints it under the overlay frames, so a standing
    # base with the arm still down would show through the transparent hole.
    frames = {"1-body.png": Image.fromarray(
        np.clip(plate, 0, 255).astype(np.uint8))}
    for name, elbow_angle in WAVE_ELBOW_ANGLES.items():
        upper_m = shoulder[:2]
        fore_m = (shoulder @ _mat3(cv2, elbow_angle, WAVE_ELBOW))[:2]
        out = _over_warped(plate, board_arr, upper_m, upper_w, cv2)
        out = _over_warped(out, board_arr, fore_m, fore_w, cv2)
        frames[name] = Image.fromarray(out.astype(np.uint8))
    return frames


def _point_frame(board_arr, board_rgb, cv2, poly, roi_box, pivot, angle):
    """One arm swung out sideways to point left or right."""
    arm, soft = _arm_mask(board_rgb, cv2, poly, roi_box)
    soft = _arm_weight(board_arr, soft)
    plate = _soft_erase(board_arr, cv2, soft)
    matrix = cv2.getRotationMatrix2D(pivot, angle, 1.0)
    out = _over_warped(plate, board_arr, matrix, soft, cv2)
    return Image.fromarray(out.astype(np.uint8))


def _center_frame(board_arr, board_rgb, cv2):
    """The right arm folded across the chest, pointing at the viewer.

    The shoulder cap stays on the body; the arm turns from under it, the
    forearm folds across the chest toward the centre and shortens, so the
    hand reads as pointing forward at the viewer.
    """
    arm, soft = _arm_mask(board_rgb, cv2, WAVE_ARM_POLY,
                          (780, 440, 1300, 1420))
    yy = np.mgrid[0:H, 0:W][0].astype(np.float32)
    soft = _arm_weight(board_arr, soft) * _ramp(yy, 820.0, 855.0)
    plate = _soft_erase(board_arr, cv2, soft)
    upper_w = soft * (1.0 - _ramp(yy, 845.0, 905.0))
    fore_w = soft * _ramp(yy, 820.0, 880.0)
    shoulder = _mat3(cv2, CENTER_UPPER_ANGLE, CENTER_PIVOT)
    elbow = _mat3(cv2, CENTER_ELBOW_ANGLE, WAVE_ELBOW, CENTER_FOREARM_SCALE)
    out = _over_warped(plate, board_arr, shoulder[:2], upper_w, cv2)
    out = _over_warped(out, board_arr, (shoulder @ elbow)[:2], fore_w, cv2)
    return Image.fromarray(out.astype(np.uint8))


def _bow_frame(board_arr, cv2):
    """Upper body squeezed down toward the waist, room kept clear."""
    body = cv2.dilate(_png_mask(BOW_BODY_POLY),
                      np.ones((17, 17), np.uint8))
    soft = np.asarray(Image.fromarray(body).filter(
        ImageFilter.GaussianBlur(5))).astype(np.float32) / 255.0
    soft = _arm_weight(board_arr, soft)
    plate = _soft_erase(board_arr, cv2, soft)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    src_y = np.where(yy < BOW_WAIST_Y,
                     BOW_WAIST_Y + (yy - BOW_WAIST_Y) / BOW_SQUEEZE, yy)
    src_x = BOW_CENTRE_X + (xx - BOW_CENTRE_X) / BOW_WIDEN
    pose = cv2.remap(board_arr, src_x, src_y, cv2.INTER_CUBIC,
                     borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    pose = pose.astype(np.float32)
    weight = cv2.remap(soft, src_x, src_y, cv2.INTER_LINEAR,
                       borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    lw = weight[..., None] * (pose[..., 3:4] / 255.0)
    pa = plate[..., 3:4] / 255.0
    out_a = lw + pa * (1.0 - lw)
    out_rgb = ((pose[..., :3] * lw + plate[..., :3] * pa * (1.0 - lw))
               / np.maximum(out_a, 1e-6))
    out = np.clip(np.concatenate([out_rgb, out_a * 255.0], axis=2),
                  0, 255).astype(np.uint8)
    return Image.fromarray(out)


def build_gestures(source_path, moods_dir):
    """Rebuild wave, bow and pointing as real gestures from the picture."""
    cv2 = _cv2()
    board_rgba = cover_fill(cutout_source(source_path), W, H)
    board_arr = np.asarray(board_rgba)
    board_rgb = board_arr[..., :3].copy()
    written = []
    wave_dir = os.path.join(moods_dir, "wave")
    if os.path.isdir(wave_dir):
        for name, frame in _wave_frames(board_arr, board_rgb, cv2).items():
            written.append(save(frame, os.path.join(wave_dir, name),
                                compress_level=3))
    bow_dir = os.path.join(moods_dir, "bow")
    if os.path.isdir(bow_dir):
        written.append(save(Image.fromarray(board_arr),
                            os.path.join(bow_dir, "bowA.png"),
                            compress_level=3))
        written.append(save(_bow_frame(board_arr, cv2),
                            os.path.join(bow_dir, "bowB.png"),
                            compress_level=3))
    for key, poly, roi, pivot, angle in (
            ("rightpoint", WAVE_ARM_POLY, (780, 440, 1300, 1420),
             POINT_RIGHT_PIVOT, POINT_RIGHT_ANGLE),
            ("leftpoint", POINT_LEFT_ARM_POLY, (300, 440, 760, 1420),
             POINT_LEFT_PIVOT, POINT_LEFT_ANGLE)):
        folder = os.path.join(moods_dir, key)
        if os.path.isdir(folder):
            frame = _point_frame(board_arr, board_rgb, cv2, poly, roi,
                                 pivot, angle)
            written.append(save(frame, os.path.join(folder, "1-body.png"),
                                compress_level=3))
    center_dir = os.path.join(moods_dir, "centerpoint")
    if os.path.isdir(center_dir):
        written.append(save(_center_frame(board_arr, board_rgb, cv2),
                            os.path.join(center_dir, "1-body.png"),
                            compress_level=3))
    return written


# ---- face warps: expressions, eyes and mouths ----------------------

def _cv2():
    try:
        import cv2
    except Exception as exc:                                    # pragma: no cover
        raise SystemExit("opencv-python is needed to build face overlays: "
                         f"{exc}")
    return cv2


def _warp_board(rgb, ops, cavity=(), kx=1.0, ky=1.0):
    """Deform the face in a board RGB array with smooth control points.

    `ops` and `cavity` use source-pixel coordinates, so the same numbers
    hold after the board/source scale `kx`, `ky`. Only the face box is
    remapped; the weight of every control point is ~zero at its edge.
    """
    cv2 = _cv2()
    arr = np.asarray(rgb, dtype=np.float32)
    height, width = arr.shape[:2]
    x0 = max(0, round(FACE_BOX[0] * kx))
    y0 = max(0, round(FACE_BOX[1] * ky))
    x1 = min(width, round(FACE_BOX[2] * kx))
    y1 = min(height, round(FACE_BOX[3] * ky))
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    bx, by = xx / kx, yy / ky
    mx, my = xx.copy(), yy.copy()
    for cx, cy, dx, dy, rx, ry in ops:
        weight = np.exp(-(((bx - cx) / rx) ** 2
                          + ((by - cy) / ry) ** 2))
        mx -= dx * kx * weight
        my -= dy * ky * weight
    out = arr.copy()
    out[y0:y1, x0:x1] = cv2.remap(arr, mx, my, cv2.INTER_CUBIC,
                                  borderMode=cv2.BORDER_REFLECT)
    for cx, cy, rx, ry, strength in cavity or ():
        r2 = ((bx - cx) / rx) ** 2 + ((by - cy) / ry) ** 2
        alpha = np.clip(1.0 - r2, 0.0, 1.0)
        alpha = alpha * alpha * (3.0 - 2.0 * alpha) * strength
        patch = out[y0:y1, x0:x1]
        target = np.array(CAVITY, dtype=np.float32)
        patch[:] = (patch * (1.0 - alpha[..., None])
                    + target * alpha[..., None])
    return np.clip(out, 0, 255).astype(np.uint8)


def _grade_rgb(rgb, options):
    """Apply a mood's light colour grade to a board RGB array."""
    if not options:
        return np.asarray(rgb, dtype=np.uint8)
    image = Image.fromarray(np.asarray(rgb, dtype=np.uint8), "RGB")
    if options.get("brightness", 1.0) != 1.0:
        image = ImageEnhance.Brightness(image).enhance(options["brightness"])
    if options.get("contrast", 1.0) != 1.0:
        image = ImageEnhance.Contrast(image).enhance(options["contrast"])
    if options.get("color", 1.0) != 1.0:
        image = ImageEnhance.Color(image).enhance(options["color"])
    tint = options.get("tint")
    amount = options.get("tint_amount", 0.0)
    if tint and amount:
        flat = Image.new("RGB", image.size, tuple(tint[:3]))
        image = Image.blend(image, flat, float(amount))
    return np.asarray(image, dtype=np.uint8)


def _expression_rgb(rgb, name, scale):
    """Board RGB with the named mood's expression warped onto the face."""
    expr = EXPRESSIONS[name]
    ops = list(expr.get("mouth", ())) + list(expr.get("face", ()))
    return _warp_board(rgb, ops, expr.get("cavity", ()), scale, scale)


def _soft_ellipse_mask(size, ellipses, kx, ky):
    """A soft L mask from source-space ellipses over the whole board."""
    width, height = size
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    bx, by = xx / kx, yy / ky
    alpha = np.zeros((height, width), dtype=np.float32)
    for cx, cy, rx, ry in ellipses:
        r2 = ((bx - cx) / rx) ** 2 + ((by - cy) / ry) ** 2
        m = np.clip(1.0 - r2, 0.0, 1.0)
        m = m * m * (3.0 - 2.0 * m)
        alpha = np.maximum(alpha, m)
    return Image.fromarray((alpha * 255.0).astype(np.uint8), "L")


def _gaze_ops(shift):
    """Control points that move both eyes left or right inside the lids."""
    return [(e["cx"], e["cy"], shift, 0.0, GAZE_WARP_RX, GAZE_WARP_RY)
            for e in EYES]


def _blink_overlay(rgb, kx, ky):
    """Closed-eyelid art: erase each eye opening and draw a lash line.

    A small lid warp left the iris and white showing under the lid, so the
    blink looked like it missed the eye. Here the whole eye opening is
    inpainted away and a soft dark lash line is drawn where the lids meet.
    """
    cv2 = _cv2()
    from PIL import ImageDraw
    height, width = rgb.shape[:2]
    mask = np.zeros((height, width), dtype=np.uint8)
    for eye in EYES:
        cx = eye["cx"] * kx
        cy = eye["cy"] * ky
        rx = (eye["rx"] + 0.8) * kx
        ry = (eye["ry"] + 0.6) * ky
        cv2.ellipse(mask, (round(cx), round(cy)),
                    (round(rx), round(ry)), 0, 0, 360, 255, -1)
    erased = cv2.inpaint(rgb, mask, max(3, int(round(2.0 * kx))),
                         cv2.INPAINT_TELEA)
    layer = Image.fromarray(erased, "RGB").convert("RGBA")
    draw = ImageDraw.Draw(layer)
    for eye in EYES:
        cx, cy, rx = eye["cx"], eye["cy"], eye["rx"]
        pts = []
        steps = 36
        for i in range(steps + 1):
            t = -1.0 + 2.0 * i / steps
            px = (cx + t * (rx - 0.4)) * kx
            py = (cy - 0.15 + 0.6 * (1.0 - t * t)) * ky
            pts.append((px, py))
        draw.line(pts, fill=(54, 34, 27, 255),
                  width=max(2, int(round(1.05 * kx))), joint="curve")
    alpha = cv2.GaussianBlur(mask, (0, 0), max(1.0, 0.9 * kx))
    alpha[alpha < 4] = 0
    return (np.asarray(layer.convert("RGB"), dtype=np.uint8),
            Image.fromarray(alpha, "L"))


def build_overlays(source_path, out_dir):
    """Rebuild blink, gaze and viseme overlays on the new face."""
    if not os.path.isdir(out_dir):
        raise SystemExit(f"AdamBody folder not found: {out_dir}")
    src = eye_colored_source(source_path)
    board = cover_fill(src, W, H)
    src_w, src_h = src.size
    scale = max(W / src_w, H / src_h)
    kx = ky = scale
    remove_stale(out_dir)
    written = []
    rgb = np.asarray(board.convert("RGB"), dtype=np.uint8)

    def emit_overlay(name, warped, alpha):
        alpha_arr = np.asarray(alpha, dtype=np.uint8)
        rgb_out = np.asarray(warped, dtype=np.uint8).copy()
        # Keep RGB only where the soft mask shows it, so the PNG stays small.
        rgb_out[alpha_arr == 0] = 0
        frame = Image.fromarray(rgb_out, "RGB").convert("RGBA")
        frame.putalpha(alpha)
        written.append(save(frame, os.path.join(out_dir, name),
                            compress_level=1))

    eye_mask = _soft_ellipse_mask(
        (W, H),
        [(e["cx"], e["cy"], e["rx"] + 1.0, e["ry"] + 2.0) for e in EYES],
        kx, ky)
    blink_rgb, blink_alpha = _blink_overlay(rgb, kx, ky)
    emit_overlay("eyes_closed.png", blink_rgb, blink_alpha)
    emit_overlay("eyes_left.png",
                 _warp_board(rgb, _gaze_ops(-GAZE_SHIFT), (), kx, ky),
                 eye_mask)
    emit_overlay("eyes_right.png",
                 _warp_board(rgb, _gaze_ops(GAZE_SHIFT), (), kx, ky),
                 eye_mask)

    mouth_mask = _soft_ellipse_mask(
        (W, H),
        [(MOUTH_CENTER[0], MOUTH_CENTER[1], MOUTH_MASK[0], MOUTH_MASK[1])],
        kx, ky)
    for shape in MOUTH_SHAPES:
        ops, cavity = SHAPES[shape]
        emit_overlay(f"mouth-{shape}.png",
                     _warp_board(rgb, ops, cavity, kx, ky), mouth_mask)
    for mood in MOOD_FILES:
        face_ops = list(EXPRESSIONS[mood].get("face", ()))
        grade_options = MOODS.get(mood)
        for shape in MOUTH_SHAPES:
            ops, cavity = SHAPES[shape]
            warped = _warp_board(rgb, face_ops + list(ops), cavity, kx, ky)
            warped = _grade_rgb(warped, grade_options)
            emit_overlay(f"mouth-{shape}-{mood}.png", warped, mouth_mask)
    return written


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default=DEFAULT_SOURCE,
                        help="source picture that becomes the avatar base")
    parser.add_argument("--out", default=os.path.join(HERE, "AdamBody"),
                        help="output folder (default: AdamBody)")
    parser.add_argument("--moods-dir", default=os.path.join(HERE, "sepianfacemood"),
                        help="combo folder tree (default: sepianfacemood)")
    parser.add_argument("--target",
                        choices=("all", "adambody", "overlays", "moods"),
                        default="all",
                        help="which set to rebuild (default: all)")
    args = parser.parse_args()
    if not os.path.isfile(args.source):
        raise SystemExit(f"source picture not found: {args.source}")
    if args.target in ("all", "adambody"):
        written, removed = build(args.source, args.out)
        for path in written:
            print(path)
        print(f"removed {len(removed)} stale overlay frame(s)")
    if args.target in ("all", "overlays"):
        written = build_overlays(args.source, args.out)
        for path in written:
            print(path)
        print(f"rebuilt {len(written)} face overlay frame(s)")
    if args.target in ("all", "moods"):
        written = build_moods(args.source, args.moods_dir)
        for path in written:
            print(path)
        print(f"rebuilt {len(written)} mood combo frame(s)")


if __name__ == "__main__":
    main()
