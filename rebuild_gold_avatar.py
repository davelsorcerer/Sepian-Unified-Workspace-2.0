#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rebuild_gold_avatar.py - natural viseme, mood and gesture art for the gold
AdamBody avatar.

The viseme mouths used to be flat painted ovals over the photo face, which
looked like a sticker and did not match the smile. Now each mouth shape is a
local warp of the real mouth in base.png: the lower lip and jaw move down for
open vowels, the lips close over the teeth for M/B/P, and the corners pull in
for O and U. Pixels, light and skin texture come from the photo itself.

This script starts from the existing AdamBody/base.png (the gold cut-out
figure) and rebuilds:

  * mouth-*.png and mouth-*-<mood>.png   natural mouths warped from base.png
  * happy/sad/angry/.../wink.png         mood frames using the same mouths
                                         with a light colour grade
  * wave/, bow/, left/right/centerpoint  clean frames with no cut arms; they
                                         use gentle whole-body motion

The base body, idle twins, eyes and the other combo folders are not touched.
Run from the project folder:

    venv/bin/python rebuild_gold_avatar.py
"""

from __future__ import annotations

import math
import os

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from make_adam_body_from_image import recolor_eyes

HERE = os.path.dirname(os.path.abspath(__file__))
BODY = os.path.join(HERE, "AdamBody")
MOODS = os.path.join(HERE, "sepianfacemood")

W, H = 1536, 2304
# The real mouth in base.png on the 1536x2304 board. The lips meet along
# a shallow bowl curve: high at the smile corners, lowest at the centre.
MOUTH_XC = 731.0
MOUTH_HALF_W = 67.0
MOUTH_CORNER_Y = 413.5
MOUTH_BOWL = 20.5
MOUTH_TILT = -3.5
# The patch covers the mouth and reaches down over the lower cheeks and
# chin, so the jaw and smile folds move with the lips.
PATCH_BOX = (611, 851, 363, 523)   # x0, x1, y0, y1 around the mouth
CX, CY = 731, 430                  # centre of the real smile in the patch
WAVE_POSE = os.path.join(HERE, "generated_images",
                         "20261220_wave_gold_pose.jpg")

# Colours sampled from the lips and mouth of base.png, so the warped mouth
# keeps the natural look of the photo.
CAVITY_TOP = (58, 20, 18)
CAVITY_LOW = (106, 42, 36)
TONGUE = (168, 84, 82)
SEAM_COLOR = (88, 38, 36)
GAP_COLOR = (52, 16, 16)

# Viseme shapes are made from the real face pixels: the lower lip and jaw
# move down (drop) for open vowels, the lower lip rises over the teeth
# (cover) for closed lips, and the corners pull in (squeeze) for O and U.
#   drop    lower lip and jaw move down, in board pixels
#   cover   lower lip moves up over the teeth, in board pixels
#   squeeze fraction the mouth corners pull toward the centre
#   core/edge  where the opening starts and ends, as a share of the half width
#   tongue  show the tongue in the opening
#   gap     small dark opening between closed lips (K/G)
MOUTH_SHAPES = {
    "closed": dict(cover=13.0, squeeze=0.06),
    "open":   dict(drop=13.0, squeeze=0.08, core=0.42, edge=0.78),
    "round":  dict(drop=10.0, squeeze=0.42, core=0.28, edge=0.62),
    "funnel": dict(drop=8.0,  squeeze=0.54, core=0.25, edge=0.56),
    "wide":   dict(),
    "fv":     dict(cover=3.5, squeeze=0.12),
    "kg":     dict(cover=12.5, squeeze=0.06, gap=5.5),
    "l":      dict(drop=10.0, squeeze=0.22, core=0.34, edge=0.68,
                   tongue=True),
}

# Mood faces: one mouth shape plus small tweaks. `frown` pulls the mouth
# corners down for the sad and angry faces.
MOOD_FACES = {
    "happy":     dict(shape="open",   drop=5.0,  squeeze=0.02),
    "sad":       dict(shape="closed", squeeze=0.08, frown=9.0),
    "angry":     dict(shape="closed", squeeze=0.14, frown=5.0),
    "surprised": dict(shape="round",  drop=10.0, squeeze=0.42),
    "stressed":  dict(shape="fv",     squeeze=0.16, frown=4.0),
    "shrug":     dict(shape="closed", squeeze=0.05, frown=2.0),
    "excited":   dict(shape="open",   drop=8.0,  squeeze=0.0),
    "uncertain": dict(shape="closed", squeeze=0.10, frown=5.0),
    "sarcastic": dict(shape="closed", squeeze=0.12, frown=1.0),
    "singing":   dict(shape="open",   drop=7.0,  squeeze=0.22),
    "wink":      dict(shape="open",   drop=6.0,  squeeze=0.0),
}

# How each mood shapes the moving mouth while it holds: how much the jaw
# opens, extra pucker and the frown pull on the corners.
MOOD_STYLE = {
    "happy":     dict(drop_scale=1.12, squeeze_add=0.0,  frown=0.0),
    "sad":       dict(drop_scale=0.85, squeeze_add=0.08, frown=9.0),
    "angry":     dict(drop_scale=0.90, squeeze_add=0.14, frown=5.0),
    "surprised": dict(drop_scale=1.00, squeeze_add=0.0,  frown=0.0),
    "stressed":  dict(drop_scale=0.85, squeeze_add=0.14, frown=4.0),
    "shrug":     dict(drop_scale=0.90, squeeze_add=0.04, frown=2.0),
    "excited":   dict(drop_scale=1.15, squeeze_add=0.0,  frown=0.0),
    "uncertain": dict(drop_scale=0.88, squeeze_add=0.08, frown=5.0),
    "sarcastic": dict(drop_scale=0.92, squeeze_add=0.10, frown=1.0),
    "singing":   dict(drop_scale=1.00, squeeze_add=0.0,  frown=0.0),
    "wink":      dict(drop_scale=1.10, squeeze_add=0.0,  frown=0.0),
}

GRADES = {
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


def _grade_rgb(rgb, options):
    if not options:
        return rgb
    image = Image.fromarray(rgb, "RGB")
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


def _smooth(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _lip_line(x):
    """Height of the line where the lips meet, across the mouth."""
    u = np.clip((x - MOUTH_XC) / MOUTH_HALF_W, -1.0, 1.0)
    return MOUTH_CORNER_Y + MOUTH_BOWL * (1.0 - u * u) + MOUTH_TILT * u


def _mouth_wx(x, core, edge):
    """1 across the mouth opening, fading to 0 at the corners."""
    d = np.abs(x - MOUTH_XC) / MOUTH_HALF_W
    return 1.0 - _smooth((d - core) / max(edge - core, 1e-3))


def _squeeze_wx(x):
    d = np.abs(x - MOUTH_XC) / MOUTH_HALF_W
    return 1.0 - _smooth((d - 0.50) / 0.65)


def _cheek_wx(x):
    """Lower-cheek weight: the jaw carries the cheeks a little as it drops."""
    d = np.abs(x - MOUTH_XC) / MOUTH_HALF_W
    return 1.0 - _smooth((d - 0.85) / 0.75)


def _feather_mask(face_alpha=None):
    """Soft patch over the mouth, lower cheeks and chin.

    The mouth oval stays narrow at the upper lip; the lower lobe reaches
    down over the lower cheeks and chin so the jaw moves them too. The
    patch is limited to the cut-out face, so it never paints the
    transparent background at the jaw edges.
    """
    x0, x1, y0, y1 = PATCH_BOX
    m = Image.new("L", (x1 - x0, y1 - y0), 0)
    d = ImageDraw.Draw(m)
    cx, cy = CX - x0, CY - y0
    d.ellipse([cx - 80, cy - 46, cx + 80, cy + 42], fill=255)
    d.ellipse([cx - 60, cy - 6, cx + 60, cy + 64], fill=255)
    mask = np.asarray(m.filter(ImageFilter.GaussianBlur(9)),
                      dtype=np.float32) / 255.0
    if face_alpha is not None:
        inside = (face_alpha[y0:y1, x0:x1] >= 128).astype(np.uint8)
        dist = cv2.distanceTransform(inside, cv2.DIST_L2, 5)
        mask *= _smooth((dist - 3.0) / 7.0)
    return mask


FEATHER = _feather_mask()

def _remap(img, sx, sy):
    x0, _, y0, _ = PATCH_BOX
    mx = (sx - x0).astype(np.float32)
    my = (sy - y0).astype(np.float32)
    return cv2.remap(img, mx, my, cv2.INTER_CUBIC,
                     borderMode=cv2.BORDER_REPLICATE)


def _shape_params(shape, overrides=None):
    params = dict(MOUTH_SHAPES[shape])
    params.update(overrides or {})
    return params


def _mood_face_params(mood):
    face = dict(MOOD_FACES[mood])
    shape = face.pop("shape")
    return _shape_params(shape, face)


def _mood_viseme_params(shape, mood):
    params = _shape_params(shape)
    style = MOOD_STYLE.get(mood, {})
    params["drop"] = params.get("drop", 0.0) * style.get("drop_scale", 1.0)
    params["squeeze"] = (params.get("squeeze", 0.0)
                         + style.get("squeeze_add", 0.0))
    params["frown"] = style.get("frown", 0.0)
    return params


def _face_plate(crop, face_a):
    """Extend the skin colour past the cut-out edge of the face.

    Warps sample a few pixels beside the cheek; filling those pixels
    from the nearest face colour keeps the remap inside skin, not black
    background.
    """
    plate = crop.copy()
    known = (face_a >= 245)
    for _ in range(16):
        k = known.astype(np.float32)
        den = cv2.blur(k, (3, 3))
        num = cv2.blur(plate * k[..., None], (3, 3))
        grow = (~known) & (den > 1e-4)
        if not grow.any():
            break
        plate[grow] = (num / np.maximum(den[..., None], 1e-4))[grow]
        known = known | grow
    return plate


def _warp_mouth(base_rgb, params, face_alpha=None):
    """Warped mouth patch (RGB) for one set of shape parameters.

    The pixels come from base.png itself, so lips, teeth and skin keep
    the light and texture of the face. The jaw and lower lip move down
    for open vowels, the lower lip rises over the teeth for closed lips,
    and the corners pull in for round mouths. The unchanged photo smile
    outside the patch blends in through the feathered alpha.
    """
    x0, x1, y0, y1 = PATCH_BOX
    crop = base_rgb[y0:y1, x0:x1].astype(np.float32)
    if face_alpha is not None:
        crop = _face_plate(crop, face_alpha[y0:y1, x0:x1].astype(np.float32))
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    line = _lip_line(xx)
    drop = float(params.get("drop", 0.0))
    cover = float(params.get("cover", 0.0))
    squeeze = float(params.get("squeeze", 0.0))
    frown = float(params.get("frown", 0.0))
    gap = float(params.get("gap", 0.0))
    tongue = bool(params.get("tongue", False))
    wx = _mouth_wx(xx, float(params.get("core", 0.42)),
                   float(params.get("edge", 0.78)))

    if drop > 0:
        gap_h = drop * wx
        cheek = _cheek_wx(xx)
        move_h = drop * np.maximum(wx, 0.40 * cheek)
        fy = _smooth((yy - line) / 6.0)
        fb = 1.0 - _smooth((yy - 472.0) / 22.0)
        out = _remap(crop, xx, yy - move_h * fy * fb)
        top = line - 0.5
        bot = line + gap_h
        cav = _smooth((yy - top) / 1.6) * _smooth((bot - yy) / 1.6)
        cav *= (gap_h > 0.6)
        g = np.clip((yy - top) / np.maximum(bot - top, 1e-3), 0.0, 1.0)
        col_top = np.array(CAVITY_TOP, dtype=np.float32)
        col_bot = np.array(CAVITY_LOW, dtype=np.float32)
        cav_col = (col_top[None, None, :] * (1.0 - g[..., None])
                   + col_bot[None, None, :] * g[..., None])
        shade = 1.0 - 0.35 * np.exp(-((yy - top) / 4.0) ** 2)
        cav_col = cav_col * shade[..., None]
        out = out * (1.0 - cav[..., None]) + cav_col * cav[..., None]
        if tongue:
            ty = line + gap_h * 0.82
            rx = 30.0 * wx
            ry = gap_h * 0.30
            ell = np.clip(1.0 - ((xx - MOUTH_XC) / np.maximum(rx, 1.0)) ** 2
                          - ((yy - ty) / np.maximum(ry, 1.0)) ** 2,
                          0.0, 1.0)
            ell = _smooth(ell * 2.5) * cav
            tcol = np.array(TONGUE, dtype=np.float32)
            out = out * (1.0 - 0.85 * ell[..., None]) + tcol * (0.85 * ell[..., None])
        crop = out

    if cover > 0:
        c = cover * wx
        sel = yy >= (line - c)
        sy = np.where(sel, yy + c, yy)
        crop = _remap(crop, xx, sy)
        seam_y = line - c
        if cover >= 8:
            seam = np.exp(-((yy - seam_y) / 1.6) ** 2) * _smooth(
                (0.80 - np.abs(xx - MOUTH_XC) / MOUTH_HALF_W) / 0.16)
            scol = np.array(SEAM_COLOR, dtype=np.float32)
            crop = crop * (1.0 - 0.45 * seam[..., None]) + scol * (0.45 * seam[..., None])
        if gap > 0:
            gx = (xx - MOUTH_XC) / (0.38 * MOUTH_HALF_W)
            gy = (yy - (seam_y + gap * 0.5)) / (gap * 0.5 + 0.8)
            ell = _smooth(np.clip(1.0 - gx * gx - gy * gy, 0.0, 1.0) * 2.2) * 0.9
            gcol = np.array(GAP_COLOR, dtype=np.float32)
            crop = crop * (1.0 - ell[..., None]) + gcol * ell[..., None]

    if squeeze > 0:
        # Pull the lips and mouth corners in; the lower cheeks follow a
        # little, but not enough to drag the neck and collar upward.
        vy = 1.0 - _smooth((yy - 432.0) / 30.0)
        s = squeeze * _squeeze_wx(xx) * (0.15 + 0.85 * vy)
        sx = MOUTH_XC + (xx - MOUTH_XC) * (1.0 + s)
        crop = _remap(crop, sx, yy)

    if frown > 0:
        shift = np.zeros_like(xx)
        for side in (-1.0, 1.0):
            cx_c = MOUTH_XC + side * MOUTH_HALF_W
            cy_c = MOUTH_CORNER_Y + MOUTH_TILT * side
            shift += np.exp(-((xx - cx_c) / 30.0) ** 2
                            - ((yy - cy_c) / 26.0) ** 2)
        crop = _remap(crop, xx, yy - frown * np.clip(shift, 0.0, 1.0))

    return np.clip(crop, 0, 255).astype(np.uint8)


def build_overlay(base_rgb, params, grade=None, face_alpha=None):
    """Full-board RGBA overlay that replaces the mouth with a warped copy."""
    x0, x1, y0, y1 = PATCH_BOX
    patch_rgb = _warp_mouth(base_rgb, params, face_alpha)
    if grade:
        patch_rgb = _grade_rgb(patch_rgb, grade)
    feather = _feather_mask(face_alpha) if face_alpha is not None else FEATHER
    out = np.zeros((H, W, 4), dtype=np.uint8)
    out[y0:y1, x0:x1, :3] = patch_rgb
    out[y0:y1, x0:x1, 3] = np.round(feather * 255).astype(np.uint8)
    return Image.fromarray(out, "RGBA")


def build_mood_frame(base_rgba, base_rgb, mood):
    overlay = build_overlay(base_rgb, _mood_face_params(mood),
                            face_alpha=np.asarray(base_rgba)[..., 3])
    frame = base_rgba.convert("RGBA").copy()
    frame.alpha_composite(overlay)
    arr = np.array(frame, dtype=np.uint8)
    rgb = _grade_rgb(np.ascontiguousarray(arr[..., :3]), GRADES.get(mood))
    arr[..., :3] = rgb
    frame = Image.fromarray(arr, "RGBA")
    if mood == "wink":
        # close the viewer-left eye only, using the blinking overlay art
        ec = Image.open(os.path.join(BODY, "eyes_closed.png")).convert("RGBA")
        left = np.asarray(ec).copy()
        left[:, 730:, :] = 0
        left = Image.fromarray(left, "RGBA")
        frame.alpha_composite(left)
    return frame


def save_png(image, path, compress=6):
    tmp = path + ".tmp"
    image.save(tmp, "PNG", compress_level=compress)
    os.replace(tmp, path)
    print(path, flush=True)


def _rotate_rgba(image, angle):
    """Rotate around the bottom centre (feet stay planted)."""
    arr = np.asarray(image.convert("RGBA"))
    h, w = arr.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2.0, h - 10.0), angle, 1.0)
    out = cv2.warpAffine(arr, m, (w, h), flags=cv2.INTER_CUBIC,
                         borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))
    return Image.fromarray(out, "RGBA")


def _squash(image, factor):
    """Compress vertically toward the feet (clean crouch/bow)."""
    arr = np.asarray(image.convert("RGBA"))
    h, w = arr.shape[:2]
    new_h = int(round(h * factor))
    small = cv2.resize(arr, (w, new_h), interpolation=cv2.INTER_AREA)
    out = np.zeros_like(arr)
    top = h - new_h
    out[top:, :, :] = small
    return Image.fromarray(out, "RGBA")


def _key_green_pose(path):
    """Cut the flat green background off the generated wave pose."""
    img = cv2.cvtColor(cv2.imread(path), cv2.COLOR_BGR2RGB).astype(np.float32)
    R, G, B = img[..., 0], img[..., 1], img[..., 2]
    gdom = G - np.maximum(R, B)
    alpha = np.clip(1.0 - (gdom - 12.0) / 58.0, 0, 1)
    a8 = (alpha * 255).astype(np.uint8)
    _, lab, stats, _ = cv2.connectedComponentsWithStats(
        (a8 > 40).astype(np.uint8), 8)
    big = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    keep = np.zeros_like(a8)
    keep[lab == big] = 255
    ff = keep.copy()
    h, w = keep.shape
    m = np.zeros((h + 2, w + 2), np.uint8)
    cv2.floodFill(ff, m, (0, 0), 255)
    keep = cv2.bitwise_or(keep, cv2.bitwise_not(ff))
    soft = cv2.GaussianBlur((alpha * 255).astype(np.uint8), (0, 0), 0.8)
    final_a = np.minimum(soft, cv2.dilate(keep, np.ones((3, 3), np.uint8)))
    spill = np.maximum(0.0, G - np.maximum(R, B))
    dep = np.where(alpha < 0.995, np.minimum(G, np.maximum(R, B)),
                   np.where(spill > 0, G - spill, G))
    rgb = np.dstack([R, dep, B]).clip(0, 255).astype(np.uint8)
    return Image.fromarray(np.dstack([rgb, final_a]), "RGBA")


def _align_pose_to_board(pose, scale=1.842, tx=13.4, ty=5.4):
    """Scale/place the generated figure to match base.png on the board."""
    arr = np.asarray(pose, dtype=np.float32) / 255.0
    arr[..., :3] *= arr[..., 3:4]        # premultiply so edges stay clean
    mat = np.float32([[scale, 0, tx], [0, scale, ty]])
    out = cv2.warpAffine(arr, mat, (W, H), flags=cv2.INTER_LANCZOS4,
                         borderMode=cv2.BORDER_CONSTANT,
                         borderValue=(0, 0, 0, 0))
    a = out[..., 3:4]
    rgb = np.where(a > 1e-6, out[..., :3] / np.maximum(a, 1e-6), 0)
    return Image.fromarray(
        (np.dstack([np.clip(rgb, 0, 1), a]) * 255).astype(np.uint8), "RGBA")


def _align_pose_auto(pose):
    """Place a generated pose on the board: feet at the bottom, same height
    and body centre as base.png, whatever framing the generated image had."""
    alpha = np.asarray(pose)[..., 3]
    rows, cols = np.where(alpha > 40)
    top, bot = rows.min(), rows.max()
    height = bot - top
    band = (rows > top + 0.66 * height) & (rows < top + 0.92 * height)
    cx = (cols[band].min() + cols[band].max()) / 2.0
    target_top, target_bot, target_cx = 197.0, 2304.0, 805.5
    scale = (target_bot - target_top) / float(height)
    tx = target_cx - cx * scale
    ty = target_top - top * scale
    arr = np.asarray(pose, dtype=np.float32) / 255.0
    arr[..., :3] *= arr[..., 3:4]
    mat = np.float32([[scale, 0, tx], [0, scale, ty]])
    out = cv2.warpAffine(arr, mat, (W, H), flags=cv2.INTER_LANCZOS4,
                         borderMode=cv2.BORDER_CONSTANT,
                         borderValue=(0, 0, 0, 0))
    a = out[..., 3:4]
    rgb = np.where(a > 1e-6, out[..., :3] / np.maximum(a, 1e-6), 0)
    return Image.fromarray(
        (np.dstack([np.clip(rgb, 0, 1), a]) * 255).astype(np.uint8), "RGBA")


# Iris ellipses (cx, cy, rx, ry) on each generated pose picture, in that
# picture's own pixels. The poses are a different size and framing from
# base.png, so their eyes are repainted before the pose is aligned.
POSE_EYES = {
    "20261220_wave_gold_pose": ((378.0, 189.8, 5.0, 3.2),
                                (418.0, 188.5, 5.0, 3.2)),
    "20261220_gold_point_left": ((377.0, 189.8, 5.0, 3.2),
                                 (416.5, 188.5, 5.0, 3.2)),
    "20261220_gold_point_center": ((377.0, 190.0, 5.0, 3.2),
                                   (417.5, 188.0, 5.0, 3.2)),
    "20261220_gold_point_right": ((405.5, 184.5, 4.4, 3.0),
                                  (440.0, 184.0, 4.4, 3.0)),
    "20261220_gold_turn_half": ((346.5, 179.0, 3.0, 2.6),
                                (377.5, 177.5, 3.8, 3.0)),
    "20261220_gold_turn_side": ((360.0, 185.0, 3.4, 2.8),),
    "20261220_gold_walk_a": ((375.5, 190.0, 5.0, 3.2),
                             (418.5, 188.0, 5.0, 3.2)),
    "20261220_gold_walk_b": ((378.0, 187.0, 5.0, 3.2),
                             (421.5, 183.0, 5.0, 3.2)),
}


def _green_pose_eyes(pose, path):
    """Repaint a pose picture's irises bright green, keeping its alpha."""
    eyes = POSE_EYES.get(os.path.splitext(os.path.basename(path))[0])
    if not eyes or pose is None:
        return pose
    arr = np.asarray(pose.convert("RGBA")).copy()
    arr[..., :3] = recolor_eyes(np.ascontiguousarray(arr[..., :3]), eyes)
    return Image.fromarray(arr, "RGBA")


