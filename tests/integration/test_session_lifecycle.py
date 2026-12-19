"""Integration: login → use session → logout → session destroyed.

Exercises the full auth seam through real HTTP routes + real DB:
  POST /login  →  session created in DB  →  cookie returned
  GET /api/downloads  →  session validated against DB
  POST /api/auth/logout  →  session destroyed in DB  →  cookie cleared
  GET /api/downloads (after logout)  →  401

The plain-http cycle sets MEDIAMAN_FORCE_SECURE_COOKIES=false; the default,
Secure cycle talks to https://testserver so the client sends its Secure
``__Host-`` cookie back.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.web.cookies import HOST_SESSION_COOKIE, PLAIN_SESSION_COOKIE
from mediaman.web.middleware.legacy_session_cookie import LegacySessionCookieMiddleware
from mediaman.web.routes.auth import router as auth_router
from mediaman.web.routes.downloads import router as downloads_router

_TPL_DIR = Path(__file__).parent.parent.parent / "src" / "mediaman" / "web" / "templates"


def _app(app_factory, conn):
    """The auth + downloads routers render via app.state.templates; load
    real templates from disk so the login error / logout pages render."""
    return app_factory(
        auth_router,
        downloads_router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_TPL_DIR))},
    )


class TestSessionLifecycle:
    def test_login_use_logout_cycle(self, app_factory, conn, monkeypatch):
        """Full session lifecycle: login, authenticated call, logout, then 401."""
        monkeypatch.setenv("MEDIAMAN_FORCE_SECURE_COOKIES", "false")

        create_user(conn, "admin", "P@ssw0rd!Str0ng", enforce_policy=False)

        app = _app(app_factory, conn)
        # follow_redirects=True so login POST redirects us transparently.
        client = TestClient(app, raise_server_exceptions=True, follow_redirects=False)

        # 1. Login → expect redirect to / and a session cookie.
        resp = client.post("/login", data={"username": "admin", "password": "P@ssw0rd!Str0ng"})
        assert resp.status_code in (302, 303)
        session_cookie = client.cookies.get(PLAIN_SESSION_COOKIE)
        assert session_cookie, "session cookie must be set after successful login"

        # Verify the session row exists in the DB.
        from mediaman.domain.auth.session_store import _hash_token

        token_hash = _hash_token(session_cookie)
        row = conn.execute(
            "SELECT username FROM admin_sessions WHERE token_hash=?", (token_hash,)
        ).fetchone()
        assert row is not None
        assert row["username"] == "admin"

        # 2. Authenticated request — downloads API must return 200.
        resp = client.get("/api/downloads")
        assert resp.status_code == 200

        # 3. Logout → redirect to /login, cookie cleared.
        resp = client.post("/api/auth/logout")
        assert resp.status_code in (302, 303)
        # The Set-Cookie header must clear the session_token.
        set_cookie_header = resp.headers.get("set-cookie", "")
        assert PLAIN_SESSION_COOKIE in set_cookie_header

        # Session row must be gone.
        row_after = conn.execute(
            "SELECT username FROM admin_sessions WHERE token_hash=?", (token_hash,)
        ).fetchone()
        assert row_after is None

        # 4. Subsequent API call must be rejected now the session is gone.
        resp = client.get("/api/downloads")
        assert resp.status_code == 401

    def test_a_secure_cycle_uses_the_host_cookie_and_expires_the_plain_one(
        self, app_factory, conn, monkeypatch
    ):
        """After the upgrade: the old cookie is no session, is expired, and signing in works."""
        monkeypatch.delenv("MEDIAMAN_FORCE_SECURE_COOKIES", raising=False)
        create_user(conn, "admin", "P@ssw0rd!Str0ng", enforce_policy=False)
        app = _app(app_factory, conn)
        app.add_middleware(LegacySessionCookieMiddleware)
        client = TestClient(app, base_url="https://testserver", follow_redirects=False)

        # A browser from before the upgrade: a plain cookie of a session still in the DB.
        from mediaman.domain.auth.session_store import create_session

        client.cookies.set(PLAIN_SESSION_COOKIE, create_session(conn, "admin"))
        resp = client.get("/api/downloads")
        assert resp.status_code == 401
        expired = [
            h
            for h in resp.headers.get_list("set-cookie")
            if h.startswith(f"{PLAIN_SESSION_COOKIE}=")
        ]
        assert len(expired) == 1
        assert "max-age=0" in expired[0].lower()
        client.cookies.delete(PLAIN_SESSION_COOKIE)

        resp = client.post("/login", data={"username": "admin", "password": "P@ssw0rd!Str0ng"})
        assert resp.status_code in (302, 303)
        assert client.cookies.get(HOST_SESSION_COOKIE)
        assert client.get("/api/downloads").status_code == 200

        resp = client.post("/api/auth/logout")
        assert resp.status_code in (302, 303)
        assert HOST_SESSION_COOKIE not in client.cookies
        assert client.get("/api/downloads").status_code == 401

    def test_invalid_session_is_rejected(self, app_factory, conn):
        """A fabricated / unknown session token returns 401."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)
        client.cookies.set(HOST_SESSION_COOKIE, "this-is-not-a-valid-token")

        resp = client.get("/api/downloads")
        assert resp.status_code == 401

    def test_logout_without_session_returns_401(self, app_factory, conn):
        """Logout with no active session cookie returns 401 — not a CSRF-able reset."""
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)

        resp = client.post("/api/auth/logout")
        assert resp.status_code == 401
