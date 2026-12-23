"""Draws the pictures mail shows (static/mail/*.png) from the app's own SVG: its name, and the
rating icons that mails already in people's inboxes still load.

Mail clients do not show inline SVG, so each is a PNG at twice the size it is shown at.
Run from the repository's root after changing templates/_wordmark.html or an icon in
templates/_icons.html; needs ``rsvg-convert`` (librsvg) on the PATH::

    python scripts/mail_icons.py
"""

from __future__ import annotations

import re
import subprocess  # nosec B404 - runs rsvg-convert, a fixed local tool
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "src/mediaman/web/templates"
ICONS = TEMPLATES / "_icons.html"
WORDMARK = TEMPLATES / "_wordmark.html"
OUT = ROOT / "src/mediaman/web/static/mail"
SIZE = 32
#: The name on a dark pill of its own, as shown, so that it reads on a light mail, a dark one and
#: one whose colours the program turned round: the pill's size, and the name's width in it.
MARK = (128, 38)
MARK_NAME = 92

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


def _mark() -> str:
    width, height = MARK
    box_width, box_height = 4210, 970
    scale = MARK_NAME / box_width
    name = re.sub(r"\{#.*?#\}", "", WORDMARK.read_text(), flags=re.S)
    left, top = (width - MARK_NAME) / 2, (height - box_height * scale) / 2
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width * 2}" height="{height * 2}">'
        f'<rect width="{width}" height="{height}" rx="{height / 2}" fill="#1d1d1f"/>'
        f'<g color="#fff" transform="translate({left} {top}) scale({scale}) translate(0 735)">'
        f"{name}</g></svg>"
    )


def _write(name: str, svg: str) -> None:
    subprocess.run(  # nosec B603 B607 - fixed arguments, no shell
        ["rsvg-convert", "-o", str(OUT / name)], input=svg.encode(), check=True
    )


def main() -> None:
    _write("mark.png", _mark())
    for name, (icon, box, fill) in DRAWN.items():
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}" '
            f'width="{SIZE}" height="{SIZE}" fill="{fill}">{_symbol(icon)}</svg>'
        )
        _write(name, svg)


if __name__ == "__main__":
    main()
