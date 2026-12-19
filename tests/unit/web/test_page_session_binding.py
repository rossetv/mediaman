"""Regression tests for session fingerprint binding on page routes.

Previously each page route called ``validate_session(conn, token)`` with
no UA/IP, which silently bypassed the fingerprint check. These tests
exercise the new `mediaman.domain.auth.middleware.resolve_page_session`
helper via a real page route (``/library``, which redirects to Watch once the session holds) to confirm a stolen cookie
replayed from a different User-Agent is redirected to ``/login`` rather
than granted access.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.library import router as library_router


def _issue_session(conn, *, ua: str, ip: str) -> str:
    create_user(conn, "alice", "test-password-long-enough", enforce_policy=False)
    return create_session(conn, "alice", user_agent=ua, client_ip=ip)


class TestPageSessionBinding:
    def test_library_accepts_matching_fingerprint(self, app_factory, conn, templates_stub):
        # Use the client_ip TestClient actually reports ("testclient") so the
        # IP-prefix component of the fingerprint matches.
        token = _issue_session(conn, ua="Mozilla/5.0 Firefox", ip="testclient")

        app = app_factory(library_router, conn=conn, state_extras={"templates": templates_stub})
        client = TestClient(app, raise_server_exceptions=True)
        client.cookies.set(HOST_SESSION_COOKIE, token)

        resp = client.get(
            "/library",
            headers={"User-Agent": "Mozilla/5.0 Firefox"},
            follow_redirects=False,
        )
        # Past the session check the page is served, not a redirect to /login.
        assert resp.status_code == 200

    def test_library_redirects_on_different_ua(self, app_factory, conn, templates_stub):
        """Stolen cookie replayed with a different UA → redirect to /login, which says why once."""
        token = _issue_session(conn, ua="Mozilla/5.0 Firefox", ip="testclient")

        app = app_factory(library_router, conn=conn, state_extras={"templates": templates_stub})
        client = TestClient(app, raise_server_exceptions=True)
        client.cookies.set(HOST_SESSION_COOKIE, token)

        resp = client.get(
            "/library",
            headers={"User-Agent": "curl/8.0 attacker"},
            follow_redirects=False,
        )
        assert resp.status_code == 302
        assert resp.headers["location"] == "/login?out=safety&next=%2Flibrary"

        # The session is gone now, so the next refusal says only that it ended.
        again = client.get("/library", follow_redirects=False)
        assert again.headers["location"] == "/login?out=expired&next=%2Flibrary"

    def test_library_redirects_when_no_cookie(self, app_factory, conn, templates_stub):
        app = app_factory(library_router, conn=conn, state_extras={"templates": templates_stub})
        client = TestClient(app, raise_server_exceptions=True)

        resp = client.get("/library", follow_redirects=False)
        assert resp.status_code == 302
        assert resp.headers["location"] == "/login?next=%2Flibrary"
