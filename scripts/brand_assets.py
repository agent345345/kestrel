#!/usr/bin/env python3
"""Render Kestrel's raster brand assets from the same geometry as the SVGs.

Run from the repository root:

    python3 scripts/brand_assets.py

Requires Pillow (only needed by maintainers, never by the CLI).
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
BRAND = ROOT / "brand"

INK = (7, 11, 18)
INK_TOP = (17, 28, 48)
AMBER = (245, 165, 36)
AMBER_LIGHT = (255, 210, 122)
TEAL = (20, 184, 166)
TEAL_LIGHT = (127, 240, 220)
TEXT = (244, 247, 255)
MUTED = (157, 168, 190)
DIM = (111, 123, 146)

SANS_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
SANS = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def vertical_gradient(width: int, height: int, top: tuple[int, int, int],
                      bottom: tuple[int, int, int]) -> Image.Image:
    image = Image.new("RGB", (width, height), bottom)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        t = y / max(1, height - 1)
        color = tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        draw.line([(0, y), (width, y)], fill=color)
    return image


def rounded_mask(size: int, radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return mask


def draw_mark(image: Image.Image, x: int = 0, y: int = 0, scale: float = 1.0) -> None:
    """Draw the kestrel-wing K at (x, y) with a 512-unit design grid."""
    draw = ImageDraw.Draw(image)

    def p(px: float, py: float) -> tuple[float, float]:
        return (x + px * scale, y + py * scale)

    def line(a, b, width, color):
        draw.line([p(*a), p(*b)], fill=color, width=max(1, round(width * scale)))

    line((196, 120), (196, 392), 54, AMBER)
    line((208, 252), (396, 108), 54, AMBER)
    line((208, 260), (396, 404), 54, TEAL)

    # Feather separations.
    for a, b in (((330, 155), (374, 192)), ((362, 128), (406, 165)),
                 ((334, 355), (378, 318)), ((366, 382), (410, 345))):
        line(a, b, 12, INK)

    cx, cy = p(195, 147)
    draw.ellipse([cx - 11 * scale, cy - 11 * scale, cx + 11 * scale, cy + 11 * scale], fill=INK)
    draw.polygon([p(214, 138), p(240, 146), p(214, 154)], fill=AMBER_LIGHT)


def mark_image(size: int = 512, tile: bool = True) -> Image.Image:
    base = vertical_gradient(size, size, INK_TOP, INK)
    if tile:
        base.putalpha(rounded_mask(size, round(size * 112 / 512)))
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw_mark(layer, 0, 0, size / 512.0)
    return Image.alpha_composite(base.convert("RGBA"), layer)


def logo_image(width: int = 960, height: int = 320) -> Image.Image:
    image = Image.new("RGB", (width, height), INK)
    mark = mark_image(240)
    image.paste(mark, (24, 40), mark)
    draw = ImageDraw.Draw(image)
    draw.text((304, 66), "kestrel", font=font(SANS_BOLD, 132), fill=TEXT)
    draw.text((310, 214), "MEDIA, MASTERED.", font=font(MONO, 22), fill=AMBER)
    return image


def social_image(width: int = 1280, height: int = 640) -> Image.Image:
    image = vertical_gradient(width, height, (18, 28, 46), (6, 9, 15))
    draw = ImageDraw.Draw(image)

    # Soft amber and teal glows.
    glow = Image.new("RGB", (width, height), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([-180, -220, 520, 320], fill=(48, 30, 6))
    gd.ellipse([900, 420, 1500, 900], fill=(4, 44, 42))
    image = Image.blend(image, glow, 0.42)
    draw = ImageDraw.Draw(image)

    mark = mark_image(260)
    image.paste(mark, (92, 96), mark)
    draw.text((392, 102), "kestrel", font=font(SANS_BOLD, 138), fill=TEXT)
    draw.text((398, 248), "MEDIA, MASTERED.", font=font(MONO, 27), fill=AMBER)
    draw.text((398, 300), "A faster, safer, more explanatory media toolkit.",
              font=font(SANS, 26), fill=MUTED)

    chips = ["17 presets", "target-size 2-pass", "VMAF compare", "batch · watch · studio"]
    x, y = 398, 372
    for label in chips:
        tw = draw.textlength(label, font=font(MONO, 17))
        pad = 14
        draw.rounded_rectangle([x, y, x + tw + pad * 2, y + 38], radius=19,
                               outline=(58, 73, 96), width=1)
        draw.text((x + pad, y + 10), label, font=font(MONO, 17), fill=MUTED)
        x += tw + pad * 2 + 12

    draw.line([(92, 540), (1188, 540)], fill=(33, 43, 60), width=1)
    draw.text((92, 566), "FFmpeg 7.0.2 core", font=font(MONO, 18), fill=DIM)
    draw.text((948, 566), "github.com/agent345345/kestrel", font=font(MONO, 18), fill=DIM)
    return image


def main() -> int:
    BRAND.mkdir(parents=True, exist_ok=True)
    mark_image(512).save(BRAND / "kestrel-mark.png")
    mark_image(64).save(BRAND / "favicon.png")
    logo_image().save(BRAND / "kestrel-logo.png")
    social_image().save(BRAND / "social-preview.png")
    print("wrote brand assets")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
