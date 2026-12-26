"""Signing in with a passkey, as the whole sign-in or as an admin's second step."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.passkeys import register, register_options, remove
from mediaman.domain.auth.password_hash import create_user, set_must_change_password
from mediaman.domain.auth.second_step import make_codes, mark_saved
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import get_db
from mediaman.web.cookies import HOST_SESSION_COOKIE, SECURE_STEP_COOKIE
from mediaman.web.middleware.force_password_change import ForcePasswordChangeMiddleware
from mediaman.web.routes import auth
from tests.helpers.factories import insert_settings
from tests.helpers.passkey import Authenticator

_SITE = "https://media.example.com"
_PASSWORD = "correct horse battery 1"


@pytest.fixture
def app(app_factory, conn, templates_stub):
    insert_settings(conn, base_url=_SITE, setup_finished="true")
    return app_factory(auth.router, conn=conn, state_extras={"templates": templates_stub})


@pytest.fixture
def client(app):
    return TestClient(app, base_url=_SITE, follow_redirects=False)


def _with_passkey(conn, name: str, role: str = "admin") -> Authenticator:
    create_user(conn, name, _PASSWORD, enforce_policy=False, role=role)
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
    mark_saved(conn, name, make_codes(conn, name, "0123456789abcdef" * 4).id)
    return device


def _answer(client, device: Authenticator, options: str = "/api/auth/passkey/options", **body):
    given = client.post(options).json()
    credential = device.use(given["publicKey"])
    return client.post(
        "/api/auth/passkey", json={"id": given["id"], "credential": credential, **body}
    )


def _password(client, name: str, query: str = "", **data):
    return client.post(f"/login{query}", data={"username": name, "password": _PASSWORD, **data})


def _sessions(conn):
    return conn.execute("SELECT * FROM admin_sessions").fetchall()


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_a_passkey_alone_signs_in(conn, client, role):
    device = _with_passkey(conn, "amy", role)

    resp = _answer(client, device, next="/history", remember=True)

    assert resp.json() == {"ok": True, "next": "/history"}
    assert HOST_SESSION_COOKIE in resp.cookies
    [session] = _sessions(conn)
    assert (session["stage"], session["remembered"]) == ("full", 1)
    assert session["passkey_id"] is not None
    assert [r[0] for r in conn.execute("SELECT method FROM reauth_tickets")] == ["passkey"]
    detail = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'sec:login.success'"
    ).fetchone()[0]
    assert '"by":"passkey"' in detail


def test_a_passkey_removed_as_it_signs_in_opens_nothing(conn, client, monkeypatch):
    device = _with_passkey(conn, "bob", "viewer")
    public_id = conn.execute("SELECT public_id FROM passkeys").fetchone()[0]
    real = auth.create_session

    def as_it_is_removed(*args, **kwargs):
        assert remove(get_db(), "bob", public_id, keep_session="") == "removed"
        return real(*args, **kwargs)

    monkeypatch.setattr(auth, "create_session", as_it_is_removed)

    resp = _answer(client, device)

    assert (resp.status_code, resp.json()["error"]) == (409, "step_over")
    assert HOST_SESSION_COOKIE not in resp.cookies
    assert _sessions(conn) == []


def test_the_page_to_go_to_is_never_another_site(conn, client):
    device = _with_passkey(conn, "amy")

    resp = _answer(client, device, next="https://example.net/")

    assert resp.json()["next"] == "/"


def test_the_passkey_finishes_an_admins_step_with_what_the_password_form_said(conn, client):
    device = _with_passkey(conn, "amy")
    _password(client, "amy", "?next=%2Fhistory", remember="1")

    given = client.post("/login/step/passkey").json()
    assert len(given["publicKey"]["allowCredentials"]) == 1
    resp = client.post(
        "/api/auth/passkey",
        json={"id": given["id"], "credential": device.use(given["publicKey"]), "next": "/other"},
    )

    assert resp.json()["next"] == "/history"
    [session] = _sessions(conn)
    assert session["remembered"] == 1
    assert conn.execute("SELECT COUNT(*) FROM sign_in_steps").fetchone()[0] == 0


def test_a_passkey_works_while_the_password_is_locked(conn, client):
    device = _with_passkey(conn, "amy")
    for _ in range(6):
        client.post("/login", data={"username": "amy", "password": "wrong"})
    assert _password(client, "amy").status_code == 429

    assert _answer(client, device).json()["ok"] is True
    assert len(_sessions(conn)) == 1


def test_a_passkey_that_does_not_check_out_opens_nothing(conn, client):
    _with_passkey(conn, "amy")
    stranger = Authenticator()
    given = client.post("/api/auth/passkey/options").json()
    stranger.user_handle = b"x" * 32

    resp = client.post(
        "/api/auth/passkey",
        json={"id": given["id"], "credential": stranger.use(given["publicKey"])},
    )

    assert resp.json()["error"] == "passkey_failed"
    assert HOST_SESSION_COOKIE not in resp.cookies
    assert _sessions(conn) == []
    assert (
        conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'sec:login.failed'").fetchone()[
            0
        ]
        == 1
    )


def test_another_persons_passkey_does_not_finish_a_step(conn, client):
    _with_passkey(conn, "amy")
    bobs = _with_passkey(conn, "bob")
    _password(client, "amy")
    given = client.post("/login/step/passkey").json()

    resp = client.post(
        "/api/auth/passkey",
        json={"id": given["id"], "credential": bobs.use(given["publicKey"])},
    )

    assert resp.json()["error"] == "passkey_failed"
    assert _sessions(conn) == []


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE sign_in_steps SET expires_at = '2000-01-01'",
        "DELETE FROM sign_in_steps",
        # The account no longer asks for this step.
        "UPDATE admin_users SET role = 'viewer'",
    ],
)
def test_a_step_that_no_longer_holds_opens_nothing(conn, client, change):
    device = _with_passkey(conn, "amy")
    _password(client, "amy")
    given = client.post("/login/step/passkey").json()
    conn.execute(change)
    conn.commit()

    resp = client.post(
        "/api/auth/passkey",
        json={"id": given["id"], "credential": device.use(given["publicKey"])},
    )

    assert resp.json()["error"] == "step_over"
    assert _sessions(conn) == []


def test_step_options_need_a_step(client):
    assert client.post("/login/step/passkey").json()["error"] == "step_over"
    client.cookies.set(SECURE_STEP_COOKIE, "no-such-step")
    assert client.post("/login/step/passkey").json()["error"] == "step_over"


def test_no_options_without_a_web_address(conn, client):
    conn.execute("DELETE FROM settings WHERE key = 'base_url'")
    conn.commit()

    assert client.post("/api/auth/passkey/options").status_code == 409


def test_asking_for_options_stops_at_its_limit(client):
    for _ in range(auth._passkey_options_limiter.max_attempts):
        assert client.post("/api/auth/passkey/options").status_code == 200

    over = client.post("/api/auth/passkey/options")

    assert over.status_code == 429
    assert int(over.headers["Retry-After"]) >= 1


def test_signing_in_with_passkeys_stops_at_its_limit(conn, client):
    device = _with_passkey(conn, "amy")
    for _ in range(auth._passkey_limiter.max_attempts):
        client.post("/api/auth/passkey", json={"id": "none", "credential": {}})

    assert _answer(client, device).status_code == 429
    assert _sessions(conn) == []


def test_a_password_still_to_change_does_not_block_a_passkey_sign_in(conn, app):
    app.add_middleware(ForcePasswordChangeMiddleware)
    device = _with_passkey(conn, "amy")
    token = create_session(conn, "amy")
    set_must_change_password(conn, "amy", True)
    client = TestClient(app, base_url=_SITE, follow_redirects=False)
    client.cookies.set(HOST_SESSION_COOKIE, token)

    assert _answer(client, device).json()["ok"] is True
