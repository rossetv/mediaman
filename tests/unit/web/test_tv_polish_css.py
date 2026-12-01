"""What the TV app's stylesheets owe a viewer on a sofa: words that keep their descenders, text
that reads from across the room, arrows that stand clear of the screen's edge, cast faces in line
with their heading, and a long name that ends in an ellipsis rather than a cut."""

from __future__ import annotations

import re

import pytest

from tests.unit.web._css import px, rules, style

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


@pytest.mark.parametrize("words", [".tvt-cap", ".tvt-sub"])
def test_a_cast_cards_words_start_where_the_cast_heading_starts(words: str) -> None:
    """A face's card is as wide as the words under it, so that no card's words run out past the
    safe margin, and the first card's start under the heading's first letter."""
    heading = style(".tvt-h", "tv-title.css")
    strip = style(".tvt-strip", "tv-title.css")
    assert px(heading["padding"].split()[1]) == px(strip["padding"].split()[1])
    margins = [
        decls[side]
        for _, selectors, decls in rules("tv-title.css")
        if any("is-face" in sel and sel.endswith(words) for sel in selectors)
        for side in ("margin-left", "margin-right")
        if side in decls
    ]
    assert all(m in ("0", "0px") for m in margins), margins


def test_a_cast_face_sits_in_the_middle_of_its_card() -> None:
    card = style(".tvt-card.is-face", "tv-title.css")
    circle = style(".tvt-card.is-face .tvt-pic", "tv-title.css")
    assert px(card["width"]) > px(circle["width"])
    assert circle["margin"] in ("0 auto", "0px auto")


def test_a_long_name_on_whos_watching_ends_in_an_ellipsis() -> None:
    name = style(".tvp-name", "tv-people.css")
    assert name["display"] == "-webkit-box"
    assert name["-webkit-line-clamp"] == "2"
    assert name["overflow"] == "hidden"


def _selectors(sheet: str) -> list[str]:
    return [sel for _, sels, _ in rules(sheet) for sel in sels]


def test_a_search_card_without_art_gets_the_glyph_and_its_name_at_the_foot() -> None:
    """A search result with no picture stands in as a row's card does: the film or show glyph
    above, the name at the foot of the box and not in its middle."""
    app = _selectors("tv-app.css")
    assert ".tv-sc-pic[data-tint].is-none:before" in app
    assert ".tv-sc-pic[data-tv].is-none:before" in app
    foot = [
        d
        for _, sels, d in rules("tv-app.css")
        if ".tv-sc-pic[data-tint].is-none .tv-sc-alt" in sels
    ]
    assert foot and foot[0]["top"] == "auto" and foot[0]["bottom"] == "0"


RING = 7  # the focus ring's reach outside a card's picture, as tv-app.css draws it


def _scale(transform: str) -> float:
    return float(re.fullmatch(r"scale\(([\d.]+)\)", transform)[1])


@pytest.mark.parametrize(
    ("sheet", "card", "wide", "focused", "gap"),
    [
        (
            "tv-title.css",
            ".tva .tvt-card",
            ".tvt-card.is-wide",
            ".tva .tvt-card.is-wide.is-f",
            "margin-right",
        ),
        (
            "tv-rows.css",
            ".tva .tvc",
            ".tva .tvc-w, .tvc-w .tvc-pic, .tvc-w:before",
            ".tva .tvc-w.is-f",
            "margin",
        ),
    ],
)
def test_a_focused_wide_card_keeps_its_ring_clear_of_the_next_card(sheet, card, wide, focused, gap):
    width = px(style(wide.split(", ")[0], sheet)["width"])
    room = style(card, sheet)[gap].split()
    space = px(room[1] if len(room) > 1 else room[0])
    grown = width * (_scale(style(focused, sheet)["transform"]) - 1) / 2
    assert space - grown - RING >= 8
    # Under reduced motion it does not grow at all.
    reduced = "(prefers-reduced-motion: reduce)"
    assert style(focused, sheet, reduced)["transform"] == "none"


def test_the_focused_item_of_the_profile_menu_is_ringed_as_every_other_target_is() -> None:
    assert style(".tvx .tvp-item.is-f", "tv-people.css").get("box-shadow", "") != "none"


def test_the_pairing_screens_buttons_are_bold_as_the_apps_are() -> None:
    assert style(".b", "tv.css")["font-weight"] == style(".tvx-btn", "tv-app.css")["font-weight"]


def test_the_heros_words_are_gone_before_the_rows_come_up_over_them() -> None:
    words = style(".tvh.is-deep .tvh-txt", "tv-rows.css")["transition-duration"]
    rows = style(".tvh-rows", "tv-rows.css")["transition"]
    assert float(words.rstrip("s")) < float(re.search(r"([\d.]+)s", rows)[1]) / 2
    # With reduced motion the rows come at once, and the words go at once with them.
    still = style(".tvh.is-deep .tvh-txt", "tv-rows.css", "(prefers-reduced-motion: reduce)")
    assert still["transition-duration"] == "0s"
