"""Tests for manual scan trigger and scan status API routes."""

from __future__ import annotations

import json
from datetime import UTC
from unittest.mock import patch

import pytest
import requests
from fastapi.testclient import TestClient
from plexapi.exceptions import Unauthorized

from mediaman.services.infra import ConfigDecryptError, SafeHTTPError
from mediaman.web.routes.scan import router as scan_router
from tests.helpers.factories import insert_media_item, insert_scheduled_action


@pytest.fixture(autouse=True)
def _reset_scan_trigger_limiter():
    """Reset the per-admin scan-adjacent limiters so suite ordering does
    not cause the second / third test in a class to hit the daily cap.

    Each admin action now owns a dedicated bucket, so all three must be
    reset between tests.
    """
    from mediaman.services.rate_limit.instances import SCAN_TRIGGER_LIMITER
    from mediaman.web.routes.scan import _CLEAR_SCHEDULED_LIMITER, _LIBRARY_SYNC_LIMITER

    for limiter in (SCAN_TRIGGER_LIMITER, _CLEAR_SCHEDULED_LIMITER, _LIBRARY_SYNC_LIMITER):
        limiter.reset()
    yield
    for limiter in (SCAN_TRIGGER_LIMITER, _CLEAR_SCHEDULED_LIMITER, _LIBRARY_SYNC_LIMITER):
        limiter.reset()


def _app(app_factory, conn, db_path):
    """scan routes look up ``state.db_path`` for the manual scan worker."""
    return app_factory(scan_router, conn=conn, state_extras={"db_path": str(db_path)})