def _gold_pose(name):
    """Key and align one generated pose, or None when its file is absent."""
    path = os.path.join(HERE, "generated_images", f"20261220_gold_{name}.jpg")
    if not os.path.isfile(path):
        return None
    return _align_pose_auto(_green_pose_eyes(_key_green_pose(path), path))


def _wave_hand(frame, angle):
    """Turn just the raised hand around the wrist, leaving the arm still."""
    x0, y0, x1, y1 = 250, 150, 650, 530
    pivot = (440 - x0, 468 - y0)
    crop = frame.crop((x0, y0, x1, y1))
    rotated = crop.rotate(angle, resample=Image.Resampling.BICUBIC,
                          center=pivot, fillcolor=(0, 0, 0, 0))
    mask = Image.new("L", (x1 - x0, y1 - y0), 0)
    px = mask.load()
    for yy in range(y1 - y0):
        by = yy + y0
        wy = max(0.0, min(1.0, (492.0 - by) / 58.0))
        if wy <= 0:
            continue
        for xx in range(x1 - x0):
            bx = xx + x0
            wx = max(0.0, min(1.0, (650.0 - bx) / 50.0))
            px[xx, yy] = int(round(255 * wy * wx))
    out = frame.copy()
    out.paste(rotated, (x0, y0), mask)
    return out


