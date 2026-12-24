"""Tests for mediaman.bootstrap.scheduling.

The module is mostly wiring/glue, so we test:
- _validate_scan_time: pure function, easy to exhaustively check.
- bootstrap_scheduling: pass fake collaborators and verify start_scheduler
  is called with the correct arguments parsed from DB settings.
"""

from __future__ import annotations

import pytest

from mediaman.bootstrap.validators import (
    validate_scan_day as _validate_scan_day,
)
from mediaman.bootstrap.validators import (
    validate_scan_time as _validate_scan_time,
)
from mediaman.bootstrap.validators import (
    validate_scan_timezone as _validate_scan_timezone,
)
from mediaman.bootstrap.validators import (
    validate_sync_interval as _validate_sync_interval,
)
from tests.helpers.opened_dbs import close_opened_dbs  # noqa: F401


class TestValidateScanTime:
    def test_valid_midnight(self):
        assert _validate_scan_time("00:00") == (0, 0)

    def test_valid_noon(self):
        assert _validate_scan_time("12:00") == (12, 0)

    def test_valid_last_minute_of_day(self):
        assert _validate_scan_time("23:59") == (23, 59)

    def test_valid_leading_zero(self):
        assert _validate_scan_time("09:05") == (9, 5)

    def test_invalid_missing_colon_raises(self):
        with pytest.raises(ValueError, match="HH:MM"):
            _validate_scan_time("0900")

    def test_invalid_hour_too_high_raises(self):
        with pytest.raises(ValueError):
            _validate_scan_time("25:00")

    def test_invalid_minute_too_high_raises(self):
        with pytest.raises(ValueError):
            _validate_scan_time("12:60")

    def test_invalid_empty_string_raises(self):
        with pytest.raises(ValueError):
            _validate_scan_time("")

    def test_invalid_letters_raise(self):
        with pytest.raises(ValueError):
            _validate_scan_time("ab:cd")

    def test_invalid_single_digit_hour_raises(self):
        # "9:00" has no leading zero — must fail the regex.
        with pytest.raises(ValueError):
            _validate_scan_time("9:00")


