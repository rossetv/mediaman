"""The error page carries the app shell only for a person who may use the app."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE

_SHELL = ('id="tv-remote"', 'id="tv-mini"', "/static/bundle/app", 'class="nav')


def _client(conn, monkeypatch, *, flagged: bool) -> TestClient:
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    set_connection(conn)
    create_user(conn, "someone", "password1234", enforce_policy=False, must_change_password=flagged)
    client = TestClient(create_app(), follow_redirects=False)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "someone"))
    return client


@pytest.mark.parametrize("path", ["/force-password-change/missing", "/login-missing"])
def test_a_flagged_person_s_not_found_page_holds_no_app_shell(conn, monkeypatch, path):
    client = _client(conn, monkeypatch, flagged=True)

    resp = client.get(path, headers={"accept": "text/html"})

    assert resp.status_code == 404
    assert "Page not found" in resp.text
    assert [mark for mark in _SHELL if mark in resp.text] == []
    assert "/static/bundle/site.js" in resp.text


def test_a_flagged_person_cannot_open_the_pair_page(conn, monkeypatch):
    client = _client(conn, monkeypatch, flagged=True)

    resp = client.get("/pair", headers={"accept": "text/html"})

    assert (resp.status_code, resp.headers["location"]) == (302, "/force-password-change")


def test_a_signed_in_person_s_not_found_page_keeps_the_app_shell(conn, monkeypatch):
    client = _client(conn, monkeypatch, flagged=False)

    resp = client.get("/no-such-page", headers={"accept": "text/html"})

    assert resp.status_code == 404
    assert [mark for mark in _SHELL if mark not in resp.text] == []
