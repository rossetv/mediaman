"""APScheduler setup for periodic scanning and library sync.

Imports of apscheduler, mediaman.platform.db, and the service
modules are deferred to start_scheduler so that importing
this module does not drag in heavy dependencies or trigger DB access
at import time — unconditional top-level imports of heavy dependencies are deferred to call time.
"""

from __future__ import annotations

import functools
import json
import logging
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, tzinfo
from typing import TYPE_CHECKING

from mediaman.platform.idle_pool import IdlePool

if TYPE_CHECKING:
    from apscheduler.events import JobEvent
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

# How late a job may still fire (in seconds), as when the process or its host was paused; a later
# fire is dropped rather than stacked up. It does nothing across a restart, since the jobs are
# held in memory: see _catch_up_weekly_run for the run a restart must not lose.
_DEFAULT_MISFIRE_GRACE_SECONDS = 3600
# The minute-by-minute jobs start apart, so they do not all wake in the same second.
_EVICTION_OFFSET = timedelta(seconds=20)
_TITLE_FILL_OFFSET = timedelta(seconds=40)
_DISKS_OFFSET = timedelta(seconds=50)
# How soon after a start the jobs not worth an interval's wait first run.
_SOON_AFTER_A_START = timedelta(minutes=2)
# How soon after a start the daily look at swaps first runs.
_FIRST_SWAP_LOOK_AFTER = timedelta(hours=1)
# People's new picks are made daily at this hour and minute of the scan's time zone, when few watch.
_DAILY_PICKS_AT = (4, 30)
# The indexers about to expire are mailed at this hour of the same time zone.
_EXPIRY_MAIL_HOUR = 9
# A missed weekly run waits this long after a start: time for Plex to come up after the same reboot.
_CATCH_UP_AFTER_A_START = timedelta(minutes=10)
# It ends in a mail, so it begins only between these hours of the scan's time zone.
_CATCH_UP_FROM_HOUR, _CATCH_UP_UNTIL_HOUR = 9, 21
# With the next weekly run this near, that one does for both.
_NEXT_RUN_IS_SOON = timedelta(days=1)
# How far back the last weekly run is looked for: under a week, so never the one before it, even
# in the week the clocks go forward.
_LAST_RUN_WITHIN = timedelta(days=6, hours=12)
_CATCH_UP_JOB = "catch_up_weekly_run"
# Settings key holding the weekly run's schedule and since when it has been in force here.
_WEEKLY_SCHEDULE_KEY = "weekly_run_schedule"


def _open_db_for_job() -> sqlite3.Connection:
    """The job thread's own DB connection, closed when the thread ends."""
    from mediaman.platform.db import get_db

    return get_db()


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


def _scheduled_since(conn: sqlite3.Connection, schedule: str, now: datetime) -> datetime:
    """Since when the weekly run has been due at *schedule*: *now*, which is then recorded, when
    the record is of another schedule or there is none. A run due before then was never owed."""
    from mediaman.shared.time import parse_iso_utc

    row = conn.execute(
        "SELECT value FROM settings WHERE key = ?", (_WEEKLY_SCHEDULE_KEY,)
    ).fetchone()
    if row is not None:
        try:
            held = json.loads(row["value"])
            since = parse_iso_utc(held["since"]) if held["schedule"] == schedule else None
        except (ValueError, TypeError, KeyError):
            logger.warning("scheduler.weekly_schedule_unreadable")
            since = None
        if since is not None:
            return since
    with conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (
                _WEEKLY_SCHEDULE_KEY,
                json.dumps({"schedule": schedule, "since": now.isoformat()}),
                now.isoformat(),
            ),
        )
    return now


def _catch_up_a_dropped_run(
    scheduler: BackgroundScheduler, scan_fn: Callable[[], None], event: JobEvent
) -> None:
    """Look for the weekly run again when APScheduler drops it, or the catch-up of it, as too
    late: the host slept through it."""
    if event.job_id not in ("weekly_scan", _CATCH_UP_JOB):
        return
    now = datetime.now(UTC)
    with _scheduler_lock:
        if _scheduler is scheduler:
            _add_catch_up_job(scheduler, scan_fn, now, not_before=now + _CATCH_UP_AFTER_A_START)