class TestBootstrapScheduling:
    """Verify the scheduling bootstrap calls start_scheduler with the
    settings values it reads from the DB."""

    def _make_app(self, db_path):
        """Return a minimal FastAPI-shaped stub with app.state.db."""
        from mediaman.platform.db import init_db

        class _State:
            pass

        class _App:
            state = _State()

        app = _App()
        app.state.db = init_db(str(db_path))
        app.state.canary_ok = True
        return app

    def _make_config(self):
        class _Config:
            secret_key = "0123456789abcdef" * 4  # 64 hex chars

        return _Config()

    def test_returns_true_on_success(self, db_path, monkeypatch):
        app = self._make_app(db_path)
        calls = {}

        def fake_start_scheduler(**kwargs):
            calls.update(kwargs)

        monkeypatch.setattr(
            "mediaman.bootstrap.scan_jobs.start_scheduler",
            fake_start_scheduler,
            raising=False,
        )
        # Patch the import inside the module namespace.
        import mediaman.domain.library.scanner.scheduler as _sched

        monkeypatch.setattr(_sched, "start_scheduler", fake_start_scheduler)

        from mediaman.bootstrap.scan_jobs import bootstrap_scheduling

        result = bootstrap_scheduling(app, self._make_config())
        assert result is True

    def test_passes_correct_hour_and_minute_to_scheduler(self, db_path, monkeypatch):
        app = self._make_app(db_path)
        # Override the scan_time setting in DB.
        app.state.db.execute(
            "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) "
            "VALUES ('scan_time', '14:30', 0, '2026-01-01')"
        )
        app.state.db.commit()

        captured = {}

        def fake_start(**kwargs):
            captured.update(kwargs)

        import mediaman.domain.library.scanner.scheduler as _sched

        monkeypatch.setattr(_sched, "start_scheduler", fake_start)

        from mediaman.bootstrap.scan_jobs import bootstrap_scheduling

        bootstrap_scheduling(app, self._make_config())
        assert captured.get("hour") == 14
        assert captured.get("minute") == 30

    def test_disabled_library_sync_still_starts_the_scheduler(self, db_path, monkeypatch):
        app = self._make_app(db_path)
        app.state.db.execute(
            "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) "
            "VALUES ('library_sync_interval', '0', 0, '2026-01-01')"
        )
        app.state.db.commit()

        captured = {}
        import mediaman.domain.library.scanner.scheduler as _sched

        monkeypatch.setattr(_sched, "start_scheduler", lambda **kw: captured.update(kw))

        from mediaman.bootstrap.scan_jobs import bootstrap_scheduling

        assert bootstrap_scheduling(app, self._make_config()) is True
        assert app.state.scheduler_healthy is True
        assert captured["sync_interval_minutes"] == 0

    def test_returns_false_when_canary_fails(self, db_path, monkeypatch):
        app = self._make_app(db_path)
        app.state.canary_ok = False

        from mediaman.bootstrap.scan_jobs import bootstrap_scheduling

        result = bootstrap_scheduling(app, self._make_config())
        assert result is False

    def test_returns_false_on_invalid_scan_time_in_db(self, db_path, monkeypatch):
        app = self._make_app(db_path)
        app.state.db.execute(
            "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) "
            "VALUES ('scan_time', 'not-a-time', 0, '2026-01-01')"
        )
        app.state.db.commit()

        from mediaman.bootstrap.scan_jobs import bootstrap_scheduling

        # Invalid scan_time must not blow up the app — bootstrap catches it and returns False.
        result = bootstrap_scheduling(app, self._make_config())
        assert result is False

    def test_failure_records_scheduler_error_for_readyz(self, db_path):
        """The /readyz body needs the *why*."""
        app = self._make_app(db_path)
        app.state.canary_ok = False

        from mediaman.bootstrap.scan_jobs import bootstrap_scheduling

        result = bootstrap_scheduling(app, self._make_config())
        assert result is False
        assert app.state.scheduler_error is not None
        assert "AES canary" in app.state.scheduler_error

    def test_logger_exception_used_on_failure(self, db_path, monkeypatch, caplog):
        """Failures must include the traceback.

        The logger has to be ``exception``-level so the traceback is
        attached to the record; without it operators get the message
        only and have to reproduce the boot to debug.
        """
        import logging

        app = self._make_app(db_path)
        app.state.canary_ok = False

        from mediaman.bootstrap.scan_jobs import bootstrap_scheduling

        with caplog.at_level(logging.ERROR, logger="mediaman"):
            bootstrap_scheduling(app, self._make_config())

        # ``logger.exception`` logs at ERROR level and attaches exc_info;
        # the latter is the property the audit cares about.
        record = next(
            (r for r in caplog.records if "scheduler" in r.getMessage().lower()),
            None,
        )
        assert record is not None
        assert record.exc_info is not None


class TestShutdownScheduling:
    """Bounded wait so SIGTERM unblocks."""

    def test_shutdown_returns_within_bounded_time(self, monkeypatch):
        """Even if ``stop_scheduler`` hangs, shutdown_scheduling returns."""
        import time

        # A fake stop_scheduler that ignores the wait. shutdown_scheduling
        # should still return — abandoning the worker — within the bounded
        # timeout, not block forever.
        def slow_stop():
            import threading

            # Block without consuming real wall-clock time at the test's
            # expense.  The production code's bounded join(timeout=0.2)
            # will return; this thread exits after 10 s at the latest so
            # it does not leak across the entire test session.
            threading.Event().wait(timeout=10)

        import mediaman.domain.library.scanner.scheduler as _sched

        monkeypatch.setattr(_sched, "stop_scheduler", slow_stop)

        # Squash the timeout for the test so we don't actually wait 30s.
        import mediaman.bootstrap.scan_jobs as _boot

        monkeypatch.setattr(_boot, "_SHUTDOWN_TIMEOUT_SECONDS", 0.2)

        from mediaman.bootstrap.scan_jobs import shutdown_scheduling

        start = time.monotonic()
        shutdown_scheduling()
        elapsed = time.monotonic() - start
        # 0.2s timeout + thread overhead — must be << the 60s slow_stop.
        assert elapsed < 5.0


