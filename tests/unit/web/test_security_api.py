"""Security's calls: passkeys, their names, recovery codes and two-step sign-in."""

from __future__ import annotations

import base64
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.auth.second_step import totp_code, use_code
from mediaman.domain.auth.session_store import create_session, validate_session
from mediaman.domain.tv.cast.tickets import get_ticket_store
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import security
from tests.helpers.factories import insert_settings
from tests.helpers.passkey import Authenticator

_SITE = "https://media.example.com"


@pytest.fixture
def app(app_factory, conn, monkeypatch):
    monkeypatch.setattr(security, "mail_passkey_added", lambda *a, **k: None)
    insert_settings(conn, base_url=_SITE)
    create_user(conn, "amy", "password1234", enforce_policy=False)
    create_user(conn, "bob", "password1234", enforce_policy=False, role="viewer")
    return app_factory(security.router, conn=conn)


def _signed_in(app, conn, username: str, *, proof: str | None = None):
    token = create_session(conn, username)
    if proof:
        grant_recent_reauth(conn, token, username, method=proof)
    client = TestClient(app, base_url=_SITE)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    return client, token


def _admin(app, conn):
    """amy, signed in and proved by the setup ticket, so that a first passkey can be made."""
    return _signed_in(app, conn, "amy", proof="setup")


def _make(client, conn, token, *, username="amy", transports=None, attachment=None):
    options = client.post("/api/account/passkeys/options").json()
    credential = Authenticator().register(options["publicKey"])
    if transports is not None:
        credential["response"]["transports"] = transports
    if attachment is not None:
        credential["authenticatorAttachment"] = attachment
    response = client.post(
        "/api/account/passkeys", json={"id": options["id"], "credential": credential}
    )
    grant_recent_reauth(conn, token, username, method="passkey")
    return response


def _listed(client) -> list[dict]:
    return client.get("/api/account/security").json()["passkeys"]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/api/account/passkeys/options", None),
        ("post", "/api/account/passkeys", {"id": "x", "credential": {}}),
        ("delete", "/api/account/passkeys/x", None),
        ("post", "/api/account/recovery-codes", None),
        ("post", "/api/account/recovery-codes/saved", {"id": "x"}),
        ("post", "/api/account/two-step", None),
        ("post", "/api/account/two-step/confirm", {"code": "000000"}),
        ("delete", "/api/account/two-step", None),
    ],
)
def test_a_change_without_a_proof_is_refused(app, conn, method, path, body):
    client, _ = _signed_in(app, conn, "bob")

    response = client.request(method, path, json=body)

    assert response.status_code == 403
    assert response.json()["error"] == "reauth_required"


@pytest.mark.parametrize(
    ("transports", "attachment", "name"),
    [
        (["internal", "hybrid"], "platform", "iPhone"),
        (["hybrid", "internal"], "cross-platform", "Phone or tablet"),
        (["usb"], "cross-platform", "Security key"),
    ],
)
def test_a_new_passkey_is_named_after_what_it_was_made_on(app, conn, transports, attachment, name):
    client, token = _admin(app, conn)
    client.headers["user-agent"] = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0)"

    made = _make(client, conn, token, transports=transports, attachment=attachment)

    assert made.json()["passkey"]["name"] == name


def test_a_name_already_taken_is_numbered(app, conn):
    client, token = _admin(app, conn)

    _make(client, conn, token)
    second = _make(client, conn, token)

    assert second.json()["passkey"]["name"] == "Device 2"


def test_a_name_is_changed_just_after_the_passkey_is_made_and_not_later(app, conn, freezer):
    client, token = _admin(app, conn)
    public_id = _make(client, conn, token).json()["passkey"]["public_id"]
    url = f"/api/account/passkeys/{public_id}/name"
    other, _ = _signed_in(app, conn, "bob")

    assert other.put(url, json={"name": "Mine"}).status_code == 404
    assert client.put(url, json={"name": "  "}).status_code == 422
    assert client.put(url, json={"name": " Kitchen iPad "}).status_code == 200
    freezer.tick(timedelta(minutes=11))
    assert client.put(url, json={"name": "Later"}).status_code == 409
    assert [p["name"] for p in _listed(client)] == ["Kitchen iPad"]


def test_an_admins_last_passkey_stays_and_says_why(app, conn):
    client, token = _admin(app, conn)
    public_id = _make(client, conn, token).json()["passkey"]["public_id"]

    response = client.delete(f"/api/account/passkeys/{public_id}")

    assert response.status_code == 409
    assert response.json()["message"]
    assert [p["can_remove"] for p in _listed(client)] == [False]


def test_a_removal_signs_out_the_other_browser_that_used_the_passkey(app, conn):
    here, token = _admin(app, conn)
    public_id = _make(here, conn, token).json()["passkey"]["public_id"]
    _make(here, conn, token)
    used_id = conn.execute("SELECT id FROM passkeys WHERE public_id = ?", (public_id,)).fetchone()[
        0
    ]
    elsewhere = create_session(conn, "amy", passkey_id=used_id)
    conn.execute("UPDATE admin_sessions SET passkey_id = ?", (used_id,))
    conn.commit()

    response = here.delete(f"/api/account/passkeys/{public_id}")

    assert response.status_code == 200
    assert validate_session(conn, token) == "amy"
    assert validate_session(conn, elsewhere) is None


