"""A weekly run a restart lost is run soon after the next start, once, and by day.

The weekly run is due on Mondays at 09:00 UTC here.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from apscheduler.events import EVENT_JOB_MISSED, JobExecutionEvent
from apscheduler.schedulers.background import BackgroundScheduler

from mediaman.domain.library.scanner import scheduler as sched
from mediaman.platform.db import init_db, set_connection

_MONDAY = datetime(2026, 5, 11, 9, 0, tzinfo=UTC)


class _Clock(datetime):
    at = _MONDAY

    @classmethod
    def now(cls, tz=None):
        return cls.at.astimezone(tz)


class _App:
    """The scheduler over restarts, on a clock the test sets; its jobs run only when asked."""

    def __init__(self, conn):
        self.conn = conn
        self.scans: list[datetime] = []

    def _scan(self) -> None:
        self.scans.append(_Clock.at)
        self.finished(_Clock.at)

    def finished(self, at: datetime, status: str = "done") -> None:
        self.conn.execute(
            "INSERT INTO scan_runs (started_at, finished_at, status) VALUES (?, ?, ?)",
            (at.isoformat(), None if status == "running" else at.isoformat(), status),
        )
        self.conn.commit()

    def start(self, at: datetime, day: str = "mon") -> None:
        sched.stop_scheduler()
        _Clock.at = at
        sched.start_scheduler(scan_fn=self._scan, day_of_week=day, secret_key="test")
        self._run_catch_up()

    def later(self, at: datetime) -> None:
        """Run the catch-up job again at *at*, where it has put itself off until then."""
        job = sched._scheduler.get_job("catch_up_weekly_run")
        assert job.trigger.run_date <= at, f"not due until {job.trigger.run_date}"
        _Clock.at = at
        self._run_catch_up()

    def save_schedule(self, at: datetime, day: str) -> None:
        _Clock.at = at
        schedule = sched.ScanSchedule(
            scan_day=day, hour=9, minute=0, scan_tz="UTC", sync_interval=0
        )
        sched.reschedule_scan_jobs(lambda: schedule, scan_fn=self._scan, sync_fn=lambda: None)
        if sched._scheduler.get_job("catch_up_weekly_run").trigger.run_date == at:
            self._run_catch_up()  # the save asked for it at once

    def waiting(self) -> bool:
        """Whether a run is put off until later."""
        return sched._scheduler.get_job("catch_up_weekly_run").trigger.run_date > _Clock.at

    def missed(self, job_id: str) -> None:
        """Drop a run of the job as too late, as APScheduler does after its host slept."""
        event = JobExecutionEvent(EVENT_JOB_MISSED, job_id, "default", _MONDAY)
        sched._scheduler._dispatch_event(event)

    def _run_catch_up(self) -> None:
        sched._scheduler.get_job("catch_up_weekly_run").func()


@pytest.fixture
def app(db_path, monkeypatch):
    conn = init_db(str(db_path))
    set_connection(conn)
    start = BackgroundScheduler.start
    monkeypatch.setattr(BackgroundScheduler, "start", lambda self: start(self, paused=True))
    monkeypatch.setattr(sched, "datetime", _Clock)
    yield _App(conn)
    sched.stop_scheduler()


def _used_before(app: _App) -> None:
    """The app started the week before, and that Monday's run finished."""
    app.start(_MONDAY - timedelta(days=8))
    app.finished(_MONDAY - timedelta(days=7) + timedelta(minutes=5))


@pytest.mark.parametrize("left_behind", [None, "running", "error", "skipped"])
def test_a_run_lost_to_a_restart_is_run_ten_minutes_after_the_start(app, left_behind):
    _used_before(app)
    if left_behind:
        app.finished(_MONDAY, left_behind)
    back = _MONDAY + timedelta(minutes=2)

    app.start(back)
    assert app.scans == []  # nothing runs on the way up
    app.later(back + timedelta(minutes=10))

    assert app.scans == [back + timedelta(minutes=10)]


def test_a_run_missed_by_night_waits_for_the_morning(app):
    _used_before(app)

    app.start(_MONDAY + timedelta(hours=18))  # 03:00 on Tuesday
    assert app.scans == []
    app.later(_MONDAY + timedelta(days=1))

    assert app.scans == [_MONDAY + timedelta(days=1)]


def test_three_weeks_off_make_one_run_however_often_it_restarts_after(app):
    _used_before(app)
    back = _MONDAY + timedelta(days=17, hours=3)

    app.start(back)
    app.later(back + timedelta(minutes=10))
    app.start(back + timedelta(hours=1))

    assert not app.waiting()
    assert app.scans == [back + timedelta(minutes=10)]


@pytest.mark.parametrize(
    "back",
    [
        pytest.param(_MONDAY + timedelta(days=6, hours=1), id="the next run is within a day"),
        pytest.param(_MONDAY - timedelta(days=2), id="nothing was due"),
    ],
)
def test_nothing_is_caught_up(app, back):
    _used_before(app)

    app.start(back)

    assert app.scans == []
    assert not app.waiting()


def test_a_run_that_finished_is_not_run_again(app):
    _used_before(app)
    app.finished(_MONDAY + timedelta(minutes=20))

    app.start(_MONDAY + timedelta(hours=1))

    assert not app.waiting()


def test_a_first_start_with_no_record_sets_off_nothing(app):
    app.finished(_MONDAY - timedelta(days=7))  # as an older version left it

    app.start(_MONDAY + timedelta(hours=1))

    assert not app.waiting()


def test_a_new_scan_day_is_owed_only_from_when_it_was_saved(app):
    _used_before(app)
    app.finished(_MONDAY)

    app.save_schedule(_MONDAY + timedelta(days=4), "thu")  # a Friday

    assert not app.waiting()  # nothing for the Thursday just past

    back = _MONDAY + timedelta(days=10, minutes=2)  # the next Thursday
    app.start(back, day="thu")
    app.later(back + timedelta(minutes=10))

    assert app.scans == [back + timedelta(minutes=10)]


@pytest.mark.parametrize("dropped", ["weekly_scan", "catch_up_weekly_run"])
def test_a_run_the_host_slept_through_is_run_once_it_wakes(app, dropped):
    _used_before(app)
    app.start(_MONDAY - timedelta(hours=1))
    woke = _MONDAY + timedelta(hours=3)
    _Clock.at = woke
    sched._scheduler.remove_job("catch_up_weekly_run")  # it ran at the start, so it is gone

    app.missed(dropped)
    app._run_catch_up()
    assert app.scans == []  # time first for Plex to come up after the sleep
    app.later(woke + timedelta(minutes=10))

    assert app.scans == [woke + timedelta(minutes=10)]
