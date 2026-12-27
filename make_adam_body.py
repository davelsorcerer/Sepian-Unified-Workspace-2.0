#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_adam_body.py - draw the AdamBody portrait animation set.

The browser stacks every frame in ``AdamBody/`` at (0, 0) on one 1536x2304
canvas (see ``FaceAssets`` in sepian_web_app.py), so all the frames have to
be drawn from the same character on the same art board: the eye and mouth
overlays only line up because they are the base face's own features redrawn in
another state, at the same coordinates.

That is why this script exists instead of hand-painted frames. One renderer
owns the body, the head, the eyes and every viseme; the frames are parameter
choices:

    base.png / base1.png / base2.png   resting bodies (arms out / down /
                                       crossed)
    base_idle.png base1_idle.png       the same rest bodies with the arms
    base2_idle.png                     moved a little, for the in-place
                                       breathing cross-fade
    breathing.png                      arms-out plate (kept for later use)
    eyes_closed.png  eyes_left.png     eye overlays (whole head), portrait
    eyes_right.png   wink.png          canvas
    mouth-*.png                        eight visemes, one per phoneme group
    happy.png  sad.png  angry.png      full resting frames wearing one
    surprised.png  stressed.png       expression; the mood name is the file
    shrug.png                         name (see EXPRESSIONS)
    turn_left.png    turn_right.png    the turned head, laid on the body
    teleport.png     teleportA.png     full frames for a room change

Usage (needs Pillow):

    venv/bin/python make_adam_body.py                 # rewrite AdamBody/
    venv/bin/python make_adam_body.py --out /tmp/x    # somewhere else
    venv/bin/python make_adam_body.py --only base     # one or more frames
"""

from __future__ import annotations

import argparse
import math
import os
import random

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

# The art board the app expects, and the supersampling factor used while
# drawing. Everything below is written in 1024x1536 coordinates; only the
# helpers know about SS.
BASE_W, BASE_H = 1024, 1536
W, H = 1536, 2304
SS = 2
# Board pixels per art unit: coordinates stay in the 1024x1536 art
# space and PX maps them onto the (larger) output board.
PX = SS * (W / BASE_W)
CW, CH = W * SS, H * SS

# Anchors measured from the frame set the app already ships: eyes at y=130,
# mouth at y=186, head spanning y=8..210. The overlays are drawn from these.
FACE_CX = 512.0
EYE_Y = 142.0
EYE_DX = 32.0
MOUTH_Y = 196.0
# The eye opening, in art units. The old head was a wide cartoon oval and
# its eyes filled it; on a human skull the opening is about a fifth of the
# face width, which is what these give.
EYE_W = 14.0
EYE_H = 6.4
IRIS_R = 6.5

# One palette runs down the figure: indigo shoulders, azure chest,
# violet waist, magenta hips, coral thighs, amber shins, gold feet.
BODY_STOPS = [
    (0.00, (134, 104, 240)),
    (0.07, (76, 136, 248)),
    (0.14, (52, 194, 250)),
    (0.21, (44, 228, 210)),
    (0.30, (98, 126, 242)),
    (0.40, (166, 84, 238)),
    (0.48, (224, 76, 188)),
    (0.56, (246, 94, 130)),
    (0.64, (250, 124, 78)),
    (0.78, (250, 178, 58)),
    (0.90, (252, 208, 90)),
    (1.00, (255, 232, 142)),
]

CYAN = (86, 236, 255)
MAGENTA = (255, 96, 214)
GOLD = (255, 214, 120)
# One material for every machined panel. Armour tinted from the rainbow body
# gradient reads as coloured paper stuck on; a single steel with the colour
# living in the energy veins is what makes the plating look like plating.
STEEL = (22, 34, 70)
# The hands are machined, not grown: the same titanium as the joint balls,
# and a darker socket steel for the palm and the wrist column.
HAND_STEEL = (198, 214, 240)
HAND_DARK = (20, 26, 50)
VIOLET = (150, 110, 255)
SAPPHIRE = (34, 44, 118)

SKIN_LIGHT = (246, 208, 188)
SKIN_MID = (220, 166, 148)
SKIN_SHADOW = (158, 104, 108)
LIP = (192, 120, 118)
LIP_DARK = (140, 80, 80)
MOUTH_DARK = (58, 18, 34)
TOOTH = (238, 234, 226)
IRIS = (248, 58, 42)
IRIS_DEEP = (138, 10, 20)

# Shirt palette: a near-black cotton with a faint blue cast, so the
# folds read as cloth and not as a flat hole in the picture.
SHIRT = (42, 40, 46)
SHIRT_DARK = (18, 17, 21)
SHIRT_LIGHT = (104, 102, 112)

# The trousers keep their deep crimson. They used to take the shirt's red,
# so a black shirt needs the red of its own here.
TROUSER_RED = (146, 24, 30)
TROUSER_RED_DARK = (78, 10, 16)
TROUSER_RED_LIGHT = (188, 58, 52)

# The trousers alternate this black with the trouser red, as vertical bands.
TROUSER_BLACK = (24, 16, 20)
# One black band plus one red gap, in art units.
STRIPE_WIDTH = 17.0

# The arms are circuit boards: dark laminate etched with copper tracks,
# gold pads and the odd chip. The spectral glow now lives in the joints,
# the rails and the rim light instead of the whole limb.
BOARD = (12, 30, 40)
COPPER = (226, 146, 78)
TRACK = (118, 236, 238)
CHIP = (34, 48, 80)
# Light and dark gunmetals for the arm shells. The old limb was one flat
# dark tube; plates in two tones give it edges the light can catch.
ARM_PLATE = (64, 82, 118)
ARM_DARK = (14, 20, 42)

# The hat, the dress coat, the keychain and the staff are a kit he can put
# on: near-black wool, a deep red ribbon and lining, dark walnut and brass.
# The red is the same family as the mohawk, so the kit reads as his own.
COAT = (27, 26, 33)
COAT_DARK = (8, 7, 11)
COAT_LIGHT = (108, 108, 126)
LINING = (112, 18, 28)
WOOD = (104, 64, 36)
WOOD_DARK = (44, 24, 12)
WOOD_LIGHT = (170, 114, 66)

# The speedo kit: a green brief with white dots and a plain pouch, held up
# by two rainbow straps. The colours are flat and bright on purpose; this
# is a costume piece, not another layer of leather and wool.
SPEEDO_GREEN = (30, 138, 74)
SPEEDO_DARK = (10, 62, 36)
SPEEDO_LIGHT = (98, 196, 128)
RAINBOW = ((222, 48, 44), (240, 138, 38), (246, 212, 58),
           (58, 168, 82), (54, 110, 206), (128, 72, 186))
BRASS = (198, 150, 64)


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------

def catmull(points, samples=14, closed=False):
    """Smooth a control polygon into a dense path."""
    points = list(points)
    if closed:
        ring = [points[-1]] + points + [points[0], points[1]]
    else:
        ring = [points[0]] + points + [points[-1]]
    out = []
    for i in range(len(ring) - 3):
        p0, p1, p2, p3 = ring[i:i + 4]
        for j in range(samples):
            t = j / samples
            t2, t3 = t * t, t * t * t
            out.append((
                0.5 * (2 * p1[0] + (-p0[0] + p2[0]) * t
                       + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
                       + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3),
                0.5 * (2 * p1[1] + (-p0[1] + p2[1]) * t
                       + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                       + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3),
            ))
    if not closed:
        out.append(points[-1])
    return out


def tube(points, radii, inflate=0.0, shift=(0.0, 0.0)):
    """A closed polygon around a centre line, `radii` per control point."""
    path = catmull(points, 16) if len(points) > 2 else list(points)
    count = max(1, len(radii) - 1)
    left, right = [], []
    for index, (x, y) in enumerate(path):
        nxt = path[min(index + 1, len(path) - 1)]
        prev = path[max(index - 1, 0)]
        dx, dy = nxt[0] - prev[0], nxt[1] - prev[1]
        length = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / length, dx / length
        at = min(1.0, index / max(1, len(path) - 1)) * count
        lo = int(math.floor(at))
        hi = min(count, lo + 1)
        radius = radii[lo] + (radii[hi] - radii[lo]) * (at - lo) + inflate
        left.append((x + nx * radius + shift[0], y + ny * radius + shift[1]))
        right.append((x - nx * radius + shift[0], y - ny * radius + shift[1]))
    return left + right[::-1]


def ellipse_box(cx, cy, rx, ry):
    return [(cx - rx, cy - ry), (cx + rx, cy + ry)]


def ring_points(cx, cy, rx, ry, angle=0.0, samples=40):
    """An ellipse ring in the plane of a joint, tilted by `angle`."""
    ca, sa = math.cos(angle), math.sin(angle)
    out = []
    for step in np.linspace(0.0, 2.0 * math.pi, samples, endpoint=False):
        x, y = math.cos(step) * rx, math.sin(step) * ry
        out.append((cx + x * ca - y * sa, cy + x * sa + y * ca))
    return out


def bright(color, amount):
    return tuple(int(min(255, c + (255 - c) * amount)) for c in color[:3])


def dark(color, amount):
    return tuple(int(c * (1.0 - amount)) for c in color[:3])


# ---------------------------------------------------------------------------
# painting helpers
# ---------------------------------------------------------------------------

# Drawing is done in 1024x1536 board coordinates, but each helper paints onto a
# crop sized to the shape. A full-board GaussianBlur costs ~0.7 s and a
# full-board composite ~0.2 s on this machine, so cropping is what makes a
# twenty-frame set take a minute instead of an hour. _ORIGIN is the board pixel
# offset of the canvas being painted right now.
_ORIGIN = [0.0, 0.0]
_SIZE = [CW, CH]
_GRAD = None


def scale_points(points):
    return [(x * PX - _ORIGIN[0], y * PX - _ORIGIN[1]) for x, y in points]


def local_points(points, box):
    return [(x * PX - _ORIGIN[0] - box[0], y * PX - _ORIGIN[1] - box[1])
            for x, y in points]


def layer(size=None):
    return Image.new("RGBA", tuple(size or (int(_SIZE[0]), int(_SIZE[1]))),
                     (0, 0, 0, 0))


class sub:
    """Paint on a crop of the board; coordinates stay board coordinates."""

    def __init__(self, box):
        self.box = box

    def __enter__(self):
        self.saved = (tuple(_ORIGIN), tuple(_SIZE))
        _ORIGIN[0] = float(self.box[0])
        _ORIGIN[1] = float(self.box[1])
        _SIZE[0] = max(1, int(self.box[2] - self.box[0]))
        _SIZE[1] = max(1, int(self.box[3] - self.box[1]))
        return layer()

    def __exit__(self, *exc_info):
        _ORIGIN[0], _ORIGIN[1] = self.saved[0]
        _SIZE[0], _SIZE[1] = self.saved[1]
        return False


def board_box(points, pad=0):
    """The crop, in current-canvas pixels, that holds `points`."""
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x0 = max(0, int(min(xs) * PX - _ORIGIN[0]) - pad)
    y0 = max(0, int(min(ys) * PX - _ORIGIN[1]) - pad)
    x1 = min(int(_SIZE[0]), int(max(xs) * PX - _ORIGIN[0]) + pad)
    y1 = min(int(_SIZE[1]), int(max(ys) * PX - _ORIGIN[1]) + pad)
    return (x0, y0, max(x0 + 1, x1), max(y0 + 1, y1))


def soft_blur(image, radius):
    """Gaussian blur with a downscaled pass for wide radii."""
    radius = float(radius)
    if radius < 6:
        return image.filter(ImageFilter.GaussianBlur(radius))
    width, height = image.size
    small = image.resize((max(1, width // 4), max(1, height // 4)),
                         Image.BILINEAR)
    small = small.filter(ImageFilter.GaussianBlur(radius / 4.0))
    return small.resize((width, height), Image.BILINEAR)


def gradient_image():
    """Vertical palette with a slight horizontal hue lean."""
    global _GRAD
    if _GRAD is not None:
        return _GRAD
    # Built small and scaled up: it is a smooth ramp, so the full board would
    # only cost memory.
    gw = max(64, CW // 6)
    gh = max(64, CH // 6)
    ys = (np.arange(gh, dtype=np.float32)[:, None] / gh)
    xs = (np.arange(gw, dtype=np.float32)[None, :] / gw - 0.5)
    pos = np.clip(ys + xs * 0.10, 0.0, 1.0)
    arr = np.zeros((gh, gw, 3), dtype=np.float32)
    for index in range(len(BODY_STOPS) - 1):
        start, color_a = BODY_STOPS[index]
        end, color_b = BODY_STOPS[index + 1]
        mask = (pos >= start) & (pos <= end)
        if not mask.any():
            continue
        t = ((pos - start) / max(1e-6, end - start))[mask]
        for channel in range(3):
            arr[:, :, channel][mask] = (
                color_a[channel] + (color_b[channel] - color_a[channel]) * t)
    _GRAD = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")
    # Pull the chroma down toward its own luminance. The hue journey is the
    # character, but at full saturation every panel is a flat poster colour
    # and the form shading has nothing to model.
    grad = np.asarray(_GRAD, dtype=np.float32)
    lum = (grad[:, :, 0] * 0.30 + grad[:, :, 1] * 0.59
           + grad[:, :, 2] * 0.11)[:, :, None]
    grad = grad * 0.97 + lum * 0.03
    grad = 128.0 + (grad - 128.0) * 1.05
    _GRAD = Image.fromarray(np.clip(grad, 0, 255).astype(np.uint8), "RGB")
    _GRAD = _GRAD.resize((CW, CH), Image.BILINEAR)
    return _GRAD


def local_color(y):
    """The palette colour at a frame height, for accents."""
    pos = max(0.0, min(1.0, y / H))
    for index in range(len(BODY_STOPS) - 1):
        start, color_a = BODY_STOPS[index]
        end, color_b = BODY_STOPS[index + 1]
        if start <= pos <= end:
            t = (pos - start) / max(1e-6, end - start)
            return tuple(int(color_a[i] + (color_b[i] - color_a[i]) * t)
                         for i in range(3))
    return BODY_STOPS[-1][1]


def draw_on(target, shapes, blur=0.0):
    """Paint `shapes` (callables taking an ImageDraw) onto a new layer."""
    over = layer()
    pen = ImageDraw.Draw(over)
    for shape in shapes:
        shape(pen, over)
    if blur:
        over = soft_blur(over, blur * PX)
    target.alpha_composite(over)
    return over


def filled(points, color):
    def paint(pen, _img):
        pen.polygon(scale_points(points), fill=color)
    return paint


def ellipse(cx, cy, rx, ry, color):
    def paint(pen, _img):
        pen.ellipse(scale_points(ellipse_box(cx, cy, rx, ry)), fill=color)
    return paint


def mask_of(points_list):
    """A binary mask, on the canvas being painted."""
    mask = Image.new("L", (int(_SIZE[0]), int(_SIZE[1])), 0)
    pen = ImageDraw.Draw(mask)
    for points in points_list:
        pen.polygon(scale_points(points), fill=255)
    return mask


def _alpha_from(mask, alpha):
    values = np.asarray(mask, dtype=np.uint16) * int(alpha) // 255
    return Image.fromarray(values.astype(np.uint8), "L")


def fade_mask(mask, start, end):
    """A mask that fades from full at `start` to nothing at `end` pixels."""
    arr = np.asarray(mask, dtype=np.float32) / 255.0
    ys = np.arange(arr.shape[0], dtype=np.float32)
    ramp = np.clip((end - ys) / max(1.0, end - start), 0.0, 1.0)
    arr = arr * ramp[:, None]
    return Image.fromarray((arr * 255).astype(np.uint8), "L")


def paint_solid(target, mask, color, alpha=255, blur=0.0):
    """Fill a mask with one flat colour."""
    box = mask.getbbox()
    if not box:
        return
    piece = Image.new("RGBA", (box[2] - box[0], box[3] - box[1]),
                      tuple(color[:3]) + (0,))
    piece.putalpha(_alpha_from(mask.crop(box), alpha))
    if blur:
        piece = soft_blur(piece, blur)
    target.alpha_composite(piece, (box[0], box[1]))


def paint_masked(target, mask, brightness=1.0, alpha=255, saturation=1.0,
                 tint=None):
    """Fill a mask with the body gradient (optionally re-tinted)."""
    box = mask.getbbox()
    if not box:
        return
    color = gradient_image().crop((box[0] + int(_ORIGIN[0]),
                                   box[1] + int(_ORIGIN[1]),
                                   box[2] + int(_ORIGIN[0]),
                                   box[3] + int(_ORIGIN[1])))
    if brightness != 1.0:
        color = ImageEnhance.Brightness(color).enhance(brightness)
    if saturation != 1.0:
        color = ImageEnhance.Color(color).enhance(saturation)
    if tint:
        flat = Image.new("RGB", color.size, tuple(tint[0][:3]))
        color = Image.blend(color, flat, float(tint[1]))
    piece = Image.new("RGBA", color.size, (0, 0, 0, 0))
    piece.paste(color, (0, 0))
    piece.putalpha(_alpha_from(mask.crop(box), alpha))
    target.alpha_composite(piece, (box[0], box[1]))


def add_glow(target, mask, radius, color, strength=1.0):
    """Soft halo behind a shape, built only over the shape's own box."""
    if mask is None:
        return
    box = mask.getbbox()
    if not box:
        return
    pad = int(radius * PX * 2.6) + 2
    box = (max(0, box[0] - pad), max(0, box[1] - pad),
           min(int(_SIZE[0]), box[2] + pad),
           min(int(_SIZE[1]), box[3] + pad))
    glow = soft_blur(mask.crop(box), radius * PX)
    values = np.clip(np.asarray(glow, dtype=np.float32) * float(strength),
                     0, 255)
    tinted = Image.new("RGBA", glow.size, tuple(color[:3]) + (0,))
    tinted.putalpha(Image.fromarray(values.astype(np.uint8), "L"))
    target.alpha_composite(tinted, (box[0], box[1]))


LIGHT = (-0.60, -0.80)


def _crop_box(mask, pad):
    """The crop around a mask, with padding, clipped to the canvas."""
    box = mask.getbbox()
    if not box:
        return None
    return (max(0, box[0] - pad), max(0, box[1] - pad),
            min(int(_SIZE[0]), box[2] + pad),
            min(int(_SIZE[1]), box[3] + pad))


def form_shade(target, mask, soft=16.0, light=LIGHT, ambient=0.86,
               amount=1.0, gloss=0.0, shininess=28.0, zeta=0.62,
               relief=0.30):
    """Light a shape as a rounded solid instead of a flat fill.

    The coverage mask is blurred and its gradient used as a surface normal,
    which is enough to turn any polygon into a lit volume: the same trick
    that makes a bevel out of a flat shape. Without this every part is one
    even colour inside a hard edge, which is what read as cut paper.
    """
    if mask is None:
        return
    radius = max(1.0, soft * PX)
    box = _crop_box(mask, int(radius * 2.0) + 3)
    if not box:
        return
    cover = np.asarray(mask.crop(box), dtype=np.float32) / 255.0
    height = np.asarray(soft_blur(mask.crop(box), radius),
                        dtype=np.float32) / 255.0
    gy, gx = np.gradient(height)
    slope = 2.6 / max(1.0, radius)
    nx, ny = -gx * slope, -gy * slope
    nz = np.ones_like(nx)
    norm = np.sqrt(nx * nx + ny * ny + nz * nz)
    nx, ny, nz = nx / norm, ny / norm, nz / norm
    lx, ly = light
    ln = math.sqrt(lx * lx + ly * ly + zeta * zeta)
    lam = np.clip((nx * lx + ny * ly + nz * zeta) / ln, 0.0, 1.0)
    lam = lam * lam * (3.0 - 2.0 * lam)          # soft terminator
    spec = gloss * np.power(lam, shininess)
    blend = cover * float(amount)
    region = target.crop(box)
    arr = np.asarray(region, dtype=np.float32).copy()
    # Two lights, not one multiplier. A plain ambient-to-white ramp drags
    # every colour toward the same muddy grey as it turns away; a warm key
    # over a cool fill keeps the hue and still reads as a lit volume.
    # Mask the gain against the coverage. Applying it to the whole crop
    # would lighten or darken the painted background in a hard rectangle.
    gain = 1.0 + (ambient + relief * lam - 1.0) * blend
    rgb = arr[:, :, :3] * gain[:, :, None]
    warm = np.array((255.0, 240.0, 220.0), dtype=np.float32)[None, None, :]
    cool = np.array((108.0, 130.0, 196.0), dtype=np.float32)[None, None, :]
    lit = (np.clip((lam - 0.50) * 2.0, 0.0, 1.0) * blend)[:, :, None]
    shade = (np.clip((0.50 - lam) * 2.0, 0.0, 1.0) * blend)[:, :, None]
    rgb = rgb + (warm - rgb) * (lit * 0.10)
    rgb = rgb + (cool - rgb) * (shade * 0.06)
    rgb = rgb + 255.0 * (spec * blend)[:, :, None]
    arr[:, :, :3] = np.clip(rgb, 0, 255)
    target.paste(Image.fromarray(arr.astype(np.uint8), "RGBA"),
                 (box[0], box[1]))


def edge_ao(target, mask, radius=3.0, strength=0.55, tint=(38, 16, 54)):
    """Darken a shape just inside its own edge.

    A soft band of shadow is what separates two surfaces that touch; a drawn
    outline separates them the way a sticker does.
    """
    if mask is None:
        return
    px = max(1.0, radius * PX)
    box = _crop_box(mask, int(px * 3) + 2)
    if not box:
        return
    crop = mask.crop(box)
    solid = np.asarray(crop, dtype=np.float32) / 255.0
    soft = np.asarray(soft_blur(crop, px), dtype=np.float32) / 255.0
    band = np.clip((solid - soft) * 2.2, 0.0, 1.0) * float(strength)
    region = target.crop(box)
    arr = np.asarray(region, dtype=np.float32).copy()
    alpha = arr[:, :, 3:4] / 255.0
    weight = band[:, :, None] * alpha
    shade = np.array(tint[:3], dtype=np.float32)[None, None, :]
    arr[:, :, :3] = (arr[:, :, :3] * (1.0 - weight)
                     + shade * weight)
    target.paste(Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8),
                                 "RGBA"), (box[0], box[1]))


def cast_shadow(target, shape, offset=(5.0, 9.0), blur=7.0, alpha=110,
                tint=(26, 10, 40)):
    """Drop `shape`'s shadow onto whatever is already painted beneath it."""
    if shape is None:
        return
    if not isinstance(shape, Image.Image):
        shape = mask_of([shape])
    px = max(0.8, blur * PX)
    step = max(abs(offset[0]), abs(offset[1])) * PX
    box = _crop_box(shape, int(px * 3 + step) + 3)
    if not box:
        return
    soft = soft_blur(shape.crop(box), px)
    moved = Image.new("L", soft.size, 0)
    moved.paste(soft, (int(offset[0] * PX), int(offset[1] * PX)))
    # Composite at the crop's own position. Handing `moved` to paint_solid
    # would re-crop it against the canvas and paint the shadow somewhere else.
    piece = Image.new("RGBA", moved.size, tuple(tint[:3]) + (0,))
    piece.putalpha(_alpha_from(moved, alpha))
    target.alpha_composite(piece, (box[0], box[1]))


def stroke(target, points, width, color, blur=0.0, closed=False):
    """A polyline, painted and blurred inside its own crop."""
    pad = int(width * PX + blur * PX * 3) + 3
    box = board_box(points, pad)
    img = Image.new("RGBA", (box[2] - box[0], box[3] - box[1]),
                    (0, 0, 0, 0))
    pen = ImageDraw.Draw(img)
    pts = local_points(points, box)
    pen.line(pts, fill=color, width=max(1, int(width * PX)), joint="curve")
    if closed:
        pen.polygon(pts, outline=color)
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur * PX))
    target.alpha_composite(img, (box[0], box[1]))
    return img


def dot(target, cx, cy, r, color, blur=0.0):
    """A filled circle, painted and blurred inside its own crop."""
    pad = int((r + blur * 3) * PX) + 3
    box = board_box([(cx - r, cy - r), (cx + r, cy + r)], pad)
    img = Image.new("RGBA", (box[2] - box[0], box[3] - box[1]),
                    (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse(local_points(ellipse_box(cx, cy, r, r), box),
                               fill=color)
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur * PX))
    target.alpha_composite(img, (box[0], box[1]))
    return img


def wrap_shade(target, mask, frames, light=(-0.62, -0.78),
               dark=0.88, bright=0.46, spec=0.55):
    """Light a limb as a round solid, lane by lane along its length.

    Each lane is a narrow strip that runs between two across-fractions of
    the limb. Its brightness follows the angle between that strip's surface
    normal and the key light, so the falloff wraps round the cylinder the
    way it does on a real arm. A narrow specular ribbon sits where the
    surface turns most towards the light.
    """
    lx, ly = light
    ln = math.hypot(lx, ly) or 1.0
    lx, ly = lx / ln, ly / ln
    last = len(frames) - 1
    ts = np.linspace(0.0, 1.0, 22)

    def at(t, u):
        index = min(last, max(0, int(round(t * last))))
        x, y, radius, nx, ny, _tx, _ty = frames[index]
        return (x + nx * radius * u, y + ny * radius * u)

    face = sum(frames[min(last, max(0, int(round(t * last))))][3] * lx
               + frames[min(last, max(0, int(round(t * last))))][4] * ly
               for t in ts) / len(ts)
    over = layer()
    pen = ImageDraw.Draw(over)
    bands = 24
    for band in range(bands):
        u0 = -1.0 + 2.0 * band / bands
        u1 = -1.0 + 2.0 * (band + 1) / bands
        um = 0.5 * (u0 + u1)
        d = um * face
        # The silhouette edge rolls away from the eye and loses light.
        rim = (abs(um) ** 5) * 0.45
        if d < 0.0:
            alpha = int(min(0.80, (-d) ** 1.15 * dark + rim) * 255)
            color = (6, 10, 28, alpha)
        else:
            alpha = int(min(0.55, d ** 1.5 * bright + rim * 0.45) * 255)
            color = (226, 238, 255, alpha)
        if alpha <= 2:
            continue
        strip = ([at(t, u0) for t in ts]
                 + [at(t, u1) for t in reversed(ts)])
        pen.polygon(scale_points(strip), fill=color)
    if face > 0.10:
        us = max(-0.80, min(0.80, face))
        for half, alpha in ((0.17, int(120 * spec)),
                            (0.05, int(190 * spec))):
            strip = ([at(t, us - half) for t in ts]
                     + [at(t, us + half) for t in reversed(ts)])
            pen.polygon(scale_points(strip), fill=(255, 255, 255, alpha))
    box = mask.getbbox()
    if not box:
        return
    piece = over.crop(box).filter(ImageFilter.GaussianBlur(1.5))
    piece.putalpha(ImageChops.multiply(piece.getchannel("A"),
                                       mask.crop(box)))
    target.alpha_composite(piece, (box[0], box[1]))


# ---------------------------------------------------------------------------
# skeleton
# ---------------------------------------------------------------------------

POSES = {
    # Arms open, palms out: the resting plate the set has always used. The
    # hands continue the forearm line; pointing the fingers inward folded
    # each hand back across its own wrist and looked broken.
    "arms_out": [
        (-1, dict(sho=(398, 302), elb=(318, 480), wri=(246, 612),
                  hand=(224, 652), fingers=(-0.46, 0.89))),
        (+1, dict(sho=(626, 302), elb=(706, 480), wri=(778, 612),
                  hand=(800, 652), fingers=(0.46, 0.89))),
    ],
    # Relaxed: arms down, close to the body.
    "arms_down": [
        (-1, dict(sho=(398, 302), elb=(372, 484), wri=(366, 652),
                  hand=(364, 694), fingers=(0.22, 1.0))),
        (+1, dict(sho=(626, 302), elb=(652, 484), wri=(658, 652),
                  hand=(660, 694), fingers=(-0.22, 1.0))),
    ],
    # Arms folded: the forearms cross the chest, one in front of the other.
    "arms_crossed": [
        (+1, dict(sho=(626, 304), elb=(686, 484), wri=(456, 458),
                  hand=(420, 450), fingers=(-1.0, -0.2))),
        (-1, dict(sho=(398, 304), elb=(338, 496), wri=(588, 482),
                  hand=(624, 474), fingers=(1.0, -0.2))),
    ],
    # The resting bodies' breathing twins: the same figure with the
    # shoulders and arms moved a little, so the page can cross-fade each
    # rest frame with its twin for a gentle idle breath. The head joints
    # do not change, so the eye and mouth overlays stay on the face.
    "arms_out_idle": [
        (-1, dict(sho=(395, 300), elb=(312, 477), wri=(238, 608),
                  hand=(215, 647), fingers=(-0.44, 0.90))),
        (+1, dict(sho=(629, 300), elb=(712, 477), wri=(786, 608),
                  hand=(809, 647), fingers=(0.44, 0.90))),
    ],
    "arms_down_idle": [
        (-1, dict(sho=(396, 300), elb=(369, 481), wri=(358, 648),
                  hand=(355, 690), fingers=(0.18, 1.0))),
        (+1, dict(sho=(628, 300), elb=(655, 481), wri=(666, 648),
                  hand=(669, 690), fingers=(-0.18, 1.0))),
    ],
    "arms_crossed_idle": [
        (+1, dict(sho=(627, 302), elb=(688, 482), wri=(458, 453),
                  hand=(422, 445), fingers=(-1.0, -0.22))),
        (-1, dict(sho=(397, 302), elb=(336, 494), wri=(586, 477),
                  hand=(622, 469), fingers=(1.0, -0.22))),
    ],
    # Shoulders up, elbows out, palms turned up: the body half of a shrug.
    "shrug": [
        (-1, dict(sho=(402, 290), elb=(330, 428), wri=(300, 516),
                  hand=(292, 546), fingers=(-0.55, -1.0))),
        (+1, dict(sho=(622, 290), elb=(694, 428), wri=(724, 516),
                  hand=(732, 546), fingers=(0.55, -1.0))),
    ],
}

# A breathing twin keeps the rest pose's arm-board seed and background
# sparks, so only the arms differ between the two pictures of a pair.
IDLE_REST = {
    "arms_out_idle": "arms_out",
    "arms_down_idle": "arms_down",
    "arms_crossed_idle": "arms_crossed",
}

# The sepianfacemood combos need the same body in other attitudes: waving,
# pointing, laughing, a self-slap and hands over the mouth. They are joint
# dictionaries like the resting poses, so the renderer itself is unchanged.
_DOWN = {
    -1: dict(sho=(398, 302), elb=(372, 484), wri=(366, 652),
             hand=(364, 694), fingers=(0.22, 1.0)),
    +1: dict(sho=(626, 302), elb=(652, 484), wri=(658, 652),
             hand=(660, 694), fingers=(-0.22, 1.0)),
}


def mirror(joints):
    """The same arm on the other side of the body."""
    out = {}
    for key, value in joints.items():
        if key == "fingers":
            out[key] = (-value[0], value[1])
        elif key == "hand_scale":
            out[key] = value
        else:
            out[key] = (2 * FACE_CX - value[0], value[1])
    return out


# Walking arms: the forward swing bends the elbow and carries the hand
# forward beside the hip, clear of the chest and the other arm. The back
# swing straightens the arm down beside the hip.
_WALK_FWD = dict(sho=(626, 302), elb=(682, 462), wri=(706, 590),
                 hand=(710, 632), fingers=(0.14, 0.99))
_WALK_BACK = dict(sho=(626, 302), elb=(646, 488), wri=(652, 656),
                  hand=(654, 698), fingers=(-0.20, 1.0))


def blend_joints(a, b, t):
    """Joint dict at fraction t from a towards b (fingers stay unit)."""
    out = {}
    for key in ("sho", "elb", "wri", "hand"):
        out[key] = (a[key][0] + (b[key][0] - a[key][0]) * t,
                    a[key][1] + (b[key][1] - a[key][1]) * t)
    fx = a["fingers"][0] + (b["fingers"][0] - a["fingers"][0]) * t
    fy = a["fingers"][1] + (b["fingers"][1] - a["fingers"][1]) * t
    ln = math.hypot(fx, fy) or 1.0
    out["fingers"] = (fx / ln, fy / ln)
    out["hand_scale"] = a.get("hand_scale", 1.0)
    return out