def test_a_passkey_added_from_a_full_sign_in_leaves_it_on_the_one_it_used(app, conn):
    maker, token = _admin(app, conn)
    first = _make(maker, conn, token).json()["passkey"]["public_id"]
    used_id = conn.execute("SELECT id FROM passkeys WHERE public_id = ?", (first,)).fetchone()[0]
    here = create_session(conn, "amy", passkey_id=used_id)
    grant_recent_reauth(conn, here, "amy", method="passkey")
    client = TestClient(app, base_url=_SITE)
    client.cookies.set(HOST_SESSION_COOKIE, here)

    _make(client, conn, here)

    assert [(p["public_id"] == first, p["this_device"]) for p in _listed(client)] == [
        (True, True),
        (False, False),
    ]
    assert maker.delete(f"/api/account/passkeys/{first}").status_code == 200
    assert validate_session(conn, here) is None


def test_a_passkey_added_after_a_password_marks_none_as_this_devices(app, conn):
    client, token = _admin(app, conn)

    _make(client, conn, token)

    assert [p["this_device"] for p in _listed(client)] == [False]


def test_a_removal_drops_the_cast_tickets_of_the_sign_ins_it_ends(app, conn):
    here, token = _admin(app, conn)
    public_id = _make(here, conn, token).json()["passkey"]["public_id"]
    _make(here, conn, token)
    used_id = conn.execute("SELECT id FROM passkeys WHERE public_id = ?", (public_id,)).fetchone()[
        0
    ]
    elsewhere = create_session(conn, "amy", passkey_id=used_id)
    tickets = get_ticket_store()
    mine, theirs = (
        tickets.issue("stream", "amy", hash_token(session), live=lambda _: True)
        for session in (token, elsewhere)
    )

    here.delete(f"/api/account/passkeys/{public_id}")

    assert tickets.read(theirs) is None
    assert tickets.read(mine) is not None


def _turn_on(client) -> tuple[dict, str]:
    started = client.post("/api/account/two-step").json()
    assert started["uri"].startswith("otpauth://totp/")
    code = totp_code(base64.b32decode(started["secret"]), int(now_utc().timestamp()) // 30)
    return client.post("/api/account/two-step/confirm", json={"code": code}).json(), code


def test_a_viewer_turns_two_step_on_saves_the_codes_and_turns_it_off(app, conn, freezer):
    client, _ = _signed_in(app, conn, "bob", proof="password")
    assert client.post("/api/account/recovery-codes").status_code == 409

    confirmed, _ = _turn_on(client)

    assert len(confirmed["codes"]) == 8
    assert client.get("/api/account/security").json()["codes_saved"] is False
    saved = {"id": confirmed["id"]}
    assert client.post("/api/account/recovery-codes/saved", json=saved).status_code == 200
    state = client.get("/api/account/security").json()
    assert (state["two_step"], state["codes_left"], state["role"]) == (True, 8, "viewer")
    assert state["codes_saved"] is True
    for code in confirmed["codes"]:
        assert use_code(conn, "bob", code).ok
    state = client.get("/api/account/security").json()
    assert (state["codes_left"], state["codes_saved"]) == (0, False)
    assert client.delete("/api/account/two-step").status_code == 200
    assert client.get("/api/account/security").json()["codes_left"] == 0


def test_wrong_codes_while_turning_two_step_on_are_counted_and_then_blocked(app, conn, freezer):
    client, _ = _signed_in(app, conn, "bob", proof="password")
    client.post("/api/account/two-step")

    answers = [
        client.post("/api/account/two-step/confirm", json={"code": "abcdef"}) for _ in range(6)
    ]

    assert answers[0].status_code == 400
    assert answers[-1].status_code == 429
    assert answers[-1].json()["minutes"] > 0


def test_an_admin_is_not_offered_two_step_where_passkeys_work(app, conn):
    client, _ = _admin(app, conn)

    assert client.post("/api/account/two-step").status_code == 409


def test_two_step_stays_on_for_an_admin_whose_passkey_relies_on_the_codes(app, conn, freezer):
    conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'amy'")
    conn.commit()
    client, token = _signed_in(app, conn, "amy", proof="password")
    _turn_on(client)
    _make(client, conn, token)
    conn.execute("UPDATE admin_users SET role = 'admin' WHERE username = 'amy'")
    conn.commit()

    response = client.delete("/api/account/two-step")

    assert response.status_code == 409
    assert response.json()["message"]
    assert client.get("/api/account/security").json()["codes_left"] == 8


@pytest.mark.parametrize(
    ("address", "at_site"), [(_SITE, True), ("https://other.example.com", False)]
)
def test_security_says_whether_this_is_the_web_address(app, conn, address, at_site):
    client = TestClient(app, base_url=address)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "bob"))

    state = client.get("/api/account/security").json()

    assert (state["origin"], state["at_site"]) == (_SITE, at_site)


def test_security_makes_a_new_set_each_time_and_only_the_newest_is_saved(app, conn):
    client, _ = _admin(app, conn)
    url = "/api/account/recovery-codes"
    old, new = client.post(url).json(), client.post(url).json()
    assert old["id"] != new["id"] and not set(old["codes"]) & set(new["codes"])

    assert client.post(f"{url}/saved", json={"id": old["id"]}).json()["error"] == "codes_replaced"
    assert client.get("/api/account/security").json()["codes_saved"] is False
    assert client.post(f"{url}/saved", json={"id": new["id"]}).status_code == 200
    assert client.get("/api/account/security").json()["codes_saved"] is True
