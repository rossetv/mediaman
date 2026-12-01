"""The grid's styles (_watch_grid.css) against what a row's far card is given (_watch_browse.css)."""

from __future__ import annotations

from tests.unit.web._css import style

#: Each property a far card may set, at the value a near card has.
_NEAR = {"content-visibility": "visible", "contain-intrinsic-height": "none"}


def test_a_card_going_far_in_the_grid_changes_nothing_layout_reads() -> None:
    # A change there lays out every card of the grid again, on each frame of a scroll.
    far = style(".watch-card[data-far]", "_watch_browse.css")
    in_grid = style(".watch-grid-host .watch-card[data-far]", "_watch_grid.css")
    assert {prop: in_grid.get(prop) for prop in far} == {prop: _NEAR.get(prop) for prop in far}


def test_the_active_filter_pill_keeps_its_own_fill_over_the_bar_s_pill_fill() -> None:
    # The bar's `.fpill` rule is as specific as the shared `.fpill.on`, and this sheet loads
    # later, so without a rule of its own the active pill turns black text on a faint fill.
    active = style(".watch-all__filters > .fpill.on", "_watch_grid.css")
    assert active.get("background") == "var(--t1)"
    assert active.get("color") == "#000"
