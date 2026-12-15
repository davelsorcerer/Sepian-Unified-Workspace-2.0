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

import math
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

# Optional re-scaling of a skeleton to fill the frame. Off by default:
# stretching it to the edges measured worse (three walk frames came back
# standing), while the natural proportions followed the skeleton correctly.
# Kept as a knob for a pose that sits oddly in frame.
FILL_TOP = 0.05
FILL_BOTTOM = 0.95
FILL_SOURCE_TOP = 0.200
FILL_SOURCE_BOTTOM = 0.870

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
    # A visible march: the raised knee climbs well above the planted one and
    # the foot clears the floor, otherwise img2img keeps both feet down.
    return {knee: (0.452 if side == "r" else 0.548, 0.690 - 0.205 * lift),
            ankle: (0.452 if side == "r" else 0.548,
                    0.855 - 0.310 * lift + forward)}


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


def _fill_frame(pose: Dict[str, Tuple[float, float]]):
    """Scale a skeleton so it spans the picture, keeping its proportions."""
    scale = (FILL_BOTTOM - FILL_TOP) / (FILL_SOURCE_BOTTOM - FILL_SOURCE_TOP)
    return {name: (0.5 + (x - 0.5) * scale,
                   FILL_TOP + (y - FILL_SOURCE_TOP) * scale)
            for name, (x, y) in pose.items()}


def pose_from_keypoints(points, size: int = 512) -> Dict[str, Tuple[float, float]]:
    """OpenPose keypoints [(x, y, score), …] to a normalised joint table."""
    pose: Dict[str, Tuple[float, float]] = {}
    for name, point in zip(JOINTS, points):
        if not point or len(point) < 2:
            continue
        pose[name] = (float(point[0]) / size, float(point[1]) / size)
    return pose


def add_head(pose: Dict[str, Tuple[float, float]]) -> Dict[str, Tuple[float, float]]:
    """Put a head on a skeleton that was detected from a neck-down photo.

    A cropped reference leaves the control image headless, so the model has
    no idea where the head goes. The neck is there, and the torso gives the
    scale: on a person the head is about a quarter of the neck-to-hip span.
    """
    if "nose" in pose or "neck" not in pose:
        return pose
    hips = [pose[name] for name in ("rhip", "lhip") if name in pose]
    if not hips:
        return pose
    hip = (sum(point[0] for point in hips) / len(hips),
           sum(point[1] for point in hips) / len(hips))
    neck = pose["neck"]
    torso = math.hypot(neck[0] - hip[0], neck[1] - hip[1])
    if torso <= 0:
        return pose
    filled = dict(pose)
    head = torso * 0.26
    filled["nose"] = (neck[0], neck[1] - head)
    filled["reye"] = (neck[0] - head * 0.12, neck[1] - head * 0.55)
    filled["leye"] = (neck[0] + head * 0.12, neck[1] - head * 0.55)
    filled["rear"] = (neck[0] - head * 0.20, neck[1] - head * 0.35)
    filled["lear"] = (neck[0] + head * 0.20, neck[1] - head * 0.35)
    return filled


def fit_frame(pose: Dict[str, Tuple[float, float]], top: float = 0.07,
              bottom: float = 0.95) -> Dict[str, Tuple[float, float]]:
    """Scale and slide a skeleton so head and feet both fit the frame.

    A detected person is often cropped at the neck and standing on the very
    bottom edge; the control model wants the whole figure inside the square.
    The feet stay planted at `bottom` and the figure is scaled about them.
    """
    if not pose:
        return pose
    ys = [point[1] for point in pose.values()]
    top_y, bottom_y = min(ys), max(ys)
    if bottom_y <= top_y:
        return pose
    scale = (bottom - top) / (bottom_y - top_y)
    scale = max(0.5, min(1.6, scale))
    ankles = [pose[name] for name in ("rank", "lank") if name in pose]
    if ankles:
        anchor_x = sum(point[0] for point in ankles) / len(ankles)
        anchor_y = sum(point[1] for point in ankles) / len(ankles)
    else:
        anchor_x = sum(point[0] for point in pose.values()) / len(pose)
        anchor_y = bottom_y
    fitted = {name: (anchor_x + (point[0] - anchor_x) * scale,
                     anchor_y + (point[1] - anchor_y) * scale)
              for name, point in pose.items()}
    shift = bottom - anchor_y
    return {name: (point[0], point[1] + shift)
            for name, point in fitted.items()}


def _rotate(point: Tuple[float, float], origin: Tuple[float, float],
            radians: float) -> Tuple[float, float]:
    """Rotate one point around another; y grows downwards, so + turns right."""
    dx, dy = point[0] - origin[0], point[1] - origin[1]
    cos, sin = math.cos(radians), math.sin(radians)
    return (origin[0] + dx * cos - dy * sin, origin[1] + dx * sin + dy * cos)


