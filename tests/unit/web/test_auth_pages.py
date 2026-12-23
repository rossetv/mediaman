"""Login and first-login pages: kept username, submit guard, headings."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.domain.auth.password_hash import create_user
from mediaman.web.routes.auth import _limiter
from mediaman.web.routes.auth import router as auth_router
from tests.unit.web._css import px, style

_WEB = Path(mediaman.web.__file__).parent


@pytest.fixture
def client(app_factory, conn):
    _limiter.reset()
    templates = Jinja2Templates(directory=str(_WEB / "templates"))
    app = app_factory(auth_router, conn=conn, state_extras={"templates": templates})
    create_user(conn, "admin", "correct horse battery 1", enforce_policy=False)
    return TestClient(app, raise_server_exceptions=True)


def test_failed_login_keeps_the_escaped_username_and_never_the_password(client):
    resp = client.post("/login", data={"username": '"><b>x', "password": "hunter2-secret"})

    assert 'value="&#34;&gt;&lt;b&gt;x"' in resp.text
    assert "<b>x" not in resp.text
    assert "hunter2-secret" not in resp.text


@pytest.mark.parametrize(
    "data",
    [{"username": "admin"}, {"password": "x"}, {"username": "", "password": ""}, {}],
)
def test_sign_in_with_an_empty_field_shows_the_normal_error_page(client, data):
    resp = client.post("/login", data=data)

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "Invalid username or password." in resp.text


def test_failed_login_message_is_the_same_for_wrong_user_and_wrong_password(client):
    wrong_pw = client.post("/login", data={"username": "admin", "password": "nope"}).text
    wrong_user = client.post("/login", data={"username": "ghost", "password": "nope"}).text

    for text in (wrong_pw, wrong_user):
        assert "Invalid username or password." in text
    assert wrong_pw.replace("admin", "ghost") == wrong_user


def test_fresh_login_page_has_no_username_value(client):
    text = client.get("/login").text

    assert 'value="' not in text.split('id="username"')[1].split(">")[0]


def test_login_page_forgets_what_the_tab_remembers_of_a_person(client):
    assert "/static/js/signed-out.js" in client.get("/login").text


def test_login_form_is_guarded_against_double_submit(client):
    text = client.get("/login").text

    assert "data-submit-guard" in text
    assert "/static/js/submit-guard.js" in text


def test_rate_limited_login_keeps_the_escaped_username_and_never_the_password(client):
    for _ in range(5):
        _limiter.check("testclient")
    resp = client.post("/login", data={"username": '"><b>x', "password": "hunter2-secret"})

    assert "Too many attempts" in resp.text
    assert 'value="&#34;&gt;&lt;b&gt;x"' in resp.text
    assert "<b>x" not in resp.text
    assert "hunter2-secret" not in resp.text


def test_phone_inputs_do_not_trigger_zoom():
    # under 16px, iOS zooms the page when a field is focused, on a narrow screen or a wide touch one
    for selector, sheet, narrow in (
        (".inp", "_forms.css", "(max-width: 639.98px)"),
        (".setg-pg .inp", "_settings_pg.css", "(max-width: 639.98px)"),
        (".login-field :is(input, textarea)", "_login.css", "(max-width: 640px)"),
    ):
        for phone in (narrow, "(pointer: coarse)"):
            assert px(style(selector, sheet, phone)["font-size"]) >= 16, (selector, phone)


def _eye(html: str, field: str) -> str:
    """The eye of *field*, without what names its field."""
    eye = re.search(
        rf'<button type="button" class="pwd-eye"[^>]*aria-controls="{field}".*?</button>',
        html,
        re.S,
    )
    assert eye, field
    return re.sub(r' aria-(label|controls)="[^"]*"', "", eye[0])


def test_sign_in_shows_the_password_with_the_eye_of_the_password_form(client):
    from tests.unit.web.test_force_password_change import _page

    html = client.get("/login").text
    field = re.search(r'<div class="pwd-box">\s*<input ([^>]*)>', html)

    assert _eye(html, "password") == _eye(_page(), "old_password")
    assert 'aria-label="Show password"' in html
    # still the plain field a password manager fills
    assert field and 'type="password"' in field[1] and 'autocomplete="current-password"' in field[1]
    assert "/static/css/_password.css" in html and "/static/js/show-password.js" in html
    assert "<script>" not in html and " style=" not in html