def walk_arm(side, phase):
    """One arm at walk phase 0..1, swinging opposite the lifted leg."""
    swing = math.sin(2.0 * math.pi * phase) * side
    neutral = dict(_DOWN[side])
    fwd = dict(_WALK_FWD if side > 0 else mirror(_WALK_FWD))
    back = dict(_WALK_BACK if side > 0 else mirror(_WALK_BACK))
    if swing >= 0.0:
        return blend_joints(neutral, fwd, min(1.0, swing))
    return blend_joints(neutral, back, min(1.0, -swing))


# Right arm raised beside the head, hand open at head height. The elbow
# stays level with the shoulder and out to the side: dropping it to chest
# height (as it was) left the upper arm hanging as one limb while the
# forearm rose from the elbow as another, so the bent arm read as two.
_WAVE_ARM = dict(sho=(626, 302), elb=(704, 288))
_WAVE_UP = dict(_WAVE_ARM, wri=(712, 206), hand=(716, 168),
                fingers=(0.28, -1.0))
_WAVE_OUT = dict(_WAVE_ARM, wri=(778, 220), hand=(794, 182),
                 fingers=(0.66, -0.82))
# Between the two: the hand on its way out, so the wave rocks instead of
# snapping between two positions.
_WAVE_MID = dict(_WAVE_ARM, wri=(742, 212), hand=(748, 174),
                 fingers=(0.46, -0.94))
# Arm straight out to the side, level with the chest.
_POINT = dict(sho=(626, 302), elb=(712, 348), wri=(806, 368),
              hand=(842, 374), fingers=(1.0, 0.08))
# The same gesture aimed at the viewer: the forearm folds in across the
# chest and the fingers come forward, so the arm foreshortens.
_POINT_AT = dict(sho=(626, 302), elb=(694, 402), wri=(604, 432),
                 hand=(568, 440), fingers=(-0.55, 0.84))
# Both hands held on the belly, the way a laugh is held.
_LAUGH_HI = dict(sho=(626, 302), elb=(684, 472), wri=(576, 528),
                 hand=(540, 538), fingers=(-1.0, 0.34))
_LAUGH_LO = dict(sho=(626, 302), elb=(696, 488), wri=(580, 570),
                 hand=(542, 584), fingers=(-1.0, 0.30))
# Self-slap: the open hand starts beside the head, then lands flat on the
# cheek with the fingers up past the temple, clear of the eye.
_SLAP_UP = dict(sho=(626, 302), elb=(714, 404), wri=(700, 242),
                hand=(694, 208), fingers=(0.16, -1.0))
_SLAP_HIT = dict(sho=(626, 302), elb=(712, 410), wri=(654, 300),
                 hand=(588, 214), fingers=(0.25, -1.0), hand_scale=0.95)
# Both hands over the mouth, palms meeting at the centre of it.
_COVER = dict(sho=(626, 302), elb=(700, 436), wri=(612, 318),
              hand=(540, 224), fingers=(0.45, -0.90))

POSES.update({
    "wave_a": [(-1, dict(_DOWN[-1])), (+1, dict(_WAVE_UP))],
    "wave_mid": [(-1, dict(_DOWN[-1])), (+1, dict(_WAVE_MID))],
    "wave_b": [(-1, dict(_DOWN[-1])), (+1, dict(_WAVE_OUT))],
    "point_left": [(-1, mirror(_POINT)), (+1, dict(_DOWN[+1]))],
    "point_right": [(-1, dict(_DOWN[-1])), (+1, dict(_POINT))],
    "point_center": [(-1, dict(_DOWN[-1])), (+1, dict(_POINT_AT))],
    "laugh_hi": [(-1, mirror(_LAUGH_HI)), (+1, dict(_LAUGH_HI))],
    "laugh_lo": [(-1, mirror(_LAUGH_LO)), (+1, dict(_LAUGH_LO))],
    "slap_wind": [(-1, dict(_DOWN[-1])), (+1, dict(_SLAP_UP))],
    "slap_hit": [(-1, dict(_DOWN[-1])), (+1, dict(_SLAP_HIT))],
    "shocked": [(-1, mirror(_COVER)), (+1, dict(_COVER))],
})

# The feeling set: five short performances, each with the body doing the
# thing the face is feeling. Hands stay below the collar unless the gesture
# is the point (excited), so the shirt keeps its own silhouette.
_FEEL_HAPPY_LOW = dict(sho=(626, 302), elb=(664, 470), wri=(556, 566),
                       hand=(516, 578), fingers=(-0.90, 0.40))
_FEEL_HAPPY_HIGH = dict(sho=(626, 302), elb=(684, 448), wri=(572, 496),
                        hand=(528, 502), fingers=(-1.0, 0.15))
# Both hands up beside the head, palms forward, and then thrown wider.
_FEEL_EXCITED = dict(sho=(626, 302), elb=(700, 360), wri=(712, 216),
                     hand=(716, 176), fingers=(0.35, -1.0), hand_scale=0.94)
_FEEL_EXCITED_WIDE = dict(sho=(626, 302), elb=(726, 350), wri=(792, 214),
                          hand=(806, 176), fingers=(0.72, -0.86),
                          hand_scale=0.94)
# A hand up behind the ear: not sure.
_FEEL_SCRATCH = dict(sho=(626, 302), elb=(700, 356), wri=(648, 226),
                     hand=(606, 196), fingers=(-0.25, -1.0), hand_scale=0.9)
# One palm up, offered: "sure, whatever you say".
_FEEL_PALM_UP = dict(sho=(626, 302), elb=(694, 400), wri=(744, 486),
                     hand=(762, 512), fingers=(0.90, -0.55), hand_scale=0.95)
# The slow clap: open, then shut at the centre.
_FEEL_CLAP_OPEN = dict(sho=(626, 302), elb=(676, 462), wri=(600, 528),
                       hand=(556, 540), fingers=(-1.0, 0.30))
_FEEL_CLAP_SHUT = dict(sho=(626, 302), elb=(672, 470), wri=(560, 540),
                       hand=(512, 548), fingers=(-1.0, 0.20))
# Shoulders in, hands hanging, nothing held up.
_FEEL_SLUMP = dict(sho=(622, 310), elb=(650, 496), wri=(654, 664),
                   hand=(656, 706), fingers=(-0.20, 1.0))

POSES.update({
    "happy_low": [(-1, mirror(_FEEL_HAPPY_LOW)), (+1, dict(_FEEL_HAPPY_LOW))],
    "happy_high": [(-1, mirror(_FEEL_HAPPY_HIGH)),
                   (+1, dict(_FEEL_HAPPY_HIGH))],
    "excited_in": [(-1, mirror(_FEEL_EXCITED)), (+1, dict(_FEEL_EXCITED))],
    "excited_out": [(-1, mirror(_FEEL_EXCITED_WIDE)),
                    (+1, dict(_FEEL_EXCITED_WIDE))],
    "uncertain": [(-1, dict(_DOWN[-1])), (+1, dict(_FEEL_SCRATCH))],
    "sarcastic": [(-1, dict(_DOWN[-1])), (+1, dict(_FEEL_PALM_UP))],
    "clap_open": [(-1, mirror(_FEEL_CLAP_OPEN)),
                  (+1, dict(_FEEL_CLAP_OPEN))],
    "clap_shut": [(-1, mirror(_FEEL_CLAP_SHUT)),
                  (+1, dict(_FEEL_CLAP_SHUT))],
    "sad_slump": [(-1, mirror(_FEEL_SLUMP)), (+1, dict(_FEEL_SLUMP))],
})

# The right hand closes on the staff: below the wrist ball the palm sits on
# the shaft and the fingers run down it, so the wood shows above and below
# the grip. The left arm hangs free, or opens for the Hell Soul summon.
_STAFF_HAND = dict(sho=(626, 302), elb=(664, 484), wri=(690, 650),
                   hand=(696, 688), fingers=(1.0, 0.15))
_HELL_ARM = dict(sho=(398, 302), elb=(320, 376), wri=(282, 330),
                 hand=(268, 300), fingers=(-0.90, -0.42))
POSES.update({
    "staff": [(-1, dict(_DOWN[-1])), (+1, dict(_STAFF_HAND))],
    "hell_soul": [(-1, dict(_HELL_ARM)), (+1, dict(_STAFF_HAND))],
})

# Poses whose raised hand is painted over the head instead of behind it: a
# hand on the cheek or over the mouth is in front of the face. Only the hand
# goes last; its arm stays behind the head, so no tube crosses the face.
POSES_FRONT = {
    "slap_hit": (+1,),
    "shocked": (-1, +1),
}

# hip, thigh middle, knee, calf, ankle - the six points of one leg.
LEGS = [
    dict(side=-1, hip=(462, 660), thigh=(450, 852), knee=(444, 1044),
         calf=(458, 1172), ankle=(442, 1428)),
    dict(side=+1, hip=(562, 660), thigh=(574, 852), knee=(580, 1044),
         calf=(566, 1172), ankle=(582, 1428)),
]

# The torso outline, collar to seat. The waist used to pinch to 70 units a
# side against a 120-unit chest, which read as a wasp waist; it is a normal
# taper now, 86 units at its narrowest, and the belt and pelvis follow it.
TORSO = [
    (512, 240), (476, 248), (434, 262), (404, 288), (384, 318),
    (372, 368), (386, 418), (408, 466), (426, 514), (420, 560),
    (414, 608), (432, 646), (478, 668), (512, 676), (546, 668),
    (592, 646), (610, 608), (604, 560), (598, 514), (616, 466),
    (638, 418), (652, 368), (640, 318), (620, 288), (590, 262),
    (548, 248),
]


# ---------------------------------------------------------------------------
# the figure
# ---------------------------------------------------------------------------