def _swing(pose: Dict[str, Tuple[float, float]], root: str, middle: str,
           tip: str, angle: float, bend: float) -> None:
    """Rotate a two-bone limb: the whole chain at `root`, then `bend` at `middle`."""
    if root not in pose or middle not in pose:
        return
    pivot = pose[root]
    pose[middle] = _rotate(pose[middle], pivot, angle)
    if tip in pose:
        pose[tip] = _rotate(pose[tip], pivot, angle)
        pose[tip] = _rotate(pose[tip], pose[middle], bend)


def walk_cycle(base: Dict[str, Tuple[float, float]], frames: int = 8,
               thigh: float = 26.0, knee: float = 34.0,
               arm: float = 16.0) -> List[Dict[str, Tuple[float, float]]]:
    """Turn one standing skeleton into a walk cycle by rotating the hips,
    knees and shoulders — no second photo needed.

    Angles are degrees from the base stance. The two legs are half a cycle
    apart; the knee folds on the backswing, and each arm swings against the
    leg on its own side, which is what makes it read as walking.
    """
    base = fit_frame(add_head(base))
    cycle = []
    for index in range(max(1, int(frames))):
        phase = 2 * math.pi * index / max(1, int(frames))
        right = math.sin(phase)
        left = math.sin(phase + math.pi)
        pose = dict(base)
        # Both knees fold the same way (a knee only bends backwards), most
        # when that leg is at the back of its stride, i.e. at toe-off.
        _swing(pose, "rhip", "rknee", "rank", math.radians(thigh) * right,
               math.radians(knee) * max(0.0, right))
        _swing(pose, "lhip", "lknee", "lank", math.radians(thigh) * left,
               math.radians(knee) * max(0.0, left))
        # Arms counter-swing with one constant, matching elbow bend.
        _swing(pose, "rsho", "relb", "rwri", math.radians(arm) * -right,
               math.radians(-12.0))
        _swing(pose, "lsho", "lelb", "lwri", math.radians(arm) * -left,
               math.radians(-12.0))
        cycle.append(pose)
    return cycle


def render_joints(pose: Dict[str, Tuple[float, float]], size: int = 512,
                  background: int = 0) -> Image.Image:
    """Draw a joint table as the control image the pose model expects."""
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


def render_pose(name: str, frame: int = 0, size: int = 512,
                background: int = 0, fill: bool = False) -> Image.Image:
    """Draw one skeleton as the control image the pose model expects."""
    key = str(name or "").strip().lower()
    frames = POSES.get(key)
    if not frames:
        raise ValueError(f"unknown pose {name!r}; known poses: "
                         f"{', '.join(POSE_NAMES)}")
    pose = frames[int(frame) % len(frames)]
    if fill:
        pose = _fill_frame(pose)
    return render_joints(pose, size=size, background=background)


def pose_names() -> Tuple[str, ...]:
    return POSE_NAMES


if __name__ == "__main__":                      # pragma: no cover
    import argparse

    parser = argparse.ArgumentParser(description="Pose skeleton contact sheet")
    parser.add_argument("--sheet", default="/tmp/poses.png")
    parser.add_argument("--size", type=int, default=256)
    parser.add_argument("--pose", help="render one frame instead of the sheet")
    parser.add_argument("--frame", type=int, default=0)
    parser.add_argument("--out", default="pose.png")
    parser.add_argument("--from-json",
                        help="detected keypoints: build a walk cycle from them")
    parser.add_argument("--frames", type=int, default=8)
    parser.add_argument("--out-dir", default="walk_cycle")
    parser.add_argument("--thigh", type=float, default=26.0)
    parser.add_argument("--knee", type=float, default=34.0)
    parser.add_argument("--arm", type=float, default=16.0)
    args = parser.parse_args()

    if args.from_json:
        import json
        import os

        with open(args.from_json, encoding="utf-8") as handle:
            blob = json.load(handle)
        base = pose_from_keypoints(blob["keypoints"], blob.get("size", 512))
        os.makedirs(args.out_dir, exist_ok=True)
        tiles = []
        for index, stance in enumerate(walk_cycle(base, args.frames,
                                                  args.thigh, args.knee,
                                                  args.arm)):
            tile = render_joints(stance, size=args.size)
            path = os.path.join(args.out_dir, f"walk_{index:02d}.png")
            tile.save(path)
            tiles.append(tile)
            print("wrote", path)
        sheet = Image.new("RGB", (args.size * len(tiles), args.size),
                          (10, 10, 10))
        for index, tile in enumerate(tiles):
            sheet.paste(tile, (index * args.size, 0))
        sheet.save(args.sheet)
        print("wrote", args.sheet)
        raise SystemExit(0)

    if args.pose:
        render_pose(args.pose, args.frame, size=args.size).save(args.out)
        print("wrote", args.out)
        raise SystemExit(0)

    columns = max(frame_count(name) for name in POSE_NAMES)
    sheet = Image.new("RGB", (args.size * columns, args.size * len(POSE_NAMES)),
                      (10, 10, 10))
    for row, name in enumerate(POSE_NAMES):
        for column in range(frame_count(name)):
            tile = render_pose(name, column, size=args.size)
            sheet.paste(tile, (column * args.size, row * args.size))
    sheet.save(args.sheet)
    print("wrote", args.sheet)
