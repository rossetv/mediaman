"""A TV picked up after mediaman restarts goes on where it was: just after a seek, the TV's own or
a phone's, and when a track change was lost in the restart, which the TV is then told of."""

# The fixtures of test_tv and test_tv_device_app are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node
from tests.unit.web.test_tv import (  # noqa: F401
    Killed,
    _command,
    _restart,
    _resume,
    _still_showing,
    clock,
    kill_as_plex_decides,
    lookups,
    person,
    plex,
)
from tests.unit.web.test_tv_device_app import amy, app, bob, home, tv  # noqa: F401

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _playing_at(tv, clock, place: float) -> dict:
    tv.post("play", {"rating_key": "101"})
    answer = tv.poll("playing", place)
    clock.now += 1
    return answer


def test_a_restart_just_after_the_tv_seeks_far_ahead_goes_on_from_the_new_place(
    tv, home, plex, monkeypatch, clock
):
    lost = _playing_at(tv, clock, 100)["play"]["play_id"]
    tv.poll("playing", 2000)
    _restart(monkeypatch, plex, clock)
    assert _still_showing(tv, lost, position_s=2001)["play"]["start_s"] == 2001


def test_a_restart_before_the_tv_takes_a_phones_seek_goes_on_from_where_it_was_sent(
    tv, home, amy, plex, monkeypatch, clock
):
    lost = _playing_at(tv, clock, 100)["play"]["play_id"]
    assert _command(amy, home, "seek", position_s=2000).status_code == 200
    # The TV seeks as it is told, and mediaman is gone before it hears where the TV went.
    _restart(monkeypatch, plex, clock)
    assert _still_showing(tv, lost, position_s=2001)["play"]["start_s"] == 2001


def test_a_ticket_given_with_a_phones_seek_picks_up_from_where_the_tv_went(
    tv, home, amy, plex, monkeypatch, clock
):
    playing = _playing_at(tv, clock, 100)["play"]["play_id"]
    assert _command(amy, home, "seek", position_s=2000).status_code == 200
    # The answer that hands the TV the seek comes to a report from before it.
    answer = _still_showing(tv, playing, position_s=101)
    assert [c["kind"] for c in answer["commands"]] == ["seek"]
    ticket = answer["resume"]
    _restart(monkeypatch, plex, clock)
    assert tv.poll()["play"] is None
    assert _resume(tv, ticket, position_s=2002).status_code == 200
    assert tv.poll()["play"]["start_s"] == 2002


@pytest.mark.parametrize(("change", "unchanged"), [("subtitle", "subtitles"), ("audio", "audio")])
def test_a_track_change_lost_near_the_start_picks_up_where_it_was_and_says_so(
    tv, home, plex, monkeypatch, clock, change, unchanged
):
    old = _playing_at(tv, clock, 20)["play"]["play_id"]
    killing = kill_as_plex_decides(monkeypatch, plex, clock, tv)
    with pytest.raises(Killed):
        tv.post("tracks", {"play_id": old, change: "31" if change == "subtitle" else "22"})
    assert tv.poll()["play"] is None
    # The TV had not loaded the change, so it knows no place of it to send.
    assert _resume(tv, killing["answer"]["resume"]).status_code == 200
    play = tv.poll()["play"]
    assert (play["start_s"], play["unchanged"]) == (20, unchanged)


def test_a_server_resume_of_a_lost_track_change_says_so(tv, home, plex, monkeypatch, clock):
    old = _playing_at(tv, clock, 300)["play"]["play_id"]
    kill_as_plex_decides(monkeypatch, plex, clock, tv)
    with pytest.raises(Killed):
        tv.post("tracks", {"play_id": old, "audio": "22"})
    assert _still_showing(tv, old, position_s=305)["play"]["unchanged"] == "audio"


def test_a_resume_with_no_change_lost_says_nothing(tv, home, plex, monkeypatch, clock):
    lost = _playing_at(tv, clock, 300)["play"]["play_id"]
    _restart(monkeypatch, plex, clock)
    assert _still_showing(tv, lost, position_s=305)["play"]["unchanged"] is None


def test_the_tv_says_which_change_was_lost_once_the_film_plays() -> None:
    result = run_node(HARNESS, "lostChange", node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["before"] == "" and "Subtitles weren’t changed. Try again." in out["shown"]
    assert out["again"] == 1
