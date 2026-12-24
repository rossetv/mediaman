"""The ticker thread: jobs run on their intervals, one failing never stops the rest, and stop is
bounded."""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import ticker
from mediaman.domain.engine.live.ticker import Ticker
from mediaman.domain.engine.search.runner import searches_wait

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
WAIT = 5  # seconds a thread test may wait for an event before it fails


class _Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


# === Ticker ===


def test_a_job_runs_when_its_interval_has_passed_and_not_before():
    clock, calls = _Clock(), []
    tk = Ticker(clock=clock)
    tk.register("fast", 10, lambda: calls.append("fast"))
    tk.register("slow", 60, lambda: calls.append("slow"))

    assert tk.run_due() == 10
    assert calls == ["fast", "slow"]
    clock.t += 9
    tk.run_due()
    assert calls == ["fast", "slow"]
    clock.t += 1
    assert tk.run_due() == 10
    assert calls == ["fast", "slow", "fast"]
    clock.t += 50
    tk.run_due()
    assert calls[-2:] == ["fast", "slow"]


def test_a_job_that_raises_is_logged_and_the_others_and_its_next_turn_still_run(caplog):
    clock, calls = _Clock(), []

    def bad():
        calls.append("bad")
        raise RuntimeError("boom")

    tk = Ticker(clock)
    tk.register("bad", 5, bad)
    tk.register("good", 5, lambda: calls.append("good"))
    with caplog.at_level(logging.ERROR):
        tk.run_due()
        clock.t += 5
        tk.run_due()
    assert calls == ["bad", "good", "bad", "good"]
    assert "engine job bad failed" in caplog.text


def test_a_job_name_is_used_once_and_an_interval_must_be_above_zero():
    tk = Ticker()
    tk.register("a", 1, lambda: None)
    with pytest.raises(ValueError):
        tk.register("a", 1, lambda: None)
    with pytest.raises(ValueError):
        tk.register("b", 0, lambda: None)
    assert Ticker().run_due() is None


def test_one_thread_runs_the_jobs_and_a_second_start_adds_none():
    ran, threads = threading.Event(), []

    def job():
        threads.append(threading.current_thread())
        ran.set()

    tk = Ticker()
    tk.register("j", 3600, job)
    tk.start()
    tk.start()
    try:
        assert ran.wait(WAIT)
        assert [t.name for t in threading.enumerate()].count("engine-ticker") == 1
        assert threads[0].name == "engine-ticker"
    finally:
        assert tk.stop(WAIT)


def test_a_job_registered_after_start_runs_without_waiting_for_the_next_wake():
    tk = Ticker()
    tk.register("idle", 3600, lambda: None)
    tk.start()
    ran = threading.Event()
    try:
        tk.register("late", 3600, ran.set)
        assert ran.wait(WAIT)
    finally:
        assert tk.stop(WAIT)


def test_stop_returns_at_once_when_idle_and_after_its_deadline_when_a_job_hangs():
    tk = Ticker()
    tk.register("idle", 3600, lambda: None)
    tk.start()
    assert tk.stop(WAIT) is True

    inside, release = threading.Event(), threading.Event()
    hung = Ticker()
    hung.register("hang", 3600, lambda: (inside.set(), release.wait(WAIT)))
    hung.start()
    assert inside.wait(WAIT)
    try:
        assert hung.stop(0.05) is False
    finally:
        release.set()
        assert hung.stop(WAIT) is True


# === Search jobs ===


class _Runner:
    """Claims the next waiting search and closes it, as the real runner does."""

    def __init__(self, conn):
        self.conn = conn
        self.ran = 0
        #: When the next search starts, as the real runner's clock would say.
        self.now = NOW
        self.started: list[datetime] = []
        self.titles: list[int] = []

    def run_next(self):
        job = search_state.claim_next(self.conn, self.now.isoformat())
        if job is None:
            return None
        state.finish_search_job(self.conn, job["id"], "none_found", self.now.isoformat())
        self.started.append(self.now)
        self.titles.append(job["title_id"])
        self.ran += 1
        return "none_found"


@pytest.fixture
def movies(conn):
    """Six wanted films, in an install that can download them."""
    conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('indexer', 'https://indexer.example.invalid', 'x', ?)",
        (NOW.isoformat(),),
    )
    conn.execute(
        "INSERT INTO engine_download_clients (kind, name, url)"
        " VALUES ('nzbget', 'client', 'http://nzbget.example.invalid')"
    )
    conn.commit()
    return [
        store.add_movie(conn, tmdb_id=900 + n, title=f"Example Film {n}", now=NOW.isoformat())
        for n in range(6)
    ]


def _waiting_titles(conn):
    rows = conn.execute(
        "SELECT title_id FROM engine_search_jobs WHERE started_at IS NULL ORDER BY id"
    ).fetchall()
    return [r[0] for r in rows]


