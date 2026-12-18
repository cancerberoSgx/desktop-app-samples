"""Regenerate the app icon files from assets/icons/mycalc.svg.

Run after editing the SVG (from the my-calc directory):

    python3 scripts/generate_icons.py

Produces, next to the SVG:
- mycalc-<size>.png - mycalc-256.png is embedded as the window icon
  (src/main.rs); every size is installed into the hicolor theme by
  aur/PKGBUILD
- mycalc.ico        - Windows .exe icon (embedded by build.rs)
- mycalc.icns       - macOS .app bundle icon (copied in by the CI workflow)

Dev-only requirements (not needed to build the app): `rsvg-convert`
(librsvg) on PATH, and Pillow (`python-pillow` on Arch).
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

ICON_DIR = Path(__file__).resolve().parent.parent / "assets" / "icons"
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
