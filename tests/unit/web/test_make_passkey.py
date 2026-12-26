"""Finishing a sign-in that has a passkey to make, from the page and its calls."""

from __future__ import annotations

import sys

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth import cli
from mediaman.domain.auth.password_hash import authenticate, create_user
from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.domain.auth.second_step import make_codes, mark_saved, use_code
from mediaman.domain.auth.session_store import create_session, stage_of, validate_session
from mediaman.domain.auth.sign_in_policy import codes_saved
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import force_password_change, security
from mediaman.web.routes.auth import router as auth_router
from tests.helpers.factories import insert_settings
from tests.helpers.passkey import Authenticator

_SITE = "https://media.example.com"
KEY = "0123456789abcdef" * 4  # the app's, as tests/conftest.py gives it


@pytest.fixture
def mails(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(security, "mail_passkey_added", lambda user, **_: sent.append(user))
    return sent


@pytest.fixture
def app(app_factory, conn, templates_stub, mails):
    insert_settings(conn, base_url=_SITE, setup_finished="true")
    create_user(conn, "amy", "password1234", enforce_policy=False)
    return app_factory(
        security.router, auth_router, conn=conn, state_extras={"templates": templates_stub}
    )


def _client(app, token: str) -> TestClient:
    client = TestClient(app, base_url=_SITE, follow_redirects=False)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    return client


def _enrol(conn, username: str = "amy", **kwargs) -> str:
    return create_session(conn, username, stage="enrol", ttl_seconds=3600, **kwargs)


def _make(client: TestClient, device: Authenticator):
    options = client.post("/api/account/passkeys/options").json()
    body = {"id": options["id"], "credential": device.register(options["publicKey"])}
    return client.post("/api/account/passkeys", json=body)


def _codes(client: TestClient) -> dict:
    return client.post("/api/account/recovery-codes").json()


def _save(client: TestClient, codes: dict):
    return client.post("/api/account/recovery-codes/saved", json={"id": codes["id"]})


def _stages(conn, username: str = "amy") -> list[str]:
    rows = conn.execute("SELECT stage FROM admin_sessions WHERE username = ?", (username,))
    return sorted(row["stage"] for row in rows)


def test_a_first_passkey_and_saved_codes_replace_the_sign_in_with_a_full_one(app, conn, mails):
    token = _enrol(conn, remember=True)
    client = _client(app, token)
    assert client.get("/make-passkey?next=/history").json()["step"] == "make"

    made = _make(client, Authenticator())
    assert made.json()["next"] == "codes"
    assert HOST_SESSION_COOKIE not in made.cookies
    assert mails == ["amy"]

    assert client.get("/make-passkey").json()["step"] == "codes"
    codes = _codes(client)
    assert len(codes["codes"]) == 8
    done = _save(client, codes)

    new = done.cookies[HOST_SESSION_COOKIE]
    assert "Max-Age=77" in done.headers["set-cookie"]  # kept for 90 days, not the hour
    assert validate_session(conn, token) is None
    assert stage_of(conn, new) == "full"
    assert has_recent_reauth(conn, new, "amy")
    assert _client(app, new).get("/make-passkey?next=/history").headers["location"] == "/history"


def test_an_admin_who_lost_a_passkey_is_done_as_soon_as_the_new_one_is_made(app, conn):
    old = create_session(conn, "amy")
    security.register_options(conn, "amy", session_token=old)
    client = _client(app, _enrol(conn))
    _make(client, Authenticator())
    mark_saved(conn, "amy", make_codes(conn, "amy", KEY).id)
    token = _enrol(conn)
    client = _client(app, token)
    assert client.get("/make-passkey").json()["step"] == "make-again"

    made = _make(client, Authenticator())

    assert made.json()["next"] == "done"
    assert stage_of(conn, made.cookies[HOST_SESSION_COOKIE]) == "full"
    assert validate_session(conn, token) is None


def test_a_passkey_sign_in_with_unsaved_codes_is_done_once_they_are_saved(app, conn):
    device = Authenticator()
    before = create_session(conn, "amy")
    challenge_id, options = security.register_options(conn, "amy", session_token=before)
    security.register(
        conn,
        "amy",
        challenge_id=challenge_id,
        credential=device.register(options),
        session_token=before,
        name="Phone",
    )
    make_codes(conn, "amy", KEY)
    client = TestClient(app, base_url=_SITE, follow_redirects=False)
    asked = client.post("/api/auth/passkey/options").json()
    signed_in = client.post(
        "/api/auth/passkey",
        json={"id": asked["id"], "credential": device.use(asked["publicKey"])},
    )
    client = _client(app, signed_in.cookies[HOST_SESSION_COOKIE])

    assert client.get("/make-passkey").json()["step"] == "codes"
    done = _save(client, _codes(client))

    assert stage_of(conn, done.cookies[HOST_SESSION_COOKIE]) == "full"
    assert conn.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 1


def test_a_sign_in_still_to_finish_makes_one_passkey(app, conn):
    client = _client(app, _enrol(conn))
    _make(client, Authenticator())

    assert client.post("/api/account/passkeys/options").status_code == 409
    assert conn.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 1


def test_codes_cannot_be_had_or_saved_before_the_passkey_is_made(app, conn):
    token = _enrol(conn)
    client = _client(app, token)

    assert client.post("/api/account/recovery-codes").status_code == 409
    assert _save(client, {"id": "x"}).status_code == 409
    assert stage_of(conn, token) == "enrol"


def test_finishing_claimed_twice_makes_one_session(app, conn, monkeypatch):
    token = _enrol(conn)
    client = _client(app, token)
    _make(client, Authenticator())
    codes = _codes(client)
    real = security.create_session

    def the_other_request_wins(*args, **kwargs):
        real(*args, **kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(security, "create_session", the_other_request_wins)

    lost = _save(client, codes)

    assert lost.status_code == 401
    assert "set-cookie" not in lost.headers
    assert _stages(conn) == ["full"]


def test_another_accounts_passkey_does_not_finish_the_sign_in(app, conn):
    create_user(conn, "bob", "password1234", enforce_policy=False, role="viewer")
    bobs = Authenticator()
    bob = create_session(conn, "bob")
    challenge_id, options = security.register_options(conn, "bob", session_token=bob)
    security.register(
        conn,
        "bob",
        challenge_id=challenge_id,
        credential=bobs.register(options),
        session_token=bob,
        name="Phone",
    )
    client = _client(app, _enrol(conn))
    asked = client.post("/api/auth/passkey/options").json()

    response = client.post(
        "/api/auth/passkey",
        json={"id": asked["id"], "credential": bobs.use(asked["publicKey"])},
    )

    signed_in = response.cookies[HOST_SESSION_COOKIE]
    bound = {"user_agent": "testclient", "client_ip": "testclient"}
    assert validate_session(conn, signed_in, **bound) == "bob"
    assert "full" not in _stages(conn)
    assert conn.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 1


def _password_sign_in(app) -> TestClient:
    client = TestClient(app, base_url=_SITE, follow_redirects=False)
    client.post("/login", data={"username": "amy", "password": "password1234"})
    return client


def _reset_after_a_passkey(conn, monkeypatch, data_dir) -> None:
    """``mediaman-reset-sign-in amy``, for an amy who had a passkey and codes."""
    token = create_session(conn, "amy")
    challenge_id, options = security.register_options(conn, "amy", session_token=token)
    security.register(
        conn,
        "amy",
        challenge_id=challenge_id,
        credential=Authenticator().register(options),
        session_token=token,
        name="Phone",
    )
    mark_saved(conn, "amy", make_codes(conn, "amy", KEY).id)
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", KEY)
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(data_dir))
    monkeypatch.setattr(sys, "argv", ["mediaman-reset-sign-in", "amy"])
    cli.reset_sign_in_cli()


@pytest.mark.parametrize("after_reset", [False, True], ids=["new-admin", "after-reset"])
def test_a_first_passkey_ends_the_other_password_sign_ins_still_to_finish(
    app, conn, monkeypatch, tmp_data_dir, after_reset
):
    if after_reset:
        _reset_after_a_passkey(conn, monkeypatch, tmp_data_dir)
    app.include_router(force_password_change.router)
    first, second = _password_sign_in(app), _password_sign_in(app)
    assert _stages(conn) == ["enrol", "enrol"]
    device = Authenticator()
    asked = second.post("/api/account/passkeys/options").json()

    assert _make(first, Authenticator()).json()["next"] == "codes"

    answer = {"id": asked["id"], "credential": device.register(asked["publicKey"])}
    assert second.post("/api/account/passkeys", json=answer).status_code == 401
    assert second.post("/api/account/passkeys/options").status_code == 401
    assert second.post("/api/account/recovery-codes").status_code == 401
    assert _save(second, {"id": "x"}).status_code == 401
    new_password = "Correct-Horse-Battery-9!"
    change = second.post(
        "/force-password-change",
        data={
            "old_password": "password1234",
            "new_password": new_password,
            "confirm_password": new_password,
        },
    )
    assert change.headers["location"].startswith("/login")
    assert authenticate(conn, "amy", "password1234", client_ip="testclient")
    assert conn.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 1

    done = _save(first, _codes(first))
    assert stage_of(conn, done.cookies[HOST_SESSION_COOKIE]) == "full"
    assert _stages(conn) == ["full"]


def test_an_admin_on_the_last_recovery_code_saves_a_new_set_on_the_way_in(app, conn):
    client = _client(app, _enrol(conn))
    _make(client, Authenticator())
    codes = _codes(client)
    _save(client, codes)
    *spent, last = codes["codes"]
    for code in spent:
        assert use_code(conn, "amy", code).ok
    assert codes_saved(conn, "amy")  # one is left
    person = _password_sign_in(app)
    person.post("/login/recovery", data={"code": last})

    assert _make(person, Authenticator()).json()["next"] == "codes"

    assert person.get("/make-passkey").json()["step"] == "codes"
    new = _codes(person)
    assert len(new["codes"]) == 8 and not set(new["codes"]) & set(codes["codes"])
    done = _save(person, new)
    assert stage_of(conn, done.cookies[HOST_SESSION_COOKIE]) == "full"


def test_the_codes_step_says_so_when_noted_codes_stop_working(app, conn):
    client = _client(app, _enrol(conn))
    _make(client, Authenticator())
    noted = _codes(client)["codes"]
    assert not client.get("/make-passkey").json()["codes_replaced"]  # the same set is still shown

    assert use_code(conn, "amy", noted[0]).ok  # they left without saving, and needed one

    assert client.get("/make-passkey").json()["codes_replaced"]


def test_a_second_tab_of_the_same_sign_in_stays_signed_in(app, conn):
    token = _enrol(conn)
    tab, other_tab = _client(app, token), _client(app, token)

    _make(tab, Authenticator())

    assert other_tab.post("/api/account/recovery-codes").status_code == 200


def _sign_in(app, device: Authenticator) -> TestClient:
    client = TestClient(app, base_url=_SITE, follow_redirects=False)
    asked = client.post("/api/auth/passkey/options").json()
    answer = {"id": asked["id"], "credential": device.use(asked["publicKey"])}
    signed_in = client.post("/api/auth/passkey", json=answer)
    return _client(app, signed_in.cookies[HOST_SESSION_COOKIE])


def test_codes_not_saved_yet_are_the_same_ones_wherever_they_are_asked_for(app, conn):
    device = Authenticator()
    client = _client(app, _enrol(conn))
    _make(client, device)
    first = _codes(client)

    assert _codes(client) == first  # a reload
    elsewhere = _sign_in(app, device)
    assert _codes(elsewhere) == first
    client.post("/api/auth/logout")
    later = _sign_in(app, device)
    assert _codes(later) == first

    done = _save(later, first)
    assert stage_of(conn, done.cookies[HOST_SESSION_COOKIE]) == "full"
    assert use_code(conn, "amy", first["codes"][0]).ok
    # The other sign-in holds the same set, so it is done too.
    assert _codes(elsewhere).get("error") == "not_now"
    assert _save(elsewhere, first).status_code == 200


def test_codes_replaced_in_another_tab_are_not_taken_as_saved(app, conn):
    token = _enrol(conn)
    client = _client(app, token)
    _make(client, Authenticator())
    old = _codes(client)
    new = make_codes(conn, "amy", KEY)

    refused = _save(client, old)

    assert (refused.status_code, refused.json()["error"]) == (409, "codes_replaced")
    assert stage_of(conn, token) == "enrol"
    assert _codes(client) == {"id": new.id, "codes": list(new.codes)}


def test_only_making_codes_is_noted_and_the_codes_reach_no_note(app, conn, caplog):
    client = _client(app, _enrol(conn))
    _make(client, Authenticator())
    codes = _codes(client)
    _codes(client)
    page = client.get("/make-passkey").text
    _save(client, codes)

    noted = [str(tuple(row)) for row in conn.execute("SELECT * FROM audit_log")]
    assert sum("codes.made" in line for line in noted) == 1
    said = caplog.text + page + "".join(noted)
    assert not any(code in said for code in codes["codes"])


def test_a_second_passkey_is_advised_to_who_has_only_one(app, conn):
    device = Authenticator()
    client = _client(app, _enrol(conn))
    assert client.get("/make-passkey").json()["advise_second"] is True
    made = _make(client, device).json()["passkey"]["name"]

    page = client.get("/make-passkey").json()
    assert (page["step"], page["advise_second"], page["passkey"]) == ("codes", True, made)

    full = create_session(conn, "amy")
    challenge_id, options = security.register_options(conn, "amy", session_token=full)
    security.register(
        conn,
        "amy",
        challenge_id=challenge_id,
        credential=Authenticator().register(options),
        session_token=full,
        name="Mac",
    )
    assert client.get("/make-passkey").json()["advise_second"] is False
