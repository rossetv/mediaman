"""Sign in with Plex during setup: who may start it, what the page is told, and what is saved."""

from __future__ import annotations

import json

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.crypto import decrypt_value
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import setup_plex
from tests.helpers.fake_plex import TOKEN, FakePlex

TV = "https://plex.tv/api/v2"
LOCAL = "http://192.168.1.10:32400"
REMOTE = "http://203.0.113.5:32400"
RELAY = "http://203.0.113.99:8443"


@pytest.fixture
def plex(monkeypatch):
    fake = FakePlex().install(monkeypatch)
    fake.answers[("GET", f"{TV}/resources")] = (
        200,
        [
            {"name": "Phone", "provides": "client,player", "owned": True, "accessToken": TOKEN},
            {
                "name": "Friend's server",
                "provides": "server",
                "owned": False,
                "accessToken": "shared-token",
                "connections": [{"uri": "http://203.0.113.7:32400", "local": False}],
            },
            {
                "name": "Living room",
                "provides": "server",
                "productVersion": "1.41.0.8992-8463ad060",
                "owned": True,
                "accessToken": TOKEN,
                "connections": [
                    {"uri": RELAY, "local": False, "relay": True},
                    {"uri": REMOTE, "local": False, "relay": False},
                    {"uri": LOCAL, "local": True, "relay": False},
                ],
            },
        ],
    )
    return fake


#: Work the routes put in the background, run once the reply that started it is back.
_PENDING: list = []


@pytest.fixture
def tried(monkeypatch):
    """The addresses tried, in order; only those in ``answering`` answer."""
    calls: list[str] = []
    answering = {REMOTE, LOCAL}

    def fake_test_plex(settings):
        calls.append(str(settings["plex_url"]))
        assert settings["plex_token"] == TOKEN
        return JSONResponse({"ok": settings["plex_url"] in answering})

    monkeypatch.setattr(setup_plex, "test_plex", fake_test_plex)
    monkeypatch.setattr(setup_plex, "_in_background", _PENDING.append)
    _PENDING.clear()
    return calls, answering


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1000.0

        def monotonic(self):
            return self.now

    clock = Clock()
    monkeypatch.setattr(setup_plex, "time", clock)
    return clock


@pytest.fixture
def app(app_factory, conn, plex, tried, clock):
    setup_plex._sign_ins.clear()
    for limiter in (setup_plex._PIN_LIMITER, setup_plex._POLL_LIMITER):
        limiter.reset()
    yield app_factory(setup_plex.router, conn=conn)
    setup_plex._sign_ins.clear()


@pytest.fixture
def client_for(app, conn):
    def build(name: str = "amy", *, role: str = "admin", reauth: bool = True) -> TestClient:
        if conn.execute("SELECT 1 FROM admin_users WHERE username=?", (name,)).fetchone() is None:
            conn.execute(
                "INSERT INTO admin_users (username, password_hash, role, created_at)"
                " VALUES (?, 'unused', ?, '2026')",
                (name, role),
            )
            conn.commit()
        token = create_session(conn, name)
        if reauth:
            grant_recent_reauth(conn, token, name)
        client = TestClient(app)
        client.cookies.set(HOST_SESSION_COOKIE, token)
        return client

    return build


def _start(client) -> dict:
    resp = client.post("/api/setup/plex/pin")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _poll(client, sign_in_id: str, clock) -> dict:
    clock.now += setup_plex.POLL_SECONDS
    resp = client.get(f"/api/setup/plex/pin/{sign_in_id}")
    assert resp.status_code == 200, resp.text
    while _PENDING:
        _PENDING.pop(0)()
    return resp.json()


def _saved(conn) -> dict[str, tuple[str, int]]:
    rows = conn.execute(
        "SELECT key, value, encrypted FROM settings WHERE key IN ('plex_url', 'plex_token')"
    )
    return {r["key"]: (r["value"], r["encrypted"]) for r in rows}


@pytest.mark.parametrize(
    ("role", "reauth", "status"),
    [("viewer", True, 403), ("admin", False, 403)],
)
def test_only_an_admin_who_just_typed_their_password_may_start_or_poll(
    client_for, plex, role, reauth, status
):
    client = client_for("someone", role=role, reauth=reauth)
    assert client.post("/api/setup/plex/pin").status_code == status
    assert client.get("/api/setup/plex/pin/anything").status_code == status
    assert not [p for _m, p in plex.paths() if p.startswith(TV)]


