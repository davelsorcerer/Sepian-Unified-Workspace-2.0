#!/usr/bin/env python3
"""The HoMo OS human mark.

Homo sapiens, not a house.  A neon bust with a circuit-trace chest, drawn on a
transparent field so it works on the greeter, polkit dialogs and vendor logos.
"""

from PIL import Image, ImageChops, ImageDraw, ImageFilter

BASE = 512
RED = (255, 52, 74, 255)
RED_SOFT = (255, 112, 126, 255)
DARK = (10, 3, 6, 255)


def _fill_gradient():
    fill = Image.new("RGBA", (BASE, BASE), (0, 0, 0, 0))
    d = ImageDraw.Draw(fill)
    for y in range(BASE):
        t = y / (BASE - 1)
        color = (
            int(32 - 24 * t),
            int(5 - 3 * t),
            int(10 - 5 * t),
            255,
        )
        d.line((0, y, BASE, y), fill=color)
    return fill


def make_human_mark():
    """Return a 512 px RGBA human bust with a transparent background."""
    mask = Image.new("L", (BASE, BASE), 0)
    md = ImageDraw.Draw(mask)

    # Head, neck and a broad, rounded shoulder line.  No roof or peak: this is
    # intentionally the classic human silhouette rather than an H monogram.
    md.ellipse((166, 54, 346, 274), fill=255)
    md.rounded_rectangle((224, 238, 288, 332), radius=26, fill=255)
    md.polygon(
        [
            (224, 286), (184, 296), (148, 316), (118, 350),
            (100, 394), (88, 442), (84, 472),
            (428, 472), (424, 442), (412, 394), (394, 350),
            (364, 316), (328, 296), (288, 286),
        ],
        fill=255,
    )

    # A bright rim outside the silhouette keeps the mark legible at 48 px.
    dilated = mask.filter(ImageFilter.MaxFilter(41))
    rim_mask = ImageChops.subtract(dilated, mask)
    inner_mask = mask.filter(ImageFilter.MinFilter(21))

    image = Image.new("RGBA", (BASE, BASE), (0, 0, 0, 0))
    image.paste(_fill_gradient(), (0, 0), mask)

    glow = Image.new("RGBA", (BASE, BASE), (0, 0, 0, 0))
    glow.paste(RED_SOFT, (0, 0), rim_mask)
    image.alpha_composite(glow.filter(ImageFilter.GaussianBlur(17)))

    rim = Image.new("RGBA", (BASE, BASE), (0, 0, 0, 0))
    rim.paste(RED, (0, 0), rim_mask)
    image.alpha_composite(rim)

    # Circuit traces read as the "OS" in the human: a chest spine with two
    # branches, a small core node, and a forehead trace.  Clip them inside the
    # rim so the outer silhouette stays clean.
    detail = Image.new("RGBA", (BASE, BASE), (0, 0, 0, 0))
    dd = ImageDraw.Draw(detail)
    dd.line([(256, 292), (256, 436)], fill=(255, 112, 126, 220), width=4)
    dd.line([(256, 340), (206, 384), (206, 436)],
            fill=(255, 112, 126, 190), width=3)
    dd.line([(256, 340), (306, 384), (306, 436)],
            fill=(255, 112, 126, 190), width=3)
    dd.line([(214, 148), (252, 148), (280, 170)],
            fill=(255, 112, 126, 170), width=3)
    for x, y, r in ((256, 340, 7), (206, 436, 5), (306, 436, 5),
                    (214, 148, 5), (280, 170, 4)):
        dd.ellipse((x - r, y - r, x + r, y + r), fill=RED)
    detail.putalpha(ImageChops.multiply(detail.getchannel("A"), inner_mask))
    image.alpha_composite(detail)

    return image


def square_mark(mark, size):
    """Crop the glow margins and fit the mark into a square icon canvas."""
    bbox = mark.getbbox()
    if not bbox:
        return Image.new("RGBA", (size, size), (0, 0, 0, 0))

    content = mark.crop(bbox)
    side = max(content.size)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.alpha_composite(
        content,
        ((side - content.width) // 2, (side - content.height) // 2),
    )
    return square.resize((size, size), Image.Resampling.LANCZOS)
