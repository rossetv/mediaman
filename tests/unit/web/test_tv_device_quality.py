"""The quality of what plays, chosen on the TV itself as the person chosen on it."""

# The fixtures of test_tv and test_tv_device_app are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import pytest

from tests.unit.web.test_tv import (  # noqa: F401
    _play,
    _tv_of,
    clock,
    lookups,
    person,
    plex,
)
from tests.unit.web.test_tv_device_app import amy, app, bob, home, tv  # noqa: F401


def test_a_quality_picked_on_the_tv_restarts_the_picture_where_it_is_and_is_kept(
    tv, home, amy, plex
):
    tv.post("play", {"rating_key": "101"})
    play = tv.poll("playing", 70)["play"]
    assert (play["rating_key"], play["quality"]) == ("101", "original")

    resp = tv.post("tracks", {"play_id": play["play_id"], "quality": "low"})

    assert resp.status_code == 200, resp.text
    after = tv.poll()["play"]
    assert (after["start_s"], after["quality"]) == (70, "low")
    assert plex.decision()["maxVideoBitrate"] == "1500"
    # The next film started on the TV plays at it too, as one chosen from the phone would.
    tv.post("play", {"rating_key": "102", "confirm": True})
    assert _tv_of(amy, home)["play"]["quality"] == "low"


def test_a_quality_picked_on_the_tv_for_someone_elses_film_is_kept_for_the_one_who_picked(
    tv, home, amy, bob
):
    _play(bob, home)
    play_id = tv.poll("playing", 10)["play"]["play_id"]
    assert tv.post("tracks", {"play_id": play_id, "quality": "medium"}).status_code == 200
    assert tv.poll()["play"]["quality"] == "medium"
    _play(bob, home, rating_key="102")
    assert _tv_of(bob, home)["play"]["quality"] == "original"


@pytest.mark.parametrize(
    "body",
    [{"quality": "low", "audio": "22"}, {"quality": None}, {"quality": "huge"}, {}],
)
def test_a_quality_sent_with_tracks_none_or_unknown_is_refused(tv, home, body):
    tv.post("play", {"rating_key": "101"})
    play_id = tv.poll("playing", 10)["play"]["play_id"]
    assert tv.post("tracks", {"play_id": play_id, **body}).status_code == 422
