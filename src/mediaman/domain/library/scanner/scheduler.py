"""APScheduler setup for periodic scanning and library sync.

Imports of apscheduler, mediaman.platform.db, and the service
modules are deferred to start_scheduler so that importing
this module does not drag in heavy dependencies or trigger DB access
at import time — unconditional top-level imports of heavy dependencies are deferred to call time.
"""

from __future__ import annotations

import functools
import logging
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from mediaman.platform.idle_pool import IdlePool

if TYPE_CHECKING:
    from apscheduler.executors.base import BaseExecutor
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)

# A job given a DB connection and whether the scheduler has stopped since it started.
RatingsFn = Callable[[sqlite3.Connection, Callable[[], bool]], None]

# Module-level scheduler reference. Mutation is guarded by ``_scheduler_lock``;
# in practice ``start_scheduler`` and ``stop_scheduler`` are only ever called
# from the FastAPI lifespan (single-threaded startup / shutdown), but the
# lock makes the contract explicit and protects against a future caller
# that drives the scheduler from a worker thread.  ``BackgroundScheduler``
# is imported under ``TYPE_CHECKING`` so the lazy-import contract in the
# module docstring is preserved — annotations are strings at runtime.
_scheduler: BackgroundScheduler | None = None
_scheduler_lock = threading.Lock()

# Track every DB connection opened by background scheduler jobs so they
# can be closed deterministically on shutdown. Without this list each
# ``get_db()`` call from inside an APScheduler worker thread allocates a
# new thread-local SQLite connection that is never closed when the
# scheduler stops, leaking file descriptors and write transactions on
# every reload.
_scheduler_connections: list[sqlite3.Connection] = []
_scheduler_connections_lock = threading.Lock()


# Misfire grace window for every job (in seconds). If the process is
# paused (deploy, host reboot, long GC) for longer than this window the
# job is *dropped* by APScheduler — we'd rather skip a stale fire than
# stack up an hour of catch-up work. One hour matches the cadence of
# ``trigger_pending_searches`` and is comfortably longer than any
# routine restart, so a planned deploy never silently loses work; the
# operator has to be down for >60 minutes before a fire is dropped.
_DEFAULT_MISFIRE_GRACE_SECONDS = 3600
# How soon after a start the hourly searches and import mends first run.
# The minute-by-minute jobs start apart, so they do not all wake in the same second.
_EVICTION_OFFSET = timedelta(seconds=20)
_TITLE_FILL_OFFSET = timedelta(seconds=40)
_FIRST_SEARCHES_AFTER = timedelta(minutes=2)
# How soon after a start the daily look at swaps first runs.
_FIRST_SWAP_LOOK_AFTER = timedelta(hours=1)
# People's new picks are made daily at this hour and minute of the scan's time zone, when few watch.
_DAILY_PICKS_AT = (4, 30)


def _track_connection(conn: sqlite3.Connection) -> sqlite3.Connection:
    with _scheduler_connections_lock:
        # A worker thread has one connection for all the jobs it runs.
        if conn not in _scheduler_connections:
            _scheduler_connections.append(conn)
    return conn


def _open_db_for_job() -> sqlite3.Connection:
    """Open a thread-local DB connection and remember it for shutdown."""
    from mediaman.platform.db import get_db

    return _track_connection(get_db())


def _remove_stale_dry_run_copies(conn: sqlite3.Connection) -> None:
    # Imported here: the move's code is only needed for this one sweep.
    from mediaman.domain.engine.migrate.service import remove_stale_dry_run_copies

    remove_stale_dry_run_copies(conn)


def _close_tracked_connections() -> None:
    """Close every connection registered by background jobs.

    Called from stop_scheduler. Safe to call concurrently with
    in-flight jobs because APScheduler waits for each job to settle
    before signalling completion (we pass ``wait=False`` for fast
    shutdown but the worker threads still drain their current tick).
    Errors closing one connection don't prevent the rest from being
    cleaned up.
    """
    with _scheduler_connections_lock:
        connections = list(_scheduler_connections)
        _scheduler_connections.clear()
    for conn in connections:
        # rationale: shutdown path — close every connection regardless of individual failures.
        try:
            conn.close()
        except sqlite3.ProgrammingError:
            # A connection only its own thread may close, which is when that thread ends.
            logger.debug("scheduler.shutdown.close_db_left_to_its_thread")
        except Exception:
            logger.exception("scheduler.shutdown.close_db_failed")


