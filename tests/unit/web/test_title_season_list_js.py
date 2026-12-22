"""The season list of a title's page (static/js/title/seasons.js, episodes.js), under node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "title_season_list_harness.js"


def _run(scenario: str) -> dict:
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    # A day and its month are held together on screen.
    return json.loads(result.stdout.replace("\xa0", " "))


def test_sixty_seasons_fold_and_a_run_opens_to_a_tile_for_each():
    out = _run("fold")
    assert out["before"] == [
        "Seasons 1 to 12",
        "Seasons 13 to 22",
        "Season 23",
        "Seasons 24 to 28",
        "Seasons 29 to 59",
        "Season 60",
    ]
    assert out["tilesShut"] == 0
    assert out["tiles"] == list(range(1, 13))
    assert out["under"] == "Season 2"
    assert out["asked"] == ["/api/watch/title/show-1234/season/2"]
    assert out["focused"] == "3"
    assert out["split"][3:7] == ["Season 24", "Season 25", "Season 26", "Season 27"]


def test_a_new_state_changes_its_own_row_and_leaves_the_focus():
    out = _run("redraw")
    assert out == {
        "sameRows": True,
        "sameMarks": True,
        "focusKept": True,
        "said": "80% · 3 min left",
    }


def test_a_refused_press_says_why_in_its_row_and_two_seasons_answer_for_themselves():
    out = _run("ask")
    assert out["busy"] == ["true", "true"]
    assert out["sent"] == [[1], [15]]
    assert out["refused"] == ["That is a lot of asking for one day.", out["wasSaid"]]
    assert out["back"] == [None, None]
    assert out["offered"] == "Try again"
    assert out["again"]["sent"] == [1]
    assert out["again"]["said"] != out["refused"][0]
    assert out["final"] == ["It was removed by an admin.", None]


def test_only_a_whole_show_nobody_follows_yet_is_asked_for_without_season_numbers():
    out = _run("all")
    assert out["some"] == {"words": "Get the other 2", "sent": [1, 15]}
    assert out["none"] == {"words": "Get all 60", "sent": None}


def test_an_opened_season_lists_missing_episodes_in_their_place_and_no_switch_for_a_viewer():
    out = _run("episodes")
    assert [(e["n"], e["here"], e.get("said"), e.get("on")) for e in out["list"]] == [
        (1, True, None, None),
        (2, True, None, None),
        (3, False, "Not fetched", None),
        (4, True, None, None),
        (5, False, "Out 17 Oct", None),
    ]
    assert out["asked"] == ["/api/watch/title/show-1234/season/3"]
    assert out["more"] == [["7001", 1, None], ["7001", 1, "file of 3/1"]]
    assert out["shut"] is None


def test_a_long_season_comes_25_at_a_time_from_the_part_that_plays_next():
    out = _run("parts")
    assert out["first"] == [51, 75, 25]
    assert out["pills"] == ["1 to 25", "26 to 50", "51 to 75", "76 to 100"]
    assert out["then"] == 76


def test_a_switch_off_is_sent_late_outlives_an_older_answer_and_comes_back_by_undo_or_refusal():
    out = _run("switchOff")
    assert out["start"] == ["true", "true"]
    assert out["pressed"] == {
        "on": ["false", "true"],
        "said": "Not fetched",
        "later": {
            "method": "POST",
            "url": "/api/watch/manage/show-1234/wanted",
            "body": {"wanted": False, "season": 3, "episodes": [2]},
        },
        "posted": 0,
    }
    assert out["stale"] == ["false", "true"]
    assert out["undone"] == ["true", "true"]
    assert out["refused"] == {"on": ["true", "true"], "said": "The download program is busy."}


def test_on_again_is_sent_only_after_the_off_that_was_waiting():
    out = _run("switchBack")
    assert out["before"] == {"flushed": 1, "posted": 0}
    assert out["after"] == [{"wanted": True, "season": 3}]
    assert out["on"] == "true"


def test_an_admin_looks_now_keeps_and_deletes_a_season_and_a_kept_one_offers_no_delete():
    out = _run("tools")
    assert out["offered"] == ["Look now", "Keep", "Delete"]
    assert out["looking"] == "Looking…"
    assert out["sent"] == ["/api/watch/manage/show-1234/search", {"season": 3}]
    assert out["said"] == "Nothing is missing."
    assert out["keep"] == [["4403", "Harbour Lights", None, 3]]
    assert out["remove"] == [["1234", "Harbour Lights", [{"id": "4403", "number": 3}]]]
    assert out["kept"] == ["Look now", "Kept"]


def test_find_takes_a_number_or_a_name_and_drops_an_answer_to_what_is_no_longer_typed():
    out = _run("find")
    assert out["number"] == {
        "hits": ["Season 20", "Season 1, episode 20"],
        "under": ["20 episodes", "Episode 20"],
        "list": True,
    }
    assert out["waiting"] == ""
    assert out["urls"] == [
        "/api/watch/title/show-1234/find?q=tide",
        "/api/watch/title/show-1234/find?q=lamp",
    ]
    assert out["late"] == []
    assert "lamp" in out["nothing"]
    assert out["after"] == {"hits": [], "list": False}


def test_a_found_episode_opens_its_run_and_season_and_takes_the_focus():
    out = _run("jump")
    assert out == {
        "value": "",
        "url": "/api/watch/title/show-1234/season/5",
        "focused": "/watch/play/7020",
        "scrolled": "h20",
    }


def test_another_title_starts_shut_and_hears_nothing_of_the_last_ones_presses():
    out = _run("another")
    assert out["open"] == "false"
    assert out["said"] == ["Evicted yesterday to make room for Saltmarsh", "8 episodes"]
