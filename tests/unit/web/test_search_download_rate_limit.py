"""Tests for POST /api/search/download rate limiter and dedup."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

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

# NOTE: this file deliberately keeps its own ``app`` / ``authed_client``
# fixtures rather than adopting the shared ``app_factory`` / ``authed_client``
# in tests/unit/web/conftest.py. The rate-limit and dedup tests have to
# go through the CSRF middleware that ``create_app()`` mounts (otherwise
# the unsafe POST is refused before the limiter sees it), so the
# router-only shared factory cannot stand in.


@pytest.fixture
def app(db_path, secret_key):
    conn = init_db(str(db_path))
    set_connection(conn)
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) "
        "VALUES ('tmdb_read_token', 'test-token', 0, datetime('now'))"
    )
    conn.commit()
    application = create_app()
    application.state.config = MagicMock(secret_key=secret_key, data_dir=str(db_path.parent))
    application.state.db = conn
    yield application
    conn.close()


@pytest.fixture
def authed_client(app):
    from mediaman.domain.auth.password_hash import create_user
    from mediaman.domain.auth.session_store import create_session

    create_user(app.state.db, "admin", "password123", enforce_policy=False)
    token = create_session(app.state.db, "admin")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    # CSRF middleware refuses cookie-authenticated unsafe
    # requests with no Origin/Referer; supply a same-origin Origin so
    # the rate-limit test reaches the limiter rather than the CSRF gate.
    client.headers.update({"Origin": "http://testserver"})
    return client


@pytest.fixture
def engine(monkeypatch):
    fake = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    for tmdb_id in (7, 8, 9, 11, 22, 42, 99):
        fake.know_movie(tmdb_id, f"Film {tmdb_id}", year=2024)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _valid_body(media_type: str = "movie", tmdb_id: int = 42):
    return {"media_type": media_type, "tmdb_id": tmdb_id, "title": "Dune"}


def _setup_limiters():
    DOWNLOAD_ADMIN_LIMITER.reset()
    DOWNLOAD_IP_LIMITER.reset()
    _download_dedup.clear()


class TestSearchDownloadRateLimit:
    """POST /api/search/download must enforce per-admin and per-IP limits."""

    @pytest.fixture(autouse=True)
    def _reset_limiters(self):
        _setup_limiters()

    def test_normal_request_succeeds(self, authed_client, engine):
        """A single well-formed request is not rate-limited."""
        resp = authed_client.post("/api/search/download", json=_valid_body())
        assert resp.status_code == 200

    def test_eleventh_admin_request_in_window_returns_429(self, authed_client, engine):
        for i in range(DOWNLOAD_ADMIN_LIMITER._max_attempts):
            _download_dedup.clear()  # prevent dedup firing
            resp = authed_client.post("/api/search/download", json=_valid_body(tmdb_id=1000 + i))
            assert resp.status_code != 429, f"Rate limit fired too early (iteration {i})"

        _download_dedup.clear()
        resp = authed_client.post("/api/search/download", json=_valid_body(tmdb_id=9999))
        assert resp.status_code == 429
        assert resp.json()["ok"] is False

    def test_unauthenticated_request_returns_401(self, app):
        """Unauthenticated requests are rejected before the rate limiter fires."""
        client = TestClient(app)
        resp = client.post("/api/search/download", json=_valid_body())
        assert resp.status_code in (401, 302, 303)


class TestSearchDownloadDedup:
    """Duplicate (username, tmdb_id, media_type) requests are suppressed."""

    @pytest.fixture(autouse=True)
    def _reset_limiters(self):
        _setup_limiters()

    def test_duplicate_request_returns_429(self, authed_client, engine):
        """Two identical requests within the dedup window: second gets 429."""
        first = authed_client.post("/api/search/download", json=_valid_body(tmdb_id=99))
        second = authed_client.post("/api/search/download", json=_valid_body(tmdb_id=99))
        assert (first.status_code, second.status_code) == (200, 429)
        assert second.json()["ok"] is False

    def test_different_tmdb_id_not_suppressed(self, authed_client, engine):
        """Different tmdb_ids are not treated as duplicates."""
        first = authed_client.post("/api/search/download", json=_valid_body(tmdb_id=11))
        second = authed_client.post("/api/search/download", json=_valid_body(tmdb_id=22))
        assert (first.status_code, second.status_code) == (200, 200)
