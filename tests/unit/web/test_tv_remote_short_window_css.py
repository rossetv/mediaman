"""The remote's card on a laptop window the browser's bar has made short."""

import re

from tests.unit.web._css import px, style
from tests.unit.web.test_watch_css import SHEET, _of

REMOTE = SHEET.parent / "_tv_remote.css"


def test_a_wide_but_short_window_gets_a_strip_of_picture_so_every_control_is_in_view() -> None:
    rule = _of(".tv-rem__hero", "(min-width: 700px) and (max-height: 765px)", REMOTE)
    wide, high = (float(n) for n in re.search(r"aspect-ratio:\s*(\d+)\s*/\s*(\d+)", rule).groups())
    # The card is 750px tall at 2:1 and a 1366x628 window has room for about 610px of it.
    assert wide / high >= 4


def test_a_graph_s_hover_card_is_not_cut_off_by_the_box_of_a_short_graph() -> None:
    rule = _of(".act-chart--stack", None, SHEET.parent / "_watch_activity.css")
    assert "overflow: visible" in rule
    assert "clip-path: inset(-" in rule  # only the sides stay clipped, for the sliding line


def test_the_remote_s_small_action_button_has_a_hit_area_of_a_finger() -> None:
    button = _of(".tv-rem__act", None, REMOTE)
    area = _of(".tv-rem__act::after", None, REMOTE)
    height = int(re.search(r"min-height:\s*(\d+)px", button).group(1))
    reach = int(re.search(r"inset:\s*-(\d+)px", area).group(1))
    assert height + 2 * reach >= 44


def test_the_slow_connection_dot_is_the_colour_of_the_words_beside_it() -> None:
    assert "var(--g-warning-text)" in _of(".tv-dot.is-warn", None, REMOTE)
    assert "var(--g-warning-text)" in _of(".tv-rem__say.is-warn", None, REMOTE)


def test_the_small_bar_s_focus_ring_stands_clear_of_its_words_where_the_picture_is_hidden() -> None:
    side = "(max-height: 520px)"
    assert style(".tv-mini__pic", "_tv_remote.css", side)["display"] == "none"
    ring = style(".tv-mini__open:focus-visible", "_tv_remote.css")
    room = px(style(".tv-mini__open", "_tv_remote.css", side)["padding-inline"])
    assert room - px(ring["outline-offset"]) >= 6


def test_the_remote_on_a_phone_on_its_side_is_a_solid_sheet_as_it_is_upright() -> None:
    # Where a browser draws the glass without its blur, the page's words would read through it.
    glass = style(".tv-rem__glass", "_tv_remote.css", "(max-height: 500px) and (pointer: coarse)")
    assert glass["background"] == "rgb(var(--g-tint))"
    assert glass["backdrop-filter"] == glass["-webkit-backdrop-filter"] == "none"


def test_the_line_that_asks_whom_it_is_watched_with_takes_the_lines_place_and_no_more() -> None:
    line, asks = style(".tv-rem__say", "_tv_remote.css"), style(".tv-rem__with", "_tv_remote.css")
    # Both lie in one cell of the same height, so the card does not move as one gives way.
    assert style(".tv-rem__mid", "_tv_remote.css")["display"] == "grid"
    assert style(".tv-rem__mid > *", "_tv_remote.css")["grid-area"] == "1 / 1"
    assert asks["min-height"] == line["min-height"] and asks["padding"] == line["padding"]
    # Two lines of its words fit that height, and several people scroll on one line.
    words = 2 * px(asks["font-size"]) * float(asks["line-height"])
    assert words + px(asks["padding"].split()[0]) <= px(asks["min-height"])
    # More words than that are cut, so that no name makes it taller.
    said = style(".tv-rem__with > span", "_tv_remote.css")
    assert (said["-webkit-line-clamp"], said["overflow"]) == ("2", "hidden")
    assert style(".tv-rem__with.is-many", "_tv_remote.css")["overflow-x"] == "auto"
    assert style(".tv-rem__with.is-many > *", "_tv_remote.css")["flex"] == "none"


