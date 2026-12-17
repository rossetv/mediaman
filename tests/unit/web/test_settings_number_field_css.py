"""The settings number fields have room for four digits beside the browser's spinner arrows."""

from __future__ import annotations

from tests.unit.web._css import px, style

SHEET = "_settings_pg.css"
# 4 digits of the 16px phone size (about 9px each, tabular) and the widest spinner (about 19px),
# plus the field's own side padding (2 x 12px) and border (2 x 1px).
FOUR_DIGITS_AND_SPINNER = 4 * 9 + 19 + 2 * 12 + 2


def test_number_field_is_wide_enough_for_four_digits_and_the_spinner() -> None:
    rule = style(".setg-pg .inp--num", SHEET)
    assert px(rule["width"]) >= FOUR_DIGITS_AND_SPINNER
    assert px(rule["max-width"]) >= px(rule["width"])
