"""Signing in with a password: what follows a right one, and the second step over HTTP."""

from __future__ import annotations

import base64
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.domain.auth.login_lockout import code_key
from mediaman.domain.auth.passkeys import register, register_options
from mediaman.domain.auth.password_hash import (
    change_password,
    create_user,
    reset_password,
    set_user_role,
)
from mediaman.domain.auth.second_step import (
    confirm_two_step,
    end_step,
    make_codes,
    start_two_step,
    totp_code,
)
from mediaman.domain.auth.session_store import create_session, destroy_session
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE, SECURE_STEP_COOKIE
from mediaman.web.routes import auth
from tests.helpers.factories import insert_settings
from tests.helpers.passkey import Authenticator
from tests.helpers.templates import with_app_globals

_SITE = "https://media.example.com"
_PASSWORD = "correct horse battery 1"


@pytest.fixture
def app(app_factory, conn, templates_stub):
    return app_factory(auth.router, conn=conn, state_extras={"templates": templates_stub})


@pytest.fixture
def client(app):
    return TestClient(app, base_url=_SITE, follow_redirects=False)


def _site(conn) -> None:
    insert_settings(conn, base_url=_SITE, setup_finished="true")


def _person(conn, name: str, role: str = "admin") -> None:
    create_user(conn, name, _PASSWORD, enforce_policy=False, role=role)


def _passkey(conn, name: str) -> Authenticator:
    device = Authenticator()
    token = create_session(conn, name)
    challenge_id, options = register_options(conn, name, session_token=token)
    register(
        conn,
        name,
        challenge_id=challenge_id,
        credential=device.register(options),
        session_token=token,
        name="Phone",
    )
    conn.execute("DELETE FROM admin_sessions")
    conn.commit()
    return device


def _two_step(conn, name: str, secret_key: str):
    """Turn two-step on; returns the next code of the app and the recovery codes."""
    secret, _uri = start_two_step(conn, name, secret_key)
    key = base64.b32decode(secret)
    step = int(now_utc().timestamp()) // 30
    codes = confirm_two_step(conn, name, totp_code(key, step), secret_key).codes
    return totp_code(key, step + 1), codes


def _sign_in(client, name: str, query: str = "", **data):
    return client.post(f"/login{query}", data={"username": name, "password": _PASSWORD, **data})


def _sessions(conn) -> list[tuple[str, str]]:
    rows = conn.execute("SELECT username, stage FROM admin_sessions").fetchall()
    return [(row["username"], row["stage"]) for row in rows]


def _steps(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM sign_in_steps").fetchone()[0]


def _ticket_methods(conn) -> list[str]:
    return [row[0] for row in conn.execute("SELECT method FROM reauth_tickets")]


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_a_copy_with_no_web_address_signs_in_as_before(conn, client, role):
    _person(conn, "amy", role)

    resp = _sign_in(client, "amy", "?next=%2Fhistory")

    assert resp.headers["location"] == "/history"
    assert _sessions(conn) == [("amy", "full")]
    assert _ticket_methods(conn) == ["password"]


def test_a_viewer_who_added_nothing_signs_in_with_the_password(conn, client):
    _site(conn)
    _person(conn, "bob", "viewer")

    assert _sign_in(client, "bob").headers["location"] == "/"
    assert _sessions(conn) == [("bob", "full")]


def test_an_admin_without_a_passkey_gets_an_hour_to_make_one(conn, client):
    _site(conn)
    _person(conn, "amy")

    resp = _sign_in(client, "amy", "?next=%2Fhistory", remember="1")

    assert resp.headers["location"] == "/make-passkey?next=%2Fhistory"
    assert _sessions(conn) == [("amy", "enrol")]
    row = conn.execute("SELECT created_at, expires_at, remembered FROM admin_sessions").fetchone()
    assert row["remembered"] == 1
    assert row["expires_at"] < (now_utc() + timedelta(hours=1, seconds=1)).isoformat()


def test_an_admin_with_a_passkey_gets_no_session_from_a_password(conn, client):
    _site(conn)
    _person(conn, "amy")
    _passkey(conn, "amy")

    resp = _sign_in(client, "amy")

    assert resp.headers["location"] == "/login/step"
    assert SECURE_STEP_COOKIE in resp.cookies
    assert HOST_SESSION_COOKIE not in resp.cookies
    assert _sessions(conn) == []
    assert _ticket_methods(conn) == []
    rows = conn.execute("SELECT action, actor FROM audit_log").fetchall()
    assert [(r["action"], r["actor"]) for r in rows] == [("sec:login.second_step", "amy")]
    assert client.get("/login/step").json()["kind"] == "passkey"
    assert client.get("/login/step?by=recovery").json()["kind"] == "recovery"


def test_the_authenticator_code_follows_the_password(conn, client, secret_key):
    _site(conn)
    _person(conn, "bob", "viewer")
    code, _codes = _two_step(conn, "bob", secret_key)
    assert _sign_in(client, "bob", "?next=%2Fhistory").headers["location"] == "/login/step"

    wrong = client.post("/login/code", data={"code": "abcdef"})
    assert wrong.json()["error"] == "wrong"
    assert _sessions(conn) == []

    right = client.post("/login/code", data={"code": code})
    assert right.headers["location"] == "/history"
    assert HOST_SESSION_COOKIE in right.cookies
    assert _sessions(conn) == [("bob", "full")]
    assert _steps(conn) == 0
    detail = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'sec:login.success'"
    ).fetchone()[0]
    assert '"by":"code"' in detail and code not in detail


