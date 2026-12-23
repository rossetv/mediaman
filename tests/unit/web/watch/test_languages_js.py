"""watch/languages.js under node: the language list's failure and a copy's time left."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "languages_harness.js"


def _run(scenario: str):
    result = run_node(HARNESS, scenario, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_language_list_offers_try_again_after_every_failure_until_it_loads() -> None:
    steps = _run("tryAgain")
    assert [s["shows"] for s in steps] == ["failed"] + ["loading", "failed"] * 2 + [
        "loading",
        "languages",
    ]
    assert all(s["buttons"] == ["Try again"] for s in steps if s["shows"] == "failed")
    # A retry that fails again hands the keyboard to the new Try again, not the page.
    assert [s["focused"] for s in steps if s["shows"] == "failed"] == [False, True, True]
    # While it waits, and once the languages come, the keyboard is on the search.
    assert [s["at"] for s in steps if s["shows"] != "failed"] == ["lp-input"] * 4
    # The search names no count it does not know.
    assert {s["says"] for s in steps[:-1]} == {"Search languages"}
    assert steps[-1]["says"] == "Search 1 languages"


def test_a_copy_on_its_way_says_its_time_left_in_hours_and_minutes() -> None:
    assert _run("left") == {
        "0": " · <1m left",
        "45": " · about 45 min left",
        "60": " · about 1 h left",
        "340": " · about 5 h 40 min left",
    }


def test_a_stuck_copy_says_mediaman_will_not_put_it_in_place() -> None:
    assert "mediaman won’t put it in place" in _run("stuck")


def test_a_copy_there_is_no_room_for_says_so_before_it_is_asked_for() -> None:
    out = _run("waitsForRoom")
    assert ["room" in card for card in out["cards"]] == [False, True]
    assert "no room for it yet" in out["facts"] and "titles may be removed" in out["facts"]


def test_a_failed_copy_search_says_mediaman_did_not_answer_or_the_servers_words() -> None:
    out = _run("searchFails")
    assert out["silent"][0] == "mediaman didn’t answer"
    assert out["told"][1] == "Not ready yet."
