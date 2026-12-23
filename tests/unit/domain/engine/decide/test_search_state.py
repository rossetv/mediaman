"""The search queue: claimed by priority then age, and never for what is evicted or unwanted."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import store, wanted

T0 = "2026-03-01T12:00:00+00:00"
T1 = "2026-03-01T12:05:00+00:00"
T2 = "2026-03-01T12:10:00+00:00"
T3 = "2026-03-01T12:15:00+00:00"


@pytest.fixture
def movies(conn):
    return [
        store.add_movie(conn, tmdb_id=500 + n, title=f"Example Film {n}", now=T0) for n in range(3)
    ]


@pytest.fixture
def show(conn):
    sid = store.add_series(conn, tmdb_id=900, title="Example Show", now=T0)
    store.refresh_episodes(
        conn,
        sid,
        [
            {"tmdb_episode_id": 90 + n, "season_number": s, "episode_number": n}
            for s, n in ((1, 1), (1, 2), (2, 1))
        ],
        T0,
    )
    return sid


def _claimed_title(conn, now):
    job = search_state.claim_next(conn, now)
    return None if job is None else job["title_id"]


def _on_disks_with_room(monkeypatch):
    """A sweep's search for a title whose disk cannot be read is closed, not run."""
    monkeypatch.setattr(
        search_state.allowance, "sweep_passes_over", lambda conn, now: lambda unit: False
    )


def test_a_search_is_claimed_by_priority_then_age(conn, movies):
    a, b, c = movies
    search_state.enqueue(conn, Unit("movie", a), "backlog", T0)
    search_state.enqueue(conn, Unit("movie", b), "new_episode", T1)
    search_state.enqueue(conn, Unit("movie", c), "new_episode", T2)
    assert [_claimed_title(conn, T3) for _ in range(4)] == [b, c, a, None]


def test_an_old_backlog_search_takes_turns_with_newer_ones_that_rank_higher(conn, movies):
    old, first, second = movies
    search_state.enqueue(conn, Unit("movie", old), "backlog", "2026-02-28T23:00:00+00:00")
    search_state.enqueue(conn, Unit("movie", first), "new_episode", T0)
    search_state.enqueue(conn, Unit("movie", second), "new_episode", T0)
    assert [_claimed_title(conn, t) for t in (T1, T2, T3)] == [first, old, second]


def test_while_the_backlog_waits_for_its_turn_an_old_one_waits_too(conn, movies):
    old, today, new = movies
    search_state.enqueue(conn, Unit("movie", old), "backlog", "2026-02-28T23:00:00+00:00")
    search_state.enqueue(conn, Unit("movie", today), "backlog", T0)

    def claimed(at):
        job = search_state.claim_next(conn, at, backlog=False)
        return job and job["title_id"]

    assert claimed(T0) is None
    search_state.enqueue(conn, Unit("movie", new), "new_episode", T0)
    assert [claimed(t) for t in (T1, T2)] == [new, None]


def test_a_waiting_sweep_gets_its_turn_within_hours_however_long_the_backlog(
    conn, movies, monkeypatch
):
    _on_disks_with_room(monkeypatch)
    swept, first, second = movies
    search_state.enqueue(conn, Unit("movie", first), "backlog", "2026-03-01T00:00:00+00:00")
    search_state.enqueue(conn, Unit("movie", second), "backlog", "2026-03-01T00:00:00+00:00")
    search_state.enqueue(conn, Unit("movie", swept), "cutoff", "2026-03-01T01:00:00+00:00")
    assert _claimed_title(conn, "2026-03-01T02:00:00+00:00") == first
    assert _claimed_title(conn, "2026-03-01T09:00:00+00:00") == swept


def test_of_sweeps_piled_up_only_the_oldest_is_left_to_run(conn, movies, monkeypatch):
    _on_disks_with_room(monkeypatch)
    for minute, film in enumerate(movies):
        search_state.enqueue(
            conn, Unit("movie", film), "cutoff", f"2026-03-01T00:0{minute}:00+00:00"
        )

    assert search_state.sweep_waits(conn, T3)

    assert [_claimed_title(conn, T3) for _ in range(2)] == [movies[0], None]
    # Closed unrun, so the sweep comes back to them.
    assert search_state.search_progress(conn, Unit("movie", movies[1])).searches == 0
    assert not search_state.sweep_waits(conn, T3)


def test_asking_again_keeps_one_waiting_search_and_a_press_lifts_it(conn, movies):
    unit = Unit("movie", movies[0])
    first = search_state.enqueue(conn, unit, "backlog", T0)
    assert search_state.enqueue(conn, unit, "press", T1, requested_by=None) == first
    assert search_state.enqueue(conn, unit, "cutoff", T2) == first
    job = conn.execute("SELECT reason, priority FROM engine_search_jobs").fetchall()
    assert [tuple(j) for j in job] == [("press", search_state.PRIORITIES["press"])]


