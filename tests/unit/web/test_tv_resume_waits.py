"""A TV whose film is being picked up after a restart, while Plex is slow or down, is told to ask
again rather than refused, and never left holding a ticket for a start that came to nothing."""

# The fixtures of test_tv are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import contextlib
import threading
from contextlib import contextmanager

import pytest

from mediaman.domain.library.metadata.plex_stream import StreamManager
from mediaman.domain.library.metadata.plex_watch import PlexUnavailable, PlexWatch
from mediaman.domain.tv.players import HOLD_SECONDS, Players, get_players
from mediaman.web.repository import tv as repo
from mediaman.web.routes import tv as tv_routes
from tests.unit.web.test_tv import (  # noqa: F401
    Killed,
    Tv,
    _command,
    _lost_with_ticket,
    _play,
    _plex_down,
    _restart,
    _resume,
    _start_anew,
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


def test_a_pick_up_asked_as_the_servers_start_of_it_fails_is_told_to_ask_again(
    tv, home, amy, monkeypatch, plex, clock
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    deciding, fail = threading.Event(), threading.Event()

    def hangs_then_fails(self, *args, **kwargs):
        deciding.set()
        fail.wait(10)
        raise PlexUnavailable("down")

    monkeypatch.setattr(StreamManager, "start", hangs_then_fails)
    server = threading.Thread(target=_still_showing, args=(tv, lost), kwargs={"position_s": 905})
    server.start()
    assert deciding.wait(10)
    real = tv_routes.find_user_id

    def fails_meanwhile(conn, user):
        # The ask has read what the TV may go on with; the start fails before it decides.
        fail.set()
        server.join(10)
        return real(conn, user)

    monkeypatch.setattr(tv_routes, "find_user_id", fails_meanwhile)
    assert _resume(tv, ticket, position_s=905).status_code == 503


def test_a_pick_up_asked_as_a_failed_start_of_it_is_taken_back_is_told_to_ask_again(
    tv, home, amy, monkeypatch, plex, clock
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    _plex_down(monkeypatch, at="stream")
    real, asked = Players.withdraw, []

    def withdraw(self, key, play_id):
        real(self, key, play_id)
        asked.append(_resume(tv, ticket, position_s=905).status_code)

    monkeypatch.setattr(Players, "withdraw", withdraw)
    _still_showing(tv, lost, position_s=905)
    assert asked == [503]


@pytest.mark.parametrize("plex_starts", [True, False])
@pytest.mark.parametrize("how", ["ticket", "server"])
def test_a_tv_silent_for_long_while_its_film_is_picked_up_picks_it_up_once_back(
    tv, home, amy, monkeypatch, plex, clock, how, plex_starts
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    working, key = StreamManager.start, tv_routes.hash_token(tv.token)

    def tv_silent_meanwhile(self, *args, **kwargs):
        clock.now += HOLD_SECONDS + 1
        # Any request settles every TV: this one is dropped as not answering.
        get_players().is_playing(key)
        if not plex_starts:
            raise PlexUnavailable("down")
        return working(self, *args, **kwargs)

    monkeypatch.setattr(StreamManager, "start", tv_silent_meanwhile)
    first = _starting(tv, lost, ticket, how)
    monkeypatch.setattr(StreamManager, "start", working)
    if how == "ticket":
        assert first >= 500
    clock.now += 61
    tv.poll()
    assert _resume(tv, ticket, position_s=905).status_code == 200
    play = tv.poll()["play"]
    assert (play["by"], play["start_s"], bool(play["url"])) == ("amy", 905, True)


def test_a_server_pick_up_skipped_for_one_already_starting_logs_it_as_starting(
    tv, home, amy, monkeypatch, plex, clock, caplog
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    real = Players.begin

    def shown_meanwhile(self, *args, **kwargs):
        command = real(self, *args, **kwargs)
        # Before the TV's record names the start: it still names the lost play.
        _still_showing(tv, lost, position_s=905)
        return command

    monkeypatch.setattr(Players, "begin", shown_meanwhile)
    with caplog.at_level("INFO", logger=tv_routes.logger.name):
        assert _resume(tv, ticket, position_s=905).status_code == 200
    skipped = [r.getMessage() for r in caplog.records if "no server resume" in r.getMessage()]
    assert len(skipped) == 1 and "starting" in skipped[0]


def test_a_play_on_as_a_failed_pick_up_is_put_back_is_what_a_later_restart_goes_on_with(
    tv, home, amy, monkeypatch, plex, clock
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    plex_is = _plex_down(monkeypatch, at="stream")
    real, played = repo.put_back_resume_play, []

    def play_on_first(*args, **kwargs):
        # The phone's Play on lands just as the failed start puts the lost play's record back.
        plex_is["down"] = False
        played.append(_play(amy, home, "103").status_code)
        return real(*args, **kwargs)

    monkeypatch.setattr(repo, "put_back_resume_play", play_on_first)
    _still_showing(tv, lost, position_s=905)
    assert played == [200]
    ticket = tv.poll("playing", 300)["resume"]
    clock.now += 6
    tv.poll("playing", 310)
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket, position_s=320).status_code == 200
    assert tv.poll()["play"]["rating_key"] == "103"


@pytest.mark.parametrize("by", ["stop", "play_on"])
def test_a_pick_up_the_phone_stops_or_replaces_as_it_starts_never_comes_back(
    tv, home, amy, monkeypatch, plex, clock, by
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    real = Players.begin

    def phone_meanwhile(self, *args, **kwargs):
        command = real(self, *args, **kwargs)
        # Once: the phone's own Play on begins too.
        monkeypatch.setattr(Players, "begin", real)
        if by == "stop":
            assert _command(amy, home, "stop").status_code == 200
        else:
            assert _play(amy, home, "103").status_code == 200
        return command

    monkeypatch.setattr(Players, "begin", phone_meanwhile)
    _resume(tv, ticket, position_s=905)
    tv.poll()
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket, position_s=905).status_code == 409


def test_a_pick_up_whose_tv_is_dropped_by_another_request_is_still_there_after_a_restart(
    app, tv, home, amy, monkeypatch, plex, clock
):
    other = Tv(app)
    other.pair(amy)
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    other.poll()
    working = StreamManager.start

    def tv_silent_meanwhile(self, *args, **kwargs):
        clock.now += HOLD_SECONDS + 1
        # The other TV's poll drops this one and clears what ended.
        other.poll()
        raise PlexUnavailable("down")

    monkeypatch.setattr(StreamManager, "start", tv_silent_meanwhile)
    assert _resume(tv, ticket, position_s=905).status_code >= 500
    monkeypatch.setattr(StreamManager, "start", working)
    _restart(monkeypatch, plex, clock)
    tv.poll()
    assert _resume(tv, ticket, position_s=905).status_code == 200
    assert tv.poll()["play"]["rating_key"] == "101"


@contextmanager
def _killed_as_plex_decides(monkeypatch, plex, clock, start):
    """mediaman dies as by SIGKILL as Plex decides on the start *start* makes: nothing of that
    start is tidied up. Within, mediaman has started anew."""
    dead, buried = threading.Event(), threading.Event()
    real = tv_routes._start_cast

    def killed(*args, **kwargs):
        monkeypatch.setattr(tv_routes, "_start_cast", real)
        _start_anew(monkeypatch, plex, clock)
        dead.set()
        # A process killed outright runs no ``finally``: this one runs none until the test is over.
        buried.wait(10)
        raise Killed

    def run():
        with contextlib.suppress(Killed):
            start()

    monkeypatch.setattr(tv_routes, "_start_cast", killed)
    dying = threading.Thread(target=run, daemon=True)
    dying.start()
    assert dead.wait(10)
    try:
        yield
    finally:
        buried.set()
        dying.join(10)


@pytest.mark.parametrize("how", ["ticket", "server"])
def test_a_tv_picks_up_its_film_after_mediaman_is_killed_while_picking_it_up(
    tv, home, amy, monkeypatch, plex, clock, how
):
    lost, ticket = _lost_with_ticket(tv, home, amy, monkeypatch, plex, clock)
    tv.poll()
    with _killed_as_plex_decides(
        monkeypatch, plex, clock, lambda: _starting(tv, lost, ticket, how)
    ):
        tv.poll()
        if how == "ticket":
            assert _resume(tv, ticket, position_s=905).status_code == 200
            play = tv.poll()["play"]
        else:
            play = _still_showing(tv, lost, position_s=905)["play"]
        assert (play["by"], play["start_s"], bool(play["url"])) == ("amy", 905, True)
