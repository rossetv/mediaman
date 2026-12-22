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


def test_a_stuck_copy_names_the_engine_where_the_server_says_it_fetches_copies() -> None:
    out = _run("stuck")
    assert "Radarr" in out["plain"]
    assert "mediaman" in out["engine"] and "Radarr" not in out["engine"]


def test_a_failed_copy_search_names_who_did_not_answer_or_says_the_servers_words() -> None:
    out = _run("searchFails")
    assert "Radarr" in out["plain"][0]
    assert "mediaman" in out["engine"][0] and "Radarr" not in " ".join(out["engine"])
    assert out["told"][1] == "Not ready yet."
