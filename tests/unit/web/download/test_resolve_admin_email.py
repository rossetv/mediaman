"""Admin-email lookup for download submit, with and without an email set."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user, set_user_email
from mediaman.domain.auth.password_hash import get_user_email as _resolve_admin_email
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import current
from mediaman.domain.media_actions.requests import (
    DOWNLOAD_ADMIN_LIMITER,
    DOWNLOAD_IP_LIMITER,
    _download_dedup,
)
from mediaman.main import create_app
from mediaman.platform.db import init_db, set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from tests.helpers.fake_engine import FakeEngine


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
    DOWNLOAD_ADMIN_LIMITER.reset()
    DOWNLOAD_IP_LIMITER.reset()
    _download_dedup.clear()


def _authed_client(application, db_conn, username: str = "admin") -> TestClient:
    token = create_session(db_conn, username)
    client = TestClient(application)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    client.headers.update({"Origin": "http://testserver"})
    return client


_MOVIE_BODY = {"media_type": "movie", "tmdb_id": 12345, "title": "Inception"}


@pytest.fixture
def _engine_on(monkeypatch):
    engine = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    engine.know_movie(12345, "Inception", year=2010)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])


@pytest.mark.parametrize("email", ["", "admin@example.com"])
def test_a_submitted_film_is_noted_for_the_admin_with_the_address_they_have(
    _app_with_db, _engine_on, email
):
    application, db_conn = _app_with_db
    create_user(db_conn, "admin", "password1234", enforce_policy=False)
    if email:
        set_user_email(db_conn, "admin", email)

    resp = _authed_client(application, db_conn).post("/api/search/download", json=_MOVIE_BODY)

    assert (resp.status_code, resp.json()["ok"]) == (200, True)
    rows = db_conn.execute("SELECT email, username FROM download_notifications").fetchall()
    assert [tuple(r) for r in rows] == [(email, "admin")]