class TestReadyzFailClosed:
    """/readyz canary default must be fail-closed (False, not True)."""

    def _make_readyz_app(self):
        """Build a minimal app with the /readyz probe registered."""
        from fastapi import FastAPI

        from mediaman.app import _register_probes

        app = FastAPI()
        _register_probes(app)
        return app

    def test_readyz_fails_closed_when_canary_unset(self):
        """When canary_ok is unset, /readyz fails closed (503).

        The crypto-canary state is no longer returned in the body — it would
        disclose to an unauthenticated caller whether MEDIAMAN_SECRET_KEY matches
        the canary — so it is logged for operators instead. The 503 is the
        fail-closed signal this test guards.
        """
        from fastapi.testclient import TestClient

        app = self._make_readyz_app()
        # Do NOT set app.state.canary_ok — default must be fail-closed
        app.state.scheduler_healthy = True

        client = TestClient(app, raise_server_exceptions=True)
        resp = client.get("/readyz")

        assert resp.status_code == 503
        body = resp.json()
        assert body == {"status": "not_ready"}
        # Must NOT disclose internal crypto/scheduler state to unauth callers.
        assert "crypto" not in body
        assert "scheduler" not in body

    def test_readyz_reports_ready_when_both_flags_set(self):
        """When both scheduler_healthy and canary_ok are True, /readyz returns 200."""
        from fastapi.testclient import TestClient

        app = self._make_readyz_app()
        app.state.scheduler_healthy = True
        app.state.canary_ok = True

        client = TestClient(app, raise_server_exceptions=True)
        resp = client.get("/readyz")

        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ready"

    def test_bootstrap_scheduling_refuses_when_canary_unset(self, db_path):
        """When canary_ok is not on app.state, bootstrap_scheduling must refuse (fail-closed)."""
        from mediaman.platform.db import init_db

        class _State:
            pass

        class _App:
            state = _State()

        class _Config:
            secret_key = "0123456789abcdef" * 4

        app = _App()
        app.state.db = init_db(str(db_path))
        # Deliberately do NOT set app.state.canary_ok — default must refuse

        from mediaman.bootstrap.scan_jobs import bootstrap_scheduling

        result = bootstrap_scheduling(app, _Config())
        assert result is False, (
            "bootstrap_scheduling must refuse when canary_ok is not set (fail-closed)"
        )


class TestBootstrapCryptoFailClosed:
    """Canary state must default to False, not True."""

    def test_canary_ok_starts_false_on_import_failure(self, db_path, monkeypatch):
        """An import-time exception must leave canary_ok=False."""
        from mediaman.platform.crypto.canary import bootstrap_crypto

        class _State:
            pass

        class _App:
            state = _State()

        from mediaman.platform.db import init_db

        app = _App()
        app.state.db = init_db(str(db_path))

        # Force the canary call to raise so we exercise the except path.
        def boom(*_a, **_kw):
            raise RuntimeError("synthetic failure")

        monkeypatch.setattr("mediaman.platform.crypto.is_canary_valid", boom)

        class _Cfg:
            secret_key = "0123456789abcdef" * 4
            secret_key_previous = None

        bootstrap_crypto(app, _Cfg())
        assert app.state.canary_ok is False
        # bootstrap_crypto must NOT touch scheduler_healthy; that
        # invariant belongs to bootstrap_scheduling.
        assert not hasattr(app.state, "scheduler_healthy")

    def test_canary_ok_is_true_on_happy_path(self, db_path):
        """A clean bootstrap against a valid DB must set canary_ok=True.

        Closes the coverage gap that let a stale ``from mediaman.audit
        import …`` in ``bootstrap/crypto.py`` ship: the existing
        ``test_canary_ok_starts_false_on_import_failure`` only proved
        that *one* failure mode (synthetic) ends up at the same
        observable state, so a real import-error masqueraded as
        expected behaviour. This test verifies the *success* path:
        canary_ok must actually be True after a happy bootstrap.
        """
        from mediaman.platform.crypto.canary import bootstrap_crypto
        from mediaman.platform.db import init_db

        class _State:
            pass

        class _App:
            state = _State()

        app = _App()
        app.state.db = init_db(str(db_path))

        class _Cfg:
            secret_key = "0123456789abcdef" * 4
            secret_key_previous = None

        bootstrap_crypto(app, _Cfg())
        assert app.state.canary_ok is True, (
            "bootstrap_crypto must succeed on a fresh DB with a known-good "
            "secret key; if this fails, the canary check or its imports are broken."
        )


