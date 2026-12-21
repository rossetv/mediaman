"""A flagged admin is funnelled away from pages, but not from the token-authorised unsubscribe."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user, set_must_change_password
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import init_db, set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.force_password_change import ForcePasswordChangeMiddleware


@pytest.fixture
def client(db_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    conn = init_db(str(db_path))
    create_user(conn, "alice", "correct-password-99", enforce_policy=False)
    set_must_change_password(conn, "alice", True)
    set_connection(conn)
    app = FastAPI()
    app.add_middleware(ForcePasswordChangeMiddleware)

    @app.get("/unsubscribe")
    @app.post("/unsubscribe")
    @app.get("/unsubscribe-other")
    @app.get("/library")
    def _page():
        return {"ok": True}

    c = TestClient(app)
    c.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "alice"))
    return c


def test_unsubscribe_is_not_redirected_for_a_flagged_user(client):
    assert client.get("/unsubscribe?token=t", follow_redirects=False).status_code == 200
    assert client.post("/unsubscribe", data={"token": "t"}).status_code == 200


def test_other_pages_still_redirect_a_flagged_user(client):
    resp = client.get("/library", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/force-password-change"
    # only the exact unsubscribe path is exempt, not anything that starts with it
    assert client.get("/unsubscribe-other", follow_redirects=False).status_code == 302


def test_the_session_check_runs_on_the_guards_own_threads(client, monkeypatch):
    from mediaman.web.middleware import viewer_guard

    seen = []
    real = viewer_guard.anyio.to_thread.run_sync

    async def spy(func, *args, limiter=None, **kwargs):
        seen.append(limiter)
        return await real(func, *args, limiter=limiter, **kwargs)

    monkeypatch.setattr(viewer_guard.anyio.to_thread, "run_sync", spy)

    client.get("/library", follow_redirects=False)

    assert seen == [viewer_guard._SESSION_CHECKS]


def test_a_flagged_user_on_the_way_to_approve_claude_comes_back_to_it(client):
    token = "abc.DEF-123_x"
    resp = client.get(f"/oauth/consent?req={token}", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == (
        "/force-password-change?next=%2Foauth%2Fconsent%3Freq%3Dabc.DEF-123_x"
    )


def test_a_consent_address_that_is_not_a_safe_return_path_is_not_carried(client):
    resp = client.get("/oauth/consent?req=a%0Ab\\x", follow_redirects=False)
    assert resp.headers["location"] == "/force-password-change"
