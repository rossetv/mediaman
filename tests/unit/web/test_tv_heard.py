"""A TV that mediaman has not heard from for a while, as after mediaman hung, answers again with
whatever it asks for itself: its own ask is never refused because the TV is silent."""

# The fixtures of test_tv are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import pytest

from mediaman.domain.tv.players import HOLD_SECONDS
from tests.unit.web.test_tv import (  # noqa: F401
    _command,
    _play,
    amy,
    app,
    clock,
    home,
    lookups,
    person,
    plex,
    tv,
)
from tests.unit.web.test_tv_device_step import _adapting, _now, _step


def _choose_viewer(tv) -> None:
    me = tv.client.get("/api/tv/device/me", headers={"X-TV-Token": tv.token}).json()
    assert tv.post("viewer", {"user_id": me["people"][0]["id"]}).status_code == 200


def test_a_tv_silent_for_45_seconds_that_asks_to_go_on_goes_on_from_its_place(tv, home, amy, clock):
    _play(amy, home)
    lost = tv.poll("playing", 600)["play"]["play_id"]
    clock.now += 45
    answer = tv.post("ask", {"play_id": lost, "what": "again"})
    assert answer.status_code == 200, answer.text
    play = tv.poll()["play"]
    assert play["play_id"] != lost and (play["state"], play["start_s"]) == ("loading", 600)


@pytest.mark.parametrize("path", ["play", "tracks"])
def test_what_is_picked_on_a_tv_silent_for_45_seconds_plays(tv, home, amy, clock, path):
    _choose_viewer(tv)
    _play(amy, home)
    playing = tv.poll("playing", 600)["play"]["play_id"]
    clock.now += 45
    body = {"rating_key": "102"} if path == "play" else {"play_id": playing, "subtitle": "31"}
    answer = tv.post(path, body)
    assert answer.status_code == 200, answer.text


@pytest.mark.parametrize(("what", "to"), [("nohevc", "medium"), ("down", "low")])
def test_a_tv_silent_for_45_seconds_that_needs_another_stream_gets_it_at_its_place(
    tv, home, clock, what, to
):
    _choose_viewer(tv)
    play = _adapting(tv, step="medium", hevc=True)
    clock.now += 45
    answer = _step(tv, play, what, to)
    assert answer.status_code == 200, answer.text
    after = _now(tv)
    assert after.id != play.id and (after.choice.step, after.start_s) == (to, 70)


def test_a_play_dropped_while_the_tv_was_silent_stays_dropped_when_the_tv_asks_for_it(
    tv, home, amy, clock
):
    _play(amy, home)
    lost = tv.poll("playing", 600)["play"]["play_id"]
    clock.now += HOLD_SECONDS + 10
    answer = tv.post("ask", {"play_id": lost, "what": "again"})
    assert (answer.status_code, answer.json()["error"]) == (409, "not_playing")
    assert tv.poll()["play"] is None


def test_a_phone_that_asks_for_a_silent_tv_is_told_it_is_off(tv, home, amy, clock):
    _play(amy, home)
    playing = tv.poll("playing", 600)["play"]["play_id"]
    clock.now += 45
    for kind in ("pause", "again"):
        refused = _command(amy, home, kind, play_id=playing)
        assert (refused.status_code, refused.json()["error"]) == (409, "tv_off")
