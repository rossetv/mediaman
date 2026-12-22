"""The ticker thread: jobs run on their intervals, one failing never stops the rest, and stop is
bounded. The search jobs keep a shadow engine to its daily budget, counted from the database."""

from __future__ import annotations

import itertools
import logging
import threading
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import ticker
from mediaman.domain.engine.live.ticker import Job, Ticker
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

    tk = Ticker([Job("bad", 5, bad), Job("good", 5, lambda: calls.append("good"))], clock)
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

    def run_next(self):
        job = search_state.claim_next(self.conn, self.now.isoformat())
        if job is None:
            return None
        state.finish_search_job(self.conn, job["id"], "none_found", self.now.isoformat())
        self.started.append(self.now)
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


def test_a_shadow_engine_queues_only_the_newest_titles_its_budget_has_room_for(
    conn, movies, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    _started_ago(conn, movies[0], timedelta(hours=1))

    assert ticker.queue_due(conn, NOW, budget=3) == 2
    assert _waiting_titles(conn) == [movies[5], movies[4]]
    # Asked again, the two already waiting use the room: nothing more is queued.
    assert ticker.queue_due(conn, NOW, budget=3) == 0


def test_an_engine_that_is_on_queues_every_due_search(conn, movies, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    assert ticker.queue_due(conn, NOW, budget=1) == len(movies)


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


def test_a_shadow_tick_stops_at_the_day_budget_counted_from_the_database(conn, movies, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    _started_ago(conn, movies[0], timedelta(hours=15))
    _started_ago(conn, movies[1], timedelta(hours=8))
    _started_ago(conn, movies[2], timedelta(hours=40))  # outside the day: not counted
    for movie in movies[3:6]:
        search_state.enqueue(conn, Unit("movie", movie), "backlog", NOW.isoformat())

    # A new runner object stands for a restart: the count comes from the rows.
    runner = _Runner(conn)
    assert ticker.search_tick(conn, runner, NOW, cap=10, budget=3) == 1
    # Past the spread, so only the budget is what holds the next one.
    runner.now = NOW + timedelta(hours=7, minutes=20)
    assert ticker.search_tick(conn, runner, runner.now, cap=10, budget=3) == 0
    assert len(_waiting_titles(conn)) == 2


def test_a_shadow_tick_starts_one_search_and_leaves_the_next_until_the_spread_has_passed(
    conn, movies, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    for movie in movies[:3]:
        search_state.enqueue(conn, Unit("movie", movie), "backlog", NOW.isoformat())
    runner = _Runner(conn)
    spread = ticker.shadow_spread(budget=4)

    assert ticker.search_tick(conn, runner, NOW, cap=5, budget=4) == 1
    later = NOW + spread - timedelta(seconds=1)
    runner.now = later
    assert ticker.search_tick(conn, runner, later, cap=5, budget=4) == 0
    runner.now = NOW + spread
    assert ticker.search_tick(conn, runner, runner.now, cap=5, budget=4) == 1
    assert len(_waiting_titles(conn)) == 1


def test_an_engine_that_is_on_is_not_spread_out(conn, movies, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    for movie in movies:
        search_state.enqueue(conn, Unit("movie", movie), "backlog", NOW.isoformat())

    assert ticker.search_tick(conn, _Runner(conn), NOW, cap=5, budget=4) == 5


def test_a_shadow_engine_ticking_every_minute_spreads_its_day_and_still_spends_all_of_it(
    conn, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    budget = ticker.SHADOW_DAILY_SEARCHES
    for n in range(budget + 10):
        movie = store.add_movie(
            conn, tmdb_id=2000 + n, title=f"Example Film {n}", now=NOW.isoformat()
        )
        search_state.enqueue(conn, Unit("movie", movie), "backlog", NOW.isoformat())
    runner = _Runner(conn)

    for minute in range(26 * 60):
        runner.now = NOW + timedelta(minutes=minute)
        ticker.search_tick(conn, runner, runner.now)

    starts = runner.started
    gaps = [b - a for a, b in itertools.pairwise(starts)]
    assert min(gaps) >= ticker.shadow_spread(budget)
    in_first_day = [t for t in starts if t < NOW + timedelta(days=1)]
    assert len(in_first_day) == budget
    for first in starts:
        assert len([t for t in starts if first <= t < first + timedelta(days=1)]) <= budget


def test_a_tick_runs_at_most_its_cap_and_stops_when_nothing_waits_or_it_is_told_to(
    conn, movies, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    for movie in movies:
        search_state.enqueue(conn, Unit("movie", movie), "backlog", NOW.isoformat())
    runner = _Runner(conn)

    assert ticker.search_tick(conn, runner, NOW, cap=4, budget=1) == 4  # budget is for shadow only
    assert ticker.search_tick(conn, runner, NOW, cap=4, budget=1, keep_going=lambda: False) == 0
    assert ticker.search_tick(conn, runner, NOW, cap=4) == 2
    assert ticker.search_tick(conn, runner, NOW, cap=4) == 0
