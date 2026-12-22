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
from mediaman.web.routes import setup_import, setup_plex
from tests.helpers.factories import insert_settings
from tests.helpers.fake_plex import TOKEN, FakePlex

TV = "https://plex.tv/api/v2"
LOCAL = "http://192.168.1.10:32400"
REMOTE = "http://203.0.113.5:32400"
RELAY = "http://203.0.113.99:8443"
SHED = "http://192.168.1.11:32400"
SHED_TOKEN = "shed-server-token"
HOME_ID, SHED_ID = "living-room-id", "shed-id"


def _identity(machine):
    return 200, f'<MediaContainer machineIdentifier="{machine}"/>'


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
                "clientIdentifier": HOME_ID,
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
    for uri in (LOCAL, REMOTE, RELAY):
        fake.answers[("GET", f"{uri}/identity")] = _identity(HOME_ID)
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
        assert settings["plex_token"] == (SHED_TOKEN if settings["plex_url"] == SHED else TOKEN)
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


def _choose(client, sign_in_id: str, n: int):
    resp = client.post(f"/api/setup/plex/pin/{sign_in_id}/server", json={"server": n})
    while _PENDING:
        _PENDING.pop(0)()
    return resp


@pytest.fixture
def shed(plex):
    """A second server of the account's own, after "Living room"."""
    plex.answers[("GET", f"{TV}/resources")][1].append(
        {
            "name": "Shed Server",
            "clientIdentifier": SHED_ID,
            "provides": "server",
            "productVersion": "1.40.8",
            "owned": True,
            "accessToken": SHED_TOKEN,
            "connections": [{"uri": SHED, "local": True}],
        }
    )
    plex.answers[("GET", f"{SHED}/identity")] = _identity(SHED_ID)


@pytest.fixture
def offered(client_for, plex, clock, shed):
    """A client and its sign-in, approved and waiting for one of two servers to be chosen."""
    client = client_for()
    started = _start(client)
    plex.approved = True
    reply = _poll(client, started["id"], clock)
    return client, started["id"], reply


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
    assert _choose(client, "anything", 0).status_code == status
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
    assert found["state"] == "testing"
    assert [s["name"] for s in found["servers"]] == ["Living room"]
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


def test_two_owned_servers_are_offered_and_neither_is_asked_until_one_is_chosen(
    offered, conn, tried, clock
):
    client, sign_in_id, reply = offered
    assert reply["state"] == "choose"
    assert reply["servers"] == [
        {"n": 0, "name": "Living room", "version": "1.41.0.8992-8463ad060"},
        {"n": 1, "name": "Shed Server", "version": "1.40.8"},
    ]
    assert _poll(client, sign_in_id, clock)["state"] == "choose"
    assert tried[0] == []
    assert _saved(conn) == {}


def test_the_chosen_server_is_the_one_saved(offered, conn, tried, clock, secret_key):
    client, sign_in_id, _ = offered
    tried[1].add(SHED)

    assert _choose(client, sign_in_id, 1).json()["state"] == "testing"
    done = _poll(client, sign_in_id, clock)

    assert (done["state"], done["server"]) == ("ok", "Shed Server")
    assert tried[0] == [SHED]
    saved = _saved(conn)
    assert saved["plex_url"][0] == SHED
    token = decrypt_value(saved["plex_token"][0], secret_key, conn=conn, aad=b"plex_token")
    assert token == SHED_TOKEN


def test_a_chosen_server_that_does_not_answer_is_named_and_can_be_chosen_again(
    offered, conn, tried, clock
):
    client, sign_in_id, _ = offered

    _choose(client, sign_in_id, 1)
    again = _poll(client, sign_in_id, clock)
    assert (again["state"], again["reason"], again["tried"]) == (
        "choose",
        "unreachable",
        "Shed Server",
    )
    assert len(again["servers"]) == 2
    assert _saved(conn) == {}

    tried[1].add(SHED)
    retried = _choose(client, sign_in_id, 1).json()
    assert (retried["state"], retried["reason"], retried["tried"]) == ("testing", None, None)
    assert _poll(client, sign_in_id, clock)["state"] == "ok"


def test_a_second_press_while_a_server_is_being_asked_starts_nothing(offered, conn, clock):
    client, sign_in_id, _ = offered
    url = f"/api/setup/plex/pin/{sign_in_id}/server"

    assert client.post(url, json={"server": 0}).status_code == 200
    second = client.post(url, json={"server": 1})

    assert (second.status_code, second.json()["error"]) == (409, "not_choosing")
    assert len(_PENDING) == 1


@pytest.mark.parametrize("n", [2, -1])
def test_a_server_that_was_not_offered_cannot_be_chosen(offered, clock, tried, n):
    client, sign_in_id, _ = offered
    assert _choose(client, sign_in_id, n).status_code in (400, 422)
    assert _poll(client, sign_in_id, clock)["state"] == "choose"
    assert tried[0] == []


