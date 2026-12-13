"""What the storage panel's stylesheet has to hold, read as rules."""

from __future__ import annotations

import re
from pathlib import Path

SHEET = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/_watch_space.css"


def _declarations(selector: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", SHEET.read_text(encoding="utf-8"), flags=re.S)
    block = re.search(re.escape(selector) + r" \{([^{}]*)\}", css)
    assert block, selector
    return block.group(1)


def test_the_off_chip_keeps_its_words_and_icon_in_the_text_colour_when_colours_are_forced() -> None:
    css = re.sub(r"/\*.*?\*/", "", SHEET.read_text(encoding="utf-8"), flags=re.S)
    forced = css.split("@media (forced-colors: active)")[1]
    rule = ".space-meter--off .space-meter__free, .space-meter--off > .ico { color: ButtonText; }"
    assert rule in forced