class Figure:
    """One body: muscles, energy veins, armour and a face."""

    def __init__(self, pose="arms_out", with_head=True, expression=None,
                 bow=0.0, tilt=0.0, mouth=None, soul=0.0, soul_seed=7,
                 wear=(), turn=0.0, walk=None):
        self.pose_name = IDLE_REST.get(pose, pose)
        # Hell Soul: 0 draws the ordinary figure; anything higher adds the
        # red halo behind him, the rim light and the front flames. It is a
        # parameter of the figure, not a sticker laid over a finished frame,
        # so the light falls on the coat the way it should.
        self.soul = max(0.0, min(1.5, float(soul or 0.0)))
        self.soul_seed = int(soul_seed or 7)
        # The hat, coat, keychain and staff are tools he can put on or hold,
        # not part of his body. `wear` names the ones this frame uses.
        self.wear = {str(item).strip().lower() for item in (wear or ())}
        self.hat = "hat" in self.wear
        self.coat = "coat" in self.wear
        self.keys = "keys" in self.wear
        self.staff_prop = "staff" in self.wear
        self.speedo = "speedo" in self.wear
        # An explicit mouth shape wins over the expression's own mouth. The
        # per-mood viseme frames use it: same head, same tilt, one different
        # mouth, so the lips can move while the expression stays up.
        self.mouth = mouth
        # Body turn: -1 looks left, +1 looks right. The body narrows like a
        # flat figure rotated about the spine, and the head renderer turns
        # the face by the same yaw, so a three-quarter turn reads from the
        # front-on board.
        self.turn = max(-1.0, min(1.0, float(turn or 0.0)))
        # Walk cycle phase 0..1; None is a standing pose. A phase swaps the
        # arms for the swing and lifts each leg in turn (see _legs).
        self.walk = None if walk is None else float(walk) % 1.0
        self.pose = POSES[pose]
        if self.walk is not None:
            self.pose = [(side, walk_arm(side, self.walk))
                         for side in (-1, 1)]
        # Degrees the head tips about the neck. A tilt is what makes
        # "uncertain" and "sarcastic" read at a glance; the neck stays put,
        # so only the skull turns.
        # 0 = standing, 1 = bent right over. A bow foreshortens the upper
        # body towards the viewer rather than rotating it, which is the only
        # way a bend at the waist reads on a front-on board.
        self.bow = max(0.0, min(1.0, float(bow or 0.0)))
        self.tilt = float(tilt or 0.0)
        self.img = layer()
        self.with_head = with_head
        self.expression = expression

    # -- primitives --------------------------------------------------------

    def part(self, points, radii, brightness=1.0, alpha=255, saturation=1.0,
             tint=None, shade=True):
        poly = tube(points, radii)
        mask = mask_of([poly])
        paint_masked(self.img, mask, brightness=brightness,
                     alpha=alpha, saturation=saturation, tint=tint)
        if shade:
            form_shade(self.img, mask, soft=max(5.0, radii[0] * 0.8),
                       ambient=0.90, relief=0.24, gloss=0.28, shininess=20)
            edge_ao(self.img, mask, radius=1.3, strength=0.30)
        return poly

    def plate(self, points, brightness=0.74, alpha=244, trim=GOLD,
              tint=(STEEL, 0.80), bevel=6.0, lift=(4.0, 8.0)):
        """An armour panel: a solid bolted onto the body, not a cut shape.

        The panel drops a shadow on what it covers, carries a bevel across
        its own surface, and darkens at its edge. The old version drew a
        6 px gold halo and a 2 px gold line around the whole silhouette,
        which is exactly how a paper cut-out is outlined.
        """
        poly = catmull(points, 10, closed=True)
        mask = mask_of([poly])
        cast_shadow(self.img, mask, offset=lift, blur=bevel * 1.3, alpha=120)
        paint_masked(self.img, mask, brightness=brightness, alpha=alpha,
                     tint=tint)
        form_shade(self.img, mask, soft=bevel * 1.6, ambient=0.90,
                   relief=0.22, gloss=0.30, shininess=18)
        edge_ao(self.img, mask, radius=1.6, strength=0.34)
        # One faint highlight along the lit rim only; no closed gold line.
        mid_y = sum(p[1] for p in poly) / len(poly)
        lit = [p for p in poly if p[1] <= mid_y]
        if len(lit) > 2:
            stroke(self.img, lit, 1.1, bright(trim, 0.25) + (85,), blur=1.5)
        return poly

    def rim(self, poly, strength=1.0):
        """Cyan on the left edge, magenta on the right: the light that makes
        limbs separate from each other and from the room behind them.

        Kept as a soft, padded band rather than a 2 px neon line, so it
        reads as light caught on a rounded edge instead of an outline.
        """
        mask = mask_of([poly])
        band = ImageChops.subtract(mask, soft_blur(mask, 2.2 * PX))
        if not band.getbbox():
            return
        mid = (min(p[0] for p in poly) + max(p[0] for p in poly)) / 2.0
        right = ImageChops.multiply(
            band, mask_of([[(mid, -50.0), (2000.0, -50.0),
                            (2000.0, 2000.0), (mid, 2000.0)]]))
        left = ImageChops.subtract(band, right)
        paint_solid(self.img, left, CYAN, int(120 * strength), blur=1.0)
        paint_solid(self.img, right, MAGENTA, int(96 * strength), blur=1.0)

    @staticmethod
    def _spine(points, radii):
        """A dense centre line with the local radius, normal and tangent.

        Every board track is placed on this frame, so the pattern follows
        the limb instead of lying flat on the screen.
        """
        path = catmull(points, 16) if len(points) > 2 else list(points)
        last = len(path) - 1
        frames = []
        for index, (x, y) in enumerate(path):
            nxt = path[min(index + 1, last)]
            prev = path[max(index - 1, 0)]
            dx, dy = nxt[0] - prev[0], nxt[1] - prev[1]
            length = math.hypot(dx, dy) or 1.0
            at = (index / max(1, last)) * (len(radii) - 1)
            lo = min(len(radii) - 2, int(math.floor(at)))
            hi = min(len(radii) - 1, lo + 1)
            radius = radii[lo] + (radii[hi] - radii[lo]) * (at - lo)
            frames.append((x, y, radius, -dy / length, dx / length,
                           dx / length, dy / length))
        return frames

    @staticmethod
    def _at(frames, t, across=0.0, along=0.0):
        """A point on the limb: `t` along it, `across` as a radius fraction."""
        last = len(frames) - 1
        index = min(last, max(0, int(round(t * last))))
        x, y, radius, nx, ny, tx, ty = frames[index]
        return (x + nx * radius * across + tx * along,
                y + ny * radius * across + ty * along)

    def board(self, mask, points, radii, seed=0):
        """Etch a circuit onto a limb: tracks, pads, vias and a chip."""
        frames = self._spine(points, radii)
        rng = random.Random(seed)
        over = layer()

        # Tracks run along the limb and jog to a neighbouring lane at 45
        # degrees, the way a routed board turns a corner.
        for lane in (-0.66, -0.44, -0.20, 0.06, 0.32, 0.56, 0.76):
            start = rng.uniform(0.02, 0.24)
            end = rng.uniform(0.66, 0.98)
            turn = rng.uniform(start + 0.12, max(start + 0.16, end - 0.18))
            shift = rng.choice((-1.0, 1.0)) * rng.uniform(0.10, 0.20)
            other = max(-0.84, min(0.88, lane + shift))
            lead = min(end, turn + 0.10)
            track = [self._at(frames, t, lane)
                     for t in np.linspace(start, turn, 6)]
            track += [self._at(frames, t, lane + (other - lane) * k / 3.0)
                      for k, t in enumerate(np.linspace(turn, lead, 4))]
            track += [self._at(frames, t, other)
                      for t in np.linspace(lead, end, 7)]
            accent = rng.random() < 0.34
            stroke(over, track, 1.0 if accent else 1.6,
                   (TRACK if accent else COPPER) + (205,), blur=0.22)
            for pad in (self._at(frames, start, lane),
                        self._at(frames, end, other)):
                dot(over, pad[0], pad[1], 2.6, BOARD + (235,))
                dot(over, pad[0], pad[1], 1.7, GOLD + (250,))

        # One chip per limb, seated flat on the board with its pins out.
        centre = self._at(frames, 0.52, rng.uniform(-0.22, 0.22))
        last = len(frames) - 1
        index = min(last, max(0, int(0.52 * last)))
        _x, _y, _radius, nx, ny, tx, ty = frames[index]
        half_long, half_wide = 12.5, 7.0
        body = [
            (centre[0] + tx * half_long + nx * half_wide,
             centre[1] + ty * half_long + ny * half_wide),
            (centre[0] - tx * half_long + nx * half_wide,
             centre[1] - ty * half_long + ny * half_wide),
            (centre[0] - tx * half_long - nx * half_wide,
             centre[1] - ty * half_long - ny * half_wide),
            (centre[0] + tx * half_long - nx * half_wide,
             centre[1] + ty * half_long - ny * half_wide),
        ]
        paint_solid(over, mask_of([body]), CHIP, 248)
        stroke(over, body + [body[0]], 0.9, TRACK + (150,), blur=0.2)
        for pin in np.linspace(-0.66, 0.66, 5):
            for side in (-1.0, 1.0):
                spot = (centre[0] + tx * half_long * pin
                        + nx * (half_wide + 2.4) * side,
                        centre[1] + ty * half_long * pin
                        + ny * (half_wide + 2.4) * side)
                dot(over, spot[0], spot[1], 1.5, GOLD + (235,))

        # Sparse vias: a drilled ring with a lit centre.
        for _ in range(6):
            spot = self._at(frames, rng.uniform(0.08, 0.94),
                            rng.uniform(-0.55, 0.62))
            dot(over, spot[0], spot[1], 2.3, BOARD + (225,))
            dot(over, spot[0], spot[1], 1.2, TRACK + (200,))

        # Keep every mark on the board itself, never on the air beside it.
        box = mask.getbbox()
        if not box:
            return
        piece = over.crop(box)
        piece.putalpha(ImageChops.multiply(piece.getchannel("A"),
                                          mask.crop(box)))
        self.img.alpha_composite(piece, (box[0], box[1]))

    def limb(self, points, radii, light=(-1, -1), seed=0):
        """One arm as an armoured circuit board, lit as a round solid.

        A graphite core carries three curved gunmetal shells, with the dark
        core showing at the seams. The circuit tracks are etched over the
        shells so the pattern runs across plates and gaps, then a lane-by-
        lane key light wraps the whole limb into a cylinder and a bright
        ribbon runs down its lit flank.
        """
        core = tube(points, radii)
        mask = mask_of([core])
        cast_shadow(self.img, mask, offset=(6.0, 11.0), blur=9.0, alpha=125)
        paint_solid(self.img, mask, ARM_DARK, 255)
        frames = self._spine(points, radii)
        for index, (t0, t1) in enumerate(((0.03, 0.31), (0.34, 0.63),
                                          (0.66, 0.97))):
            self.arm_plate(frames, t0, t1, seed + index)
        self.board(mask, points, radii, seed=seed)
        # Power rails: the two lit filaments that run the length of the arm.
        for across, color, width in ((-0.50, CYAN, 1.4), (0.46, MAGENTA, 1.2)):
            rail = [self._at(frames, t, across)
                    for t in np.linspace(0.05, 0.97, 20)]
            stroke(self.img, rail, width, color + (140,), blur=0.9)
            stroke(self.img, rail, width * 0.4, (255, 255, 255, 90),
                   blur=0.4)
        wrap_shade(self.img, mask, frames, light=(-0.62, -0.78))
        edge_ao(self.img, mask, radius=2.4, strength=0.44)
        self.rim(core)

    def arm_plate(self, frames, t0, t1, seed=0):
        """One curved armour shell on a limb, with a bevel and rivets."""
        ts = np.linspace(t0, t1, 7)
        prof = (0.62, 0.84, 0.90, 0.91, 0.90, 0.84, 0.62)
        hi = [self._at(frames, t, w) for t, w in zip(ts, prof)]
        lo = [self._at(frames, t, -w)
              for t, w in zip(reversed(ts), reversed(prof))]
        poly = hi + lo
        mk = mask_of([poly])
        cast_shadow(self.img, mk, offset=(2.2, 4.4), blur=3.4, alpha=150,
                    tint=(6, 8, 20))
        paint_solid(self.img, mk, ARM_PLATE, 255)
        form_shade(self.img, mk, soft=8.0, light=(-0.62, -0.78),
                   ambient=0.72, relief=0.46, gloss=0.42, shininess=22)
        edge_ao(self.img, mk, radius=1.4, strength=0.50, tint=(8, 10, 26))
        # The lit lip of the shell, on whichever flank faces the key light.
        last = len(frames) - 1
        mid = min(last, max(0, int(round(((t0 + t1) / 2.0) * last))))
        _x, _y, _r, nx, ny, _tx, _ty = frames[mid]
        edge = hi if nx * -0.62 + ny * -0.78 >= 0 else lo
        stroke(self.img, edge, 1.1, (206, 224, 250, 150), blur=0.7)
        # Two flush rivets at each end of the shell.
        for t in (t0 + (t1 - t0) * 0.12, t1 - (t1 - t0) * 0.12):
            for w in (-0.52, 0.52):
                px, py = self._at(frames, t, w)
                dot(self.img, px, py, 2.2, (10, 14, 30, 235))
                dot(self.img, px, py, 1.4, (126, 142, 174, 255))
                dot(self.img, px, py, 0.6, (246, 250, 255, 240))

    def joint(self, cx, cy, r, angle=0.0, light=(-1.0, -1.0), depth=0.58,
              trim=CYAN, pins=True):
        """A machined ball joint: dark socket, titanium ball, collar, pins."""
        socket = mask_of([ring_points(cx, cy, r * 1.24, r * depth * 1.24,
                                      angle)])
        cast_shadow(self.img, socket, offset=(2.0, 5.0), blur=4.0, alpha=130)
        paint_solid(self.img, socket, (18, 22, 48), 255, blur=1.6)
        form_shade(self.img, socket, soft=4.0, ambient=0.70, relief=0.34,
                   gloss=0.18, shininess=16)
        stroke(self.img, ring_points(cx, cy, r * 1.22, r * depth * 1.22,
                                     angle), 1.6, bright(trim, 0.15) + (85,),
               blur=0.8, closed=True)
        # `ellipse_box` is two corners, not an outline: a polygon through
        # it is a line, so the titanium ball must be a ring of points.
        ball = mask_of([ring_points(cx, cy, r, r, samples=64)])
        paint_solid(self.img, ball, (104, 118, 150), 255)
        form_shade(self.img, ball, soft=5.4, light=light, ambient=0.44,
                   relief=0.62, gloss=0.42, shininess=34)
        edge_ao(self.img, ball, radius=1.6, strength=0.46, tint=(8, 10, 28))
        # Shadow away from the key, cool bounce light, then a small specular.
        dot(self.img, cx - light[0] * r * 0.32, cy - light[1] * r * 0.32,
            r * 0.76, (14, 18, 50, 88), blur=r * 0.28)
        dot(self.img, cx - light[0] * r * 0.30, cy - light[1] * r * 0.34,
            r * 0.44, (110, 180, 235, 52), blur=r * 0.24)
        dot(self.img, cx + light[0] * r * 0.36, cy + light[1] * r * 0.38,
            r * 0.34, (240, 248, 255, 86), blur=r * 0.20)
        dot(self.img, cx + light[0] * r * 0.42, cy + light[1] * r * 0.42,
            r * 0.11, (255, 255, 255, 220), blur=0.5)
        stroke(self.img, ring_points(cx, cy, r * 0.99, r * depth * 0.99,
                                     angle), 1.6,
               bright(trim, 0.25) + (150,), blur=0.7, closed=True)
        stroke(self.img, ring_points(cx, cy, r * 0.86, r * depth * 0.86,
                                     angle), 0.8, (14, 18, 40, 110),
               blur=0.6, closed=True)
        stroke(self.img, ring_points(cx, cy, r * 0.62, r * depth * 0.62,
                                     angle), 1.0, (255, 255, 255, 70),
               blur=0.9, closed=True)
        if pins:
            for s in (-1, 1):
                px = cx + math.cos(angle) * s * r * 1.02
                py = cy + math.sin(angle) * s * r * 1.02
                dot(self.img, px, py, r * 0.20, (30, 34, 70, 220))
                dot(self.img, px, py, r * 0.13, GOLD + (240,))
                dot(self.img, px, py, r * 0.06, (255, 255, 255, 240))

    def piston(self, a, b, radius=6.0, trim=CYAN):
        """A hydraulic strut: dark sleeve with a lit rod down its length."""
        paint_masked(self.img, mask_of([tube([a, b],
                                            [radius, radius * 0.82])]),
                     brightness=0.44, alpha=250, tint=((14, 20, 58), 0.5))
        stroke(self.img, [a, b], radius * 0.45, bright(trim, 0.3) + (170,),
               blur=0.9)
        mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        dot(self.img, mid[0], mid[1], radius * 0.52, (255, 255, 255, 120))

    def wrist_link(self, joints, side):
        """The steel wrist column between the wrist ball and the palm.

        Some poses put the hand far from the wrist: a slap or a shocked
        face holds the palm at the cheek while the arm stays down. This
        column starts under the wrist ball and ends under the palm plate,
        so the hand is attached in every pose. It is built as a short
        mechanical wrist: a graphite sleeve, ribbed rings, a cyan tendon
        line and a lit cuff where it meets the hand.
        """
        hx, hy = joints["hand"]
        wx, wy = joints["wri"]
        scale = float(joints.get("hand_scale", 1.0))
        dx, dy = hx - wx, hy - wy
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        nx, ny = -uy, ux

        def at(t, across=0.0):
            return (wx + dx * t + nx * across * scale,
                    wy + dy * t + ny * across * scale)

        # The sleeve: tapered graphite column, wider at the palm.
        self.part([at(0.0), at(0.5), at(1.0)],
                  [9.5 * scale, 11.0 * scale, 13.5 * scale],
                  brightness=0.54, saturation=0.14,
                  tint=((44, 58, 94), 0.92))
        # Rib rings: dark groove with a lit lip on the key-light side.
        for t in (0.30, 0.44, 0.58):
            w = (11.2 + 2.0 * t) * scale
            stroke(self.img, [at(t, -w * 0.84), at(t, 0.0),
                              at(t, w * 0.84)],
                   max(0.8, 1.7 * scale), (10, 14, 34, 155), blur=0.8)
            stroke(self.img, [at(t - 0.02, -w * 0.76), at(t - 0.02, 0.0),
                              at(t - 0.02, w * 0.76)],
                   max(0.5, 0.9 * scale), (184, 206, 240, 105), blur=0.6)
        # Tendon lines down both flanks: one lit, one in shadow.
        start, end = at(0.08), at(0.94)
        stroke(self.img,
               [(start[0] + nx * 3.6 * scale, start[1] + ny * 3.6 * scale),
                (end[0] + nx * 5.2 * scale, end[1] + ny * 5.2 * scale)],
               1.4, CYAN + (165,), blur=0.7)
        stroke(self.img,
               [(start[0] - nx * 3.6 * scale, start[1] - ny * 3.6 * scale),
                (end[0] - nx * 5.2 * scale, end[1] - ny * 5.2 * scale)],
               0.9, MAGENTA + (105,), blur=0.8)
        # A lit cuff ring where the sleeve meets the palm.
        cuff = at(0.88)
        stroke(self.img, ring_points(cuff[0], cuff[1], 15.0 * scale,
                                     5.2 * scale, math.atan2(uy, ux)
                                     + math.pi / 2),
               max(0.8, 2.0 * scale), (176, 198, 236, 160), blur=0.7,
               closed=True)

    def hand(self, joints, side):
        """A machined hand, built outward from the wrist.

        A ribbed wrist cuff runs out of the wrist ball into a contoured
        gunmetal palm with a raised back plate, a lit power seam and flush
        bolts. Four articulated fingers and an opposed thumb grow from the
        palm edge: each finger is two tapered titanium phalanges with a
        pinned knuckle between them, fanned and curled a little so the hand
        reads as a hand instead of a row of pins.
        """
        hx, hy = joints["hand"]
        fx, fy = joints["fingers"]
        # A hand held up at the face is drawn a little smaller, or it reads
        # as a glove bigger than the head it is beside.
        scale = float(joints.get("hand_scale", 1.0))
        base = math.atan2(fy, fx)
        out = (math.cos(base), math.sin(base))
        across = (-out[1], out[0])
        key = (-0.62, -0.78)

        def pt(fwd, sd=0.0):
            return (hx + (out[0] * fwd + across[0] * sd) * scale,
                    hy + (out[1] * fwd + across[1] * sd) * scale)

        def seg(a, b, r0, r1, tone=(122, 140, 176), ambient=0.58,
                relief=0.58):
            """One rounded steel phalanx from a to b."""
            mk = mask_of([tube([a, b], [r0 * scale, r1 * scale])])
            cast_shadow(self.img, mk, offset=(1.6 * scale, 3.2 * scale),
                        blur=2.8 * scale, alpha=135, tint=(8, 10, 26))
            paint_solid(self.img, mk, tone, 255)
            form_shade(self.img, mk, soft=5.0 * scale, light=key,
                       ambient=ambient, relief=relief, gloss=0.46,
                       shininess=24)
            edge_ao(self.img, mk, radius=1.2 * scale, strength=0.44,
                    tint=(10, 14, 36))
            # A crisp highlight along the flank that faces the key light.
            ddx, ddy = b[0] - a[0], b[1] - a[1]
            ln = math.hypot(ddx, ddy) or 1.0
            nx, ny = -ddy / ln, ddx / ln
            if nx * key[0] + ny * key[1] < 0:
                nx, ny = -nx, -ny
            stroke(self.img,
                   [(a[0] + nx * r0 * 0.46 * scale,
                     a[1] + ny * r0 * 0.46 * scale),
                    (b[0] + nx * r1 * 0.46 * scale,
                     b[1] + ny * r1 * 0.46 * scale)],
                   max(0.7, 1.15 * scale), (244, 250, 255, 145),
                   blur=0.65 * scale)

        def hinge(c, r, pin=True):
            """A pinned joint: dark socket, steel ball, bright pin."""
            dot(self.img, c[0] + 0.7 * scale, c[1] + 1.6 * scale,
                r * 1.18 * scale, (6, 8, 22, 145), blur=r * 0.46 * scale)
            dot(self.img, c[0], c[1], r * scale, (14, 18, 42, 255))
            dot(self.img, c[0], c[1], r * 0.76 * scale,
                (108, 124, 158, 255))
            dot(self.img, c[0] - 0.18 * r * scale, c[1] - 0.20 * r * scale,
                r * 0.40 * scale, (200, 216, 240, 170),
                blur=r * 0.20 * scale)
            dot(self.img, c[0] - 0.26 * r * scale, c[1] - 0.28 * r * scale,
                r * 0.13 * scale, (255, 255, 255, 235))
            if pin:
                dot(self.img, c[0], c[1], r * 0.22 * scale,
                    dark(GOLD, 0.18) + (255,))
                dot(self.img, c[0] - 0.07 * r * scale,
                    c[1] - 0.07 * r * scale, r * 0.08 * scale,
                    (255, 246, 214, 225))

        def tip(c, r):
            """A rounded fingertip cap."""
            dot(self.img, c[0] + 0.6 * scale, c[1] + 1.5 * scale,
                r * 1.26 * scale, (6, 8, 22, 170), blur=r * 0.5 * scale)
            dot(self.img, c[0], c[1], r * 1.06 * scale, (18, 24, 50, 255))
            dot(self.img, c[0], c[1], r * 0.90 * scale, (140, 158, 192, 255))
            dot(self.img, c[0] - r * 0.24 * scale, c[1] - r * 0.26 * scale,
                r * 0.44 * scale, (224, 234, 250, 180),
                blur=r * 0.22 * scale)
            dot(self.img, c[0] - r * 0.30 * scale, c[1] - r * 0.32 * scale,
                r * 0.16 * scale, (255, 255, 255, 245))

        # ---- wrist cuff ----------------------------------------------------
        # The cuff follows the real wrist direction, not the finger direction:
        # in poses like the open hand the wrist column arrives at an angle to
        # the palm, and a cuff fixed to the palm would stick out into the air.
        wx, wy = joints["wri"]
        ax, ay = wx - hx, wy - hy
        ad = math.hypot(ax, ay) or 1.0
        ux, uy = ax / ad, ay / ad
        far = min(ad * 0.82, 40.0 * scale)
        near = min(far - 6.0 * scale, 24.0 * scale)
        if near >= 3.0 * scale and far - near >= 6.0 * scale:
            seg((hx + ux * far, hy + uy * far),
                (hx + ux * near, hy + uy * near),
                13.2, 15.4, tone=(72, 86, 122), ambient=0.58, relief=0.50)
            px, py = -uy, ux
            for t in (0.30, 0.66):
                fwd = far + (near - far) * t
                cx_, cy_ = hx + ux * fwd, hy + uy * fwd
                w = (13.2 + 2.2 * t) * scale
                stroke(self.img,
                       [(cx_ - px * w * 0.82, cy_ - py * w * 0.82),
                        (cx_, cy_),
                        (cx_ + px * w * 0.82, cy_ + py * w * 0.82)],
                       max(0.8, 1.6 * scale), (10, 14, 34, 150),
                       blur=0.6 * scale)
                stroke(self.img,
                       [(cx_ - px * w * 0.72 - ux * 1.2 * scale,
                         cy_ - py * w * 0.72 - uy * 1.2 * scale),
                        (cx_ - ux * 1.2 * scale, cy_ - uy * 1.2 * scale),
                        (cx_ + px * w * 0.72 - ux * 1.2 * scale,
                         cy_ + py * w * 0.72 - uy * 1.2 * scale)],
                       max(0.5, 0.9 * scale), (188, 208, 242, 100),
                       blur=0.5 * scale)

        # ---- four fingers --------------------------------------------------
        # Offsets run from the index (on the thumb side) to the little finger.
        offsets = (side * 12.0, side * 4.0, -side * 4.0, -side * 12.0)
        splay = (0.17, 0.04, -0.05, -0.18)
        prox = (25.0, 29.0, 27.0, 21.0)
        dist = (22.0, 25.0, 23.0, 19.0)
        radii = ((4.8, 4.2, 4.0, 3.1), (5.1, 4.4, 4.2, 3.2),
                 (4.9, 4.2, 4.0, 3.1), (4.3, 3.7, 3.5, 2.8))
        curls = (0.06, 0.0, -0.05, -0.09)
        knees = []
        for i in range(4):
            ang = base + side * splay[i]
            ang2 = ang + side * curls[i]
            k = pt(20.0, offsets[i])
            m = (k[0] + math.cos(ang) * prox[i] * scale,
                 k[1] + math.sin(ang) * prox[i] * scale)
            t = (m[0] + math.cos(ang2) * dist[i] * scale,
                 m[1] + math.sin(ang2) * dist[i] * scale)
            r0, r1, r2, r3 = radii[i]
            seg(k, m, r0, r1)
            seg(m, t, r2, r3, tone=(130, 148, 184))
            hinge(m, r1 * 0.94, pin=True)
            tip(t, r3)
            knees.append((k, r0))

        # ---- palm ----------------------------------------------------------
        outline = [(-26.0, 0.0), (-24.0, -11.0), (-20.0, -15.5),
                   (-8.0, -17.5), (6.0, -18.0), (18.0, -16.0),
                   (23.0, -11.0), (24.5, 0.0), (23.0, 11.0),
                   (18.0, 16.0), (6.0, 18.0), (-8.0, 17.5),
                   (-20.0, 15.5), (-24.0, 11.0)]
        palm_poly = catmull([pt(a, b) for a, b in outline], 8, closed=True)
        palm_mk = mask_of([palm_poly])
        cast_shadow(self.img, palm_mk, offset=(3.0 * scale, 6.5 * scale),
                    blur=5.5 * scale, alpha=140, tint=(8, 10, 26))
        paint_solid(self.img, palm_mk, (100, 118, 154), 255)
        form_shade(self.img, palm_mk, soft=9.5 * scale, light=key,
                   ambient=0.58, relief=0.52, gloss=0.34, shininess=20)
        edge_ao(self.img, palm_mk, radius=1.8 * scale, strength=0.46,
                tint=(10, 14, 36))
        # Raised back plate, inset from the rim.
        plate_pts = [(-18.0, -9.0), (-7.0, -12.0), (6.0, -12.5),
                     (16.0, -10.0), (19.0, 0.0), (16.0, 10.0),
                     (6.0, 12.5), (-7.0, 12.0), (-18.0, 9.0), (-20.5, 0.0)]
        inner_poly = catmull([pt(a, b) for a, b in plate_pts], 8,
                             closed=True)
        inner_mk = mask_of([inner_poly])
        cast_shadow(self.img, inner_mk, offset=(1.4 * scale, 2.8 * scale),
                    blur=2.2 * scale, alpha=120, tint=(6, 8, 22))
        paint_solid(self.img, inner_mk, (130, 148, 184), 255)
        form_shade(self.img, inner_mk, soft=6.5 * scale, light=key,
                   ambient=0.64, relief=0.48, gloss=0.42, shininess=22)
        edge_ao(self.img, inner_mk, radius=1.3 * scale, strength=0.40,
                tint=(12, 16, 40))
        stroke(self.img, inner_poly + [inner_poly[0]], max(0.7, 1.0 * scale),
               (214, 228, 250, 120), blur=0.7 * scale)
        # Engraved seam down the back of the hand and a lit power line.
        stroke(self.img, [pt(-12.0, 0.0), pt(12.0, 0.0)],
               max(0.9, 2.8 * scale), (10, 14, 34, 200), blur=0.7 * scale)
        stroke(self.img, [pt(-8.5, 0.0), pt(10.0, 0.0)],
               max(0.6, 1.6 * scale), bright(CYAN, 0.12) + (220,),
               blur=0.8 * scale)
        stroke(self.img, [pt(-6.0, 0.0), pt(8.0, 0.0)],
               max(0.35, 0.7 * scale), (246, 252, 255, 230),
               blur=0.3 * scale)
        # Two short grooves across the heel of the palm.
        for fwd, span in ((-25.0, 8.5), (-14.5, 12.0)):
            stroke(self.img, [pt(fwd, -span), pt(fwd - 1.4, 0.0),
                              pt(fwd, span)], max(0.7, 1.1 * scale),
                   (12, 16, 38, 140), blur=0.7 * scale)
        # Flush bolts on the raised plate.
        for fwd, sd in ((-13.0, -8.2), (-13.0, 8.2), (12.5, -8.6),
                        (12.5, 8.6)):
            c = pt(fwd, sd)
            dot(self.img, c[0], c[1], 2.1 * scale, (10, 14, 34, 240))
            dot(self.img, c[0], c[1], 1.4 * scale, dark(GOLD, 0.10) + (255,))
            dot(self.img, c[0] - 0.4 * scale, c[1] - 0.4 * scale,
                0.55 * scale, (255, 246, 214, 240))

        # ---- knuckle guard and knuckles ------------------------------------
        stroke(self.img, [pt(18.0, min(offsets)), pt(18.0, max(offsets))],
               max(1.2, 8.4 * scale), (28, 36, 64, 235), blur=0.8 * scale)
        stroke(self.img, [pt(16.8, min(offsets) * 0.86),
                          pt(16.8, max(offsets) * 0.86)],
               max(0.6, 1.3 * scale), (170, 190, 226, 120),
               blur=0.7 * scale)
        for k, r0 in knees:
            hinge(k, r0 * 0.86, pin=False)

        # ---- thumb ---------------------------------------------------------
        # The thenar mound at the base of the thumb, then two phalanges in
        # opposition, splayed away from the fingers and bent at the joint.
        seg(pt(-12.0, side * 6.5), pt(0.0, side * 14.0), 9.8, 8.2,
            tone=(96, 114, 150), ambient=0.60, relief=0.50)
        tb = pt(1.0, side * 15.0)
        t_ang = base + side * 0.86
        t_mid = (tb[0] + math.cos(t_ang) * 14.0 * scale,
                 tb[1] + math.sin(t_ang) * 14.0 * scale)
        seg(tb, t_mid, 5.9, 4.8, tone=(122, 140, 176))
        hinge(tb, 5.1, pin=False)
        t_ang2 = base + side * 0.56
        t_tip = (t_mid[0] + math.cos(t_ang2) * 11.5 * scale,
                 t_mid[1] + math.sin(t_ang2) * 11.5 * scale)
        seg(t_mid, t_tip, 4.7, 3.6, tone=(132, 150, 186))
        hinge(t_mid, 4.6, pin=True)
        tip(t_tip, 3.4)

    def board_seed(self, side):
        """A stable per-arm seed: a frame always redraws the same board."""
        return (sum(ord(c) for c in self.pose_name) * 17
                + (side + 2) * 101 + 7)

    def shoulder_plate(self, side, sx, sy):
        """A bolted socket plate on the side of the shoulder.

        It lies on the slope of the deltoid, top end inboard and bottom end
        outboard, so it is a plate on the side, not a coin on the front.
        The ball and the arm are painted over it.
        """
        ang = -side * 0.45
        cx = sx + side * 2.0
        cy = sy + 22.0
        plate = mask_of([ring_points(cx, cy, 25.0, 35.0, ang)])
        cast_shadow(self.img, plate, offset=(side * 3.0, 9.0), blur=9.0,
                    alpha=115, tint=(40, 22, 30))
        paint_solid(self.img, plate, (112, 122, 148), 255, blur=1.0)
        form_shade(self.img, plate, soft=12.0, ambient=0.70, relief=0.32,
                   gloss=0.24, shininess=18)
        edge_ao(self.img, plate, radius=1.8, strength=0.42, tint=(14, 16, 34))
        stroke(self.img, ring_points(cx, cy, 22.5, 32.5, ang), 2.6,
               (152, 164, 188, 235), blur=0.9, closed=True)
        stroke(self.img, ring_points(cx, cy, 22.5, 32.5, ang), 1.0,
               (238, 246, 255, 150), blur=0.5, closed=True)
        # A soft key light on the face of the plate.
        dot(self.img, cx - 14, cy - 18, 13, (170, 182, 206, 55), blur=8)
        # The cup, sunk into the plate.
        cup = ring_points(cx, cy + 1.0, 17.0, 26.0, ang)
        paint_solid(self.img, mask_of([cup]), (12, 16, 34), 255, blur=1.0)
        stroke(self.img, cup, 1.4, (30, 38, 64, 225), blur=0.8, closed=True)
        dot(self.img, cx + math.cos(ang - math.pi / 2) * 9,
            cy + math.sin(ang - math.pi / 2) * 16, 15,
            (6, 8, 20, 155), blur=6)
        # Four bolts on the face of the plate.
        for deg in (45, 135, 225, 315):
            a = math.radians(deg)
            px = (cx + math.cos(a) * 21.0 * math.cos(ang)
                  - math.sin(a) * 30.0 * math.sin(ang))
            py = (cy + math.cos(a) * 21.0 * math.sin(ang)
                  + math.sin(a) * 30.0 * math.cos(ang))
            dot(self.img, px, py, 2.2, (20, 24, 48, 240))
            dot(self.img, px, py, 1.4, GOLD + (245,))
            dot(self.img, px, py, 0.7, (255, 255, 255, 230))

    def shoulder_ball(self, side, sx, sy):
        """The titanium head of the arm, seated in the shoulder cup."""
        bx = sx + side * 2.0
        by = sy + 22.0
        r = 22.0
        ball = mask_of([ring_points(bx, by, r, r, samples=48)])
        cast_shadow(self.img, ball, offset=(4.0, 9.0), blur=6.0,
                    alpha=110, tint=(24, 14, 30))
        paint_solid(self.img, ball, (150, 164, 192), 255)
        form_shade(self.img, ball, soft=7.0, light=(-1.0, -0.9),
                   ambient=0.48, relief=0.58, gloss=0.50, shininess=26)
        # A sphere ends in a terminator, not a drawn outline.
        edge_ao(self.img, ball, radius=1.6, strength=0.38, tint=(18, 22, 46))
        # Light bounced off the chest lifts the lower/inboard edge.
        dot(self.img, bx - side * r * 0.30, by + r * 0.46, r * 0.52,
            (150, 180, 225, 70), blur=r * 0.26)
        dot(self.img, bx - 7.0, by - 8.0, 3.8, (255, 255, 255, 235), blur=1.3)
        dot(self.img, bx - 4.0, by - 11.0, 1.9, (255, 255, 255, 255), blur=0.6)

    def arm(self, side, joints):
        """The full arm under the shirt: shoulder ball to wrist."""
        sx, sy = joints["sho"]
        ex, ey = joints["elb"]
        # The arm pivots on the ball, so a raised arm still comes out of
        # the socket. The tube's flat end starts inside the ball; the ball
        # and plate are painted over the sleeve in _upper.
        root = (sx + side * 2, sy + 22)

        def along(t):
            return (root[0] + (ex - root[0]) * t,
                    root[1] + (ey - root[1]) * t)

        # Deltoid, bicep belly and the taper into the elbow: an arm has a
        # profile, not one even tube.
        self.limb([root, along(0.26), along(0.54), along(0.84),
                   joints["elb"], joints["wri"]],
                  [26, 33, 35, 30, 26, 18], seed=self.board_seed(side))

    def forearm(self, side, joints, hand=True):
        """The lower arm, painted over the shirt and the chest parts."""
        ex, ey = joints["elb"]
        wx, wy = joints["wri"]
        dx, dy = wx - ex, wy - ey
        # Brachioradialis bulge below the elbow, tapering to a slim wrist.
        p1 = (ex + dx * 0.24, ey + dy * 0.20)
        p2 = (ex + dx * 0.56, ey + dy * 0.58)
        p3 = (ex + dx * 0.86, ey + dy * 0.88)
        self.limb([joints["elb"], p1, p2, p3, joints["wri"]],
                  [26, 32, 28, 22, 17], seed=self.board_seed(side))
        elbow_axis = math.atan2(wy - ey, wx - ex) + math.pi / 2
        self.joint(ex, ey, 24, angle=elbow_axis, depth=0.80)
        # The wrist column goes under the ball and under the palm, so the
        # three parts read as one arm instead of a ball beside a hand.
        if hand:
            self.wrist_link(joints, side)
        self.joint(wx, wy, 15.5, angle=elbow_axis, depth=0.88, trim=MAGENTA)
        if hand:
            self.hand(joints, side)

    def foot(self, leg):
        ax, ay = leg["ankle"]
        out = leg["side"]
        # Boot: dark leather over the ankle, a low heel, a lit toe cap.
        # Every point is relative to the ankle, so a lifted foot in the
        # walk cycle carries its boot with it instead of staying on the
        # floor.
        poly = tube([(ax - out * 10, ay + 10), (ax + out * 14, ay + 40),
                     (ax + out * 22, ay + 60), (ax + out * 2, ay + 74)],
                    [24, 32, 24, 13])
        boot = mask_of([poly])
        cast_shadow(self.img, boot, offset=(3.0, 7.0), blur=7.0, alpha=105)
        paint_masked(self.img, boot, brightness=0.92, alpha=252,
                     tint=((40, 24, 30), 0.90))
        form_shade(self.img, boot, soft=12.0, ambient=0.50, gloss=0.26,
                   shininess=18)
        edge_ao(self.img, boot, radius=1.8, strength=0.36)
        stroke(self.img, poly + [poly[0]], 1.2, (150, 96, 92, 90), blur=1.6)
        # Sole and heel, and the sheen on the toe.
        stroke(self.img, [(ax - out * 8, ay + 72), (ax + out * 20, ay + 62)],
               3.0, (28, 18, 22, 235), blur=0.8)
        dot(self.img, ax + out * 8, ay + 42, 5.0,
            (210, 150, 140, 40), blur=4)

    def staff(self):
        """A wooden staff with a carved snake coiled up the shaft.

        The shaft stands just outside the right arm, so the sleeve and the
        hand pass in front of it. The snake is cut in relief: four front
        turns of a thick raised band, then a neck and a head in profile
        that faces back towards him. Nothing here is straight: a real staff
        is a branch, and the carving follows the bend.
        """
        cx = 700.0
        spine = [(cx - 2, 1512), (cx + 5, 1262), (cx - 5, 1012),
                 (cx + 4, 762), (cx - 2, 512), (cx, 292)]
        radii = [16, 15, 14, 13.5, 13, 12]
        poly = tube(spine, radii)
        mask = mask_of([poly])
        cast_shadow(self.img, mask, offset=(7.0, 11.0), blur=9.0,
                    alpha=95, tint=(14, 8, 12))
        paint_solid(self.img, mask, (70, 40, 21), 255)
        form_shade(self.img, mask, soft=13.0, ambient=0.58, relief=0.54,
                   gloss=0.16, shininess=12)
        edge_ao(self.img, mask, radius=1.8, strength=0.44, tint=(20, 8, 4))
        frames = self._spine(spine, radii)
        grain = random.Random(17)
        for _ in range(11):
            lane = grain.uniform(-0.64, 0.64)
            line = [self._at(frames, t, lane)
                    for t in np.linspace(0.02, 0.98, 14)]
            stroke(self.img, line, grain.uniform(0.8, 1.7),
                   WOOD_DARK + (130,), blur=0.6)
        for _ in range(5):
            lane = grain.uniform(-0.50, 0.50)
            line = [self._at(frames, t, lane)
                    for t in np.linspace(0.04, 0.96, 10)]
            stroke(self.img, line, grain.uniform(0.5, 0.9),
                   (176, 118, 66, 90), blur=0.5)
        # Brass ferrules cap the foot and collar the neck.
        for fy in (1498, 314):
            ferrule = mask_of([ring_points(cx, fy, 17.0, 6.5, samples=30)])
            paint_solid(self.img, ferrule, BRASS, 250)
            form_shade(self.img, ferrule, soft=3.0, ambient=0.52,
                       relief=0.46, gloss=0.60, shininess=26)
            stroke(self.img, ring_points(cx, fy - 1.5, 16.0, 5.6,
                                         samples=30), 0.9,
                   (255, 238, 190, 150), blur=0.5, closed=True)
        # The snake: four front turns rising round the shaft. Only the half
        # of each turn that faces the viewer is cut; the rest is inside the
        # wood, which is what makes the relief read. The top turn stops at
        # the ferrule, where the neck leaves the wood.
        turn_h = 282.0
        for turn in range(4):
            start_y = 1438.0 - turn * turn_h
            arc = []
            for step in range(24):
                u = step / 23.0
                angle = -math.pi / 2 + math.pi * u
                arc.append((cx + math.sin(angle) * 15.0,
                            start_y - u * turn_h))
            stroke(self.img, arc, 11.0, (16, 6, 2, 185), blur=2.4)
            stroke(self.img, arc, 8.6, (128, 78, 38, 255), blur=0.8)
            stroke(self.img, [(x, y - 2.4) for x, y in arc], 2.6,
                   (206, 148, 84, 210), blur=0.6)
            # Scales cut across the raised band: a dark cut and a lit lip.
            for step in range(1, 23, 2):
                x, y = arc[step]
                stroke(self.img, [(x - 4.8, y - 2.2), (x, y),
                                  (x + 4.2, y + 2.2)], 1.0,
                       (54, 26, 10, 190), blur=0.4)
                stroke(self.img, [(x - 4.0, y - 2.8), (x, y - 0.8),
                                  (x + 3.4, y + 1.4)], 0.6,
                       (188, 128, 70, 125), blur=0.3)
        # The neck leaves the top of the shaft as one carved piece.
        neck = mask_of([catmull([(692, 316), (700, 296), (706, 276),
                                 (716, 272), (714, 298), (706, 316)],
                                8, closed=True)])
        paint_solid(self.img, neck, (128, 78, 38), 255)
        form_shade(self.img, neck, soft=5.0, ambient=0.62, relief=0.40,
                   gloss=0.16, shininess=14)
        edge_ao(self.img, neck, radius=1.0, strength=0.36, tint=(22, 8, 2))
        # The head in profile, facing left. Two jaws with a dark mouth
        # between them and one red gem for the eye: a single blob with a
        # snout read as a bird, and a front-on head read as a knob.
        skull = catmull([(716, 278), (712, 258), (704, 242), (694, 234),
                         (680, 232), (666, 238), (656, 244), (651, 250),
                         (658, 253), (674, 249), (686, 253), (696, 261),
                         (704, 272)], 8, closed=True)
        smask = mask_of([skull])
        cast_shadow(self.img, smask, offset=(2.0, 6.0), blur=5.0, alpha=120)
        paint_solid(self.img, smask, (132, 80, 40), 255)
        form_shade(self.img, smask, soft=7.0, ambient=0.64, relief=0.46,
                   gloss=0.22, shininess=16)
        edge_ao(self.img, smask, radius=1.3, strength=0.44, tint=(24, 8, 2))
        # The lower jaw, hanging open at the snout.
        jaw = catmull([(658, 258), (674, 263), (690, 270), (700, 276),
                       (690, 280), (672, 276), (660, 268)], 8, closed=True)
        jmask = mask_of([jaw])
        paint_solid(self.img, jmask, (112, 66, 32), 255)
        edge_ao(self.img, jmask, radius=0.8, strength=0.36, tint=(18, 6, 2))
        # The mouth: a dark gap and two ivory fangs.
        stroke(self.img, [(654, 255), (672, 258), (688, 264), (700, 273)],
               3.0, (24, 6, 4, 235), blur=0.8)
        stroke(self.img, [(656, 257), (672, 260), (688, 266)], 1.0,
               (196, 70, 54, 170), blur=0.6)
        for fx, fy in ((660, 259), (668, 261)):
            stroke(self.img, [(fx, fy), (fx + 0.8, fy + 6.0)], 1.5,
                   (238, 228, 204, 230), blur=0.4)
        # A carved socket, then the ember in it.
        dot(self.img, 686, 248, 5.6, (34, 14, 6, 255))
        dot(self.img, 686, 248, 3.4, (255, 92, 42, 235))
        dot(self.img, 686, 248, 1.4, (255, 236, 184, 245))
        stroke(self.img, [(678, 241), (686, 239), (694, 243)], 1.4,
               (58, 28, 10, 180), blur=0.8)
        dot(self.img, 657, 246, 1.4, (38, 16, 6, 230))
        # Scale rows on the skull, cut into the wood.
        for row in range(3):
            sy = 242 + row * 6
            stroke(self.img, [(694 - row * 2, sy), (690 - row * 2, sy + 2),
                              (686 - row * 2, sy + 1)], 0.8,
                   (62, 30, 12, 150), blur=0.4)
        # The tongue, forked, flicking out of the open mouth.
        stroke(self.img, [(652, 256), (642, 253)], 1.6,
               (150, 26, 22, 215), blur=0.5)
        stroke(self.img, [(646, 255), (638, 251)], 1.1,
               (150, 26, 22, 195), blur=0.4)
        stroke(self.img, [(646, 255), (637, 259)], 1.1,
               (150, 26, 22, 195), blur=0.4)

    # -- the body ----------------------------------------------------------

    def draw(self):
        if not self.soul:
            self._draw_body()
            return self.img
        # The aura has to sit behind the body, so the figure is drawn on
        # its own layer, the halo goes down first, and the body is laid over
        # it. The front pass then puts the rim light, the ring and the
        # embers on top, where the eye expects the near half of the light.
        under = self.img
        self.img = layer()
        self._draw_body()
        figure = self.img
        self.img = under
        hell_soul_back(self.img, figure, self.soul, self.soul_seed)
        self.img.alpha_composite(figure)
        hell_soul_front(self.img, figure, self.soul, self.soul_seed)
        return self.img

    def _draw_body(self):
        if self.turn:
            # A turn moves the whole body, so legs, torso and arms are
            # painted on one layer and narrowed together about the spine.
            real = self.img
            self.img = layer()
            self._ground()
            self._upper()
            body = self.img
            self.img = real
            self._turn(body)
        elif self.bow:
            self._ground()
            # The upper body goes into its own layer, is foreshortened
            # towards the viewer about the hips, and is composited back
            # before the head is set down on the shortened neck.
            real = self.img
            self.img = layer()
            self._upper()
            upper = self.img
            self.img = real
            self._bend(upper)
        elif self.walk is not None:
            # The legs stay on the floor; the upper body rides a little up
            # on each passing stride.
            self._ground()
            real = self.img
            self.img = layer()
            self._upper()
            upper = self.img
            self.img = real
            rise = 5.0 * abs(math.sin(2.0 * math.pi * self.walk))
            self.img.alpha_composite(upper, (0, int(-rise * PX)))
        else:
            self._ground()
            self._upper()
        # One light over the whole body before the head goes on: the head
        # carries its own copy of the same grade, so every head overlay matches
        # the base head pixel for pixel.
        self.img = finish_layer(self.img)
        self._head()

    def _legs(self):
        """The two legs, posed for the current walk phase if any."""
        if self.walk is None:
            return LEGS
        wave = math.sin(2.0 * math.pi * self.walk)
        posed_legs = []
        for leg in LEGS:
            side = leg["side"]
            # The left leg lifts on the first half stride, the right on the
            # second: one foot always bears weight.
            lift = max(0.0, wave * (-side))
            if lift <= 0.0:
                posed_legs.append(leg)
                continue
            lift = lift * lift * (3.0 - 2.0 * lift)
            posed = dict(leg)
            tx, ty = leg["thigh"]
            kx, ky = leg["knee"]
            cx, cy = leg["calf"]
            ax, ay = leg["ankle"]
            posed["thigh"] = (tx + side * 5.0 * lift, ty - 16.0 * lift)
            posed["knee"] = (kx + side * 15.0 * lift, ky - 48.0 * lift)
            posed["calf"] = (cx + side * 11.0 * lift, cy - 50.0 * lift)
            posed["ankle"] = (ax + side * 3.0 * lift, ay - 86.0 * lift)
            posed_legs.append(posed)
        return posed_legs

    def _ground(self):
        """Aura, legs and pelvis: everything below the waist."""
        # Contact shadow on the floor: the boots stand on something.
        floor = layer()
        ImageDraw.Draw(floor).ellipse(
            scale_points(ellipse_box(512, 1500, 150, 20)),
            fill=(6, 4, 12, 88))
        self.img.alpha_composite(soft_blur(floor, 15 * PX))
        # Aura: the whole figure breathes light into the room behind it.
        aura = mask_of([catmull([(x + (x - 512) * 0.12, y) for x, y in TORSO],
                                10, closed=True)])
        add_glow(self.img, aura, 95, CYAN, 0.42)
        add_glow(self.img, aura, 150, MAGENTA, 0.22)

        # Empty sky behind the legs gets the same faint light.
        legs = self._legs()
        leg_glow = mask_of([tube([leg["hip"], leg["knee"], leg["ankle"]],
                                 [70, 50, 30]) for leg in legs])
        add_glow(self.img, leg_glow, 60, VIOLET, 0.20)

        # ---- legs -----------------------------------------------------
        # Trousers, not armour: the shirt covers the chest, and the striped
        # cloth is the only garment below the belt. The speedo shows the
        # legs instead, so the same joints get bare skin.
        for leg in legs:
            if self.speedo:
                self.bare_leg(leg)
            else:
                self.trouser(leg)
            self.foot(leg)

        # Pelvis: a rounded mass joining the thighs to the torso. The leg
        # tubes end on a flat cap at the hip, which showed as a cut line on
        # the outside of each thigh.
        pelvis_poly = catmull([(414, 630), (428, 686), (512, 708),
                              (596, 686), (610, 630), (512, 618)],
                              12, closed=True)
        pelvis = mask_of([pelvis_poly])
        if self.speedo:
            paint_solid(self.img, pelvis, SKIN_MID, 255)
            form_shade(self.img, pelvis, soft=26.0, ambient=0.80,
                       relief=0.34, gloss=0.05, shininess=12)
            edge_ao(self.img, pelvis, radius=2.2, strength=0.26,
                    tint=(120, 70, 70))
        else:
            paint_solid(self.img, pelvis, TROUSER_RED, 255)
            # The seat of the trousers is striped too, in the same bands as
            # the legs, so the pattern carries up under the belt without a
            # seam.
            self.trouser_stripes(pelvis)
            form_shade(self.img, pelvis, soft=26.0, ambient=0.78,
                       relief=0.38, gloss=0.06, shininess=10)
            edge_ao(self.img, pelvis, radius=2.2, strength=0.32)
        # No rim on the seat: any lit line along the pelvis edge drew an arc
        # right across the striped trousers and read as a hoop skirt. The
        # edge shadow alone separates the seat from the legs.

        # Inner-thigh shadow: without it the two legs read as one skirt. It
        # is a shadow in the cloth now, not the violet of the aura, because
        # over black stripes a purple line looked like a gap between the legs.
        if not self.speedo:
            stroke(self.img, [(512, 676), (512, 764), (512, 856)], 12.0,
                   (26, 10, 16, 120), blur=9)
            for side in (-1, 1):
                stroke(self.img, [(512 + side * 44, 660),
                                  (512 + side * 56, 700)],
                       3.0, (30, 12, 18, 100), blur=6)

        # The staff is planted behind the arm, so the sleeve and the hand
        # pass in front of the shaft and the grip reads as a grip.
        if self.staff_prop:
            self.staff()

    def _upper(self):
        """Torso, arms, neck and clothes: everything above the waist."""
        # ---- torso ----------------------------------------------------
        # Skin first; the black shirt is laid over it at the end of this
        # pass, and its open front lets the machine parts show.
        torso_poly = catmull(TORSO, 12, closed=True)
        torso_mask = mask_of([torso_poly])
        paint_solid(self.img, torso_mask, SKIN_MID, 255)
        form_shade(self.img, torso_mask, soft=30.0, ambient=0.78,
                   relief=0.38, gloss=0.10, shininess=16)
        edge_ao(self.img, torso_mask, radius=2.0, strength=0.22,
                tint=(150, 88, 96))
        # ---- arms -----------------------------------------------------
        # The upper arm is under the shirt; the lower arm is painted again
        # over the shirt, because a forearm that crosses the body always
        # lies in front of the cloth. Only the limb goes down here: the
        # ball joints and the hand are set on top in the last pass.
        for side, joints in self.pose:
            self.arm(side, joints)

        # ---- neck -----------------------------------------------------
        # Skin, not energy: it has to join the face to the collar.
        # A neck is about half the width of the head. The old one was a
        # third of it, which is most of why the head read as a balloon on a
        # stick.
        neck = mask_of([tube([(512, 202), (512, 232), (512, 272)],
                             [40, 44, 56])])
        # The chest is SKIN_MID: a SKIN_LIGHT neck met it on a hard line and
        # read as a shirt collar. The neck matches the chest now, and its
        # bottom fades into it, so no edge crosses the bare skin.
        neck = fade_mask(neck, 244.0 * PX, 288.0 * PX)
        paint_solid(self.img, neck, SKIN_MID, 255, blur=0.8 * PX)
        form_shade(self.img, neck, soft=18.0, ambient=0.82, relief=0.22,
                   gloss=0.05, shininess=14)
        # The jaw throws the neck into shadow; without it the head floats.
        dot(self.img, 512, 244, 28, (96, 52, 78, 92), blur=11)
        dot(self.img, 512, 256, 20, (120, 66, 96, 62), blur=9)
        stroke(self.img, [(494, 216), (492, 258)], 2.0,
               (255, 244, 238, 105), blur=2)
        # The neck runs into the chest: one very soft shadow at the join.
        dot(self.img, 512, 276, 36, (150, 94, 102, 22), blur=12)

        # ---- the belt -------------------------------------------------
        # The speedo has no belt: its own waistband holds it up.
        if not self.speedo:
            self.belt(torso_poly)

        # ---- the shirt -------------------------------------------------
        # Black, open and untucked: the open front is where the chest parts
        # show, and the hem falls past the belt. The speedo leaves the chest
        # bare, with only the rainbow straps over it.
        if not self.speedo:
            self.shirt(torso_poly)
        else:
            # The speedo leaves the chest bare, so the chest window and the
            # muscle details are painted on the skin here. They are the same
            # pass the open shirt uses through its gap.
            self.torso_details()
        # The shirt's open front paints the bare chest again, so the parts
        # that sit on the skin go back on top of it. They stay under the
        # forearms: a forearm that crosses the body hides the chest.
        self.skin_chips()
        self.fan_exhaust()
        # The shoulder socket sits over the sleeve, so the joint stays in
        # sight on the shirt.
        for side, joints in self.pose:
            self.shoulder_plate(side, *joints["sho"])
            self.shoulder_ball(side, *joints["sho"])
        # The lower arms lie in front of the shirt; the cuffs then go over
        # the elbow balls. A hand held at the face stays after the head.
        front = set(POSES_FRONT.get(self.pose_name, ()))
        for side, joints in self.pose:
            self.forearm(side, joints, hand=side not in front)
        for side, joints in self.pose:
            self.sleeve_roll(joints)
        # The keychain is a tool he can carry, so it hangs on the hip only
        # when the frame wears it.
        if self.keys:
            self.keychain()
        # The speedo goes on over the bare waist, and its straps run up the
        # chest in front of everything the body has already drawn.
        if self.speedo:
            self.speedo_brief()
            self.suspenders()

    def _head(self):
        """The head, and any hand that has to lie over it."""
        if not self.with_head:
            return
        head = head_art(self.expression, mouth=self.mouth,
                        tilt=self.tilt, bow=self.bow, hat=self.hat,
                        yaw=self.turn)
        # The head throws a shadow down onto the neck, collar and shoulders.
        # Without it the head sits on the body like a separate picture.
        shadow = soft_blur(head.getchannel("A"), 9.0)
        moved = Image.new("L", head.size, 0)
        moved.paste(shadow, (int(2.5 * PX), int(7.5 * PX)))
        moved = ImageChops.multiply(moved, self.img.getchannel("A"))
        drop = Image.new("RGBA", head.size, (14, 7, 18, 0))
        drop.putalpha(_alpha_from(moved, 130))
        self.img.alpha_composite(drop)
        self.img.alpha_composite(head)
        for side, joints in self.pose:
            if side in POSES_FRONT.get(self.pose_name, ()):
                # A hand in front of the face needs its wrist column too:
                # without it the palm sat on the cheek with the arm drawn
                # behind the head, so the hand looked pasted on.
                self.wrist_link(joints, side)
                self.hand(joints, side)

    def _bend(self, upper):
        """Foreshorten the upper body towards the viewer about the hips."""
        factor = 1.0 - 0.34 * self.bow
        wide = 1.0 + 0.09 * self.bow
        px, py = 512.0 * PX, 660.0 * PX
        crop = upper.crop((0, 0, upper.width, int(py)))
        width = max(1, int(crop.width * wide))
        height = max(1, int(crop.height * factor))
        crop = crop.resize((width, height), Image.LANCZOS)
        self.img.alpha_composite(crop, (int(px - width / 2),
                                        int(py - height)))

    def _turn(self, body):
        """Narrow the body about the spine for a three-quarter turn."""
        squeeze = 1.0 - 0.30 * abs(self.turn)
        px = 512.0 * PX
        width = max(1, int(body.width * squeeze))
        narrowed = body.resize((width, body.height), Image.LANCZOS)
        self.img.alpha_composite(narrowed, (int(px - width / 2.0), 0))

    def shirt(self, torso_poly):
        """The black dress coat: open front, tails, wide peaked lapels.

        One piece of cloth runs from the collar to the hem. The front hangs
        open, so the skin and the chest parts show in the gap; the hem falls
        past the belt and carries on into two long tails at the sides; each
        sleeve stops above the elbow in a rolled cuff. The lapels are the
        one shape that says "dress coat" before anything else, so they are
        wide, notched and lined in red.
        """
        # The torso and both sleeves are one garment: unioned into a single
        # mask and filled once. Painting the sleeves as their own patches,
        # each with its own shadow and dark edge, is what made the shoulders
        # look like pads laid over the shirt.
        cloth = mask_of([torso_poly] + self.sleeve_shapes())
        # The shirt is not tucked in, so the same piece of cloth carries on
        # below the waist and falls past the belt. It is added to the mask
        # before anything is painted, so fill, shading and folds run across
        # the waist in one pass and the hem is not a second garment.
        #
        # A free panel hangs from the shoulder with weight: its side seam
        # runs almost straight down and its bottom edge is a soft curve. The
        # hem used to swing out from the hips and stop on a flat line, which
        # read as a bell.
        hem_shape = catmull([(408, 458), (404, 540), (402, 616),
                             (404, 668), (414, 688), (432, 698),
                             (470, 702), (512, 702), (554, 702),
                             (592, 698), (610, 688), (620, 668),
                             (622, 616), (620, 540), (616, 458)],
                            12, closed=True)
        # The body the cloth hangs on. The hem is clipped by this, not by the
        # seat: the seat narrows to a point, so it cut the hem into two
        # ragged lobes and let the hips show through at the sides.
        body_below = catmull([(380, 452), (512, 446), (644, 452),
                              (648, 600), (638, 680), (600, 730),
                              (512, 740), (424, 730), (386, 680),
                              (376, 600)], 12, closed=True)
        body_mask = mask_of([body_below])
        # The open front goes on down between the two loose sides and out of
        # the hem, so the two fronts are two separate panels all the way
        # down. A gap that closed at the hem pinched the shape into a bag.
        strip = [(512 - 34, 588), (512 + 34, 588),
                 (512 + 33, 640), (512 + 31, 686),
                 (512 + 29, 704), (512, 710),
                 (512 - 29, 704), (512 - 31, 686),
                 (512 - 33, 640)]
        strip_mask = mask_of([strip])
        # The chest opening: a V neckline at the throat, running on down to
        # the belt. It is a hole in the cloth like the gap under it, so the
        # skin shows through a real edge and not through a painted patch.
        # The front edges fall almost straight, the way an open shirt hangs.
        # Straight edges: an open shirt hangs from the shoulders in two
        # near-vertical fronts, and the gap narrows only a little at the
        # belt. The old opening bulged at the chest and pinched at the
        # waist, which read as an oval of skin and not as an open shirt.
        opening = mask_of([[(512 - 8, 262), (512, 254),
                            (512 + 8, 262),
                            (512 + 42, 330), (512 + 44, 400),
                            (512 + 44, 470), (512 + 40, 530),
                            (512 + 36, 588),
                            (512 + 18, 600), (512, 604),
                            (512 - 18, 600), (512 - 36, 588),
                            (512 - 40, 530), (512 - 44, 470),
                            (512 - 44, 400), (512 - 42, 330)]])
        hole = ImageChops.lighter(strip_mask, opening)
        hem_cloth = ImageChops.multiply(
            ImageChops.subtract(mask_of([hem_shape]), hole),
            body_mask)
        cloth = ImageChops.subtract(ImageChops.lighter(cloth, hem_cloth),
                                   hole)
        paint_solid(self.img, cloth, SHIRT, 255)
        form_shade(self.img, cloth, soft=26.0, ambient=0.79, relief=0.40,
                   gloss=0.09, shininess=10)
        edge_ao(self.img, cloth, radius=2.4, strength=0.34)
        # Below the belt the open front shows the trousers. The body's own
        # paint sits under the shirt here, so the cloth of the trousers is
        # laid in again inside the gap instead of leaving a violet strip.
        # It starts under the belt, so no sliver of body colour shows at
        # the belt's lower edge.
        front = ImageChops.multiply(strip_mask, mask_of([
            [(512 - 32, 648), (512 + 32, 648), (512 + 32, 724),
             (512 - 32, 724)]]))
        paint_solid(self.img, front, TROUSER_RED, 255)
        self.trouser_stripes(front)
        # The inside edge of each front, and the shade it throws into the
        # gap: without it the two panels sit on the trousers like paint.
        for side in (-1, 1):
            edge = [(512 + side * 36, 592), (512 + side * 38, 640),
                    (512 + side * 36, 674), (512 + side * 32, 700)]
            shade = layer()
            stroke(shade, edge, 10.0, (20, 6, 14, 140), blur=6.0)
            shade.putalpha(ImageChops.multiply(shade.getchannel("A"),
                                               strip_mask))
            self.img.alpha_composite(shade)

        # Free cloth falls in folds. Each is a dull band with a lit edge
        # beside it, and every mark is clipped to the shirt, so no line runs
        # off the garment and into the air.
        drape = layer()
        for side in (-1, 1):
            for x0, x1, x2, x3, weight in ((104, 116, 114, 106, 8.0),
                                           (74, 86, 86, 76, 6.0),
                                           (52, 58, 54, 46, 5.0)):
                stroke(drape, [(512 + side * x0, 380),
                               (512 + side * x1, 470),
                               (512 + side * x2, 590),
                               (512 + side * x3, 688)],
                       weight, (16, 5, 12, 46), blur=7.0)
                stroke(drape, [(512 + side * (x0 + 8), 380),
                               (512 + side * (x1 + 8), 470),
                               (512 + side * (x2 + 8), 590)],
                       weight * 0.5, (188, 186, 200, 28), blur=5.0)
            # The gathers the belt makes in the cloth above it.
            stroke(drape, [(512 + side * 38, 508), (512 + side * 60, 550),
                           (512 + side * 56, 586)], 6.0,
                   (16, 5, 12, 44), blur=7.0)
        drape.putalpha(ImageChops.multiply(drape.getchannel("A"), cloth))
        self.img.alpha_composite(drape)
        # The hem has thickness: a lit fold above the bottom edge and the
        # cloth's own shade along it.
        hem = layer()
        stroke(hem, [(414, 668), (426, 688), (446, 700), (480, 704),
                     (512, 704), (544, 704), (576, 700), (596, 688),
                     (610, 668)], 5.0,
               (12, 4, 10, 130), blur=5.0)
        stroke(hem, [(422, 658), (436, 676), (458, 686), (486, 690),
                     (512, 690), (538, 690), (566, 686), (588, 676),
                     (600, 658)], 2.2,
               (176, 174, 190, 64), blur=3.0)
        hem.putalpha(ImageChops.multiply(hem.getchannel("A"), cloth))
        self.img.alpha_composite(hem)

        # The bare chest in the opening. The cloth is cut away here, so this
        # fill lands on the body's own skin and the muscles go on over it.
        paint_solid(self.img, opening, SKIN_LIGHT, 255)
        form_shade(self.img, opening, soft=24.0, ambient=0.70, relief=0.34,
                   gloss=0.05, shininess=12)
        edge_ao(self.img, opening, radius=1.6, strength=0.16,
                tint=(150, 88, 96))

        self.torso_details()
        # The cloth stands off the body, so it shades what lies under it: a
        # band of shade just inside each front edge, and the shade the hem
        # throws on the trousers below it.
        ring = layer()
        rim = ImageChops.subtract(opening, soft_blur(opening, 9 * PX))
        paint_solid(ring, rim, (74, 26, 34), 115, blur=2.5)
        self.img.alpha_composite(ring)
        drop = layer()
        cast_shadow(drop, cloth, offset=(0.0, 8.0), blur=6.0, alpha=125)
        drop.putalpha(ImageChops.multiply(
            drop.getchannel("A"),
            ImageChops.lighter(hole,
                               ImageChops.subtract(body_mask, cloth))))
        self.img.alpha_composite(drop)

        # The shirt's front edges: the placket band a button-down carries
        # down each side of its opening, the fold where the edge turns back,
        # and the shade the cloth throws on the skin beside it. The band is
        # a flat strip of cloth, drawn as a polygon: a wide soft stroke down
        # a straight edge reads as a pipe, not as a hem.
        for side in (-1, 1):
            edge = [(512 + side * 30, 304), (512 + side * 44, 340),
                    (512 + side * 46, 400), (512 + side * 46, 470),
                    (512 + side * 42, 530), (512 + side * 38, 588)]
            # One strip of quads between the edge and a line fifteen units
            # into the cloth: the same construction on both sides, so the
            # band cannot come out on one front only.
            band = mask_of([[(x0, y0), (x1, y1),
                             (x1 + side * 15, y1), (x0 + side * 15, y0)]
                            for (x0, y0), (x1, y1) in zip(edge, edge[1:])])
            paint_solid(self.img, band, (30, 28, 34), 190)
            stroke(self.img, edge, 1.6, SHIRT_DARK + (170,), blur=1.2)
            stroke(self.img, [(x + side * 2.6, y) for x, y in edge], 1.0,
                   SHIRT_LIGHT + (72,), blur=1.4)
            stroke(self.img, [(x - side * 3.0, y) for x, y in edge], 1.4,
                   (52, 10, 18, 130), blur=1.6)

        # Buttons down the left band; the right band carries the holes.
        for by, bx in ((336, 452), (382, 452), (428, 452),
                       (474, 450), (520, 448), (556, 446)):
            dot(self.img, bx, by + 1.0, 5.8, (10, 8, 14, 160))
            dot(self.img, bx, by, 5.0, (26, 24, 32, 250))
            dot(self.img, bx, by, 4.0, (150, 146, 164, 250))
            dot(self.img, bx - 1.2, by - 1.2, 1.7, (228, 224, 236, 225))
            dot(self.img, bx, by, 1.1, (20, 18, 24, 200))
        for by, bx in ((336, 572), (382, 572), (428, 572),
                       (474, 574), (520, 576), (556, 578)):
            stroke(self.img, [(bx, by - 5.5), (bx, by + 5.5)], 3.0,
                   (12, 10, 16, 235), blur=0.5)
            stroke(self.img, [(bx - 0.5, by - 5.8), (bx - 0.5, by + 5.8)],
                   1.0, (180, 176, 190, 180), blur=0.4)

        if self.coat:
            self.coat_parts()

        # Collar: one leaf folds down over each front corner of the open
        # neckline. The wide end sits at the shoulder line and the point
        # drops towards the sternum, the way a discarded collar falls. It
        # used to sit above the neckline and point up and out, which read
        # as two fins beside the throat.
        for side in (-1, 1):
            leaf = [(512 + side * 20, 252), (512 + side * 58, 256),
                    (512 + side * 64, 284), (512 + side * 46, 306),
                    (512 + side * 34, 282)]
            lmask = mask_of([leaf])
            cast_shadow(self.img, lmask, offset=(side * 2.0, 7.0), blur=7.0,
                        alpha=150)
            paint_solid(self.img, lmask, SHIRT, 255)
            form_shade(self.img, lmask, soft=10.0, ambient=0.74, relief=0.34,
                       gloss=0.06, shininess=10)
            edge_ao(self.img, lmask, radius=1.5, strength=0.45)
            # The roll of the fold along the top edge, the crease where the
            # collar meets the neck, and the shade the point throws.
            # The lit roll along the top fold, the crease at the neck, the
            # shade along the open edge and the point, and the light on the
            # outer roll.
            stroke(self.img, [(512 + side * 20, 250),
                              (512 + side * 58, 254)], 1.8,
                   SHIRT_LIGHT + (95,), blur=1.4)
            stroke(self.img, [(512 + side * 20, 254),
                              (512 + side * 40, 262),
                              (512 + side * 56, 270)], 1.3,
                   (10, 3, 7, 160), blur=1.6)
            stroke(self.img, [(512 + side * 22, 258),
                              (512 + side * 34, 282),
                              (512 + side * 46, 304)], 1.6,
                   (10, 3, 7, 135), blur=1.9)
            stroke(self.img, [(512 + side * 62, 276),
                              (512 + side * 58, 292)], 1.2,
                   (150, 146, 158, 45), blur=1.4)

        # The seams are the only thing left to draw on the sleeve: the cloth
        # itself was already part of the shirt's own mask above.
        for side, joints in self.pose:
            self.sleeve_seam(side, joints, cloth)

    def coat_parts(self):
        """The tails and the lapels of the dress coat, alone.

        The body already wears a black shirt; these are the pieces that
        turn it into the coat. Drawn on a transparent layer, they can be
        laid over any pose by the web page, and the worn coat uses the
        same method.
        """
        # The tails: long panels off the back of the coat, seen past the
        # body at either side. They hang to the middle of the thigh, with
        # the red lining turned out along the inner edge. A dress coat is
        # read from its tails at stage size before any button is noticed.
        for side in (-1, 1):
            tail = catmull([
                (512 + side * 60, 648),
                (512 + side * 112, 640),
                (512 + side * 130, 700),
                (512 + side * 128, 790),
                (512 + side * 122, 856),
                (512 + side * 106, 886),
                (512 + side * 84, 878),
                (512 + side * 80, 800),
                (512 + side * 76, 730),
                (512 + side * 68, 670),
            ], 10, closed=True)
            tmask = mask_of([tail])
            cast_shadow(self.img, tmask, offset=(side * 3.0, 8.0),
                        blur=8.0, alpha=120)
            paint_solid(self.img, tmask, COAT, 255)
            form_shade(self.img, tmask, soft=20.0, ambient=0.66,
                       relief=0.46, gloss=0.10, shininess=12)
            edge_ao(self.img, tmask, radius=1.7, strength=0.40,
                    tint=(3, 3, 6))
            # The lining turns out along the inner edge; one lit fold and
            # one dark crease give the panel its weight.
            stroke(self.img, [(512 + side * 70, 672),
                              (512 + side * 78, 740),
                              (512 + side * 82, 806),
                              (512 + side * 84, 872)], 3.2,
                   LINING + (190,), blur=1.0)
            stroke(self.img, [(512 + side * 102, 682),
                              (512 + side * 106, 772),
                              (512 + side * 100, 856)], 5.0,
                   COAT_DARK + (130,), blur=5.0)
            stroke(self.img, [(512 + side * 120, 680),
                              (512 + side * 122, 766),
                              (512 + side * 112, 848)], 1.3,
                   COAT_LIGHT + (62,), blur=2.0)
            stroke(self.img, [(512 + side * 106, 882),
                              (512 + side * 84, 874)], 1.3,
                   COAT_LIGHT + (48,), blur=1.6)
            dot(self.img, 512 + side * 88, 660, 3.4, (12, 10, 16, 220))
            dot(self.img, 512 + side * 88, 659, 2.4, (138, 134, 150, 235))
            # The coat hem crosses the top of the tail: shade that seam so
            # the tail reads as hanging from under the coat.
            stroke(self.img, [(512 + side * 62, 700),
                              (512 + side * 100, 698),
                              (512 + side * 130, 694)], 4.0,
                   (5, 4, 7, 170), blur=2.4)

        # Lapels: the wide, peaked fronts that turn the open garment into
        # a dress coat. Each starts at the collar, breaks over the chest
        # and comes to a point above the first visible button. The inner
        # edge runs just outside the open V, so the bare chest and the
        # chest window stay uncovered; the red lining shows where the
        # lapel turns back.
        for side in (-1, 1):
            lapel = catmull([
                (512 + side * 22, 252),
                (512 + side * 60, 254),
                (512 + side * 86, 282),
                (512 + side * 82, 330),
                (512 + side * 72, 386),
                (512 + side * 58, 440),
                (512 + side * 44, 420),
                (512 + side * 42, 360),
                (512 + side * 40, 300),
                (512 + side * 34, 262),
            ], 8, closed=True)
            lmask = mask_of([lapel])
            cast_shadow(self.img, lmask, offset=(side * 2.0, 7.0),
                        blur=7.0, alpha=140)
            paint_solid(self.img, lmask, COAT, 255)
            form_shade(self.img, lmask, soft=11.0, ambient=0.68,
                       relief=0.42, gloss=0.10, shininess=12)
            edge_ao(self.img, lmask, radius=1.5, strength=0.46,
                    tint=(3, 3, 6))
            # The roll of the fold along the top, the lit outer edge and
            # the red lining on the edge that turns back into the chest.
            stroke(self.img, [(512 + side * 18, 246),
                              (512 + side * 58, 250),
                              (512 + side * 82, 274)], 2.0,
                   COAT_LIGHT + (110,), blur=1.2)
            stroke(self.img, [(512 + side * 84, 280),
                              (512 + side * 84, 306),
                              (512 + side * 70, 348)], 1.2,
                   COAT_LIGHT + (76,), blur=1.4)
            stroke(self.img, [(512 + side * 34, 262),
                              (512 + side * 40, 300),
                              (512 + side * 42, 360),
                              (512 + side * 44, 420)], 2.2,
                   LINING + (170,), blur=1.2)
            stroke(self.img, [(512 + side * 72, 386),
                              (512 + side * 58, 440)], 1.4,
                   (6, 4, 8, 190), blur=0.8)



    def sleeve_shapes(self):
        """The sleeve of each arm, as polygons for the shirt's own mask."""
        # The yoke: the garment's shoulder line, sloping from the base of the
        # neck out to the top of each deltoid. Without it the torso stops
        # well inboard of the shoulder joint and the sleeve's round cap meets
        # it at a notch, which is what read as a pad laid over the shirt.
        shapes = [catmull([(512 - 46, 244), (512 + 46, 244),
                           (512 + 96, 254), (512 + 134, 268),
                           (512 + 130, 352), (512 + 96, 424),
                           (512 - 96, 424), (512 - 130, 352),
                           (512 - 134, 268), (512 - 96, 254)],
                          12, closed=True)]
        for side, joints in self.pose:
            sx, sy = joints["sho"]
            ex, ey = joints["elb"]
            end = (sx + (ex - sx) * 0.78, sy + (ey - sy) * 0.78)
            # The cap clears the arm's own top edge by a couple of units, so
            # the limb's cyan rim light cannot show as a wedge above the
            # sleeve at the corner of the shoulder.
            shapes.append(ring_points(sx - side * 2, sy + 4, 50, 50))
            shapes.append(tube([(sx, sy + 4), end], [42, 35]))
        return shapes

    def sleeve_seam(self, side, joints, cloth=None):
        """The set-in shoulder seam and the fold, drawn on the cloth."""
        sx, sy = joints["sho"]
        # From the collar out over the deltoid and down into the armpit, the
        # way a set-in sleeve is joined to the body. The seam is a soft band
        # of shadow with a lit edge on the sleeve side: a one pixel line is
        # invisible at the size the app draws the portrait, and the sleeve
        # then reads as part of the body.
        seam = layer()
        stroke(seam, [(sx - side * 46, 262), (sx - side * 20, 302),
                      (sx - side * 28, 356)], 5.0, (12, 4, 10, 95), blur=5.0)
        stroke(seam, [(sx - side * 50, 264), (sx - side * 24, 302)], 1.4,
               SHIRT_LIGHT + (55,), blur=2.0)
        if cloth is not None:
            seam.putalpha(ImageChops.multiply(seam.getchannel("A"), cloth))
        self.img.alpha_composite(seam)
        # The fold the arm pushes into the cloth, and the cuff hem. The fold
        # is kept inside the shirt: with an arm raised out to the side the
        # line fell past the sleeve and hung in the air as a dark stub.
        fold = layer()
        stroke(fold, [(sx + side * 14, sy + 16), (sx + side * 36, sy + 52),
                      (sx + side * 44, sy + 94)], 4.0, SHIRT_DARK + (66,),
               blur=5)
        if cloth is not None:
            fold.putalpha(ImageChops.multiply(fold.getchannel("A"), cloth))
        self.img.alpha_composite(fold)

    def sleeve_roll(self, joints):
        """The thick rolled cuff at the end of the sleeve, above the elbow."""
        sx, sy = joints["sho"]
        ex, ey = joints["elb"]
        ang = math.atan2(ey - sy, ex - sx)

        def at(t):
            return (sx + (ex - sx) * t, sy + (ey - sy) * t)

        start, mid, end = at(0.70), at(0.755), at(0.82)
        band = mask_of([tube([start, mid, end], [36, 41, 36])])
        cast_shadow(self.img, band, offset=(3.0, 6.0), blur=6.0, alpha=100)
        paint_solid(self.img, band, SHIRT, 255)
        form_shade(self.img, band, soft=10.0, ambient=0.76, relief=0.36,
                   gloss=0.07, shininess=10)
        edge_ao(self.img, band, radius=1.4, strength=0.30)
        # The fold of the roll: one thick crease round the arm.
        stroke(self.img, ring_points(mid[0], mid[1], 40.0, 10.0,
                                     ang + math.pi / 2), 1.8,
               SHIRT_DARK + (140,), blur=1.4, closed=True)
        # The sleeve's cloth edge at the top of the roll, and the lit lip
        # of the fold under it.
        stroke(self.img, ring_points(start[0], start[1], 38.5, 9.0,
                                     ang + math.pi / 2), 1.4,
               SHIRT_DARK + (100,), blur=1.2, closed=True)
        stroke(self.img, ring_points(start[0], start[1], 39.5, 8.5,
                                     ang + math.pi / 2), 1.0,
               SHIRT_LIGHT + (90,), blur=1.0, closed=True)
        # The opening at the bottom: a lit rolled lip and a dark inside.
        stroke(self.img, ring_points(end[0], end[1], 37.0, 9.5,
                                     ang + math.pi / 2), 2.6,
               SHIRT_LIGHT + (190,), blur=1.0, closed=True)
        stroke(self.img, ring_points(end[0], end[1], 34.5, 8.5,
                                     ang + math.pi / 2), 1.8,
               SHIRT_DARK + (170,), blur=0.9, closed=True)

    def trouser_stripes(self, mask):
        """Black and red bands, straight down the trousers.

        Painted through the cloth's own mask, so a band stops at the seam
        instead of hanging in the air beside the leg. The bands stay vertical
        in board space on purpose: real striped trousers hang in pleats, and
        a stripe that followed the cylinder of the thigh would curl round the
        leg like a barber's pole.
        """
        bands = []
        x = 360.0
        while x < 672.0:
            bands.append([(x, 300.0), (x + STRIPE_WIDTH, 300.0),
                          (x + STRIPE_WIDTH, 1560.0), (x, 1560.0)])
            x += STRIPE_WIDTH * 2.0
        stripe = ImageChops.multiply(mask_of(bands), mask)
        paint_solid(self.img, stripe, TROUSER_BLACK, 240)
        edge_ao(self.img, stripe, radius=0.6, strength=0.20, tint=(8, 4, 6))

    def trouser(self, leg):
        """One leg of the red trousers: closer cloth from hip to hem.

        The fit was tightened a little: the cloth follows the leg more, but
        it still falls with a small break on the boot instead of clinging
        to the calf.
        """
        side = leg["side"]
        hip, knee, calf, ankle = leg["hip"], leg["knee"], leg["calf"], \
            leg["ankle"]
        hem = (ankle[0], ankle[1] + 6)
        poly = tube([hip, leg["thigh"], knee, leg["calf"], hem],
                    [56, 67, 58, 60, 46])
        mask = mask_of([poly])
        cast_shadow(self.img, mask, offset=(5.0, 9.0), blur=9.0, alpha=96)
        paint_solid(self.img, mask, TROUSER_RED, 255)
        self.trouser_stripes(mask)
        form_shade(self.img, mask, soft=30.0, ambient=0.72, relief=0.52,
                   gloss=0.06, shininess=9)
        edge_ao(self.img, mask, radius=2.0, strength=0.34)
        # Cloth, not a leg. Loose trousers hang from the hip and fall in soft
        # vertical folds, so the quadriceps no longer push lines through the
        # fabric. Each fold is a dull band with a lit edge beside it, and
        # every mark is clipped to the cloth.
        drape = layer()
        thx, thy = leg["thigh"]
        for place, weight, depth in ((-0.64, 7.0, 62), (-0.22, 5.0, 76),
                                     (0.20, 6.0, 70), (0.60, 8.0, 66)):
            stroke(drape, [(hip[0] + side * place * 56, hip[1] + 24),
                           (thx + side * place * 62, thy),
                           (knee[0] + side * place * 58, knee[1] - 10),
                           (ankle[0] + side * place * 46, ankle[1] - 8)],
                   weight, (18, 6, 10, depth), blur=6.5)
            stroke(drape, [(hip[0] + side * (place + 0.09) * 56, hip[1] + 26),
                           (thx + side * (place + 0.09) * 62, thy + 4),
                           (knee[0] + side * (place + 0.09) * 58, knee[1] - 6)],
                   weight * 0.45, (255, 216, 202, 32), blur=4.0)
        # The crease of the hip, where the cloth leaves the body.
        stroke(drape, [(hip[0] - side * 34, hip[1] + 16),
                       (hip[0], hip[1] + 24),
                       (hip[0] + side * 34, hip[1] + 12)], 6.0,
               (20, 7, 11, 70), blur=6.0)
        # The knee pushes the cloth forward: a break above it, a fold under.
        stroke(drape, [(knee[0] - 32, knee[1] - 30), (knee[0], knee[1] - 18),
                       (knee[0] + 32, knee[1] - 30)], 7.0,
               (20, 7, 11, 54), blur=7.0)
        stroke(drape, [(knee[0] - 28, knee[1] + 10), (knee[0], knee[1] + 18),
                       (knee[0] + 28, knee[1] + 10)], 4.5,
               (20, 7, 11, 96), blur=4.0)
        # The hem rests on the boot: a dark break above it and a lit fold on
        # the cloth that stands away from the leg.
        stroke(drape, [(ankle[0] - 40, ankle[1] - 6), (ankle[0], ankle[1] + 4),
                       (ankle[0] + 40, ankle[1] - 6)], 10.0,
               (20, 7, 11, 92), blur=4.5)
        drape.putalpha(ImageChops.multiply(drape.getchannel("A"), mask))
        self.img.alpha_composite(drape)
        self.rim(poly, 0.85)
        # A pressed crease down the front, the fold the knee pushes out, and
        # the hem where the cloth meets the boot.
        stroke(self.img, [(hip[0] + side * 4, hip[1] + 44),
                          (knee[0] + side * 3, knee[1] - 34),
                          (hem[0] + side * 2, hem[1] - 10)], 2.6,
               TROUSER_RED_DARK + (120,), blur=3.0)
        stroke(self.img, [(hip[0] + side * 30, hip[1] + 30),
                          (knee[0] + side * 26, knee[1] - 30)], 1.5,
               TROUSER_RED_LIGHT + (60,), blur=2.4)
        stroke(self.img, [(knee[0] - side * 34, knee[1] - 2),
                          (knee[0] + side * 34, knee[1] - 18)], 5.0,
               TROUSER_RED_DARK + (85,), blur=5.0)
        stroke(self.img, [(ankle[0] - side * 40, hem[1] - 14),
                          (ankle[0] + side * 40, hem[1] - 20)], 8.0,
               TROUSER_RED_DARK + (150,), blur=2.4)
        stroke(self.img, [(ankle[0] - side * 36, hem[1] - 26),
                          (ankle[0] + side * 36, hem[1] - 32)], 1.5,
               TROUSER_RED_LIGHT + (85,), blur=1.4)

    def skin_chip(self, cx, cy, angle=0.0):
        """One processor seated in the skin.

        A dark package with gold pins, a lit die and a socket shadow. The
        short copper trace runs out from under it, so it reads as part of
        him instead of a sticker on the chest.
        """
        ca, sa = math.cos(angle), math.sin(angle)
        half_w, half_h = 12.5, 8.0

        def at(x, y):
            return (cx + x * ca - y * sa, cy + x * sa + y * ca)

        # The trace, under the package, with a 45 degree jog.
        stroke(self.img,
               [at(0.0, half_h - 1.0), at(6.0, half_h + 7.0),
                at(6.0, half_h + 14.0)], 1.1, COPPER + (195,), blur=0.3)
        end = at(6.0, half_h + 14.0)
        dot(self.img, end[0], end[1], 1.6, GOLD + (240,))

        body = [at(-half_w, -half_h), at(half_w, -half_h),
                at(half_w, half_h), at(-half_w, half_h)]
        socket = mask_of([catmull(body, 6, closed=True)])
        cast_shadow(self.img, socket, offset=(2.4, 4.0), blur=3.4, alpha=110)
        paint_solid(self.img, socket, (58, 40, 42), 200)
        package = mask_of([body])
        paint_solid(self.img, package, (26, 24, 32), 255)
        form_shade(self.img, package, soft=4.0, ambient=0.84, relief=0.30,
                   gloss=0.26, shininess=18)
        edge_ao(self.img, package, radius=0.9, strength=0.38)
        # Gold pins, four down each long side.
        for step in range(4):
            px = -half_w * 0.66 + step * half_w * 0.44
            for py in (-half_h, half_h):
                pin = at(px, py)
                dot(self.img, pin[0], pin[1], 1.7,
                    bright(GOLD, 0.20) + (245,), blur=0.2)
        # The die, and the light in the middle of it.
        die = [at(-5.2, -4.0), at(5.2, -4.0), at(5.2, 4.0), at(-5.2, 4.0)]
        paint_solid(self.img, mask_of([die]), (58, 66, 88), 255)
        stroke(self.img, die + [die[0]], 0.7, (150, 164, 190, 120),
               blur=0.3, closed=True)
        dot(self.img, cx, cy, 2.0, bright(CYAN, 0.10) + (225,), blur=0.5)
        dot(self.img, cx, cy, 1.0, (250, 255, 255, 250))
        stroke(self.img, [at(-half_w + 1.5, -half_h + 1.2),
                          at(half_w - 1.5, -half_h + 1.2)], 0.8,
               (196, 206, 230, 120), blur=0.4)

    def skin_chips(self):
        """Four processors seated in the chest and stomach skin."""
        for cx, cy, angle in ((458.0, 382.0, -0.10),
                              (566.0, 382.0, 0.10),
                              (448.0, 500.0, -0.08),
                              (576.0, 500.0, 0.08)):
            self.skin_chip(cx, cy, angle)

    def fan_exhaust(self, cx=512.0, cy=428.0, r=25.0):
        """A bolted fan vent under the heart.

        The chest board runs hot: a steel ring round a dark recess, seven
        blades turning in it, and a hub with one machined bolt.
        """
        hole = mask_of([ring_points(cx, cy, r, r, samples=64)])
        paint_solid(self.img, hole, (12, 10, 16), 255)
        add_glow(self.img, hole, 14, (255, 86, 70), 0.22)
        blades = []
        for index in range(7):
            a0 = 2.0 * math.pi * index / 7.0
            a1 = a0 + 0.56
            inner, outer = 5.5, r - 3.0
            blades.append([
                (cx + math.cos(a0) * inner, cy + math.sin(a0) * inner),
                (cx + math.cos(a0 + 0.10) * outer,
                 cy + math.sin(a0 + 0.10) * outer),
                (cx + math.cos(a1) * outer, cy + math.sin(a1) * outer),
                (cx + math.cos(a1 - 0.16) * inner,
                 cy + math.sin(a1 - 0.16) * inner),
            ])
        fan = mask_of(blades)
        paint_solid(self.img, fan, (62, 68, 84), 255)
        form_shade(self.img, fan, soft=3.0, ambient=0.72, relief=0.34,
                   gloss=0.30, shininess=18)
        for blade in blades:
            stroke(self.img, blade + [blade[0]], 0.7,
                   (156, 168, 192, 120), blur=0.35, closed=True)
        # The hub and its bolt.
        dot(self.img, cx, cy, 7.0, (28, 32, 48, 255))
        dot(self.img, cx, cy, 5.0, (126, 138, 164, 255))
        dot(self.img, cx - 1.4, cy - 1.6, 2.3, (242, 248, 255, 235))
        dot(self.img, cx, cy, 1.1, (30, 34, 50, 255))
        # The steel ring, bolted to the ribs like the heart's window.
        outer = mask_of([ring_points(cx, cy, r + 5, r + 5, samples=64)])
        inner = mask_of([ring_points(cx, cy, r, r, samples=64)])
        ring = ImageChops.subtract(outer, inner)
        cast_shadow(self.img, ring, offset=(2.0, 4.0), blur=4.5, alpha=105)
        paint_solid(self.img, ring, (118, 124, 140), 255)
        form_shade(self.img, ring, soft=5.0, ambient=0.70, relief=0.40,
                   gloss=0.30, shininess=22)
        edge_ao(self.img, ring, radius=1.1, strength=0.34)
        stroke(self.img, [(cx + math.cos(math.radians(d)) * (r + 2.4),
                           cy + math.sin(math.radians(d)) * (r + 2.4))
                          for d in range(150, 276, 10)], 1.8,
               (232, 240, 252, 140), blur=1.0)
        for step in range(6):
            a = 2.0 * math.pi * (step + 0.5) / 6.0
            dot(self.img, cx + math.cos(a) * (r + 2.2),
                cy + math.sin(a) * (r + 2.2), 1.4, (66, 70, 82, 235))

    def torso_details(self):
        """Collar bones, muscles, navel and the chest window.

        Shared by the shirt renderer (where they show through the open
        front) and by the skin under it: the machine parts sit on this skin.
        """
        # Collar bones: two lit ridges from the notch of the neck out to
        # the shoulders, each with the hollow under its inner end.
        for side in (-1, 1):
            stroke(self.img, [(512 + side * 6, 294), (512 + side * 26, 290),
                              (512 + side * 48, 296)], 2.2,
                   (255, 246, 238, 96), blur=1.6)
            stroke(self.img, [(512 + side * 8, 300), (512 + side * 30, 297),
                              (512 + side * 48, 302)], 1.6,
                   (156, 98, 106, 66), blur=1.8)

        # Pectorals: a lit plate of skin each, a crease under it, and the
        # fold where the chest meets the arm. The plate is a solid, not a
        # drawn line, so the light can turn across it.
        for side in (-1, 1):
            # A pectoral is a flat plate that widens towards the arm, and
            # its lower border rides up towards the shoulder. A round plate
            # with a dark ring round it reads as a breast.
            pec = catmull([(512 + side * 4, 310),
                           (512 + side * 26, 304),
                           (512 + side * 50, 318),
                           (512 + side * 56, 342),
                           (512 + side * 44, 356),
                           (512 + side * 20, 362),
                           (512 + side * 4, 352)], 12, closed=True)
            pmask = mask_of([pec])
            paint_solid(self.img, pmask, SKIN_LIGHT, 250)
            form_shade(self.img, pmask, soft=13.0, ambient=0.72, relief=0.24,
                       gloss=0.05, shininess=14)
            stroke(self.img, [(512 + side * 5, 352), (512 + side * 24, 360),
                              (512 + side * 44, 353),
                              (512 + side * 55, 340)], 3.2,
                   (138, 76, 78, 120), blur=3.2)
            stroke(self.img, [(512 + side * 6, 304), (512 + side * 26, 299),
                              (512 + side * 48, 311)], 1.8,
                   (255, 240, 228, 66), blur=2.4)
            dot(self.img, 512 + side * 30, 344, 5.2,
                (160, 100, 100, 22), blur=2.2)
            dot(self.img, 512 + side * 30, 344, 2.4, (138, 80, 82, 92))
        # Sternum: the groove between the two plates.
        stroke(self.img, [(512, 306), (512, 348)], 2.4, (146, 84, 96, 76),
               blur=2.4)

        # Rectus abdominis. The grooves carry the shape, not the blocks: a
        # lighter fill per block turned the stomach into a tray of pale
        # lozenges. A lit edge over a soft shadow reads as muscle at any
        # size and still reads as skin, not as an object laid on it.
        for row, y in enumerate((410, 450, 490, 526)):
            w = 30.0 - row * 2.6
            for side in (-1, 1):
                groove = [(512 + side * 4, y),
                          (512 + side * (w * 0.58), y + 3),
                          (512 + side * w, y - 1)]
                stroke(self.img, groove, 2.6, (142, 78, 88, 88), blur=3.4)
                stroke(self.img, [(x, yy - 3.4) for x, yy in groove], 1.4,
                       (255, 238, 228, 46), blur=2.8)
        # The linea alba down the middle, and the outer edge of the rectus
        # where the stomach turns into the flank.
        stroke(self.img, [(512, 392), (512, 540)], 2.2, (144, 80, 90, 76),
               blur=2.8)
        for side in (-1, 1):
            stroke(self.img, [(512 + side * 30, 402), (512 + side * 34, 458),
                              (512 + side * 27, 520)], 3.2,
                   (146, 84, 92, 46), blur=4.6)
        dot(self.img, 512, 446, 26, (255, 244, 236, 26), blur=14)

        # The navel: a small socket in the belly. A smooth panel between the
        # abs and the belt read as a doll's torso, and the stomach is the one
        # bare place a body always shows it.
        socket = layer()
        ImageDraw.Draw(socket).ellipse(
            scale_points(ellipse_box(512, 557, 7.0, 9.0)),
            fill=(168, 96, 96, 112))
        socket = soft_blur(socket, 1.8 * PX)
        self.img.alpha_composite(socket)
        # The fold above it, the crease inside, the lit rim under it, and
        # the soft shadow the belly makes below.
        stroke(self.img, [(505, 552), (512, 549), (519, 552)], 2.4,
               (124, 62, 68, 150), blur=1.6)
        stroke(self.img, [(509, 553), (512, 562)], 1.6, (104, 48, 56, 165),
               blur=1.0)
        stroke(self.img, [(507, 564), (512, 567), (517, 564)], 1.8,
               (255, 240, 230, 90), blur=1.2)
        stroke(self.img, [(504, 572), (512, 575), (520, 572)], 3.0,
               (150, 88, 96, 55), blur=3.0)

        # Obliques, and the V that runs down into the belt.
        for side in (-1, 1):
            stroke(self.img, [(512 + side * 40, 414), (512 + side * 46, 468),
                              (512 + side * 40, 522)], 3.0,
                   (148, 86, 100, 54), blur=4.0)
            stroke(self.img, [(512 + side * 34, 534), (512 + side * 27, 572)],
                   2.4, (146, 84, 96, 72), blur=3.0)
            stroke(self.img, [(512 + side * 44, 402), (512 + side * 50, 450),
                              (512 + side * 46, 516)], 1.2,
                   (255, 246, 238, 42), blur=2.4)

        self.chest_window()

    def chest_window(self):
        """A round glass window in the chest, with a circuit-board heart.

        The heart is the one part of him that is openly machine: a red board
        cut in the shape of a heart, lit from inside, seen through a bolted
        pane set into the breastbone.
        """
        cx, cy, r = 512.0, 350.0, 32.0
        # The cavity behind the glass.
        hole = mask_of([ring_points(cx, cy, r, r, samples=64)])
        paint_solid(self.img, hole, (18, 14, 20), 255)
        add_glow(self.img, hole, 34, (255, 64, 64), 0.42)
        # A board, not a cartoon heart: the outline is a heart, the surface
        # is copper traces, pads and a chip.
        heart = []
        for step in range(56):
            t = 2.0 * math.pi * step / 56.0
            hx = 12.0 * math.sin(t) ** 3
            hy = -(10.6 * math.cos(t) - 3.6 * math.cos(2 * t)
                   - 2.2 * math.cos(3 * t) - 0.9 * math.cos(4 * t))
            heart.append((cx + hx * 1.75, cy + hy * 1.75 + 1.5))
        board = mask_of([catmull(heart, 8, closed=True)])
        paint_solid(self.img, board, (120, 24, 30), 255)
        form_shade(self.img, board, soft=7.0, ambient=0.72, relief=0.34,
                   gloss=0.20, shininess=16)
        edge_ao(self.img, board, radius=1.0, strength=0.30, tint=(40, 4, 8))
        # Traces from the middle out to the edge, each ending in a pad.
        for angle in (-2.4, -1.6, -0.8, 0.1, 1.0, 1.9):
            start = (cx + math.cos(angle) * 3.0, cy + 2.0 + math.sin(angle) * 3.0)
            bend = (cx + math.cos(angle) * 9.0 + math.sin(angle) * 3.0,
                    cy + 2.0 + math.sin(angle) * 9.0 + math.cos(angle) * 2.0)
            end = (cx + math.cos(angle) * 14.5,
                   cy + 2.5 + math.sin(angle) * 13.5)
            stroke(self.img, [start, bend, end], 0.9,
                   (232, 158, 96, 205), blur=0.3)
            dot(self.img, end[0], end[1], 1.5, (248, 208, 140, 235), blur=0.2)
        # The chip at the middle, and the lit line that reads as its pulse.
        chip = mask_of([[(cx - 4.0, cy - 1.0), (cx + 4.0, cy - 1.0),
                         (cx + 4.0, cy + 5.5), (cx - 4.0, cy + 5.5)]])
        paint_solid(self.img, chip, (26, 22, 30), 255)
        edge_ao(self.img, chip, radius=0.7, strength=0.42)
        stroke(self.img, [(cx - 9.0, cy - 9.0), (cx - 3.0, cy - 11.0),
                          (cx + 3.0, cy - 8.5), (cx + 9.0, cy - 11.0)], 0.8,
               (255, 152, 120, 175), blur=0.4)
        # The pane, and the light it catches.
        glass = mask_of([ring_points(cx, cy, r - 2, r - 2, samples=64)])
        paint_solid(self.img, glass, (130, 170, 190), 26)
        stroke(self.img, [(cx - 21, cy - 13), (cx - 13, cy - 21),
                          (cx + 2, cy - 25)], 2.0, (212, 236, 250, 110),
               blur=1.6)
        stroke(self.img, [(cx + 13, cy + 17), (cx + 20, cy + 8)], 1.2,
               (200, 226, 244, 64), blur=1.2)
        # The steel ring, bolted into the chest.
        outer = mask_of([ring_points(cx, cy, r + 5, r + 5, samples=72)])
        inner = mask_of([ring_points(cx, cy, r, r, samples=72)])
        ring = ImageChops.subtract(outer, inner)
        cast_shadow(self.img, ring, offset=(2.0, 4.0), blur=5.0, alpha=115)
        paint_solid(self.img, ring, (122, 128, 142), 255)
        form_shade(self.img, ring, soft=6.0, ambient=0.70, relief=0.42,
                   gloss=0.30, shininess=22)
        edge_ao(self.img, ring, radius=1.2, strength=0.36)
        # Machined metal: a lit bevel round the top left and a dark one
        # round the bottom right, and the rim's shadow inside the pane.
        lit = [(cx + math.cos(math.radians(d)) * (r + 2.6),
                cy + math.sin(math.radians(d)) * (r + 2.6))
               for d in range(150, 276, 8)]
        stroke(self.img, lit, 2.2, (234, 240, 252, 150), blur=1.2)
        dark_arc = [(cx + math.cos(math.radians(d)) * (r + 2.6),
                     cy + math.sin(math.radians(d)) * (r + 2.6))
                    for d in range(-20, 101, 8)]
        stroke(self.img, dark_arc, 2.0, (38, 40, 50, 150), blur=1.2)
        inner_shade = [(cx + math.cos(math.radians(d)) * (r - 2.0),
                        cy + math.sin(math.radians(d)) * (r - 2.0))
                       for d in range(300, 421, 8)]
        stroke(self.img, inner_shade, 3.0, (10, 8, 12, 130), blur=2.0)
        for step in range(8):
            a = 2.0 * math.pi * (step + 0.5) / 8.0
            dot(self.img, cx + math.cos(a) * (r + 2.4),
                cy + math.sin(a) * (r + 2.4), 1.6, (70, 74, 84, 235),
                blur=0.3)
            dot(self.img, cx + math.cos(a) * (r + 2.0),
                cy + math.sin(a) * (r + 2.0), 0.7, (226, 232, 240, 185),
                blur=0.2)

    def bare_leg(self, leg):
        """A bare leg for the speedo: skin from hip to ankle.

        The joints are the trouser leg's own, so the knee and the boot stay
        where every other frame puts them.
        """
        side = leg["side"]
        hip, thigh, knee, calf = leg["hip"], leg["thigh"], leg["knee"], \
            leg["calf"]
        ankle = leg["ankle"]
        poly = tube([hip, thigh, knee, calf, (ankle[0], ankle[1] + 6)],
                    [52, 58, 50, 42, 24])
        mask = mask_of([poly])
        cast_shadow(self.img, mask, offset=(4.0, 8.0), blur=8.0, alpha=86)
        paint_solid(self.img, mask, SKIN_MID, 255)
        form_shade(self.img, mask, soft=26.0, ambient=0.80, relief=0.52,
                   gloss=0.10, shininess=14)
        edge_ao(self.img, mask, radius=1.5, strength=0.26,
                tint=(120, 70, 70))
        # The knee and the shin catch the key light; the inside of the knee
        # and the ankle go into shade. Without them a bare leg is a tube.
        dot(self.img, knee[0], knee[1] - 4, 10, (244, 190, 180, 26), blur=6)
        stroke(self.img, [(thigh[0] - side * 8, thigh[1] + 40),
                          (knee[0] - side * 6, knee[1] - 50)], 2.0,
               (255, 220, 208, 52), blur=6)
        stroke(self.img, [(knee[0] + side * 12, knee[1] + 34),
                          (calf[0] + side * 8, calf[1] - 6)], 2.4,
               (150, 88, 90, 46), blur=7)

    def speedo_brief(self):
        """The green brief, white dots, and a plain groin pouch.

        The dots stop at the pouch: it is one smooth panel with a seam, so
        the pattern cannot run over it. The waistband is the top edge.
        """
        brief = catmull([(426, 662), (438, 712), (460, 764), (486, 790),
                         (512, 800), (538, 790), (564, 764), (586, 712),
                         (598, 662), (574, 650), (512, 646), (450, 650)],
                        10, closed=True)
        bmask = mask_of([brief])
        cast_shadow(self.img, bmask, offset=(0.0, 7.0), blur=7.0, alpha=100)
        paint_solid(self.img, bmask, SPEEDO_GREEN, 255)
        form_shade(self.img, bmask, soft=18.0, ambient=0.74, relief=0.42,
                   gloss=0.16, shininess=16)
        edge_ao(self.img, bmask, radius=1.6, strength=0.38,
                tint=(6, 40, 22))
        # Waistband: a darker band along the top edge, with a lit roll.
        band = ImageChops.multiply(
            mask_of([[(430, 660), (594, 660), (590, 678),
                      (512, 682), (434, 678)]]), bmask)
        paint_solid(self.img, band, SPEEDO_DARK, 225)
        stroke(self.img, [(434, 664), (512, 668), (590, 664)], 1.5,
               SPEEDO_LIGHT + (120,), blur=1.2)
        # The pouch is masked out before the dots are painted, so no dot is
        # ever clipped by its edge.
        pouch = catmull([(512, 706), (540, 722), (552, 762), (546, 802),
                         (512, 824), (478, 802), (472, 762), (484, 722)],
                        10, closed=True)
        pmask = mask_of([pouch])
        dots = layer()
        rng = random.Random(41)
        for _ in range(52):
            x = rng.uniform(430, 596)
            y = rng.uniform(662, 798)
            px, py = int(x * PX), int(y * PX)
            if bmask.getpixel((px, py)) < 100:
                continue
            if pmask.getpixel((px, py)) > 20:
                continue
            dot(dots, x, y, rng.uniform(2.8, 4.6),
                (246, 248, 242, 225), blur=0.4)
        dots.putalpha(ImageChops.multiply(dots.getchannel("A"), bmask))
        self.img.alpha_composite(dots)
        # The pouch sits proud of the dotted panels.
        cast_shadow(self.img, pmask, offset=(0.0, 4.0), blur=5.0, alpha=90)
        paint_solid(self.img, pmask, (36, 150, 82), 255)
        form_shade(self.img, pmask, soft=10.0, ambient=0.76, relief=0.46,
                   gloss=0.18, shininess=18)
        edge_ao(self.img, pmask, radius=1.2, strength=0.34,
                tint=(4, 36, 18))
        stroke(self.img, [(512, 716), (512, 762), (512, 816)], 1.5,
               SPEEDO_DARK + (100,), blur=1.2)
        # The high-cut leg openings, with a lit rim and a dark inside.
        for side in (-1, 1):
            stroke(self.img, [(512 + side * 32, 794),
                              (512 + side * 62, 768),
                              (512 + side * 84, 714)], 3.0,
                   SPEEDO_DARK + (150,), blur=1.8)
            stroke(self.img, [(512 + side * 30, 788),
                              (512 + side * 60, 762),
                              (512 + side * 80, 712)], 1.2,
                   SPEEDO_LIGHT + (110,), blur=1.2)

    def suspenders(self):
        """Two rainbow straps from the waistband over the shoulders."""
        for side in (-1, 1):
            path = [(512 + side * 50, 688), (512 + side * 56, 560),
                    (512 + side * 62, 430), (512 + side * 72, 340),
                    (512 + side * 80, 280), (512 + side * 76, 262)]
            strap = mask_of([tube(path, [14, 14, 14, 14, 13])])
            cast_shadow(self.img, strap, offset=(2.0, 5.0), blur=5.0,
                        alpha=95)
            paint_solid(self.img, strap, (240, 238, 232), 255)
            edges = layer()
            for i, colour in enumerate(RAINBOW):
                shift = -11.0 + i * 4.4
                stroke(edges, [(x + side * shift, y) for x, y in path],
                       4.8, colour + (255,), blur=0.5)
            edges.putalpha(ImageChops.multiply(edges.getchannel("A"),
                                               strap))
            self.img.alpha_composite(edges)
            form_shade(self.img, strap, soft=8.0, ambient=0.78, relief=0.30,
                       gloss=0.10, shininess=12)
            edge_ao(self.img, strap, radius=1.0, strength=0.24)
            # The brass clip that grips the waistband.
            clip = mask_of([[(512 + side * 42, 676),
                             (512 + side * 60, 676),
                             (512 + side * 60, 698),
                             (512 + side * 42, 698)]])
            paint_solid(self.img, clip, BRASS, 250)
            edge_ao(self.img, clip, radius=1.0, strength=0.40)

    def belt(self, torso_poly=None):
        """A leather belt over the shirt hem, with a steel frame buckle.

        The old belt was one flat brown lozenge with a solid pale ring on
        it: a shape cut from construction paper. Leather has a lit top
        edge, stitching and a sheen, and a buckle is a frame with a prong
        through it, not a plate with a hole drawn on it.
        """
        # The strap runs wider than the body and is cut by the body's own
        # outline, so it passes round the waist instead of closing in a
        # pointed oval on the belly.
        # The top of the strap reaches a few units up under the bare belly,
        # so no line of body colour can sit between the skin and the belt.
        band = [(396, 587), (628, 587), (630, 624), (512, 644), (394, 624)]
        poly = catmull(band, 8, closed=True)
        mask = mask_of([poly])
        if torso_poly is not None:
            hips = catmull([(408, 594), (512, 588), (616, 594), (620, 668),
                            (512, 706), (404, 668)], 12, closed=True)
            mask = ImageChops.multiply(mask,
                                       mask_of([torso_poly, hips]))
        cast_shadow(self.img, mask, offset=(3.0, 7.0), blur=7.0, alpha=110)
        paint_solid(self.img, mask, (56, 32, 30), 255)
        form_shade(self.img, mask, soft=14.0, ambient=0.62, relief=0.46,
                   gloss=0.24, shininess=18)
        edge_ao(self.img, mask, radius=1.6, strength=0.36, tint=(20, 8, 10))
        # A lit top edge, a dark underside: the band is a strap with two
        # sides, not a filled outline.
        stroke(self.img, [(404, 595), (512, 593), (620, 595)], 2.0,
               (186, 140, 110, 140), blur=1.8)
        stroke(self.img, [(404, 620), (512, 640), (620, 620)], 2.4,
               (24, 10, 12, 165), blur=2.6)
        # A soft sheen down the middle of the leather, and its grain.
        stroke(self.img, [(432, 606), (512, 616), (592, 606)], 6.0,
               (150, 104, 84, 58), blur=6.0)
        grain = random.Random(23)
        fleck = layer()
        for _ in range(110):
            dot(fleck, grain.uniform(416, 608), grain.uniform(596, 634),
                grain.uniform(0.3, 0.7), (152, 110, 92, 18), blur=0.4)
        fleck.putalpha(ImageChops.multiply(fleck.getchannel("A"), mask))
        self.img.alpha_composite(fleck)
        # Stitching, a hair in from the top and bottom edges.
        stitch = layer()
        for x in range(404, 621, 7):
            dot(stitch, x, 599, 1.2, (214, 186, 156, 155), blur=0.4)
        for step in range(19):
            u = step / 18.0
            dot(stitch, 404 + 216 * u, 617 + 19 * math.sin(math.pi * u),
                1.2, (214, 186, 156, 155), blur=0.4)
        stitch.putalpha(ImageChops.multiply(stitch.getchannel("A"), mask))
        self.img.alpha_composite(stitch)
        # Punched holes on the free end, left of the buckle.
        for hx in (444, 462, 480):
            dot(self.img, hx, 613, 2.8, (26, 12, 12, 210), blur=0.6)
            dot(self.img, hx, 612, 2.2, (18, 8, 8, 255), blur=0.5)
        # The frame buckle: an open rectangle of steel, dark leather seen
        # through it, a prong across it and a rivet on the bar.
        outer = [(491, 594), (535, 594), (537, 636), (489, 636)]
        inner = [(498, 601), (528, 601), (530, 629), (496, 629)]
        hole = mask_of([inner])
        paint_solid(self.img, hole, (34, 16, 18), 225)
        frame = ImageChops.subtract(mask_of([outer]), hole)
        cast_shadow(self.img, frame, offset=(2.0, 4.0), blur=4.0, alpha=120)
        paint_solid(self.img, frame, (150, 158, 174), 255)
        form_shade(self.img, frame, soft=5.0, ambient=0.58, relief=0.50,
                   gloss=0.55, shininess=24)
        edge_ao(self.img, frame, radius=1.0, strength=0.34, tint=(40, 46, 60))
        stroke(self.img, [(493, 597), (533, 597)], 1.4,
               (250, 252, 255, 215), blur=1.0)
        stroke(self.img, [(491, 633), (535, 633)], 1.4,
               (58, 64, 78, 200), blur=1.2)
        # The prong crosses the frame, so it needs an edge of its own: a
        # bare light line on light steel read as a scratch on the metal.
        stroke(self.img, [(494, 616), (532, 611)], 4.2, (128, 136, 152, 255))
        stroke(self.img, [(494, 612.8), (532, 607.8)], 1.4,
               (232, 238, 248, 230), blur=0.8)
        stroke(self.img, [(494, 618.6), (532, 613.6)], 1.4,
               (62, 68, 84, 200), blur=0.9)
        dot(self.img, 492, 614, 2.6, (170, 178, 194, 255))
        dot(self.img, 492, 613, 1.2, (255, 255, 255, 220))
        # The keeper loop that holds the free end down.
        keep = [(560, 594), (578, 594), (578, 632), (560, 632)]
        kmask = mask_of([keep])
        paint_solid(self.img, kmask, (54, 32, 28), 255)
        form_shade(self.img, kmask, soft=6.0, ambient=0.70, relief=0.30,
                   gloss=0.10, shininess=12)
        edge_ao(self.img, kmask, radius=1.2, strength=0.36, tint=(16, 6, 8))

    def keychain(self, x=438.0, y=634.0):
        """A key ring on the belt: keys, a folding tool and a brass bell.

        It hangs on the left hip, clear of the hand that holds the staff,
        so it reads at stage size as a bright little cluster. The bell has
        a loop, a slit and a clapper: a bell shape alone reads as a bead.
        """
        ring = ImageChops.subtract(
            mask_of([ring_points(x, y, 7.5, 9.0, angle=0.10)]),
            mask_of([ring_points(x, y, 4.6, 6.0, angle=0.10)]))
        cast_shadow(self.img, ring, offset=(2.0, 5.0), blur=4.0, alpha=100)
        paint_solid(self.img, ring, (168, 176, 192), 255)
        form_shade(self.img, ring, soft=3.0, ambient=0.56, relief=0.44,
                   gloss=0.56, shininess=26)
        edge_ao(self.img, ring, radius=0.9, strength=0.36, tint=(20, 24, 34))
        stroke(self.img, ring_points(x, y - 0.6, 7.0, 8.4, angle=0.10),
               1.0, (246, 250, 255, 170), blur=0.6, closed=True)
        # Four chain links down to the bell.
        for step in range(3):
            lx = x + 2.0 + step * 1.8
            ly = y + 11.0 + step * 8.0
            link = ImageChops.subtract(
                mask_of([ring_points(lx, ly, 4.6, 6.4, angle=0.35)]),
                mask_of([ring_points(lx, ly, 2.6, 4.2, angle=0.35)]))
            paint_solid(self.img, link, (150, 158, 176), 250)
            edge_ao(self.img, link, radius=0.6, strength=0.34)
        # The bell.
        bx, by = x + 9.0, y + 76.0
        loop = ImageChops.subtract(
            mask_of([ring_points(bx, by - 17, 5.6, 5.6)]),
            mask_of([ring_points(bx, by - 17, 3.0, 3.0)]))
        paint_solid(self.img, loop, (152, 160, 178), 255)
        edge_ao(self.img, loop, radius=0.5, strength=0.30)
        bell = catmull([(bx - 5, by - 12), (bx + 5, by - 12),
                        (bx + 8, by - 4), (bx + 10, by + 2),
                        (bx + 15, by + 10), (bx + 15, by + 14),
                        (bx - 15, by + 14), (bx - 15, by + 10),
                        (bx - 10, by + 2), (bx - 8, by - 4)], 8,
                       closed=True)
        bmask = mask_of([bell])
        cast_shadow(self.img, bmask, offset=(2.0, 4.0), blur=4.0, alpha=105)
        paint_solid(self.img, bmask, BRASS, 255)
        form_shade(self.img, bmask, soft=5.0, ambient=0.52, relief=0.50,
                   gloss=0.55, shininess=24)
        edge_ao(self.img, bmask, radius=1.0, strength=0.38, tint=(40, 22, 4))
        # The lip, the slit and the clapper.
        stroke(self.img, [(bx - 15, by + 13), (bx - 5, by + 15),
                          (bx + 5, by + 15), (bx + 15, by + 13)], 2.4,
               (255, 218, 148, 150), blur=0.9)
        stroke(self.img, [(bx - 10, by + 14), (bx + 10, by + 14)], 2.2,
               (54, 30, 6, 230), blur=0.6)
        dot(self.img, bx, by + 17, 3.6, (70, 44, 12, 235))
        dot(self.img, bx, by + 17, 2.3, (196, 158, 88, 240))
        dot(self.img, bx - 4.0, by - 3.0, 2.6, (255, 244, 208, 220), blur=0.8)
        dot(self.img, bx - 5.0, by - 5.0, 1.2, (255, 255, 255, 250))
        # Two keys on the ring, and a small folding wrench beside them.
        for kx, ky, ang, length in ((x - 10, y + 58, -0.50, 27.0),
                                    (x - 15, y + 70, -0.20, 31.0)):
            dx, dy = math.cos(ang), math.sin(ang)
            bow = ImageChops.subtract(
                mask_of([ring_points(kx, ky, 5.2, 6.4, angle=ang)]),
                mask_of([ring_points(kx, ky, 2.8, 3.8, angle=ang)]))
            paint_solid(self.img, bow, (160, 168, 184), 250)
            edge_ao(self.img, bow, radius=0.5, strength=0.30)
            start = (kx + dx * 5.0, ky + dy * 5.0)
            end = (kx + dx * length, ky + dy * length)
            stroke(self.img, [start, end], 3.0, (150, 158, 176, 255),
                   blur=0.5)
            stroke(self.img, [start, end], 0.9, (238, 244, 252, 170),
                   blur=0.3)
            for tooth in (0.62, 0.82):
                tx = kx + dx * length * tooth
                ty = ky + dy * length * tooth
                stroke(self.img, [(tx, ty),
                                  (tx - dy * 4.0, ty + dx * 4.0)], 2.4,
                       (150, 158, 176, 255), blur=0.4)
        # A folding tool: a short steel bar with an open jaw.
        tx, ty = x + 30.0, y + 56.0
        stroke(self.img, [(tx, ty), (tx + 13.0, ty + 9.0)], 3.4,
               (146, 154, 172, 255), blur=0.5)
        stroke(self.img, [(tx - 2.0, ty - 4.0), (tx + 2.0, ty + 3.0),
                          (tx + 8.0, ty - 1.0)], 2.6,
               (146, 154, 172, 255), blur=0.4)
        dot(self.img, tx + 13.0, ty + 9.0, 2.6, (110, 118, 136, 255))
        dot(self.img, tx + 13.0, ty + 9.0, 1.2, (240, 246, 255, 200))