def test_a_choice_left_too_long_runs_out(offered, conn, tried, clock):
    client, sign_in_id, _ = offered
    clock.now += setup_plex._CHOOSE_SECONDS

    reply = _choose(client, sign_in_id, 0).json()

    assert (reply["state"], reply["reason"]) == ("failed", "expired")
    assert setup_plex._sign_ins and all(not s.servers for s in setup_plex._sign_ins.values())
    assert tried[0] == []


def test_no_reply_about_a_choice_carries_a_token_or_an_address(offered, clock):
    client, sign_in_id, reply = offered
    replies = [reply, _choose(client, sign_in_id, 1).json(), _poll(client, sign_in_id, clock)]
    replies += [_choose(client, sign_in_id, 0).json(), _poll(client, sign_in_id, clock)]
    assert (replies[0]["state"], replies[-1]["state"]) == ("choose", "ok")
    for secret in (TOKEN, SHED_TOKEN, "192.168.1.1", "203.0.113", "/pins/77"):
        assert secret not in json.dumps(replies)


@pytest.mark.parametrize("broken", ["test_plex", "write_settings"])
def test_a_token_in_an_errors_text_is_never_logged(
    client_for, plex, clock, monkeypatch, caplog, broken
):
    def fail(*args, **kwargs):
        raise RuntimeError(f"refused {TOKEN}")

    monkeypatch.setattr(setup_plex, broken, fail)
    client = client_for()
    started = _start(client)
    plex.approved = True
    _poll(client, started["id"], clock)
    assert _poll(client, started["id"], clock)["state"] == "failed"
    assert "RuntimeError" in caplog.text
    assert TOKEN not in caplog.text


def test_addresses_that_never_answer_share_one_time_limit(client_for, plex, clock, monkeypatch):
    plex.answers[("GET", f"{TV}/resources")][1][2]["connections"] = [
        {"uri": f"http://192.168.1.{n}:32400", "local": True} for n in range(20, 26)
    ]
    waited: list[float] = []

    def silent(seconds, work):
        """A server that says nothing takes all the time it is given."""
        waited.append(seconds)
        clock.now += seconds
        raise setup_plex.TookTooLong

    monkeypatch.setattr(setup_plex.PLEX_SERVER, "within", silent)
    client = client_for()
    started = _start(client)
    plex.approved = True
    _poll(client, started["id"], clock)

    assert _poll(client, started["id"], clock)["reason"] == "unreachable"
    assert len(waited) > 1
    assert sum(waited) <= setup_plex._ASK_SECONDS


def _sign_in(client, plex, clock) -> dict:
    started = _start(client)
    plex.approved = True
    _poll(client, started["id"], clock)
    return _poll(client, started["id"], clock) | {"id": started["id"]}


def _ticked(conn):
    return conn.execute("SELECT value FROM settings WHERE key = 'plex_libraries'").fetchone()


def test_an_address_that_is_another_plex_server_is_not_used_nor_given_the_token(
    client_for, conn, plex, tried, clock
):
    plex.answers[("GET", f"{LOCAL}/identity")] = _identity("someone-elses")

    done = _sign_in(client_for(), plex, clock)

    assert done["state"] == "ok" and tried[0] == [REMOTE]
    assert _saved(conn)["plex_url"][0] == REMOTE


@pytest.mark.parametrize(
    ("before", "kept"),
    [
        ({"setup_plex_server": "old-server"}, False),
        ({"plex_url": "http://192.168.1.50:32400"}, False),  # saved before servers were told apart
        ({"setup_plex_server": HOME_ID}, True),
    ],
)
def test_signing_in_to_another_server_lets_go_of_the_libraries_of_the_one_before(
    client_for, conn, plex, clock, before, kept
):
    plex.answers[("GET", "http://192.168.1.50:32400/identity")] = _identity("old-server")
    insert_settings(conn, plex_libraries='["1"]', **before)

    assert _sign_in(client_for(), plex, clock)["state"] == "ok"

    assert (_ticked(conn) is not None) is kept


def test_another_server_is_saved_only_once_the_one_before_is_no_longer_being_read(
    client_for, conn, plex, clock, monkeypatch
):
    insert_settings(conn, plex_libraries='["1"]', setup_plex_server="old-server")
    monkeypatch.setattr(setup_import, "_jobs", {"s": setup_import._Job("bea", "plex")})
    client = client_for()

    waiting = _sign_in(client, plex, clock)

    assert waiting["state"] == "testing" and _saved(conn) == {} and _ticked(conn) is not None
    setup_import._jobs.clear()
    assert _poll(client, waiting["id"], clock)["state"] == "ok"
    assert _ticked(conn) is None
