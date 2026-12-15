#!/usr/bin/env python3
"""Tests for the pose skeleton library.

These are pure geometry checks: no GPU, no models, no network. They cover
reading detected keypoints, rotating a limb, and the walk cycle that turns
one standing skeleton into eight stances.
"""
import math
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

import adam_pose as mod

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


STANDING = {"nose": (0.50, 0.21), "neck": (0.50, 0.28),
            "rsho": (0.42, 0.31), "relb": (0.40, 0.45), "rwri": (0.39, 0.58),
            "lsho": (0.58, 0.31), "lelb": (0.60, 0.45), "lwri": (0.61, 0.58),
            "rhip": (0.46, 0.52), "rknee": (0.46, 0.69), "rank": (0.46, 0.85),
            "lhip": (0.54, 0.52), "lknee": (0.54, 0.69), "lank": (0.54, 0.85)}

# ---- keypoints from the detector, in OpenPose order, scaled to 512
points = [[256.0, 108.0, 0.9], [256.0, 143.0, 0.9],
          [215.0, 159.0, 0.8], [205.0, 230.0, 0.8], [200.0, 297.0, 0.7],
          [297.0, 159.0, 0.8], [307.0, 230.0, 0.8], [312.0, 297.0, 0.7],
          [236.0, 266.0, 0.9], [236.0, 353.0, 0.8], [236.0, 435.0, 0.7],
          [276.0, 266.0, 0.9], [276.0, 353.0, 0.8], [276.0, 435.0, 0.7],
          [247.0, 105.0, 0.5], [265.0, 105.0, 0.5],
          [233.0, 112.0, 0.3], [279.0, 112.0, 0.3]]

pose = mod.pose_from_keypoints(points, 512)
check("keypoints become a normalised joint table",
      abs(pose["nose"][0] - 0.5) < 1e-6 and abs(pose["rank"][1] - 435 / 512) < 1e-6,
      str(pose["nose"]))
check("every joint name is filled", len(pose) == 18, str(len(pose)))
check("short keypoint lists are tolerated",
      len(mod.pose_from_keypoints(points[:5], 512)) == 5)

# ---- rotation
rotated = mod._rotate((1.0, 0.0), (0.0, 0.0), math.radians(90))
check("a quarter turn sends +x to +y", abs(rotated[0]) < 1e-9 and abs(rotated[1] - 1.0) < 1e-9,
      str(rotated))

# ---- the walk cycle
cycle = mod.walk_cycle(pose, frames=8, thigh=26.0, knee=34.0, arm=16.0)
check("the cycle has the requested frames", len(cycle) == 8, str(len(cycle)))
check("the base stance is not modified in place",
      pose["rknee"] == (236 / 512, 353 / 512), str(pose["rknee"]))
check("every frame keeps all joints",
      all(len(stance) == len(pose) for stance in cycle))

knee_x = [stance["rknee"][0] for stance in cycle]
check("the knee actually moves between frames",
      max(knee_x) - min(knee_x) > 0.02, f"spread {max(knee_x) - min(knee_x):.3f}")
check("the two legs are out of step",
      abs(cycle[2]["rknee"][0] - cycle[2]["lknee"][0]) > 0.03,
      f"{cycle[2]['rknee'][0]:.3f} vs {cycle[2]['lknee'][0]:.3f}")
fitted = mod.fit_frame(mod.add_head(pose))
check("half a cycle swaps the legs",
      abs((cycle[2]["rknee"][0] - fitted["rknee"][0])
          - (cycle[6]["lknee"][0] - fitted["lknee"][0])) < 1e-6,
      f"{cycle[2]['rknee'][0] - fitted['rknee'][0]:.4f} vs "
      f"{cycle[6]['lknee'][0] - fitted['lknee'][0]:.4f}")
check("both knees fold the same way",
      (cycle[2]["lank"][0] - cycle[2]["lknee"][0])
      * (cycle[6]["rank"][0] - cycle[6]["rknee"][0]) > 0,
      f"left {cycle[2]['lank'][0] - cycle[2]['lknee'][0]:.4f}, "
      f"right {cycle[6]['rank'][0] - cycle[6]['rknee'][0]:.4f}")
check("the feet stay inside the frame",
      all(0.0 <= stance["rank"][1] <= 1.0 and 0.0 <= stance["lank"][1] <= 1.0
          for stance in cycle))
headless = {name: point for name, point in pose.items()
            if name not in ("nose", "reye", "leye", "rear", "lear")}
with_head = mod.add_head(headless)
check("a head is added above the neck",
      all(name in with_head for name in ("nose", "reye", "rear"))
      and with_head["nose"][1] < with_head["neck"][1],
      str(with_head["nose"]))
check("a detected head is left alone", mod.add_head(pose) is pose)

fitted = mod.fit_frame(mod.add_head(headless))
check("a fitted skeleton keeps its head inside the frame",
      0.05 <= fitted["nose"][1] <= 0.25, f"nose y {fitted['nose'][1]:.3f}")
check("a fitted skeleton plants its feet at the bottom",
      abs(fitted["rank"][1] - 0.95) < 0.001, f"ankle y {fitted['rank'][1]:.3f}")

check("the arms swing against their legs",
      cycle[1]["rwri"][0] != cycle[1]["relb"][0],
      f"{cycle[1]['rwri'][0]:.3f} vs {cycle[1]['relb'][0]:.3f}")

# ---- rendering
tile = mod.render_joints(cycle[2], size=256)
check("a rendered skeleton is the requested size", tile.size == (256, 256),
      str(tile.size))
check("a rendered skeleton draws on a black background",
      tile.convert("RGB").getpixel((0, 0)) == (0, 0, 0),
      str(tile.getpixel((0, 0))))
check("a rendered skeleton has coloured limbs",
      any(pixel != (0, 0, 0) for pixel in tile.convert("RGB").getdata()))

# ---- the packaged poses still render, and bad names still fail
from PIL import Image as _Image  # noqa: E402

check("a library pose still renders",
      mod.render_pose("walk", 1, size=128).size == (128, 128))
try:
    mod.render_pose("somersault", 0)
    raised = False
except ValueError:
    raised = True
check("an unknown pose is rejected", raised)

print()
if results:
    print(f"{len(results)} failure(s): {', '.join(results)}")
    sys.exit(1)
print("all pose checks passed")
