"""A title's Manage dialog under node: what it shows and what it asks the server."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "manage_harness.js"


def _run(scenario: str):
    result = run_node(HARNESS, scenario, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_button_is_there_only_with_the_dialog_s_frame_and_for_a_title() -> None:
    out = _run("buttons")
    assert out == {
        "noFrame": None,
        "notATitle": None,
        "library": "Manage downloads",
        "catalog": True,
    }


def test_the_dialog_shows_the_seasons_files_and_blocked_releases_it_reads() -> None:
    out = _run("draws")
    shown = out["shown"]
    assert out["gets"] == ["/api/watch/manage/show-500"] and out["opened"] == 1
    assert shown["name"] == "Harbour Lights"
    assert shown["heads"] == ["Quality", "What to download", "Blocked releases", "Files"]
    one, two = shown["seasons"]
    assert (one["sub"], one["on"], one["episodes"]) == (
        "1 of 2 downloaded",
        "true",
        {"hidden": True, "states": []},
    )
    # A season deleted to free space has no switch, only the way to want it again.
    assert (two["sub"], two["on"], two["buttons"]) == (
        "Deleted to free space",
        None,
        ["Download again"],
    )
    assert shown["blocked"] == ["Harbour.Lights.S01.720p-x", "Harbour.Lights.S01.1080p-y"]
    assert "Unblock all" in shown["buttons"] and shown["search"] is True


def test_an_episode_s_switch_sends_that_episode_and_the_list_stays_open_with_its_focus() -> None:
    out = _run("episode")
    assert out["posts"] == [
        ["/api/watch/manage/show-500/wanted", {"wanted": False, "season": 1, "episodes": [2]}]
    ]
    one = out["shown"]["seasons"][0]
    assert one["episodes"] == {"hidden": False, "states": ["WEBDL-1080p", "Not downloading"]}
    assert out["shown"]["focus"] == "ep-1-2"


def test_a_refused_change_says_why_and_shows_what_was_there() -> None:
    out = _run("refused")
    assert out["toasts"] == [["Couldn’t save that.", "error"]]
    assert out["shown"]["seasons"][0]["on"] == "true"
    assert out["gets"] == 1
    # The switch can be pressed again.
    assert out["held"] is None


def test_a_change_refused_as_out_of_date_reads_the_title_again() -> None:
    out = _run("outOfDate")
    assert out["toasts"] == [["That season was deleted to free space.", "error"]]
    assert out["gets"] == 2
    assert out["shown"]["seasons"][0]["on"] == "false"


def test_the_episodes_of_a_season_are_made_only_when_it_is_opened() -> None:
    out = _run("longShow")
    assert (out["closed"], out["opened"], out["reopened"]) == (0, 1200, 1200)


def test_a_change_waits_for_the_one_before_it() -> None:
    assert _run("oneAtATime") == {"during": 1, "after": 2}


def test_unblock_sends_the_one_release_and_unblock_all_sends_none_named() -> None:
    assert _run("unblock") == [
        ["/api/watch/manage/show-500/unblock", {"ids": [8]}],
        ["/api/watch/manage/show-500/unblock", {"ids": None}],
    ]


def test_a_title_the_engine_lacks_says_so_and_a_starting_engine_offers_to_try_again() -> None:
    out = _run("missing")
    assert out["gone"]["notes"] == ["The download engine does not have this title."]
    assert out["gone"]["buttons"] == [] and out["gone"]["search"] is False
    assert out["starting"]["buttons"] == ["Try again"] and out["starting"]["focus"] == "retry"


def test_search_now_says_whether_a_search_started() -> None:
    out = _run("search")
    assert out["toasts"] == [
        ["Nothing is missing, so there is nothing to search for.", None],
        ["Searching now.", "success"],
    ]
