"""A TV killed or restarted just after a change of quality still resumes: it names the play
before the change, which mediaman has already replaced."""

# The fixtures of test_tv and test_tv_device_app are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import pytest

from mediaman.web.routes import tv as tv_routes
from tests.unit.web.test_tv import (  # noqa: F401
    _restart,
    _resume,
    _still_showing,
    clock,
    lookups,
    person,
    plex,
)
from tests.unit.web.test_tv_device_app import amy, app, bob, home, tv  # noqa: F401


def _changed_quality(tv):
    """A film playing at its original quality, then changed to low: the play before, its ticket
    and the play after, which the TV has not polled yet."""
    tv.post("play", {"rating_key": "101"})
    polled = tv.poll("playing", 70)
    old = polled["play"]["play_id"]
    assert tv.post("tracks", {"play_id": old, "quality": "low"}).status_code == 200
    return old, polled["resume"], tv_routes.get_players().current(tv_routes.hash_token(tv.token))


def test_a_tv_still_showing_the_play_before_a_quality_change_resumes_at_the_new_quality(
    tv, home, plex, monkeypatch, clock
):
    old, _, new = _changed_quality(tv)
    _restart(monkeypatch, plex, clock)
    play = _still_showing(tv, old, position_s=75)["play"]
    assert (play["state"], play["quality"]) == ("loading", "low")
    assert play["play_id"] != new.id


def test_the_ticket_of_the_play_before_a_quality_change_resumes_at_the_new_quality(
    tv, home, plex, monkeypatch, clock
):
    _, ticket, _ = _changed_quality(tv)
    _restart(monkeypatch, plex, clock)
    assert tv.poll()["play"] is None
    assert _resume(tv, ticket, position_s=75).status_code == 200
    play = tv.poll()["play"]
    assert (play["state"], play["quality"]) == ("loading", "low")


def test_the_ticket_of_the_play_before_a_change_still_starting_is_not_refused_without_a_restart(
    tv, home
):
    _, ticket, _ = _changed_quality(tv)
    assert _resume(tv, ticket, position_s=75).status_code == 200


@pytest.mark.parametrize("how", ["report", "ticket"])
def test_once_the_new_play_is_playing_the_play_before_it_is_not_resumed(
    tv, home, plex, monkeypatch, clock, how
):
    old, ticket, _ = _changed_quality(tv)
    tv.poll("playing", 80)
    _restart(monkeypatch, plex, clock)
    if how == "report":
        assert _still_showing(tv, old, position_s=85)["play"] is None
    else:
        assert tv.poll()["play"] is None
        assert _resume(tv, ticket, position_s=85).status_code == 409
        assert tv.poll()["play"] is None