def _started_ago(conn, movie_id, ago):
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, reason, created_at, started_at,"
        " finished_at, outcome) VALUES ('movie', ?, 'backlog', ?, ?, ?, 'none_found')",
        (movie_id, NOW.isoformat(), (NOW - ago).isoformat(), (NOW - ago).isoformat()),
    )
    conn.commit()


def test_an_engine_that_is_on_queues_every_due_search(conn, movies, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    assert ticker.queue_due(conn, NOW) == len(movies)


def test_nothing_is_searched_for_unasked_until_setup_is_finished(conn, movies, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('amy', 'unused', 'admin', '2026')"
    )
    conn.commit()
    assert ticker.queue_due(conn, NOW) == 0
    assert not searches_wait(conn)  # a search somebody presses still starts

    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('setup_finished', 'true', 0, '2026')"
    )
    conn.commit()
    assert ticker.queue_due(conn, NOW) == len(movies)


@pytest.mark.parametrize("table", ["engine_indexers", "engine_download_clients"])
def test_nothing_is_queued_while_nothing_could_be_downloaded(conn, movies, monkeypatch, table):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    conn.execute(f"DELETE FROM {table}")
    conn.commit()
    assert ticker.queue_due(conn, NOW) == 0


def _filed_or_not(conn, tmdb_id, *states):
    """A film whose download came as far as the last of *states*."""
    film = store.add_movie(conn, tmdb_id=tmdb_id, title="Another Film", now=NOW.isoformat())
    grab = state.begin_grab(
        conn, tracking_id=f"trk-{tmdb_id}", kind="movie", title_id=film, movie_id=film,
        release_title="Another.Film", origin="press", now=NOW.isoformat(),
    )  # fmt: skip
    for step in states:
        why = {"error": "verify_failed: x", "our_fault": True} if step == "held" else {}
        state.set_grab_state(conn, grab, step, (NOW + timedelta(days=1)).isoformat(), **why)
    return grab


def _a_day_of_searches(conn, runner, begin):
    ran = runner.ran
    for step in range(24 * 12):
        runner.now = begin + timedelta(minutes=5 * step)
        ticker.queue_due(conn, runner.now)
        ticker.search_tick(conn, runner, runner.now, cap=50)
    return runner.ran - ran


def test_while_nothing_can_be_filed_ten_titles_cost_the_searches_of_one(conn, movies, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    ten = movies + [
        store.add_movie(conn, tmdb_id=950 + number, title="Film", now=NOW.isoformat())
        for number in range(4)
    ]
    for number in range(3):
        _filed_or_not(conn, 960 + number, "downloading", "held")
    runner = _Runner(conn)

    in_a_day = _a_day_of_searches(conn, runner, NOW)
    one_title = next(
        n
        for n in range(50)
        if sum(map(planner.backoff, range(n)), timedelta()) >= timedelta(days=1)
    )
    assert 0 < in_a_day <= one_title
    # Another title each time, until all had their turn.
    for day in range(1, 6):
        _a_day_of_searches(conn, runner, NOW + timedelta(days=day))
    assert sorted(runner.titles[: len(ten)]) == sorted(ten)

    # A press goes all the same.
    search_state.enqueue(conn, Unit("movie", movies[0]), "press", runner.now.isoformat())
    assert ticker.search_tick(conn, runner, runner.now) == 1

    _filed_or_not(conn, 970, "completed", "importing", "imported")
    ticker.queue_due(conn, NOW + timedelta(days=9))
    assert set(ten) <= set(_waiting_titles(conn))


def test_no_other_title_is_tried_while_a_download_is_on_its_way_that_will_tell(
    conn, movies, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    for number in range(3):
        _filed_or_not(conn, 960 + number, "downloading", "held")
    trial = _filed_or_not(conn, 970, "downloading")
    assert ticker.queue_due(conn, NOW) == 0
    state.set_grab_state(conn, trial, "held", NOW.isoformat(), error="verify_failed: x")
    assert ticker.queue_due(conn, NOW) == 1


def test_what_waited_its_turn_behind_its_titles_downloads_is_no_search_that_was_made(
    conn, movies, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    for number in range(3):
        _filed_or_not(conn, 960 + number, "downloading", "held")
    for _ in range(8):
        job = state.open_search_job(conn, "movie", movies[0], "backlog", NOW.isoformat())
        state.finish_search_job(conn, job, search_state.IN_LINE, NOW.isoformat())
    assert ticker.queue_due(conn, NOW + timedelta(hours=1)) == 1


def test_a_tick_runs_at_most_its_cap_and_stops_when_nothing_waits_or_it_is_told_to(
    conn, movies, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    for movie in movies:
        search_state.enqueue(conn, Unit("movie", movie), "backlog", NOW.isoformat())
    runner = _Runner(conn)

    assert ticker.search_tick(conn, runner, NOW, cap=4) == 4
    assert ticker.search_tick(conn, runner, NOW, cap=4, keep_going=lambda: False) == 0
    assert ticker.search_tick(conn, runner, NOW, cap=4) == 2
    assert ticker.search_tick(conn, runner, NOW, cap=4) == 0
