#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""adam_pose.py - skeleton library for ControlNet pose editing.

Instruction editing cannot articulate a limb: ask InstructPix2Pix to "lift
his leg" and it either ignores the request or paints a second little person
somewhere in the frame. A pose model has no such ambiguity, because the knee
goes exactly where the skeleton puts it. This module owns the skeletons.

    from adam_pose import render_pose, POSE_NAMES
    skeleton = render_pose("walk", 3, size=512)   # PIL "RGB", black background

Coordinates are normalised (0..1, x right, y down) over a 512x512 frame, so a
skeleton is resolution independent. The 18 joints and the limb pairs are the
OpenPose convention the control model was trained on; keep that order.

Run directly for a contact sheet of every pose:

    python adam_pose.py --sheet /tmp/poses.png
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

JOINTS = ["nose", "neck", "rsho", "relb", "rwri", "lsho", "lelb", "lwri",
          "rhip", "rknee", "rank", "lhip", "lknee", "lank",
          "reye", "leye", "rear", "lear"]

# OpenPose limb list: (from, to) into JOINTS.
LIMBS = [(1, 2), (1, 5), (2, 3), (3, 4), (5, 6), (6, 7), (1, 8), (8, 9),
         (9, 10), (1, 11), (11, 12), (12, 13), (1, 0), (0, 14), (14, 16),
         (0, 15), (15, 17)]

# The palette the control model expects, one entry per limb above.
PALETTE = [(255, 0, 0), (255, 85, 0), (255, 170, 0), (255, 255, 0),
           (170, 255, 0), (85, 255, 0), (0, 255, 0), (0, 255, 85),
           (0, 255, 170), (0, 255, 255), (0, 170, 255), (0, 85, 255),
           (0, 0, 255), (85, 0, 255), (170, 0, 255), (255, 0, 255),
           (255, 0, 170), (255, 0, 85)]


def _pose(**values: float) -> Dict[str, Tuple[float, float]]:
    """Build a joint table from keyword coordinates, eyes/ears optional."""
    return {name: (float(x), float(y)) for name, (x, y) in values.items()}


def _base_standing() -> Dict[str, Tuple[float, float]]:
    return _pose(
        nose=(0.500, 0.215), neck=(0.500, 0.275),
        rsho=(0.418, 0.312), relb=(0.378, 0.452), rwri=(0.352, 0.585),
        lsho=(0.582, 0.312), lelb=(0.622, 0.452), lwri=(0.648, 0.585),
        rhip=(0.452, 0.520), rknee=(0.452, 0.690), rank=(0.452, 0.855),
        lhip=(0.548, 0.520), lknee=(0.548, 0.690), lank=(0.548, 0.855),
        reye=(0.482, 0.205), leye=(0.518, 0.205),
        rear=(0.455, 0.218), lear=(0.545, 0.218),
    )


def _with(base: Dict[str, Tuple[float, float]], **values: float):
    pose = dict(base)
    pose.update(_pose(**values))
    return pose


def _leg_lift(side: str, lift: float, forward: float = 0.0) -> Dict[str, float]:
    """A knee raised `lift` (0..1 of the leg) and pushed `forward`."""
    knee = f"{side}knee"
    ankle = f"{side}ank"
    return {knee: (0.452 if side == "r" else 0.548, 0.690 - 0.150 * lift),
            ankle: (0.452 if side == "r" else 0.548,
                    0.855 - 0.230 * lift + forward)}


def _arm(side: str, elbow: Tuple[float, float],
         wrist: Tuple[float, float]) -> Dict[str, float]:
    return {f"{side}elb": elbow, f"{side}wri": wrist}


def _march_frames() -> List[Dict[str, Tuple[float, float]]]:
    """Walk in place, front view: alternating knee raise with a small bob."""
    stand = _base_standing()
    frames = []
    for step in range(8):
        phase = step / 8.0
        amount = abs(__import__("math").sin(phase * 3.14159 * 2))
        bob = 0.012 * amount
        right_up = phase < 0.5
        lifting = "r" if right_up else "l"
        pose = _with(stand,
                     neck=(0.500, 0.275 + bob), nose=(0.500, 0.215 + bob),
                     rhip=(0.452, 0.520 + bob), lhip=(0.548, 0.520 + bob),
                     rsho=(0.418, 0.312 + bob),
                     lsho=(0.582, 0.312 + bob))
        pose.update(_leg_lift(lifting, amount))
        # The planted leg stays straight but drops with the bob.
        other = "l" if right_up else "r"
        side_x = 0.452 if other == "r" else 0.548
        pose[f"{other}knee"] = (side_x, 0.690 + bob)
        pose[f"{other}ank"] = (side_x, 0.855 + bob)
        # Arms swing opposite the lifted leg.
        if right_up:
            pose.update(_arm("r", (0.378, 0.470), (0.360, 0.615)))
            pose.update(_arm("l", (0.622, 0.430), (0.648, 0.540)))
        else:
            pose.update(_arm("r", (0.378, 0.430), (0.352, 0.540)))
            pose.update(_arm("l", (0.622, 0.470), (0.640, 0.615)))
        frames.append(pose)
    return frames


