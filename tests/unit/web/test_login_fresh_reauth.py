"""A password sign-in counts as a recent re-authentication; /login goes to setup with no users."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.web.routes.auth import _limiter
from mediaman.web.routes.auth import router as auth_router

_PASSWORD = "correct horse battery 1"


@pytest.fixture
def client(app_factory, conn):
    _limiter.reset()
    templates = Jinja2Templates(directory=str(Path(mediaman.web.__file__).parent / "templates"))
    app = app_factory(auth_router, conn=conn, state_extras={"templates": templates})
    return TestClient(app, follow_redirects=False)


def _session_token(resp) -> str:
    for header in resp.headers.get_list("set-cookie"):
        name, _, rest = header.partition("=")
        if name.endswith("session_token"):
            return rest.split(";")[0]
    raise AssertionError(resp.headers.get_list("set-cookie"))


def test_password_sign_in_is_a_recent_reauth(client, conn):
    create_user(conn, "admin", _PASSWORD, enforce_policy=False)
    resp = client.post("/login", data={"username": "admin", "password": _PASSWORD})
    assert resp.status_code == 302
    assert has_recent_reauth(conn, _session_token(resp), "admin")


def test_refused_sign_in_grants_nothing(client, conn):
    create_user(conn, "admin", _PASSWORD, enforce_policy=False)
    client.post("/login", data={"username": "admin", "password": "wrong"})
    assert conn.execute("SELECT COUNT(*) FROM reauth_tickets").fetchone()[0] == 0


def test_login_page_goes_to_setup_with_no_users(client):
    resp = client.get("/login")
    assert resp.status_code == 302
    assert resp.headers["location"] == "/setup"


def test_login_page_shows_with_a_user(client, conn):
    create_user(conn, "admin", _PASSWORD, enforce_policy=False)
    assert client.get("/login").status_code == 200
