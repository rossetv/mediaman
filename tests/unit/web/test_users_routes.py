"""Targeted tests for `mediaman.web.routes.users` — supplement to test_users.py.

test_users.py already has thorough coverage of all routes. This file adds:
  - user-creation rate limiting (separate limiter with lower cap)
  - revoke-others re-issues a fresh session cookie
  - change-password issues a fresh session cookie on success

These behaviours require inspecting Set-Cookie headers which the existing
tests don't assert on.
"""

from __future__ import annotations

import pytest

from mediaman.domain.auth.session_store import create_session, validate_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.users import router as users_router
from mediaman.web.routes.users.rate_limits import (
    _PASSWORD_CHANGE_IP_LIMITER,
    _PASSWORD_CHANGE_LIMITER,
    _REAUTH_LIMITER,
    _USER_CREATE_LIMITER,
    _USER_MGMT_LIMITER,
)


def _build(app_factory, authed_client, conn, *, with_reauth: bool = True):
    """Return ``(client, token)``: the shared authed_client plus the cookie
    it stored, so tests can compare against the post-rotation cookie."""
    app = app_factory(users_router, conn=conn)
    client = authed_client(app, conn, with_reauth=with_reauth)
    token = client.cookies.get(HOST_SESSION_COOKIE)
    return client, token


class TestUserCreateRateLimit:
    """The user-creation limiter (3 per hour) fires independently of _USER_MGMT_LIMITER."""

    @pytest.fixture(autouse=True)
    def _reset_limiters(self):
        for lim in (
            _USER_CREATE_LIMITER,
            _USER_MGMT_LIMITER,
            _REAUTH_LIMITER,
            _PASSWORD_CHANGE_LIMITER,
            _PASSWORD_CHANGE_IP_LIMITER,
        ):
            lim.reset()

    def test_user_create_throttled_after_cap(self, app_factory, authed_client, conn):
        """After _USER_CREATE_LIMITER._max_attempts requests, 429 is returned."""
        client, _ = _build(app_factory, authed_client, conn)

        cap = _USER_CREATE_LIMITER._max_attempts
        for i in range(cap):
            # Different usernames to avoid 409 conflicts
            client.post(
                "/api/users",
                json={"username": f"user{i:03d}", "password": "ValidPass!99", "role": "admin"},
            )

        resp = client.post(
            "/api/users",
            json={"username": "throttled_user", "password": "ValidPass!99", "role": "admin"},
        )
        assert resp.status_code == 429
        assert resp.json()["ok"] is False


def test_duplicate_username_409_carries_message(app_factory, authed_client, conn):
    _USER_CREATE_LIMITER.reset()
    client, _ = _build(app_factory, authed_client, conn)
    body = {"username": "dupuser", "password": "ValidPass!99", "role": "admin"}
    assert client.post("/api/users", json=body).status_code == 200
    resp = client.post("/api/users", json=body)
    assert resp.status_code == 409
    data = resp.json()
    assert data["error"]
    assert data["message"] == data["error"]


class TestRevokeOthersReissueCookie:
    """POST /api/users/sessions/revoke-others must issue a fresh session cookie."""

    def test_revoke_others_sets_new_session_cookie(self, app_factory, authed_client, conn):
        client, old_token = _build(app_factory, authed_client, conn)

        resp = client.post("/api/users/sessions/revoke-others")
        assert resp.status_code == 200

        # A new cookie must have been issued
        new_cookie = resp.cookies.get(HOST_SESSION_COOKIE)
        assert new_cookie is not None
        # The new cookie must differ from the original (old session was destroyed)
        assert new_cookie != old_token

    def test_revoke_others_new_session_is_valid(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        """The re-issued session cookie is a valid, working session."""
        # This test asserts cookie re-issue, not fingerprint binding;
        # mode "off" keeps the out-of-band validate_session check (no
        # request context) from tripping the fail-closed binding path.
        monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
        client, _ = _build(app_factory, authed_client, conn)

        resp = client.post("/api/users/sessions/revoke-others")
        new_cookie = resp.cookies.get(HOST_SESSION_COOKIE)

        assert validate_session(conn, new_cookie) == "admin"

    def test_revoke_others_exactly_one_session_remains(self, app_factory, authed_client, conn):
        """After revocation there is exactly one active session (the new one)."""
        client, _ = _build(app_factory, authed_client, conn)
        # Add a second session to ensure revocation fires
        create_session(conn, "admin")

        client.post("/api/users/sessions/revoke-others")

        count = conn.execute(
            "SELECT COUNT(*) FROM admin_sessions WHERE username='admin'"
        ).fetchone()[0]
        assert count == 1


class TestChangePasswordCookie:
    """POST /api/users/change-password must re-issue a session cookie on success."""

    def test_change_password_sets_new_session_cookie(self, app_factory, authed_client, conn):
        client, old_token = _build(app_factory, authed_client, conn)

        resp = client.post(
            "/api/users/change-password",
            json={"old_password": "password1234", "new_password": "NewStrongPass!99"},
        )
        assert resp.status_code == 200
        new_cookie = resp.cookies.get(HOST_SESSION_COOKIE)
        assert new_cookie is not None
        assert new_cookie != old_token

    def test_change_password_new_session_is_valid(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        # Cookie-re-issue assertion, not fingerprint binding — mode "off"
        # so the contextless validate_session check does not trip the
        # fail-closed binding path.
        monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
        client, _ = _build(app_factory, authed_client, conn)

        resp = client.post(
            "/api/users/change-password",
            json={"old_password": "password1234", "new_password": "NewStrongPass!99"},
        )
        new_cookie = resp.cookies.get(HOST_SESSION_COOKIE)
        assert validate_session(conn, new_cookie) == "admin"
