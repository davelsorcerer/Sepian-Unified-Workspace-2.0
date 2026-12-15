#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_adam_kit.py - build the transparent kit overlays.

The hat, coat, keychain and staff are not part of the body. Each one is a
transparent PNG on the AdamBody board, so the web page can lay it over any
pose or mood. That needs one picture per item, not a set of combinations.

The hat is the hat alone, solid. A hole in the shape of the base crest is
cut out of it, so the page's face layer shows the mohawk where the hat would
otherwise cover it. The page tips the hat layer with the head-tilt moods.

The staff is drawn under the body; its own hand covers the shaft when the
body is in the staff pose. The coat and keychain are drawn over the body.

Usage (needs Pillow):

    venv/bin/python make_adam_kit.py
"""

from __future__ import annotations

import os

from PIL import Image, ImageChops

import make_adam_body as body

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "AdamBody")


def hat_overlay():
    """The solid hat, with a mohawk-shaped hole cut from the base crest."""
    hat = body.layer()
    body.draw_hat(hat)
    hair = body.layer()
    body.draw_hair(hair)
    # The crest is the only saturated colour in the hair layer: the black
    # sides are neutral. Keep the hole to the crest at the top of the skull.
    cx = int(body.FACE_CX * body.PX)
    x0, x1 = max(0, cx - 70), min(hair.width, cx + 70)
    crest = Image.new("L", hair.size, 0)
    src, dst = hair.load(), crest.load()
    for y in range(0, 180):
        for x in range(x0, x1):
            r, g, b, a = src[x, y]
            if a > 30 and max(r, g, b) - min(r, g, b) > 26:
                dst[x, y] = 255
    hat.putalpha(ImageChops.subtract(hat.getchannel("A"), crest))
    return hat


def coat_overlay():
    fig = body.Figure(pose="arms_out")
    fig.coat_parts()
    return fig.img


def keys_overlay():
    fig = body.Figure(pose="arms_out")
    fig.keychain()
    return fig.img


def staff_overlay():
    fig = body.Figure(pose="staff")
    fig.staff()
    return fig.img


def main():
    os.makedirs(OUT, exist_ok=True)
    for name, image in (("hat", hat_overlay()), ("coat", coat_overlay()),
                        ("keys", keys_overlay()), ("staff", staff_overlay())):
        path = body.save(image, os.path.join(OUT, f"kit_{name}.png"))
        print(path)


if __name__ == "__main__":
    main()