def _missed_weekly_run(
    conn: sqlite3.Connection, trigger: CronTrigger, now: datetime
) -> datetime | None:
    """When the last weekly run was due, if no scan has finished since and it is still worth
    running; a scan asked for by hand does the same work, so it counts."""
    # CronTrigger's repr names every field and the time zone.
    since = _scheduled_since(conn, repr(trigger), now)
    due = trigger.get_next_fire_time(None, max(since, now - _LAST_RUN_WITHIN))
    if due > now or trigger.get_next_fire_time(None, now) - now <= _NEXT_RUN_IS_SOON:
        return None
    finished = conn.execute(
        "SELECT 1 FROM scan_runs WHERE status = 'done' AND finished_at >= ? LIMIT 1",
        (due.astimezone(UTC).isoformat(),),
    ).fetchone()
    return None if finished else due


def _in_the_day(at: datetime, zone: tzinfo) -> datetime:
    """*at*, or the next morning's first hour when it is outside the hours a catch-up begins in."""
    local = at.astimezone(zone)
    if _CATCH_UP_FROM_HOUR <= local.hour < _CATCH_UP_UNTIL_HOUR:
        return at
    day = local.date() + timedelta(days=local.hour >= _CATCH_UP_UNTIL_HOUR)
    return datetime.combine(day, time(_CATCH_UP_FROM_HOUR), zone)


def _add_catch_up_job(
    scheduler: BackgroundScheduler,
    scan_fn: Callable[[], None],
    run_at: datetime,
    not_before: datetime,
) -> None:
    from apscheduler.triggers.date import DateTrigger

    scheduler.add_job(
        functools.partial(_catch_up_weekly_run, scan_fn, not_before),
        DateTrigger(run_date=run_at),
        id=_CATCH_UP_JOB,
        replace_existing=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
    )


def _catch_up_weekly_run(scan_fn: Callable[[], None], not_before: datetime) -> None:
    """Run the weekly scan, with its picks and mail, when the last one due did not finish.

    It is the weekly job's own *scan_fn*, so it keeps to the same settings. When the run is owed
    but it is before *not_before* or night, this job puts itself off and looks again then.
    """
    with _scheduler_lock:
        scheduler = _scheduler
        weekly = scheduler.get_job("weekly_scan") if scheduler is not None else None
    if weekly is None:
        return
    now = datetime.now(UTC)
    due = _missed_weekly_run(_open_db_for_job(), weekly.trigger, now)
    if due is None:
        return
    at = _in_the_day(max(now, not_before), weekly.trigger.timezone)
    if at > now:
        logger.info("The weekly run due %s did not finish; it runs at %s", due, at)
        with _scheduler_lock:
            if _scheduler is scheduler:
                _add_catch_up_job(scheduler, scan_fn, at, not_before)
        return
    logger.info("Running the weekly run due %s, which did not finish", due)
    scan_fn()


#: The executor of the jobs that run every minute; see ``start_scheduler``.
_FAST_EXECUTOR = "fast"
_DISKS_EXECUTOR = "disks"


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


