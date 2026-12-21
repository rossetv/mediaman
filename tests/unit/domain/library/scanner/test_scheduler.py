"""Unit tests for mediaman.domain.library.scanner.scheduler."""

from __future__ import annotations

import contextlib
import sqlite3
import threading
import time
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain.library.scanner import scheduler as _sched_module
from mediaman.domain.library.scanner.scheduler import start_scheduler, stop_scheduler


@pytest.fixture(autouse=True)
def reset_scheduler():
    """Ensure module-level _scheduler is None before and after each test."""
    _sched_module._scheduler = None
    yield
    if _sched_module._scheduler is not None:
        with contextlib.suppress(Exception):
            _sched_module._scheduler.shutdown(wait=False)
        _sched_module._scheduler = None


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_scheduler_is_running_after_start(mock_cls):
    """start_scheduler must start the scheduler and return the running instance."""
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance

    result = start_scheduler(scan_fn=lambda: None, secret_key="test")

    mock_instance.start.assert_called_once()
    assert result is mock_instance


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_start_scheduler_registers_weekly_scan(mock_cls):
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance
    scan_fn = MagicMock()

    start_scheduler(scan_fn=scan_fn, secret_key="test")

    job_calls = mock_instance.add_job.call_args_list
    ids = [c.kwargs.get("id") or (c.args[2] if len(c.args) > 2 else None) for c in job_calls]
    assert "weekly_scan" in ids


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_start_scheduler_registers_fixed_background_jobs(mock_cls):
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance

    start_scheduler(scan_fn=lambda: None, secret_key="test")

    job_ids = [c.kwargs.get("id") for c in mock_instance.add_job.call_args_list]
    assert "cleanup_recent_downloads" in job_ids
    assert "trigger_pending_searches" in job_ids
    assert "fill_title_meta" in job_ids
    assert "activity_sample" in job_ids
    assert "arr_self_care" in job_ids


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_linked_peoples_plex_plays_are_read_every_half_hour(mock_cls, monkeypatch):
    from datetime import timedelta

    from mediaman.domain.library.plex_link import sync

    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance
    job_conn = MagicMock()
    calls = []
    monkeypatch.setattr(_sched_module, "_open_db_for_job", lambda: job_conn)
    monkeypatch.setattr(sync, "read_plays", lambda conn, key, **kw: calls.append((conn, key, kw)))

    start_scheduler(scan_fn=lambda: None, secret_key="the-key")

    (job,) = [
        c for c in mock_instance.add_job.call_args_list if c.kwargs.get("id") == "read_plex_plays"
    ]
    assert job.args[1].interval == timedelta(minutes=30)
    job.args[0]()
    assert calls == [(job_conn, "the-key", {})]


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_start_scheduler_no_sync_fn_skips_library_sync(mock_cls):
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance

    start_scheduler(scan_fn=lambda: None, sync_fn=None, secret_key="test")

    job_ids = [c.kwargs.get("id") for c in mock_instance.add_job.call_args_list]
    assert "library_sync" not in job_ids


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_start_scheduler_with_sync_fn_registers_library_sync(mock_cls):
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance

    start_scheduler(
        scan_fn=lambda: None, sync_fn=lambda: None, sync_interval_minutes=15, secret_key="test"
    )

    job_ids = [c.kwargs.get("id") for c in mock_instance.add_job.call_args_list]
    assert "library_sync" in job_ids


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_stop_scheduler_shuts_down(mock_cls):
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance
    start_scheduler(scan_fn=lambda: None, secret_key="test")

    stop_scheduler()

    mock_instance.shutdown.assert_called_once_with(wait=False)
    assert _sched_module._scheduler is None