def _mid(points):
    xs = [p[0] for p in points]
    return (sum(xs) / len(xs), 0.0)


# ---------------------------------------------------------------------------
# head
# ---------------------------------------------------------------------------

# A human skull. The old head was a wide ellipse with a separate jaw block
# and pointed ears, which read as a mascot; this is one silhouette, widest
# at the temples, angled in below the cheekbone and narrowing to the chin.
# The eye and mouth anchors do not move, because every overlay frame is
# registered against them.
HEAD_CY = 130.0
HEAD_SIDE = [
    (0.0, -96.0), (26.0, -93.0), (46.0, -80.0), (59.0, -58.0),
    (67.0, -30.0), (70.0, -4.0), (67.0, 22.0), (58.0, 46.0),
    (46.0, 66.0), (33.0, 83.0), (19.0, 94.0), (0.0, 100.0),
]


def head_outline(cx=FACE_CX, squash=1.0, shift=0.0, grow=1.0):
    """The head's own silhouette: one closed ring from crown to chin.

    `grow` scales it about the head's centre. The hair uses it to get a cap
    that follows the skull instead of a shape of its own.
    """
    right = [(cx + x * squash * grow + shift, HEAD_CY + y * grow)
             for x, y in HEAD_SIDE]
    left = [(cx - x * squash * grow + shift, HEAD_CY + y * grow)
            for x, y in HEAD_SIDE[1:-1]]
    return right + left[::-1]