def test_an_approved_sign_in_saves_the_first_local_address_that_answers(
    client_for, conn, plex, tried, clock, secret_key
):
    client = client_for()
    started = _start(client)
    assert started["url"].startswith("https://app.plex.tv/auth#?")
    assert _poll(client, started["id"], clock)["state"] == "waiting"

    plex.approved = True
    found = _poll(client, started["id"], clock)
    assert (found["state"], found["servers"]) == ("testing", ["Living room"])
    assert tried[0] == [LOCAL]

    done = _poll(client, started["id"], clock)
    assert (done["state"], done["server"]) == ("ok", "Living room")
    saved = _saved(conn)
    assert saved["plex_url"][0] == LOCAL
    value, encrypted = saved["plex_token"]
    assert encrypted == 1 and TOKEN not in value
    assert decrypt_value(value, secret_key, conn=conn, aad=b"plex_token") == TOKEN
    audit = conn.execute(
        "SELECT actor, detail FROM audit_log WHERE action = 'sec:settings.write'"
    ).fetchone()
    assert audit["actor"] == "amy" and "plex_sign_in" in audit["detail"]


def test_a_found_server_is_named_with_its_plex_version(client_for, plex, clock):
    client = client_for()
    started = _start(client)
    assert _poll(client, started["id"], clock)["version"] is None
    plex.approved = True
    _poll(client, started["id"], clock)

    done = _poll(client, started["id"], clock)

    assert (done["state"], done["version"]) == ("ok", "1.41.0.8992-8463ad060")


def test_the_saved_token_is_never_signed_out(client_for, plex, clock):
    client = client_for()
    started = _start(client)
    plex.approved = True
    _poll(client, started["id"], clock)
    assert _poll(client, started["id"], clock)["state"] == "ok"
    assert plex.signed_out() == 0


def test_no_reply_carries_the_token_or_a_server_address(client_for, plex, clock):
    client = client_for()
    started = _start(client)
    replies = [json.dumps(started), json.dumps(_poll(client, started["id"], clock))]
    plex.approved = True
    replies += [json.dumps(_poll(client, started["id"], clock)) for _ in range(3)]
    for reply in replies:
        for secret in (TOKEN, "192.168.1.10", "203.0.113", "/pins/77"):
            assert secret not in reply


def test_a_remote_address_is_kept_when_no_local_one_answers(client_for, conn, tried, clock, plex):
    tried[1].discard(LOCAL)
    client = client_for()
    started = _start(client)
    plex.approved = True
    _poll(client, started["id"], clock)
    assert _poll(client, started["id"], clock)["state"] == "ok"
    assert tried[0] == [LOCAL, REMOTE]
    assert _saved(conn)["plex_url"][0] == REMOTE


def test_nothing_is_saved_when_no_address_answers(client_for, conn, tried, clock, plex):
    tried[1].clear()
    client = client_for()
    started = _start(client)
    plex.approved = True
    assert _poll(client, started["id"], clock)["state"] == "testing"
    failed = _poll(client, started["id"], clock)
    assert (failed["state"], failed["reason"]) == ("failed", "unreachable")
    assert tried[0] == [LOCAL, REMOTE, RELAY]
    assert _saved(conn) == {}


def test_an_account_that_owns_no_server_is_told_so(client_for, conn, plex, clock):
    plex.answers[("GET", f"{TV}/resources")] = (200, [{"provides": "server", "owned": False}])
    client = client_for()
    started = _start(client)
    plex.approved = True
    failed = _poll(client, started["id"], clock)
    assert (failed["state"], failed["reason"]) == ("failed", "no_server")
    assert _saved(conn) == {}


def test_another_session_cannot_follow_the_sign_in(client_for, conn, plex, clock):
    started = _start(client_for())
    plex.approved = True
    other = _poll(client_for(), started["id"], clock)
    assert (other["state"], other["reason"]) == ("failed", "expired")
    assert _saved(conn) == {}


def test_a_sign_in_not_approved_in_time_runs_out(client_for, plex, clock):
    client = client_for()
    started = _start(client)
    clock.now += started["expires_in"]
    plex.approved = True
    failed = _poll(client, started["id"], clock)
    assert (failed["state"], failed["reason"]) == ("failed", "expired")