class TestValidateScanDay:
    def test_accepts_single_day(self):
        assert _validate_scan_day("mon") == "mon"

    def test_accepts_comma_list(self):
        assert _validate_scan_day("mon,wed,fri") == "mon,wed,fri"

    def test_normalises_case_and_whitespace(self):
        assert _validate_scan_day(" Mon , WED ") == "mon,wed"

    def test_rejects_empty(self):
        with pytest.raises(ValueError):
            _validate_scan_day("")

    def test_rejects_unknown_token(self):
        with pytest.raises(ValueError, match="weekday token"):
            _validate_scan_day("moonday")

    def test_rejects_partial_match(self):
        with pytest.raises(ValueError):
            _validate_scan_day("mon,xyz,wed")


class TestValidateScanTimezone:
    def test_accepts_utc(self):
        assert _validate_scan_timezone("UTC") == "UTC"

    def test_accepts_iana(self):
        assert _validate_scan_timezone("Europe/London") == "Europe/London"

    def test_rejects_empty(self):
        with pytest.raises(ValueError):
            _validate_scan_timezone("")

    def test_rejects_made_up(self):
        with pytest.raises(ValueError):
            _validate_scan_timezone("Mars/Olympus")


class TestValidateSyncInterval:
    def test_accepts_positive_int(self):
        assert _validate_sync_interval("30") == 30

    def test_rejects_zero(self):
        with pytest.raises(ValueError):
            _validate_sync_interval("0")

    def test_rejects_negative(self):
        with pytest.raises(ValueError):
            _validate_sync_interval("-5")

    def test_rejects_garbage(self):
        with pytest.raises(ValueError):
            _validate_sync_interval("nope")

    def test_rejects_over_24_hours(self):
        with pytest.raises(ValueError):
            _validate_sync_interval("1500")


class TestReadyzLogging:
    def test_repeated_probes_log_once_per_reason_and_recovery_logs_once(self, caplog):
        import logging

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from mediaman.app import _register_probes

        app = FastAPI()
        _register_probes(app)
        app.state.scheduler_healthy = False
        app.state.canary_ok = True
        client = TestClient(app)

        def warning_count() -> int:
            return len([r for r in caplog.records if r.levelno == logging.WARNING])

        with caplog.at_level(logging.INFO, logger="mediaman"):
            for _ in range(3):
                assert client.get("/readyz").status_code == 503
            assert warning_count() == 1

            app.state.canary_ok = False
            client.get("/readyz")
            assert warning_count() == 2

            app.state.scheduler_healthy = True
            app.state.canary_ok = True
            for _ in range(3):
                resp = client.get("/readyz")
            assert resp.status_code == 200
            assert resp.json() == {"status": "ready"}
            assert len([r for r in caplog.records if "ready again" in r.getMessage()]) == 1
            assert warning_count() == 2


@pytest.mark.parametrize(
    ("summary", "ended", "said"),
    [
        ({}, "done", None),
        ({"left_out_notes": ["A was not scanned"]}, "done", "A was not scanned"),
        ({"failed_reason": "none read"}, "error", "none read"),
        ({"skipped_reason": "Plex not configured"}, "skipped", "Plex not configured"),
    ],
)
def test_a_scheduled_scan_ends_as_it_went_and_the_log_says_why(
    db_path, monkeypatch, caplog, summary, ended, said
):
    from mediaman.bootstrap import scan_jobs
    from mediaman.platform.db import init_db

    conn = init_db(str(db_path))
    monkeypatch.setattr("mediaman.platform.db.get_db", lambda: conn)
    monkeypatch.setattr(
        "mediaman.domain.library.scanner.runner.run_scan_from_db", lambda *a, **k: summary
    )

    scan_jobs._run_scheduled_scan("k")

    assert conn.execute("SELECT status FROM scan_runs").fetchone()[0] == ended
    logged = [r.getMessage() for r in caplog.records if "Scheduled scan ended" in r.getMessage()]
    assert (len(logged) == 1 and said in logged[0]) if said else logged == []


