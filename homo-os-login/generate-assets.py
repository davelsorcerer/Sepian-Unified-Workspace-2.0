#!/usr/bin/env python3
"""Generate the HoMo OS greeter artwork.

The existing HOMO OS wallpaper is the source of truth for the brand: black,
neon red, circuit/hex lines, and the human figure.  We keep that identity and
extend it into a 1080x1920 portrait login background so the GDM greeter and
the desktop share one visual language.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from human_mark import make_human_mark

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "source" / "homooslogo.png"
OUT = HERE / "assets"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REGULAR = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

RED = (255, 52, 74, 255)
RED_SOFT = (255, 112, 126, 255)
WHITE = (255, 242, 245, 255)
MUTED = (205, 154, 163, 255)
BLACK = (3, 3, 5, 255)


def glow_text(base, xy, text, font, fill, blur=24):
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).text(xy, text, font=font, fill=fill)
    base.alpha_composite(layer.filter(ImageFilter.GaussianBlur(blur)))
    ImageDraw.Draw(base).text(xy, text, font=font, fill=fill)


def fit_font(text, path, desired, max_width):
    size = desired
    while size > 12:
        font = ImageFont.truetype(path, size)
        box = font.getbbox(text)
        if box[2] - box[0] <= max_width:
            return font
        size -= 2
    return ImageFont.truetype(path, 12)


def make_background():
    W, H = 1080, 1920
    canvas = Image.new("RGBA", (W, H), BLACK)

    # A low red glow behind the figure, blurred so the artwork sits in the
    # middle of the display instead of looking pasted on.
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for radius, alpha in ((620, 8), (500, 12), (380, 18), (260, 25), (150, 32)):
        gd.ellipse(
            (540 - radius, 660 - radius, 540 + radius, 660 + radius),
            fill=(255, 30, 55, alpha),
        )
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(70)))

    # Subtle hex/circuit texture at the edges.  It echoes the source wallpaper
    # without competing with the login controls in the middle.
    texture = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    td = ImageDraw.Draw(texture)

    def hexagon(cx, cy, r):
        points = []
        for i in range(6):
            import math

            angle = math.radians(60 * i - 30)
            points.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
        td.line(points + [points[0]], fill=(255, 45, 68, 22), width=1)

    for cx, cy, r in (
        (80, 250, 34), (1000, 250, 34), (80, 680, 24), (1000, 680, 24),
        (70, 1230, 42), (1010, 1230, 42), (120, 1600, 26), (960, 1600, 26),
    ):
        hexagon(cx, cy, r)
        for dx, dy in ((0, r), (0, -r), (r * 0.86, r * 0.5),
                       (-r * 0.86, r * 0.5), (r * 0.86, -r * 0.5),
                       (-r * 0.86, -r * 0.5)):
            x, y = cx + dx, cy + dy
            td.line((cx, cy, x, y), fill=(255, 45, 68, 14), width=1)
            td.ellipse((x - 2, y - 2, x + 2, y + 2), fill=(255, 70, 88, 90))
    canvas.alpha_composite(texture)

    # Carry the original human/circuit artwork into the upper two-thirds.  The
    # crop deliberately excludes the right-hand wordmark; the login background
    # gets its own wordmark below the GDM controls.
    src = Image.open(SOURCE).convert("RGB")
    figure = src.crop((90, 55, 640, 1010)).resize((760, 1340), Image.Resampling.LANCZOS)
    mask = figure.convert("L").point(lambda value: min(255, int(value * 1.8)))
    canvas.paste(figure, (160, 55), mask)

    # Gentle top and bottom shading keeps white GDM text legible and gives the
    # wordmark a clean black shelf.
    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for y in range(0, 220):
        sd.line((0, y, W, y), fill=(0, 0, 0, int(100 * (1 - y / 220))))
    for y in range(1430, H):
        alpha = min(210, int(210 * (y - 1430) / 220))
        sd.line((0, y, W, y), fill=(0, 0, 0, alpha))
    canvas.alpha_composite(shade)

    # Wordmark.  The source wordmark is red neon; use the same colour family
    # with a soft bloom so it still reads at a distance.
    brand_font = fit_font("HOMO OS", FONT_BOLD, 156, 940)
    brand = "HOMO OS"
    box = brand_font.getbbox(brand)
    brand_x = (W - (box[2] - box[0])) // 2
    brand_y = 1528
    glow_text(canvas, (brand_x, brand_y), brand, brand_font, RED, blur=30)
    ImageDraw.Draw(canvas).text(
        (brand_x, brand_y), brand, font=brand_font, fill=RED
    )

    tag_font = ImageFont.truetype(FONT_REGULAR, 27)
    tag = "AI ENTERPRISE EDITION   •   6.6.6"
    tag_box = tag_font.getbbox(tag)
    tag_x = (W - (tag_box[2] - tag_box[0])) // 2
    ImageDraw.Draw(canvas).text(
        (tag_x, 1715), tag, font=tag_font, fill=MUTED
    )

    line_y = 1496
    ImageDraw.Draw(canvas).line(
        (82, line_y, W - 82, line_y), fill=(255, 52, 74, 150), width=2
    )

    foot_font = ImageFont.truetype(FONT_REGULAR, 17)
    foot = "PRIVATE BY DESIGN   /   LOCAL INTELLIGENCE"
    foot_box = foot_font.getbbox(foot)
    foot_x = (W - (foot_box[2] - foot_box[0])) // 2
    ImageDraw.Draw(canvas).text(
        (foot_x, 1818), foot, font=foot_font, fill=(130, 91, 99, 255)
    )

    canvas.convert("RGB").save(
        OUT / "homo-login-background.png", optimize=True
    )


def make_logo():
    # GDM bottom-aligns the greeter logo and keeps its natural size.  Build a
    # narrow canvas with transparent space below the human so the visible mark
    # sits above the HOMO OS wordmark instead of covering it.  The 240 px bust
    # ends 450 px above the screen edge, comfortably clear of the wordmark.
    mark = make_human_mark()
    logo_w = 240
    pad_bottom = 450
    logo = Image.new("RGBA", (logo_w, logo_w + pad_bottom), (0, 0, 0, 0))
    logo.alpha_composite(
        mark.resize((logo_w, logo_w), Image.Resampling.LANCZOS), (0, 0)
    )
    logo.save(OUT / "homo-logo.png", optimize=True)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    if not SOURCE.is_file():
        raise SystemExit(f"missing source artwork: {SOURCE}")
    make_background()
    make_logo()
    print(f"wrote {OUT / 'homo-login-background.png'}")
    print(f"wrote {OUT / 'homo-logo.png'}")
