"""Tests for the library sync API route."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from mediaman.web.routes.scan import router as scan_router


@pytest.fixture(autouse=True)
def _reset_sync_limiter():
    """Reset the per-admin sync limiter so suite ordering cannot hit its daily cap."""
    from mediaman.web.routes.scan import _LIBRARY_SYNC_LIMITER

    _LIBRARY_SYNC_LIMITER.reset()
    yield
    _LIBRARY_SYNC_LIMITER.reset()


def _app(app_factory, conn, db_path):
    return app_factory(scan_router, conn=conn, state_extras={"db_path": str(db_path)})


class TestLibrarySync:
    def test_library_sync_requires_auth(self, app_factory, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = TestClient(app, raise_server_exceptions=True)
        resp = client.post("/api/library/sync")
        assert resp.status_code == 401

    def test_library_sync_calls_run_library_sync(self, app_factory, authed_client, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        with patch(
            "mediaman.domain.library.scanner.runner.run_library_sync", return_value={"synced": 42}
        ):
            resp = client.post("/api/library/sync")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "synced": 42, "errors": 0, "removed": 0}

    def test_a_press_of_sync_library_asks_for_a_full_walk(
        self, app_factory, authed_client, conn, db_path
    ):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        with patch(
            "mediaman.domain.library.scanner.runner.run_library_sync", return_value={"synced": 1}
        ) as run:
            client.post("/api/library/sync")
        assert run.call_args.kwargs["full"] is True

    def test_library_sync_says_what_failed_and_what_went(
        self, app_factory, authed_client, conn, db_path
    ):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        summary = {"synced": 3, "errors": 2, "removed": 1, "unread": ["Films"], "gone": 1}
        with patch("mediaman.domain.library.scanner.runner.run_library_sync", return_value=summary):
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
            "mediaman.domain.library.scanner.runner.run_library_sync",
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
            "mediaman.domain.library.scanner.runner.run_library_sync",
            side_effect=Unauthorized("401 bad token"),
        ):
            resp = client.post("/api/library/sync")
        assert resp.status_code == 502
        assert resp.json()["error"] == "sync_failed"
        message = resp.json()["message"]
        assert message.startswith("Plex refused the token")
        assert "bad token" not in message

    def test_a_sync_pressed_while_a_disk_is_being_made_room_on_answers_busy_at_once(
        self, app_factory, authed_client, conn, db_path
    ):
        from mediaman.domain.eviction.run import PASS_LOCK

        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        with PASS_LOCK:
            resp = client.post("/api/library/sync")
        assert resp.status_code == 409
        assert resp.json()["error"] == "busy"
        assert not PASS_LOCK.locked()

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


class TestSyncRateLimitWords:
    """The refusal names what was refused and when to try again, with a full stop."""

    def test_fourth_sync_in_a_minute_names_syncs_and_when_to_try_again(
        self, app_factory, authed_client, conn, db_path
    ):
        client = authed_client(_app(app_factory, conn, db_path), conn)
        with patch(
            "mediaman.domain.library.scanner.runner.run_library_sync", return_value={"synced": 0}
        ):
            for _ in range(3):
                client.post("/api/library/sync")
            resp = client.post("/api/library/sync")
        assert resp.status_code == 429
        message = resp.json()["message"]
        assert "trigger" not in message.lower()
        assert "Try again in" in message and message.endswith(".")


class TestLibrarySyncAuditLog:
    """Manual library sync writes a sec:library.sync row on success."""

    def test_sync_writes_security_event(self, app_factory, authed_client, conn, db_path):
        app = _app(app_factory, conn, db_path)
        client = authed_client(app, conn)
        with patch(
            "mediaman.domain.library.scanner.runner.run_library_sync", return_value={"synced": 5}
        ):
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
        with patch("mediaman.domain.library.scanner.runner.run_library_sync", return_value=summary):
            assert client.post("/api/library/sync").status_code == 200

        row = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:library.sync'"
        ).fetchone()
        assert json.loads(row["detail"].split(" ", 2)[2]) == summary