def test_a_recovery_code_stands_in_for_the_app_once(conn, client, secret_key):
    _site(conn)
    _person(conn, "bob", "viewer")
    _code, codes = _two_step(conn, "bob", secret_key)
    _sign_in(client, "bob")

    assert client.post("/login/recovery", data={"code": codes[0]}).headers["location"] == "/"

    client.cookies.clear()
    _sign_in(client, "bob")
    again = client.post("/login/recovery", data={"code": codes[0]})
    assert again.json()["error"] == "wrong"
    assert len(_sessions(conn)) == 1


def test_an_admin_who_lost_the_phone_makes_a_new_passkey(conn, client, secret_key):
    _site(conn)
    _person(conn, "amy")
    _passkey(conn, "amy")
    codes = make_codes(conn, "amy", secret_key).codes
    _sign_in(client, "amy")

    resp = client.post("/login/recovery", data={"code": codes[0]})

    assert resp.headers["location"] == "/make-passkey?next=%2F"
    assert _sessions(conn) == [("amy", "enrol")]


def test_an_admin_with_a_passkey_still_needs_a_code_once_the_address_is_gone(
    conn, client, secret_key
):
    _site(conn)
    _person(conn, "amy")
    _passkey(conn, "amy")
    codes = make_codes(conn, "amy", secret_key).codes
    conn.execute("DELETE FROM settings WHERE key = 'base_url'")
    conn.commit()

    assert _sign_in(client, "amy").headers["location"] == "/login/step"
    assert _sessions(conn) == []
    assert client.get("/login/step").json()["kind"] == "recovery"

    client.post("/login/recovery", data={"code": codes[0]})
    assert _sessions(conn) == [("amy", "full")]


def test_a_passkey_touch_is_carried_over_a_recovery_sign_in(conn, client, secret_key):
    _site(conn)
    _person(conn, "amy")
    _passkey(conn, "amy")
    codes = make_codes(conn, "amy", secret_key).codes
    token = create_session(conn, "amy")
    auth.grant_recent_reauth(conn, token, "amy", method="passkey")
    client.cookies.set(HOST_SESSION_COOKIE, token)
    _sign_in(client, "amy")

    client.post("/login/recovery", data={"code": codes[0]})

    assert _ticket_methods(conn) == ["passkey"]
    assert len(_sessions(conn)) == 1


def test_a_session_that_ends_during_the_sign_in_hands_nothing_on(
    conn, client, monkeypatch, secret_key
):
    _site(conn)
    _person(conn, "amy")
    _passkey(conn, "amy")
    codes = make_codes(conn, "amy", secret_key).codes
    token = create_session(conn, "amy")
    auth.grant_recent_reauth(conn, token, "amy", method="passkey")
    client.cookies.set(HOST_SESSION_COOKIE, token)
    _sign_in(client, "amy")
    real = auth.read_passkey_ticket

    def as_it_ends(*args):
        ticket = real(*args)
        destroy_session(get_db(), token)
        return ticket

    monkeypatch.setattr(auth, "read_passkey_ticket", as_it_ends)

    resp = client.post("/login/recovery", data={"code": codes[0]})

    assert resp.status_code == 302
    assert _sessions(conn) == [("amy", "enrol")]
    assert _ticket_methods(conn) == ["password"]