def test_a_search_queued_before_an_eviction_is_closed_and_never_runs(conn, movies, show):
    search_state.enqueue(conn, Unit("movie", movies[0]), "press", T0)
    search_state.enqueue(conn, Unit("tv", show, 1), "press", T0)
    search_state.enqueue(conn, Unit("movie", movies[1]), "backlog", T1)
    wanted.mark_evicted(conn, "movie", movies[0], None, T1)
    wanted.mark_evicted(conn, "series", show, 1, T1)

    assert _claimed_title(conn, T2) == movies[1]
    closed = conn.execute(
        "SELECT title_id, started_at, outcome FROM engine_search_jobs WHERE finished_at = ?",
        (T2,),
    ).fetchall()
    assert sorted(tuple(r) for r in closed) == sorted(
        [(movies[0], None, search_state.EVICTED), (show, None, search_state.EVICTED)]
    )
    assert search_state.search_progress(conn, Unit("movie", movies[0])) == (
        search_state.SearchProgress()
    )


def test_a_search_for_what_is_no_longer_wanted_is_closed(conn, movies, show):
    conn.execute("UPDATE engine_movies SET monitored = 0 WHERE id = ?", (movies[0],))
    conn.execute(
        "UPDATE engine_episodes SET monitored = 0 WHERE series_id = ? AND season_number = 2",
        (show,),
    )
    conn.commit()
    search_state.enqueue(conn, Unit("movie", movies[0]), "press", T0)
    search_state.enqueue(conn, Unit("tv", show, 2), "press", T0)
    search_state.enqueue(conn, Unit("tv", show, 1), "backlog", T1)
    assert _claimed_title(conn, T2) == show
    outcomes = conn.execute("SELECT outcome FROM engine_search_jobs WHERE outcome IS NOT NULL")
    assert [r[0] for r in outcomes] == [search_state.NOT_WANTED] * 2


def _ran(conn, unit, created, started):
    job = search_state.enqueue(conn, unit, "backlog", created)
    conn.execute("UPDATE engine_search_jobs SET started_at = ? WHERE id = ?", (started, job))
    conn.commit()


def _at(text):
    return datetime.fromisoformat(text).astimezone(UTC)


def test_progress_counts_the_searches_of_a_season_and_of_its_whole_show(conn, show):
    season = Unit("tv", show, 1)
    _ran(conn, season, T0, T0)
    _ran(conn, Unit("tv", show, None), T1, T1)
    _ran(conn, Unit("tv", show, 2), T2, T2)
    search_state.enqueue(conn, season, "backlog", T3)
    assert search_state.search_progress(conn, season) == search_state.SearchProgress(
        searching_since=_at(T0), searches=2, last_searched_at=_at(T1), looking=True
    )


def test_progress_starts_again_after_a_grab_or_a_reset(conn, movies):
    unit = Unit("movie", movies[0])
    _ran(conn, unit, T0, T0)
    state.begin_grab(
        conn,
        tracking_id="track-1",
        kind="movie",
        title_id=movies[0],
        release_title="Example.Film.2020.1080p.WEB-DL-GRP",
        origin="backlog",
        now=T1,
        movie_id=movies[0],
    )
    _ran(conn, unit, T2, T2)
    assert search_state.search_progress(conn, unit).searches == 1
    state.reset_attempts(conn, "movie", movies[0], T3)
    reset = datetime.fromisoformat(T3)
    assert search_state.search_progress(conn, unit) == search_state.SearchProgress(
        counted_from=reset
    )


def test_a_search_a_stopped_process_left_running_is_queued_again_in_its_old_place(conn, movies):
    a, b = movies[:2]
    search_state.enqueue(conn, Unit("movie", a), "press", T0)
    left = search_state.claim_next(conn, T1)
    search_state.enqueue(conn, Unit("movie", b), "press", T2)

    assert search_state.requeue_interrupted(conn, T3) == 1
    assert search_state.requeue_interrupted(conn, T3) == 0
    assert (
        conn.execute(
            "SELECT outcome FROM engine_search_jobs WHERE id = ?", (left["id"],)
        ).fetchone()[0]
        == search_state.INTERRUPTED
    )
    assert [_claimed_title(conn, T3) for _ in range(3)] == [a, b, None]


def test_a_search_that_keeps_stopping_its_process_is_closed_as_failed_after_three_times(
    conn, movies
):
    unit = Unit("movie", movies[0])
    search_state.enqueue(conn, unit, "backlog", T0)

    for _ in range(search_state.MAX_INTERRUPTIONS - 1):
        search_state.claim_next(conn, T1)
        search_state.requeue_interrupted(conn, T2)
        assert unit in search_state.waiting_units(conn)

    search_state.claim_next(conn, T1)
    search_state.requeue_interrupted(conn, T3)

    assert search_state.waiting_units(conn) == set()
    outcomes = [r[0] for r in conn.execute("SELECT outcome FROM engine_search_jobs ORDER BY id")]
    assert outcomes[-1] == search_state.FAILED


