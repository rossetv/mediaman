"""The TV app's title and person screens (static/js/tv/title.js, person.js), run beside the real
tv.js under node against a fake server."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str, arg: str | None = None):
    args = ("app", scenario) + ((arg,) if arg is not None else ())
    result = run_node(HARNESS, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_film_resumes_by_ok_and_starts_over_from_nought_with_its_title_as_text() -> None:
    out = _run("titleFilm")
    assert out["name"] == "Glass <b>Orchard</b>" and out["markup"] == 0
    assert out["buttons"][0].startswith("Resume") and "42 min left" in out["buttons"][0]
    assert out["focused"].startswith("Resume")
    assert out["plays"] == [
        {"rating_key": "101", "position_s": None, "confirm": False},
        {"rating_key": "101", "position_s": 0, "confirm": False},
    ]


def test_a_busy_tv_asks_before_stopping_what_plays_and_plays_only_when_told() -> None:
    told = _run("titleBusy", "Play this")
    assert "Dune" in told["asked"] and "bob" in told["asked"]
    assert [p["confirm"] for p in told["plays"]] == [False, True]
    kept = _run("titleBusy", "Cancel")
    assert [p["confirm"] for p in kept["plays"]] == [False]
    assert kept["dialog"] is None


@pytest.mark.parametrize(
    ("how", "words"),
    [
        ("429:too_many_streams", "as many screens"),
        ("409:superseded", "same moment"),
        ("409:track_unavailable", "audio or subtitles"),
        ("502:unreachable", "Plex is not answering"),
    ],
)
def test_a_play_that_fails_says_why_and_is_never_tried_again_alone(how: str, words: str) -> None:
    out = _run("titlePlayFails", how)
    assert words in out["said"]
    assert out["plays"] == 1


def test_a_show_marks_next_up_switches_season_on_focus_rest_and_plays_episodes() -> None:
    out = _run("titleShow")
    assert out["buttons"][0] == "Play S1 E2"
    assert (out["tabs"], out["on"], out["next"]) == (
        ["Season 1", "Season 2"],
        "Season 1",
        "Episode 2",
    )
    # Passing over a season asks for nothing; resting on it does.
    assert out["early"] == 0
    assert out["later"] == {"asked": 1, "eps": ["Episode 1", "Episode 2"], "on": "Season 2"}
    # One in progress resumes; one not begun starts at its start.
    assert out["plays"] == [
        {"rating_key": "f1", "position_s": None, "confirm": False},
        {"rating_key": "f2", "position_s": 0, "confirm": False},
    ]


@pytest.mark.parametrize(
    ("status", "said", "after"),
    [
        ("200", "is asked for", ["Asked for"]),
        ("409", "asked for already", ["Already asked for"]),
        ("repeat", "asked for already", ["Already asked for"]),
        ("downloading", "downloading already", ["Already downloading"]),
        ("429", "Too many download requests", ["Request"]),
        ("502", "Not asked for: Radarr said no", ["Request"]),
        ("0", "not answering", ["Request"]),
    ],
)
def test_a_film_request_is_confirmed_sent_and_its_outcome_told(
    status: str, said: str, after: list[str]
) -> None:
    out = _run("titleRequest", status)
    assert out["before"] == ["Request"] and "Request Glass" in out["asked"]
    # A recommendation's own address is not the TV's: the TV asks by the TMDB id.
    assert out["bodies"] == [
        {"media_type": "movie", "tmdb_id": 77, "title": "Glass <b>Orchard</b>"}
    ]
    assert said in out["said"]
    assert out["after"] == after


def test_a_title_already_downloading_offers_no_request() -> None:
    assert _run("titleDownloading") == ["Downloading · 40%"]


def test_a_show_asks_only_for_the_seasons_left_ticked() -> None:
    out = _run("titleSeasons")
    assert out["chips"] == ["Season 3", "Season 4"]
    assert (out["ask"], out["one"]) == ("Ask for 2 seasons", "Ask for 1 season")
    assert out["bodies"] == [
        {"media_type": "tv", "tmdb_id": 55, "title": "Severed", "search_seasons": [4]}
    ]
    assert out["after"] == ["Play S1 E2", "Asked for"]


def test_a_leaving_film_is_kept_for_the_days_chosen_and_the_keep_can_be_undone() -> None:
    out = _run("titleKeep")
    assert out["note"] == "Leaving in 3 days"
    assert out["keep"] == [{"media_item_id": "m101", "days": 30}]
    assert "Undo keep" in out["kept"]["buttons"] and "Keep" not in out["kept"]["buttons"]
    assert out["kept"]["note"] == ""
    assert out["unkeep"] == [{"media_item_id": "m101"}]
    assert out["after"][-1] == "Keep"


def test_a_face_opens_the_person_whose_library_titles_come_first_and_open_as_held() -> None:
    out = _run("titleCast")
    # A credit with no person behind it is no face.
    assert out["faces"] == ["Ana Lund"]
    assert out["person"]["top"] == "person"
    assert out["person"]["heads"] == ["In your library", "Not in your library"]
    assert out["person"]["cards"] == ["Near", "Far"] and out["person"]["focused"].startswith("Near")
    assert out["top"] == "title"
    assert out["asked"] == ["app/title/movie-101", "app/person/7", "app/title/movie-8"]


def test_a_title_that_cannot_be_read_says_so_and_tries_again_on_ok() -> None:
    out = _run("titleFails")
    assert "not here any more" in out["said"] and out["focused"] == "Try again"
    assert out["after"]["asked"] == 2 and out["after"]["buttons"][1] == "Start over"