def fix_mood_folders():
    """Make every mood-named combo folder show its mood face.

    A sequence used to play the combo folder of `happy`, `sad` and the rest,
    which was only a swayed copy of the plain body. Each folder now holds
    the same mood picture that a direct call shows.
    """
    for mood in GRADES:
        folder = os.path.join(MOODS, mood)
        if not os.path.isdir(folder):
            continue
        frame = Image.open(os.path.join(BODY, f"{mood}.png")).convert("RGBA")
        for name in sorted(os.listdir(folder)):
            if name.lower().endswith(".png"):
                save_png(frame, os.path.join(folder, name), compress=3)


def _bob(image, dy=0, angle=0.0):
    """Move the whole figure up/down a few pixels and tilt it a little."""
    arr = np.asarray(image.convert("RGBA"))
    h, w = arr.shape[:2]
    if angle:
        m = cv2.getRotationMatrix2D((w / 2.0, h - 10.0), angle, 1.0)
        arr = cv2.warpAffine(arr, m, (w, h), flags=cv2.INTER_CUBIC,
                             borderMode=cv2.BORDER_CONSTANT,
                             borderValue=(0, 0, 0, 0))
    if dy:
        shifted = np.zeros_like(arr)
        if dy > 0:
            shifted[dy:, :, :] = arr[:h - dy, :, :]
        else:
            shifted[:h + dy, :, :] = arr[-dy:, :, :]
        arr = shifted
    return Image.fromarray(arr, "RGBA")


