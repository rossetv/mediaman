"""A TV whose film is being picked up after a restart, while Plex is slow or down, is told to ask
again rather than refused, and never left holding a ticket for a start that came to nothing."""

# The fixtures of test_tv are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import pytest

from mediaman.services.media_meta.plex_stream import StreamManager
from mediaman.services.media_meta.plex_watch import PlexUnavailable, PlexWatch
from mediaman.web.routes import tv as tv_routes
from tests.unit.web.test_tv import (  # noqa: F401
    _lost_with_ticket,
    _play,
    _restart,
    _resume,
    _still_showing,
    amy,
    app,
    clock,
    home,
    lookups,
    person,
    plex,
    tv,
)


def _starting(tv, lost, ticket, how):
    """Start the lost play again, by the TV's ticket or by the server as the TV still shows it:
    the answer."""
    if how == "ticket":
        return _resume(tv, ticket, position_s=905).status_code
    return _still_showing(tv, lost, position_s=905)["play"]


@pytest.mark.parametrize("how", ["ticket", "server"])
def test_a_poll_while_a_pick_up_waits_on_plex_leaves_the_tv_its_old_ticket(
    tv, home, amy, monkeypatch, plex, clock, how
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    working, during = StreamManager.start, []

    def down(self, *args, **kwargs):
        during.append(tv.poll())
        raise PlexUnavailable("down")

    monkeypatch.setattr(StreamManager, "start", down)
    _starting(tv, lost, ticket, how)
    # Told of the start, the TV would give up the ticket it is to ask again with.
    assert [(p["play"], p["resume"]) for p in during] == [(None, None)]
    monkeypatch.setattr(StreamManager, "start", working)
    clock.now += 61
    tv.poll()
    assert _resume(tv, ticket, position_s=905).status_code == 200
    assert tv.poll()["play"]["start_s"] == 905


@pytest.mark.parametrize(
    ("how", "slow"), [(h, s) for h in ("ticket", "server") for s in ("item", "stream")]
)
def test_a_pick_up_asked_while_another_start_of_it_is_under_way_is_told_to_ask_again(
    tv, home, amy, monkeypatch, plex, clock, how, slow
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    asked = []
    if slow == "item":
        working = PlexWatch._metadata

        def item(self, key, query=""):
            if not asked:
                asked.append(_resume(tv, ticket, position_s=905))
            return working(self, key, query)

        monkeypatch.setattr(PlexWatch, "_metadata", item)
    else:
        working = StreamManager.start

        def start(self, *args, **kwargs):
            asked.append(_resume(tv, ticket, position_s=905))
            return working(self, *args, **kwargs)

        monkeypatch.setattr(StreamManager, "start", start)
    _starting(tv, lost, ticket, how)
    assert asked[0].status_code == 503 and int(asked[0].headers["Retry-After"]) >= 1
    assert tv.poll()["play"]["start_s"] == 905


def test_a_pick_up_whose_tracks_plex_refuses_and_then_fails_is_tried_again_once_plex_answers(
    tv, home, amy, monkeypatch, plex, clock
):
    _play(amy, home, subtitle="31")
    ticket = tv.poll("playing", 900)["resume"]
    _restart(monkeypatch, plex, clock)
    tv.poll()
    plex.subtitle_decision = "transcode"
    working, starts = tv_routes._start_cast, []

    def usual_down(*args, **kwargs):
        # The first start is refused its subtitles; the one with the usual tracks finds Plex down.
        starts.append(1)
        if len(starts) == 2:
            return tv_routes.plex_failure(PlexUnavailable("down"))
        return working(*args, **kwargs)

    monkeypatch.setattr(tv_routes, "_start_cast", usual_down)
    assert _resume(tv, ticket, position_s=905).status_code == 502
    clock.now += 61
    tv.poll()
    assert _resume(tv, ticket, position_s=905).status_code == 200
    play = tv.poll()["play"]
    assert (play["start_s"], play["subtitle"]) == (905, None)


def test_a_tv_asking_on_every_poll_for_its_pick_up_is_never_turned_away_for_asking_often(
    tv, home, amy, monkeypatch, plex, clock
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    working = StreamManager.start

    def down(self, *args, **kwargs):
        raise PlexUnavailable("down")

    monkeypatch.setattr(StreamManager, "start", down)
    # A minute of one-second polls, each with its ask.
    answers = {_resume(tv, ticket, position_s=905).status_code for _ in range(60)}
    assert answers <= {502, 503}
    monkeypatch.setattr(StreamManager, "start", working)
    clock.now += 61
    tv.poll()
    assert _resume(tv, ticket, position_s=905).status_code == 200
