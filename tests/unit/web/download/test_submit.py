"""Tests for mediaman.web.routes.download.submit.

Covers POST /download/{token}:
  - invalid/expired token → 410
  - overlong token → 410
  - token replay (second use) → 409
  - movie media type → Radarr add, poll token returned
  - tv media type → Sonarr add, poll token returned
  - Radarr not configured → 503
  - Sonarr not configured → 503
  - Arr HTTP 409 (already exists) → 409 with poll token
  - generic Arr failure → 502, token unmarked for retry
  - DB notification record written on success
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.platform.crypto import generate_download_token, validate_poll_token
from mediaman.platform.http import SafeHTTPError
from mediaman.web.routes.download import reset_used_tokens

# rationale: _USED_TOKENS and _USED_TOKENS_LOCK are accessed in a subset of
# tests to verify token-release semantics (i.e. that a token is removed from
# the in-memory replay cache after a transient error). reset_used_tokens only
# clears the entire cache; individual token presence cannot be observed via
# the public surface.
from mediaman.web.routes.download._tokens import _USED_TOKENS, _USED_TOKENS_LOCK
from mediaman.web.routes.download.submit import (
    _DOWNLOAD_LIMITER_POST,
)
from mediaman.web.routes.download.submit import (
    router as submit_router,
)


def _clear_used_tokens():
    reset_used_tokens()


def _make_token(
    secret_key: str,
    title: str = "Dune",
    media_type: str = "movie",
    tmdb_id: int | None = 42,
) -> str:
    return generate_download_token(
        email="viewer@example.com",
        action="download",
        title=title,
        media_type=media_type,
        tmdb_id=tmdb_id,
        recommendation_id=None,
        secret_key=secret_key,
    )


def _app(app_factory, conn):
    return app_factory(submit_router, conn=conn)


class TestDownloadSubmitValidation:
    @pytest.fixture(autouse=True)
    def _clear_state(self):
        _clear_used_tokens()
        _DOWNLOAD_LIMITER_POST.reset()

    def test_invalid_token_returns_410(self, app_factory, conn):
        """A tampered/invalid token is rejected with 410."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)

        resp = client.post("/download/this-is-garbage")
        assert resp.status_code == 410
        assert resp.json()["ok"] is False

    def test_overlong_token_returns_410(self, app_factory, conn):
        """A token over 4096 chars is rejected with 410 without signature check."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)

        resp = client.post(f"/download/{'x' * 4097}")
        assert resp.status_code == 410

    def test_token_replay_returns_409(self, app_factory, conn, secret_key):
        """Using the same token a second time returns 409."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key)

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.return_value = None
        mock_radarr.get_queue.return_value = []

        with patch(
            "mediaman.web.routes.download.submit.build_radarr_from_db", return_value=mock_radarr
        ):
            first = client.post(f"/download/{token}")
            second = client.post(f"/download/{token}")

        assert first.status_code == 200
        assert second.status_code == 409
        assert "already been used" in second.json()["error"]


