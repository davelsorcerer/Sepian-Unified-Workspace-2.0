#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_adam_moods.py - redraw the portrait mood art in sepianfacemood/.

Every combo folder there was painted before AdamBody was rebuilt, so calling
a mood swapped in a different character: red string-art body, spiky hair,
bare chest, blue eyes. This draws them again from make_adam_body's own
renderer, on the same 1536x2304 board as AdamBody/, so a mood is the same
Adam in another pose. File names and combo.json are untouched; only the
pictures change.

Usage (needs Pillow):

    venv/bin/python make_adam_moods.py                   # rewrite in place
    venv/bin/python make_adam_moods.py --out /tmp/moods  # somewhere else
    venv/bin/python make_adam_moods.py --only slap laugh # a few folders
"""

from __future__ import annotations

import argparse
import os

from PIL import ImageOps

import make_adam_body as body

HERE = os.path.dirname(os.path.abspath(__file__))

# folder -> [(filename, pose, expression[, extra Figure options])]. Each
# pose is drawn once and reused, so laugh/ renders two pictures for its six
# frames and the wave's mid frame is drawn once for both passes.
COMBOS = {
    "wave": [
        ("1-body.png", "arms_down", None),
        ("2-wave-a.png", "wave_a", None),
        ("3-wave-mid.png", "wave_mid", None),
        ("4-wave-b.png", "wave_b", None),
        ("5-wave-mid2.png", "wave_mid", None),
    ],
    "shrug": [
        ("1-body.png", "shrug", "uncertain"),
        ("2-shrug.png", "shrug", "uncertain", {"tilt": 3.0}),
        ("3-shrug.png", "arms_down", "uncertain"),
    ],
    "centerpoint": [
        ("1-body.png", "point_center", None),
    ],
    "leftpoint": [
        ("1-body.png", "point_left", None),
    ],
    "rightpoint": [
        ("1-body.png", "point_right", None),
    ],
    "laugh": [
        ("1-laugh.png", "laugh_hi", "happy"),
        ("2-laugh.png", "laugh_lo", "happy"),
        ("3-laugh.png", "laugh_hi", "happy"),
        ("4-laugh.png", "laugh_lo", "happy"),
        ("5-laugh.png", "laugh_hi", "happy"),
        ("6-laugh.png", "laugh_lo", "happy"),
    ],
    "slap": [
        ("1-slap.png", "slap_wind", "angry"),
        ("2-slap.png", "slap_hit", "surprised"),
        ("3-slap.png", "arms_out", "happy"),
    ],
    "shocked": [
        ("1-body.png", "shocked", "surprised"),
    ],
    "bow": [
        ("bowA.png", "arms_down", None, {"bow": 0.0}),
        ("bowB.png", "arms_down", None, {"bow": 0.85}),
    ],
    # Nodding: a quick agreement nod. The head and shoulders dip toward the
    # viewer and come straight back up, then he holds the neutral pose for
    # the rest of the short run.
    "nod": [
        ("1-up.png", "arms_down", None, {"bow": 0.0}),
        ("2-down.png", "arms_down", None, {"bow": 0.20}),
        ("3-down.png", "arms_down", None, {"bow": 0.38}),
        ("4-up.png", "arms_down", None, {"bow": 0.18}),
        ("5-up.png", "arms_down", None, {"bow": 0.0}),
    ],
    # The feeling set. Each frame carries its own face, so the combo is a
    # still run: the browser hides the shared mouth/eye overlays and plays
    # the frames once. 1-body.png is the same expression at rest, which is
    # where the run starts and what the eye reads first.
    "happy": [
        ("1-body.png", "arms_down", "happy"),
        ("2-happy.png", "happy_low", "happy"),
        ("3-happy.png", "happy_high", "happy"),
        ("4-happy.png", "happy_low", "happy"),
    ],
    "excited": [
        ("1-body.png", "arms_down", "excited"),
        ("2-excited.png", "excited_in", "excited"),
        ("3-excited.png", "excited_out", "excited"),
        ("4-excited.png", "excited_in", "excited"),
    ],
    "uncertain": [
        ("1-body.png", "arms_down", "uncertain"),
        ("2-uncertain.png", "uncertain", "uncertain", {"tilt": 7.0}),
        ("3-uncertain.png", "uncertain", "uncertain", {"tilt": 3.0}),
    ],
    "sarcastic": [
        ("1-body.png", "arms_down", "sarcastic"),
        ("2-sarcastic.png", "sarcastic", "sarcastic", {"tilt": -5.0}),
        ("3-sarcastic.png", "clap_open", "sarcastic", {"tilt": -5.0}),
        ("4-sarcastic.png", "clap_shut", "sarcastic", {"tilt": -4.0}),
        ("5-sarcastic.png", "clap_open", "sarcastic", {"tilt": -5.0}),
        ("6-sarcastic.png", "clap_shut", "sarcastic", {"tilt": -4.0}),
    ],
    "sad": [
        ("1-body.png", "arms_down", "sad"),
        ("2-sad.png", "sad_slump", "sad", {"bow": 0.08}),
        ("3-sad.png", "sad_slump", "sad", {"bow": 0.17}),
    ],
    # The three moods that only had a still picture. Each now has a short
    # run as well, so a mood moves instead of freezing the body.
    "angry": [
        ("1-body.png", "arms_down", "angry"),
        ("2-angry.png", "arms_crossed", "angry"),
        ("3-angry.png", "arms_crossed", "angry", {"tilt": -3.0}),
    ],
    "surprised": [
        ("1-body.png", "arms_down", "surprised"),
        ("2-surprised.png", "excited_in", "surprised"),
        ("3-surprised.png", "excited_out", "surprised"),
    ],
    "stressed": [
        ("1-body.png", "arms_down", "stressed"),
        ("2-stressed.png", "uncertain", "stressed", {"tilt": 5.0}),
        ("3-stressed.png", "uncertain", "stressed", {"tilt": 2.0}),
    ],
    # Hell Soul: the red light comes up around his plain body. The outfit
    # is a set of separate tools, so it is not part of this summon; `still`
    # hides the shared face layers and the whole picture plays.
    "hellsoul": [
        ("1-hellsoul.png", "arms_down", "possessed",
         {"soul": 0.42, "soul_seed": 3}),
        ("2-hellsoul.png", "excited_out", "possessed",
         {"soul": 1.0, "soul_seed": 7, "tilt": -2.0}),
        ("3-hellsoul.png", "excited_in", "possessed",
         {"soul": 0.85, "soul_seed": 11, "tilt": 2.0}),
    ],
    # The song: one held singing pose. The mouth is open and the head is
    # tipped back a little; the page starts the Ta-Doot WAV when this combo
    # starts (ANIM_SOUNDS in web/app.js). The face is baked, so it is still.
    "singing": [
        ("1-singing.png", "excited_out", "happy",
         {"mouth": "open", "tilt": -3.0}),
    ],
    # The kit tools. Each is a one-frame held body pose, so `wear_hat`
    # shows him wearing the hat and `dress` shows the full set. The plain
    # body stays the default; `clear` takes the kit off.
    "wear_hat": [
        ("1-wear_hat.png", "arms_out", None, {"wear": ("hat",)}),
    ],
    "wear_coat": [
        ("1-wear_coat.png", "arms_out", None, {"wear": ("coat",)}),
    ],
    "carry_keys": [
        ("1-carry_keys.png", "arms_out", None, {"wear": ("keys",)}),
    ],
    "hold_staff": [
        ("1-hold_staff.png", "staff", None, {"wear": ("staff",)}),
    ],
    "dress": [
        ("1-dress.png", "staff", None,
         {"wear": ("hat", "coat", "keys", "staff")}),
    ],
    "wear_speedo": [
        ("1-wear_speedo.png", "arms_out", None, {"wear": ("speedo",)}),
    ],
    # The staff overlay needs a hand that grips it. This is the plain staff
    # pose with no staff drawn; the overlay supplies the prop below the hand.
    "staff_body": [
        ("1-staff_body.png", "staff", None),
    ],
    # Taking one piece off puts the plain body back. All five folders use
    # the same arms-out frame, so one render fills them all.
    "take_off_hat": [("1-take_off_hat.png", "arms_out", None)],
    "take_off_coat": [("1-take_off_coat.png", "arms_out", None)],
    "take_off_keys": [("1-take_off_keys.png", "arms_out", None)],
    "put_down_staff": [("1-put_down_staff.png", "arms_out", None)],
    "take_off_speedo": [("1-take_off_speedo.png", "arms_out", None)],
    # Turning: the body and head turn to look left, hold the turn for a
    # moment, then the normal body returns. turn_right is the same art
    # mirrored, so both sides match exactly.
    "turn_left": [
        ("1-front.png", "arms_down", None, {}),
        ("2-turning.png", "arms_down", None, {"turn": -0.55}),
        ("3-turned.png", "arms_down", None, {"turn": -0.95}),
    ],
    "turn_right": [
        ("1-front.png", "arms_down", None, {}),
        ("2-turning.png", "arms_down", None,
         {"turn": -0.55, "mirror": True}),
        ("3-turned.png", "arms_down", None,
         {"turn": -0.95, "mirror": True}),
    ],
    # Walking: six frames sample one full stride on the spot. The legs
    # alternate a raised step, the arms swing opposite them, and the upper
    # body rides a little up on each passing step.
    "walk": [
        ("%d-walk.png" % (index + 1), "arms_down", None,
         {"walk": (index + 0.5) / 6.0})
        for index in range(6)
    ],
}

# shakehead/ is a held body plus three head-and-shoulder overlays. Its
# neutral frames are already empty pictures and are left alone.
SHAKEHEAD_BASE = "base.png"
SHAKEHEAD_TURNS = {
    "1-turn_left.png": "left",
    "3-turn_right.png": "right",
    "5-turn_left.png": "left",
}


def frame(pose, expression=None, **options):
    """One full resting frame in `pose`, wearing `expression`.

    `mirror` flips the finished frame left to right; it is used for
    turn_right, which shares the turn_left renders.
    """
    flip = bool(options.pop("mirror", False))
    figure = body.Figure(pose=pose, expression=expression, **options)
    body.sparks(figure.img, seed=sum(ord(c) for c in pose) % 997)
    image = figure.draw()
    if flip:
        image = ImageOps.mirror(image)
    return image


def build(out_dir, only=None):
    wanted = ({name.strip().lower() for name in only if name.strip()}
              if only else None)
    cache = {}
    written = []

    def picture(pose, expression, options):
        key = (pose, expression, tuple(sorted(options.items())))
        if key not in cache:
            cache[key] = frame(pose, expression, **options)
        return cache[key]

    def emit(folder, name, image):
        path = os.path.join(out_dir, folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        written.append(body.save(image.copy(), path))

    for folder, frames in COMBOS.items():
        if wanted is not None and folder not in wanted:
            continue
        for entry in frames:
            name, pose, expression = entry[:3]
            options = entry[3] if len(entry) > 3 else {}
            emit(folder, name, picture(pose, expression, options))

    if wanted is None or "shakehead" in wanted:
        emit("shakehead", SHAKEHEAD_BASE, picture("arms_down", None, {}))
        for name, direction in SHAKEHEAD_TURNS.items():
            emit("shakehead", name, body.frame_turn(direction))
    return written


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=os.path.join(HERE, "sepianfacemood"))
    parser.add_argument("--only", nargs="*", default=None,
                        help="combo folders to rebuild (default: all)")
    args = parser.parse_args()
    for path in build(args.out, args.only):
        print(path)


if __name__ == "__main__":
    main()
