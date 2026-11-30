"""What the TV app's stylesheets owe a viewer on a sofa: words that keep their descenders, text
that reads from across the room, arrows that stand clear of the screen's edge, cast faces in line
with their heading, and a long name that ends in an ellipsis rather than a cut."""

from __future__ import annotations

import pytest

from tests.unit.web._css import px, style

MIN_READABLE = 24
SAFE_MARGIN = 96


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


def _length(value: str, name: dict[str, str]) -> float:
    """A length in px, from px or from em of the name's font size."""
    return float(value[:-2]) * px(name["font-size"]) if value.endswith("em") else px(value)


def _line(name: dict[str, str]) -> float:
    """A line's height in px, from a line-height given in px or as a multiple of the font size."""
    height = name["line-height"]
    return px(height) if height.endswith("px") else float(height) * px(name["font-size"])


def _name(selectors: tuple[str, ...], sheet: str) -> dict[str, str]:
    name: dict[str, str] = {"padding-bottom": "0px"}
    for selector in selectors:
        name.update(style(selector, sheet))
    return name


@pytest.mark.parametrize(
    ("selectors", "sheet"),
    [
        ((".tvh-title",), "tv-rows.css"),
        ((".tvt-name",), "tv-title.css"),
        ((".tvt-name", ".tvt-name.is-long"), "tv-title.css"),
        ((".tvp-name",), "tv-people.css"),
    ],
)
def test_a_clamped_name_holds_two_whole_lines_above_its_padding(
    selectors: tuple[str, ...], sheet: str
) -> None:
    """Boxes are border-box on the TV, so the room under the last line comes out of max-height."""
    name = _name(selectors, sheet)
    assert name["overflow"] == "hidden"
    assert name["-webkit-line-clamp"] == "2"
    room = _length(name["max-height"], name) - _length(name["padding-bottom"], name)
    assert room >= 2 * _line(name)


@pytest.mark.parametrize(
    ("selectors", "sheet"),
    [
        ((".tvh-title",), "tv-rows.css"),
        ((".tvt-name",), "tv-title.css"),
        ((".tvt-name", ".tvt-name.is-long"), "tv-title.css"),
    ],
)
def test_a_clamped_names_padding_shows_its_descenders_but_never_the_top_of_a_third_line(
    selectors: tuple[str, ...], sheet: str
) -> None:
    """At line-height 1.04 a descender runs about .05em under the line box, and the tallest
    letters of the line clamped away start about .14em under it; the padding sits between."""
    name = _name(selectors, sheet)
    font = px(name["font-size"])
    padding = _length(name["padding-bottom"], name)
    assert 0.06 * font <= padding <= 0.1 * font
    assert _length(name["max-height"], name) <= 2 * _line(name) + padding + 1


def test_the_pointers_arrows_stand_inside_the_safe_margin() -> None:
    """Each arrow's button is one margin wide, at the edge; its disc sits past the margin."""
    button = px(style(".tva .tvr-pg", "tv-rows.css")["width"])
    disc = px(style(".tvr-pg i", "tv-rows.css")["width"])
    left = px(style(".tvr-pg-l i", "tv-rows.css")["left"])
    right = px(style(".tvr-pg-r i", "tv-rows.css")["left"])
    assert left >= SAFE_MARGIN
    assert button - (right + disc) >= SAFE_MARGIN


def test_an_arrow_stands_on_a_fade_that_a_pointer_reaches_through() -> None:
    """The fade is the arrow's own, so it shows only where the arrow does; the cards it darkens
    still take the pointer."""
    disc = px(style(".tvr-pg i", "tv-rows.css")["width"])
    for side in ("l", "r"):
        fade = style(f".tvr-pg-{side}:before", "tv-rows.css")
        assert fade["pointer-events"] == "none"
        assert "gradient" in fade["background"]
        assert px(fade["width"]) > SAFE_MARGIN + disc


def test_a_cast_face_starts_where_the_cast_heading_starts() -> None:
    """A face's card is as wide as its circle, so the circle sits at the row's edge, under the
    heading's first letter."""
    heading = style(".tvt-h", "tv-title.css")
    strip = style(".tvt-strip", "tv-title.css")
    assert px(heading["padding"].split()[1]) == px(strip["padding"].split()[1])
    card = style(".tvt-card.is-face", "tv-title.css")
    circle = style(".tvt-card.is-face .tvt-pic", "tv-title.css")
    assert px(card["width"]) == px(circle["width"])


def test_a_long_name_on_whos_watching_ends_in_an_ellipsis() -> None:
    name = style(".tvp-name", "tv-people.css")
    assert name["display"] == "-webkit-box"
    assert name["-webkit-line-clamp"] == "2"
    assert name["overflow"] == "hidden"


@pytest.mark.parametrize("words", [".tvt-cap", ".tvt-sub"])
def test_the_words_under_the_first_cast_face_stay_inside_the_safe_margin(words: str) -> None:
    """The words under a face run wider than its circle; the first face's circle starts at the
    margin, so its words may not run out to the left of it."""
    first: dict[str, str] = {}
    for selector in (f".tvt-card.is-face {words}", f".tvt-card.is-face:first-child {words}"):
        first.update(style(selector, "tv-title.css"))
    assert first["margin-left"] == "0" or px(first["margin-left"]) >= 0
