"""Asking for the TVs and pairing one in the Play on sheet: play-on.js run under node against a fake DOM."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "play_on_pair_harness.js"


def _run(scenario: str) -> dict:
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_only_the_open_sheet_asks_for_the_tvs_as_a_phone_that_is_near() -> None:
    out = _run("asks")
    assert out["before"] and set(out["before"]) == {"/api/tvs"}
    assert out["open"] and set(out["open"]) == {"/api/tvs?near=1"}


def test_a_tv_just_paired_gives_the_focus_to_its_name_not_to_play() -> None:
    assert _run("focus")["focus"] == "name"


def test_the_suggested_name_is_selected_so_typing_replaces_it() -> None:
    out = _run("focus")
    assert out["selected"] is True
    assert out["value"] == "Living room"


def test_enter_that_ends_a_composed_word_does_not_play() -> None:
    assert _run("composing") == {"sent": [], "prevented": False}


def test_enter_in_the_name_field_names_the_tv_and_plays_on_it() -> None:
    out = _run("enter")
    assert out["prevented"] is True
    assert out["sent"] == [
        ["PATCH", "/api/tvs/7", {"name": "Den"}],
        ["POST", "/api/tvs/7/play", {"rating_key": "9001", "position_s": 0}],
    ]


def test_a_way_with_no_player_asks_for_its_stream_while_the_titles_page_is_read() -> None:
    out = _run("alone")
    assert out["comes"] == {"asked": ["/api/cast/stream"], "stopped": 0}
    assert out["never"] == {"asked": ["/api/cast/stream"], "stopped": 1}


def test_a_chromecast_started_with_no_player_takes_text_subtitles_as_tracks_and_airplay_not() -> (
    None
):
    out = _run("aloneTracks")
    assert out["cast"] == {
        "asked": [True],
        "windowed": ["35"],
        "vtt": "/api/cast/t/subtitles/35.vtt",
    }
    assert out["airplay"]["asked"] == [None]