def test_a_person_s_button_on_the_remote_has_a_hit_area_of_a_finger() -> None:
    button = style(".tv-rem__who", "_tv_remote.css")
    reach = style(".tv-rem__who::after", "_tv_remote.css")["inset"].split()[0]
    # Its reach is from inside its edge, which its height counts.
    edge = px(button["border"].split()[0])
    assert px(button["height"]) - 2 * edge + 2 * abs(px(reach)) >= 44
    # That reach is over the seek row's, drawn after it, while the line shows.
    assert style(".tv-rem__mid.has-with", "_tv_remote.css")["z-index"] == "1"
    # One button gives way to the words beside it only once they are down to a word a line.
    words = style(".tv-rem__with:not(.is-many) > span", "_tv_remote.css")
    one = style(".tv-rem__with:not(.is-many) > .tv-rem__who", "_tv_remote.css")
    assert (words["flex"], words["min-width"]) == ("0 1000 auto", "min-content")
    assert (one["flex"], one["min-width"]) == ("0 1 auto", "0")
    # "Me too" is never the one cut.
    me = style(".tv-rem__with:not(.is-many) > .tv-rem__who.is-me", "_tv_remote.css")
    assert me["flex"] == "none"
    # Among several, a long name is cut so that the next person shows.
    many = style(".tv-rem__with.is-many .tv-rem__who > span", "_tv_remote.css")
    assert many["max-width"] == "11ch"


def test_whose_it_is_stays_on_the_titles_one_line_and_what_it_is_gives_way() -> None:
    line = style(".tv-rem__sub.has-tail", "_tv_remote.css")
    assert (line["display"], line["white-space"]) == ("flex", "pre")
    part = style(".tv-rem__sub.has-tail > span", "_tv_remote.css")
    assert (part["overflow"], part["text-overflow"]) == ("hidden", "ellipsis")
    # Whose it is stays whole until what it is is down to a few letters.
    assert style(".tv-rem__sub.has-tail > :first-child", "_tv_remote.css")["min-width"] == "4ch"
    whose = style(".tv-rem__sub.has-tail > :last-child", "_tv_remote.css")
    assert (whose["flex"], whose["max-width"]) == ("none", "calc(100% - 4ch)")


def test_how_many_more_on_a_poster_is_never_what_a_long_name_cuts() -> None:
    assert style(".watch-card__with-more", "_watch.css")["flex"] == "none"
    name = style(".watch-card__with-name", "_watch.css")
    assert (name["overflow"], name["text-overflow"]) == ("hidden", "ellipsis")
    said = style(".watch-banner__with > span", "_watch.css")
    assert (said["overflow"], said["text-overflow"]) == ("hidden", "ellipsis")
    # A name is as its person wrote it, not in the label's capitals.
    assert style(".watch-banner__with", "_watch.css")["text-transform"] == "none"


def test_what_says_whom_it_is_watched_with_is_of_the_apps_glass() -> None:
    # A lit top edge over the glass's own edge, as the bar's islands and the menus have.
    for selector, sheet in (
        (".tv-rem__who", "_tv_remote.css"),
        (".watch-card__with", "_watch.css"),
    ):
        glass = style(selector, sheet)
        assert glass["border"] == "1px solid var(--g-edge)", selector
        assert glass["border-top-color"] == "var(--g-lit)", selector
        assert glass["box-shadow"] == "var(--g-inset)", selector
    card = style(".watch-card__with", "_watch.css")
    assert card["background"] == "var(--g-thin)"
    assert card["backdrop-filter"] == card["-webkit-backdrop-filter"] == "var(--g-filter)"
    # On the TV, which scrolls its cards, the tint and the edge with no blur.
    rows = (SHEET.parent / "tv-rows.css").read_text(encoding="utf-8")
    edged = r"@supports \(--a: 0\) \{\s*\.tvc-with \{[^}]*border-top-color: var\(--g-lit\)"
    assert re.search(edged, rows)


def test_less_motion_stills_the_tick_and_the_press_of_a_person_s_button() -> None:
    still = "(prefers-reduced-motion: reduce)"
    assert "animation: none" in _of('.tv-rem__who[aria-pressed="true"] > i', still, REMOTE)
    assert _of(".tv-rem__who:active", still, REMOTE).count("transform: none") == 1
