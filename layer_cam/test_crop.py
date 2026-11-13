#!/usr/bin/env python3
"""Checks for Layer Cam's pure crop geometry. Run: python3 -m layer_cam.test_crop"""

from __future__ import annotations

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


def approx(value: float, expected: float, tolerance: float = 1e-6) -> None:
    assert abs(value - expected) <= tolerance, (value, expected)


def main() -> None:
    crop = default_crop(480, 640)
    approx(crop.x, 0.125)
    approx(crop.y, 0.0)
    approx(crop.w, 0.75)
    approx(crop.h, 1.0)

    full = fit_rect(480, 640, 1080, 1920)
    approx(full.x, 0.0)
    approx(full.y, 240.0)
    approx(full.w, 1080.0)
    approx(full.h, 1440.0)

    shown = map_rect(crop, full)
    approx(shown.x, 135.0)
    approx(shown.y, 240.0)
    approx(shown.w, 810.0)
    approx(shown.h, 1440.0)
    assert hit_test(shown, shown.x + 2, shown.y + 2) == "nw"
    assert hit_test(shown, shown.center[0], shown.center[1]) == "move"
    assert hit_test(shown, 0, 0) is None

    moved = move_crop(crop, 0.5, 0.5)
    approx(moved.x, 0.25)
    approx(moved.y, 0.0)
    approx(moved.w, 0.75)

    resized = resize_crop(crop, "se", -0.1, -0.1)
    approx(resized.right, 0.775)
    approx(resized.bottom, 0.9)
    assert resized.x >= 0.0 and resized.y >= 0.0

    zoomed = zoom_crop(crop, 0.5)
    approx(zoomed.w, 0.375)
    approx(zoomed.h, 0.5)
    approx(zoomed.center[0], crop.center[0])

    clamped = clamp_crop(CropRect(-1.0, 2.0, 0.01, 0.01))
    approx(clamped.x, 0.0)
    approx(clamped.y, 0.96)
    approx(clamped.w, 0.04)
    approx(clamped.h, 0.04)

    print("Layer Cam crop checks: ALL PASS")


if __name__ == "__main__":
    main()
