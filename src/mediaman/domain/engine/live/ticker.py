"""The engine's one periodic-work thread, and the search work it runs.

``Ticker`` runs registered jobs, each every so many seconds, one after another on a single
thread; a job that raises is logged and runs again at its next turn. ``stop`` sets an event
and waits a bounded time, so a long job never holds shutdown past its deadline (the thread is
a daemon, and a job that has a ``stopping`` check ends between its steps).

``queue_due`` and ``search_tick`` are the search jobs.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.importing import run
from mediaman.domain.engine.search.runner import searches_wait
from mediaman.domain.setup.progress import setup_under_way

logger = logging.getLogger(__name__)

#: Searches one tick starts at most.
SEARCHES_PER_TICK = 5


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


def queue_due(conn: sqlite3.Connection, now: datetime) -> int:
    """Queue the searches that are due and return how many were queued. None are queued
    while searches are held back, or while setup is under way. While nothing can be put in the
    library (run.cannot_file) one is at a time, so that the fault costs the indexers' daily limits
    no more than one title would."""
    if setup_under_way(conn) or searches_wait(conn):
        return 0
    due = planner.due_searches(conn, now)
    if due and (stopped := run.cannot_file(conn)):
        since = None if stopped.since is None else stopped.since.isoformat()
        due = [_least_searched(conn, due)] if _next_may_try(conn, since or "", now) else []
    for item in due:
        search_state.enqueue(conn, item.unit, item.reason, now.isoformat())
    return len(due)


def _next_may_try(conn: sqlite3.Connection, since: str, now: datetime) -> bool:
    """Whether another title may be searched for to see if it can be put in the library by now: no
    download is on its way that will tell, and the wait is over that one title's searches would
    have had after as many as were made since *since*."""
    if conn.execute(
        "SELECT 1 FROM engine_grabs WHERE state IN ('sending', 'queued', 'downloading', 'completed')"
        " LIMIT 1"
    ).fetchone():
        return False
    searches, last = conn.execute(
        "SELECT COUNT(*), MAX(created_at) FROM engine_search_jobs"
        " WHERE reason IN ('new_episode', 'backlog', 'cutoff') AND created_at >= ?"
        # One for what waits its turn asked nobody.
        " AND COALESCE(outcome, '') != ?",
        (since, search_state.IN_LINE),
    ).fetchone()
    return last is None or datetime.fromisoformat(last) + planner.backoff(searches) <= now


def _least_searched(
    conn: sqlite3.Connection, due: Sequence[planner.DueSearch]
) -> planner.DueSearch:
    """The one of *due* whose title was searched for longest ago, or never: another title each time,
    should one itself be why nothing comes in."""
    last = {
        (kind, title_id): at
        for kind, title_id, at in conn.execute(
            "SELECT kind, title_id, MAX(created_at) FROM engine_search_jobs GROUP BY kind, title_id"
        )
    }
    return min(due, key=lambda d: last.get((d.unit.kind, d.unit.title_id), ""))


def search_tick(
    conn: sqlite3.Connection,
    runner: _Runner,
    now: datetime,
    cap: int = SEARCHES_PER_TICK,
    *,
    keep_going: Callable[[], bool] = lambda: True,
) -> int:
    """Run up to *cap* waiting searches, one at a time, and return how many ran; it stops
    early when *keep_going* says no."""
    ran = 0
    while ran < cap and keep_going():
        if runner.run_next() is None:
            break
        ran += 1
    return ran