# The head only ever paints inside these boxes, so its blurs stay cheap.
HEAD_BOX = (int(344 * PX), 0, int(680 * PX), int(320 * PX))


def head_layer(yaw=0.0, eyes="open", mouth="rest", skin=True,
               expression=None, pitch=0.0, dy=0.0, hat=False):
    """Render the head as its own layer.

    `yaw` -1..1 turns the face: features slide and the far cheek narrows, which
    is what the turn_left/turn_right overlays need. `pitch` 0..1 tips it
    forward for a bow, and `dy` drops it onto the shortened neck.
    """
    box = HEAD_BOX
    if dy > 0:
        box = (box[0], box[1], box[2], box[3] + int(dy * PX))
    with sub(box) as canvas:
        _paint_head(canvas, yaw, eyes, mouth, skin, expression, pitch,
                    hat=hat)
    out = Image.new("RGBA", (CW, CH), (0, 0, 0, 0))
    out.alpha_composite(canvas, (int(box[0]), int(box[1] + dy * PX)))
    return out


def head_art(expression=None, mouth=None, tilt=0.0, bow=0.0, hat=False,
             yaw=0.0):
    """One head on the full board, tipped or bowed exactly as Figure sets it.

    `head_layer` paints the skull; a tilt rotates it about the neck and a bow
    shortens it towards the chin and drops it onto the shortened neck. `yaw`
    turns the face for the body-turn frames. The per-mood mouth frames are
    cut from this, so they land on the mood's own head pixel for pixel.
    """
    head = head_layer(yaw=yaw, expression=expression,
                      mouth=mouth or "rest", pitch=bow, hat=hat)
    head = finish_layer(head)
    if tilt and not bow:
        head = head.rotate(tilt, resample=Image.BICUBIC,
                           center=(FACE_CX * PX, 226.0 * PX))
    if bow:
        chin = 232.0 * PX
        factor = 1.0 - 0.18 * bow
        crop = head.crop((0, 0, head.width, int(chin)))
        crop = crop.resize((crop.width, max(1, int(crop.height * factor))),
                           Image.LANCZOS)
        out = layer()
        out.alpha_composite(crop, (0, int(chin - crop.height + 170.0 * bow * PX)))
        return out
    return head


