"""With reduced motion, the Settings pane, its sections and the save bar change at once.

Read from the stylesheet, since no layout engine runs here.
"""

from __future__ import annotations

import re

from tests.unit.web._css import style, text

SHEET = "_settings_pg.css"
REDUCED = "(prefers-reduced-motion: reduce)"


def _animates(name: str) -> set[str]:
    """What the keyframes called *name* change."""
    found = re.search(
        rf"@keyframes {re.escape(name)}\s*\{{((?:[^{{}}]*\{{[^}}]*\}})*)\s*\}}", text(SHEET)
    )
    assert found, name
    return {prop.strip() for prop in re.findall(r"([\w-]+)\s*:", found[1])}


def _instant(selector: str) -> None:
    assert style(selector, SHEET, REDUCED)["animation"].split()[0] == "none", selector


def test_reduced_motion_moves_and_fades_neither_side_of_the_pane() -> None:
    for side in (".stx__nav", ".stx__body", ".stx.is-in > .stx__nav", ".stx.is-in > .stx__body"):
        rule = style(side, SHEET, REDUCED)
        assert rule["transform"].split()[0] == "none", side
        assert rule["transition"].split()[0] == "none", side


def test_a_section_arriving_beside_the_list_fades_and_rises_with_motion_and_not_without() -> None:
    arriving = style(".stx-sec.is-arriving", SHEET)["animation"].split()[0]
    assert _animates(arriving) == {"opacity", "transform"}
    _instant(".stx-sec.is-arriving")


def test_the_save_bar_slides_in_with_motion_and_is_instant_without() -> None:
    assert "stx-save-in" in style(".stx-save", SHEET)["animation"]
    _instant(".stx-save")
    assert style(".stx-save.is-leaving", SHEET, REDUCED)["display"] == "none"
