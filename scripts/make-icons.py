#!/usr/bin/env python3
"""Build every OpenGenie icon from one piece of full-bleed square artwork (assets/brand/app-icon-art.png).

  core/.venv/bin/python scripts/make-icons.py [art.png]

Writes
  apps/macos/Resources/AppIcon.icns     the macOS app icon (Apple's 824/1024 superellipse grid, soft shadow)
  assets/brand/app-icon-1024.png        the same icon as a PNG, for docs and stores
  site/assets/icons/favicon-32.png      browser tab (tile fills the canvas, no shadow)
  site/assets/icons/icon-192.png        high-density favicon / web app icon
  site/assets/icons/apple-touch-icon.png  180 px, square (iOS rounds it itself)

The artwork is Genie as a planet with a ring of dust (Wallfacer's 星辰大海). The ring is the point of the icon,
so every size uses the whole artwork; nothing is cropped for small sizes.
Needs Pillow and macOS `iconutil`.
"""
import math
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
ART = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "assets/brand/app-icon-art.png"


def superellipse(size: int, body: float, n: float = 5.0, ss: int = 4) -> Image.Image:
    """An alpha mask: a superellipse `body` px wide centred in `size` (Apple's icon shape), supersampled."""
    S, b = size * ss, body * ss
    o, a = (S - b) / 2, b / 2
    pts = []
    for i in range(1440):
        t = 2 * math.pi * i / 1440
        c, s = math.cos(t), math.sin(t)
        pts.append((o + a + a * math.copysign(abs(c) ** (2 / n), c), o + a + a * math.copysign(abs(s) ** (2 / n), s)))
    m = Image.new("L", (S, S), 0)
    ImageDraw.Draw(m).polygon(pts, fill=255)
    return m.resize((size, size), Image.LANCZOS)


def mac_icon(art: Image.Image, size: int = 1024) -> Image.Image:
    """macOS grid: the art in an 824/1024 superellipse with a soft shadow and a faint rim so it holds on dark docks."""
    body = round(size * 824 / 1024)
    off = (size - body) // 2
    tile = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    tile.paste(art.resize((body, body), Image.LANCZOS), (off, off))
    mask = superellipse(size, body)
    tile.putalpha(mask)
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shadow.putalpha(mask.filter(ImageFilter.GaussianBlur(size * 0.02)).point(lambda v: int(v * 0.42)))
    shadow = shadow.transform(shadow.size, Image.AFFINE, (1, 0, 0, 0, 1, -size * 0.012))
    inner = superellipse(size, body - 3 * size / 1024)
    rim = Image.new("RGBA", (size, size), (255, 255, 255, 0))
    rim.putalpha(Image.composite(mask, Image.new("L", mask.size, 0), inner.point(lambda v: 255 - v)).point(lambda v: int(v * 0.10)))
    return Image.alpha_composite(Image.alpha_composite(shadow, tile), rim)


def web_tile(art: Image.Image, size: int) -> Image.Image:
    """Favicon: the same superellipse, filling the whole canvas (tabs are tiny; no room for a margin or shadow)."""
    big = 512
    tile = art.resize((big, big), Image.LANCZOS).convert("RGBA")
    tile.putalpha(superellipse(big, big))
    return tile.resize((size, size), Image.LANCZOS)


def main() -> None:
    art = Image.open(ART).convert("RGB")
    if art.width != art.height:
        sys.exit(f"{ART} must be square")
    icon = mac_icon(art)

    brand = ROOT / "assets/brand/app-icon-1024.png"
    icon.save(brand)

    res = ROOT / "apps/macos/Resources"
    res.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir()
        for pt in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                px = pt * scale
                name = f"icon_{pt}x{pt}{'@2x' if scale == 2 else ''}.png"
                icon.resize((px, px), Image.LANCZOS).save(iconset / name)
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(res / "AppIcon.icns")], check=True)

    web = ROOT / "site/assets/icons"
    web.mkdir(parents=True, exist_ok=True)
    web_tile(art, 32).save(web / "favicon-32.png")
    web_tile(art, 192).save(web / "icon-192.png")
    art.resize((180, 180), Image.LANCZOS).save(web / "apple-touch-icon.png")

    for p in (res / "AppIcon.icns", brand, web / "favicon-32.png", web / "icon-192.png", web / "apple-touch-icon.png"):
        print(f"  {p.relative_to(ROOT)}  {p.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
