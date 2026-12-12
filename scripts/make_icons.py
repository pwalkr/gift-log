"""Regenerate the PWA icons in static/icons (needs Pillow)."""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "static" / "icons"
BG = (179, 38, 62)
BOX = (255, 255, 255)
RIBBON = (255, 196, 92)


def gift(size: int, scale: float, rounded: bool) -> Image.Image:
    s = 4 * size  # draw big, downsample for anti-aliasing
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if rounded:
        d.rounded_rectangle([0, 0, s - 1, s - 1], radius=int(s * 0.22), fill=BG)
    else:
        d.rectangle([0, 0, s, s], fill=BG)
    c = s / 2
    u = s * scale / 100  # units of 1% of the content area
    # box body and lid
    d.rounded_rectangle(
        [c - 30 * u, c - 6 * u, c + 30 * u, c + 34 * u], radius=int(4 * u), fill=BOX
    )
    d.rounded_rectangle(
        [c - 36 * u, c - 20 * u, c + 36 * u, c - 4 * u], radius=int(4 * u), fill=BOX
    )
    # ribbon
    d.rectangle([c - 6 * u, c - 20 * u, c + 6 * u, c + 34 * u], fill=RIBBON)
    # bow loops
    d.ellipse([c - 28 * u, c - 40 * u, c - 2 * u, c - 18 * u], outline=RIBBON, width=int(6 * u))
    d.ellipse([c + 2 * u, c - 40 * u, c + 28 * u, c - 18 * u], outline=RIBBON, width=int(6 * u))
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    gift(192, 1.0, True).save(OUT / "icon-192.png")
    gift(512, 1.0, True).save(OUT / "icon-512.png")
    gift(512, 0.78, False).save(OUT / "maskable-512.png")  # keep inside the safe zone
    print("icons written to", OUT)
