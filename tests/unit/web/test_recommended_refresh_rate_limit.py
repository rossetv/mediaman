"""Tests for the recommendation routes' security hardening: on-demand share tokens and
download rate limiting; and that no route makes shared picks any more.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.db import init_db, set_connection
from mediaman.main import create_app
from mediaman.services.openai.recommendations import throttle as _throttle
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.recommended import api as _rec_api
from tests.helpers.factories import insert_settings, insert_suggestion, insert_user_pick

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
    from mediaman.web.auth.password_hash import create_user
    from mediaman.web.auth.session_store import create_session

    conn = app.state.db
    create_user(conn, "testadmin", "testpass123", enforce_policy=False)
    token = create_session(conn, "testadmin")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    client.headers.update({"Origin": "http://testserver"})
    return client


def _stamp_last_refresh(conn, when: datetime) -> None:
    """Pretend a manual refresh just ran at the given time."""
    _throttle.record_manual_refresh(conn, when)


class TestCooldownHelpers:
    def test_no_prior_refresh_means_no_cooldown(self, db_path):
        conn = init_db(str(db_path))
        try:
            assert _throttle.refresh_cooldown_remaining(conn) is None
        finally:
            conn.close()

    def test_recent_refresh_returns_remaining_time(self, db_path, freezer):
        conn = init_db(str(db_path))
        try:
            _stamp_last_refresh(conn, datetime.now(UTC) - timedelta(hours=1))
            remaining = _throttle.refresh_cooldown_remaining(conn)
            assert remaining is not None
            # Clock is frozen so the remaining time is exact: 24h cooldown − 1h elapsed = 23h.
            assert remaining == timedelta(hours=23)
        finally:
            conn.close()

    def test_expired_cooldown_returns_none(self, db_path, freezer):
        conn = init_db(str(db_path))
        try:
            _stamp_last_refresh(conn, datetime.now(UTC) - timedelta(hours=25))
            assert _throttle.refresh_cooldown_remaining(conn) is None
        finally:
            conn.close()

    def test_corrupt_timestamp_treated_as_no_refresh(self, db_path):
        conn = init_db(str(db_path))
        try:
            insert_settings(
                conn,
                last_manual_recommendation_refresh="not-a-date",
                updated_at="2026-01-01",
            )
            assert _throttle.refresh_cooldown_remaining(conn) is None
        finally:
            conn.close()


class TestNoSharedRefresh:
    def test_shared_picks_cannot_be_asked_for(self, authed_client, app):
        with patch("mediaman.services.ai.call.ask") as ask:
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

        from mediaman.services.infra import SafeHTTPError

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.side_effect = SafeHTTPError(
            status_code=0, body_snippet="transport error: ConnectionError", url="http://radarr/"
        )

        with patch(
            "mediaman.web.routes.recommended.api.build_radarr_from_db", return_value=mock_radarr
        ):
            for _ in range(max_in_window):
                r = authed_client.post("/api/recommended/1/download")
                # The mock raises so we get an error response, not 429
                assert r.status_code != 429, "Rate limit fired early"

            # One more — must hit the rate limit
            r = authed_client.post("/api/recommended/1/download")

        assert r.status_code == 429
        assert r.json()["ok"] is False

    def test_unauthenticated_request_rejected_before_rate_limit(self, app):
        """An unauthenticated call must be rejected with 302/401 not 429."""
        client = TestClient(app)
        resp = client.post("/api/recommended/1/download", follow_redirects=False)
        assert resp.status_code in (302, 303, 401, 403)


class TestOnDemandShareToken:
    """Share tokens must be minted on demand, not pre-embedded in the page."""

    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        _rec_api._SHARE_TOKEN_LIMITER.reset()
        yield
        _rec_api._SHARE_TOKEN_LIMITER.reset()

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

    def test_share_token_endpoint_returns_share_url(self, authed_client, app):
        conn = app.state.db
        rec_id = self._insert_suggestion(conn)

        resp = authed_client.post(f"/api/recommended/{rec_id}/share-token")

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert "share_url" in body
        assert "/download/" in body["share_url"]
        assert "token" in body
        assert "expires_at" in body

    def test_share_token_endpoint_404_for_missing_rec(self, authed_client, app):
        resp = authed_client.post("/api/recommended/99999/share-token")
        assert resp.status_code == 404

    def test_share_token_endpoint_unauthenticated_rejects(self, app):
        client = TestClient(app)
        resp = client.post("/api/recommended/1/share-token", follow_redirects=False)
        assert resp.status_code in (302, 303, 401, 403)

    def test_share_token_rate_limited(self, authed_client, app):
        """Hammering share-token endpoint past 30/min returns 429."""
        conn = app.state.db
        rec_id = self._insert_suggestion(conn)

        max_in_window = _rec_api._SHARE_TOKEN_LIMITER._max_attempts
        for _ in range(max_in_window):
            r = authed_client.post(f"/api/recommended/{rec_id}/share-token")
            assert r.status_code != 429

        r = authed_client.post(f"/api/recommended/{rec_id}/share-token")
        assert r.status_code == 429

    def test_page_does_not_embed_share_urls(self, authed_client, app):
        """Neither the Watch page nor its recommendations JSON carries a pre-minted share
        link; one exists only once an admin asks for it through the share-token route."""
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

        with (
            patch("mediaman.services.arr.build.build_radarr_from_db", return_value=None),
            patch("mediaman.services.arr.build.build_sonarr_from_db", return_value=None),
        ):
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


class TestDownloadRecommendationSuccess:
    """Happy-path coverage for POST /api/recommended/{id}/download."""

    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        _rec_api._DOWNLOAD_ACTION_LIMITER.reset()
        yield
        _rec_api._DOWNLOAD_ACTION_LIMITER.reset()

    def _insert_movie_suggestion(self, conn) -> int:
        return insert_suggestion(
            conn,
            title="Inception",
            media_type="movie",
            category="trending",
            tmdb_id=27205,
            created_at="2026-01-01T00:00:00",
        )

    def _insert_tv_suggestion(self, conn) -> int:
        return insert_suggestion(
            conn,
            title="Breaking Bad",
            media_type="tv",
            category="trending",
            tmdb_id=1396,
            created_at="2026-01-01T00:00:00",
        )

    def test_add_movie_to_radarr_succeeds(self, authed_client, app):
        """A valid movie suggestion is added to Radarr and returns ok=True."""
        conn = app.state.db
        rec_id = self._insert_movie_suggestion(conn)

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.return_value = None  # success — no exception

        with patch(
            "mediaman.web.routes.recommended.api.build_radarr_from_db", return_value=mock_radarr
        ):
            resp = authed_client.post(f"/api/recommended/{rec_id}/download")

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert "Inception" in body["message"]
        mock_radarr.add_movie.assert_called_once_with(27205, "Inception")

    def test_add_tv_to_sonarr_succeeds(self, authed_client, app):
        """A valid TV suggestion is added to Sonarr and returns ok=True."""
        conn = app.state.db
        rec_id = self._insert_tv_suggestion(conn)

        mock_sonarr = MagicMock()
        mock_sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": 1396, "tvdbId": 81189}]
        mock_sonarr.get_series_by_tvdb.return_value = None
        mock_sonarr.add_series.return_value = None

        with patch(
            "mediaman.web.routes.recommended.api.build_sonarr_from_db", return_value=mock_sonarr
        ):
            resp = authed_client.post(f"/api/recommended/{rec_id}/download")

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert "Breaking Bad" in body["message"]
        mock_sonarr.add_series.assert_called_once_with(81189, "Breaking Bad")

    def test_missing_recommendation_returns_404(self, authed_client, app):
        """A request for a non-existent suggestion ID returns 404."""
        resp = authed_client.post("/api/recommended/99999/download")
        assert resp.status_code == 404
        assert resp.json()["ok"] is False

    def test_radarr_not_configured_returns_error(self, authed_client, app):
        conn = app.state.db
        rec_id = self._insert_movie_suggestion(conn)

        with patch("mediaman.web.routes.recommended.api.build_radarr_from_db", return_value=None):
            resp = authed_client.post(f"/api/recommended/{rec_id}/download")

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        assert "set up for movies" in body["error"]

    def test_sonarr_not_configured_returns_error(self, authed_client, app):
        conn = app.state.db
        rec_id = self._insert_tv_suggestion(conn)

        with patch("mediaman.web.routes.recommended.api.build_sonarr_from_db", return_value=None):
            resp = authed_client.post(f"/api/recommended/{rec_id}/download")

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        assert "set up for shows" in body["error"]

    def test_radarr_http_409_treated_as_already_exists(self, authed_client, app):
        """A 409 SafeHTTPError from Radarr is surfaced as an 'already exists' error.

        Returns HTTP 409 (not 200) so downstream clients
        treat the conflict properly instead of silently logging a
        success.
        """
        from mediaman.services.infra import SafeHTTPError

        conn = app.state.db
        rec_id = self._insert_movie_suggestion(conn)

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.side_effect = SafeHTTPError(
            status_code=409, body_snippet="already exists", url="http://radarr/api/v3/movie"
        )

        with patch(
            "mediaman.web.routes.recommended.api.build_radarr_from_db", return_value=mock_radarr
        ):
            resp = authed_client.post(f"/api/recommended/{rec_id}/download")

        assert resp.status_code == 409
        body = resp.json()
        assert body["ok"] is False
        assert "already" in body["error"].lower()

    def test_sonarr_409_safe_http_error_treated_as_already_exists(self, authed_client, app):
        """A 409 SafeHTTPError from Sonarr is surfaced as an 'already exists' error.

        Returns HTTP 409 (not 200) so downstream clients
        treat the conflict properly instead of silently logging a
        success.
        """
        from mediaman.services.infra import SafeHTTPError

        conn = app.state.db
        rec_id = self._insert_tv_suggestion(conn)

        mock_sonarr = MagicMock()
        mock_sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": 1396, "tvdbId": 81189}]
        mock_sonarr.get_series_by_tvdb.return_value = None
        mock_sonarr.add_series.side_effect = SafeHTTPError(
            status_code=409, body_snippet="already exists", url="http://sonarr/api/v3/series"
        )

        with patch(
            "mediaman.web.routes.recommended.api.build_sonarr_from_db", return_value=mock_sonarr
        ):
            resp = authed_client.post(f"/api/recommended/{rec_id}/download")

        assert resp.status_code == 409
        body = resp.json()
        assert body["ok"] is False
        assert "already" in body["error"].lower()

    def test_downloaded_at_set_on_success(self, authed_client, app):
        """A successful download stamps ``downloaded_at`` on the suggestion row."""
        conn = app.state.db
        rec_id = self._insert_movie_suggestion(conn)

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.return_value = None

        with patch(
            "mediaman.web.routes.recommended.api.build_radarr_from_db", return_value=mock_radarr
        ):
            authed_client.post(f"/api/recommended/{rec_id}/download")

        row = conn.execute(
            "SELECT downloaded_at FROM suggestions WHERE id = ?", (rec_id,)
        ).fetchone()
        assert row["downloaded_at"] is not None
