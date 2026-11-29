"""A TV picked up after mediaman restarts goes on where it was: just after a seek, the TV's own or
a phone's, and when a track change was lost in the restart, which the TV is then told of."""

# The fixtures of test_tv and test_tv_device_app are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mediaman.web.routes import tv as tv_routes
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


def _lost_change_shown(kind: str) -> dict:
    result = run_node(HARNESS, "lostChange", kind, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_tv_says_which_change_was_lost_once_the_film_plays() -> None:
    out = _lost_change_shown("subtitles")
    assert out["before"] == "" and "Subtitles weren’t changed. Try again." in out["shown"]
    assert out["again"] == 1


def test_each_lost_change_is_said_in_its_own_words_and_picture() -> None:
    shown = {kind: _lost_change_shown(kind)["shown"] for kind in ("subtitles", "audio", "quality")}
    both = _lost_change_shown("subtitles_audio")["shown"]
    assert "Subtitles and audio weren’t changed." in both
    assert (
        "Audio wasn’t changed." in shown["audio"] and "Quality wasn’t changed." in shown["quality"]
    )
    pictures = {kind: said.split("</svg>")[0] for kind, said in shown.items()}
    assert len(set(pictures.values())) == 3


def test_a_lost_change_is_said_until_the_resumed_play_plays_and_then_no_more(
    tv, home, plex, monkeypatch, clock
):
    old = _playing_at(tv, clock, 300)["play"]["play_id"]
    kill_as_plex_decides(monkeypatch, plex, clock, tv)
    with pytest.raises(Killed):
        tv.post("tracks", {"play_id": old, "audio": "22"})
    resumed = _still_showing(tv, old, state="paused", position_s=305)["play"]["play_id"]
    # Paused, it has not been seen yet: it is said when the film plays.
    assert (
        _still_showing(tv, resumed, state="paused", position_s=305)["play"]["unchanged"] == "audio"
    )
    _still_showing(tv, resumed, position_s=306)
    # A page loaded again later says it no more.
    assert tv.poll()["play"]["unchanged"] is None


def test_a_lost_change_of_subtitles_and_audio_says_both(tv, home, amy, plex, monkeypatch, clock):
    old = _playing_at(tv, clock, 300)["play"]["play_id"]
    kill_as_plex_decides(monkeypatch, plex, clock, tv)
    with pytest.raises(Killed):
        _command(amy, home, "subtitles", play_id=old, subtitle="31", audio="22")
    assert _still_showing(tv, old, position_s=305)["play"]["unchanged"] == "subtitles_audio"


@pytest.mark.parametrize(("at", "to"), [(100, 2000), (2000, 100)])
def test_a_track_change_just_after_a_phones_seek_starts_where_it_was_sent(
    tv, home, amy, clock, at, to
):
    playing = _playing_at(tv, clock, at)["play"]["play_id"]
    assert _command(amy, home, "seek", position_s=to).status_code == 200
    # The TV has not taken the seek when the change comes.
    assert tv.post("tracks", {"play_id": playing, "audio": "22"}).status_code == 200
    assert tv.poll()["play"]["start_s"] == to


def test_a_track_change_plex_refuses_just_after_a_seek_plays_on_where_it_was_sent(
    tv, home, amy, plex, clock
):
    playing = _playing_at(tv, clock, 100)["play"]["play_id"]
    assert _command(amy, home, "seek", position_s=2000).status_code == 200
    plex.knows_tracks = False
    resp = tv.post("tracks", {"play_id": playing, "audio": "22"})
    assert resp.json()["kept"] is True
    assert tv.poll()["play"]["start_s"] == 2000


def test_a_restart_before_the_tv_takes_a_seek_back_does_not_go_on_from_the_older_place(
    tv, home, amy, plex, monkeypatch, clock
):
    lost = _playing_at(tv, clock, 2000)["play"]["play_id"]
    assert _command(amy, home, "seek", position_s=100).status_code == 200
    _restart(monkeypatch, plex, clock)
    start = _still_showing(tv, lost, position_s=2001)["play"]["start_s"]
    assert start <= 100 + tv_routes._RESUME_AHEAD_S


def test_a_track_change_while_the_tv_loads_at_a_seeks_place_starts_there(tv, home, amy, clock):
    playing = _playing_at(tv, clock, 100)["play"]["play_id"]
    assert _command(amy, home, "seek", position_s=2000).status_code == 200
    # The TV has taken the seek and loads there: it knows no place yet.
    tv.poll("loading", 0)
    assert tv.post("tracks", {"play_id": playing, "audio": "22"}).status_code == 200
    assert tv.poll()["play"]["start_s"] == 2000
