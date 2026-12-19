"""Sign-in says a session ended only to a browser whose session was turned down."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session, destroy_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.auth import _limiter
from mediaman.web.routes.auth import router as auth_router
from mediaman.web.routes.library import router as library_router

_WEB = Path(mediaman.web.__file__).parent
_EXPIRED = "You were signed out. Sign in again to carry on."
_SAFETY = "You were signed out for safety."


@pytest.fixture
def client(app_factory, conn):
    _limiter.reset()
    # /login sends visitors to /setup until an admin exists.
    create_user(conn, "admin", "test-password-long-enough", enforce_policy=False)
    templates = Jinja2Templates(directory=str(_WEB / "templates"))
    app = app_factory(auth_router, library_router, conn=conn, state_extras={"templates": templates})
    return TestClient(app)


def _landing(client) -> str:
    """Where a visit to a signed-in page ends up, and the sign-in page it shows."""
    resp = client.get("/library", follow_redirects=False)
    assert resp.status_code == 302
    return resp.headers["location"]


def test_a_visit_with_no_session_says_nothing_of_one_ending(client):
    to = _landing(client)
    assert "out=" not in to
    assert _EXPIRED not in client.get(to).text


@pytest.mark.parametrize("ended", ["unknown", "signed out elsewhere"])
def test_a_session_turned_down_is_said_to_have_ended(client, conn, ended):
    if ended == "unknown":
        token = "not-a-session"
    else:
        create_user(conn, "alice", "test-password-long-enough", enforce_policy=False)
        token = create_session(conn, "alice", user_agent="testclient", client_ip="testclient")
        destroy_session(conn, token)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    to = _landing(client)
    assert to == "/login?out=expired&next=%2Flibrary"
    assert _EXPIRED in client.get(to).text


@pytest.mark.parametrize("query", ["?next=/history", "?out=1", "?out=1&next=/history"])
def test_a_plain_sign_in_or_a_log_out_says_nothing_of_it(client, query):
    assert _EXPIRED not in client.get("/login" + query).text


def test_a_session_dropped_for_safety_says_only_why(client):
    html = client.get("/login?out=safety&next=/history").text
    assert _SAFETY in html and _EXPIRED not in html
