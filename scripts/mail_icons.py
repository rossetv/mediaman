"""Draws the rating icons mail shows (static/mail/*.png) from the app's own SVG icons.

Mail clients do not show inline SVG, so each icon is a PNG at twice the 16px it is shown at.
Run from the repository's root after changing an icon in templates/_icons.html; needs
``rsvg-convert`` (librsvg) on the PATH::

    python scripts/mail_icons.py
"""

from __future__ import annotations

import re
import subprocess  # nosec B404 - runs rsvg-convert, a fixed local tool
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICONS = ROOT / "src/mediaman/web/templates/_icons.html"
OUT = ROOT / "src/mediaman/web/static/mail"
SIZE = 32

#: Each PNG: the icon it is drawn from, the square of the icon's 640x512 box it shows, and the
#: colour its unfilled paths take: the cards' colour, the star and splat a shade deeper so they
#: still stand out on a light mail's grey chip.
DRAWN = {
    "rating-star.png": ("i-star", "80 3 480 480", "#ffc300"),
    "rating-tomato.png": ("i-tomato", "84 30 472 472", "#ff453a"),
    "rating-splat.png": ("i-splat", "54 18 544 544", "#30b350"),
}


def _symbol(icon: str) -> str:
    found = re.search(rf'<symbol id="{icon}"[^>]*>(.*?)</symbol>', ICONS.read_text(), re.S)
    if found is None:
        raise SystemExit(f"{icon} is not in {ICONS.name}")
    return found.group(1)


def main() -> None:
    for name, (icon, box, fill) in DRAWN.items():
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}" '
            f'width="{SIZE}" height="{SIZE}" fill="{fill}">{_symbol(icon)}</svg>'
        )
        subprocess.run(  # nosec B603 B607 - fixed arguments, no shell
            ["rsvg-convert", "-o", str(OUT / name)], input=svg.encode(), check=True
        )


if __name__ == "__main__":
    main()
