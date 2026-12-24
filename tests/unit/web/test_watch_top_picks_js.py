"""Recommended's row of top picks (watch/top-picks.js), run under node against a fake DOM."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "watch_top_picks_harness.js"


_run = partial(run_harness, HARNESS)


def test_the_row_holds_as_many_as_fit_its_width_and_recounts_as_it_changes() -> None:
    out = _run("fits")
    # Cards 200 wide with 16 between: four in 1000, two in 450, all six in 2400.
    assert out["wide"] == ["pick-1", "pick-2", "pick-3", "pick-4"]
    assert out["narrow"] == ["pick-1", "pick-2"]
    assert out["widest"] == [f"pick-{n}" for n in range(1, 7)]
    # Told each time, so the grid under it can hide the ones it shows.
    assert out["shown"] == [out["wide"], out["narrow"], out["widest"]]
    assert out["more"] == "More picks"


def test_cards_grown_to_fill_the_row_are_counted_by_their_basis_and_keep_their_number() -> None:
    out = _run("grown")
    # 200 wide at their basis: four fit in 1000, though each is drawn 290 wide.
    assert out["first"] == ["pick-1", "pick-2", "pick-3", "pick-4"]
    assert out["again"] == out["first"]


def test_nothing_in_the_row_moves_by_itself() -> None:
    assert _run("fits")["timersSet"] == 0


def test_each_card_is_ranked_the_first_set_apart_and_none_waits_to_load() -> None:
    out = _run("fits")
    assert out["ranks"] == [f"Number {n}" for n in range(1, 7)]
    assert (out["top"], out["lazy"]) == (1, 0)


def test_a_card_pointed_at_grows_into_its_preview_after_a_breath_and_closes_when_left() -> None:
    out = _run("hover")
    assert (out["before"], out["open"], out["left"]) == (False, True, False)
    # The page's scroll is followed only while a preview is open.
    assert out["listening"] == [0, 1, 0]
    assert (out["title"], out["why"], out["rank"]) == ("Pick 2", "Because 2", "Number 2")
    assert out["buttons"] == ["Get", "More info about Pick 2", "Mark as watched"]
    # The preview's picture is the backdrop at the smaller size, not the full one.
    assert out["art"] == "/api/watch/img/tmdb/w780/w2.jpg"


def test_the_keyboard_opens_a_preview_and_moves_down_into_its_buttons_and_back() -> None:
    out = _run("keys")
    assert out == {
        "open": True,
        "down": "Get",
        "right": "More info about Pick 1",
        "left": "Get",
        "up": True,
        "stillOpen": True,
        "escaped": False,
    }


def test_get_pressed_by_the_keyboard_leaves_the_focus_on_its_card() -> None:
    assert _run("getByKey") == {"pressed": "Get this film", "at": True, "open": False}


def test_on_a_touch_screen_a_tap_opens_the_title_and_nothing_grows() -> None:
    assert _run("touch") == {"open": False, "opened": "pick-1"}


def test_only_picks_are_taken_and_none_is_no_row() -> None:
    assert _run("refs") == {"kept": ["pick-1", "pick-4"], "none": None}


def test_more_picks_is_headed_only_while_some_follow_the_row() -> None:
    assert _run("more") == {
        "some": {"hidden": False, "count": "3 more, best first"},
        "none": {"hidden": True, "count": ""},
        "again": {"hidden": False, "count": "2 more, best first"},
    }