@pytest.mark.parametrize("has_passkey", [False, True])
def test_a_viewer_made_an_admin_as_they_sign_in_signs_in_again(
    conn, client, monkeypatch, has_passkey
):
    _site(conn)
    _person(conn, "bob", "viewer")
    if has_passkey:
        _passkey(conn, "bob")
    real = auth.create_session

    def as_they_are_promoted(*args, **kwargs):
        set_user_role(get_db(), "bob", "admin")
        return real(*args, **kwargs)

    monkeypatch.setattr(auth, "create_session", as_they_are_promoted)

    resp = _sign_in(client, "bob")

    assert resp.headers["location"] == "/login?again=1"
    assert HOST_SESSION_COOKIE not in resp.cookies
    assert _sessions(conn) == []


def test_a_step_opens_one_session(conn, client, secret_key):
    _site(conn)
    _person(conn, "bob", "viewer")
    _code, codes = _two_step(conn, "bob", secret_key)
    step = _sign_in(client, "bob").cookies[SECURE_STEP_COOKIE]
    client.post("/login/recovery", data={"code": codes[0]})

    client.cookies.clear()
    client.cookies.set(SECURE_STEP_COOKIE, step)
    resp = client.post("/login/recovery", data={"code": codes[1]})

    assert resp.headers["location"] == "/login?again=1"
    assert len(_sessions(conn)) == 1


def test_a_step_claimed_while_its_code_was_read_opens_nothing(
    conn, client, secret_key, monkeypatch
):
    _site(conn)
    _person(conn, "bob", "viewer")
    code, _codes = _two_step(conn, "bob", secret_key)
    token = _sign_in(client, "bob").cookies[SECURE_STEP_COOKIE]
    real = auth.verify_code

    def as_another_request_wins(*args):
        result = real(*args)
        end_step(get_db(), token)
        return result

    monkeypatch.setattr(auth, "verify_code", as_another_request_wins)

    resp = client.post("/login/code", data={"code": code})

    assert resp.headers["location"] == "/login?again=1"
    assert _sessions(conn) == []


def test_a_step_left_too_long_opens_nothing(conn, client, secret_key):
    _site(conn)
    _person(conn, "bob", "viewer")
    code, _codes = _two_step(conn, "bob", secret_key)
    _sign_in(client, "bob")
    conn.execute("UPDATE sign_in_steps SET expires_at = '2000-01-01'")
    conn.commit()

    assert client.post("/login/code", data={"code": code}).headers["location"] == "/login?again=1"
    assert client.get("/login?again=1").json()["again"] is True
    assert _sessions(conn) == []


def test_another_persons_code_does_not_finish_a_step(conn, client, secret_key):
    _site(conn)
    _person(conn, "amy", "viewer")
    _person(conn, "bob", "viewer")
    _two_step(conn, "amy", secret_key)
    _code, bobs = _two_step(conn, "bob", secret_key)
    _sign_in(client, "amy")

    resp = client.post("/login/recovery", data={"code": bobs[0]})

    assert resp.json()["error"] == "wrong"
    assert _sessions(conn) == []


def test_a_viewers_code_step_ends_once_they_are_an_admin_with_a_passkey(conn, client, secret_key):
    _site(conn)
    _person(conn, "bob", "viewer")
    code, _codes = _two_step(conn, "bob", secret_key)
    _sign_in(client, "bob")
    conn.execute("UPDATE admin_users SET role = 'admin'")
    conn.commit()
    _passkey(conn, "bob")

    resp = client.post("/login/code", data={"code": code})

    assert resp.headers["location"] == "/login?again=1"
    assert _sessions(conn) == []
    assert _steps(conn) == 0


def test_both_kinds_of_wrong_code_are_counted_and_lock(conn, client, secret_key):
    _site(conn)
    _person(conn, "bob", "viewer")
    _two_step(conn, "bob", secret_key)
    _sign_in(client, "bob")

    for _ in range(3):
        client.post("/login/code", data={"code": "abcdef"})
    for _ in range(2):
        locked = client.post("/login/recovery", data={"code": "AAAA-AAAA"})

    count = conn.execute(
        "SELECT failure_count FROM login_failures WHERE username = ?", (code_key("bob"),)
    ).fetchone()[0]
    assert count == 5
    assert locked.status_code == 429
    assert locked.json()["error"] == "locked" and locked.json()["minutes"] > 0
    assert client.get("/login/step").json()["error"] == "locked"


def test_back_ends_the_step(conn, client, secret_key):
    _site(conn)
    _person(conn, "bob", "viewer")
    _two_step(conn, "bob", secret_key)
    _sign_in(client, "bob")

    assert client.get("/login?back=1").status_code == 200

    assert _steps(conn) == 0
    assert client.get("/login/step").headers["location"] == "/login?again=1"


