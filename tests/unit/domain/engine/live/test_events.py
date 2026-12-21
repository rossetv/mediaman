"""Reading the engine's events, and pruning old ones."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import api, state
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import events

NOON = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def _at(days_ago: float) -> str:
    return (NOON - timedelta(days=days_ago)).isoformat()


def _fail(conn, tmdb_id, tracking_id, now, *, kind="tv", episodes=((1, 1),)):
    if kind == "movie":
        title = store.add_movie(conn, tmdb_id=tmdb_id, title=f"Film {tmdb_id}", now=now)
        eps, movie = [], title
    else:
        title = store.add_series(conn, tmdb_id=tmdb_id, title=f"Show {tmdb_id}", now=now)
        eps, movie = [store.add_episode(conn, title, s, n) for s, n in episodes], None
    gid = state.begin_grab(
        conn, tracking_id=tracking_id, kind=kind, title_id=title, release_title="Rel.1080p",
        origin="press", now=now, episode_ids=eps, movie_id=movie,
    )  # fmt: skip
    state.set_grab_state(conn, gid, "failed", now, error="bad par")
    return gid


def test_events_come_back_as_api_events_oldest_first_and_resume_from_a_cursor(conn):
    _fail(conn, 1, "a", _at(2), episodes=((1, 1), (1, 2)))
    _fail(conn, 2, "b", _at(1), kind="movie")

    everything = events.read_events(conn)

    assert [e.ref for e in everything] == ["a", "b"]
    first = everything[0]
    assert first == api.Event(
        seq=first.seq,
        at=NOON - timedelta(days=2),
        kind=api.EventKind.FAILED,
        ref="a",
        key=api.TitleKey("tv", 1),
        title="Show 1",
        episodes=(api.EpisodeRef(1, 1), api.EpisodeRef(1, 2)),
        release_name="Rel.1080p",
        reason="bad par",
    )
    assert everything[1].key == api.TitleKey("movie", 2)
    assert everything[1].seq > first.seq
    assert [e.ref for e in events.read_events(conn, first.seq)] == ["b"]
    assert events.read_events(conn, everything[1].seq) == ()
    assert [e.ref for e in events.read_events(conn, limit=1)] == ["a"]


def test_reading_events_since_a_time_leaves_out_older_ones(conn):
    _fail(conn, 1, "old", _at(40))
    _fail(conn, 2, "new", _at(1))

    assert [e.ref for e in events.read_events(conn, since=NOON - timedelta(days=30))] == ["new"]


def test_a_titles_events_are_paged_newest_first_and_hold_only_that_title(conn):
    series = store.add_series(conn, tmdb_id=5, title="Show 5", now=_at(9))
    for n in range(5):
        ep = store.add_episode(conn, series, 1, n + 1)
        gid = state.begin_grab(
            conn, tracking_id=f"t{n}", kind="tv", title_id=series, release_title="r",
            origin="press", now=_at(5 - n), episode_ids=[ep],
        )  # fmt: skip
        state.fail_sending_grab(conn, gid, _at(5 - n), error="x", our_fault=False)
    _fail(conn, 6, "other", _at(1))
    key = api.TitleKey("tv", 5)

    page = events.title_events(conn, key, limit=2)
    older = events.title_events(conn, key, before=page[-1].seq, limit=2)
    rest = events.title_events(conn, key, before=older[-1].seq, limit=2)

    assert [e.ref for e in page + older + rest] == ["t4", "t3", "t2", "t1", "t0"]
    assert events.title_events(conn, api.TitleKey("movie", 5)) == ()


def test_pruning_drops_only_events_past_the_retention_and_never_reuses_a_seq(conn):
    _fail(conn, 1, "old", _at(events.RETENTION.days + 1))
    _fail(conn, 2, "edge", _at(events.RETENTION.days - 1))
    last = events.read_events(conn)[-1].seq

    assert events.prune(conn, NOON) == 1
    assert [e.ref for e in events.read_events(conn)] == ["edge"]
    assert events.prune(conn, NOON.isoformat()) == 0
    assert events.prune(conn, NOON + timedelta(days=events.RETENTION.days)) == 1
    assert events.read_events(conn) == ()

    _fail(conn, 3, "new", NOON.isoformat())
    assert events.read_events(conn, last)[0].seq > last


def test_the_retention_is_not_shorter_than_what_the_api_promises():
    assert events.RETENTION >= api.EVENTS_KEPT


def test_pruning_with_an_unreadable_time_is_refused(conn):
    with pytest.raises(ValueError):
        events.prune(conn, "not a time")