def _paint_head(canvas, yaw=0.0, eyes="open", mouth="rest", skin=True,
                expression=None, pitch=0.0, hat=False):
    cx = FACE_CX
    shift = yaw * 16.0
    squash = 1.0 - abs(yaw) * 0.16
    cfg = EXPRESSIONS.get(expression or "", {})

    face_mask = mask_of([catmull(head_outline(cx, squash, shift), 10,
                                 closed=True)])
    if skin:
        # A warm, mid skin tone. The old near-white fill left the face
        # chalky; the shadow models need a base tone to darken.
        paint_solid(canvas, face_mask, (240, 194, 172), 255)
        # Skin is not one colour. Blood near the surface warms the cheeks,
        # the nose and the chin; the temples go a shade cooler; the forehead
        # catches the key light. One flat tone is the strongest
        # "this is vector art" cue a face can carry.
        tone = layer()
        pen = ImageDraw.Draw(tone)
        pen.ellipse(scale_points(ellipse_box(cx + shift, 176, 46, 32)),
                    fill=(238, 172, 168, 110))
        pen.ellipse(scale_points(ellipse_box(cx - 10 + shift * 0.6, 108,
                                             46, 28)),
                    fill=(255, 240, 232, 80))
        for side in (-1, 1):
            pen.ellipse(scale_points(ellipse_box(cx + shift + side * 36,
                                                 168, 17, 20)),
                        fill=(236, 138, 146, 52))
            pen.ellipse(scale_points(ellipse_box(cx + shift + side * 46,
                                                 118, 20, 30)),
                        fill=(196, 146, 156, 40))
            pen.ellipse(scale_points(ellipse_box(cx + shift + side * 30,
                                                 204, 22, 16)),
                        fill=(206, 150, 154, 34))
        tone = soft_blur(tone, 13 * PX)
        tone.putalpha(ImageChops.multiply(tone.getchannel("A"), face_mask))
        canvas.alpha_composite(tone)
        # Model the head as a volume: the flat light fill is only the base
        # colour, and without this the face is a pale oval with no turn to it.
        form_shade(canvas, face_mask, soft=24.0, ambient=0.70, relief=0.42,
                   gloss=0.08, shininess=18)
        # The side away from the key light, the hollow under the cheekbone
        # and the shadow the hairline throws across the forehead.
        shade = layer()
        pen = ImageDraw.Draw(shade)
        # Shadows on skin are warm and brown, not violet: a purple shadow
        # is what makes a painted face look like plastic.
        pen.ellipse(scale_points(ellipse_box(cx + 32, 150, 30, 58)),
                    fill=(138, 88, 80, 138))
        pen.ellipse(scale_points(ellipse_box(cx - 42, 156, 18, 44)),
                    fill=(130, 94, 94, 62))
        pen.ellipse(scale_points(ellipse_box(cx, 94, 56, 16)),
                    fill=(138, 88, 86, 68))
        # The sockets and the jaw go darker still. A face is darker in its
        # hollows than the average of its skin, and those hollows are what
        # the eye reads as a skull under the surface.
        for s in (-1, 1):
            pen.ellipse(scale_points(ellipse_box(cx + s * 30, 142, 20, 15)),
                        fill=(142, 94, 90, 64))
            pen.ellipse(scale_points(ellipse_box(cx + s * 44, 192, 16, 22)),
                        fill=(150, 100, 96, 50))
        pen.ellipse(scale_points(ellipse_box(cx, 218, 24, 11)),
                    fill=(150, 100, 100, 58))
        shade = soft_blur(shade, 9 * PX)
        shade.putalpha(ImageChops.multiply(shade.getchannel("A"), face_mask))
        canvas.alpha_composite(shade)
        for (hx, hy, hr, amount) in ((-26, 96, 24, 26), (22, 158, 15, 18)):
            glow = layer()
            ImageDraw.Draw(glow).ellipse(
                scale_points(ellipse_box(cx + hx, hy, hr, hr * 0.8)),
                fill=(255, 246, 238, amount))
            glow = soft_blur(glow, 8 * PX)
            glow.putalpha(ImageChops.multiply(glow.getchannel("A"), face_mask))
            canvas.alpha_composite(glow)

    # The turn overlay is a head only. It lies on the resting body, which
    # already has the bare neck and shoulders: any neck or yoke painted
    # here showed as a pale bib over the chest.


    # Normal ears: a small shell on the side of the skull, level with the
    # eyes and the nose. The old head had pointed fins out past the temples.
    for side in (-1, 1):
        ex = cx + side * 65 * squash + shift * 0.7
        ear = mask_of([catmull([(ex - side * 1, 130), (ex + side * 6, 136),
                                (ex + side * 8, 149), (ex + side * 5, 160),
                                (ex, 163)], 10, closed=True)])
        paint_solid(canvas, ear, (218, 168, 148), 255)
        form_shade(canvas, ear, soft=6.0, ambient=0.52, gloss=0.10,
                   shininess=14)
        edge_ao(canvas, ear, radius=1.4, strength=0.34, tint=(136, 84, 78))
        # The shell of the ear: a fold, a shadow inside it, a lit rim.
        stroke(canvas, [(ex + side * 2.5, 138), (ex + side * 6, 148),
                        (ex + side * 4.5, 157)], 1.5, (152, 96, 92, 170),
               blur=0.9)
        dot(canvas, ex + side * 3.5, 151, 2.4, (140, 82, 80, 120), blur=1.0)
        stroke(canvas, [(ex + side * 1.5, 135), (ex + side * 6.5, 141)], 1.2,
               (255, 244, 238, 95), blur=1.0)

    if skin:
        # Bone structure under the skin: brow, cheekbone, jaw and chin.
        # Without these the face is flat vector fill.
        brow_dy = cfg.get("brow", (0.0, 0.0, 0.0))
        for side in (-1, 1):
            bx = cx + side * EYE_DX * squash + shift
            # A heavy, flat brow sits low over the eye. A high, arched one
            # is the single strongest feminine cue on a face.
            inner_y = EYE_Y - 12 + brow_dy[0]
            mid_y = EYE_Y - 16 + brow_dy[1]
            outer_y = EYE_Y - 14 + brow_dy[2]
            # Black brows under the short crop: one tapered stroke with a
            # soft tail, not the two parallel bars of the old face.
            # A real brow is thick at its inner end and tapers to a fine
            # tail towards the temple. One even bar reads as a marker line.
            stroke(canvas, [(bx - side * 20, inner_y + 2),
                            (bx - side * 6, mid_y),
                            (bx + side * 17, outer_y + 2)], 4.4,
                   (24, 17, 24, 238), blur=1.4)
            stroke(canvas, [(bx - side * 4, mid_y + 1.5),
                            (bx + side * 19, outer_y + 2.5)], 1.1,
                   (36, 26, 36, 110), blur=1.3)
            stroke(canvas, [(bx - side * 18, inner_y - 2),
                            (bx - side * 5, mid_y - 3),
                            (bx + side * 13, outer_y - 2)], 0.9,
                   (198, 170, 170, 74), blur=1.3)
            dot(canvas, cx + shift + side * 40, 168, 13,
                (238, 130, 152, 52), blur=8)
        # Cheekbones: a lit ridge with the hollow of the cheek below it.
        for side in (-1, 1):
            stroke(canvas, [(cx + shift + side * 24, 158),
                            (cx + shift + side * 40, 150),
                            (cx + shift + side * 52, 138)], 3.2,
                   (255, 242, 230, 108 if side < 0 else 74), blur=3.0)
            stroke(canvas, [(cx + shift + side * 20, 188),
                            (cx + shift + side * 42, 180),
                            (cx + shift + side * 56, 156)], 5.2,
                   (134, 80, 78, 92), blur=4.2)
            # The hollow between the cheekbone and the jaw.
            dot(canvas, cx + shift + side * 52, 176, 14,
                (136, 82, 80, 62), blur=7)
        # Jawline: the shadow that separates the jaw from the neck.
        stroke(canvas, [(cx - 46, 162), (cx - 29, 194), (cx, 220),
                        (cx + 29, 194), (cx + 46, 162)], 5.4,
               (146, 94, 92, 92), blur=4.0)
        dot(canvas, cx + shift * 0.4, 210, 14, (255, 246, 238, 70), blur=6)
        dot(canvas, cx + shift * 0.4, 216, 8, (255, 250, 244, 100), blur=4.5)
        dot(canvas, cx, 226, 32, (120, 66, 96, 78), blur=9)
        # Nose: bridge, tip, two nostrils, lit ridge. The nostrils are what
        # stop it reading as a smudge above the lips.
        nx = cx + shift * 0.7
        # The bridge stands proud of the cheeks, so one side of it is lit
        # and the other is in shadow, all the way from the brow to the tip.
        stroke(canvas, [(nx - 4, 144), (nx - 3, 158), (nx + 1, 170)], 1.6,
               (255, 242, 232, 62), blur=2.0)
        stroke(canvas, [(nx + 5, 146), (nx + 6, 160), (nx + 7, 172)], 3.8,
               (162, 100, 92, 92), blur=3.2)
        stroke(canvas, [(nx - 3, 148), (nx - 2, 162), (nx + 2, 174)], 2.0,
               (218, 158, 142, 52), blur=2.4)
        dot(canvas, nx + 1, 173, 5.4, (255, 250, 244, 72), blur=2.6)
        # Alar shadows either side of the tip, and the crease where each
        # wing meets the cheek: what stops a nose reading as a pale dot.
        for side in (-1, 1):
            dot(canvas, nx + side * 11.5, 176, 6.0, (152, 94, 90, 88),
                blur=2.6)
            stroke(canvas, [(nx + side * 5.0, 180), (nx + side * 10.5, 184),
                            (nx + side * 13.5, 180)], 2.2,
                   (138, 78, 78, 128), blur=1.7)
            dot(canvas, nx + side * 9.0, 180, 2.6, (114, 56, 62, 190),
                blur=0.8)
        stroke(canvas, [(nx - 14, 182), (nx, 187), (nx + 14, 182)], 1.8,
               (146, 88, 88, 100), blur=1.3)
        stroke(canvas, [(nx - 4, 188), (nx + 4, 188)], 1.1,
               (206, 146, 146, 70), blur=1.2)
        # Skin grain: a few faint speckles so the cheeks are not vector fill.
        grain = random.Random(41)
        for _ in range(18):
            dot(canvas, cx + grain.uniform(-42, 42),
                grain.uniform(122, 200), grain.uniform(0.6, 1.2),
                (198, 146, 156, 18), blur=0.6)

        # Fine features. Every mark in this block is small enough to vanish
        # in a thumbnail and to read as modelling at full size: hair in the
        # brows, the crease above the lid, the folds beside the mouth, the
        # philtrum, the bow of the lip, the point of the chin.
        for side in (-1, 1):
            bx = cx + side * EYE_DX * squash + shift
            # Brow hairs, laid along the direction the brow grows.
            for hair in range(8):
                t = hair / 7.0
                hx = bx - side * (14.0 - 27.0 * t)
                hy = EYE_Y - 17 + brow_dy[1] + t * 2.4
                stroke(canvas, [(hx, hy), (hx + side * 6.5, hy - 2.2)], 0.9,
                       (38, 26, 34, 178), blur=0.5)
            # The crease above the lid: the socket reads as a socket because
            # of this line, not because of the orb inside it.
            stroke(canvas, [(bx - 15, EYE_Y - 12), (bx, EYE_Y - 17),
                            (bx + 15, EYE_Y - 12)], 1.6,
                   (146, 88, 84, 96), blur=1.6)
            # Under-eye bag, and one lash past the outer corner.
            stroke(canvas, [(bx - 11, EYE_Y + 14), (bx, EYE_Y + 16),
                            (bx + 11, EYE_Y + 13)], 1.2,
                   (158, 100, 118, 36), blur=1.6)
            stroke(canvas, [(bx + side * 15, EYE_Y - 6),
                            (bx + side * 21, EYE_Y - 11)], 0.9,
                   (56, 28, 40, 180), blur=0.5)
            # Nasolabial fold: from the wing of the nose to the lip corner.
            stroke(canvas, [(cx + shift + side * 15, 183),
                            (cx + shift + side * 22, 197),
                            (cx + shift + side * 26, 211)], 2.2,
                   (146, 88, 108, 34), blur=2.6)
            dot(canvas, cx + shift + side * 27, 206, 3.0,
                (138, 80, 100, 54), blur=1.8)
            # Temple hollow under the hairline.
            dot(canvas, cx + shift + side * 48 * squash, 118, 9,
                (150, 100, 120, 40), blur=6)
        # Philtrum: two soft ridges with the groove between them, then the
        # bow of the upper lip.
        for side in (-1, 1):
            stroke(canvas, [(cx + shift + side * 3.0, 186),
                            (cx + shift + side * 4.2, 192)], 0.9,
                   (150, 94, 112, 72), blur=0.7)
            stroke(canvas, [(cx + shift + side * 1.5, 190),
                            (cx + shift + side * 7.0, 189),
                            (cx + shift + side * 12.0, 192)], 1.3,
                   (196, 110, 130, 98), blur=1.0)
        stroke(canvas, [(cx + shift, 187), (cx + shift, 191)], 0.8,
               (162, 104, 120, 56), blur=0.7)
        # The crease under the lower lip, and the lit point of the chin.
        stroke(canvas, [(cx - 12, 214), (cx, 216), (cx + 12, 214)], 1.5,
               (156, 98, 116, 38), blur=2.0)
        dot(canvas, cx + shift * 0.4, 202, 5.0, (255, 248, 242, 54), blur=3.0)
        # A few freckles over the bridge of the nose, and a finer grain than
        # the first pass. Kept faint on purpose: at stage size a heavy dusting
        # reads as dirt on the face rather than as skin.
        dust = random.Random(97)
        for _ in range(14):
            dot(canvas, cx + dust.uniform(-30, 30),
                dust.uniform(158, 180), dust.uniform(0.5, 0.8),
                (190, 138, 140, 20), blur=0.5)
        for _ in range(10):
            dot(canvas, cx + dust.uniform(-52, 52),
                dust.uniform(120, 206), dust.uniform(0.7, 1.2),
                (206, 158, 166, 10), blur=0.6)
        # A shaved jaw: the stubble line is a tone, not a beard. It runs
        # under the cheeks and over the chin, which is what stops the lower
        # face reading as a smooth, hairless mask.
        beard = layer()
        pen = ImageDraw.Draw(beard)
        pen.ellipse(scale_points(ellipse_box(cx + shift, 198, 35, 26)),
                    fill=(150, 112, 118, 54))
        # The shadow a shaved moustache leaves over the upper lip.
        pen.ellipse(scale_points(ellipse_box(cx + shift, 186, 26, 8)),
                    fill=(146, 106, 108, 44))
        beard = soft_blur(beard, 8 * PX)
        beard.putalpha(ImageChops.multiply(beard.getchannel("A"),
                                           face_mask))
        canvas.alpha_composite(beard)
        # Facial hair: a short goatee on the chin with a thin moustache above
        # the lip. It is kept small and close to the bone on purpose. At
        # stage size a full beard reads as a mask, not as hair.
        tuft = layer()
        pen = ImageDraw.Draw(tuft)
        # The chin patch: narrow under the lip, then out to the width of the
        # jaw. A tapered shape reads as a trimmed goatee; a plain oval reads
        # as a smudge.
        patch = catmull([(cx + shift * 0.8 - 9, 209),
                         (cx + shift * 0.8 - 14, 215),
                         (cx + shift * 0.8 - 16, 222),
                         (cx + shift * 0.8 - 11, 228),
                         (cx + shift * 0.8, 231),
                         (cx + shift * 0.8 + 11, 228),
                         (cx + shift * 0.8 + 16, 222),
                         (cx + shift * 0.8 + 14, 215),
                         (cx + shift * 0.8 + 9, 209),
                         (cx + shift * 0.8 + 4, 207),
                         (cx + shift * 0.8 - 4, 207)], 8, closed=True)
        pen.polygon(scale_points(patch), fill=(34, 29, 38, 208))
        # Two moustache halves, parted at the philtrum and dropping at the
        # outer ends. They sit above the upper lip; the lip stays clear.
        for side in (-1, 1):
            wing = catmull(ring_points(cx + shift + side * 10.5, 185.2,
                                       13.0, 2.7, angle=side * 0.14,
                                       samples=26), 6, closed=True)
            pen.polygon(scale_points(wing), fill=(34, 29, 38, 196))
        tuft = soft_blur(tuft, 1.8 * PX)
        tuft.putalpha(ImageChops.multiply(tuft.getchannel("A"), face_mask))
        canvas.alpha_composite(tuft)
        # Short strokes over the patch give the hair a direction, so the
        # goatee reads as hair and not as a smudge of tone.
        strands = layer()
        hair_rng = random.Random(29)
        for _ in range(56):
            a = hair_rng.uniform(0, math.pi * 2)
            r = math.sqrt(hair_rng.random())
            hx = cx + shift * 0.8 + math.cos(a) * 13.0 * r
            hy = 221 + math.sin(a) * 10.0 * r
            length = hair_rng.uniform(3.5, 7.5)
            stroke(strands, [(hx, hy), (hx + hair_rng.uniform(-1.2, 1.2),
                                        hy + length)],
                   hair_rng.uniform(0.5, 0.9),
                   (74, 66, 80, 120) if hair_rng.random() < 0.6
                   else (16, 13, 20, 150), blur=0.5)
        for side in (-1, 1):
            for hair in range(5):
                hx = cx + shift + side * (3.0 + 3.0 * hair)
                stroke(strands, [(hx, 183.6 + hair * 0.25),
                                 (hx + side * 3.0, 185.4 + hair * 0.4)],
                       0.6, (70, 62, 76, 100), blur=0.5)
        strands.putalpha(ImageChops.multiply(strands.getchannel("A"),
                                             face_mask))
        canvas.alpha_composite(strands)
        # Skin sheen: the forehead, the bridge and the tip of the nose and
        # the cheekbones catch broad, soft highlights. Skin is slightly
        # wet, and a skin surface with no specular reads as clay.
        for (hx, hy, rx, ry, amount) in ((-12, 104, 34, 16, 26),
                                         (-1, 152, 7, 16, 40),
                                         (-1, 170, 5, 5, 52),
                                         (-30, 146, 12, 6, 22),
                                         (30, 146, 12, 6, 14)):
            sheen = layer()
            ImageDraw.Draw(sheen).ellipse(
                scale_points(ellipse_box(cx + shift * 0.6 + hx, hy, rx, ry)),
                fill=(255, 250, 244, amount))
            sheen = soft_blur(sheen, 6 * PX)
            sheen.putalpha(ImageChops.multiply(sheen.getchannel("A"),
                                               face_mask))
            canvas.alpha_composite(sheen)
        # Crow's feet: two short lines at the outer corner of each eye, the
        # first mark a face gathers beside the eye.
        for side in (-1, 1):
            ex = cx + shift + side * (EYE_DX * squash + 14)
            for k, dy in ((0.0, -3.0), (2.6, 3.0)):
                stroke(canvas, [(ex, EYE_Y + dy),
                                (ex + side * (6.0 + k), EYE_Y + dy * 1.6)],
                       0.8, (156, 98, 116, 44), blur=1.0)
        # Pores: a fine field of darker specks over the whole face, clipped
        # to the skin. Real skin at this size is never a smooth fill.
        pore = random.Random(53)
        speck = layer()
        for _ in range(120):
            dot(speck, cx + shift + pore.uniform(-54, 54),
                pore.uniform(98, 212), pore.uniform(0.35, 0.7),
                (186, 132, 140, 14), blur=0.4)
        speck.putalpha(ImageChops.multiply(speck.getchannel("A"),
                                           face_mask))
        canvas.alpha_composite(speck)

    if skin:
        # `eyes="none"`: the head with no eyes at all. The blink, gaze and
        # wink overlays lay this head down first, so the socket is the base
        # face's own skin and no pale patch shows round the shut lid.
        if eyes != "none":
            draw_eyes(canvas, eyes=eyes, yaw=yaw, expression=expression,
                      pitch=pitch)
        # `mouth="none"` paints the head with no mouth at all. The viseme
        # overlays need that: they lay a whole head over the base and put
        # the new mouth on it, so no old lip shows round the new one.
        if mouth != "none":
            # An explicit viseme wins; otherwise the expression's own mouth
            # is drawn. `mouth` defaults to "rest", which used to shadow
            # every expression mouth and left happy/sad/excited wearing the
            # same seam.
            shape = mouth if mouth not in (None, "", "rest") else cfg.get(
                "mouth", mouth or "rest")
            draw_mouth(canvas, shape, yaw=yaw)
    draw_hair(canvas, yaw=yaw, pitch=pitch, hat=hat)
    return canvas


EXPRESSIONS = {
    # brow: vertical offset of the inner, middle and outer brow (negative is
    # up). lid: how far the upper lid drops over the orb. wide: orb scale.
    # gaze_dy: iris shift. mouth: a key in MOUTHS.
    "happy": dict(brow=(-3.0, -8.0, -3.0), lid=0.0, wide=0.96,
                  gaze_dy=-1.0, mouth="smile", smile_eyes=True),
    "sad": dict(brow=(-13.0, -4.0, 6.0), lid=0.36, wide=0.94,
                gaze_dy=3.5, mouth="frown"),
    # A glare keeps the eyes open. A lid dropped half way (as it was) closed
    # them to pale slits, so the anger read as a blank stare.
    "angry": dict(brow=(16.0, 6.0, -10.0), lid=0.20, wide=1.04,
                  gaze_dy=0.5, mouth="snarl"),
    "surprised": dict(brow=(-8.0, -17.0, -10.0), lid=-0.20, wide=1.22,
                      gaze_dy=0.0, mouth="o"),
    "stressed": dict(brow=(-11.0, 3.0, -6.0), lid=0.28, wide=0.98,
                     gaze_dy=1.0, mouth="wince"),
    # Three more, for the feeling combos: wide-eyed delight, a sideways
    # look with a brow up, and a half-lidded smirk.
    "excited": dict(brow=(-6.0, -15.0, -8.0), lid=-0.14, wide=1.14,
                    gaze_dy=-2.0, mouth="grin"),
    "uncertain": dict(brow=(1.0, -12.0, 5.0), lid=0.16, wide=1.0,
                      gaze_dy=-2.0, gaze_dx=6.5, mouth="wobble"),
    "sarcastic": dict(brow=(0.0, -4.0, 7.0), lid=0.44, wide=0.98,
                      gaze_dy=1.0, gaze_dx=-3.5, mouth="smirk"),
    # The summoning face: brows driven down, lids low, mouth pressed shut.
    # Hell Soul is not a shout; it is him holding something in.
    "possessed": dict(brow=(13.0, 4.0, -8.0), lid=0.10, wide=1.06,
                      gaze_dy=0.5, mouth="press"),
}


