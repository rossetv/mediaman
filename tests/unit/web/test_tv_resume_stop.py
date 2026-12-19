"""A Stop pressed on a play mediaman lost in a restart, or on a start still under way, stays
pressed: the TV never goes on with what was stopped, whichever page sent the Stop."""

# The fixtures of test_tv are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import pytest

from mediaman.domain.library.metadata.plex_watch import PlexWatch
from mediaman.web.routes import tv as tv_routes
from tests.unit.web.test_tv import (  # noqa: F401
    _command,
    _lost_with_ticket,
    _play,
    _restart,
    _resume,
    _still_showing,
    _tv_of,
    amy,
    app,
    clock,
    home,
    lookups,
    person,
    plex,
    tv,
)


def _picked_up(tv, lost, ticket, how) -> bool:
    """Whether the TV goes on with the lost play, by its ticket or as the server sees it shown."""
    if how == "ticket":
        return _resume(tv, ticket, position_s=905).status_code == 200 and bool(tv.poll()["play"])
    return _still_showing(tv, lost, position_s=905)["play"] is not None


@pytest.mark.parametrize("how", ["ticket", "server"])
def test_a_tv_goes_on_with_its_film_after_a_restart_when_nobody_pressed_stop(
    tv, home, amy, monkeypatch, plex, clock, how
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    assert _picked_up(tv, lost, ticket, how)


@pytest.mark.parametrize("how", ["ticket", "server"])
def test_a_stop_pressed_before_the_tv_picks_up_its_film_after_a_restart_keeps_it_stopped(
    tv, home, amy, monkeypatch, plex, clock, how
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    # The phone's page may be gone by the time the TV asks: the server alone remembers the Stop.
    assert _command(amy, home, "stop", play_id=lost).json()["error"] == "not_playing"
    assert not _picked_up(tv, lost, ticket, how)


def test_a_stop_refused_for_another_play_leaves_the_tvs_film_to_go_on_after_a_restart(
    tv, home, amy, monkeypatch, plex, clock
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    _command(amy, home, "stop", play_id="someone-elses")
    assert _picked_up(tv, lost, ticket, "ticket")


def test_a_stop_of_the_lost_play_stops_the_tv_that_has_just_picked_it_up(
    tv, home, amy, monkeypatch, plex, clock
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket, position_s=905).status_code == 200
    assert _command(amy, home, "stop", play_id=lost).status_code == 200
    assert tv.poll()["play"] is None


@pytest.mark.parametrize("how", ["ticket", "server"])
def test_a_stop_of_the_lost_play_while_its_pick_up_asks_plex_calls_the_pick_up_off(
    tv, home, amy, monkeypatch, plex, clock, how
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    working, stops = PlexWatch._metadata, []

    def item(self, key, query=""):
        if not stops:
            stops.append(_command(amy, home, "stop", play_id=lost).status_code)
        return working(self, key, query)

    monkeypatch.setattr(PlexWatch, "_metadata", item)
    assert not _picked_up(tv, lost, ticket, how)
    assert stops
    assert tv.poll()["play"] is None
    assert not _picked_up(tv, lost, ticket, "ticket")


def test_a_stop_that_lands_before_a_slow_start_registers_calls_the_start_off(
    tv, home, amy, monkeypatch, plex
):
    tv.poll()
    working, stops = PlexWatch._metadata, []

    def item(self, key, query=""):
        # The phone gave up waiting and left: its Stop names no play, none being known yet.
        if not stops:
            stops.append(_command(amy, home, "stop").status_code)
        return working(self, key, query)

    monkeypatch.setattr(PlexWatch, "_metadata", item)
    assert _play(amy, home).status_code == 409
    assert stops
    assert tv.poll()["play"] is None
    monkeypatch.setattr(PlexWatch, "_metadata", working)
    assert _play(amy, home).status_code == 200
    assert tv.poll()["play"]["rating_key"] == "101"


def _gone_on_with(tv, play_id, ticket, how) -> dict | None:
    """What the TV plays once it goes on after a restart from 703s in, by its ticket or as the
    server sees *play_id* shown."""
    tv.poll()
    if how == "ticket":
        _resume(tv, ticket, position_s=703)
    else:
        _still_showing(tv, play_id, position_s=703)
    return tv.poll()["play"]


@pytest.mark.parametrize("how", ["ticket", "server"])
def test_a_stale_stop_during_a_quality_change_leaves_the_new_play_to_go_on_after_a_restart(
    tv, home, amy, monkeypatch, plex, clock, how
):
    _play(amy, home)
    old = tv.poll("playing", 300)["play"]["play_id"]
    real, stops = tv_routes._start_cast, []

    def cast(*args, **kwargs):
        # The old screen's Stop, of the play the change is taking the place of.
        stops.append(_command(amy, home, "stop", play_id=old).json().get("error"))
        return real(*args, **kwargs)

    monkeypatch.setattr(tv_routes, "_start_cast", cast)
    assert _command(amy, home, "quality", quality="low").status_code == 200
    monkeypatch.setattr(tv_routes, "_start_cast", real)
    assert stops == ["stale"]
    new = tv.poll()["play"]["play_id"]
    ticket = tv.poll("playing", 700)["resume"]
    _restart(monkeypatch, plex, clock)
    play = _gone_on_with(tv, new, ticket, how)
    assert play is not None
    assert (play["by"], play["start_s"], play["rating_key"]) == ("amy", 703, "101")
    assert _tv_of(amy, home)["play"]["quality"] == "low"


@pytest.mark.parametrize("how", ["ticket", "server"])
def test_a_stop_of_what_plays_leaves_nothing_to_go_on_with_after_a_restart(
    tv, home, amy, monkeypatch, plex, clock, how
):
    _play(amy, home)
    playing = tv.poll("playing", 300)["play"]["play_id"]
    ticket = tv.poll("playing", 300)["resume"]
    assert _command(amy, home, "stop", play_id=playing).status_code == 200
    _restart(monkeypatch, plex, clock)
    assert _gone_on_with(tv, playing, ticket, how) is None