def test_the_scheduled_eviction_pass_takes_its_turn_after_a_sync_due_at_the_same_moment(
    db_path, monkeypatch
):
    import threading

    from mediaman.bootstrap import scan_jobs
    from mediaman.domain.eviction import run
    from mediaman.platform.db import init_db

    conn = init_db(str(db_path))
    monkeypatch.setattr("mediaman.platform.db.get_db", lambda: conn)
    passes: list[bool] = []
    monkeypatch.setattr(run, "_one_pass", lambda *a, **k: passes.append(True))
    # The library sync has the lock when the pass comes, and lets go shortly after.
    run.PASS_LOCK.acquire()
    threading.Timer(0.05, run.PASS_LOCK.release).start()

    scan_jobs._run_eviction_job("k")

    assert passes == [True]
    assert not run.PASS_LOCK.locked()


@pytest.mark.parametrize(("finished", "ran"), [(False, []), (True, [True])])
def test_the_scheduled_pass_deletes_nothing_until_setup_is_finished(
    db_path, monkeypatch, finished, ran
):
    from mediaman.bootstrap import scan_jobs
    from mediaman.domain.eviction import run
    from mediaman.platform.db import init_db

    conn = init_db(str(db_path))
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('amy', 'unused', 'admin', '2026')"
    )
    if finished:
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES ('setup_finished', 'true', 0, '2026')"
        )
    conn.commit()
    monkeypatch.setattr("mediaman.platform.db.get_db", lambda: conn)
    passes: list[bool] = []
    monkeypatch.setattr(run, "_one_pass", lambda *a, **k: passes.append(True))

    scan_jobs._run_eviction_job("k")

    assert passes == ran


@pytest.mark.parametrize(
    ("summary", "engine", "asked"),
    [({"synced": 1}, "on", 1), ({"synced": 1}, "off", 0), ({"skipped_reason": "x"}, "on", 0)],
    ids=["after a sync", "downloads off", "not the known server"],
)
def test_wrong_matches_in_plex_are_seen_to_after_a_library_sync(
    db_path, monkeypatch, summary, engine, asked
):
    from mediaman.bootstrap import scan_jobs
    from mediaman.platform.db import init_db

    conn = init_db(str(db_path))
    monkeypatch.setenv("MEDIAMAN_ENGINE", engine)
    monkeypatch.setattr("mediaman.platform.db.get_db", lambda: conn)
    monkeypatch.setattr(
        "mediaman.domain.library.scanner.runner.run_library_sync", lambda *a, **k: summary
    )
    seen: list[bool] = []
    monkeypatch.setattr(
        "mediaman.domain.engine.library.plex_mend.mend", lambda *a, **k: seen.append(True)
    )

    scan_jobs._run_library_sync_job("k")

    assert len(seen) == asked


def test_trouble_with_a_wrong_match_is_not_told_as_a_failed_sync(db_path, monkeypatch, caplog):
    from mediaman.bootstrap import scan_jobs
    from mediaman.platform.db import init_db

    conn = init_db(str(db_path))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr("mediaman.platform.db.get_db", lambda: conn)
    monkeypatch.setattr(
        "mediaman.domain.library.scanner.runner.run_library_sync", lambda *a, **k: {"synced": 1}
    )

    def failing(c, *args, **kwargs):
        c.execute("INSERT INTO engine_meta (key, value) VALUES ('x', 'y')")
        raise RuntimeError("boom")

    monkeypatch.setattr("mediaman.domain.engine.library.plex_mend.mend", failing)

    scan_jobs._run_library_sync_job("k")

    assert "Library sync failed" not in caplog.text
    assert "boom" in caplog.text
    assert not conn.in_transaction


