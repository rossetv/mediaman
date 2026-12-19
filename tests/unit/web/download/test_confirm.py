"""Tests for mediaman.web.routes.download.confirm.

Covers the GET /download/{token} confirmation page:
  - valid token → confirm state
  - invalid/expired token → expired state
  - overlong token → expired state (no expensive validation)
  - suggestions DB row enriches the item
  - validate_youtube_id helper behaviour
  - rate-limit guard
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from mediaman.platform.crypto import generate_download_token
from mediaman.web.routes import download as download_routes
from mediaman.web.routes.download.confirm import (
    _DOWNLOAD_LIMITER_GET,
    _build_item_from_payload,
    _reset_arr_cache_for_tests,
    validate_youtube_id,
)
from mediaman.web.routes.download.confirm import (
    router as confirm_router,
)
from tests.helpers.factories import insert_suggestion


def _valid_token(
    secret_key: str,
    title: str = "Dune",
    media_type: str = "movie",
    tmdb_id: int | None = 42,
    recommendation_id: int | None = None,
) -> str:
    return generate_download_token(
        email="user@example.com",
        action="download",
        title=title,
        media_type=media_type,
        tmdb_id=tmdb_id,
        recommendation_id=recommendation_id,
        secret_key=secret_key,
    )


class TestValidateYoutubeId:
    def test_valid_11_char_id_returned(self):
        """A valid 11-character URL-safe base64 ID is returned unchanged."""
        assert validate_youtube_id("dQw4w9WgXcQ") == "dQw4w9WgXcQ"

    def test_none_input_returns_none(self):
        assert validate_youtube_id(None) is None

    def test_empty_string_returns_none(self):
        assert validate_youtube_id("") is None

    def test_too_short_returns_none(self):
        assert validate_youtube_id("abc") is None

    def test_too_long_returns_none(self):
        assert validate_youtube_id("dQw4w9WgXcQextra") is None

    def test_invalid_chars_returns_none(self):
        """IDs with characters outside [A-Za-z0-9_-] are rejected."""
        assert validate_youtube_id("dQw4w9WgX!@") is None

    def test_underscore_and_hyphen_allowed(self):
        """Underscores and hyphens are valid URL-safe base64 characters."""
        # Exactly 11 chars with underscore and hyphen
        assert validate_youtube_id("abc_def-ghi") == "abc_def-ghi"


_CONFIRM_MODULE = "mediaman.web.routes.download.confirm"


class TestDownloadPageConfirm:
    @pytest.fixture(autouse=True)
    def _arr_stubs(self):
        """Patch Arr infrastructure boundaries and reset per-process caches.

        Every test in this class exercises the confirm page at the HTTP layer;
        none of them care about Radarr/Sonarr state.  Patching the two
        TTL-cached helpers (rather than their four internal callees) keeps
        each test body free of infrastructure mocks.
        """
        _reset_arr_cache_for_tests()
        _DOWNLOAD_LIMITER_GET.reset()
        with (
            patch(f"{_CONFIRM_MODULE}._get_radarr_cache_cached", return_value={}),
            patch(f"{_CONFIRM_MODULE}._get_sonarr_cache_cached", return_value={}),
            patch(f"{_CONFIRM_MODULE}.compute_download_state", return_value=None),
        ):
            yield
        _reset_arr_cache_for_tests()

    def test_valid_token_returns_confirm_state(self, app_factory, conn, secret_key, templates_stub):
        """GET with a valid token renders the confirm state."""
        app = app_factory(confirm_router, conn=conn, state_extras={"templates": templates_stub})
        client = TestClient(app)
        token = _valid_token(secret_key)

        resp = client.get(f"/download/{token}")

        assert resp.status_code == 200
        ctx = resp.json()
        assert ctx["state"] == "confirm"
        assert ctx["item"]["title"] == "Dune"

    def test_a_link_naming_an_account_promises_the_email_to_it(
        self, app_factory, conn, secret_key, templates_stub
    ):
        uid = conn.execute(
            "INSERT INTO admin_users (username, password_hash, role, created_at, email)"
            " VALUES ('viewer', 'x', 'viewer', '2026-01-01', 'viewer@example.com')"
        ).lastrowid
        conn.commit()
        app = app_factory(confirm_router, conn=conn, state_extras={"templates": templates_stub})
        token = generate_download_token(
            user_id=uid,
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=None,
            secret_key=secret_key,
        )

        ctx = TestClient(app).get(f"/download/{token}").json()

        assert ctx["item"]["notify_by_email"] is True

    def test_unverifiable_token_renders_invalid_state(self, app_factory, conn, templates_stub):
        app = app_factory(confirm_router, conn=conn, state_extras={"templates": templates_stub})
        client = TestClient(app)

        resp = client.get("/download/this-is-not-a-valid-token")
        assert resp.status_code == 200
        ctx = resp.json()
        assert ctx["state"] == "invalid"
        assert ctx["item"] is None

    def test_overlong_token_renders_invalid_state(self, app_factory, conn, templates_stub):
        """Tokens over 4096 chars are rejected before signature validation."""
        app = app_factory(confirm_router, conn=conn, state_extras={"templates": templates_stub})
        client = TestClient(app)

        resp = client.get(f"/download/{'x' * 4097}")
        assert resp.status_code == 200
        ctx = resp.json()
        assert ctx["state"] == "invalid"

    def test_genres_json_is_parsed_into_list(self, app_factory, conn, secret_key, templates_stub):
        """Genres stored as JSON string are expanded into genres_list."""
        # Insert a suggestion row with genres
        rec_id = insert_suggestion(
            conn,
            title="Dune",
            media_type="movie",
            year=2021,
            genres='["Sci-Fi","Drama"]',
            created_at="2024-01-01",
        )

        token = generate_download_token(
            email="user@example.com",
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=rec_id,  # look up suggestions by factory-assigned id
            secret_key=secret_key,
        )

        app = app_factory(confirm_router, conn=conn, state_extras={"templates": templates_stub})
        client = TestClient(app)
        resp = client.get(f"/download/{token}")

        assert resp.status_code == 200
        ctx = resp.json()
        assert ctx["state"] == "confirm"
        assert "Sci-Fi" in ctx["item"]["genres_list"]


@pytest.mark.parametrize(
    ("written", "reads_row"),
    [("id", True), ("text", True), ("junk", False), ("zero", False), ("none", False)],
)
def test_suggestion_id_in_a_token_is_read_whether_int_or_digit_text(conn, written, reads_row):
    rec_id = insert_suggestion(
        conn, title="Dune", media_type="movie", description="Spice", created_at="2024-01-01"
    )
    sid = {
        "id": rec_id,
        "text": str(rec_id),
        "junk": "4x2",
        "zero": 0,
        "none": None,
    }[written]
    payload = {"title": "Dune", "mt": "movie", "sid": sid}

    item = _build_item_from_payload(payload, conn, "k")

    assert (item["description"] == "Spice") is reads_row


@pytest.mark.parametrize(
    ("limiter", "method", "url"),
    [
        ("_DOWNLOAD_LIMITER_GET", "GET", "/download/any-token"),
        ("_DOWNLOAD_LIMITER_POST", "POST", "/download/any-token"),
        ("_DOWNLOAD_STATUS_LIMITER", "GET", "/api/download/status?service=radarr&tmdb_id=1"),
    ],
)
def test_too_many_requests_says_when_to_come_back(
    app_factory, conn, templates_stub, limiter, method, url
):
    app = app_factory(download_routes.router, conn=conn, state_extras={"templates": templates_stub})
    with patch.object(getattr(download_routes, limiter), "check", return_value=False):
        resp = TestClient(app).request(method, url)

    assert resp.status_code == 429
    assert resp.headers["Retry-After"] == "60"


class TestTrailerKeyValidation:
    """Trailer key must be exactly 11 URL-safe base64 characters."""

    def _validate(self, key: str) -> bool:
        return validate_youtube_id(key) is not None

    def test_valid_11_char_key_accepted(self):
        assert self._validate("dQw4w9WgXcQ")

    def test_10_char_key_rejected(self):
        assert not self._validate("dQw4w9WgXc")

    def test_12_char_key_rejected(self):
        assert not self._validate("dQw4w9WgXcQQ")

    def test_key_with_invalid_chars_rejected(self):
        assert not self._validate("dQw4w9WgX!Q")

    def test_none_returns_none(self):
        assert validate_youtube_id(None) is None

    def test_empty_string_returns_none(self):
        assert validate_youtube_id("") is None
