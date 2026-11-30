"""What the TV app's stylesheets owe a viewer on a sofa: words that keep their descenders, text
that reads from across the room, arrows that stand clear of the screen's edge, and a long name that
ends in an ellipsis rather than a cut."""

from __future__ import annotations

import pytest

from tests.unit.web._css import px, style

MIN_READABLE = 24
SAFE_MARGIN = 96
ARROW = 76


@pytest.mark.parametrize(
    ("selector", "sheet"),
    [
        (".tvt-sub", "tv-title.css"),
        (".tvt-meta .tvt-cert", "tv-title.css"),
        (".tvt-next", "tv-title.css"),
        (".tvc-st", "tv-rows.css"),
        (".tvx .tvx-tip-x", "tv-app.css"),
        (".tvp-in-k", "tv-people.css"),
    ],
)
def test_the_small_print_on_the_tv_reads_from_a_sofa(selector: str, sheet: str) -> None:
    assert px(style(selector, sheet)["font-size"]) >= MIN_READABLE


@pytest.mark.parametrize(
    ("selector", "sheet"), [(".tvh-title", "tv-rows.css"), (".tvt-name", "tv-title.css")]
)
def test_a_names_last_line_keeps_room_for_its_descenders(selector: str, sheet: str) -> None:
    """The box clips what overflows it, so the room under the last line is padding inside it."""
    name = style(selector, sheet)
    assert name["overflow"] == "hidden"
    assert px(name["padding-bottom"]) >= 0.15 * px(name["font-size"])


def test_the_pointers_arrows_stand_inside_the_safe_margin() -> None:
    """Each arrow's button is one margin wide, at the edge; its disc sits past the margin."""
    button = px(style(".tva .tvr-pg", "tv-rows.css")["width"])
    left = px(style(".tvr-pg-l i", "tv-rows.css")["left"])
    right = px(style(".tvr-pg-r i", "tv-rows.css")["left"])
    assert left >= SAFE_MARGIN
    assert button - (right + ARROW) >= SAFE_MARGIN


def test_a_long_name_on_whos_watching_ends_in_an_ellipsis() -> None:
    name = style(".tvp-name", "tv-people.css")
    assert name["display"] == "-webkit-box"
    assert name["-webkit-line-clamp"] == "2"
    assert name["overflow"] == "hidden"