def test_reschedule_reads_the_schedule_while_holding_the_scheduler_lock():
    """A save that reads before taking the lock could apply a stale schedule after a newer one."""
    _sched_module._scheduler = MagicMock()
    lock_held_during_read = []

    def read_schedule():
        lock_held_during_read.append(_sched_module._scheduler_lock.locked())
        return _sched_module.ScanSchedule(
            scan_day="mon", hour=9, minute=0, scan_tz="UTC", sync_interval=30
        )

    applied = _sched_module.reschedule_scan_jobs(
        read_schedule,
        scan_fn=lambda: None,
        sync_fn=lambda: None,
    )

    assert applied is True
    assert lock_held_during_read == [True]


def test_stop_scheduler_noop_when_not_started():
    """stop_scheduler must not raise when no scheduler is running."""
    assert _sched_module._scheduler is None
    stop_scheduler()  # should not raise


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_module_level_scheduler_ref_is_set_after_start(mock_cls):
    """The module-level _scheduler reference must point to the live instance after start."""
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance

    start_scheduler(scan_fn=lambda: None, secret_key="test")

    assert _sched_module._scheduler is mock_instance


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_start_scheduler_called_twice_does_not_create_two_schedulers(mock_cls):
    """Calling start_scheduler a second time must return the existing instance
    and must not instantiate a second BackgroundScheduler (idempotent start)."""
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance

    first = start_scheduler(scan_fn=lambda: None, secret_key="test")
    second = start_scheduler(scan_fn=lambda: None, secret_key="test")

    assert first is second
    # BackgroundScheduler() must have been called exactly once.
    assert mock_cls.call_count == 1
    # start() must also have been called exactly once.
    mock_instance.start.assert_called_once()


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_every_job_has_misfire_grace_time(mock_cls):
    """Every registered job must specify ``misfire_grace_time``.

    Without it, APScheduler silently drops fires that are more than a few
    seconds late. Combined with ``coalesce=True`` a long restart could
    erase a missed weekly scan entirely.
    """
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance

    start_scheduler(
        scan_fn=lambda: None,
        sync_fn=lambda: None,
        sync_interval_minutes=15,
        secret_key="test",
    )

    for call in mock_instance.add_job.call_args_list:
        job_id = call.kwargs.get("id")
        grace = call.kwargs.get("misfire_grace_time")
        assert grace is not None, f"job {job_id!r} is missing misfire_grace_time"
        assert grace > 0, f"job {job_id!r} has non-positive misfire_grace_time={grace}"


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_stop_scheduler_closes_tracked_db_connections(mock_cls):
    """``stop_scheduler`` must close every connection opened by job lambdas.

    Regression: ``cleanup_recent_downloads`` and
    ``trigger_pending_searches`` lambdas open a thread-local DB
    connection on first fire, and previously nothing closed them at
    shutdown — every reload leaked file descriptors and write
    transactions.
    """
    from unittest.mock import MagicMock as _MM

    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance

    start_scheduler(scan_fn=lambda: None, secret_key="test")

    # Simulate two background jobs each having opened a DB connection.
    fake_conn_a = _MM()
    fake_conn_b = _MM()
    with _sched_module._scheduler_connections_lock:
        _sched_module._scheduler_connections.append(fake_conn_a)
        _sched_module._scheduler_connections.append(fake_conn_b)

    stop_scheduler()

    # Both must have been closed.
    fake_conn_a.close.assert_called_once_with()
    fake_conn_b.close.assert_called_once_with()
    # And the registry should be empty so a subsequent shutdown is a no-op.
    with _sched_module._scheduler_connections_lock:
        assert _sched_module._scheduler_connections == []


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_stop_scheduler_continues_if_one_close_raises(mock_cls):
    """A failure closing one connection must not block the rest from closing."""
    from unittest.mock import MagicMock as _MM

    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance

    start_scheduler(scan_fn=lambda: None, secret_key="test")

    bad_conn = _MM()
    bad_conn.close.side_effect = RuntimeError("nope")
    good_conn = _MM()
    with _sched_module._scheduler_connections_lock:
        _sched_module._scheduler_connections.append(bad_conn)
        _sched_module._scheduler_connections.append(good_conn)

    stop_scheduler()

    bad_conn.close.assert_called_once_with()
    good_conn.close.assert_called_once_with()