@dataclass(frozen=True, slots=True)
class ScanSchedule:
    """The validated scan settings: weekly scan time and library-sync interval (0 = off)."""

    scan_day: str
    hour: int
    minute: int
    scan_tz: str
    sync_interval: int


def _weekly_scan_trigger(day_of_week: str, hour: int, minute: int, timezone: str) -> CronTrigger:
    from apscheduler.triggers.cron import CronTrigger

    return CronTrigger(day_of_week=day_of_week, hour=hour, minute=minute, timezone=timezone)


def _add_weekly_scan_job(
    scheduler: BackgroundScheduler, scan_fn: Callable[[], None], trigger: CronTrigger
) -> None:
    scheduler.add_job(
        scan_fn,
        trigger=trigger,
        id="weekly_scan",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
    )


def _add_library_sync_job(
    scheduler: BackgroundScheduler, sync_fn: Callable[[], None], interval_minutes: int
) -> None:
    from apscheduler.triggers.interval import IntervalTrigger

    scheduler.add_job(
        sync_fn,
        trigger=IntervalTrigger(minutes=interval_minutes),
        id="library_sync",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
    )


#: The executor of the jobs that run every minute; see ``start_scheduler``.
_FAST_EXECUTOR = "fast"


def _job_executor(workers: int, name: str) -> BaseExecutor:
    """An APScheduler executor whose threads end when no job is running."""
    from apscheduler.executors.pool import BasePoolExecutor

    class _IdleExecutor(BasePoolExecutor):  # type: ignore[misc]  # apscheduler has no types
        def __init__(self) -> None:
            super().__init__(IdlePool(workers, name))

    return _IdleExecutor()


def _minutely_from(offset: timedelta) -> IntervalTrigger:
    from apscheduler.triggers.interval import IntervalTrigger

    return IntervalTrigger(minutes=1, start_date=datetime.now(UTC) + timedelta(minutes=1) + offset)


def _add_eviction_job(scheduler: BackgroundScheduler, evict_fn: Callable[[], None]) -> None:

    scheduler.add_job(
        evict_fn,
        trigger=_minutely_from(_EVICTION_OFFSET),
        id="eviction",
        executor=_FAST_EXECUTOR,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        # A pass that comes late is of no use: the next one is due within the minute.
        misfire_grace_time=60,
    )


def _register_scan_jobs(
    scheduler: BackgroundScheduler,
    *,
    scan_fn: Callable[[], None],
    day_of_week: str,
    hour: int,
    minute: int,
    timezone: str,
    sync_fn: Callable[[], None] | None,
    sync_interval_minutes: int,
) -> None:
    """Register the weekly scan and the optional library-sync job.

    Called by start_scheduler *while ``_scheduler_lock`` is still
    held* — extracting it does not release the lock, so the
    all-jobs-or-no-jobs registration window is preserved.
    """
    _add_weekly_scan_job(
        scheduler, scan_fn, _weekly_scan_trigger(day_of_week, hour, minute, timezone)
    )
    if sync_fn and sync_interval_minutes > 0:
        _add_library_sync_job(scheduler, sync_fn, sync_interval_minutes)


_SYNC_AHEAD_EVERY = timedelta(minutes=2)
_synced_ahead_at: datetime | None = None


def bring_library_sync_forward() -> bool:
    """Run the next library sync now rather than at its turn, as at most one a couple of minutes:
    a title back on disk shows in the library once it has run. False when none was brought forward."""
    global _synced_ahead_at
    now = datetime.now(UTC)
    with _scheduler_lock:
        job = _scheduler.get_job("library_sync") if _scheduler is not None else None
        if job is None or (_synced_ahead_at and now - _synced_ahead_at < _SYNC_AHEAD_EVERY):
            return False
        job.modify(next_run_time=now)
        _synced_ahead_at = now
    return True


# The day's picks and those made soon for someone back take turns, so one waits for the other
# rather than being dropped while it runs.
_picks_lock = threading.Lock()
# Makes picks for whoever is due; set once the scheduler starts, as it needs the secret key.
_picks_soon: Callable[[], int] | None = None


def _picks_in_turn(secret_key: str) -> int:
    with _picks_lock:
        return make_daily_picks(_open_db_for_job(), secret_key)