def _head_shift(image, dx):
    """Move the head and shoulders left/right (a clean head shake)."""
    arr = np.asarray(image.convert("RGBA"), dtype=np.float32) / 255.0
    h, w = arr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # full shift above the chest, easing to zero at the waist
    wt = np.clip((640.0 - yy) / 150.0, 0.0, 1.0)
    wt = wt * wt * (3.0 - 2.0 * wt)
    map_x = xx - dx * wt
    pre = arr.copy()
    pre[..., :3] *= pre[..., 3:4]
    out = cv2.remap(pre, map_x, yy, cv2.INTER_CUBIC,
                    borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))
    a = out[..., 3:4]
    rgb = np.where(a > 1e-6, out[..., :3] / np.maximum(a, 1e-6), 0)
    return Image.fromarray(
        (np.dstack([np.clip(rgb, 0, 1), a]) * 255).astype(np.uint8), "RGBA")


def fix_action_expressions(base_rgba):
    """Make the emotional actions use their mood face, not a plain sway."""
    def mood(name):
        return Image.open(os.path.join(BODY, f"{name}.png")).convert("RGBA")

    happy, surprised, angry = mood("happy"), mood("surprised"), mood("angry")

    # laugh: happy face with a bouncy chuckle
    laugh = os.path.join(MOODS, "laugh")
    if os.path.isdir(laugh):
        beats = [(0, 0.0), (-11, -1.3), (-2, 1.0), (-11, -1.0),
                 (-2, 1.3), (0, 0.0)]
        for i, (dy, ang) in enumerate(beats, start=1):
            save_png(_bob(happy, dy, ang), os.path.join(laugh, f"{i}-laugh.png"), compress=3)

    # shocked: hold the surprised face
    shocked = os.path.join(MOODS, "shocked")
    if os.path.isdir(shocked):
        save_png(surprised, os.path.join(shocked, "1-body.png"), compress=3)

    # slap: angry face flinching away and back
    slap = os.path.join(MOODS, "slap")
    if os.path.isdir(slap):
        save_png(_bob(angry, 0, -3.0), os.path.join(slap, "1-slap.png"), compress=3)
        save_png(_bob(angry, -6, 3.4), os.path.join(slap, "2-slap.png"), compress=3)
        save_png(angry, os.path.join(slap, "3-slap.png"), compress=3)

    # hellsoul: angry face in a dark red tone, shaking
    hellsoul = os.path.join(MOODS, "hellsoul")
    if os.path.isdir(hellsoul):
        arr = np.array(angry, dtype=np.uint8)
        arr[..., :3] = _grade_rgb(np.ascontiguousarray(arr[..., :3]), dict(
            brightness=0.82, color=1.25, contrast=1.10,
            tint=(130, 12, 10), tint_amount=0.30))
        dark = Image.fromarray(arr, "RGBA")
        for i, (dx, ang) in enumerate(((0, -1.2), (0, 1.2), (0, -0.8)), start=1):
            save_png(_bob(dark, 0, ang),
                     os.path.join(hellsoul, f"{i}-hellsoul.png"), compress=3)

    # shakehead: head and shoulders swing left and right
    shake = os.path.join(MOODS, "shakehead")
    if os.path.isdir(shake):
        names = ["1-turn_left.png", "2-neutral.png", "3-turn_right.png",
                 "4-neutral.png", "5-turn_left.png", "6-neutral.png"]
        moves = [-18, 0, 18, 0, -18, 0]
        for name, dx in zip(names, moves):
            save_png(_head_shift(base_rgba, dx),
                     os.path.join(shake, name), compress=3)


