#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_mouth_alignment.py -- the viseme mouths sit on the real mouth and
move it like a real face.

The gold portrait set (AdamBody/) builds every mouth in rebuild_gold_avatar.py
by warping the real mouth in base.png. Its patch centre (CX, CY) must line
up with the smile, which sits under the midpoint of the eyes. A mouth too
far right or left looks like a second mouth beside the face.

Checks:
- every visible mouth overlay (base shapes and mood mouths) has the same
  feathered mask, and that mask covers the lower cheeks and chin
- the open mouth sits on the real smile, under the eye midpoint from the
  face landmarks in make_adam_body_from_image.py (within a few pixels)
- the closed shape is a real closed-lip overlay that covers the teeth
- the open shape moves the lower lip, jaw and lower cheeks, while the
  wide shape keeps the photo smile exactly (pixels come from base.png,
  not a flat paint)
- the mask stays inside the face cut-out, so no background fringe shows
- rebuild_gold_avatar.py builds mouths by warping, not by painting ovals

Run:  ./venv/bin/python tests/test_mouth_alignment.py
No Tk, no model, no network.
"""

import os
import re
import sys

WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, WS)

import numpy as np
from PIL import Image

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def read(rel):
    with open(os.path.join(WS, rel), encoding="utf-8") as fh:
        return fh.read()


def mask_centre(path):
    """Centroid of the soft mouth mask."""

    alpha = np.asarray(Image.open(path))[..., 3]
    ys, xs = np.where(alpha > 8)
    if not len(xs):
        return None
    weight = alpha[ys, xs].astype(float)
    return ((xs * weight).sum() / weight.sum(),
            (ys * weight).sum() / weight.sum())


print("Mouth overlay alignment")

# Eye midpoint on the 1536x2304 board: the landmark cx values are source
# pixels on the 512x768 picture, so board x = cx * (1536 / 512).
builder = read("make_adam_body_from_image.py")
eye_cx = [float(v) for v in re.findall(r'"cx":\s*([0-9.]+)', builder)]
check(len(eye_cx) == 2, "two eye landmarks in the face builder", eye_cx)
eye_mid = (sum(eye_cx) / 2.0) * 3.0
print(f"  eye midpoint on the board: x = {eye_mid:.1f}")

body = os.path.join(WS, "AdamBody")
open_path = os.path.join(body, "mouth-open.png")
centre = mask_centre(open_path)
check(centre is not None, "mouth-open.png has a mouth mask")
if centre:
    print(f"  mouth patch centre: x = {centre[0]:.1f}, y = {centre[1]:.1f}")

base = Image.open(os.path.join(body, "base.png")).convert("RGBA")
base_rgb = np.asarray(base).astype(np.int16)
face_alpha = np.asarray(base)[..., 3]


def composite(shape, path=None):
    im = base.copy()
    im.alpha_composite(Image.open(
        path or os.path.join(body, f"mouth-{shape}.png")).convert("RGBA"))
    return np.asarray(im).astype(np.int16)


def diff_from_base(shape):
    arr = composite(shape)
    return np.abs(arr[..., :3] - base_rgb[..., :3]).sum(axis=2)


# The mouth warp is anchored on the face midline, under the eye midpoint.
# The mask now reaches down over the cheeks and chin, and the face
# cut-out clips it a little unevenly, so the mask centroid is not the
# mouth centre; check the builder anchor and the actual open cavity.
gold_src = read("rebuild_gold_avatar.py")
anchor = re.search(r"MOUTH_XC\s*=\s*([0-9.]+)", gold_src)
check(anchor is not None, "rebuild_gold_avatar.py has a mouth anchor")
if anchor:
    anchor_x = float(anchor.group(1))
    print(f"  mouth warp centre: x = {anchor_x:.1f}")
    check(abs(anchor_x - eye_mid) <= 8.0,
          "the mouth warp sits on the face midline, not right of it",
          f"{anchor_x:.1f} vs {eye_mid:.1f}")

open_diff = diff_from_base("open")
check(int((open_diff[405:452, 640:822] > 24).sum()) > 100,
      "the open mouth changes the mouth area")
# The dark cavity of the open mouth must cover the bright teeth of the
# smile in the middle of the mouth.
teeth_box = (slice(421, 433), slice(705, 755))
cavity_box = (slice(434, 447), slice(710, 752))
open_rgb = composite("open")
open_g = float(open_rgb[cavity_box + (1,)].mean())
cav_base_g = float(base_rgb[cavity_box + (1,)].mean())
print(f"  open cavity green: base {cav_base_g:.1f}, open mouth {open_g:.1f}")
check(open_g <= cav_base_g - 25.0,
      "the open mouth cavity covers the middle of the smile",
      f"{open_g:.1f} vs {cav_base_g:.1f}")

# Every mouth overlay (all base shapes and the mood mouths) must share the
# same mask, or the patch would jump when the face changes.
names = ["mouth-closed.png", "mouth-open.png", "mouth-round.png",
         "mouth-funnel.png", "mouth-wide.png", "mouth-fv.png",
         "mouth-kg.png", "mouth-l.png",
         "mouth-open-happy.png", "mouth-wide-sad.png",
         "mouth-round-surprised.png", "mouth-kg-singing.png"]
ref_alpha = np.asarray(Image.open(open_path))[..., 3]
bad = []
for name in names:
    path = os.path.join(body, name)
    if not os.path.isfile(path):
        bad.append((name, "missing"))
        continue
    alpha = np.asarray(Image.open(path))[..., 3]
    if not np.array_equal(alpha, ref_alpha):
        bad.append((name, "different mask"))
check(not bad, "all mouth overlays share the same feathered mask", bad)

# The patch reaches down over the lower cheeks and chin, so the jaw and
# smile folds move with the lips instead of stopping at the lip line.
for label, (px, py) in (("left lower cheek", (700, 468)),
                        ("right lower cheek", (770, 468)),
                        ("chin", (731, 492))):
    check(int(ref_alpha[py, px]) >= 140,
          f"the mouth patch covers the {label}", int(ref_alpha[py, px]))
rows = np.where(ref_alpha.max(axis=1) > 40)[0]
check(len(rows) and int(rows.max()) >= 495,
      "the mouth patch reaches the chin below the mouth",
      int(rows.max()) if len(rows) else -1)

# The patch stays inside the face cut-out: no dark background pixels are
# painted at the jaw edges, where the old oval reached past the face.
outside = face_alpha[:523] < 16
check(int(ref_alpha[:523][outside].max()) == 0,
      "the mouth patch stays inside the face cut-out",
      int(ref_alpha[:523][outside].max()))

# The closed mouth is a real closed-lip overlay: it must show a mouth and
# cover the bright teeth of the photo smile.
closed = np.asarray(Image.open(os.path.join(body, "mouth-closed.png")))
check(closed[..., 3].max() > 0,
      "mouth-closed.png is a visible closed-lip mouth, not an empty patch")
closed_rgb = composite("closed")
base_g = float(base_rgb[teeth_box + (1,)].mean())
closed_g = float(closed_rgb[teeth_box + (1,)].mean())
print(f"  teeth green: base {base_g:.1f}, closed mouth {closed_g:.1f}")
check(closed_g <= base_g - 15.0,
      "closed lips cover the teeth of the smiling mouth")

# Open vowels move the lower lip, jaw and lower cheeks down, leaving the
# rest of the photo untouched. The wide (E) mouth keeps the real smile.
low_band = open_diff[446:462, 710:752]
check(float(low_band.mean()) > 20.0,
      "the open mouth moves the lower lip down into the jaw area",
      f"{low_band.mean():.1f}")
cheek_band = open_diff[458:486, 802:816]
check(float(cheek_band.mean()) > 4.0,
      "the open mouth moves the lower cheek with the jaw",
      f"{cheek_band.mean():.1f}")
wide_diff = diff_from_base("wide")
check(float(wide_diff.mean()) < 0.05,
      "the wide mouth keeps the photo smile without a flat painted patch",
      f"{wide_diff.mean():.2f}")

# The builder must warp the real face pixels, not paint flat ovals.
check("_warp_mouth" in gold_src and "cv2.remap" in gold_src,
      "rebuild_gold_avatar.py builds mouths by warping base.png")
check("_face_plate" in gold_src and "_cheek_wx" in gold_src,
      "the warp extends skin to the edge and moves the lower cheeks")
check("_mouth_layer" not in gold_src and "clean_plate" not in gold_src,
      "the old flat painted mouth layer is gone")

print()
if FAILURES:
    print(f"FAILED: {len(FAILURES)} check(s)")
    sys.exit(1)
print("ALL PASS")
