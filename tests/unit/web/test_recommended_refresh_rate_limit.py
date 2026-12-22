"""Tests for the recommendation routes' security hardening: on-demand share tokens and
download rate limiting; and that no route makes shared picks any more.
"""

from __future__ import annotations

import json
import re
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.main import create_app
from mediaman.platform.db import init_db, set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.recommended import api as _rec_api
from tests.helpers.factories import insert_suggestion, insert_user_pick

# NOTE: this file deliberately keeps its own ``app`` / ``authed_client``
# fixtures rather than adopting the shared ``app_factory`` / ``authed_client``
# in tests/unit/web/conftest.py. The recommended page test
# (test_page_does_not_embed_share_urls) renders the live ``/watch``
# template, and the rate-limit tests have to pass through the CSRF
# middleware on unsafe POSTs — both need the full ``create_app()`` stack.


@pytest.fixture
def app(db_path, secret_key):
    conn = init_db(str(db_path))
    set_connection(conn)
    application = create_app()
    application.state.config = MagicMock(
        secret_key=secret_key,
        data_dir=str(db_path.parent),
    )
    application.state.db = conn
    application.state.db_path = str(db_path)
    yield application
    conn.close()


@pytest.fixture
def authed_client(app):
    from mediaman.domain.auth.password_hash import create_user
    from mediaman.domain.auth.session_store import create_session

    conn = app.state.db
    create_user(conn, "testadmin", "testpass123", enforce_policy=False)
    token = create_session(conn, "testadmin")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    client.headers.update({"Origin": "http://testserver"})
    return client


class TestNoSharedRefresh:
    def test_shared_picks_cannot_be_asked_for(self, authed_client, app):
        with patch("mediaman.domain.ai.call.ask") as ask:
            made = authed_client.post("/api/recommended/refresh")
            status = authed_client.get("/api/recommended/refresh/status")
        assert made.status_code in (404, 405) and status.status_code in (404, 405)
        ask.assert_not_called()
        count = app.state.db.execute("SELECT COUNT(*) FROM suggestions").fetchone()[0]
        assert count == 0


class TestDownloadActionRateLimit:
    """Authenticated admin download must be rate-limited at 30/min."""

    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        """Clear the in-process rate-limiter state between tests."""
        _rec_api._DOWNLOAD_ACTION_LIMITER.reset()
        yield
        _rec_api._DOWNLOAD_ACTION_LIMITER.reset()

    def test_rate_limit_blocks_after_window_exceeded(self, authed_client, app):
        """Hammering the download endpoint more than 30 times/min returns 429."""
        conn = app.state.db
        # Insert a dummy suggestion so the 404 path isn't hit
        insert_suggestion(
            conn,
            title="Dune",
            media_type="movie",
            category="trending",
            tmdb_id=42,
            created_at="2026-01-01T00:00:00",
        )

        max_in_window = _rec_api._DOWNLOAD_ACTION_LIMITER._max_attempts

        for _ in range(max_in_window):
            r = authed_client.post("/api/recommended/1/download")
            assert r.status_code != 429, "Rate limit fired early"

        # One more — must hit the rate limit
        r = authed_client.post("/api/recommended/1/download")
        assert r.status_code == 429
        assert r.json()["ok"] is False

    def test_missing_recommendation_returns_404(self, authed_client, app):
        """A request for a non-existent suggestion ID returns 404."""
        resp = authed_client.post("/api/recommended/99999/download")
        assert resp.status_code == 404
        assert resp.json()["ok"] is False

    def test_unauthenticated_request_rejected_before_rate_limit(self, app):
        """An unauthenticated call must be rejected with 302/401 not 429."""
        client = TestClient(app)
        resp = client.post("/api/recommended/1/download", follow_redirects=False)
        assert resp.status_code in (302, 303, 401, 403)


class TestNoShareLinks:
    """No page or answer carries a download link to pass on."""

    def _insert_suggestion(self, conn) -> int:
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) "
            "VALUES ('base_url', 'https://example.com', 0, '2026-01-01') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
        )
        conn.commit()
        return insert_suggestion(
            conn,
            title="Interstellar",
            media_type="movie",
            category="trending",
            tmdb_id=157336,
            poster_url="/interstellar.jpg",
            created_at="2026-01-01T00:00:00",
        )

    def test_page_does_not_embed_share_urls(self, authed_client, app):
        """Neither the Watch page nor its recommendations JSON carries a share link."""
        conn = app.state.db
        self._insert_suggestion(conn)
        insert_user_pick(
            conn,
            "testadmin",
            title="Interstellar",
            tmdb_id=157336,
            poster_url="/interstellar.jpg",
            reason="You watched Dune; this has its pull.",
        )

        page = authed_client.get("/watch")
        recs = authed_client.get("/api/watch/recommended")

        assert page.status_code == 200
        island = re.search(
            r'<script type="application/json" id="watch-page-data">(.*?)</script>',
            page.text,
            re.DOTALL,
        )
        assert island is not None, "watch-page-data island not found"
        data = json.loads(island.group(1))
        assert data["is_admin"] is True
        assert not [k for k in _keys(data) if "share" in k or "token" in k]
        assert "example.com/download/" not in page.text

        assert recs.status_code == 200
        body = recs.json()
        assert [item["title"] for item in body["items"]] == ["Interstellar"]
        assert not [k for k in _keys(body) if "share" in k or "token" in k]
        assert "/download/" not in recs.text


def _keys(value: object) -> list[str]:
    """Every key in a parsed JSON value, at any depth."""
    if isinstance(value, dict):
        return [*value, *(key for inner in value.values() for key in _keys(inner))]
    if isinstance(value, list):
        return [key for inner in value for key in _keys(inner)]
    return []