def test_a_search_asked_again_after_it_was_closed_for_stopping_the_process_starts_counting_afresh(
    conn, movies
):
    unit = Unit("movie", movies[0])
    search_state.enqueue(conn, unit, "backlog", T0)
    for _ in range(search_state.MAX_INTERRUPTIONS):
        search_state.claim_next(conn, T1)
        search_state.requeue_interrupted(conn, T2)

    search_state.enqueue(conn, unit, "backlog", T3)
    search_state.claim_next(conn, T3)
    search_state.requeue_interrupted(conn, T3)

    assert unit in search_state.waiting_units(conn)


def test_a_search_left_running_lifts_the_one_already_waiting_instead_of_adding_one(conn, movies):
    unit = Unit("movie", movies[0])
    search_state.enqueue(conn, unit, "press", T0)
    search_state.claim_next(conn, T1)
    waiting = search_state.enqueue(conn, unit, "backlog", T2)

    search_state.requeue_interrupted(conn, T3)

    rows = conn.execute(
        "SELECT id, reason FROM engine_search_jobs WHERE finished_at IS NULL"
    ).fetchall()
    assert [tuple(r) for r in rows] == [(waiting, "press")]


@pytest.fixture
def library(conn, movies, tmp_path):
    """The folder of the first film's library, not there: its disk is away."""
    folder = tmp_path / "films"
    root = store.add_root_folder(conn, "movie", str(folder), T0)
    store.set_title_path(conn, "movie", movies[0], root, "Example Film 0")
    return folder


def test_a_search_held_for_its_librarys_disk_lets_the_next_go_and_is_claimed_once_it_is_back(
    conn, movies, library
):
    for film in movies[:2]:
        search_state.enqueue(conn, Unit("movie", film), "backlog", T0)

    assert [_claimed_title(conn, T1) for _ in range(2)] == [movies[1], None]
    (library / "Example Film").mkdir(parents=True)
    assert _claimed_title(conn, T2) == movies[0]


def test_a_turn_owed_to_a_film_whose_disk_is_away_goes_to_the_next_and_stays_owed(
    conn, movies, library
):
    away, other = (Unit("movie", film) for film in movies[:2])
    for unit, at in ((away, T0), (other, T1)):
        search_state.note_turns(conn, unit, at, asked=(), missed=(7,))

    assert search_state.queue_owed(conn, {7}, {away, other}) == other
    (library / "Example Film").mkdir(parents=True)
    assert search_state.queue_owed(conn, {7}, {away, other}) == away


@pytest.mark.parametrize("waits_as", ["a search", "a turn owed"])
def test_the_backlog_does_not_wait_for_an_indexer_while_all_of_it_waits_for_a_disk(
    conn, movies, library, waits_as
):
    unit = Unit("movie", movies[0])
    if waits_as == "a search":
        search_state.enqueue(conn, unit, "backlog", T0)
    else:
        search_state.note_turns(conn, unit, T0, asked=(), missed=(7,))

    assert not search_state.backlog_waits(conn, 7)
    (library / "Example Film").mkdir(parents=True)
    assert search_state.backlog_waits(conn, 7)


def test_a_sweep_for_a_library_whose_disk_is_away_keeps_no_other_from_its_turn(
    conn, movies, library
):
    search_state.enqueue(conn, Unit("movie", movies[0]), "cutoff", T0)

    assert _claimed_title(conn, T1) is None
    assert not search_state.sweep_waits(conn, T1)


def test_pressing_a_title_that_waits_already_keeps_its_place(conn, movies):
    first, second = (Unit("movie", m) for m in movies[:2])
    search_state.enqueue(conn, first, "press", "2026-03-01T12:00:00+00:00")
    search_state.enqueue(conn, second, "press", "2026-03-01T12:01:00+00:00")

    search_state.enqueue(conn, first, "press", "2026-03-01T12:02:00+00:00")

    order = "SELECT title_id FROM engine_search_jobs ORDER BY created_at"
    assert [r[0] for r in conn.execute(order)] == [first.title_id, second.title_id]


def test_a_press_on_a_waiting_retry_keeps_the_moment_it_was_asked_for(conn, movies):
    search_state.enqueue(conn, Unit("movie", movies[0]), "retry", "2026-03-01T12:00:00+00:00")

    search_state.enqueue(conn, Unit("movie", movies[0]), "press", "2026-03-02T12:00:00+00:00")

    [job] = conn.execute("SELECT reason, created_at FROM engine_search_jobs").fetchall()
    assert tuple(job) == ("press", "2026-03-01T12:00:00+00:00")