def make_picks_soon() -> bool:
    """Make picks for whoever is due now, rather than at the day's hour: someone idle is back.
    Asks made before it starts are one run; one made while picks are being made runs after them.
    False when no scheduler is running."""
    with _scheduler_lock:
        if _scheduler is None or _picks_soon is None:
            return False
        _scheduler.add_job(
            _picks_soon,
            id="picks_soon",
            replace_existing=True,
            # One running or waiting its turn, and one more asked for since.
            max_instances=2,
            coalesce=True,
            misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
        )
    return True


def reschedule_scan_jobs(
    read_schedule: Callable[[], ScanSchedule],
    *,
    scan_fn: Callable[[], None],
    sync_fn: Callable[[], None],
) -> bool:
    """Bring the running scan jobs in line with the saved schedule.

    A job is re-added only when the live one differs from *read_schedule*'s,
    since re-adding an interval job restarts its countdown; the sync job is
    removed when its interval is 0. Comparing with the live jobs under the lock,
    rather than with what one save changed, means overlapping saves converge on
    the last committed schedule. Returns False and changes nothing when no
    scheduler is running; whatever *read_schedule* raises (``ValueError`` for a
    malformed value) propagates and leaves the current schedule in place.
    """
    with _scheduler_lock:
        running = _scheduler
        if running is None:
            return False
        schedule = read_schedule()
        trigger = _weekly_scan_trigger(
            schedule.scan_day, schedule.hour, schedule.minute, schedule.scan_tz
        )
        scan_job = running.get_job("weekly_scan")
        # CronTrigger has no __eq__; its repr names every field and the timezone.
        if scan_job is None or repr(scan_job.trigger) != repr(trigger):
            _add_weekly_scan_job(running, scan_fn, trigger)
        sync_job = running.get_job("library_sync")
        if schedule.sync_interval == 0:
            if sync_job is not None:
                running.remove_job("library_sync")
        elif sync_job is None or sync_job.trigger.interval != timedelta(
            minutes=schedule.sync_interval
        ):
            _add_library_sync_job(running, sync_fn, schedule.sync_interval)
    return True


def make_daily_picks(conn: sqlite3.Connection, secret_key: str) -> int:
    """New picks for each person the cadence says is due, between the weekly scans; returns for
    how many. Nothing while a scan runs, which makes its own, nor while AI recommendations is off
    or the month's AI spending has reached its cap."""
    import requests

    from mediaman.domain.acquisition.build import build_plex_from_db
    from mediaman.domain.ai.budget import paused_until
    from mediaman.domain.ai.client import OpenAIUnavailable
    from mediaman.domain.ai.picks.personal import refresh_people
    from mediaman.platform.db import is_scan_running
    from mediaman.platform.http import SSRFRefused
    from mediaman.shared.settings_reader import ConfigDecryptError, get_bool_setting
    from mediaman.shared.time import now_utc

    if not get_bool_setting(conn, "suggestions_enabled", default=True) or is_scan_running(conn):
        return 0
    if paused_until(conn, now_utc()) is not None:
        return 0
    try:
        plex = build_plex_from_db(conn, secret_key)
    except (SSRFRefused, ConfigDecryptError, requests.RequestException, ValueError):
        # The Plex stars are left out of the picks; they are made all the same.
        logger.warning("Daily picks: Plex is unavailable", exc_info=True)
        plex = None
    try:
        return refresh_people(conn, plex, secret_key=secret_key)
    except OpenAIUnavailable:
        return 0  # the client has said why in one line


def _follow_activity_cadence() -> None:
    """Bring the history's sampling to the cadence the tab's being watched or not calls for."""
    from apscheduler.triggers.interval import IntervalTrigger

    from mediaman.domain.library.activity import sample_every

    every = sample_every()
    with _scheduler_lock:
        job = _scheduler.get_job("activity_sample") if _scheduler is not None else None
        if job is None or job.trigger.interval == timedelta(seconds=every):
            return
        job.reschedule(IntervalTrigger(seconds=every))
        job.modify(misfire_grace_time=every)


def _sample_activity(secret_key: str) -> None:
    from mediaman.domain.library.activity import sample_and_store

    try:
        sample_and_store(_open_db_for_job(), secret_key)
    finally:
        _follow_activity_cadence()  # the tab may have been closed since the last reading


def watch_activity() -> None:
    """Note a request of the Activity tab: its history is sampled every step from now on, until a
    couple of minutes after the last one."""
    from mediaman.domain.library.activity import watch

    if watch():
        _follow_activity_cadence()


