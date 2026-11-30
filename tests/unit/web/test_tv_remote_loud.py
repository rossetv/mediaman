"""Reduce loud sounds in a TV remote's Audio & subtitles sheet (static/js/tv-remote.js)."""

from __future__ import annotations

from tests.unit.web.test_tv_remote_js import _run


def test_a_press_keeps_the_sheet_open_on_a_busy_switch_until_the_tv_plays_again() -> None:
    out = _run("tracksLoudSheet")
    assert out["saving"] == {"open": True, "checked": "true", "busy": "true"}
    assert out["starting"] == {"open": True, "checked": "true", "busy": "true"}
    # The new play loads before it can be steered: the sheet waits on it.
    assert out["loading"] == {"open": True, "checked": "true", "busy": "true"}
    assert out["started"] == {"open": True, "checked": "true", "busy": None}
    assert out["said"] == []


def test_a_tv_slow_to_start_again_keeps_the_switch_busy_without_an_error_until_it_plays() -> None:
    out = _run("tracksLoudSheet")
    assert out["slow"] == {"open": True, "checked": "false", "busy": "true", "said": []}
    assert out["slowStarted"] == {"open": True, "checked": "false", "busy": None, "said": []}


def test_a_tv_that_does_not_play_again_after_a_change_is_said_to_have_failed() -> None:
    out = _run("tracksLoudSheet")
    assert out["waiting"] == {"open": True, "checked": "true", "busy": "true"}
    assert out["late"]["busy"] is None
    assert out["late"]["said"] == ["! Couldn’t restart on the TV. Try again."]  # an error


def test_over_another_persons_play_the_switch_shows_their_setting_and_names_them() -> None:
    out = _run("tracksLoudTheirs")["shown"]
    assert (out["checked"], out["busy"]) == ("false", None)
    assert "natalya’s setting" in out["label"]


def test_a_press_over_another_persons_play_changes_theirs_through_the_tv_until_it_plays_again() -> (
    None
):
    out = _run("tracksLoudTheirs")
    assert out["sent"] == [{"kind": "loud", "reduce_loud": True, "play_id": "p1"}]
    assert out["ownSaved"] == 0
    assert (out["pressed"]["checked"], out["pressed"]["busy"]) == ("true", "true")
    assert (out["started"]["checked"], out["started"]["busy"]) == ("true", None)
    assert out["toasts"] == []


def test_a_change_refused_over_another_persons_play_goes_back_with_one_message() -> None:
    out = _run("tracksLoudTheirs")["unreachable"]
    assert (out["checked"], out["busy"]) == ("false", None)
    assert out["toasts"] == ["! Couldn’t change Reduce loud sounds. Try again."]


def test_a_change_refused_as_the_tv_moved_on_says_so() -> None:
    out = _run("tracksLoudTheirs")["stale"]
    assert (out["checked"], out["busy"]) == ("false", None)
    assert out["toasts"] == ["! Something else plays on the TV now."]


def test_a_change_the_tv_already_plays_with_waits_for_no_restart() -> None:
    out = _run("tracksLoudTheirs")["already"]
    assert (out["checked"], out["busy"], out["toasts"]) == ("true", None, [])


def test_a_failed_ask_for_the_setting_is_asked_again_so_the_switch_is_there() -> None:
    out = _run("tracksLoudAskedAgain")
    assert out["asked"] == 2
    assert out["shown"] == "true"


def test_asks_for_the_setting_that_keep_failing_stop_after_a_few() -> None:
    assert 2 <= _run("tracksLoudAskedAgain")["givenUpAfter"] <= 4


def test_on_a_server_that_cannot_level_the_remote_switch_is_off_says_why_and_sends_nothing() -> (
    None
):
    out = _run("tracksLoudSheet", "unavailable")["unavailable"]
    assert (out["checked"], out["disabled"], out["busy"]) == ("false", "true", None)
    assert out["sub"] == "Not available on this server"
    assert out["saved"] == 0
