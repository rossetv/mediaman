"""Home's pictures and its rows read again (static/js/tv/home.js, rows.js), under node, beside
the real tv.js: what is asked for first, the hero shown once decoded with its neighbours fetched
ahead, and Home kept up to date while it is open."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_home_fresh_harness.js"


def _run(scenario: str):
    result = run_node(HARNESS, scenario, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_first_home_asks_for_the_heros_picture_before_any_poster() -> None:
    assert _run("first")["asked"][0] == "/art/c1"


def test_the_hero_cross_fades_only_once_its_picture_is_decoded() -> None:
    out = _run("decode")
    assert out["loaded"] == ["tvh-art is-new"]
    assert out["decoded"] == ["tvh-art"]
    # A browser with no decode() shows it as it loads.
    assert out["old"] == ["tvh-art"]
    assert out["errors"] == []


def test_the_next_cards_backdrop_is_fetched_ahead_once_the_heros_own_is_in() -> None:
    out = _run("ahead")
    assert out["before"] == ["/art/f1"]
    # The hero on f1, f2 ahead; rested on f6 going right, f7; on f4 going left, f3.
    assert out["after"] == ["/art/f1", "/art/f2", "/art/f6", "/art/f7", "/art/f4", "/art/f3"]
    # Fetched ahead, never drawn: the screen holds the hero's own picture alone.
    assert out["shown"] == ["/art/f4"]
    assert out["errors"] == []


def test_home_read_again_with_nothing_in_it_drops_its_rows_and_says_it_is_empty() -> None:
    out = _run("emptied")
    assert out["heads"] == [] and out["hero"] is None
    assert out["said"] == ["Nothing to watch yet"]
    assert not out["focusOnCard"] and out["focused"] is not None
    assert out["errors"] == []


def test_an_idle_home_is_read_again_keeping_its_focus_and_unchanged_cards() -> None:
    out = _run("idle")
    assert (out["early"], out["read"]) == (out["first"], out["first"] + 1)
    assert out["focused"] == "c2" and out["same"]
    assert out["downloads"][0] == "Importing" and out["films"] == 13
    assert out["errors"] == []


def test_home_is_not_read_again_while_keys_are_pressed_but_is_on_waking() -> None:
    out = _run("idle")
    assert out["busy"] == out["read"]
    assert out["still"] == out["busy"] + 1
    assert out["back"] == out["still"] + 1


def test_a_row_paged_by_a_pointer_stays_paged_as_home_is_read_again() -> None:
    out = _run("paged")
    assert out["homes"] == 2
    assert out["was"] != "translateX(0px)" and out["now"] == out["was"]
    assert out["errors"] == []


def test_a_home_that_came_up_empty_shows_the_rows_that_come_later() -> None:
    out = _run("fromEmpty")
    assert out["said"] == ["Nothing to watch yet"]
    assert out["heads"] == ["Continue watching", "Downloads", "Films"]
    assert "is-off" in out["msg"]
    assert out["errors"] == []
