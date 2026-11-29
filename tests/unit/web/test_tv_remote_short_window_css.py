"""The remote's card on a laptop window the browser's bar has made short."""

import re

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
