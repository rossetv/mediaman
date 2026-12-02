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
