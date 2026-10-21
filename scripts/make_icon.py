"""Draw the app icon (a little prize wheel) and write it as an .icns file.

    python scripts/make_icon.py path/to/AppIcon.icns
"""

import math
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

COLOURS = ["#F4A7A3", "#F9CF8E", "#B9D9A6", "#9DCFE0", "#C3B4E6", "#F3B7D3", "#F7E199", "#A8D8C8"]
WOOD = "#5B3E31"
CREAM = "#FBF6EE"
RED = "#D9534F"


def draw(size: int = 1024) -> Image.Image:
    s = size * 4  # supersample, then shrink for smooth edges
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    pad = s * 0.09
    d.rounded_rectangle((pad, pad, s - pad, s - pad), radius=s * 0.18, fill=CREAM)

    c = s / 2
    r = s * 0.31
    cy = c + s * 0.03
    d.ellipse((c - r - s * 0.02, cy - r - s * 0.02, c + r + s * 0.02, cy + r + s * 0.02), fill=WOOD)
    n = len(COLOURS)
    for i, colour in enumerate(COLOURS):
        start = i * 360 / n - 90
        d.pieslice((c - r, cy - r, c + r, cy + r), start, start + 360 / n, fill=colour, outline=WOOD, width=int(s * 0.004))
    for i in range(16):
        a = i / 16 * math.tau
        x, y = c + math.cos(a) * (r + s * 0.01), cy + math.sin(a) * (r + s * 0.01)
        d.ellipse((x - s * 0.007, y - s * 0.007, x + s * 0.007, y + s * 0.007), fill="#F6D58E")

    hub = s * 0.07
    d.ellipse((c - hub, cy - hub, c + hub, cy + hub), fill=CREAM, outline=WOOD, width=int(s * 0.012))
    # A tiny open book on the hub
    bw, bh = hub * 1.1, hub * 0.7
    d.polygon([(c, cy - bh * 0.3), (c - bw * 0.5, cy - bh * 0.5), (c - bw * 0.5, cy + bh * 0.4), (c, cy + bh * 0.55)], fill=RED)
    d.polygon([(c, cy - bh * 0.3), (c + bw * 0.5, cy - bh * 0.5), (c + bw * 0.5, cy + bh * 0.4), (c, cy + bh * 0.55)], fill="#A63B37")

    # Pointer
    pw, ph = s * 0.085, s * 0.12
    top = cy - r - s * 0.07
    d.polygon([(c - pw / 2, top), (c + pw / 2, top), (c, top + ph)], fill=RED)

    return img.resize((size, size), Image.LANCZOS)


def main(out: str) -> None:
    master = draw()
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir()
        for px in (16, 32, 128, 256, 512):
            master.resize((px, px), Image.LANCZOS).save(iconset / f"icon_{px}x{px}.png")
            master.resize((px * 2, px * 2), Image.LANCZOS).save(iconset / f"icon_{px}x{px}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", out], check=True)


if __name__ == "__main__":
    main(sys.argv[1])
