"""Crop geometry for Layer Cam.

All crop rectangles are normalized to the rotated camera frame: x/y are the
top-left corner and w/h are sizes, each in the range 0..1. Keeping this module
free of GTK and OpenCV makes the interaction math straightforward to test.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass(frozen=True)
class CropRect:
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    @property
    def center(self) -> Tuple[float, float]:
        return (self.x + self.w / 2.0, self.y + self.h / 2.0)


def default_crop(width: int, height: int, aspect: float = 9.0 / 16.0) -> CropRect:
    """Return the largest centered crop with the requested aspect ratio.

    The default is portrait 9:16, which fills a 1080x1920 display exactly.
    """
    if width <= 0 or height <= 0:
        return CropRect(0.0, 0.0, 1.0, 1.0)

    image_aspect = float(width) / float(height)
    if image_aspect >= aspect:
        crop_w = aspect / image_aspect
        return CropRect((1.0 - crop_w) / 2.0, 0.0, crop_w, 1.0)

    crop_h = image_aspect / aspect
    return CropRect(0.0, (1.0 - crop_h) / 2.0, 1.0, crop_h)


def clamp_crop(rect: CropRect, min_size: float = 0.04) -> CropRect:
    """Keep a crop inside the frame and above the minimum size."""
    min_size = max(0.001, min(0.99, float(min_size)))
    w = min(max(float(rect.w), min_size), 1.0)
    h = min(max(float(rect.h), min_size), 1.0)
    x = min(max(float(rect.x), 0.0), 1.0 - w)
    y = min(max(float(rect.y), 0.0), 1.0 - h)
    return CropRect(x, y, w, h)


def move_crop(rect: CropRect, dx: float, dy: float) -> CropRect:
    """Translate a crop without changing its size."""
    return clamp_crop(CropRect(rect.x + dx, rect.y + dy, rect.w, rect.h))


def resize_crop(
    rect: CropRect,
    handle: str,
    dx: float,
    dy: float,
    min_size: float = 0.04,
) -> CropRect:
    """Resize from one corner, keeping the opposite corner fixed."""
    x0, y0 = rect.x, rect.y
    x1, y1 = rect.right, rect.bottom
    min_size = max(0.001, min(0.99, float(min_size)))

    if handle in ("nw", "sw"):
        x0 = min(max(x0 + dx, 0.0), x1 - min_size)
    if handle in ("ne", "se"):
        x1 = min(max(x1 + dx, x0 + min_size), 1.0)
    if handle in ("nw", "ne"):
        y0 = min(max(y0 + dy, 0.0), y1 - min_size)
    if handle in ("sw", "se"):
        y1 = min(max(y1 + dy, y0 + min_size), 1.0)

    return clamp_crop(CropRect(x0, y0, x1 - x0, y1 - y0), min_size)


def zoom_crop(
    rect: CropRect,
    factor: float,
    center: Optional[Tuple[float, float]] = None,
    min_size: float = 0.04,
) -> CropRect:
    """Scale a crop around its center, or around a supplied normalized point."""
    factor = min(max(float(factor), 0.05), 20.0)
    cx, cy = center if center is not None else rect.center
    new_w = min(max(rect.w * factor, min_size), 1.0)
    new_h = min(max(rect.h * factor, min_size), 1.0)
    scale_x = new_w / rect.w if rect.w else 1.0
    scale_y = new_h / rect.h if rect.h else 1.0
    x = cx - (cx - rect.x) * scale_x
    y = cy - (cy - rect.y) * scale_y
    return clamp_crop(CropRect(x, y, new_w, new_h), min_size)


def map_rect(rect: CropRect, frame: CropRect) -> CropRect:
    """Map a normalized crop into a displayed frame rectangle."""
    return CropRect(
        frame.x + rect.x * frame.w,
        frame.y + rect.y * frame.h,
        rect.w * frame.w,
        rect.h * frame.h,
    )


def fit_rect(
    image_width: int,
    image_height: int,
    view_width: int,
    view_height: int,
    margin: float = 0.0,
) -> CropRect:
    """Largest centered contain-fit rectangle for an image in a viewport."""
    if image_width <= 0 or image_height <= 0 or view_width <= 0 or view_height <= 0:
        return CropRect(0.0, 0.0, float(max(1, view_width)), float(max(1, view_height)))

    usable_w = max(1.0, view_width - 2.0 * margin)
    usable_h = max(1.0, view_height - 2.0 * margin)
    scale = min(usable_w / image_width, usable_h / image_height)
    width = image_width * scale
    height = image_height * scale
    return CropRect(
        (view_width - width) / 2.0,
        (view_height - height) / 2.0,
        width,
        height,
    )


def hit_test(
    rect: CropRect,
    px: float,
    py: float,
    tolerance: float = 28.0,
) -> Optional[str]:
    """Return a corner handle, "move" for the interior, or None."""
    corners = {
        "nw": (rect.x, rect.y),
        "ne": (rect.right, rect.y),
        "sw": (rect.x, rect.bottom),
        "se": (rect.right, rect.bottom),
    }
    nearest = None
    nearest_distance = tolerance + 1.0
    for name, (cx, cy) in corners.items():
        distance = ((px - cx) ** 2 + (py - cy) ** 2) ** 0.5
        if distance <= tolerance and distance < nearest_distance:
            nearest = name
            nearest_distance = distance
    if nearest:
        return nearest
    if rect.x <= px <= rect.right and rect.y <= py <= rect.bottom:
        return "move"
    return None
