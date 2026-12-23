"""What the storage panel's stylesheet has to hold, read as rules."""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.web._css import style

SHEET = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/_watch_space.css"


def _declarations(selector: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", SHEET.read_text(encoding="utf-8"), flags=re.S)
    block = re.search(re.escape(selector) + r" \{([^{}]*)\}", css)
    assert block, selector
    return block.group(1)


def test_the_off_chip_keeps_its_words_and_icon_in_the_text_colour_when_colours_are_forced() -> None:
    css = re.sub(r"/\*.*?\*/", "", SHEET.read_text(encoding="utf-8"), flags=re.S)
    forced = css.split("@media (forced-colors: active)")[1]
    rule = ".space-meter--off > .space-meter__off { color: ButtonText; }"
    assert rule in forced


def test_the_panels_bar_keeps_to_the_width_of_the_text_and_the_cards() -> None:
    assert "margin" not in style(".space-bar", "_watch_space.css")


def test_on_a_phone_the_posters_give_way_to_a_kinds_name_and_count() -> None:
    phone = "(max-width: 479.98px)"
    up_to_480 = "(max-width: 480px)"
    columns = style(".space-cat", "_watch_space.css", up_to_480)["grid-template-columns"]
    # the words are sized before the posters, which have the rest and clip what does not fit
    assert "minmax(0, max-content) minmax(0, 1fr)" in columns
    assert int(style(".space-cat", "_watch_space.css", phone)["gap"].removesuffix("px")) >= 8
    peek = style(".space-peek", "_watch_space.css", up_to_480)
    assert (peek["flex-wrap"], peek["overflow"]) == ("wrap", "hidden")
