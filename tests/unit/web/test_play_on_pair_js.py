"""Asking for the TVs and pairing one in the Play on sheet: play-on.js run under node against a fake DOM."""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "play_on_pair_harness.js"


_run = partial(run_harness, HARNESS)


def test_only_the_open_sheet_asks_for_the_tvs_as_a_phone_that_is_near() -> None:
    out = _run("asks")
    assert out["before"] and set(out["before"]) == {"/api/tvs"}
    assert out["open"] and set(out["open"]) == {"/api/tvs?near=1"}


def test_a_tv_last_seen_long_ago_keeps_its_day_and_month_on_one_line() -> None:
    out = _run("seenLongAgo")
    assert re.fullmatch(r"Last seen \d{1,2}\u00a0[A-Za-z]{3}", out["said"][0]), out["said"]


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


def test_a_refusal_of_a_title_whose_swap_is_done_offers_another_copy_not_the_old_one() -> None:
    out = _run("swapAgain")
    assert out["said"]["buttons"] == ["Get another copy"] and out["posts"] == 0


def test_no_swap_is_offered_before_the_server_has_said_the_title_can_be_swapped() -> None:
    out = _run("swapBeforeAnswer")
    assert out["waiting"]["buttons"] == []
    assert "Get another copy" not in out["waiting"]["text"]
    assert "This can’t be swapped" in out["answered"]["text"]
    assert out["answered"]["buttons"] == []


def test_a_way_with_no_player_asks_for_its_stream_while_the_titles_page_is_read() -> None:
    out = _run("alone")
    assert out["comes"] == {"asked": ["/api/cast/stream"], "stopped": 0}
    assert out["never"] == {"asked": ["/api/cast/stream"], "stopped": 1}


def test_a_tv_refused_a_file_that_cannot_play_offers_the_swap_and_one_press_starts_it() -> None:
    out = _run("swap")
    assert out["offered"]["buttons"] == ["Get another copy"]
    assert "Dolby Vision picture can’t play on" in out["offered"]["text"]
    # One request, no question first; the steps are said where the refusal was.
    assert out["posts"] == ["/api/watch/another-copy/9001"]
    assert "Getting another copy" in out["pressed"]["text"] and out["pressed"]["buttons"] == []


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


def test_a_tv_refusing_the_tracks_chosen_says_audio_or_subtitles() -> None:
    assert "audio or subtitles" in _run("tracksRefused")["text"]


def test_this_device_chosen_while_a_tv_starts_stops_the_tv_and_plays_here() -> None:
    out = _run("hereWhileStarting")
    # The player opens only once the TV's start is stopped: leaving first would drop the stop.
    assert out["before"] is None
    assert out["stopped"] == [{"kind": "stop", "play_id": "x1"}]
    assert out["went"] == "/watch/play/9001?resume=1"


def test_this_device_chosen_while_a_tv_does_not_answer_its_start_waits_seconds_not_minutes() -> (
    None
):
    out = _run("hereWhileStartingSlow")
    assert out["said"] == ["Stopping the TV…"]
    assert out["before"] == {"went": None, "stopped": []}
    assert out["capped"] and max(out["capped"]) <= 5000
    # What the TV may begin without this page is stopped before the player opens.
    assert out["asked"] == {"went": None, "stopped": [{"kind": "stop"}]}
    assert out["went"] == "/watch/play/9001?resume=1"


def test_a_tv_on_another_network_is_paired_only_by_a_press_with_both_digits() -> None:
    out = _run("number")
    assert "another network" in out["text"] and out["focus"] == "match"
    assert out["one"] == "true"
    assert out["two"] == {"disabled": "false", "value": "47"}
    assert out["unsent"] == []
    assert out["sent"] == [["/api/tvs/pair", {"code": "482916", "match": "47"}]]
    assert out["named"] is True


def test_a_number_step_that_ends_unpaired_asks_for_a_code_again_and_says_why() -> None:
    out = _run("ended")
    for case, words in (("wrong_match", "wasn’t the number"), ("wrong_code", "ran out")):
        assert out[case]["boxes"] == 6 and out[case]["red"] is True
        assert words in out[case]["said"]
    assert "ran out" in out["time"]["said"] and out["time"]["boxes"] == 6
    assert out["time"]["sent"] == []


def test_leaving_the_number_step_stops_the_code() -> None:
    out = _run("left")
    stop = [["/api/tvs/pair/stop", {"code": "482916"}]]
    assert [out[way]["sent"] for way in ("match-stop", "back", "close")] == [stop] * 3
    assert out["match-stop"]["boxes"] == 6 and out["match-stop"]["red"] is False
    assert "Nothing was paired" in out["match-stop"]["said"]