@pytest.mark.parametrize(("address", "offered"), [(_SITE, True), ("https://192.0.2.1", False)])
def test_the_passkey_is_offered_only_at_the_web_address(conn, app, address, offered):
    _site(conn)
    _person(conn, "amy")

    page = TestClient(app, base_url=address).get("/login")

    assert page.json()["passkeys"] is offered


@pytest.mark.parametrize(
    ("query", "expected"),
    [("", "/login/code"), ("?by=recovery", "/login/recovery")],
)
def test_the_step_page_renders_its_form(conn, app, client, secret_key, query, expected):
    app.state.templates = with_app_globals(
        Jinja2Templates(directory=str(Path(mediaman.web.__file__).parent / "templates"))
    )
    app.state.templates.env.globals["asset_v"] = lambda path: "1"
    _site(conn)
    _person(conn, "bob", "viewer")
    _two_step(conn, "bob", secret_key)
    _sign_in(client, "bob")

    page = client.get(f"/login/step{query}")

    assert f'action="{expected}"' in page.text
    assert 'name="code"' in page.text


@pytest.mark.parametrize(
    ("address", "button"), [(_SITE, True), ("https://other.example.com", False)]
)
def test_an_admins_step_away_from_the_web_address_links_to_it(conn, app, address, button):
    app.state.templates = with_app_globals(
        Jinja2Templates(directory=str(Path(mediaman.web.__file__).parent / "templates"))
    )
    app.state.templates.env.globals["asset_v"] = lambda path: "1"
    _site(conn)
    _person(conn, "amy")
    _passkey(conn, "amy")
    there = TestClient(app, base_url=address, follow_redirects=False)
    _sign_in(there, "amy", "?next=%2Fhistory")

    page = there.get("/login/step").text

    assert ('id="step-pk"' in page) is button
    assert (f'href="{_SITE}/login?next=/history"' in page) is not button
    assert "Use a recovery code" in page


_NEW_PASSWORD = "another horse battery 2"


def _change(conn) -> None:
    assert change_password(conn, "bob", _PASSWORD, _NEW_PASSWORD)


def _reset(conn) -> None:
    assert reset_password(conn, "bob", _NEW_PASSWORD, audit_actor="amy")


def _just_before(monkeypatch, name: str, act) -> None:
    """Run *act* on the account as the sign-in route is about to call its *name*."""
    real = getattr(auth, name)

    def acted_first(*args, **kwargs):
        act(get_db())
        return real(*args, **kwargs)

    monkeypatch.setattr(auth, name, acted_first)


@pytest.mark.parametrize("act", [_change, _reset])
def test_a_password_replaced_as_it_signs_in_opens_nothing(conn, client, monkeypatch, act):
    _site(conn)
    _person(conn, "bob", "viewer")
    _just_before(monkeypatch, "create_session", act)

    resp = _sign_in(client, "bob")

    assert resp.headers["location"] == "/login?again=1"
    assert HOST_SESSION_COOKIE not in resp.cookies
    assert _sessions(conn) == []
    assert _ticket_methods(conn) == []


@pytest.mark.parametrize("act", [_change, _reset])
@pytest.mark.parametrize("role", ["viewer", "admin"])
def test_a_password_replaced_before_the_second_step_starts_none(
    conn, client, monkeypatch, secret_key, role, act
):
    _site(conn)
    _person(conn, "bob", role)
    if role == "viewer":
        _two_step(conn, "bob", secret_key)
    else:
        _passkey(conn, "bob")
    _just_before(monkeypatch, "begin_step", act)

    resp = _sign_in(client, "bob")

    assert resp.headers["location"] == "/login?again=1"
    assert SECURE_STEP_COOKIE not in resp.cookies
    assert _steps(conn) == 0


@pytest.mark.parametrize("act", [_change, _reset])
def test_a_password_replaced_as_the_second_step_finishes_opens_nothing(
    conn, client, monkeypatch, secret_key, act
):
    _site(conn)
    _person(conn, "bob", "viewer")
    _code, codes = _two_step(conn, "bob", secret_key)
    _sign_in(client, "bob")
    _just_before(monkeypatch, "create_session", act)

    resp = client.post("/login/recovery", data={"code": codes[0]})

    assert resp.headers["location"] == "/login?again=1"
    assert HOST_SESSION_COOKIE not in resp.cookies
    assert _sessions(conn) == []