class TestResolveBindHost:
    """MEDIAMAN_BIND_HOST controls the uvicorn bind address."""

    def test_defaults_to_localhost(self, monkeypatch):
        monkeypatch.delenv("MEDIAMAN_BIND_HOST", raising=False)
        from mediaman.main import _resolve_bind_host

        assert _resolve_bind_host() == "127.0.0.1"

    def test_respects_env_override(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_BIND_HOST", "0.0.0.0")
        from mediaman.main import _resolve_bind_host

        assert _resolve_bind_host() == "0.0.0.0"

    def test_empty_env_falls_back_to_localhost(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_BIND_HOST", "")
        from mediaman.main import _resolve_bind_host

        assert _resolve_bind_host() == "127.0.0.1"


class TestEnforceSingleWorker:
    """Refuse to start with WORKERS > 1 in any of the env vars
    that uvicorn (or our launchers) might respect."""

    def test_no_env_var_is_a_noop(self, monkeypatch, caplog):
        from mediaman.bootstrap.validators import enforce_single_worker

        for var in ("MEDIAMAN_WORKERS", "UVICORN_WORKERS", "WORKERS"):
            monkeypatch.delenv(var, raising=False)

        with caplog.at_level("WARNING", logger="mediaman.bootstrap.validators"):
            enforce_single_worker()

        assert caplog.records == []

    def test_workers_equals_one_is_allowed(self, monkeypatch, caplog):
        from mediaman.bootstrap.validators import enforce_single_worker

        for var in ("MEDIAMAN_WORKERS", "UVICORN_WORKERS", "WORKERS"):
            monkeypatch.setenv(var, "1")

        with caplog.at_level("WARNING", logger="mediaman.bootstrap.validators"):
            enforce_single_worker()

        assert caplog.records == []

    def test_workers_greater_than_one_raises(self, monkeypatch):
        from mediaman.bootstrap.validators import enforce_single_worker

        for var in ("MEDIAMAN_WORKERS", "UVICORN_WORKERS", "WORKERS"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("MEDIAMAN_WORKERS", "2")
        with pytest.raises(RuntimeError, match="single worker"):
            enforce_single_worker()

    def test_uvicorn_workers_greater_than_one_raises(self, monkeypatch):
        from mediaman.bootstrap.validators import enforce_single_worker

        for var in ("MEDIAMAN_WORKERS", "UVICORN_WORKERS", "WORKERS"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("UVICORN_WORKERS", "4")
        with pytest.raises(RuntimeError, match="single worker"):
            enforce_single_worker()

    def test_legacy_workers_var_greater_than_one_raises(self, monkeypatch):
        from mediaman.bootstrap.validators import enforce_single_worker

        for var in ("MEDIAMAN_WORKERS", "UVICORN_WORKERS", "WORKERS"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("WORKERS", "8")
        with pytest.raises(RuntimeError, match="single worker"):
            enforce_single_worker()

    def test_invalid_workers_value_is_ignored(self, monkeypatch, caplog):
        """A non-numeric value is treated as unset rather than crashing, and is warned about."""
        from mediaman.bootstrap.validators import enforce_single_worker

        for var in ("MEDIAMAN_WORKERS", "UVICORN_WORKERS", "WORKERS"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("MEDIAMAN_WORKERS", "not-a-number")

        with caplog.at_level("WARNING", logger="mediaman.bootstrap.validators"):
            enforce_single_worker()

        assert [r.levelname for r in caplog.records] == ["WARNING"]
        assert "MEDIAMAN_WORKERS" in caplog.text
        assert "not-a-number" in caplog.text

    def test_an_invalid_value_does_not_hide_a_later_variable_asking_for_more(self, monkeypatch):
        from mediaman.bootstrap.validators import enforce_single_worker

        monkeypatch.setenv("MEDIAMAN_WORKERS", "not-a-number")
        monkeypatch.setenv("UVICORN_WORKERS", "1")
        monkeypatch.setenv("WORKERS", "3")

        with pytest.raises(RuntimeError, match="WORKERS=3"):
            enforce_single_worker()


class TestConfigBindHostUnsetMeansResolve:
    """When MEDIAMAN_BIND_HOST is unset, load_config() leaves
    bind_host empty so cli_main can defer to _resolve_bind_host()."""

    def test_unset_env_yields_empty_bind_host(self, monkeypatch):
        from mediaman.config import load_config

        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "0123456789abcdef" * 4)
        monkeypatch.delenv("MEDIAMAN_BIND_HOST", raising=False)
        cfg = load_config()
        assert cfg.bind_host == ""

    def test_explicit_env_is_preserved(self, monkeypatch):
        from mediaman.config import load_config

        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "0123456789abcdef" * 4)
        monkeypatch.setenv("MEDIAMAN_BIND_HOST", "10.0.0.1")
        cfg = load_config()
        assert cfg.bind_host == "10.0.0.1"


class TestValidateScanTime:
    """``scan_time`` must be validated as a proper HH:MM 24-hour time."""

    def test_valid_times_parse_correctly(self):
        from mediaman.bootstrap.validators import validate_scan_time as _validate_scan_time

        assert _validate_scan_time("09:00") == (9, 0)
        assert _validate_scan_time("00:00") == (0, 0)
        assert _validate_scan_time("23:59") == (23, 59)
        assert _validate_scan_time("12:30") == (12, 30)

    def test_rejects_invalid_hour(self):
        from mediaman.bootstrap.validators import validate_scan_time as _validate_scan_time

        with pytest.raises(ValueError):
            _validate_scan_time("25:00")

    def test_rejects_invalid_minute(self):
        from mediaman.bootstrap.validators import validate_scan_time as _validate_scan_time

        with pytest.raises(ValueError):
            _validate_scan_time("09:60")

    def test_rejects_wrong_format(self):
        from mediaman.bootstrap.validators import validate_scan_time as _validate_scan_time

        with pytest.raises(ValueError):
            _validate_scan_time("9:00")

    def test_rejects_garbage_input(self):
        from mediaman.bootstrap.validators import validate_scan_time as _validate_scan_time

        with pytest.raises(ValueError):
            _validate_scan_time("not-a-time")

    def test_rejects_24_00(self):
        """24:00 is not a valid 24-hour clock time."""
        from mediaman.bootstrap.validators import validate_scan_time as _validate_scan_time

        with pytest.raises(ValueError):
            _validate_scan_time("24:00")


def test_the_title_fill_works_while_the_scheduler_runs_and_not_after(conn, monkeypatch, tmp_path):
    from mediaman.domain.library.catalog import _title_meta
    from mediaman.domain.library.metadata.tmdb import TmdbClient
    from mediaman.platform.db import set_connection
    from mediaman.platform.storage import disk_cache
    from tests.helpers.factories import insert_media_item, insert_settings

    disk_cache.init(tmp_path)
    set_connection(conn)
    monkeypatch.setattr(_title_meta, "_resume_at", 0.0)
    monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: TmdbClient("token"))
    monkeypatch.setattr(TmdbClient, "_get", lambda *_a, **_k: {"title": "A film"})
    insert_settings(conn, plex_libraries='["1"]')
    insert_media_item(conn, id="1", plex_rating_key="1", title="A film")
    conn.execute("UPDATE media_items SET tmdb_id = 1")
    conn.commit()
    job = start_scheduler(scan_fn=lambda: None, secret_key="test").get_job("fill_title_meta").func

    job()
    filled = conn.execute("SELECT COUNT(*) FROM title_meta").fetchone()[0]
    conn.execute("DELETE FROM title_meta")
    conn.commit()
    monkeypatch.setattr(_sched_module, "_close_tracked_connections", lambda: None)
    stop_scheduler()
    job()

    assert (filled, conn.execute("SELECT COUNT(*) FROM title_meta").fetchone()[0]) == (1, 0)
    _sched_module._scheduler_connections.clear()


def test_a_connection_used_by_many_jobs_is_tracked_once(monkeypatch):
    monkeypatch.setattr(_sched_module, "_scheduler_connections", [])
    conn = MagicMock()

    _sched_module._track_connection(conn)
    _sched_module._track_connection(conn)

    assert _sched_module._scheduler_connections == [conn]


def test_stopping_leaves_a_connection_to_its_thread_without_an_error(monkeypatch, caplog):
    made = []
    thread = threading.Thread(target=lambda: made.append(sqlite3.connect(":memory:")))
    thread.start()
    thread.join()
    monkeypatch.setattr(_sched_module, "_scheduler_connections", made)

    _sched_module._close_tracked_connections()

    assert [r for r in caplog.records if r.levelname == "ERROR"] == []


def test_the_ratings_warm_runs_with_a_job_connection_while_the_scheduler_runs(monkeypatch):
    conn = MagicMock()
    monkeypatch.setattr(_sched_module, "_open_db_for_job", lambda: conn)
    runs: list[tuple[object, bool]] = []
    job = start_scheduler(
        scan_fn=lambda: None,
        secret_key="test",
        ratings_fn=lambda c, stopped: runs.append((c, stopped())),
    ).get_job("warm_ratings")

    job.func()
    monkeypatch.setattr(_sched_module, "_close_tracked_connections", lambda: None)
    stop_scheduler()
    job.func()

    assert runs == [(conn, False), (conn, True)]


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_the_hourly_searches_first_run_minutes_after_a_start_not_an_hour(mock_cls):
    from datetime import UTC, datetime, timedelta

    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance
    start_scheduler(scan_fn=lambda: None, secret_key="test")
    (call,) = [
        c
        for c in mock_instance.add_job.call_args_list
        if c.kwargs.get("id") == "trigger_pending_searches"
    ]
    first = call.kwargs["next_run_time"] - datetime.now(UTC)
    assert timedelta(minutes=1) < first <= timedelta(minutes=3)
    assert call.kwargs["max_instances"] == 1 and call.kwargs["coalesce"] is True


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_the_search_throttle_reaper_first_runs_minutes_after_a_start_not_a_day(mock_cls):
    from datetime import UTC, datetime, timedelta

    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance
    start_scheduler(scan_fn=lambda: None, secret_key="test")
    (call,) = [
        c
        for c in mock_instance.add_job.call_args_list
        if c.kwargs.get("id") == "reconcile_stranded_throttle"
    ]
    assert call.kwargs["next_run_time"] - datetime.now(UTC) <= timedelta(minutes=3)


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_swaps_are_looked_at_again_daily_from_an_hour_after_a_start(mock_cls, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from mediaman.domain.acquisition import swap

    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance
    job_conn = MagicMock()
    looks = []
    monkeypatch.setattr(_sched_module, "_open_db_for_job", lambda: job_conn)
    monkeypatch.setattr(swap, "look_again", lambda conn, key: looks.append((conn, key)))

    start_scheduler(scan_fn=lambda: None, secret_key="the-key")

    (job,) = [
        c for c in mock_instance.add_job.call_args_list if c.kwargs.get("id") == "title_swaps_daily"
    ]
    assert job.args[1].interval == timedelta(hours=24)
    first = job.kwargs["next_run_time"] - datetime.now(UTC)
    assert timedelta(minutes=59) < first <= timedelta(hours=1)
    assert job.kwargs["max_instances"] == 1 and job.kwargs["coalesce"] is True
    job.args[0]()
    assert looks == [(job_conn, "the-key")]


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_stale_dry_run_copies_are_swept_once_soon_after_a_start(mock_cls, monkeypatch, tmp_path):
    import os
    import sqlite3
    import time
    from datetime import UTC, datetime, timedelta

    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance
    db = tmp_path / "mediaman.db"
    job_conn = sqlite3.connect(db)
    monkeypatch.setattr(_sched_module, "_open_db_for_job", lambda: job_conn)
    stale = tmp_path / ".migrate-dry-run-old.db"
    fresh = tmp_path / ".migrate-dry-run-new.db"
    for copy in (stale, fresh):
        copy.write_bytes(b"x")
    long_ago = time.time() - 7200
    os.utime(stale, (long_ago, long_ago))

    start_scheduler(scan_fn=lambda: None, secret_key="test")

    (job,) = [
        c
        for c in mock_instance.add_job.call_args_list
        if c.kwargs.get("id") == "remove_stale_dry_run_copies"
    ]
    assert timedelta(0) < job.args[1].run_date - datetime.now(UTC) <= timedelta(minutes=3)
    job.args[0]()
    job_conn.close()
    assert not stale.exists() and fresh.exists()


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_the_evictor_runs_every_minute_one_pass_at_a_time(mock_cls):
    from datetime import timedelta

    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance
    evict = MagicMock()

    start_scheduler(scan_fn=lambda: None, secret_key="test", evict_fn=evict)

    (job,) = [c for c in mock_instance.add_job.call_args_list if c.kwargs.get("id") == "eviction"]
    assert job.args[0] is evict
    assert job.kwargs["trigger"].interval == timedelta(minutes=1)
    assert job.kwargs["max_instances"] == 1 and job.kwargs["coalesce"] is True
    assert job.kwargs["misfire_grace_time"] <= 60


def test_the_jobs_that_run_every_minute_have_an_executor_the_long_jobs_cannot_fill():
    scheduler = start_scheduler(scan_fn=lambda: None, secret_key="test", evict_fn=lambda: None)

    executors = {job.id: job.executor for job in scheduler.get_jobs()}

    assert {i for i, name in executors.items() if name == "fast"} == {
        "eviction",
        "activity_sample",
        "fill_title_meta",
    }
    assert scheduler._lookup_executor("fast")._pool._max_workers == 2
    assert scheduler._lookup_executor("default")._pool._max_workers == 4


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_sync_eviction_and_the_title_fill_do_not_start_in_the_same_second(mock_cls):
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance
    start_scheduler(scan_fn=lambda: None, secret_key="test", evict_fn=MagicMock())

    calls = {c.kwargs["id"]: c for c in mock_instance.add_job.call_args_list if "id" in c.kwargs}
    evict = calls["eviction"].kwargs["trigger"]
    fill = calls["fill_title_meta"].args[1]
    assert evict.interval == fill.interval == timedelta(minutes=1)
    assert evict.start_date != fill.start_date
    assert abs((fill.start_date - evict.start_date).total_seconds()) >= 10


def _with_upgrade(monkeypatch, run_upgrade):
    import sys
    import types

    module = types.ModuleType("mediaman.domain.eviction.upgrade")
    module.run_upgrade = run_upgrade  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mediaman.domain.eviction.upgrade", module)


def test_eviction_starts_once_the_setup_is_carried_over_and_stopped_disks_stay_stopped(
    conn, monkeypatch
):
    from mediaman.bootstrap.scan_jobs import _prepare_eviction_at_boot

    upgraded = []
    _with_upgrade(monkeypatch, upgraded.append)
    conn.execute("INSERT INTO eviction_notices (disk_key, kind) VALUES ('/m', 'stopped')")
    conn.commit()

    assert _prepare_eviction_at_boot(conn) is True
    assert upgraded == [conn]
    assert [r[0] for r in conn.execute("SELECT kind FROM eviction_notices")] == ["stopped"]


def test_no_eviction_runs_when_the_setup_could_not_be_carried_over(conn, monkeypatch):
    from mediaman.bootstrap.scan_jobs import _prepare_eviction_at_boot

    def fails(conn):
        raise sqlite3.OperationalError("database is locked")

    _with_upgrade(monkeypatch, fails)

    assert _prepare_eviction_at_boot(conn) is False


def test_the_library_sync_is_brought_forward_once_a_couple_of_minutes(monkeypatch):
    from unittest.mock import MagicMock

    from mediaman.domain.library.scanner import scheduler

    job = MagicMock()
    running = MagicMock()
    running.get_job.return_value = job
    monkeypatch.setattr(scheduler, "_scheduler", running)
    monkeypatch.setattr(scheduler, "_synced_ahead_at", None)

    assert scheduler.bring_library_sync_forward() is True
    assert scheduler.bring_library_sync_forward() is False

    running.get_job.assert_called_with("library_sync")
    job.modify.assert_called_once()


def test_nothing_is_brought_forward_where_no_sync_is_scheduled(monkeypatch):
    from mediaman.domain.library.scanner import scheduler

    monkeypatch.setattr(scheduler, "_scheduler", None)
    monkeypatch.setattr(scheduler, "_synced_ahead_at", None)

    assert scheduler.bring_library_sync_forward() is False


def test_picks_asked_for_while_picks_are_being_made_are_made_after_them(monkeypatch):
    import functools
    import threading

    from apscheduler.schedulers.background import BackgroundScheduler

    from mediaman.domain.library.scanner import scheduler

    runs: list[int] = []
    first_in, let_go, second_done = threading.Event(), threading.Event(), threading.Event()

    def picks(conn, key):
        runs.append(len(runs))
        if len(runs) == 1:
            first_in.set()
            let_go.wait(5)
        else:
            second_done.set()
        return 0

    monkeypatch.setattr(scheduler, "make_daily_picks", picks)
    monkeypatch.setattr(scheduler, "_open_db_for_job", lambda: None)
    monkeypatch.setattr(scheduler, "_picks_soon", functools.partial(scheduler._picks_in_turn, "k"))
    running = BackgroundScheduler()
    running.start()
    monkeypatch.setattr(scheduler, "_scheduler", running)
    try:
        assert scheduler.make_picks_soon() is True
        assert first_in.wait(5)
        assert scheduler.make_picks_soon() is True
        # Waits its turn behind the first.
        assert not second_done.is_set()
        let_go.set()
        assert second_done.wait(5)
        assert runs == [0, 1]
    finally:
        let_go.set()
        # Stopping while the scheduler thread is still clearing away a job it has just
        # started makes that thread raise, so let it finish first.
        deadline = time.monotonic() + 5
        while running.get_job("picks_soon") is not None and time.monotonic() < deadline:
            time.sleep(0.005)
        running.shutdown(wait=True)


def test_no_picks_are_asked_for_where_no_scheduler_runs(monkeypatch):
    from mediaman.domain.library.scanner import scheduler

    monkeypatch.setattr(scheduler, "_scheduler", None)
    assert scheduler.make_picks_soon() is False


def test_the_activity_history_is_sampled_every_minute_and_every_step_while_the_tab_is_open(
    monkeypatch,
):
    from mediaman.domain.library import activity
    from mediaman.domain.library.activity import history

    monkeypatch.setattr(activity, "_watched_until", 0.0)
    start_scheduler(scan_fn=lambda: None, secret_key="test")
    idle = _live_job().trigger.interval.total_seconds()

    _sched_module.watch_activity()
    watched = _live_job().trigger.interval.total_seconds()

    monkeypatch.setattr(activity, "_watched_until", 0.0)  # the tab was closed a while ago
    _sched_module._follow_activity_cadence()
    closed = _live_job().trigger.interval.total_seconds()

    assert (idle, watched, closed) == (history.IDLE_STEP, history.STEP, history.IDLE_STEP)


def _live_job():
    return _sched_module._scheduler.get_job("activity_sample")