def _add_disks_job(scheduler: BackgroundScheduler, disks_fn: Callable[[], None]) -> None:
    scheduler.add_job(
        disks_fn,
        trigger=_minutely_from(_DISKS_OFFSET),
        id="disks",
        # A thread of its own: a disk that sleeps or is measured holds up no other job.
        executor=_DISKS_EXECUTOR,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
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
            # Records the new schedule, so that no run of it already past counts as missed.
            now = datetime.now(UTC)
            _add_catch_up_job(running, scan_fn, now, not_before=now)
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

    from mediaman.domain.ai.budget import paused_until
    from mediaman.domain.ai.client import OpenAIUnavailable
    from mediaman.domain.ai.picks.personal import refresh_people
    from mediaman.domain.library.metadata.build import build_plex_from_db
    from mediaman.platform.db import is_scan_running
    from mediaman.platform.http import SSRFRefused
    from mediaman.shared.settings_reader import ConfigDecryptError, get_bool_setting
    from mediaman.shared.time import now_utc

    if not get_bool_setting(conn, "suggestions_enabled", default=True) or is_scan_running():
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


def _look_for_silence(conn: sqlite3.Connection, secret_key: str) -> None:
    """Note whether NZBGet, Plex and the indexers answer (``engine.on_fire``), and mail the
    admins about a fire that has lasted."""
    from mediaman.domain.engine import current, on_fire
    from mediaman.domain.engine.api import EngineError
    from mediaman.domain.mail.on_fire import mail_on_fire
    from mediaman.shared.time import now_utc

    try:
        found = current.engine().health().found
    except EngineError:
        found = None
    on_fire.look(conn, secret_key, found, now_utc())
    mail_on_fire(conn, secret_key, found, now_utc())


def _look_for_plex(conn: sqlite3.Connection, secret_key: str) -> None:
    from mediaman.domain.engine import on_fire
    from mediaman.shared.time import now_utc

    on_fire.look_for_plex(conn, secret_key, now_utc())


def _sweep_expired(conn: sqlite3.Connection) -> None:
    """Delete the expired OAuth rows and used download links."""
    from mediaman.domain.auth.oauth.store import sweep as sweep_oauth
    from mediaman.shared.time import now_utc
    from mediaman.web.repository.download import purge_expired_download_tokens

    sweep_oauth(conn)
    # An hour's grace: a press checked just before its link expired may not have claimed it yet.
    purge_expired_download_tokens(conn, now_iso=(now_utc() - timedelta(hours=1)).isoformat())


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
    from apscheduler.triggers.interval import IntervalTrigger

    from mediaman.domain.downloads.request_updates import mail_request_updates
    from mediaman.domain.library.catalog import fill_title_meta
    from mediaman.domain.library.plex_link.sync import read_plays
    from mediaman.domain.mail.ai_budget import mail_budget_levels
    from mediaman.domain.mail.indexer_expiry import mail_expiring_indexers
    from mediaman.domain.media_actions.swap import look_again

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
        lambda: _sweep_expired(_open_db_for_job()),
        IntervalTrigger(minutes=10),
        id="sweep_expired",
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
    # For the hours without an answer to count while no page is open.
    scheduler.add_job(
        lambda: _look_for_silence(_open_db_for_job(), secret_key),
        IntervalTrigger(minutes=30),
        id="look_for_silence",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
    )
    # Asks nobody while Plex answered last.
    scheduler.add_job(
        lambda: _look_for_plex(_open_db_for_job(), secret_key),
        IntervalTrigger(minutes=3),
        id="look_for_plex",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
    )
    # "Still looking" and "couldn't find it", to those waiting on a title not found yet.
    scheduler.add_job(
        lambda: mail_request_updates(_open_db_for_job(), secret_key),
        IntervalTrigger(hours=1),
        id="mail_request_updates",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
        next_run_time=datetime.now(UTC) + _SOON_AFTER_A_START,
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
        next_run_time=datetime.now(UTC) + _SOON_AFTER_A_START,
    )
    # Admins are mailed before an indexer expires. Once soon after a start too, for a morning
    # the server was off.
    scheduler.add_job(
        lambda: mail_expiring_indexers(_open_db_for_job(), secret_key),
        CronTrigger(hour=_EXPIRY_MAIL_HOUR, timezone=timezone),
        id="indexer_expiry_mail",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=_DEFAULT_MISFIRE_GRACE_SECONDS,
        next_run_time=datetime.now(UTC) + _SOON_AFTER_A_START,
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
    disks_fn: Callable[[], None] | None = None,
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
        secret_key: Application secret used to decrypt the stored settings the
            jobs read.
        ratings_fn: Optional job run every 10 minutes with a job DB connection and
            whether the scheduler has stopped; it fills the ratings cache.
        evict_fn: Optional zero-argument callable run every minute: the evictor's pass.
        disks_fn: Optional zero-argument callable run every minute: what the disks need.

    Returns:
        The running BackgroundScheduler instance.

    Notes:
        Every job is registered with ``misfire_grace_time``. Without it
        APScheduler silently *drops* fires that are more than a few
        seconds late. The jobs are held in memory, so a restart forgets
        what was due; only the weekly scan is caught up (see
        _catch_up_weekly_run).
    """
    # rationale: every job must be registered inside one ``_scheduler_lock``
    # acquisition — the ``_register_*`` helpers are invoked while the lock is
    # still held so there is never a window where only some jobs exist.
    from apscheduler.events import EVENT_JOB_MISSED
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
                _DISKS_EXECUTOR: _job_executor(1, "scheduler-disks"),
            }
        )
        _scheduler.add_listener(
            functools.partial(_catch_up_a_dropped_run, _scheduler, scan_fn), EVENT_JOB_MISSED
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
        # At once, on a job thread: it records the schedule, then waits if a run is owed.
        now = datetime.now(UTC)
        _add_catch_up_job(_scheduler, scan_fn, now, not_before=now + _CATCH_UP_AFTER_A_START)
        _register_maintenance_jobs(
            _scheduler, secret_key=secret_key, ratings_fn=ratings_fn, timezone=timezone
        )
        if evict_fn is not None:
            _add_eviction_job(_scheduler, evict_fn)
        if disks_fn is not None:
            _add_disks_job(_scheduler, disks_fn)
        _scheduler.start()
        return _scheduler


def stop_scheduler() -> None:
    global _scheduler
    with _scheduler_lock:
        scheduler_to_stop = _scheduler
        _scheduler = None
    if scheduler_to_stop is not None:
        scheduler_to_stop.shutdown(wait=False)