def draw_eyes(canvas, eyes="open", yaw=0.0, expression=None, pitch=0.0):
    """Both eyes. An expression only moves the lid, iris and lid line: the
    socket and the orb stay on their anchors, so the frame still stacks over
    the resting body."""
    shift = yaw * 16.0
    squash = 1.0 - abs(yaw) * 0.16
    cfg = EXPRESSIONS.get(expression or "", {})
    # Tipping the head down drops the lids and the gaze: what makes a bow
    # read as looking at the floor rather than leaning sideways.
    lid = float(cfg.get("lid", 0.0)) + 0.40 * pitch
    wide = float(cfg.get("wide", 1.0))
    gaze_dy = float(cfg.get("gaze_dy", 0.0)) + 3.0 * pitch
    for side in (-1, 1):
        ex = FACE_CX + side * EYE_DX * squash + shift
        state = eyes
        if eyes == "wink":
            state = "closed" if side < 0 else "open"
        if state == "left":
            state = "open"
        if cfg.get("smile_eyes"):
            # A curved lash line reads as joy at a glance, where a squinted
            # open eye reads as a squint.
            stroke(canvas, [(ex - 16, EYE_Y + 2), (ex - 5, EYE_Y - 7),
                            (ex + 5, EYE_Y - 7), (ex + 16, EYE_Y + 2)], 2.8,
                   (58, 30, 42, 220), blur=0.9)
            stroke(canvas, [(ex - 13, EYE_Y - 1), (ex, EYE_Y - 9),
                            (ex + 13, EYE_Y - 1)], 1.3,
                   (255, 226, 220, 145), blur=1.2)
            stroke(canvas, [(ex - 15, EYE_Y + 9), (ex, EYE_Y + 12),
                            (ex + 15, EYE_Y + 9)], 1.6,
                   (206, 140, 150, 105), blur=2.0)
            continue
        if state == "closed":
            # A closed lid: the orb's own opening filled with the face's skin
            # tone, a shaded socket behind it, the lid crease above and the
            # lash line where the lids meet. The old pale oval was brighter
            # than the shaded face round it and read as a white bandage.
            dot(canvas, ex, EYE_Y, 17, (128, 88, 104, 62), blur=6)
            stroke(canvas, [(ex - 16, EYE_Y - 11), (ex, EYE_Y - 15),
                            (ex + 16, EYE_Y - 11)], 2.4,
                   (156, 108, 124, 46), blur=2.6)
            lid_mask = mask_of([catmull([(ex - 18, EYE_Y - 1),
                                         (ex - 8, EYE_Y - 8),
                                         (ex + 8, EYE_Y - 8),
                                         (ex + 18, EYE_Y - 1),
                                         (ex + 8, EYE_Y + 6),
                                         (ex - 8, EYE_Y + 6)],
                                        8, closed=True)])
            paint_solid(canvas, lid_mask, (212, 160, 138), 255,
                        blur=2.4 * PX)
            dot(canvas, ex, EYE_Y - 4, 11, (255, 226, 210, 22), blur=4)
            # The upper lid sits in the socket's own shade: a soft band over
            # the top of the lid keeps it from reading as a pale oval.
            lid_shade = layer()
            ImageDraw.Draw(lid_shade).ellipse(
                scale_points(ellipse_box(ex, EYE_Y - 7, 21, 9)),
                fill=(142, 88, 86, 92))
            lid_shade = soft_blur(lid_shade, 2.2 * PX)
            lid_shade.putalpha(ImageChops.multiply(
                lid_shade.getchannel("A"), lid_mask))
            canvas.alpha_composite(lid_shade)
            # The crease above the lid, and the soft recess under the brow.
            stroke(canvas, [(ex - 17, EYE_Y - 5), (ex, EYE_Y - 11),
                            (ex + 17, EYE_Y - 5)], 1.8,
                   (136, 80, 76, 140), blur=1.6)
            # The lash line: the lids meet in a shallow curve that turns up
            # at each corner, with a darker outer end.
            stroke(canvas, [(ex - 16, EYE_Y - 1), (ex - 5, EYE_Y + 4),
                            (ex + 5, EYE_Y + 4), (ex + 16, EYE_Y - 1)],
                   2.4, (50, 22, 38, 242), blur=0.8)
            stroke(canvas, [(ex - 11, EYE_Y + 6), (ex, EYE_Y + 9),
                            (ex + 11, EYE_Y + 5)], 1.4,
                   (255, 212, 200, 118), blur=1.2)
            dot(canvas, ex + side * 15, EYE_Y - 2, 1.6,
                (255, 250, 244, 85), blur=0.7)
            continue
        # A soft sclera set in a shadowed socket: a glowing disc read as a
        # doll's eye once the face stopped being a cartoon oval.
        irid_dx = ({"open": 0.0, "left": -4.5, "right": 4.5}.get(eyes, 0.0)
                   + float(cfg.get("gaze_dx", 0.0)))
        irid_dy = gaze_dy
        dot(canvas, ex, EYE_Y, 15, (128, 90, 120, 52), blur=6)
        stroke(canvas, [(ex - 17, EYE_Y - 7), (ex, EYE_Y - 12),
                        (ex + 17, EYE_Y - 7)], 3.2, (158, 110, 138, 36),
               blur=3)
        box = (int((ex - 24) * PX), int((EYE_Y - 20) * PX),
               int((ex + 24) * PX), int((EYE_Y + 20) * PX))

        def _ay(dy):
            return EYE_Y + dy * wide

        almond = catmull([(ex - EYE_W, _ay(-1)), (ex - 7.5, _ay(-EYE_H)),
                          (ex + 7.5, _ay(-EYE_H)), (ex + EYE_W, _ay(-1)),
                          (ex + 7.5, _ay(EYE_H - 0.5)),
                          (ex - 7.5, _ay(EYE_H - 0.5))], 8, closed=True)
        with sub(box) as eye:
            lid_mask = mask_of([almond])
            ix, iy = ex + irid_dx, EYE_Y + irid_dy
            # A soft sclera, shaded under the lid and warmed at the bottom:
            # the orb reads as an eye instead of a glowing disc on skin.
            paint_solid(eye, lid_mask, (224, 214, 210), 248)
            dot(eye, ix, iy - 7, 17, (128, 150, 200, 95), blur=4.5)
            dot(eye, ix, iy + 8, 14, (206, 168, 178, 70), blur=4.0)
            # The red sits on a faint glow of its own, so the iris burns
            # instead of reading as a flat disc of paint.
            dot(eye, ix, iy, IRIS_R + 2.4, (255, 52, 32, 44), blur=3.2)
            dot(eye, ix, iy, IRIS_R + 1.2, (78, 6, 12, 255))
            dot(eye, ix, iy, IRIS_R + 0.2, IRIS_DEEP + (255,))
            dot(eye, ix, iy, IRIS_R - 1.4, IRIS + (255,))
            # The lower iris catches bounce light from the cheek, so it is
            # hotter than the top that sits under the lid: a flat disc of
            # one colour is the first thing that reads as glass.
            dot(eye, ix, iy + IRIS_R * 0.34, IRIS_R * 0.60,
                (255, 132, 92, 150), blur=1.8)
            # Radial fibres and a limbal ring: without them the iris is a
            # flat disc that turns into a dot when the frame is scaled down.
            for fibre in range(16):
                a = math.pi * 2 * fibre / 16.0
                stroke(eye, [(ix + math.cos(a) * 3.2,
                              iy + math.sin(a) * 3.2),
                             (ix + math.cos(a) * (IRIS_R - 0.4),
                              iy + math.sin(a) * (IRIS_R - 0.4))], 0.85,
                       (255, 206, 184, 120 if fibre % 2 else 168))
            stroke(eye, ring_points(ix, iy, IRIS_R + 0.4, IRIS_R + 0.4), 1.3,
                   (46, 2, 5, 232), closed=True)
            stroke(eye, ring_points(ix, iy, IRIS_R - 1.5, IRIS_R - 1.5), 0.8,
                   (255, 168, 128, 92), closed=True)
            # The upper lid throws a shadow across the top of the eyeball.
            # Without it the eye is a bright disc sitting on the face.
            dot(eye, ix, iy - IRIS_R * 0.9, IRIS_R * 1.2,
                (96, 66, 78, 118), blur=2.6)
            dot(eye, ix, iy, 3.0, (8, 18, 44, 255))
            # One large window catchlight, a smaller one opposite it and a
            # faint bounce at the bottom: a wet cornea, not a painted dot.
            dot(eye, ix - 2.5, iy - 2.9, 2.2, (255, 255, 255, 252))
            dot(eye, ix + 2.9, iy + 2.8, 1.2, (255, 232, 214, 195))
            dot(eye, ix, iy + IRIS_R * 0.62, IRIS_R * 0.30,
                (255, 148, 104, 118), blur=1.5)
            # The lid throws a shadow clear across the top of the eyeball,
            # iris included, and the corners sit in shadow too. An eyeball
            # with even light on it is the last thing that reads as a doll.
            lash_shade = layer()
            ImageDraw.Draw(lash_shade).ellipse(
                scale_points(ellipse_box(ex, EYE_Y - 13, EYE_W + 4, 10)),
                fill=(92, 86, 108, 150))
            lash_shade = soft_blur(lash_shade, 3.0 * PX)
            lash_shade.putalpha(
                ImageChops.multiply(lash_shade.getchannel("A"), lid_mask))
            eye.alpha_composite(lash_shade)
            for s in (-1, 1):
                dot(eye, ex + s * (EYE_W - 2.0), EYE_Y + 1.0, 4.2,
                    (150, 116, 116, 120), blur=1.8)
            eye.putalpha(ImageChops.multiply(eye.getchannel("A"), lid_mask))
        # `box` is in board pixels; the canvas may itself be a crop of it.
        canvas.alpha_composite(
            eye, (int(box[0] - _ORIGIN[0]), int(box[1] - _ORIGIN[1])))
        # Upper lid over the orb: the edge drops with the expression, and the
        # lash line rides the edge instead of waving above the eye. The lid
        # stops below the brow so a heavy expression cannot paint it out.
        edge = EYE_Y - EYE_H - 0.5 + max(0.0, lid) * 19.0 * wide
        if lid > 0:
            # Only the part of the eye opening above the lid edge: a wider
            # patch covered the socket and read as a pale block on the cheek.
            cover = ImageChops.multiply(
                mask_of([almond]),
                mask_of([[(ex - 30, EYE_Y - 24), (ex + 30, EYE_Y - 24),
                          (ex + 30, edge + 4), (ex - 30, edge + 4)]]))
            paint_solid(canvas, cover, (246, 212, 204), 255, blur=1.2 * PX)
        stroke(canvas, [(ex - EYE_W - 1, edge + 4), (ex - 7, edge),
                        (ex + 7, edge), (ex + EYE_W + 1, edge + 4)],
               2.6, (46, 20, 34, 240), blur=0.8)
        # No separate lashes and no wing at the corner: a heavy line that
        # follows the lid and stops at it is what reads as a male eye.
        # Tear duct at the inner corner, a lit lower lid at the outer one.
        dot(canvas, ex - side * 15, EYE_Y + 1, 1.3, (208, 150, 156, 105),
            blur=0.5)
        dot(canvas, ex + side * 16, EYE_Y - 2, 1.8, (255, 250, 244, 85),
            blur=0.7)
        stroke(canvas, [(ex - 12, EYE_Y + 7), (ex, EYE_Y + 10),
                        (ex + 12, EYE_Y + 6)], 1.1, (255, 228, 222, 96),
               blur=1.0)


MOUTHS = {
    # width, vertical offset, height, open, teeth, tongue
    # A mouth is about two fifths of the face's width. The set below was
    # built around 34 units on a face 140 wide, which is a small, doll-like
    # mouth; every width has been scaled up to a human proportion.
    "closed": dict(w=44, top=0, h=0, open=False, teeth=False, tongue=False),
    # The base body's own mouth: a whisper of a seam, so any viseme overlay
    # drawn on top simply covers it instead of needing a skin patch.
    "rest": dict(w=44, top=0, h=0, open=False, teeth=False, tongue=False,
                 faint=True, curve=-1.5),
    "open": dict(w=48, top=-12, h=31, open=True, teeth=True, tongue=True),
    "round": dict(w=37, top=-10, h=26, open=True, teeth=False, tongue=True),
    "funnel": dict(w=30, top=-10, h=30, open=True, teeth=True, tongue=False),
    "wide": dict(w=52, top=-8, h=20, open=True, teeth=True, tongue=False),
    "fv": dict(w=39, top=-8, h=15, open=True, teeth=True, tongue=False),
    "kg": dict(w=37, top=-9, h=22, open=True, teeth=True, tongue=False),
    "l": dict(w=36, top=-9, h=22, open=True, teeth=True, tongue=True),
    # Expression mouths. `curve` lifts (smile) or drops (frown) the seam.
    "smile": dict(w=54, top=-3, h=0, open=False, teeth=False, tongue=False,
                  curve=9.0),
    "frown": dict(w=44, top=1, h=0, open=False, teeth=False, tongue=False,
                  curve=-13.0),
    "press": dict(w=34, top=0, h=0, open=False, teeth=False, tongue=False,
                  curve=0.0),
    "o": dict(w=31, top=-9, h=27, open=True, teeth=False, tongue=True),
    # Teeth held shut and bared: the mouth of a man who is angry, not a
    # straight white bar across the face.
    "snarl": dict(w=46, top=-5, h=18, open=True, teeth=True, tongue=False,
                  clench=True),
    # A wince is a grimace with the lips pulled at one corner, so it does
    # not read as the same bar with a different name.
    "wince": dict(w=44, top=-7, h=20, open=True, teeth=True, tongue=False,
                  clench=True, skew=4.0),
    # Excited is a full grin; uncertain and sarcastic live in the seam: one
    # side up (`skew`), which is what turns a smile into a smirk.
    "grin": dict(w=56, top=-4, h=23, open=True, teeth=True, tongue=True),
    "smirk": dict(w=47, top=0, h=0, open=False, teeth=False, tongue=False,
                  curve=9.0, skew=-7.0),
    "wobble": dict(w=40, top=1, h=0, open=False, teeth=False, tongue=False,
                   curve=-2.0, skew=5.0),
}


def draw_mouth(canvas, shape="closed", yaw=0.0):
    spec = MOUTHS.get(shape, MOUTHS["closed"])
    shift = yaw * 16.0
    cx, cy = FACE_CX + shift, MOUTH_Y + spec["top"]
    w, h = spec["w"], spec["h"]

    # Everything stays inside the lips. Long lip lines used to run past the
    # opening and left whiskers across the cheeks at stage size.
    faint = bool(spec.get("faint"))
    # A closed mouth is nearly all seam, so its line runs close to the full
    # width of the lips. An open one needs the rim inside the opening.
    inner = w * (0.86 if not spec["open"] else 0.70)

    # Lower lip: a soft pad, not a line.
    dot(canvas, cx, cy + 9 + h * 0.22, w * 0.44,
        LIP + (60 if faint else 96,), blur=4.2)
    # Upper lip: a soft shadow that stops at the mouth corners.
    stroke(canvas, [(cx - inner, cy - 2), (cx - w * 0.24, cy - 6),
                    (cx, cy - 4), (cx + w * 0.24, cy - 6),
                    (cx + inner, cy - 2)], 2.6,
           (120, 46, 64, 112 if faint else 170), blur=1.6)

    curve = float(spec.get("curve", 0.0))
    skew = float(spec.get("skew", 0.0))
    if not spec["open"]:
        # Lips catch light like wet skin: a darker upper lip with the bow at
        # the philtrum, a fuller lit lower lip, and the shadow it drops on
        # the chin. This is what turns a drawn seam into a mouth.
        weight = 0.72 if faint else 1.0
        for s in (-1, 1):
            stroke(canvas, [(cx + s * inner * 0.88, cy - 0.5),
                            (cx + s * w * 0.30, cy - 5.6),
                            (cx + s * 2.2, cy - 4.2)], 3.6,
                   (166, 84, 96, int(150 * weight)), blur=1.5)
        dot(canvas, cx, cy + 8.6, w * 0.40, (198, 112, 114,
                                            int(115 * weight)), blur=3.2)
        dot(canvas, cx - w * 0.08, cy + 7.2, w * 0.18,
            (255, 226, 218, int(64 * weight)), blur=2.0)
        stroke(canvas, [(cx - w * 0.34, cy + 16.5), (cx, cy + 19.0),
                        (cx + w * 0.34, cy + 16.5)], 2.8,
               (130, 68, 80, int(92 * weight)), blur=3.0)
        if curve or skew:
            # A smiling or unhappy seam, with the lip pad riding the arc.
            # `skew` tips one corner: the difference between a smile and a
            # smirk at this size.
            arc = catmull([(cx - inner * 0.94, cy - curve * 0.30),
                           (cx - inner * 0.52, cy + curve * 0.50),
                           (cx, cy + curve * 0.78),
                           (cx + inner * 0.52, cy + curve * 0.50),
                           (cx + inner * 0.94, cy - curve * 0.30)], 8)
            arc = [(x, y + skew * ((x - cx) / max(1e-6, inner)))
                   for x, y in arc]
            stroke(canvas, arc, 2.4, (92, 32, 50, 235), blur=0.9)
            stroke(canvas, [(x, y + 3.2) for x, y in arc], 2.0,
                   (198, 124, 120, 150), blur=2.0)
            for s in (-1, 1):
                dot(canvas, cx + s * inner * 0.94, cy - curve * 0.30,
                    w * 0.14, (150, 60, 82, 120), blur=1.6)
            return
        # The upper lip: two soft pads either side of the philtrum, a shade
        # darker than the skin, meeting at the seam.
        for s in (-1, 1):
            dot(canvas, cx + s * w * 0.22, cy - 2.2, w * 0.19,
                LIP_DARK + (38 if faint else 60,), blur=2.4)
        stroke(canvas, [(cx - inner * 0.92, cy + 1), (cx, cy + 3),
                        (cx + inner * 0.92, cy + 1)], 1.9,
               (92, 32, 50, 112 if faint else 230), blur=1.1)
        if not faint:
            dot(canvas, cx, cy + 7, w * 0.30, LIP + (130,), blur=2.8)
            dot(canvas, cx, cy + 8.5, w * 0.13, (255, 238, 232, 44), blur=1.8)
            for s in (-1, 1):
                dot(canvas, cx + s * w * 0.36, cy + 1.5, 1.6,
                    (120, 54, 64, 72), blur=1.0)
        return

    # Open: cavity, teeth, tongue, then a rim that hugs the opening.
    cw, ch = inner, h * 0.52
    mid = cy + h * 0.16

    def opening(rx, ry, oy, samples=44):
        """An oval opening, pulled at one corner when the mood skews it."""
        pts = ring_points(cx, oy, rx, ry, samples=samples)
        if skew:
            pts = [(x, y + skew * 0.55 * ((x - cx) / max(1e-6, cw)))
                   for x, y in pts]
        return mask_of([pts])

    cavity = opening(cw, ch, mid)
    paint_solid(canvas, cavity, MOUTH_DARK, 255)
    # The back of the mouth is darkest where the upper lip shades it and at
    # the corners. One flat dark oval over the lips reads as a hole cut in
    # the face, which is what made an open mouth look transparent.
    depth = layer()
    paint_solid(depth, opening(cw * 0.96, ch * 0.62, mid - ch * 0.66),
                (30, 9, 18), 215)
    depth = soft_blur(depth, 3.2 * PX)
    depth.putalpha(ImageChops.multiply(depth.getchannel("A"), cavity))
    canvas.alpha_composite(depth)
    if spec["tongue"]:
        paint_solid(canvas, opening(cw * 0.54, ch * 0.40, mid + ch * 0.52,
                                    samples=32),
                    (196, 88, 114), 255)

    if spec["teeth"]:
        # Clip the teeth to the opening. The rectangle is wider than the
        # cavity near its top, and the corners showed as a white slab lying
        # across the upper lip.
        clench = bool(spec.get("clench"))
        half = 0.62 if clench else 0.80
        bite = layer()
        top = mid - ch * 0.94
        bottom = mid + (ch * 0.16 if clench else -ch * 0.34)

        def lean(y, x):
            """Follow the skewed opening, so the teeth slant with it."""
            return y + (skew * 0.55 * ((x - cx) / max(1e-6, cw))
                        if skew else 0.0)

        corners = [(cx - cw * half, lean(top, cx - cw * half)),
                   (cx + cw * half, lean(top, cx + cw * half)),
                   (cx + cw * half, lean(bottom, cx + cw * half)),
                   (cx - cw * half, lean(bottom, cx - cw * half))]
        ImageDraw.Draw(bite).polygon(
            scale_points(corners + [corners[0]]), fill=TOOTH + (255,))
        bite.putalpha(ImageChops.multiply(bite.getchannel("A"), cavity))
        canvas.alpha_composite(bite)
        # Tooth separations and a shaded gum line keep a row of teeth from
        # reading as one white bar.
        for sx in (-0.40, -0.20, 0.0, 0.20, 0.40):
            tx = cx + cw * sx
            stroke(canvas, [(tx, lean(top + ch * 0.08, tx)),
                            (tx, lean(bottom - ch * 0.06, tx))],
                   0.7, (198, 188, 182, 135))
        stroke(canvas, [(cx - cw * 0.80, top + ch * 0.06),
                        (cx + cw * 0.80, top + ch * 0.06)], 1.4,
               (176, 146, 148, 120), blur=0.8)
        if clench:
            # A clenched jaw: the upper and lower teeth meet on one hard
            # shadow line, so the mouth is a bared row, not a plate. The
            # corners stay dark, which keeps the row inside the lips.
            seam = mid - ch * 0.10
            stroke(canvas, [(cx - cw * half, lean(seam, cx - cw * half)),
                            (cx + cw * half, lean(seam, cx + cw * half))],
                   1.2, (132, 104, 104, 200), blur=0.6)
            stroke(canvas, [(cx - cw * half, lean(bottom, cx - cw * half)),
                            (cx + cw * half, lean(bottom, cx + cw * half))],
                   1.8, (108, 52, 64, 165), blur=1.0)
            for s in (-1, 1):
                hx = cx + s * cw * half
                dot(canvas, hx, lean(mid - ch * 0.20, hx),
                    ch * 0.30, (78, 32, 44, 150), blur=1.6)
        else:
            stroke(canvas, [(cx - cw * 0.80, mid - ch * 0.36),
                            (cx + cw * 0.80, mid - ch * 0.36)], 0.9,
                   (200, 188, 184, 175))
            stroke(canvas, [(cx - cw * 0.72, mid - ch * 0.80),
                            (cx + cw * 0.72, mid - ch * 0.80)], 1.4,
                   (172, 140, 146, 105), blur=1.0)
    # Rim and lower-lip sheen, both clipped to the opening's own width.
    stroke(canvas, [(cx - cw, mid - ch * 0.15), (cx, mid + ch * 0.98),
                    (cx + cw, mid - ch * 0.15)], 1.8,
           (96, 34, 52, 185), blur=1.0)
    stroke(canvas, [(cx - cw * 0.66, mid + ch * 1.02),
                    (cx, mid + ch * 1.20),
                    (cx + cw * 0.66, mid + ch * 1.02)], 2.6,
           (255, 194, 200, 95), blur=2.2)


# ---------------------------------------------------------------------------
# hair
# ---------------------------------------------------------------------------

# The mohawk's red, in three stops: deep at the roots, scarlet through the
# mass, and hot where the key light catches a spike. Around it, a short black
# crop covers the sides, so the head is not bald around the crest.
HAIR_RED = (136, 16, 22)
HAIR_RED_DARK = (50, 4, 9)
HAIR_RED_LIT = (236, 62, 42)
HAIR_RED_HOT = (255, 142, 96)
HAIR_BLACK = (24, 20, 24)
HAIR_BLACK_DEEP = (10, 9, 11)
HAIR_BLACK_LIT = (98, 94, 106)


def draw_hat(canvas, yaw=0.0, pitch=0.0):
    """A black top hat, worn back on the crown so the mohawk stays.

    The crest is not flattened under the brim: the hat sits behind it, the
    way a tall hat is actually worn with a mohawk, and the red spikes break
    the hat's silhouette the way they break the head's. The band is the
    same deep red as the coat lining, so the outfit has one accent colour.
    """
    shift = yaw * 16.0
    squash = 1.0 - abs(yaw) * 0.16
    cx = FACE_CX + shift * 0.7
    drop = 5.0 * pitch
    brim_y = 106.0 + drop
    crown = catmull([
        (cx - 68 * squash, brim_y - 2), (cx - 66 * squash, 74 + drop),
        (cx - 68 * squash, 44 + drop), (cx - 72 * squash, 28 + drop),
        (cx - 62 * squash, 19 + drop), (cx - 36 * squash, 15 + drop),
        (cx + 36 * squash, 15 + drop), (cx + 62 * squash, 19 + drop),
        (cx + 72 * squash, 28 + drop), (cx + 68 * squash, 44 + drop),
        (cx + 66 * squash, 74 + drop), (cx + 68 * squash, brim_y - 2),
    ], 10, closed=True)
    crown_mask = mask_of([crown])
    brim_mask = mask_of([ring_points(cx, brim_y, 106 * squash, 15.0,
                                     angle=-0.025)])
    # The brim throws a shadow across the crop and the top of the forehead.
    stroke(canvas, [(cx - 96 * squash, 126 + drop),
                    (cx, 122 + drop),
                    (cx + 96 * squash, 126 + drop)], 13.0,
           (6, 4, 10, 46), blur=7.0)
    cast_shadow(canvas, brim_mask, offset=(2.0, 6.0), blur=6.0, alpha=120,
                tint=(8, 5, 12))
    paint_solid(canvas, brim_mask, COAT, 255)
    form_shade(canvas, brim_mask, soft=7.0, ambient=0.66, relief=0.30,
               gloss=0.34, shininess=22)
    edge_ao(canvas, brim_mask, radius=1.4, strength=0.42, tint=(3, 3, 6))
    # The brim rolls up at the sides, so its outer edge catches light.
    stroke(canvas, ring_points(cx, brim_y - 1.0, 104 * squash, 13.0,
                               angle=-0.025), 1.6,
           COAT_LIGHT + (110,), blur=1.2, closed=True)
    paint_solid(canvas, crown_mask, COAT, 255)
    form_shade(canvas, crown_mask, soft=16.0, ambient=0.60, relief=0.52,
               gloss=0.30, shininess=20)
    edge_ao(canvas, crown_mask, radius=1.8, strength=0.40, tint=(2, 2, 5))
    # The ribbon round the base of the crown.
    band = ImageChops.multiply(
        mask_of([[(cx - 80 * squash, 74 + drop),
                  (cx + 80 * squash, 74 + drop),
                  (cx + 80 * squash, brim_y - 1),
                  (cx - 80 * squash, brim_y - 1)]]), crown_mask)
    paint_solid(canvas, band, (66, 12, 20), 245)
    form_shade(canvas, band, soft=5.0, ambient=0.72, relief=0.24,
               gloss=0.18, shininess=14)
    stroke(canvas, [(cx - 66 * squash, 76 + drop),
                    (cx, 74 + drop),
                    (cx + 66 * squash, 76 + drop)], 1.4,
           (150, 72, 74, 120), blur=1.0)
    stroke(canvas, [(cx - 66 * squash, brim_y - 3),
                    (cx, brim_y - 5),
                    (cx + 66 * squash, brim_y - 3)], 2.2,
           (24, 4, 8, 180), blur=1.2)
    # A small brass slide on the ribbon, left of centre.
    bx, by = cx - 34 * squash, (74 + brim_y) / 2 + drop
    slide = mask_of([[(bx - 6, by - 9), (bx + 6, by - 9),
                      (bx + 6, by + 9), (bx - 6, by + 9)]])
    paint_solid(canvas, slide, BRASS, 245)
    form_shade(canvas, slide, soft=3.0, ambient=0.58, relief=0.44,
               gloss=0.60, shininess=26)
    stroke(canvas, [(bx - 6, by - 9), (bx + 6, by - 9)], 1.0,
           (255, 232, 178, 200), blur=0.6)
    stroke(canvas, [(bx - 4.0, by - 5), (bx + 4.0, by - 5)], 1.2,
           (54, 38, 18, 190), blur=0.5)
    # Cloth highlights: one soft column of room light and a worn crease.
    sheen = layer()
    ImageDraw.Draw(sheen).ellipse(
        scale_points(ellipse_box(cx - 38 * squash, 52 + drop, 12, 34)),
        fill=(150, 152, 176, 40))
    sheen = soft_blur(sheen, 6 * PX)
    sheen.putalpha(ImageChops.multiply(sheen.getchannel("A"), crown_mask))
    canvas.alpha_composite(sheen)
    stroke(canvas, [(cx - 40 * squash, 24 + drop),
                    (cx - 10 * squash, 19 + drop)], 1.4,
           (186, 190, 212, 105), blur=1.2)
    stroke(canvas, [(cx - 6 * squash, 24 + drop),
                    (cx + 30 * squash, 23 + drop)], 1.0,
           (10, 8, 14, 140), blur=1.6)
    # The room's rim light, at the same low strength as the hair's.
    both = ImageChops.lighter(crown_mask, brim_mask)
    rim = ImageChops.subtract(both, soft_blur(both, 1.7 * PX))
    if rim.getbbox():
        left = ImageChops.multiply(rim, mask_of([
            [(cx - 1, -40), (cx - 1, 240), (-400, 240), (-400, -40)]]))
        paint_solid(canvas, left, CYAN, 40, blur=1.1)
        paint_solid(canvas, ImageChops.subtract(rim, left), MAGENTA, 30,
                    blur=1.1)


