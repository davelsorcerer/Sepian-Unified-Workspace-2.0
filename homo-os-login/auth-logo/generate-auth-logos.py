#!/usr/bin/env python3
"""Generate HoMo OS authentication and vendor-logo assets.

These are deliberately transparent marks: the polkit/sudo dialog paints its
own surface, so a baked-in black tile would look like a sticker.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from human_mark import make_human_mark, square_mark  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

OUT = HERE / "vendor"
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
RED = (255, 52, 74, 255)
TEXT = (255, 242, 245, 255)
MUTED = (205, 154, 163, 255)


def make_mark():
    return make_human_mark()


def recolor_mark(mark, color):
    """Keep the alpha silhouette but replace the neon-red fill."""
    out = mark.copy()
    pixels = out.load()
    for y in range(out.height):
        for x in range(out.width):
            r, g, b, a = pixels[x, y]
            if a:
                pixels[x, y] = (*color, a)
    return out


def save_square(mark, size, name):
    square_mark(mark, size).save(OUT / name, optimize=True)


def text_logo(mark, height, version):
    width = height * 8
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    mark_size = int(height * 0.82)
    canvas.alpha_composite(
        square_mark(mark, mark_size),
        (0, (height - mark_size) // 2),
    )
    d = ImageDraw.Draw(canvas)
    x = int(height * 0.94)
    if version:
        title_size = max(14, int(height * 0.38))
        tag_size = max(8, int(height * 0.13))
        title_font = ImageFont.truetype(BOLD, title_size)
        tag_font = ImageFont.truetype(BOLD, tag_size)
        d.text((x, int(height * 0.18)), "HOMO OS", font=title_font, fill=RED)
        d.text((x, int(height * 0.66)), "AI ENTERPRISE EDITION 6.6.6",
               font=tag_font, fill=MUTED)
    else:
        title_size = max(14, int(height * 0.40))
        title_font = ImageFont.truetype(BOLD, title_size)
        d.text((x, int(height * 0.28)), "HOMO OS", font=title_font, fill=RED)
    return canvas


HUMAN_PATH = (
    "M256 54 C313 54 346 93 346 150 C346 188 327 220 300 238 "
    "L300 278 C354 294 390 326 410 378 C424 414 430 450 432 472 "
    "L80 472 C82 450 88 414 102 378 C122 326 158 294 212 278 "
    "L212 238 C185 220 166 188 166 150 C166 93 199 54 256 54 Z"
)
CIRCUIT_PATH = (
    "M256 292 V436 M256 340 L206 384 V436 M256 340 L306 384 V436 "
    "M214 148 H252 L280 170"
)


def make_svg():
    logo = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <path d="{HUMAN_PATH}" fill="#0a0306" stroke="#ff344a" stroke-width="26" stroke-linejoin="round"/>
  <path d="{CIRCUIT_PATH}" fill="none" stroke="#ff7080" stroke-width="4" stroke-linecap="round"/>
  <g fill="#ff344a">
    <circle cx="256" cy="340" r="7"/><circle cx="206" cy="436" r="5"/>
    <circle cx="306" cy="436" r="5"/><circle cx="214" cy="148" r="5"/>
    <circle cx="280" cy="170" r="4"/>
  </g>
</svg>
"""
    (OUT / "logo.svg").write_text(logo, encoding="utf-8")

    text = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 128">
  <g transform="translate(24 22) scale(0.16)">
    <path d="{HUMAN_PATH}" fill="#0a0306" stroke="#ff344a" stroke-width="26" stroke-linejoin="round"/>
    <path d="{CIRCUIT_PATH}" fill="none" stroke="#ff7080" stroke-width="4" stroke-linecap="round"/>
  </g>
  <text x="124" y="78" fill="#ff344a" font-family="DejaVu Sans" font-weight="bold" font-size="44">HOMO OS</text>
</svg>
"""
    (OUT / "logo-text.svg").write_text(text, encoding="utf-8")

    version = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2048 256">
  <g transform="translate(48 36) scale(0.36)">
    <path d="{HUMAN_PATH}" fill="#0a0306" stroke="#ff344a" stroke-width="26" stroke-linejoin="round"/>
    <path d="{CIRCUIT_PATH}" fill="none" stroke="#ff7080" stroke-width="4" stroke-linecap="round"/>
  </g>
  <text x="260" y="145" fill="#ff344a" font-family="DejaVu Sans" font-weight="bold" font-size="88">HOMO OS</text>
  <text x="260" y="194" fill="#cd9aa3" font-family="DejaVu Sans" font-size="26">AI ENTERPRISE EDITION 6.6.6</text>
</svg>
"""
    (OUT / "logo-text-version.svg").write_text(version, encoding="utf-8")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    mark = make_mark()
    square_mark(mark, 512).save(OUT / "homo-mark.png", optimize=True)
    for size in (64, 128, 256):
        save_square(mark, size, f"logo-{size}.png")
    for size in (64, 128, 256):
        text_logo(mark, size, False).save(OUT / f"logo-text-{size}.png",
                                          optimize=True)
        text_logo(mark, size, True).save(
            OUT / f"logo-text-version-{size}.png", optimize=True
        )

    # Slaves of the desktop-base vendor-logos alternative.  Matching these
    # keeps emblem-vendor-* links valid after we repoint the main alternative.
    white = recolor_mark(square_mark(mark, 512), (255, 255, 255))
    for size in (64, 128, 256):
        save_square(mark, size, f"emblem-vendor-{size}.png")
        save_square(mark, size, f"emblem-vendor-symbolic-{size}.png")
        save_square(white, size, f"emblem-vendor-white-{size}.png")
    make_svg()
    logo = (OUT / "logo.svg").read_text(encoding="utf-8")
    (OUT / "emblem-vendor.svg").write_text(logo, encoding="utf-8")
    white_svg = (
        logo.replace("#ff344a", "#ffffff")
        .replace("#ff7080", "#ffffff")
        .replace("#0a0306", "#ffffff")
    )
    (OUT / "emblem-vendor-symbolic.svg").write_text(white_svg, encoding="utf-8")
    (OUT / "emblem-vendor-white.svg").write_text(white_svg, encoding="utf-8")

    # The 48px image replaces the Debian swirl shown by the auth/privilege
    # dialog and other legacy desktop surfaces.
    square_mark(mark, 48).save(HERE / "debian-logo.png", optimize=True)
    print(f"wrote {OUT} and {HERE / 'debian-logo.png'}")
