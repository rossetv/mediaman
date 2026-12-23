"""The Downloads panel and the header's chip run under node over the one reader that feeds both:
what they list and say, and what Cancel does."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "downloads_list_harness.js"


@cache
def _run(scenario: str):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_row_says_one_time_and_fills_its_poster_as_far_as_the_title_is() -> None:
    first, show, queued, better = _run("rows")["rows"]
    assert first == {
        "name": "Film 1", "when": "12 min left", "sub": "Film · 40% · for mia", "error": "",
        "fill": "40", "cancel": True,
    }  # fmt: skip
    assert (show["when"], show["sub"]) == ("<1 min left", "Season 1 · 7%")
    assert (queued["when"], queued["sub"]) == ("Getting it", "Film")
    assert (better["when"], better["sub"], better["cancel"]) == (
        "Nearly there",
        "Better copy",
        False,
    )


def test_the_chip_counts_and_times_the_rows_of_the_panel() -> None:
    chip = _run("rows")["chip"]
    assert (chip["word"], chip["ring"], chip["going"]) == ("4 · <1 min", "37", True)
    assert chip["label"] == "Downloads, 4 arriving, the next one in <1 min"


def test_an_open_panel_shows_a_new_download_with_the_chip_and_asks_nothing_itself() -> None:
    out = _run("oneRead")
    assert (out["empty"], out["chip"]["word"], out["chip"]["going"]) == (["none"], "", False)
    assert out["after"] == {"keys": ["movie-1"], "word": "12 min"}
    assert out["reads"] == 1


def test_no_row_changes_places_while_the_panel_is_open() -> None:
    out = _run("places")
    assert out["keys"] == ["movie-2", "movie-3", "movie-4"] and out["same"]
    # One that went and comes back, as by Undo, takes the place it had.
    assert (out["less"], out["back"]) == (["movie-3", "movie-4"], out["keys"])
    # Opened again, it has the order the server gives.
    assert out["again"] == ["movie-4", "movie-3", "movie-2"]


def test_cancel_goes_out_at_the_press_and_undo_asks_for_just_what_it_stopped() -> None:
    out = _run("cancel")
    assert out["atOnce"] == {"keys": ["movie-1"], "chip": "12 min"}
    body = {"seasons": [1], "episodes": [[1, 1], [1, 2], [1, 3], [1, 4]]}
    assert out["posted"] == [["/api/downloads/tv-9/stop", body]]
    # Nor does an answer from before it bring the row back.
    assert out["stale"] == ["movie-1"]
    assert out["said"] == ["Small Hours: 2 arrived, the rest is cancelled"]
    again = {"wanted": True, "season": 1, "episodes": [3, 4]}
    assert out["again"] == [["/api/watch/manage/tmdb-tv-9/wanted", again]]
    assert out["back"] == ["movie-1", "tv-9"]


def test_a_cancel_says_what_became_of_it_and_offers_undo_only_where_it_stopped_something() -> None:
    out = _run("cancelSaid")
    assert out["film"] == {
        "said": "Film 1 is cancelled",
        "again": [["/api/watch/manage/tmdb-movie-1/wanted", {"wanted": True}]],
    }
    assert out["here"] == {"said": "Film 1 is already here", "again": []}
    # Pressed twice, the second has stopped nothing more.
    assert out["twice"] == {"said": "Film 1 is cancelled", "again": []}
    assert out["copy"] == {"said": "Film 1 is cancelled", "again": []}
    assert out["viewer"]["again"] == [
        [
            "/api/search/download",
            {"media_type": "tv", "tmdb_id": 9, "title": "Small Hours", "search_seasons": [1]},
        ]
    ]


def test_a_refused_cancel_brings_the_row_back_with_the_reason() -> None:
    out = _run("refused")
    assert (out["row"]["error"], out["errors"]) == ("Try again.", [])
    # With the panel shut it is said over the page.
    assert out["shut"] == ["Try again."]


def test_what_stops_downloads_stands_over_the_list_and_marks_the_chip() -> None:
    out = _run("outage")
    assert out["client"]["said"].startswith("Nothing is moving")
    assert (out["client"]["row"], out["client"]["chip"]["stopped"]) == ("On hold", True)
    # mediaman answers and NZBGet is out: "Try again" asks it anew.
    assert out["asked"] == 1
    # Not set up yet is nothing out of order, and "find something" would jar under it.
    assert out["unset"]["said"].startswith("Nothing new can be found")
    assert (out["unset"]["keys"], out["unset"]["stopped"]) == (["outage"], False)


def test_one_failed_read_is_no_news_and_while_mediaman_is_lost_the_rows_stay_as_they_were() -> None:
    out = _run("outage")
    assert out["once"] == ""
    # An error is an answer: mediaman is there.
    assert out["broken"]["said"].startswith("Downloads aren’t available right now")
    assert out["lost"]["said"].startswith("Can’t reach mediaman")
    for one in (out["broken"], out["lost"]):
        assert (one["keys"], one["word"]) == (["outage", "movie-1"], "")
    assert out["back"] == {"said": "", "keys": ["movie-1"]}


def test_the_keyboard_goes_from_a_cancelled_row_to_the_panel_and_reaches_undo() -> None:
    out = _run("keyboard")
    assert (out["gone"], out["undo"], out["round"]) == ("dlp__title", True, "dlp__x")
    assert out["shut"] == {"open": False, "chip": True}


def test_before_the_first_answer_it_is_loading_unless_mediaman_is_lost() -> None:
    assert _run("loading") == {"before": ["skel0", "skel1"], "lost": ["outage"]}