def fix_gestures(base_rgba):
    """Rewrite the gesture frames cleanly."""
    wave = os.path.join(MOODS, "wave")
    if os.path.isdir(wave):
        if os.path.isfile(WAVE_POSE):
            raised = _align_pose_to_board(
                _green_pose_eyes(_key_green_pose(WAVE_POSE), WAVE_POSE))
            saves = [
                ("1-body.png", raised),
                ("2-wave-a.png", _wave_hand(raised, 11.0)),
                ("3-wave-mid.png", _wave_hand(raised, -11.0)),
                ("4-wave-b.png", _wave_hand(raised, 9.0)),
                ("5-wave-mid2.png", _wave_hand(raised, -9.0)),
            ]
        else:
            saves = [
                ("1-body.png", base_rgba),
                ("2-wave-a.png", _rotate_rgba(base_rgba, -1.6)),
                ("3-wave-mid.png", _rotate_rgba(base_rgba, 1.6)),
                ("4-wave-b.png", _rotate_rgba(base_rgba, -1.2)),
                ("5-wave-mid2.png", _rotate_rgba(base_rgba, 1.2)),
            ]
        for name, frame in saves:
            save_png(frame, os.path.join(wave, name), compress=3)
        # Each frame is a full body, so the combo must not keep a fixed base
        # under it: a tilted frame over the base showed a second ghost body.
        with open(os.path.join(wave, "combo.json"), "w", encoding="utf-8") as f:
            f.write('{"mode": "base", "frames": 5, "duration": 4}\n')

    bow = os.path.join(MOODS, "bow")
    if os.path.isdir(bow):
        save_png(base_rgba, os.path.join(bow, "bowA.png"), compress=3)
        save_png(_squash(base_rgba, 0.90), os.path.join(bow, "bowB.png"), compress=3)

    # Pointing poses: the real generated arm pose, else a clean standing frame.
    for name, source in (("leftpoint", "point_left"),
                         ("rightpoint", "point_right"),
                         ("centerpoint", "point_center")):
        folder = os.path.join(MOODS, name)
        if os.path.isdir(folder):
            pose = _gold_pose(source)
            save_png(pose or base_rgba,
                     os.path.join(folder, "1-body.png"), compress=3)

    # Turn left / turn right: front, half turn, full side turn. The right
    # pair is the left art mirrored, so both directions match.
    half = _gold_pose("turn_half")
    side = _gold_pose("turn_side")
    if half is not None and side is not None:
        for name, mirror in (("turn_left", False), ("turn_right", True)):
            folder = os.path.join(MOODS, name)
            if not os.path.isdir(folder):
                continue
            h = ImageOps.mirror(half) if mirror else half
            s = ImageOps.mirror(side) if mirror else side
            save_png(base_rgba, os.path.join(folder, "1-front.png"), compress=3)
            save_png(h, os.path.join(folder, "2-turning.png"), compress=3)
            save_png(s, os.path.join(folder, "3-turned.png"), compress=3)

    # Walk: two alternating strides with a small rise on each passing step.
    walk_a = _gold_pose("walk_a")
    walk_b = _gold_pose("walk_b")
    folder = os.path.join(MOODS, "walk")
    if os.path.isdir(folder) and walk_a is not None and walk_b is not None:
        frames = [
            walk_a,
            _bob(walk_a, -10, 0.6),
            walk_b,
            _bob(walk_b, -10, -0.6),
            walk_a,
            _bob(walk_b, -10, 0.6),
        ]
        for i, frame in enumerate(frames, start=1):
            save_png(frame, os.path.join(folder, f"{i}-walk.png"), compress=3)


