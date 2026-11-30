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


def test_on_a_server_that_cannot_level_the_remote_switch_is_off_says_why_and_sends_nothing() -> (
    None
):
    out = _run("tracksLoudSheet", "unavailable")["unavailable"]
    assert (out["checked"], out["disabled"], out["busy"]) == ("false", "true", None)
    assert out["sub"] == "Not available on this server"
    assert out["saved"] == 0
