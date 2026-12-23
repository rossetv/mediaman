"""The engine's one periodic-work thread, and the search work it runs.

``Ticker`` runs registered jobs, each every so many seconds, one after another on a single
thread; a job that raises is logged and runs again at its next turn. ``stop`` sets an event
and waits a bounded time, so a long job never holds shutdown past its deadline (the thread is
a daemon, and a job that has a ``stopping`` check ends between its steps).

``queue_due`` and ``search_tick`` are the search jobs. While the engine is not ``on`` they
keep to ``SHADOW_DAILY_SEARCHES`` searches in any 24 hours, spread over the day (no two start
closer than ``shadow_spread``), because a shadow search really queries the indexers. Both are
read from the searches the state store already records, so a restart resets neither.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.search.runner import searches_wait
from mediaman.domain.setup.progress import setup_under_way

logger = logging.getLogger(__name__)

#: Searches a shadow engine may start in any 24 hours.
SHADOW_DAILY_SEARCHES = 40
#: Searches one tick starts at most.
SEARCHES_PER_TICK = 5
#: The spread is a tenth under an even share of the day, so the ticks' own lateness never
#: keeps the last searches of the day from starting.
_SPREAD_SHARE = 0.9
_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Job:
    name: str
    every_s: float
    fn: Callable[[], object]


class Ticker:
    """Runs jobs on one thread. ``clock`` returns seconds on a steady clock; it times the
    jobs only, never the waits, which are real."""

    def __init__(
        self, jobs: Sequence[Job] = (), clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        #: Each job with the clock time it runs next.
        self._due: dict[str, tuple[Job, float]] = {}
        self._stopping = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        for job in jobs:
            self.register(job.name, job.every_s, job.fn)

    def register(self, name: str, every_s: float, fn: Callable[[], object]) -> None:
        """Add a job, first run at once; one name is one job."""
        if every_s <= 0:
            raise ValueError(f"job {name!r} needs an interval above zero")
        with self._lock:
            if name in self._due:
                raise ValueError(f"job {name!r} is already registered")
            self._due[name] = (Job(name, every_s, fn), self._clock())
        self._wake.set()

    @property
    def stopping(self) -> bool:
        """True once ``stop`` was asked for, so a long job can end between its steps."""
        return self._stopping.is_set()

    def start(self) -> None:
        """Start the thread; does nothing while it runs."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stopping.clear()
        self._thread = threading.Thread(target=self._loop, name="engine-ticker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float) -> bool:
        """Ask the thread to end and wait up to *timeout* seconds; True when it has ended."""
        self._stopping.set()
        self._wake.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def run_due(self) -> float | None:
        """Run each job whose time has come, in the order registered, and return the seconds
        until the next is due (None with no jobs)."""
        with self._lock:
            jobs = [job for job, _ in self._due.values()]
        for job in jobs:
            if self.stopping:
                break
            with self._lock:
                entry = self._due.get(job.name)
            if entry is None or entry[1] > self._clock():
                continue
            try:
                job.fn()
            except Exception:
                logger.exception("engine job %s failed", job.name)
            with self._lock:
                self._due[job.name] = (job, self._clock() + job.every_s)
        with self._lock:
            if not self._due:
                return None
            return max(0.0, min(at for _, at in self._due.values()) - self._clock())

    def _loop(self) -> None:
        while not self.stopping:
            self._wake.clear()
            wait = self.run_due()
            self._wake.wait(wait)


# === Search jobs ===


class _Runner(Protocol):
    def run_next(self) -> str | None: ...


def _started_in_a_day(conn: sqlite3.Connection, now: datetime) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM engine_search_jobs WHERE started_at > ?", ((now - _DAY).isoformat(),)
    ).fetchone()
    return int(row[0])


def shadow_spread(budget: int = SHADOW_DAILY_SEARCHES) -> timedelta:
    """The least time between two shadow searches starting."""
    return _DAY / budget * _SPREAD_SHARE


def _spread_passed(conn: sqlite3.Connection, now: datetime, budget: int) -> bool:
    """True when the last search started long enough ago for another to start now (always
    while ``on``)."""
    if engine_mode() == "on":
        return True
    last = conn.execute("SELECT MAX(started_at) FROM engine_search_jobs").fetchone()[0]
    try:
        return last is None or now - datetime.fromisoformat(last) >= shadow_spread(budget)
    except (TypeError, ValueError):
        return True


def _room(conn: sqlite3.Connection, now: datetime, budget: int) -> int:
    """How many more searches may start now: all of them while on, else what is left of the
    day's budget."""
    if engine_mode() == "on":
        return budget
    return max(0, budget - _started_in_a_day(conn, now))


def queue_due(
    conn: sqlite3.Connection, now: datetime, *, budget: int = SHADOW_DAILY_SEARCHES
) -> int:
    """Queue the searches that are due and return how many were queued.

    Short of ``on``, only as many as the day's budget has room for after those already waiting,
    the newest titles first, so a backlog never piles up past what may run. None are queued
    while searches are held back, or while setup is under way.
    """
    if setup_under_way(conn) or searches_wait(conn):
        return 0
    due = planner.due_searches(conn, now)
    if engine_mode() != "on":
        due.sort(key=lambda d: (d.unit.title_id, d.unit.season or 0), reverse=True)
        waiting = len(search_state.waiting_units(conn))
        due = due[: max(0, _room(conn, now, budget) - waiting)]
    for item in due:
        search_state.enqueue(conn, item.unit, item.reason, now.isoformat())
    return len(due)


def search_tick(
    conn: sqlite3.Connection,
    runner: _Runner,
    now: datetime,
    cap: int = SEARCHES_PER_TICK,
    *,
    budget: int = SHADOW_DAILY_SEARCHES,
    keep_going: Callable[[], bool] = lambda: True,
) -> int:
    """Run up to *cap* waiting searches, one at a time, and return how many ran. Short of
    ``on`` it also stops at the day's budget and starts them no closer than the spread; it
    stops early too when *keep_going* says no."""
    ran = 0
    while (
        ran < cap
        and keep_going()
        and _room(conn, now, budget) > 0
        and _spread_passed(conn, now, budget)
    ):
        if runner.run_next() is None:
            break
        ran += 1
    return ran