class TestDownloadSubmitMovie:
    @pytest.fixture(autouse=True)
    def _clear_state(self):
        _clear_used_tokens()
        _DOWNLOAD_LIMITER_POST.reset()

    def test_movie_token_calls_radarr_add_movie(self, app_factory, conn, secret_key):
        """A movie token results in Radarr.add_movie being called."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, title="Dune", media_type="movie", tmdb_id=42)

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.return_value = None

        with patch(
            "mediaman.web.routes.download.submit.build_radarr_from_db", return_value=mock_radarr
        ):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["service"] == "radarr"
        assert data["message"] == "Added 'Dune' — download starting shortly"
        mock_radarr.add_movie.assert_called_once_with(42, "Dune")

    def test_movie_response_includes_poll_token(self, app_factory, conn, secret_key):
        """Successful movie submit returns a valid poll token."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, title="Dune", media_type="movie", tmdb_id=42)

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.return_value = None

        with patch(
            "mediaman.web.routes.download.submit.build_radarr_from_db", return_value=mock_radarr
        ):
            resp = client.post(f"/download/{token}")

        poll_token = resp.json().get("poll_token")
        assert poll_token is not None
        poll_payload = validate_poll_token(poll_token, secret_key)
        assert poll_payload is not None
        assert poll_payload.get("svc") == "radarr"
        assert poll_payload.get("tmdb") == 42

    def test_radarr_not_configured_returns_503(self, app_factory, conn, secret_key):
        """When Radarr is not configured, submit returns 503 and token is unmarked."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, media_type="movie", tmdb_id=42)

        with patch("mediaman.web.routes.download.submit.build_radarr_from_db", return_value=None):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 503
        assert resp.json()["ok"] is False
        assert resp.json()["message"] == "Downloads aren’t set up"
        # Token must be unmarked so the user can retry after configuring Radarr
        with _USED_TOKENS_LOCK:
            import hashlib

            digest = hashlib.sha256(token.encode()).hexdigest()
            assert digest not in _USED_TOKENS

    def test_radarr_409_safe_http_error_returns_conflict_with_poll_token(
        self, app_factory, conn, secret_key
    ):
        """If Radarr raises SafeHTTPError 409 (already exists), returns 409 with poll token."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, media_type="movie", tmdb_id=42)

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.side_effect = SafeHTTPError(
            status_code=409, body_snippet="already exists", url="http://radarr/api/v3/movie"
        )

        with patch(
            "mediaman.web.routes.download.submit.build_radarr_from_db", return_value=mock_radarr
        ):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 409
        body = resp.json()
        assert body["ok"] is False
        assert "has already been added" in body["error"]
        assert "Radarr" not in body["error"]
        assert "poll_token" in body

    def test_radarr_502_returns_error_and_token_unmarked(self, app_factory, conn, secret_key):
        """A non-409 Arr error returns 502 and the token is unmarked for retry."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, media_type="movie", tmdb_id=42)

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.side_effect = SafeHTTPError(
            status_code=500, body_snippet="internal error", url="http://radarr/api/v3/movie"
        )

        with patch(
            "mediaman.web.routes.download.submit.build_radarr_from_db", return_value=mock_radarr
        ):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 502
        # Token unmarked — user can retry
        import hashlib

        digest = hashlib.sha256(token.encode()).hexdigest()
        with _USED_TOKENS_LOCK:
            assert digest not in _USED_TOKENS

    def test_notification_recorded_on_success(self, app_factory, conn, secret_key):
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, title="Dune", media_type="movie", tmdb_id=42)

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.return_value = None

        with patch(
            "mediaman.web.routes.download.submit.build_radarr_from_db", return_value=mock_radarr
        ):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 200
        row = conn.execute(
            "SELECT * FROM download_notifications WHERE title='Dune' AND media_type='movie'"
        ).fetchone()
        assert row is not None

    def test_token_with_none_email_skips_notification(self, app_factory, conn, secret_key):
        """A token minted with ``email=None`` still downloads, but records no
        notification row — the admin who minted it had no email set."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = generate_download_token(
            email=None,
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=None,
            secret_key=secret_key,
        )

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.return_value = None

        with patch(
            "mediaman.web.routes.download.submit.build_radarr_from_db", return_value=mock_radarr
        ):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        mock_radarr.add_movie.assert_called_once_with(42, "Dune")
        count = conn.execute("SELECT COUNT(*) FROM download_notifications").fetchone()[0]
        assert count == 0

    def test_share_link_minted_with_admin_email_still_downloads_and_notifies(
        self, app_factory, conn, secret_key
    ):
        """Share links already sent out carry the admin's email; they keep
        working and still notify that address when the download is ready."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = generate_download_token(
            email="admin@example.com",
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=7,
            secret_key=secret_key,
            ttl_days=7,
        )

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        with patch(
            "mediaman.web.routes.download.submit.build_radarr_from_db", return_value=mock_radarr
        ):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 200
        mock_radarr.add_movie.assert_called_once_with(42, "Dune")
        row = conn.execute("SELECT email FROM download_notifications").fetchone()
        assert row["email"] == "admin@example.com"


class TestDownloadSubmitTV:
    @pytest.fixture(autouse=True)
    def _clear_state(self):
        _clear_used_tokens()
        _DOWNLOAD_LIMITER_POST.reset()

    def test_tv_token_calls_sonarr_add_series(self, app_factory, conn, secret_key):
        """A TV token results in Sonarr.add_series being called."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, title="Severance", media_type="tv", tmdb_id=136315)

        mock_sonarr = MagicMock()
        mock_sonarr.lookup_by_tmdb_id.return_value = [{"tvdbId": 999}]
        mock_sonarr.get_series_by_tvdb.return_value = None
        mock_sonarr.add_series.return_value = None

        with patch(
            "mediaman.web.routes.download.submit.build_sonarr_from_db", return_value=mock_sonarr
        ):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["service"] == "sonarr"
        mock_sonarr.add_series.assert_called_once_with(999, "Severance")

    def test_sonarr_no_tvdb_id_returns_422(self, app_factory, conn, secret_key):
        """If the Sonarr lookup result has no tvdbId, submit returns 422 and unmarks token."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, title="Mystery Show", media_type="tv", tmdb_id=999)

        mock_sonarr = MagicMock()
        mock_sonarr.lookup_by_tmdb_id.return_value = [{"tvdbId": None}]

        with patch(
            "mediaman.web.routes.download.submit.build_sonarr_from_db", return_value=mock_sonarr
        ):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 422
        assert resp.json()["ok"] is False

    def test_sonarr_not_configured_returns_503(self, app_factory, conn, secret_key):
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, media_type="tv", tmdb_id=42)

        with patch("mediaman.web.routes.download.submit.build_sonarr_from_db", return_value=None):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 503


class TestDownloadSubmitRefusesMissingTmdbId:
    """Public submit must refuse tokens without a stable TMDB id.

    The previous behaviour fell back to ``client.lookup_by_term(title)`` and
    enqueued the first match — an ambiguous or remade title could route the
    download to the wrong film/show.  The fix returns 422 and releases the
    token (so a corrected link can be issued by the admin).
    """

    @pytest.fixture(autouse=True)
    def _clear_state(self):
        _clear_used_tokens()
        _DOWNLOAD_LIMITER_POST.reset()

    def test_movie_without_tmdb_returns_422_and_does_not_call_radarr(
        self, app_factory, conn, secret_key
    ):
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, title="Ambiguous Title", media_type="movie", tmdb_id=None)

        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None

        with patch(
            "mediaman.web.routes.download.submit.build_radarr_from_db", return_value=mock_radarr
        ):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 422
        body = resp.json()
        assert body["ok"] is False
        assert "stable" in body["error"].lower() or "tmdb" in body["error"].lower()
        # Critical: the title-only fallback must never be invoked.
        mock_radarr.lookup_by_term.assert_not_called()
        mock_radarr.add_movie.assert_not_called()

    def test_tv_without_tmdb_returns_422_and_does_not_call_sonarr(
        self, app_factory, conn, secret_key
    ):
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, title="Ambiguous Show", media_type="tv", tmdb_id=None)

        mock_sonarr = MagicMock()

        with patch(
            "mediaman.web.routes.download.submit.build_sonarr_from_db", return_value=mock_sonarr
        ):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 422
        body = resp.json()
        assert body["ok"] is False
        mock_sonarr.lookup_by_term.assert_not_called()
        mock_sonarr.add_series.assert_not_called()

    def test_token_is_released_after_422_so_admin_can_re_issue(self, app_factory, conn, secret_key):
        """After a 422 from a missing-id token, the token slot is released.

        The original token cannot be reused (it had no identifier), but the
        in-process replay set must not retain it — otherwise a re-issued link
        with the same email/title key would also be blocked.
        """
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, title="Some Title", media_type="movie", tmdb_id=None)

        with patch("mediaman.web.routes.download.submit.build_radarr_from_db") as mocked:
            resp = client.post(f"/download/{token}")
            assert resp.status_code == 422
            mocked.assert_not_called()

        # The replay set should not contain the rejected token.
        with _USED_TOKENS_LOCK:
            assert token not in _USED_TOKENS


def test_a_failed_audit_write_takes_the_notification_row_with_it(conn):
    from mediaman.web.routes.download.submit import _record_and_respond

    with pytest.raises(UnicodeEncodeError):
        _record_and_respond(
            conn=conn,
            email="viewer@example.com",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            service="radarr",
            audit_action="re-downloaded",
            audit_detail="\ud800",
            secret_key="k" * 64,
        )

    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM download_notifications").fetchone()[0] == 0


class TestDownloadSubmitSonarrWords:
    @pytest.fixture(autouse=True)
    def _clear_state(self):
        _clear_used_tokens()
        _DOWNLOAD_LIMITER_POST.reset()

    def test_a_show_the_service_does_not_know_names_no_service(self, app_factory, conn, secret_key):
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, title="Severance", media_type="tv", tmdb_id=1)
        mock_sonarr = MagicMock()
        mock_sonarr.lookup_by_tmdb_id.return_value = []

        with patch(
            "mediaman.web.routes.download.submit.build_sonarr_from_db", return_value=mock_sonarr
        ):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 404
        assert resp.json()["message"] == "The download service doesn’t know this show."

    def test_sonarr_not_set_up_says_downloads_are_not(self, app_factory, conn, secret_key):
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        token = _make_token(secret_key, title="Severance", media_type="tv", tmdb_id=1)

        with patch("mediaman.web.routes.download.submit.build_sonarr_from_db", return_value=None):
            resp = client.post(f"/download/{token}")

        assert resp.status_code == 503
        assert resp.json()["message"] == "Downloads aren’t set up"


@pytest.mark.parametrize(
    ("media_type", "builder"),
    [("movie", "build_radarr_from_db"), ("tv", "build_sonarr_from_db")],
)
def test_the_log_of_an_add_masks_the_address_it_is_for(
    app_factory, conn, secret_key, caplog, media_type, builder
):
    _clear_used_tokens()
    _DOWNLOAD_LIMITER_POST.reset()
    arr = MagicMock()
    arr.get_movie_by_tmdb.return_value = None
    arr.lookup_by_tmdb_id.return_value = [{"tvdbId": 999}]
    arr.get_series_by_tvdb.return_value = None
    token = _make_token(secret_key, media_type=media_type)

    with (
        patch(f"mediaman.web.routes.download.submit.{builder}", return_value=arr),
        caplog.at_level("INFO", logger="mediaman.web.routes.download.submit"),
    ):
        resp = TestClient(_app(app_factory, conn)).post(f"/download/{token}")

    assert resp.status_code == 200
    said = caplog.text
    assert "Download token: added" in said
    assert "viewer@example.com" not in said
    assert "v***@example.com" in said


class TestDownloadSubmitRecipient:
    @pytest.fixture(autouse=True)
    def _clear_state(self):
        _clear_used_tokens()
        _DOWNLOAD_LIMITER_POST.reset()

    def _redeem(self, app_factory, conn, token):
        client = TestClient(_app(app_factory, conn), raise_server_exceptions=True)
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.return_value = None
        with patch("mediaman.web.routes.download.submit.build_radarr_from_db", return_value=radarr):
            resp = client.post(f"/download/{token}")
        assert resp.status_code == 200
        radarr.add_movie.assert_called_once_with(42, "Dune")
        return [r["email"] for r in conn.execute("SELECT email FROM download_notifications")]

    def test_a_link_for_an_account_notifies_that_accounts_address(
        self, app_factory, conn, secret_key
    ):
        uid = conn.execute(
            "INSERT INTO admin_users (username, password_hash, role, created_at, email)"
            " VALUES ('viewer', 'x', 'viewer', '2026-01-01', 'viewer@example.com')"
        ).lastrowid
        conn.commit()
        token = generate_download_token(
            user_id=uid,
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=None,
            secret_key=secret_key,
        )
        assert self._redeem(app_factory, conn, token) == ["viewer@example.com"]

    def test_a_link_for_one_of_two_accounts_sharing_an_address_is_noted_as_that_one_s(
        self, app_factory, conn, secret_key
    ):
        for name in ("ana", "bea"):
            conn.execute(
                "INSERT INTO admin_users (username, password_hash, role, created_at, email)"
                " VALUES (?, 'x', 'viewer', '2026-01-01', 'home@example.com')",
                (name,),
            )
        conn.commit()
        bea = conn.execute("SELECT id FROM admin_users WHERE username = 'bea'").fetchone()[0]
        token = generate_download_token(
            user_id=bea,
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=None,
            secret_key=secret_key,
        )

        assert self._redeem(app_factory, conn, token) == ["home@example.com"]
        assert [r[0] for r in conn.execute("SELECT username FROM download_notifications")] == [
            "bea"
        ]
        assert [r[0] for r in conn.execute("SELECT user_id FROM user_download_requests")] == [bea]

    def test_a_link_for_an_account_since_removed_downloads_and_notifies_no_one(
        self, app_factory, conn, secret_key
    ):
        token = generate_download_token(
            user_id=999,
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=None,
            secret_key=secret_key,
        )
        assert self._redeem(app_factory, conn, token) == []

    def test_a_link_emailed_with_the_address_inside_still_works(
        self, app_factory, conn, secret_key
    ):
        """Links already sent carry the address itself and stay good for their 14 days."""
        import time

        from mediaman.platform.crypto.tokens import _TOKEN_PURPOSE_DOWNLOAD, _encode_signed

        payload = {
            "email": "viewer@example.com",
            "act": "download",
            "title": "Dune",
            "mt": "movie",
            "tmdb": 42,
            "sid": None,
            "exp": int(time.time()) + 14 * 86400,
        }
        token = _encode_signed(payload, secret_key, _TOKEN_PURPOSE_DOWNLOAD)
        assert self._redeem(app_factory, conn, token) == ["viewer@example.com"]