def draw_hair(canvas, yaw=0.0, pitch=0.0, hat=False):
    """A red mohawk: one crest of spikes down the crown, short black sides.

    A mohawk reads at stage size because the skull keeps its own silhouette
    and the hair breaks it: nothing else on the head has that shape. The old
    crew cut was a dark cap over the whole skull, so at a glance the hair,
    the brows and the shadow round the eyes ran together into one mass.
    """
    shift = yaw * 16.0
    squash = 1.0 - abs(yaw) * 0.16
    cx = FACE_CX + shift * 0.7
    # Tipping the head forward brings the front of the hair down over the
    # brow: the clearest cue that he is looking at the floor.
    drop = 30.0 * pitch

    # The crop follows the skull: the head supplies the silhouette, so no
    # cap is drawn over it. It comes down to the top of each ear and runs on
    # in front of the ear as a sideburn, so the sides read as a haircut and
    # not as a black band floating above the ear.
    ear_top = 128.0
    hairline = [(cx - 74 * squash, 130),
                (cx - 68 * squash, 129),
                (cx - 62 * squash, 128),
                (cx - 56 * squash, 127),
                (cx - 50 * squash, 122),
                (cx - 44 * squash, 116 + drop * 0.40),
                (cx - 36 * squash, 110 + drop * 0.48),
                (cx - 26 * squash, 105 + drop * 0.56),
                (cx - 14 * squash, 101 + drop * 0.64),
                (cx - 2 * squash, 100 + drop * 0.68),
                (cx + 10 * squash, 101 + drop * 0.68),
                (cx + 22 * squash, 104 + drop * 0.62),
                (cx + 32 * squash, 108 + drop * 0.54),
                (cx + 40 * squash, 114 + drop * 0.46),
                (cx + 47 * squash, 122 + drop * 0.38),
                (cx + 53 * squash, 127),
                (cx + 58 * squash, 128),
                (cx + 63 * squash, 129),
                (cx + 69 * squash, 130),
                (cx + 74 * squash, 130)]
    # A sideburn is a strip of the same crop in front of the ear, tapering
    # to a point on the cheek. Without it the side hair ends above the ear
    # and the head keeps a bare band at the temple.
    burns = mask_of([
        [(cx - 56 * squash, 126), (cx - 62 * squash, 128),
         (cx - 61 * squash, 148), (cx - 58 * squash, 160),
         (cx - 55 * squash, 149), (cx - 54 * squash, 132)],
        [(cx + 56 * squash, 126), (cx + 62 * squash, 128),
         (cx + 61 * squash, 148), (cx + 58 * squash, 160),
         (cx + 55 * squash, 149), (cx + 54 * squash, 132)]])
    above = mask_of([[(cx - 400, -400), (cx - 400, 150)] + hairline
                     + [(cx + 400, 150), (cx + 400, -400)]])
    scalp = ImageChops.multiply(
        mask_of([head_outline(cx, squash, 0.0, grow=1.04)]),
        ImageChops.lighter(above, burns))

    # ---- the black crop around the crest --------------------------------
    # Short black hair covers the sides, down to the old hairline. Paint the
    # mass first, then comb short strands down the skull. A flat black cap
    # would read as a helmet, so the fill stays light and the strands carry
    # the depth.
    paint_solid(canvas, scalp, HAIR_BLACK, 238)
    form_shade(canvas, scalp, soft=9.0, ambient=0.76, relief=0.20,
               gloss=0.14, shininess=10)
    crop = random.Random(83)
    grain = layer()
    pen = ImageDraw.Draw(grain)
    for _ in range(7600):
        x = crop.uniform(cx - 84 * squash, cx + 84 * squash)
        y = crop.uniform(18.0, 180.0)
        gx, gy = x * PX - _ORIGIN[0], y * PX - _ORIGIN[1]
        if not (0 <= gx < scalp.width and 0 <= gy < scalp.height):
            continue
        if scalp.getpixel((int(gx), int(gy))) < 48:
            continue
        side = (x - cx) / max(1.0, 84 * squash)
        lean = side * 1.6
        length = crop.uniform(1.4, 4.0)
        roll = crop.random()
        if roll < 0.46:
            colour = HAIR_BLACK_DEEP + (crop.randint(130, 220),)
        elif roll < 0.84:
            colour = HAIR_BLACK + (crop.randint(90, 180),)
        else:
            colour = (86, 82, 94, crop.randint(60, 130))
        pen.line([(gx, gy), (gx + lean * PX, gy + length * PX)],
                 fill=colour, width=max(1, int(crop.uniform(0.45, 1.05) * PX)))
    # A few strands near the crown catch the key light; the rest lie dark.
    for _ in range(1500):
        x = crop.uniform(cx - 70 * squash, cx + 70 * squash)
        y = crop.uniform(20.0, 100.0)
        gx, gy = x * PX - _ORIGIN[0], y * PX - _ORIGIN[1]
        if not (0 <= gx < scalp.width and 0 <= gy < scalp.height):
            continue
        if scalp.getpixel((int(gx), int(gy))) < 48:
            continue
        pen.line([(gx, gy), (gx + crop.uniform(-1.2, 1.2) * PX,
                             gy + crop.uniform(0.8, 2.6) * PX)],
                 fill=HAIR_BLACK_LIT + (crop.randint(30, 80),),
                 width=max(1, int(crop.uniform(0.35, 0.7) * PX)))
    grain.putalpha(ImageChops.multiply(grain.getchannel("A"), scalp))
    canvas.alpha_composite(grain)

    # Broad locks lie over the fine grain, so the crop has a direction: short
    # hair falls down and away from the crest. Without them a dark fill reads
    # as a cap at stage size, because the single-pixel strands vanish.
    locks = layer()
    lpen = ImageDraw.Draw(locks)
    lock = random.Random(97)
    for _ in range(130):
        x = lock.uniform(cx - 78 * squash, cx + 78 * squash)
        y = lock.uniform(18.0, 176.0)
        gx, gy = x * PX - _ORIGIN[0], y * PX - _ORIGIN[1]
        if not (0 <= gx < scalp.width and 0 <= gy < scalp.height):
            continue
        if scalp.getpixel((int(gx), int(gy))) < 48:
            continue
        side = (x - cx) / max(1.0, 84 * squash)
        length = lock.uniform(4.0, 9.5)
        bend = lock.uniform(-1.4, 1.4)
        top = lock.random()
        if top < 0.30:
            colour = (92, 88, 102, lock.randint(45, 85))
        elif top < 0.62:
            colour = (46, 42, 50, lock.randint(70, 120))
        else:
            colour = (9, 8, 10, lock.randint(120, 190))
        lpen.line([(gx, gy),
                   (gx + (side * 2.0 + bend) * PX, gy + length * 0.55 * PX),
                   (gx + (side * 3.4) * PX, gy + length * PX)],
                  fill=colour, width=max(1, int(lock.uniform(0.7, 1.5) * PX)),
                  joint="curve")
    locks.putalpha(ImageChops.multiply(locks.getchannel("A"), scalp))
    canvas.alpha_composite(locks)

    # A short crop ends in separate hairs, not a drawn line. A soft shadow
    # under the hairline sets the edge on the skin.
    line = layer()
    stroke(line, [(x, y + 3.0 + drop * 0.12) for x, y in hairline], 4.0,
           (24, 16, 18, 72), blur=3.2)
    canvas.alpha_composite(line)

    # A cut hairline is made of separate hairs. Tiny strands cross the edge
    # onto the skin, which is what stops the crop reading as a black helmet.
    edge = layer()
    epen = ImageDraw.Draw(edge)
    whisker = random.Random(89)
    for _ in range(220):
        t = whisker.random() * (len(hairline) - 1)
        j = min(len(hairline) - 2, int(t))
        f = t - j
        x = hairline[j][0] * (1 - f) + hairline[j + 1][0] * f
        y = hairline[j][1] * (1 - f) + hairline[j + 1][1] * f
        gx, gy = x * PX - _ORIGIN[0], y * PX - _ORIGIN[1]
        if not (0 <= gx < scalp.width and 0 <= gy < scalp.height):
            continue
        epen.line([(gx, gy - 1.0 * PX),
                   (gx + whisker.uniform(-1.0, 1.0) * PX,
                    gy + whisker.uniform(1.0, 3.6) * PX)],
                  fill=(16, 13, 16, whisker.randint(150, 225)),
                  width=max(1, int(whisker.uniform(0.3, 0.55) * PX)))
    canvas.alpha_composite(edge)

    # One cold sheen over each temple, so the black has a form and is not a
    # flat fill. Clipped to the scalp, it stops at the hairline.
    sheen = layer()
    draw = ImageDraw.Draw(sheen)
    for side in (-1, 1):
        draw.ellipse(
            scale_points(ellipse_box(cx + side * 44 * squash, 58, 22, 40)),
            fill=(150, 154, 172, 48))
        draw.ellipse(
            scale_points(ellipse_box(cx + side * 62 * squash, 98, 12, 18)),
            fill=(120, 124, 140, 30))
    sheen = soft_blur(sheen, 5 * PX)
    sheen.putalpha(ImageChops.multiply(sheen.getchannel("A"), scalp))
    canvas.alpha_composite(sheen)

    # The room's rim light touches the crop as well as the crest, at a low
    # strength so the silhouette does not turn into a pale outline.
    band = ImageChops.subtract(scalp, soft_blur(scalp, 1.5 * PX))
    if band.getbbox():
        paint_solid(canvas, band, CYAN, 22, blur=1.0)

    # The hat goes over the crop and behind the crest: the hair is a cap,
    # the hat is worn on it, and only the mohawk stands in front of both.
    # It is a tool he puts on, so it is drawn only when the frame asks for it.
    if hat:
        draw_hat(canvas, yaw=yaw, pitch=pitch)

    # ---- the crest ------------------------------------------------------
    # The strip is about a third of the skull wide, from the forehead
    # hairline over the crown. Its front edge tapers into the black crop,
    # and the spikes grow out of the mass at different heights and leans: a
    # row of equal wedges read as a paper fan, not as hair.
    dy = 13.0 * pitch
    base = catmull([(x, y + dy) for x, y in [
        (cx - 20, 110), (cx - 25, 100), (cx - 28, 88), (cx - 28, 74),
        (cx - 25, 62), (cx - 18, 54), (cx - 8, 50), (cx + 4, 49),
        (cx + 15, 52), (cx + 23, 59), (cx + 27, 70), (cx + 28, 84),
        (cx + 27, 96), (cx + 22, 106), (cx + 18, 112),
        (cx + 10, 107), (cx + 2, 111), (cx - 7, 106), (cx - 13, 110),
    ]], 10, closed=True)
    spike_specs = (
            (-29, 100, 52, 8, -10), (-24, 92, 34, 8, -8),
            (-19, 80, 18, 8, -5), (-13, 64, 5, 8, -3),
            (-5, 58, 1, 8, -1), (4, 56, 2, 8, 2),
            (13, 66, 10, 8, 4), (19, 78, 24, 8, 7),
            (25, 90, 40, 8, 9), (30, 102, 58, 8, 11),
            (-16, 104, 86, 7, -5), (12, 106, 92, 7, 5),
            (0, 98, 74, 7, 0),
            # Loose clumps at the sides break the outline: a mohawk edge
            # is never one clean line.
            (-33, 84, 58, 6, -13), (34, 86, 62, 6, 14),
            (-30, 70, 40, 5, -11), (31, 68, 42, 5, 12))
    spikes = []
    for x0, y0, tip, half, lean in spike_specs:
        spikes.append([(cx + x0 - half, y0 + dy),
                       (cx + x0 + lean, tip + dy),
                       (cx + x0 + half, y0 + dy)])
    hair_mask = mask_of([base] + spikes)

    # Hair stands off the skin, so it drops a shadow on the forehead. Without
    # it the crest sits on the head like a cut-out.
    cast_shadow(canvas, hair_mask, offset=(2.0, 5.0), blur=4.5, alpha=125,
                tint=(34, 4, 8))
    paint_solid(canvas, hair_mask, HAIR_RED, 255)
    form_shade(canvas, hair_mask, soft=7.0, ambient=0.82, relief=0.42,
               gloss=0.40, shininess=26)
    edge_ao(canvas, hair_mask, radius=1.1, strength=0.30, tint=(22, 2, 5))
    # The roots are dark where the crest leaves the scalp, so the red mass
    # does not sit on the head as a flat shape. Four soft bands make a fade
    # without a hard line of their own.
    roots = layer()
    for ry, alpha, band_w in ((116, 130, 7.0), (110, 95, 9.0),
                              (104, 62, 12.0), (98, 30, 15.0)):
        stroke(roots, [(cx - 30, ry + dy), (cx, ry - 2 + dy),
                       (cx + 30, ry + dy)], band_w,
               (40, 3, 8, alpha), blur=7.0)
    # Two partings break the mass into clumps.
    for px_, alpha in ((-9, 70), (8, 55)):
        stroke(roots, [(cx + px_, 106 + dy), (cx + px_ * 1.3, 74 + dy),
                       (cx + px_ * 1.5, 46 + dy)], 2.6,
               (34, 3, 8, alpha), blur=4.0)
    roots.putalpha(ImageChops.multiply(roots.getchannel("A"), hair_mask))
    canvas.alpha_composite(roots)

    # Each spike is lit as its own blade: the edge towards the key light
    # catches a warm highlight, the far edge drops into shade, and a hot
    # line runs up the middle. That is what makes the crest read as a mass
    # of separate spikes in space, not one red silhouette.
    blade = layer()
    bpen = ImageDraw.Draw(blade)
    for x0, y0, tip, half, lean in spike_specs:
        base_y = y0 + dy
        tip_pt = (cx + x0 + lean, tip + dy)
        left_base = (cx + x0 - half, base_y)
        right_base = (cx + x0 + half, base_y)
        bpen.line(scale_points([left_base, tip_pt]),
                  fill=(255, 178, 132, 118),
                  width=max(1, int(1.5 * PX)))
        bpen.line(scale_points([right_base, tip_pt]),
                  fill=(26, 2, 6, 150),
                  width=max(1, int(1.8 * PX)))
        bpen.line(scale_points([((left_base[0] + right_base[0]) / 2.0,
                                 base_y),
                                (tip_pt[0], tip_pt[1] + 7.0)]),
                  fill=(255, 92, 54, 68), width=max(1, int(1.0 * PX)))
    blade = soft_blur(blade, 0.8 * PX)
    blade.putalpha(ImageChops.multiply(blade.getchannel("A"), hair_mask))
    canvas.alpha_composite(blade)

    # The front of the crest ends in separate hairs, not on a cut line: a
    # few short strands cross the edge onto the crop, the way the cut end
    # of a mohawk does.
    fray = layer()
    fpen = ImageDraw.Draw(fray)
    frng = random.Random(71)
    for _ in range(34):
        fx = frng.uniform(cx - 20, cx + 20)
        fy = 110 + dy + frng.uniform(0.0, 6.0)
        fpen.line([(fx * PX - _ORIGIN[0], fy * PX - _ORIGIN[1]),
                   ((fx + frng.uniform(-2.2, 2.2)) * PX - _ORIGIN[0],
                    (fy + frng.uniform(2.5, 8.0)) * PX - _ORIGIN[1])],
                  fill=(58, 5, 10, frng.randint(120, 205)),
                  width=max(1, int(frng.uniform(0.4, 0.9) * PX)))
    canvas.alpha_composite(fray)

    # ---- texture --------------------------------------------------------
    # Each stroke runs up the crest and leans away from the centre, so the
    # mass reads as hair standing on end. Dark at the roots, scarlet through
    # the middle, hot at the tips. Everything goes into one layer clipped to
    # the crest, so this stays cheap.
    tex = random.Random(37)
    strands = layer()
    pen = ImageDraw.Draw(strands)
    ox, oy = _ORIGIN[0], _ORIGIN[1]
    for _ in range(4200):
        x = tex.uniform(cx - 54 * squash, cx + 54 * squash)
        y = tex.uniform(2.0, 122.0)
        mx, my = x * PX - ox, y * PX - oy
        if not (0 <= mx < hair_mask.width and 0 <= my < hair_mask.height):
            continue
        if hair_mask.getpixel((int(mx), int(my))) < 48:
            continue
        lean = (x - cx) * 0.14
        length = tex.uniform(3.0, 10.0)
        roll = tex.random()
        if roll < 0.58:
            colour = HAIR_RED_DARK + (tex.randint(90, 170),)
        elif roll < 0.90:
            colour = HAIR_RED_LIT + (tex.randint(55, 120),)
        else:
            colour = HAIR_RED_HOT + (tex.randint(24, 64),)
        pen.line([(mx, my), (mx + lean * PX, my - length * PX)],
                 fill=colour,
                 width=max(1, int(tex.uniform(0.45, 1.05) * PX)))
    strands.putalpha(ImageChops.multiply(strands.getchannel("A"), hair_mask))
    canvas.alpha_composite(strands)

    # One sheen down the lit side, following the crest instead of crossing
    # it, so the hair reads as a volume.
    sheen = layer()
    ImageDraw.Draw(sheen).ellipse(
        scale_points(ellipse_box(cx - 7, 36, 18, 28)),
        fill=HAIR_RED_HOT + (62,))
    sheen = soft_blur(sheen, 7 * PX)
    sheen.putalpha(ImageChops.multiply(sheen.getchannel("A"), hair_mask))
    canvas.alpha_composite(sheen)

    # The body's own rim light: cyan on the left edge, magenta on the right.
    # The crest keeps it, so the red hair belongs to the same lighting as
    # the steel arms.
    band = ImageChops.subtract(hair_mask, soft_blur(hair_mask, 1.7 * PX))
    if band.getbbox():
        left = ImageChops.multiply(band, mask_of([
            [(cx - 1, -40), (cx - 1, 240), (-400, 240), (-400, -40)]]))
        # Kept low: an even rim on both sides turns the crest into a sticker
        # with a pale outline. This is only the reflection of the room.
        paint_solid(canvas, left, CYAN, 44, blur=1.1)
        right = ImageChops.subtract(band, left)
        paint_solid(canvas, right, MAGENTA, 34, blur=1.1)

# ---------------------------------------------------------------------------
# effects
# ---------------------------------------------------------------------------

def sparks(canvas, seed=11, count=52, box=None):
    rng = random.Random(seed)
    x0, y0, x1, y1 = box or (320, 140, 704, 1500)
    for _ in range(count):
        x = rng.uniform(x0, x1)
        y = rng.uniform(y0, y1)
        r = rng.uniform(0.9, 2.6)
        color = (CYAN, MAGENTA, GOLD, VIOLET)[rng.randrange(4)]
        dot(canvas, x, y, r * 2.8, color + (44,), blur=3.0)
        dot(canvas, x, y, r, bright(color, 0.6) + (210,))


def portal(canvas, seed=5):
    """The room-change flash: rings, beams and rising light."""
    rng = random.Random(seed)
    for radius, alpha in ((380, 54), (300, 62), (210, 84)):
        glow = layer()
        ImageDraw.Draw(glow).ellipse(
            scale_points(ellipse_box(512, 800, radius * 0.62, radius)),
            fill=CYAN + (alpha,))
        canvas.alpha_composite(soft_blur(glow, 46 * PX))
    for index in range(16):
        angle = math.pi * 2 * index / 16
        length = 520 + rng.random() * 240
        x = 512 + math.cos(angle) * 76
        y = 770 + math.sin(angle) * 96
        stroke(canvas, [(x, y), (x + math.cos(angle) * length * 0.4,
                                 y + math.sin(angle) * length)],
               1.8 if index % 2 else 3.0,
               (bright(CYAN, 0.35) if index % 2 else MAGENTA) + (130,),
               blur=2.4)
    for ring, radius in enumerate((170, 235, 300)):
        stroke(canvas, [(512 + math.cos(a) * radius * 0.68,
                         780 + math.sin(a) * radius)
                        for a in np.linspace(0, 2 * math.pi, 54)],
               2.2 + ring * 0.7, (CYAN if ring % 2 else MAGENTA) + (120,),
               blur=2.6, closed=True)
    sparks(canvas, seed=seed + 1, count=95, box=(150, 60, 874, 1500))


def _flame(canvas, x, y, height, width, sway, strength=1.0):
    """One curved tongue of fire, built from three nested shapes.

    A stroked line reads as a twig and a straight cone reads as a spike.
    The centre line curves as it rises, the base is wide, and three layers
    of colour give it a hot core. The tip is allowed to wander.
    """
    wiggle = sway * 0.45
    pts = []
    for step in range(4):
        t = step / 3.0
        pts.append((x + sway * t + wiggle * math.sin(t * 2.6),
                    y - height * t))
    for w, colour, alpha, blur in (
            (width * 1.5, (140, 8, 4), 105, 9.0),
            (width * 0.9, (255, 70, 20), 165, 5.0),
            (width * 0.36, (255, 188, 88), 205, 2.4)):
        poly = tube(pts, [w, w * 0.82, w * 0.42, w * 0.10])
        mask = mask_of([poly])
        if w == width * 1.5:
            add_glow(canvas, mask, w * 1.5, colour, 0.22 * strength)
        paint_solid(canvas, mask, colour, int(alpha * strength),
                    blur=blur * PX)


def hell_soul_back(canvas, figure, strength=1.0, seed=7):
    """The Hell Soul halo: red light behind the whole figure.

    The glow is built from the figure's own alpha, not a big ellipse: a
    body-shaped aura hugs the shoulders, the coat and the staff, so the
    light belongs to him. Three nested glows give a dark red edge, a hot
    core along the silhouette, and the floor pool anchors it to the room.
    """
    s = max(0.0, min(1.0, float(strength)))
    rng = random.Random(seed)
    alpha = figure.getchannel("A")
    add_glow(canvas, alpha, 118.0, (88, 0, 8), 1.55 * s)
    add_glow(canvas, alpha, 58.0, (186, 8, 12), 1.35 * s)
    add_glow(canvas, alpha, 22.0, (255, 54, 24), 0.95 * s)
    # Light pooled on the floor, and the rings it draws there.
    for radius, alpha_pool in ((310, 80), (215, 105), (120, 95)):
        glow = layer()
        ImageDraw.Draw(glow).ellipse(
            scale_points(ellipse_box(512, 1472, radius * 0.9, 40)),
            fill=(255, 54, 24, int(alpha_pool * s)))
        canvas.alpha_composite(soft_blur(glow, 26 * PX))
    for ring, radius in enumerate((140, 225, 315)):
        arc = [(512 + math.cos(a) * radius * 0.88,
                1472 + math.sin(a) * 28)
               for a in np.linspace(0, 2 * math.pi, 48)]
        stroke(canvas, arc, 3.0 + ring * 0.7,
               (255, 74, 26, int(150 * s)), blur=2.4, closed=True)
        stroke(canvas, arc, 1.2, (255, 196, 120, int(150 * s)),
               blur=0.8, closed=True)
    # Fire rising in the room around him: broad dark tongues first, then a
    # hot core in each. The middle of each tongue is covered by the body,
    # so the flames read as coming from behind him.
    for side in (-1, 1):
        for _ in range(6):
            x = 512 + side * rng.uniform(155, 300)
            y = rng.uniform(1150, 1450)
            _flame(canvas, x, y, rng.uniform(120, 250),
                   rng.uniform(11, 21), side * rng.uniform(10, 70), s)
            dot(canvas, x, y - 4, rng.uniform(5, 9),
                (255, 214, 148, int(150 * s)), blur=5.0)


def hell_soul_front(canvas, figure, strength=1.0, seed=7):
    """Red rim light, the ring that crosses the body, and rising embers.

    `figure` is the finished body layer on its own, so its alpha channel is
    the exact silhouette: the rim light follows the coat, the staff and the
    hair, and the ring can pass over the body where the near half of it is.
    """
    s = max(0.0, min(1.0, float(strength)))
    alpha = figure.getchannel("A")
    rim = ImageChops.subtract(alpha, soft_blur(alpha, 5.0 * PX))
    if rim.getbbox():
        paint_solid(canvas, rim, (255, 96, 40), int(185 * s), blur=2.2)
    # The energy soaks the cloth and the steel, not only the outline, but
    # a light wash: a heavy one turns the black coat and the skin pink.
    wash = layer()
    paint_solid(wash, alpha, (255, 40, 16), int(20 * s))
    wash.putalpha(ImageChops.multiply(wash.getchannel("A"), alpha))
    canvas.alpha_composite(wash)
    # Flames licking up across the legs and the coat tails. These are in
    # front of the body, so the lower half of him is inside the fire.
    rng = random.Random(seed ^ 0x5EED)
    for _ in range(4):
        x = rng.uniform(350, 680)
        y = rng.uniform(1290, 1470)
        _flame(canvas, x, y, rng.uniform(90, 170),
               rng.uniform(7, 13), rng.uniform(-35, 35), s)
    # Rings of light orbit the body: the near half passes over the coat.
    for cy, rx, ry, width, alpha_ring in ((600, 250, 34, 5.0, 175),
                                          (940, 290, 42, 4.0, 140)):
        arc = [(512 + math.cos(a) * rx, cy + math.sin(a) * ry)
               for a in np.linspace(0.06, math.pi - 0.06, 44)]
        stroke(canvas, arc, width * 2.0, (255, 54, 20, int(70 * s)),
               blur=6.0)
        stroke(canvas, arc, width, (255, 110, 46, int(alpha_ring * s)),
               blur=2.2)
        stroke(canvas, arc, width * 0.32,
               (255, 236, 178, int(alpha_ring * 0.9 * s)), blur=0.9)
    # Embers rise from the floor and thin out towards the head.
    for _ in range(int(70 * s) + 18):
        x = rng.uniform(300, 724)
        y = 1490 - abs(rng.gauss(0.0, 1.0)) * 430
        r = rng.uniform(0.8, 2.8)
        dot(canvas, x, y, r * 3.0, (255, 52, 16, 56), blur=3.4)
        dot(canvas, x, y, r, (255, 196, 122, 230))
        dot(canvas, x, y, r * 0.45, (255, 250, 232, 245))


# ---------------------------------------------------------------------------
# frames
# ---------------------------------------------------------------------------

def frame_body(pose="arms_out"):
    figure = Figure(pose=pose)
    canvas = figure.img
    sparks(canvas, seed=sum(ord(c) for c in IDLE_REST.get(pose, pose)) % 997)
    return figure.draw()


def frame_overlay(kind, state):
    """An overlay frame: transparent canvas, only the changed feature."""
    canvas = layer()
    if kind == "eyes":
        # The whole head with no eyes, then the new eyes on it. A pair of
        # skin patches over the base sockets left a pale band across the
        # face for the length of every blink.
        canvas.alpha_composite(head_layer(eyes="none"))
        draw_eyes(canvas, eyes=state)
    else:
        # The viseme goes on a head with no mouth of its own. A flat skin
        # patch left a pale band across the cheeks, and leaving the base
        # mouth in place made an open mouth look transparent, because the
        # old lips showed round the new ones. The head render is
        # deterministic, so a second render lands exactly on the base head.
        canvas.alpha_composite(head_layer(mouth="none"))
        dot(canvas, FACE_CX, MOUTH_Y + 16, 26, (150, 96, 118, 45), blur=9)
        draw_mouth(canvas, state)
    # The same grade the base head carries, so the overlay matches it.
    return finish_layer(canvas)


EXPRESSION_FRAMES = ("happy", "sad", "angry", "surprised", "stressed",
                     "shrug")
# The viseme mouths the browser can ask for, one file each.
MOUTH_SHAPES = ("closed", "open", "round", "funnel", "wide", "fv", "kg",
                "l")

# The body half of each mood: pose, head tilt (degrees) and bow (0..1). A
# face alone moves a few dozen pixels on a 1536 px board, so a mood that only
# changed the eyes read as no mood at all at stage size. The arms and the
# carriage carry it across the room.
EXPRESSION_STAGE = {
    "happy": ("happy_high", 0.0, 0.0),
    "sad": ("sad_slump", 0.0, 0.12),
    "angry": ("arms_crossed", 0.0, 0.05),
    "surprised": ("excited_in", 0.0, 0.0),
    "stressed": ("uncertain", 3.5, 0.06),
    "shrug": ("shrug", 0.0, 0.0),
}


def frame_expression_mouth(name, shape):
    """The head of a mood frame wearing one viseme mouth.

    A mood picture is a whole body with its own face, so the shared mouth
    overlay would paint a blank head over the expression. This is the same
    head, at the same tilt and bow, with only the mouth changed: the browser
    can keep the mood up and move the lips at the same time.
    """
    pose, tilt, bow = EXPRESSION_STAGE.get(name, ("arms_out", 0.0, 0.0))
    expression = "uncertain" if name == "shrug" else name
    return head_art(expression, mouth=shape, tilt=tilt, bow=bow)


def frame_expression(name):
    """A full resting frame wearing one expression.

    The mood files in sepianfacemood/ are head-only art on the wide Tk
    board, so the portrait set needs its own pictures; the file name is the
    mood name the face-mood tools already use.
    """
    pose, tilt, bow = EXPRESSION_STAGE.get(name, ("arms_out", 0.0, 0.0))
    figure = Figure(pose=pose,
                    expression="uncertain" if name == "shrug" else name,
                    tilt=tilt, bow=bow)
    canvas = figure.img
    sparks(canvas, seed=sum(ord(c) for c in name) % 997)
    return figure.draw()


def frame_turn(direction):
    """The turned head, ready to paint over the resting body."""
    canvas = layer()
    canvas.alpha_composite(head_layer(yaw=-0.55 if direction == "left" else 0.55))
    return finish_layer(canvas)


def frame_teleport(base):
    """A room-change frame: the body already drawn, plus the portal flash."""
    canvas = base.copy()
    portal(canvas, seed=3)
    return canvas


def surface_grain(image, amount=0.040, block=2.6, seed=5):
    """A faint tooth over every painted surface.

    Perfectly smooth fills are what make render and paper look alike; a
    whisper of variation at roughly a pixel scale is enough to read as a
    real material, and it survives the WebP downscale the app serves.
    """
    rng = np.random.default_rng(seed)
    width, height = image.size
    nw = max(2, int(width / block))
    nh = max(2, int(height / block))
    noise = rng.normal(0.0, 1.0, (nh, nw)).astype(np.float32)
    tooth = Image.fromarray(np.clip(128.0 + noise * 30.0, 0, 255)
                            .astype(np.uint8), "L")
    tooth = tooth.resize((width, height), Image.BICUBIC)
    arr = np.asarray(image, dtype=np.float32).copy()
    alpha = arr[:, :, 3:4] / 255.0
    delta = ((np.asarray(tooth, dtype=np.float32)[:, :, None] - 128.0)
             / 128.0 * amount)
    arr[:, :, :3] = np.clip(arr[:, :, :3] * (1.0 + delta * alpha), 0, 255)
    return Image.fromarray(arr.astype(np.uint8), "RGBA")


def finish_layer(image):
    """One grade for a whole layer: key light, rim, bloom and tone.

    The part shaders model each surface on its own. This pass lights the
    whole piece as one solid from one upper-left key, so every part shares
    the same light and the picture reads as a rendered volume instead of a
    set of flat fills. It runs on the body alone and on the head alone, so
    a head overlay gets exactly the same pixels as the head of a base frame.
    """
    if image.mode != "RGBA":
        return image
    bbox = image.getchannel("A").getbbox()
    if not bbox:
        return image
    pad = 64
    box = (max(0, bbox[0] - pad), max(0, bbox[1] - pad),
           min(image.width, bbox[2] + pad), min(image.height, bbox[3] + pad))
    out = _finish_crop(image.crop(box))
    if box == (0, 0, image.width, image.height):
        return out
    full = image.copy()
    full.paste(out, (box[0], box[1]))
    return full


def _finish_crop(image):
    """The finish pass itself, on the crop whose coverage is painted."""
    arr = np.asarray(image, dtype=np.float32).copy()
    alpha = arr[:, :, 3] / 255.0
    if float(alpha.max()) <= 0.0:
        return image
    a_chan = image.getchannel("A")
    # Shape from silhouette: blur the coverage and use its slope as a normal.
    h = np.asarray(soft_blur(a_chan, 26.0), dtype=np.float32) / 255.0
    gy, gx = np.gradient(h)
    nx, ny = -gx * 3.4, -gy * 3.4
    nz = np.ones_like(nx)
    inv = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz)
    nx *= inv
    ny *= inv
    nz *= inv
    klx, kly, klz = -0.46, -0.62, 0.42
    kln = math.sqrt(klx * klx + kly * kly + klz * klz)
    klx, kly, klz = klx / kln, kly / kln, klz / kln
    lam = nx * klx + ny * kly + nz * klz
    rgb = arr[:, :, :3]
    rgb *= (1.0 + 0.60 * (lam - klz) * alpha)[:, :, None]
    # Cool rim where a surface turns away from the key: the room's light
    # wraps the right and lower edges, the way it does on a real object.
    edge = np.clip((alpha - np.asarray(soft_blur(a_chan, 7.0),
                                       dtype=np.float32) / 255.0)
                   * 2.6, 0.0, 1.0) * alpha
    facing = np.clip(-(nx * klx + ny * kly) * 1.7, 0.0, 1.0)
    rim = (edge * facing)[:, :, None]
    rgb += rim * np.array((150.0, 190.0, 255.0),
                          dtype=np.float32)[None, None, :] * 0.40
    # Soft bloom on the hot pixels: chrome, lit tracks, crest tips.
    lum = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    hot = np.clip((lum - 168.0) / 87.0, 0.0, 1.0) * alpha
    hot_img = Image.fromarray(np.clip(hot * 255.0, 0, 255).astype(np.uint8),
                              "L")
    halo = np.asarray(soft_blur(hot_img, 10.0), dtype=np.float32) / 255.0
    rgb += rgb * (halo * 0.36)[:, :, None]
    # Filmic tone: a gentle S-curve, more colour, warm light and cool shade.
    x = np.clip(rgb / 255.0, 0.0, 1.0)
    x = x + 0.14 * (x - 0.5) * (4.0 * x * (1.0 - x))
    l2 = (x[:, :, 0] * 0.299 + x[:, :, 1] * 0.587
          + x[:, :, 2] * 0.114)[:, :, None]
    x = l2 + (x - l2) * 1.16
    hi = np.clip((l2 - 0.55) / 0.45, 0.0, 1.0) * alpha[:, :, None]
    lo = np.clip((0.42 - l2) / 0.42, 0.0, 1.0) * alpha[:, :, None]
    x = x + hi * np.array((0.038, 0.020, 0.000),
                          dtype=np.float32)[None, None, :]
    x = x + lo * np.array((0.000, 0.008, 0.030),
                          dtype=np.float32)[None, None, :]
    arr[:, :, :3] = np.clip(x * 255.0, 0.0, 255.0)
    return Image.fromarray(arr.astype(np.uint8), "RGBA")


def save(image, path):
    """Downscale the supersampled board to the frame the app wants."""
    image = image.convert("RGBA").resize((W, H), Image.LANCZOS)
    image = surface_grain(image)
    # Write beside the frame, then swap it in, so a run that stops partway
    # leaves the old frame in place instead of a half-written PNG.
    tmp = path + ".tmp"
    image.save(tmp, "PNG", optimize=True)
    os.replace(tmp, path)
    return path


def build(out_dir, only=None):
    os.makedirs(out_dir, exist_ok=True)
    wanted = None
    if only:
        wanted = {name.strip().lower() for name in only if name.strip()}

    def want(name):
        return wanted is None or name.lower() in wanted

    written = []
    # Bodies are the expensive frames (a full figure each); the teleport plates
    # are those same bodies under a portal flash, so draw each one once.
    bodies = {}

    def body(pose):
        if pose not in bodies:
            bodies[pose] = frame_body(pose)
        return bodies[pose]

    if want("base"):
        for index, pose in enumerate(("arms_out", "arms_down",
                                      "arms_crossed")):
            name = "base" if index == 0 else f"base{index}"
            written.append(save(body(pose).copy(),
                                os.path.join(out_dir, f"{name}.png")))
    for name, pose in (("base_idle", "arms_out_idle"),
                       ("base1_idle", "arms_down_idle"),
                       ("base2_idle", "arms_crossed_idle")):
        if want(name):
            written.append(save(body(pose).copy(),
                                os.path.join(out_dir, f"{name}.png")))
    if want("breathing"):
        written.append(save(body("arms_out").copy(),
                            os.path.join(out_dir, "breathing.png")))
    for state, filename in (("closed", "eyes_closed"), ("left", "eyes_left"),
                            ("right", "eyes_right"), ("wink", "wink")):
        if want(filename):
            written.append(save(frame_overlay("eyes", state),
                                os.path.join(out_dir, f"{filename}.png")))
    for shape in MOUTH_SHAPES:
        if want(f"mouth-{shape}"):
            written.append(save(frame_overlay("mouth", shape),
                                os.path.join(out_dir, f"mouth-{shape}.png")))
    if want("turn_left"):
        written.append(save(frame_turn("left"),
                            os.path.join(out_dir, "turn_left.png")))
    if want("turn_right"):
        written.append(save(frame_turn("right"),
                            os.path.join(out_dir, "turn_right.png")))
    for name in EXPRESSION_FRAMES:
        if want(name):
            written.append(save(frame_expression(name),
                                os.path.join(out_dir, f"{name}.png")))
    # One mouth per mood: the expression head with each viseme, so the lips
    # can move while a mood is on screen.
    for name in EXPRESSION_FRAMES:
        for shape in MOUTH_SHAPES:
            if want(f"mouth-{shape}-{name}"):
                written.append(save(
                    frame_expression_mouth(name, shape),
                    os.path.join(out_dir, f"mouth-{shape}-{name}.png")))
    if want("teleport"):
        written.append(save(frame_teleport(body("arms_crossed")),
                            os.path.join(out_dir, "teleport.png")))
    if want("teleporta"):
        written.append(save(frame_teleport(body("arms_out")),
                            os.path.join(out_dir, "teleportA.png")))
    return written


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "AdamBody"))
    parser.add_argument("--only", nargs="*", default=None,
                        help="frame names to rebuild (default: all)")
    args = parser.parse_args()
    for path in build(args.out, args.only):
        print(path)


if __name__ == "__main__":
    main()