def main():
    base_path = os.path.join(BODY, "base.png")
    base_rgba = Image.open(base_path).convert("RGBA")
    base_rgb = np.asarray(base_rgba.convert("RGB"), dtype=np.uint8)
    base_a = np.asarray(base_rgba)[..., 3]

    # Eyes stay as built by the first pass; rebuild them if they are missing.
    for name in ("eyes_closed.png", "eyes_left.png", "eyes_right.png"):
        if not os.path.isfile(os.path.join(BODY, name)):
            raise SystemExit(f"missing {name}; run make_adam_body_from_image.py --target overlays first")

    # 1. Base viseme overlays, each a warp of the real mouth in base.png.
    for shape in MOUTH_SHAPES:
        save_png(build_overlay(base_rgb, _shape_params(shape),
                               face_alpha=base_a),
                 os.path.join(BODY, f"mouth-{shape}.png"), compress=6)

    # 2. Mood full frames and their own mouths.
    for mood, grade in GRADES.items():
        frame = build_mood_frame(base_rgba, base_rgb, mood)
        save_png(frame, os.path.join(BODY, f"{mood}.png"), compress=6)
        for vis_shape in MOUTH_SHAPES:
            save_png(build_overlay(base_rgb, _mood_viseme_params(vis_shape, mood),
                                   grade, face_alpha=base_a),
                     os.path.join(BODY, f"mouth-{vis_shape}-{mood}.png"),
                     compress=6)

    # 3. Expression actions use the matching mood face; gestures stay clean.
    fix_mood_folders()
    fix_action_expressions(base_rgba)
    fix_gestures(base_rgba)
    print("gold avatar rebuilt")


if __name__ == "__main__":
    main()