def _wave_frames() -> List[Dict[str, Tuple[float, float]]]:
    """Four frames of a raised right arm waving."""
    stand = _base_standing()
    frames = []
    for index, (elbow, wrist) in enumerate((
            ((0.400, 0.400), (0.420, 0.250)),
            ((0.395, 0.390), (0.470, 0.215)),
            ((0.390, 0.380), (0.400, 0.205)),
            ((0.395, 0.390), (0.455, 0.220)))):
        pose = dict(stand)
        pose.update(_arm("r", elbow, wrist))
        frames.append(pose)
    return frames


def _jump_frames() -> List[Dict[str, Tuple[float, float]]]:
    """Crouch, launch, airborne, land."""
    stand = _base_standing()
    crouch = _with(stand, rhip=(0.452, 0.560), lhip=(0.548, 0.560),
                   rknee=(0.470, 0.700), lknee=(0.530, 0.700),
                   rank=(0.452, 0.845), lank=(0.548, 0.845),
                   neck=(0.500, 0.305), nose=(0.500, 0.245))
    launch = _with(stand, rknee=(0.452, 0.670), lknee=(0.548, 0.670),
                   neck=(0.500, 0.265), nose=(0.500, 0.205))
    air = _with(stand, rknee=(0.470, 0.640), lknee=(0.530, 0.645),
                rank=(0.485, 0.760), lank=(0.515, 0.770),
                rsho=(0.410, 0.285), lsho=(0.590, 0.285),
                rwri=(0.330, 0.180), lwri=(0.670, 0.180),
                neck=(0.500, 0.250), nose=(0.500, 0.190))
    land = _with(stand, rknee=(0.465, 0.705), lknee=(0.535, 0.705),
                 neck=(0.500, 0.300), nose=(0.500, 0.240))
    return [crouch, launch, air, land]


POSES: Dict[str, List[Dict[str, Tuple[float, float]]]] = {
    "walk": _march_frames(),
    "wave": _wave_frames(),
    "jump": _jump_frames(),
}

POSE_NAMES = tuple(POSES)


def frame_count(name: str) -> int:
    return len(POSES.get(str(name or "").strip().lower(), POSE_NAMES and []))


def render_pose(name: str, frame: int = 0, size: int = 512,
                background: int = 0) -> Image.Image:
    """Draw one skeleton as the control image the pose model expects."""
    key = str(name or "").strip().lower()
    frames = POSES.get(key)
    if not frames:
        raise ValueError(f"unknown pose {name!r}; known poses: "
                         f"{', '.join(POSE_NAMES)}")
    pose = frames[int(frame) % len(frames)]

    image = Image.new("RGB", (size, size), (background,) * 3)
    draw = ImageDraw.Draw(image)
    scale = size
    width = max(2, int(round(size * 0.012)))

    for (start, end), colour in zip(LIMBS, PALETTE):
        first = JOINTS[start]
        second = JOINTS[end]
        if first not in pose or second not in pose:
            continue
        draw.line([(pose[first][0] * scale, pose[first][1] * scale),
                   (pose[second][0] * scale, pose[second][1] * scale)],
                  fill=colour, width=width)

    radius = max(2, int(round(size * 0.014)))
    for index, joint in enumerate(JOINTS):
        if joint not in pose:
            continue
        x, y = pose[joint][0] * scale, pose[joint][1] * scale
        colour = PALETTE[index] if index < len(PALETTE) else (255, 255, 255)
        draw.ellipse([x - radius, y - radius, x + radius, y + radius],
                     fill=colour)
    return image


def pose_names() -> Tuple[str, ...]:
    return POSE_NAMES


if __name__ == "__main__":                      # pragma: no cover
    import argparse

    parser = argparse.ArgumentParser(description="Pose skeleton contact sheet")
    parser.add_argument("--sheet", default="/tmp/poses.png")
    parser.add_argument("--size", type=int, default=256)
    args = parser.parse_args()

    columns = max(frame_count(name) for name in POSE_NAMES)
    sheet = Image.new("RGB", (args.size * columns, args.size * len(POSE_NAMES)),
                      (10, 10, 10))
    for row, name in enumerate(POSE_NAMES):
        for column in range(frame_count(name)):
            tile = render_pose(name, column, size=args.size)
            sheet.paste(tile, (column * args.size, row * args.size))
    sheet.save(args.sheet)
    print("wrote", args.sheet)
