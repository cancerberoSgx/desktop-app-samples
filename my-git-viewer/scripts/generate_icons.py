"""Regenerate the app icon files from the SVG in app/assets/icons/
(<app id>.svg - the one SVG in that directory; its name is the app id).

Run after editing the SVG (from the project root):

    .venv/bin/python scripts/generate_icons.py

Produces, next to the SVG:
- <app id>-<size>.png - window icon sizes loaded at runtime
  (app/app_icon.py) and installed into the hicolor theme by aur/PKGBUILD
- <app id>.ico        - Windows executable icon (the PyInstaller .spec)
- <app id>.icns       - macOS app bundle icon (the PyInstaller .spec)

Dev-only requirements (not needed to run the app): `rsvg-convert`
(librsvg) on PATH, and Pillow in the venv.
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

ICON_DIR = Path(__file__).resolve().parent.parent / "app" / "assets" / "icons"
PNG_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


def render(svg: Path, size: int, out: Path) -> None:
    subprocess.run(["rsvg-convert", "-w", str(size), "-h", str(size), str(svg), "-o", str(out)], check=True)


def main() -> int:
    if shutil.which("rsvg-convert") is None:
        print("rsvg-convert not found - install librsvg", file=sys.stderr)
        return 1
    svgs = list(ICON_DIR.glob("*.svg"))
    if len(svgs) != 1:
        print(f"Expected exactly one .svg in {ICON_DIR}, found {len(svgs)}", file=sys.stderr)
        return 1
    svg = svgs[0]
    app_id = svg.stem
    for size in PNG_SIZES:
        render(svg, size, ICON_DIR / f"{app_id}-{size}.png")

    # Each ICO/ICNS size is rendered from the SVG rather than downscaled
    # from one big PNG, so the small sizes stay crisp.
    with tempfile.TemporaryDirectory() as tmp:
        images = {}
        for size in sorted(set(ICO_SIZES) | {1024}):
            path = Path(tmp) / f"{size}.png"
            render(svg, size, path)
            images[size] = Image.open(path).convert("RGBA")
        images[256].save(
            ICON_DIR / f"{app_id}.ico",
            sizes=[(s, s) for s in ICO_SIZES],
            append_images=[images[s] for s in ICO_SIZES if s != 256],
        )
        images[1024].save(ICON_DIR / f"{app_id}.icns")
    print(f"Icons written to {ICON_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