class TestJobFailureReleasesWriteLock:
    @pytest.mark.parametrize("job_name", ["_run_library_sync_job", "_run_scheduled_scan"])
    def test_failed_job_leaves_no_open_write_transaction(self, db_path, monkeypatch, job_name):
        import sqlite3

        from mediaman.bootstrap import scan_jobs
        from mediaman.platform.db import init_db

        conn = init_db(str(db_path))

        def failing_job(c, *args, **kwargs):
            c.execute(
                "INSERT INTO settings (key, value, encrypted, updated_at) VALUES ('x','y',0,'t')"
            )
            raise RuntimeError("boom")

        monkeypatch.setattr("mediaman.platform.db.get_db", lambda: conn)
        monkeypatch.setattr("mediaman.domain.library.scanner.runner.run_library_sync", failing_job)
        monkeypatch.setattr("mediaman.domain.library.scanner.runner.run_scan_from_db", failing_job)

        getattr(scan_jobs, job_name)("k")

        other = sqlite3.connect(str(db_path), timeout=0.2)
        try:
            other.execute("BEGIN IMMEDIATE")
            assert other.execute("SELECT 1 FROM settings WHERE key='x'").fetchone() is None
        finally:
            other.close()


def test_failed_stuck_deletion_recovery_leaves_no_open_write_transaction(db_path, monkeypatch):
    import sqlite3

    from mediaman.bootstrap import scan_jobs
    from mediaman.platform.db import init_db

    conn = init_db(str(db_path))

    def failing_recovery(c, **kwargs):
        c.execute("INSERT INTO settings (key, value, encrypted, updated_at) VALUES ('x','y',0,'t')")
        raise RuntimeError("boom")

    monkeypatch.setattr(
        "mediaman.domain.library.scanner.deletions.recover_stuck_deletions", failing_recovery
    )
    scan_jobs._recover_stuck_deletions_at_boot(conn)

    other = sqlite3.connect(str(db_path), timeout=0.2)
    try:
        other.execute("BEGIN IMMEDIATE")
        assert other.execute("SELECT 1 FROM settings WHERE key='x'").fetchone() is None
    finally:
        other.close()


def test_at_start_the_server_is_noted_and_a_wait_for_setup_is_logged(db_path, monkeypatch, caplog):
    from mediaman.bootstrap import scan_jobs
    from mediaman.platform.db import init_db
    from tests.helpers.factories import insert_settings
    from tests.helpers.fake_plex import SERVER, FakePlex

    conn = init_db(str(db_path))
    FakePlex().install(monkeypatch)
    insert_settings(conn, plex_url=SERVER, plex_token="t")
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('amy', 'unused', 'admin', '2026')"
    )
    conn.commit()
    caplog.set_level("WARNING")

    note = scan_jobs.look_at_start(conn, str(db_path))
    note.join(5)

    noted = conn.execute("SELECT value FROM settings WHERE key = 'setup_plex_server'").fetchone()
    assert noted[0] == "srv-1"
    assert "Setup is not finished" in caplog.text


def test_no_scheduled_scan_starts_while_another_runs(db_path, monkeypatch):
    from mediaman.bootstrap import scan_jobs
    from mediaman.platform.db import init_db, start_scan_run

    conn = init_db(str(db_path))
    monkeypatch.setattr("mediaman.platform.db.get_db", lambda: conn)
    scans: list[bool] = []
    monkeypatch.setattr(
        "mediaman.domain.library.scanner.runner.run_scan_from_db",
        lambda *a, **k: scans.append(True),
    )
    start_scan_run(conn)

    scan_jobs._run_scheduled_scan("k")

    assert scans == []


def test_a_scan_that_dies_of_anything_blocks_no_later_one(db_path, monkeypatch):
    from mediaman.bootstrap import scan_jobs
    from mediaman.platform.db import init_db, is_scan_running

    class Died(BaseException):
        pass

    def die(*_a, **_k):
        raise Died

    conn = init_db(str(db_path))
    monkeypatch.setattr("mediaman.platform.db.get_db", lambda: conn)
    monkeypatch.setattr("mediaman.domain.library.scanner.runner.run_scan_from_db", die)

    with pytest.raises(Died):
        scan_jobs._run_scheduled_scan("k")

    assert not is_scan_running()
