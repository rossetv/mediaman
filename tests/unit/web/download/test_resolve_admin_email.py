"""Admin-email lookup for download submit, with and without an email set."""

from __future__ import annotations

import sqlite3
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user, set_user_email
from mediaman.domain.auth.password_hash import get_user_email as _resolve_admin_email
from mediaman.domain.auth.session_store import create_session
from mediaman.main import create_app
from mediaman.platform.db import init_db, set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.search import (
    _DOWNLOAD_ADMIN_LIMITER,
    _DOWNLOAD_IP_LIMITER,
    _download_dedup,
)


@pytest.fixture
def conn(tmp_path) -> sqlite3.Connection:
    c = init_db(str(tmp_path / "mediaman.db"))
    create_user(c, "rossetv", "TestPass!12345", enforce_policy=False)
    yield c
    c.close()


def test_resolve_admin_email_returns_none_when_unset(conn: sqlite3.Connection) -> None:
    assert _resolve_admin_email(conn, "rossetv") is None


def test_resolve_admin_email_returns_address_when_set(conn: sqlite3.Connection) -> None:
    set_user_email(conn, "rossetv", "admin@example.com")
    assert _resolve_admin_email(conn, "rossetv") == "admin@example.com"


def test_resolve_admin_email_returns_none_for_unknown_admin(conn: sqlite3.Connection) -> None:
    assert _resolve_admin_email(conn, "ghost") is None


@pytest.fixture
def _app_with_db(db_path, secret_key):
    """Full app wired to a temp DB, yielding (app, db_conn)."""
    db_conn = init_db(str(db_path))
    set_connection(db_conn)
    db_conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) "
        "VALUES ('tmdb_read_token', 'test-token', 0, datetime('now'))"
    )
    db_conn.commit()
    application = create_app()
    application.state.config = MagicMock(secret_key=secret_key, data_dir=str(db_path.parent))
    application.state.db = db_conn
    yield application, db_conn
    db_conn.close()


@pytest.fixture(autouse=True)
def _reset_limiters():
    _DOWNLOAD_ADMIN_LIMITER.reset()
    _DOWNLOAD_IP_LIMITER.reset()
    _download_dedup.clear()


def _authed_client(application, db_conn, username: str = "admin") -> TestClient:
    token = create_session(db_conn, username)
    client = TestClient(application)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    client.headers.update({"Origin": "http://testserver"})
    return client


_MOVIE_BODY = {"media_type": "movie", "tmdb_id": 12345, "title": "Inception"}


def test_submit_movie_records_an_addressless_notification_when_admin_has_no_email(_app_with_db):
    """With no email set, the notification row names the admin and holds no address."""
    application, db_conn = _app_with_db
    create_user(db_conn, "admin", "password1234", enforce_policy=False)
    # Deliberately do NOT call set_user_email — admin email is NULL.

    mock_radarr = MagicMock()
    mock_radarr.get_movie_by_tmdb.return_value = None
    mock_radarr.add_movie.return_value = None

    with patch(
        "mediaman.domain.media_actions.requests.build_radarr_from_db", return_value=mock_radarr
    ):
        resp = _authed_client(application, db_conn).post("/api/search/download", json=_MOVIE_BODY)

    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    rows = db_conn.execute("SELECT email, username FROM download_notifications").fetchall()
    assert [tuple(r) for r in rows] == [("", "admin")]


def test_submit_movie_records_notification_when_admin_has_email(_app_with_db):
    """When the admin has a real email set, submitting a movie inserts a notification row."""
    application, db_conn = _app_with_db
    create_user(db_conn, "admin", "password1234", enforce_policy=False)
    set_user_email(db_conn, "admin", "admin@example.com")

    mock_radarr = MagicMock()
    mock_radarr.get_movie_by_tmdb.return_value = None
    mock_radarr.add_movie.return_value = None

    with patch(
        "mediaman.domain.media_actions.requests.build_radarr_from_db", return_value=mock_radarr
    ):
        resp = _authed_client(application, db_conn).post("/api/search/download", json=_MOVIE_BODY)

    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    row = db_conn.execute("SELECT email FROM download_notifications WHERE tmdb_id=12345").fetchone()
    assert row is not None
    assert row[0] == "admin@example.com"