class TestScanTrigger:
    def test_trigger_requires_auth(self, app_factory, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = TestClient(app, raise_server_exceptions=True)
        resp = client.post("/api/scan/trigger")
        assert resp.status_code == 401

    def test_trigger_starts_scan(self, app_factory, authed_client, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        with patch("mediaman.scanner.runner.run_scan_from_db"):
            resp = client.post("/api/scan/trigger")
        assert resp.status_code == 200
        assert resp.json() == {"status": "started"}

    def test_trigger_spawns_heartbeat_thread(self, app_factory, authed_client, conn, db_path):
        """The manual scan must start a heartbeat thread
        alongside the scan worker so the lease is renewed during long
        Plex / *arr round-trips. Pre-fix the manual route only had the
        scan worker, so a long scan would let the lease lapse and a
        cron scan would (correctly) treat the row as stale and fire a
        duplicate run.
        """
        import threading

        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)

        before = {t.name for t in threading.enumerate()}
        # Block the scan inside run_scan_from_db so the heartbeat is
        # observable before the scan worker exits.
        scan_running = threading.Event()
        scan_proceed = threading.Event()

        def fake_scan(*args, **kwargs):
            scan_running.set()
            # Wait until the test releases us.
            scan_proceed.wait(timeout=5)
            return {}

        with patch("mediaman.scanner.runner.run_scan_from_db", side_effect=fake_scan):
            resp = client.post("/api/scan/trigger")
            assert resp.status_code == 200

            # Wait for the scan worker to start so the heartbeat
            # thread is guaranteed to have been started too.
            assert scan_running.wait(timeout=5), "scan worker never started"

            # The manual scan heartbeat thread must be alive while
            # the scan is running.
            heartbeat_threads = [
                t for t in threading.enumerate() if t.name == "manual-scan-heartbeat"
            ]
            assert heartbeat_threads, (
                "manual scan must spawn a heartbeat thread named 'manual-scan-heartbeat'"
            )

            # Release the scan worker so it can finish and stop the
            # heartbeat (clean shutdown).
            scan_proceed.set()

        # Best-effort wait for the heartbeat thread to clean up.
        for t in threading.enumerate():
            if t.name in {"manual-scan-heartbeat"} and t.ident not in {
                u.ident for u in [threading.current_thread()]
            }:
                t.join(timeout=5)
        # Ensure no leftover heartbeat threads from this test pollute
        # the rest of the suite.
        leftover = {t.name for t in threading.enumerate()} - before
        # The heartbeat name should NOT be in leftover (clean shutdown).
        assert "manual-scan-heartbeat" not in leftover

    def test_trigger_already_running(self, app_factory, authed_client, conn, db_path):
        """A scan already in the DB blocks a second trigger."""
        from mediaman.db import start_scan_run

        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        # Insert a running scan row directly.
        start_scan_run(conn)
        body = client.post("/api/scan/trigger").json()
        assert body["status"] == "already_running"
        # How long it has run, so the page counts from the scan's own start.
        assert 0 <= body["elapsed_seconds"] <= 5

    def test_trigger_crashed_run_eventually_releases(
        self, app_factory, authed_client, conn, db_path
    ):
        """A scan that crashed (no finish_scan_run called) is released after the
        sanity timeout. We simulate this by inserting a stale row."""
        from datetime import datetime, timedelta

        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        # Insert a row older than the 2-hour sanity timeout.
        stale_time = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
        conn.execute(
            "INSERT INTO scan_runs (started_at, status) VALUES (?, 'running')",
            (stale_time,),
        )
        conn.commit()
        # The route should treat the stale row as expired and allow a new run.
        with patch("mediaman.scanner.runner.run_scan_from_db"):
            resp = client.post("/api/scan/trigger")
        assert resp.json()["status"] == "started"


class TestScanWorkerFailure:
    def test_connection_failure_finishes_run_as_error(
        self, app_factory, authed_client, conn, db_path
    ):
        """A worker connection that cannot open must not leave the lease live."""
        import sqlite3
        import threading

        from mediaman.web.routes import scan as scan_mod

        real_open = scan_mod.open_thread_connection
        failed = {"done": False}

        def flaky_open(path):
            # Only the worker's first open fails; the heartbeat and the recovery open succeed.
            if threading.current_thread().name == "manual-scan-worker" and not failed["done"]:
                failed["done"] = True
                raise sqlite3.OperationalError("unable to open database file")
            return real_open(path)

        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        with patch.object(scan_mod, "open_thread_connection", side_effect=flaky_open):
            client.post("/api/scan/trigger")
            for t in threading.enumerate():
                if t.name == "manual-scan-worker":
                    t.join(timeout=10)
        row = conn.execute("SELECT status, finished_at FROM scan_runs ORDER BY id DESC").fetchone()
        assert row["status"] == "error"
        assert row["finished_at"] is not None
        assert client.post("/api/scan/trigger").json() == {"status": "started"}


class TestScanPlexFailure:
    """A scan that could not use Plex says why, as the library sync does, not only "see the log"."""

    @pytest.mark.parametrize(
        ("raised", "says"),
        [
            (
                lambda: requests.ConnectionError("refused http://plex:32400?X-Plex-Token=sekret"),
                "reach Plex",
            ),
            (lambda: Unauthorized("(401) unauthorized"), "token"),
            (lambda: SafeHTTPError(401, "", "http://plex:32400"), "token"),
            (lambda: ConfigDecryptError("plex_token", ValueError("bad key")), "secret key"),
        ],
        ids=["unreachable", "plexapi refused", "http refused", "unreadable"],
    )
    def test_status_says_why_plex_could_not_be_used(
        self, app_factory, authed_client, conn, db_path, raised, says
    ):
        import threading

        client = authed_client(_app(app_factory, conn, db_path), conn)
        with patch("mediaman.scanner.runner._build_plex_client", side_effect=raised()):
            client.post("/api/scan/trigger")
            for t in threading.enumerate():
                if t.name == "manual-scan-worker":
                    t.join(timeout=10)
        body = client.get("/api/scan/status").json()
        assert body["status"] == "error"
        assert says in body["reason"]
        assert "sekret" not in body["reason"]

    def test_a_reason_stored_in_earlier_words_is_told_in_today_s(
        self, app_factory, authed_client, conn, db_path
    ):
        from mediaman.db import finish_scan_run, start_scan_run
        from mediaman.scanner.runner import SCAN_FAILED_SETTINGS_UNREADABLE

        run_id = start_scan_run(conn)
        finish_scan_run(
            conn, run_id, "error", "saved settings could not be read — check the secret key"
        )
        client = authed_client(_app(app_factory, conn, db_path), conn)
        body = client.get("/api/scan/status").json()
        assert body["reason"] == SCAN_FAILED_SETTINGS_UNREADABLE
        assert "log" not in body["reason"]


class TestScanStatusRunning:
    def test_a_running_scan_says_how_long_ago_it_began(
        self, app_factory, authed_client, conn, db_path
    ):
        from datetime import datetime, timedelta

        began = (datetime.now(UTC) - timedelta(seconds=95)).isoformat()
        conn.execute(
            "INSERT INTO scan_runs (started_at, status, heartbeat_at) VALUES (?, 'running', ?)",
            (began, datetime.now(UTC).isoformat()),
        )
        conn.commit()
        client = authed_client(_app(app_factory, conn, db_path), conn)
        body = client.get("/api/scan/status").json()
        assert body["running"] is True
        assert 95 <= body["elapsed_seconds"] <= 100


class TestScanSkippedNoPlex:
    def test_status_reports_skip_reason(self, app_factory, authed_client, conn, db_path):
        import threading

        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        # No plex_url / plex_token in settings, so the real runner skips.
        client.post("/api/scan/trigger")
        for t in threading.enumerate():
            if t.name == "manual-scan-worker":
                t.join(timeout=10)
        assert client.get("/api/scan/status").json() == {
            "running": False,
            "status": "skipped",
            "reason": "Plex not configured",
        }


class TestScanErrorStatus:
    def test_status_reports_error_without_exception_text(
        self, app_factory, authed_client, conn, db_path
    ):
        from mediaman.db import finish_scan_run, start_scan_run

        run_id = start_scan_run(conn)
        finish_scan_run(conn, run_id, "error", "Traceback ... token=sekret")
        client = authed_client(_app(app_factory, conn, db_path), conn)
        body = client.get("/api/scan/status").json()
        assert body["running"] is False
        assert body["status"] == "error"
        assert body["reason"]
        assert "sekret" not in body["reason"]

    def test_a_reason_stored_in_earlier_words_is_told_in_today_s(
        self, app_factory, authed_client, conn, db_path
    ):
        from mediaman.db import finish_scan_run, start_scan_run
        from mediaman.scanner.runner import SCAN_FAILED_SETTINGS_UNREADABLE

        run_id = start_scan_run(conn)
        finish_scan_run(
            conn, run_id, "error", "saved settings could not be read — check the secret key"
        )
        client = authed_client(_app(app_factory, conn, db_path), conn)
        body = client.get("/api/scan/status").json()
        assert body["reason"] == SCAN_FAILED_SETTINGS_UNREADABLE

    @pytest.mark.parametrize(
        ("summary", "expected"),
        [
            (
                {"left_out_notes": ["A was not scanned"]},
                {"status": "done", "reason": "A was not scanned"},
            ),
            (
                {"failed_reason": "no library could be read from Plex"},
                {"status": "error", "reason": "no library could be read from Plex"},
            ),
            (
                {"failed_reason": "no library was scanned: check the disk limits in Settings"},
                {
                    "status": "error",
                    "reason": "no library was scanned: check the disk limits in Settings",
                },
            ),
            ({}, {}),
        ],
        ids=["some left out", "none read", "no disk limit read", "all read"],
    )
    def test_status_says_what_the_scan_left_out(
        self, app_factory, authed_client, conn, db_path, summary, expected
    ):
        import threading

        client = authed_client(_app(app_factory, conn, db_path), conn)
        with patch("mediaman.scanner.runner.run_scan_from_db", return_value=summary):
            client.post("/api/scan/trigger")
            for t in threading.enumerate():
                if t.name == "manual-scan-worker":
                    t.join(timeout=10)

        assert client.get("/api/scan/status").json() == {"running": False, **expected}

    def test_recovery_open_oserror_is_logged_not_raised(
        self, app_factory, authed_client, conn, db_path
    ):
        import threading

        from mediaman.web.routes import scan as scan_mod

        real_open = scan_mod.open_thread_connection
        state = {"worker_calls": 0}

        def open_fn(path):
            if threading.current_thread().name == "manual-scan-worker":
                state["worker_calls"] += 1
                import sqlite3

                if state["worker_calls"] == 1:
                    raise sqlite3.OperationalError("unable to open database file")
                raise OSError("no space left")
            return real_open(path)

        client = authed_client(_app(app_factory, conn, db_path), conn)
        with (
            patch.object(scan_mod, "open_thread_connection", side_effect=open_fn),
            patch.object(scan_mod.logger, "exception") as log_exc,
        ):
            client.post("/api/scan/trigger")
            for t in threading.enumerate():
                if t.name == "manual-scan-worker":
                    t.join(timeout=10)
        assert any("Could not mark" in str(c.args[0]) for c in log_exc.call_args_list)


class TestScanStatus:
    def test_status_requires_auth(self, app_factory, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = TestClient(app, raise_server_exceptions=True)
        resp = client.get("/api/scan/status")
        assert resp.status_code == 401

    def test_status_returns_running_false(self, app_factory, authed_client, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        resp = client.get("/api/scan/status")
        assert resp.status_code == 200
        assert resp.json() == {"running": False}

    def test_status_returns_running_true(self, app_factory, authed_client, conn, db_path):
        """A running scan row is reflected in the status endpoint."""
        from mediaman.db import start_scan_run

        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        start_scan_run(conn)
        body = client.get("/api/scan/status").json()
        assert body["running"] is True
        assert 0 <= body["elapsed_seconds"] <= 5


class TestClearScheduled:
    def _insert_scheduled(
        self, conn, media_item_id: str, action: str = "scheduled_deletion"
    ) -> None:
        from datetime import datetime, timedelta

        insert_scheduled_action(
            conn,
            media_item_id=media_item_id,
            action=action,
            scheduled_at=datetime.now(UTC).isoformat(),
            execute_at=(datetime.now(UTC) + timedelta(days=7)).isoformat(),
            token=f"tok-{media_item_id}-{action}",
        )

    def _insert_media_item(self, conn, media_id: str) -> None:
        insert_media_item(
            conn,
            id=media_id,
            title=f"Item {media_id}",
            media_type="movie",
            plex_rating_key="rk1",
            file_path="/f",
            file_size_bytes=0,
        )

    def test_clear_scheduled_requires_auth(self, app_factory, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = TestClient(app, raise_server_exceptions=True)
        resp = client.post("/api/scan/clear-scheduled")
        assert resp.status_code == 401

    def test_clear_scheduled_deletes_pending_rows(self, app_factory, authed_client, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        self._insert_media_item(conn, "m1")
        self._insert_media_item(conn, "m2")
        self._insert_media_item(conn, "m3")
        self._insert_scheduled(conn, "m1", "scheduled_deletion")
        self._insert_scheduled(conn, "m2", "scheduled_deletion")
        self._insert_scheduled(conn, "m3", "snoozed")

        resp = client.post("/api/scan/clear-scheduled")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert resp.json()["cleared"] == 2

        remaining = conn.execute(
            "SELECT COUNT(*) FROM scheduled_actions WHERE action='scheduled_deletion' AND token_used=0"
        ).fetchone()[0]
        assert remaining == 0
        snoozed = conn.execute(
            "SELECT COUNT(*) FROM scheduled_actions WHERE action='snoozed'"
        ).fetchone()[0]
        assert snoozed == 1

    def test_clear_scheduled_with_no_rows(self, app_factory, authed_client, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        resp = client.post("/api/scan/clear-scheduled")
        assert resp.json() == {"ok": True, "cleared": 0, "already_deleting": 0}

    def test_clear_counts_a_deletion_already_running_apart(
        self, app_factory, authed_client, conn, db_path
    ):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        for media_id in ("m1", "m2", "m3"):
            self._insert_media_item(conn, media_id)
            self._insert_scheduled(conn, media_id)
        conn.execute(
            "UPDATE scheduled_actions SET delete_status='deleting' WHERE media_item_id='m3'"
        )
        conn.commit()

        resp = client.post("/api/scan/clear-scheduled")

        assert resp.json() == {"ok": True, "cleared": 2, "already_deleting": 1}
        assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0


class TestLibrarySync:
    def test_library_sync_requires_auth(self, app_factory, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = TestClient(app, raise_server_exceptions=True)
        resp = client.post("/api/library/sync")
        assert resp.status_code == 401

    def test_library_sync_calls_run_library_sync(self, app_factory, authed_client, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        with patch("mediaman.scanner.runner.run_library_sync", return_value={"synced": 42}):
            resp = client.post("/api/library/sync")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "synced": 42, "errors": 0, "removed": 0}

    def test_library_sync_says_what_failed_and_what_went(
        self, app_factory, authed_client, conn, db_path
    ):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        summary = {"synced": 3, "errors": 2, "removed": 1}
        with patch("mediaman.scanner.runner.run_library_sync", return_value=summary):
            resp = client.post("/api/library/sync")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, **summary}

    def test_library_sync_returns_error_on_exception(
        self, app_factory, authed_client, conn, db_path
    ):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        import requests as _requests

        with patch(
            "mediaman.scanner.runner.run_library_sync",
            side_effect=_requests.ConnectionError("plex down"),
        ):
            resp = client.post("/api/library/sync")
        assert resp.status_code == 502
        assert resp.json()["ok"] is False
        assert resp.json()["message"].startswith("Couldn’t reach Plex")

    def test_library_sync_unauthorized_plex_returns_error(
        self, app_factory, authed_client, conn, db_path
    ):
        from plexapi.exceptions import Unauthorized

        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        with patch(
            "mediaman.scanner.runner.run_library_sync",
            side_effect=Unauthorized("401 bad token"),
        ):
            resp = client.post("/api/library/sync")
        assert resp.status_code == 502
        assert resp.json()["error"] == "sync_failed"
        message = resp.json()["message"]
        assert message.startswith("Plex refused the token")
        assert "bad token" not in message

    def test_library_sync_without_plex_is_not_reported_as_success(
        self, app_factory, authed_client, conn, db_path
    ):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        resp = client.post("/api/library/sync")
        assert resp.status_code == 400
        body = resp.json()
        assert body["ok"] is False
        assert body["error"] == "plex_not_configured"
        assert "URL was refused" in body["message"]


class TestScanTriggerRateLimit:
    """Manual scan triggers must be rate-limited per admin so a leaked
    session cookie cannot chain scans against Plex / Sonarr / Radarr."""

    def test_fourth_trigger_in_window_is_429(self, app_factory, authed_client, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        # Limiter is 3/min — three OK, fourth gets 429.
        for _ in range(3):
            with patch("mediaman.scanner.runner.run_scan_from_db"):
                resp = client.post("/api/scan/trigger")
            # First "started", subsequent "already_running" since the
            # first lease is still held — but neither should be 429.
            assert resp.status_code == 200
        resp = client.post("/api/scan/trigger")
        assert resp.status_code == 429

    def test_exhausting_trigger_does_not_starve_clear_or_sync(
        self, app_factory, authed_client, conn, db_path
    ):
        """The three admin actions own independent per-actor buckets, so
        exhausting the scan-trigger limit must not block the unrelated
        clear-scheduled or library-sync actions."""
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)

        # Burn the whole scan-trigger budget for this admin.
        for _ in range(3):
            with patch("mediaman.scanner.runner.run_scan_from_db"):
                client.post("/api/scan/trigger")
        assert client.post("/api/scan/trigger").status_code == 429

        # The two siblings must still be reachable (not 429).
        assert client.post("/api/scan/clear-scheduled").status_code != 429
        with patch("mediaman.scanner.runner.run_library_sync", return_value={"synced": 0}):
            assert client.post("/api/library/sync").status_code != 429


class TestClearAndSyncRateLimitWords:
    """The refusal names what was refused and when to try again, with a full stop."""

    def test_fourth_clear_in_a_minute_names_clears_and_when_to_try_again(
        self, app_factory, authed_client, conn, db_path
    ):
        client = authed_client(_app(app_factory, conn, db_path), conn)
        for _ in range(3):
            client.post("/api/scan/clear-scheduled")
        resp = client.post("/api/scan/clear-scheduled")
        assert resp.status_code == 429
        message = resp.json()["message"]
        assert "scan" not in message.lower()
        assert "clear" in message.lower()
        assert "Try again in" in message and message.endswith(".")
        assert int(resp.headers["Retry-After"]) >= 1

    def test_fourth_sync_in_a_minute_names_syncs_and_when_to_try_again(
        self, app_factory, authed_client, conn, db_path
    ):
        client = authed_client(_app(app_factory, conn, db_path), conn)
        with patch("mediaman.scanner.runner.run_library_sync", return_value={"synced": 0}):
            for _ in range(3):
                client.post("/api/library/sync")
            resp = client.post("/api/library/sync")
        assert resp.status_code == 429
        message = resp.json()["message"]
        assert "trigger" not in message.lower()
        assert "Try again in" in message and message.endswith(".")


class TestScanTriggerAuditLog:
    """A manual scan trigger must write a sec:scan.triggered audit row
    so a compromised admin cannot silently drive scan activity."""

    def test_trigger_writes_security_event(self, app_factory, authed_client, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        with patch("mediaman.scanner.runner.run_scan_from_db"):
            resp = client.post("/api/scan/trigger")
        assert resp.status_code == 200

        rows = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:scan.triggered'"
        ).fetchall()
        assert rows, "audit row missing for sec:scan.triggered"


class TestClearScheduledAuditLog:
    """The destructive clear-scheduled action must be wrapped in a
    transaction with an audit row that lands atomically with the
    delete — and roll back the delete if the audit insert fails."""

    def test_clear_writes_security_event(self, app_factory, authed_client, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)

        resp = client.post("/api/scan/clear-scheduled")
        assert resp.status_code == 200

        rows = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:scan.cleared'"
        ).fetchall()
        assert rows, "audit row missing for sec:scan.cleared"
        assert '"count":' in rows[0]["detail"]

    def test_audit_failure_rolls_back_delete(
        self, app_factory, authed_client, conn, db_path, monkeypatch
    ):
        from datetime import datetime, timedelta

        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)

        # Insert a media item + scheduled deletion row.
        insert_media_item(
            conn,
            id="mx",
            title="Item mx",
            media_type="movie",
            plex_rating_key="rk-mx",
            file_path="/f",
            file_size_bytes=0,
        )
        insert_scheduled_action(
            conn,
            media_item_id="mx",
            action="scheduled_deletion",
            scheduled_at=datetime.now(UTC).isoformat(),
            execute_at=(datetime.now(UTC) + timedelta(days=7)).isoformat(),
            token="tok-mx",
        )

        import sqlite3 as _sqlite3

        from mediaman.core import audit as audit_module

        def boom(*_a, **_k):
            raise _sqlite3.OperationalError("simulated audit failure")

        # Audit is called via lazy ``from mediaman.core.audit import
        # security_event_or_raise`` inside clear_pending_deletions —
        # patch the source so the patched function intercepts the call.
        monkeypatch.setattr(audit_module, "security_event_or_raise", boom)

        resp = client.post("/api/scan/clear-scheduled")
        assert resp.status_code == 500
        # The scheduled row must still be present — the transaction
        # rolled back when the audit insert blew up.
        row = conn.execute("SELECT id FROM scheduled_actions WHERE media_item_id = 'mx'").fetchone()
        assert row is not None


class TestLibrarySyncAuditLog:
    """Manual library sync writes a sec:library.sync row on success."""

    def test_sync_writes_security_event(self, app_factory, authed_client, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        with patch("mediaman.scanner.runner.run_library_sync", return_value={"synced": 5}):
            resp = client.post("/api/library/sync")
        assert resp.status_code == 200

        rows = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:library.sync'"
        ).fetchall()
        assert rows, "audit row missing for sec:library.sync"

    def test_sync_audit_entry_records_synced_errors_and_removed(
        self, app_factory, authed_client, conn, db_path
    ):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        summary = {"synced": 5, "errors": 2, "removed": 1}
        with patch("mediaman.scanner.runner.run_library_sync", return_value=summary):
            assert client.post("/api/library/sync").status_code == 200

        row = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:library.sync'"
        ).fetchone()
        assert json.loads(row["detail"].split(" ", 2)[2]) == summary
