"""The passkey touch: what asks for it, what gives it and how long it counts."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.config import Config
from mediaman.domain.auth import passkeys
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.tv import players
from mediaman.domain.tv.players import Players
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.platform.rate_limit import reset_all_limiters
from mediaman.web.cookies import HOST_SESSION_COOKIE
from tests.helpers.factories import insert_admin_user
from tests.helpers.passkey import Authenticator

_ORIGIN = {"origin": "http://testserver"}
_PASSWORD = "password1234"


@pytest.fixture
def app(conn, secret_key, monkeypatch):
    reset_all_limiters()
    monkeypatch.delenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", raising=False)
    monkeypatch.setattr(players, "_players", Players(clock=lambda: 1000.0))
    set_connection(conn)
    app = create_app()
    app.state.config = Config(secret_key=secret_key)
    app.state.db = conn
    create_user(conn, "amy", _PASSWORD, enforce_policy=False)
    insert_admin_user(conn, username="bob", role="viewer")
    return app


def _site(conn, url="https://media.example.com"):
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('base_url', ?, 0, '2026')",
        (url,),
    )
    conn.commit()


def _signed_in(app, conn, username="amy") -> TestClient:
    client = TestClient(app, headers=_ORIGIN)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, username, ttl_seconds=7 * 86400))
    return client


def _with_passkey(conn, client, username="amy") -> Authenticator:
    device = Authenticator()
    token = client.cookies[HOST_SESSION_COOKIE]
    challenge_id, options = passkeys.register_options(conn, username, session_token=token)
    passkeys.register(
        conn,
        username,
        challenge_id=challenge_id,
        credential=device.register(options),
        session_token=token,
        name="iPhone",
    )
    return device


def _touch(client, device):
    offered = client.post("/api/auth/touch/options").json()
    return client.post(
        "/api/auth/touch",
        json={"id": offered["id"], "credential": device.use(offered["publicKey"])},
    )


def _setting(client):
    return client.put("/api/settings", json={"scan_day": "mon"})


def _asked(response) -> bool:
    return response.status_code == 403 and response.json().get("error") == "reauth_required"


def _id(conn, username):
    return conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()[0]


def test_one_touch_covers_a_day_on_that_device(app, conn, freezer):
    _site(conn)
    amy = _signed_in(app, conn)
    device = _with_passkey(conn, amy)
    bob = f"/api/users/{_id(conn, 'bob')}"
    assert _asked(amy.delete(bob))

    offered = amy.post(
        "/api/auth/touch/options", headers={"user-agent": "Mozilla/5.0 (iPhone)"}
    ).json()
    assert (offered["method"], offered["device"]) == ("passkey", "iPhone")
    touched = _touch(amy, device)

    assert (touched.status_code, touched.json()["expires_in_seconds"]) == (200, 86400)
    assert amy.delete(bob).status_code == 200
    assert conn.execute("SELECT 1 FROM admin_users WHERE username = 'bob'").fetchone() is None
    freezer.tick(timedelta(hours=23))
    assert _setting(amy).status_code == 200
    freezer.tick(timedelta(hours=2))
    assert _asked(_setting(amy))
    session = conn.execute("SELECT passkey_id FROM admin_sessions").fetchone()
    assert session["passkey_id"] is not None
    assert conn.execute("SELECT 1 FROM audit_log WHERE action = 'sec:reauth.passkey'").fetchone()


#: Every change to an account: passkeys, codes, two-step, people and sign-ins.
_ACCOUNT_CHANGES = [
    ("POST", "/api/account/passkeys/options", None),
    ("POST", "/api/account/passkeys", {"id": "x", "credential": {}}),
    ("DELETE", "/api/account/passkeys/x", None),
    ("POST", "/api/account/recovery-codes", None),
    ("POST", "/api/account/recovery-codes/saved", {"id": "x"}),
    ("POST", "/api/account/two-step", None),
    ("POST", "/api/account/two-step/confirm", {"code": "000000"}),
    ("DELETE", "/api/account/two-step", None),
    ("POST", "/api/users", {"username": "cat", "password": "a-long-passphrase", "role": "viewer"}),
    ("DELETE", "/api/users/{bob}", None),
    ("PATCH", "/api/users/{bob}/role", {"role": "admin"}),
    ("PATCH", "/api/users/{bob}/email", {"email": "bob@example.com"}),
    ("POST", "/api/users/{bob}/reset-password", None),
    ("PATCH", "/api/users/me/email", {"email": "amy@example.com"}),
    ("POST", "/api/users/me/email/resend", None),
    ("POST", "/api/users/sessions/revoke-others", None),
    ("DELETE", "/api/users/sessions/x", None),
]


@pytest.mark.parametrize(("method", "path", "body"), _ACCOUNT_CHANGES)
def test_a_change_to_an_account_wants_a_touch_from_the_last_five_minutes(
    app, conn, freezer, method, path, body
):
    _site(conn)
    amy = _signed_in(app, conn)
    device = _with_passkey(conn, amy)
    path = path.format(bob=_id(conn, "bob"))
    assert _touch(amy, device).status_code == 200
    freezer.tick(timedelta(minutes=5, seconds=1))

    assert _asked(amy.request(method, path, json=body))

    assert _touch(amy, device).status_code == 200
    assert not _asked(amy.request(method, path, json=body))


def _stored(conn, key):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return None if row is None else row["value"]


def test_a_new_web_address_wants_a_touch_from_the_last_five_minutes(app, conn, freezer):
    _site(conn)
    amy = _signed_in(app, conn)
    device = _with_passkey(conn, amy)
    _touch(amy, device)
    freezer.tick(timedelta(minutes=5, seconds=1))

    # The address sent as it is, beside changes to other settings, asks nothing.
    same = {"base_url": "https://media.example.com", "eviction_mode": "off"}
    assert amy.put("/api/settings", json=same).status_code == 200
    moved = {"base_url": "https://other.example.com", "scan_day": "tue"}
    assert _asked(amy.put("/api/settings", json=moved))
    assert _asked(amy.put("/api/settings", json={"base_url": ""}))
    assert _stored(conn, "base_url") == "https://media.example.com"
    assert _stored(conn, "scan_day") is None

    _touch(amy, device)
    assert amy.put("/api/settings", json=moved).status_code == 200
    assert _stored(conn, "base_url") == "https://other.example.com"


@pytest.mark.parametrize("first", ["the address", "a new person"])
def test_first_set_up_is_finished_after_eight_minutes_with_no_further_proof(
    app, conn, freezer, first
):
    amy = _signed_in(app, conn)
    token = amy.cookies[HOST_SESSION_COOKIE]
    grant_recent_reauth(conn, token, "amy", method="setup", window_seconds=1800)
    freezer.tick(timedelta(minutes=8))

    if first == "a new person":
        cat = {"username": "cat", "password": "correct-horse-battery-staple-9", "role": "viewer"}
        assert amy.post("/api/users", json=cat).status_code == 200
    for address in ("https://meda.example.com", "https://media.example.com"):
        assert amy.put("/api/settings", json={"base_url": address}).status_code == 200
    assert amy.post("/api/setup/finish", json={}).status_code == 200


def test_a_sign_in_stays_on_the_first_passkey_it_has(app, conn):
    _site(conn)
    here, there = _signed_in(app, conn), _signed_in(app, conn)
    first, second = _with_passkey(conn, here), _with_passkey(conn, here)

    def passkeys_here():
        return here.get("/api/account/security").json()["passkeys"]

    def this_device():
        return [p["public_id"] for p in passkeys_here() if p["this_device"]]

    oldest = passkeys_here()[0]["public_id"]
    assert this_device() == []
    assert _touch(here, first).status_code == 200
    assert this_device() == [oldest]
    assert _touch(here, second).status_code == 200
    assert this_device() == [oldest]

    assert _touch(there, second).status_code == 200
    assert there.delete(f"/api/account/passkeys/{oldest}").status_code == 200

    assert here.get("/api/account/security").status_code == 401


def test_a_touch_in_one_session_does_nothing_for_another(app, conn):
    _site(conn)
    here, there = _signed_in(app, conn), _signed_in(app, conn)
    device = _with_passkey(conn, here)

    _touch(here, device)

    assert _setting(here).status_code == 200
    assert _asked(_setting(there))


def test_a_touch_answered_for_another_session_is_refused(app, conn):
    _site(conn)
    here, there = _signed_in(app, conn), _signed_in(app, conn)
    device = _with_passkey(conn, here)
    offered = here.post("/api/auth/touch/options").json()

    answer = there.post(
        "/api/auth/touch",
        json={"id": offered["id"], "credential": device.use(offered["publicKey"])},
    )

    assert (answer.status_code, answer.json()["error"]) == (403, "passkey_refused")
    assert _asked(_setting(there))


def test_the_password_is_not_looked_at_where_only_a_passkey_counts(app, conn, monkeypatch):
    _site(conn)
    amy = _signed_in(app, conn)
    _with_passkey(conn, amy)
    looked = []
    monkeypatch.setattr(
        "mediaman.web.routes.users.reauth.verify_reauth_password",
        lambda *args: looked.append(args) or True,
    )

    answer = amy.post("/api/auth/reauth", json={"password": _PASSWORD})

    assert (answer.status_code, looked) == (403, [])
    assert _asked(_setting(amy))


def test_an_admin_with_no_passkey_yet_is_told_to_make_one(app, conn):
    _site(conn)
    amy = _signed_in(app, conn)

    assert amy.post("/api/auth/touch/options").json()["method"] == "make"
    assert _asked(_setting(amy))
    assert amy.post("/api/auth/reauth", json={"password": _PASSWORD}).status_code == 403


def test_an_admin_on_a_copy_without_a_site_is_asked_as_today(app, conn):
    amy = _signed_in(app, conn)

    assert _setting(amy).status_code == 200
    assert amy.post("/api/auth/touch/options").json()["method"] == "password"
    assert _asked(amy.delete(f"/api/users/{_id(conn, 'bob')}"))
    assert amy.post("/api/auth/reauth", json={"password": _PASSWORD}).status_code == 200
    assert amy.delete(f"/api/users/{_id(conn, 'bob')}").status_code == 200


def test_a_viewers_touch_counts_five_minutes(app, conn):
    _site(conn)
    bob = _signed_in(app, conn, "bob")
    device = _with_passkey(conn, bob, "bob")

    assert bob.post("/api/auth/touch/options").json()["method"] == "either"
    assert _touch(bob, device).json()["expires_in_seconds"] == 300


def test_a_viewer_whose_passkey_is_for_another_address_is_offered_the_password(app, conn):
    _site(conn)
    bob = _signed_in(app, conn, "bob")
    _with_passkey(conn, bob, "bob")

    _site(conn, "https://other.example.com")
    offered = bob.post("/api/auth/touch/options").json()

    assert offered["method"] == "password"
    assert "publicKey" not in offered


def test_letting_deleting_go_on_after_a_stop_asks(app, conn):
    _site(conn)
    amy = _signed_in(app, conn)
    _with_passkey(conn, amy)

    assert _asked(amy.post("/api/eviction/check-again"))


def test_neither_claude_nor_a_tv_is_ever_asked(app, conn):
    _site(conn)
    amy = _signed_in(app, conn)
    _with_passkey(conn, amy)

    async def reached(scope, receive, send):
        await send({"type": "http.response.start", "status": 299, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app.router.middleware_stack = reached
    claude = TestClient(app, headers={"authorization": "Bearer a-connection"})

    assert claude.post("/mcp").status_code == 299
    assert claude.post("/oauth/token").status_code == 299
    # A TV may send the cookie of the person who cast to it.
    assert amy.post("/api/tv/device/play").status_code == 299


def _tv(conn, owner, *people) -> int:
    tv_id = conn.execute(
        "INSERT INTO tvs (owner_id, kind, name, token_hash, created_at)"
        " VALUES (?, 'page', 'Den', ?, '2026')",
        (_id(conn, owner), f"hash-{owner}-{len(people)}"),
    ).lastrowid
    for person in people:
        conn.execute(
            "INSERT INTO tv_people (tv_id, user_id, paired_at) VALUES (?, ?, '2026')",
            (tv_id, _id(conn, person)),
        )
    conn.commit()
    return tv_id


def _members(conn, tv_id) -> int:
    return conn.execute("SELECT COUNT(*) FROM tv_people WHERE tv_id = ?", (tv_id,)).fetchone()[0]


def test_reaching_another_persons_tv_asks(app, conn):
    _site(conn)
    amy = _signed_in(app, conn)
    _with_passkey(conn, amy)
    theirs = _tv(conn, "bob")

    assert _asked(amy.patch(f"/api/tvs/{theirs}", json={"name": "Attic"}))
    assert _asked(amy.delete(f"/api/tvs/{theirs}"))
    assert _members(conn, theirs) == 1


def test_an_admins_own_tv_asks_only_to_take_everyone_off(app, conn):
    _site(conn)
    amy = _signed_in(app, conn)
    _with_passkey(conn, amy)
    shared = _tv(conn, "amy", "bob")

    assert amy.patch(f"/api/tvs/{shared}", json={"name": "Attic"}).status_code == 200
    assert _asked(amy.delete(f"/api/tvs/{shared}?everyone=1"))
    assert _members(conn, shared) == 2
    assert amy.delete(f"/api/tvs/{shared}").status_code == 200
    assert _members(conn, shared) == 1
