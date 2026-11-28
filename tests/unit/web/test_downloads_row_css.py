"""The download page's episode rows on a phone, read from _dl.css."""

from __future__ import annotations

from tests.unit.web._css import style

SHEET = "_dl.css"
PHONE = "(max-width: 639.98px)"


def test_on_a_phone_an_episodes_name_has_the_mini_bars_room() -> None:
    assert style(".dl-ep-mini-bar", SHEET, PHONE)["display"] == "none"
    assert style(".dl-ep-status-pill", SHEET, PHONE)["grid-column"] == "3 / -1"
