"""An error page keeps the nav of whoever is signed in, and stands without it when that cannot be told."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.app import create_app
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware import viewer_guard

_HTML = {"Accept": "text/html"}
_NAV = '<header class="nav-glass'


@pytest.fixture
def app(conn, secret_key):
    set_connection(conn)
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    app.state.db = conn
    return app


def _client(app, conn, role: str) -> TestClient:
    create_user(conn, role, "password1234", role=role, enforce_policy=False)
    client = TestClient(app, raise_server_exceptions=False)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, role))
    return client


def test_a_missing_page_keeps_the_nav_of_an_admin(app, conn):
    resp = _client(app, conn, "admin").get("/no/such/page", headers=_HTML)

    assert resp.status_code == 404
    assert _NAV in resp.text
    assert 'href="/settings"' in resp.text


def test_a_crashed_page_keeps_the_nav_of_an_admin(app, conn):
    app.add_api_route("/boom", lambda: 1 / 0)

    resp = _client(app, conn, "admin").get("/boom", headers=_HTML)

    assert resp.status_code == 500
    assert _NAV in resp.text


def test_a_viewer_is_shown_no_admin_link_on_an_error_page(app, conn):
    resp = _client(app, conn, "viewer").get("/watch/movie/not-a-key", headers=_HTML)

    assert resp.status_code == 404
    assert _NAV in resp.text
    assert 'href="/settings"' not in resp.text


@pytest.mark.parametrize("cookie", [None, "stale"])
def test_an_error_page_for_nobody_signed_in_has_no_nav(app, cookie):
    client = TestClient(app, cookies={HOST_SESSION_COOKIE: cookie} if cookie else None)

    resp = client.get("/no/such/page", headers=_HTML)

    assert resp.status_code == 404
    assert "nav-glass" not in resp.text
    assert 'class="share-bar"' in resp.text
    assert "Open mediaman" in resp.text.split('class="share-bar"')[1].split("</header>")[0]
    assert resp.text.count("Open mediaman") == 1
    assert '<use href="#i-wordmark"/>' in resp.text


def test_a_signed_in_person_s_error_page_has_the_app_nav_and_no_share_bar(app, conn):
    resp = _client(app, conn, "admin").get("/no/such/page", headers=_HTML)

    assert resp.status_code == 404
    assert _NAV in resp.text
    assert 'class="share-bar"' not in resp.text


def test_a_signed_out_error_page_links_the_share_styles(app):
    resp = TestClient(app).get("/no/such/page", headers=_HTML)

    assert "/static/css/_share.css" in resp.text


def test_a_person_who_must_change_their_password_sees_the_share_bar_on_a_404(conn, app):
    create_user(conn, "fresh", "password1234", enforce_policy=False, must_change_password=True)
    client = TestClient(app, cookies={HOST_SESSION_COOKIE: create_session(conn, "fresh")})

    resp = client.get("/login-missing", headers=_HTML)

    assert resp.status_code == 404
    assert 'class="share-bar"' in resp.text
    assert _NAV not in resp.text
    assert resp.text.count("Open mediaman") == 1


@pytest.mark.parametrize("read", ["resolve_cached_session", "get_user_role"])
def test_a_500_drawn_without_the_nav_has_the_bar_once_and_keeps_its_try_again(
    app, conn, monkeypatch, read
):
    def fail(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(viewer_guard, read, fail)
    resp = _client(app, conn, "admin").get("/no/such/page", headers=_HTML)

    assert resp.status_code == 500
    assert resp.text.count("Open mediaman") == 1
    assert ">Try again</a>" in resp.text


@pytest.mark.parametrize("read", ["resolve_cached_session", "get_user_role"])
def test_a_failed_session_or_role_read_still_shows_the_error_page(app, conn, monkeypatch, read):
    client = _client(app, conn, "admin")

    def fail(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(viewer_guard, read, fail)

    resp = client.get("/no/such/page", headers=_HTML)

    assert resp.status_code == 500
    assert "Something went wrong" in resp.text
    assert "nav-glass" not in resp.text