def _register_maintenance_jobs(
    scheduler: BackgroundScheduler,
    *,
    secret_key: str,
    ratings_fn: RatingsFn | None = None,
    timezone: str = "UTC",
) -> None:
    """Register the fixed-cadence background maintenance jobs.

    Called by start_scheduler *while ``_scheduler_lock`` is still
    held* — extracting it does not release the lock, so the
    all-jobs-or-no-jobs registration window is preserved.
    """
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.date import DateTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    from mediaman.domain.acquisition._throttle_persistence import reconcile_stranded_throttle
    from mediaman.domain.acquisition.completion import cleanup_recent_downloads
    from mediaman.domain.acquisition.search_trigger import trigger_pending_searches
    from mediaman.domain.acquisition.self_care import look_after_arrs
    from mediaman.domain.acquisition.swap import look_again
    from mediaman.domain.auth.oauth.store import sweep as sweep_oauth
    from mediaman.domain.library.activity import sample_every
    from mediaman.domain.library.catalog import fill_title_meta
    from mediaman.domain.library.plex_link.sync import read_plays
    from mediaman.domain.mail.ai_budget import mail_budget_levels

    scheduler.add_job(
        lambda: cleanup_recent_downloads(_open_db_for_job()),
        IntervalTrigger(hours=6),
        id="cleanup_recent_downloads",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
    )
    scheduler.add_job(
        lambda: trigger_pending_searches(_open_db_for_job(), secret_key),
        IntervalTrigger(hours=1),
        id="trigger_pending_searches",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
        # Soon after a start, not an hour on: a deploy must not hold back stuck imports' mends.
        next_run_time=datetime.now(UTC) + _FIRST_SEARCHES_AFTER,
    )
    scheduler.add_job(
        lambda: fill_title_meta(
            _open_db_for_job(), secret_key, stopped=lambda: _scheduler is not scheduler
        ),
        _minutely_from(_TITLE_FILL_OFFSET),
        id="fill_title_meta",
        executor=_FAST_EXECUTOR,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
    )
    scheduler.add_job(
        lambda: sweep_oauth(_open_db_for_job()),
        IntervalTrigger(minutes=10),
        id="sweep_oauth",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
    )
    if ratings_fn is not None:
        scheduler.add_job(
            lambda: ratings_fn(_open_db_for_job(), lambda: _scheduler is not scheduler),
            IntervalTrigger(minutes=10),
            id="warm_ratings",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
        )
    # Plays in a Plex app reach History within the half hour, not at the next weekly scan.
    scheduler.add_job(
        lambda: read_plays(_open_db_for_job(), secret_key),
        IntervalTrigger(minutes=30),
        id="read_plex_plays",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
    )
    # Activity's history: one reading a minute, a step while the tab is open (see watch_activity).
    scheduler.add_job(
        lambda: _sample_activity(secret_key),
        IntervalTrigger(seconds=sample_every()),
        id="activity_sample",
        executor=_FAST_EXECUTOR,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        # A reading that comes late is of no use: the next one is due soon.
        misfire_grace_time=sample_every(),
    )
    # Radarr's and Sonarr's health, space, faults and failures, told in Activity.
    scheduler.add_job(
        lambda: look_after_arrs(_open_db_for_job(), secret_key),
        IntervalTrigger(minutes=30),
        id="arr_self_care",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
        next_run_time=datetime.now(UTC) + _FIRST_SEARCHES_AFTER,
    )
    # Daily reaper for arr_search_throttle rows nothing has searched for in a month.
    scheduler.add_job(
        lambda: reconcile_stranded_throttle(_open_db_for_job()),
        IntervalTrigger(hours=24),
        id="reconcile_stranded_throttle",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
        # Soon after a start too: a server restarted more often than daily would never reap.
        next_run_time=datetime.now(UTC) + _FIRST_SEARCHES_AFTER,
    )
    # Once after a start: a dry run killed part-way leaves a copy of the whole database behind.
    scheduler.add_job(
        lambda: _remove_stale_dry_run_copies(_open_db_for_job()),
        DateTrigger(run_date=datetime.now(UTC) + _FIRST_SEARCHES_AFTER),
        id="remove_stale_dry_run_copies",
        replace_existing=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
    )
    # Admins are mailed as the month's AI spending nears its cap, and again at it.
    scheduler.add_job(
        lambda: mail_budget_levels(_open_db_for_job(), secret_key),
        IntervalTrigger(minutes=10),
        id="ai_budget_mail",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
        next_run_time=datetime.now(UTC) + _FIRST_SEARCHES_AFTER,
    )
    # Each day, not only at the weekly scan, so someone whose watching changed has new picks soon.
    global _picks_soon
    _picks_soon = functools.partial(_picks_in_turn, secret_key)
    hour, minute = _DAILY_PICKS_AT
    scheduler.add_job(
        _picks_soon,
        CronTrigger(hour=hour, minute=minute, timezone=timezone),
        id="daily_picks",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
    )
    # Swaps that found no copy, or could not finish, are carried on daily under the press given.
    scheduler.add_job(
        lambda: look_again(_open_db_for_job(), secret_key),
        IntervalTrigger(hours=24),
        id="title_swaps_daily",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
        next_run_time=datetime.now(UTC) + _FIRST_SWAP_LOOK_AFTER,
    )


def start_scheduler(
    *,
    scan_fn: Callable[[], None],
    day_of_week: str = "mon",
    hour: int = 9,
    minute: int = 0,
    timezone: str = "UTC",
    sync_fn: Callable[[], None] | None = None,
    sync_interval_minutes: int = 30,
    secret_key: str,
    ratings_fn: RatingsFn | None = None,
    evict_fn: Callable[[], None] | None = None,
) -> BackgroundScheduler:
    """Start a background scheduler with weekly scan and optional library sync.

    Args:
        scan_fn: Zero-argument callable for the weekly scan.
        day_of_week: cron day-of-week string (default ``"mon"``).
        hour: Hour to run (default ``9``).
        minute: Minute to run (default ``0``).
        timezone: IANA timezone name (default ``"UTC"``).
        sync_fn: Optional zero-argument callable for library sync.
        sync_interval_minutes: Minutes between library syncs (default ``30``).
        secret_key: Application secret used to decrypt stored Radarr/Sonarr
            API keys; forwarded to trigger_pending_searches.
        ratings_fn: Optional job run every 10 minutes with a job DB connection and
            whether the scheduler has stopped; it fills the ratings cache.
        evict_fn: Optional zero-argument callable run every minute: the evictor's pass.

    Returns:
        The running BackgroundScheduler instance.

    Notes:
        Every job is registered with ``misfire_grace_time``. Without it
        APScheduler silently *drops* fires that are more than a few
        seconds late — combined with ``coalesce=True`` a long restart
        would erase an entire missed weekly scan. The
        _DEFAULT_MISFIRE_GRACE_SECONDS window means routine
        restarts (deploys, host reboots) still get their fire after the
        process comes back, but a multi-hour outage is treated as
        "skip this tick" rather than letting catch-up work pile up.
    """
    # rationale: every job must be registered inside one ``_scheduler_lock``
    # acquisition — the ``_register_*`` helpers are invoked while the lock is
    # still held so there is never a window where only some jobs exist.
    from apscheduler.schedulers.background import BackgroundScheduler

    global _scheduler
    with _scheduler_lock:
        if _scheduler is not None:
            logger.debug("start_scheduler: scheduler already running, skipping duplicate start")
            return _scheduler
        # Four workers: jobs mostly run one at a time (max_instances is 1-2 each), so the default
        # ten would only sit as idle threads. The jobs that run every minute have two of their own,
        # so a long scan or sync cannot hold them back.
        _scheduler = BackgroundScheduler(
            executors={
                "default": _job_executor(4, "scheduler"),
                _FAST_EXECUTOR: _job_executor(2, "scheduler-fast"),
            }
        )
        _register_scan_jobs(
            _scheduler,
            scan_fn=scan_fn,
            day_of_week=day_of_week,
            hour=hour,
            minute=minute,
            timezone=timezone,
            sync_fn=sync_fn,
            sync_interval_minutes=sync_interval_minutes,
        )
        _register_maintenance_jobs(
            _scheduler, secret_key=secret_key, ratings_fn=ratings_fn, timezone=timezone
        )
        if evict_fn is not None:
            _add_eviction_job(_scheduler, evict_fn)
        _scheduler.start()
        return _scheduler


def stop_scheduler() -> None:
    global _scheduler
    with _scheduler_lock:
        scheduler_to_stop = _scheduler
        _scheduler = None
    if scheduler_to_stop is not None:
        try:
            scheduler_to_stop.shutdown(wait=False)
        finally:
            # Close DB connections opened by job lambdas regardless of
            # whether shutdown raised, so the connections are never leaked.
            _close_tracked_connections()
