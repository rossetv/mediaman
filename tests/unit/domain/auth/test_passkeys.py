"""Passkeys: the round trip, every refusal, and what a removal ends."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
import webauthn
from webauthn.helpers import bytes_to_base64url

from mediaman.domain.auth import passkeys
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.auth.second_step import codes_left as codes_left_for
from mediaman.domain.auth.second_step import make_codes
from mediaman.domain.auth.session_store import create_session, set_session_passkey
from mediaman.platform.db import init_db
from mediaman.shared.time import now_utc
from tests.helpers.opened_dbs import close_opened_dbs  # noqa: F401
from tests.helpers.passkey import PRESENT, Authenticator


@pytest.fixture
def conn(db_path):
    c = init_db(str(db_path))
    create_user(c, "amy", "pass", enforce_policy=False)
    create_user(c, "bob", "pass", enforce_policy=False)
    _address(c, "https://media.example.com")
    yield c
    c.close()


def _address(conn, url: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('base_url', ?, 0, '2026-01-01')",
        (url,),
    )
    conn.commit()


def _enrol(conn, username: str, device: Authenticator | None = None) -> Authenticator:
    device = device or Authenticator()
    session = create_session(conn, username)
    challenge_id, options = passkeys.register_options(conn, username, session_token=session)
    passkeys.register(
        conn,
        username,
        challenge_id=challenge_id,
        credential=device.register(options),
        session_token=session,
        name="Phone",
    )
    return device


def _sign_in(conn, device: Authenticator, *, asked=None, **answer) -> passkeys.Checked:
    challenge_id, options = passkeys.assert_options(conn, "sign_in", **(asked or {}))
    return passkeys.check(
        conn, "sign_in", challenge_id=challenge_id, credential=device.use(options, **answer)
    )


def test_a_passkey_is_made_and_then_signs_its_owner_in(conn):
    session = create_session(conn, "amy")
    challenge_id, options = passkeys.register_options(conn, "amy", session_token=session)

    assert options["rp"]["id"] == "media.example.com"
    assert options["authenticatorSelection"]["residentKey"] == "required"
    assert options["authenticatorSelection"]["userVerification"] == "required"
    assert options["attestation"] == "none"

    device = Authenticator()
    made = passkeys.register(
        conn,
        "amy",
        challenge_id=challenge_id,
        credential=device.register(options),
        session_token=session,
        name="Phone",
    )
    _, asked = passkeys.assert_options(conn, "sign_in")
    signed_in = _sign_in(conn, device)

    assert asked["userVerification"] == "required"
    assert (signed_in.username, signed_in.passkey_id, signed_in.context) == ("amy", made.id, None)
    assert passkeys.list_for(conn, "amy")[0].last_used_at is not None
    assert passkeys.list_for(conn, "bob") == []


def test_the_account_keeps_one_handle_and_its_passkeys_are_not_made_twice(conn):
    first = _enrol(conn, "amy")
    session = create_session(conn, "amy")

    _, options = passkeys.register_options(conn, "amy", session_token=session)
    second = _enrol(conn, "amy")

    assert [c["id"] for c in options["excludeCredentials"]] == [
        bytes_to_base64url(first.credential_id)
    ]
    assert second.user_handle == first.user_handle


def test_a_step_names_its_passkeys_and_hands_back_its_context(conn):
    amy, bob = _enrol(conn, "amy"), _enrol(conn, "bob")
    step = {"username": "amy", "context": "step-1"}

    _, options = passkeys.assert_options(conn, "sign_in", **step)

    assert [c["id"] for c in options["allowCredentials"]] == [bytes_to_base64url(amy.credential_id)]
    assert _sign_in(conn, amy, asked=step).context == "step-1"
    # A security key may say nothing of the account where the passkeys were named.
    assert _sign_in(conn, amy, asked=step, user_handle=None).username == "amy"
    with pytest.raises(passkeys.PasskeyError):
        _sign_in(conn, bob, asked=step)


@pytest.mark.parametrize(
    "answer",
    [
        {"origin": "https://evil.example.com"},
        {"rp_id": "evil.example.com"},
        {"flags": PRESENT},
        {"user_handle": b"x" * 32},
        {"user_handle": None},
    ],
    ids=["another-origin", "another-site", "not-verified", "another-handle", "no-handle"],
)
def test_a_wrong_answer_signs_nobody_in(conn, answer):
    device = _enrol(conn, "amy")

    with pytest.raises(passkeys.PasskeyError):
        _sign_in(conn, device, **answer)


@pytest.mark.parametrize(
    "answer",
    [{"origin": "https://evil.example.com"}, {"rp_id": "evil.example.com"}, {"flags": PRESENT}],
    ids=["another-origin", "another-site", "not-verified"],
)
def test_a_wrong_answer_makes_no_passkey(conn, answer):
    session = create_session(conn, "amy")
    challenge_id, options = passkeys.register_options(conn, "amy", session_token=session)

    with pytest.raises(passkeys.PasskeyError):
        passkeys.register(
            conn,
            "amy",
            challenge_id=challenge_id,
            credential=Authenticator().register(options, **answer),
            session_token=session,
            name="Phone",
        )

    assert passkeys.list_for(conn, "amy") == []


@pytest.mark.parametrize("credential", [None, "{}", [], {}, {"id": "a", "rawId": "é"}])
def test_an_unreadable_answer_is_refused(conn, credential):
    challenge_id, _ = passkeys.assert_options(conn, "sign_in")

    with pytest.raises(passkeys.PasskeyError):
        passkeys.check(conn, "sign_in", challenge_id=challenge_id, credential=credential)


def test_another_devices_key_does_not_pass_for_a_stored_passkey(conn):
    device = _enrol(conn, "amy")
    forger = Authenticator()
    forger.credential_id, forger.user_handle = device.credential_id, device.user_handle

    with pytest.raises(passkeys.PasskeyError):
        _sign_in(conn, forger)


def test_a_passkey_of_another_web_address_is_refused_even_signed_for_this_one(conn):
    device = _enrol(conn, "amy")
    _address(conn, "https://new.example.com")
    device.origin = "https://new.example.com"

    with pytest.raises(passkeys.PasskeyError):
        _sign_in(conn, device)


def test_without_an_https_address_no_passkey_is_asked_for(conn):
    _address(conn, "http://media.example.com")

    with pytest.raises(passkeys.PasskeyError):
        passkeys.assert_options(conn, "sign_in")


def test_a_count_that_goes_back_is_refused_and_one_that_stays_at_zero_passes(conn):
    device = _enrol(conn, "amy")
    _sign_in(conn, device)
    _sign_in(conn, device)
    device.sign_count = 5
    _sign_in(conn, device)
    device.sign_count = 4

    with pytest.raises(passkeys.PasskeyError):
        _sign_in(conn, device)


def test_one_credential_belongs_to_one_account(conn):
    device = _enrol(conn, "amy")

    with pytest.raises(passkeys.PasskeyError):
        _enrol(conn, "bob", device)

    assert passkeys.list_for(conn, "bob") == []


def test_a_challenge_is_used_once_whether_the_answer_was_right_or_wrong(conn):
    device = _enrol(conn, "amy")
    challenge_id, options = passkeys.assert_options(conn, "sign_in")
    passkeys.check(conn, "sign_in", challenge_id=challenge_id, credential=device.use(options))
    with pytest.raises(passkeys.PasskeyError):
        passkeys.check(conn, "sign_in", challenge_id=challenge_id, credential=device.use(options))

    challenge_id, options = passkeys.assert_options(conn, "sign_in")
    with pytest.raises(passkeys.PasskeyError):
        passkeys.check(
            conn,
            "sign_in",
            challenge_id=challenge_id,
            credential=device.use(options, flags=PRESENT),
        )
    with pytest.raises(passkeys.PasskeyError):
        passkeys.check(conn, "sign_in", challenge_id=challenge_id, credential=device.use(options))


_BOUND = {"username": "amy", "session_token": "session-1", "context": "request-1"}


@pytest.mark.parametrize(
    "asked",
    [
        {"purpose": "touch"},
        {"username": "bob"},
        {"session_token": "session-2"},
        {"session_token": None},
        {"context": "request-2"},
        {"context": None},
    ],
)
def test_a_challenge_is_good_only_for_what_it_was_made_for(conn, asked):
    challenge_id, _ = passkeys.new_challenge(conn, "connect", **_BOUND)
    wanted = {"purpose": "connect", **_BOUND, **asked}

    with pytest.raises(passkeys.PasskeyError):
        passkeys.take_challenge(conn, challenge_id, wanted.pop("purpose"), **wanted)


def test_a_sign_in_challenge_serves_no_other_purpose(conn):
    challenge_id, _ = passkeys.new_challenge(conn, "sign_in")

    with pytest.raises(passkeys.PasskeyError):
        passkeys.take_challenge(conn, challenge_id, "touch", username="amy", session_token="s")


def test_only_signing_in_may_be_asked_for_with_no_user_or_session(conn):
    with pytest.raises(ValueError):
        passkeys.new_challenge(conn, "touch", username="amy")


def test_a_challenge_ends_after_five_minutes_and_is_swept_by_the_next(conn, monkeypatch):
    start = now_utc()
    monkeypatch.setattr(passkeys, "now_utc", lambda: start)
    late, _ = passkeys.new_challenge(conn, "sign_in")
    in_time, _ = passkeys.new_challenge(conn, "sign_in")
    passkeys.new_challenge(conn, "sign_in")

    monkeypatch.setattr(passkeys, "now_utc", lambda: start + timedelta(minutes=4, seconds=59))
    assert passkeys.take_challenge(conn, in_time, "sign_in").context is None
    monkeypatch.setattr(passkeys, "now_utc", lambda: start + timedelta(minutes=5, seconds=1))
    with pytest.raises(passkeys.PasskeyError):
        passkeys.take_challenge(conn, late, "sign_in")

    passkeys.new_challenge(conn, "sign_in")
    assert conn.execute("SELECT COUNT(*) FROM auth_challenges").fetchone()[0] == 1


def _remove(conn, username: str, index: int, keep: str = "current") -> str:
    public_id = passkeys.list_for(conn, username)[index].public_id
    return passkeys.remove(conn, username, public_id, keep_session=keep)


def test_an_admin_keeps_the_last_passkey_and_a_viewer_need_not(conn):
    conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'bob'")
    conn.commit()
    _enrol(conn, "amy")
    _enrol(conn, "bob")

    assert [p.can_remove for p in passkeys.list_for(conn, "amy")] == [False]
    assert [p.can_remove for p in passkeys.list_for(conn, "bob")] == [True]
    assert _remove(conn, "amy", 0) == "last"
    assert _remove(conn, "bob", 0) == "removed"
    assert len(passkeys.list_for(conn, "amy")) == 1


@pytest.mark.parametrize(
    ("role", "two_step", "codes_left"),
    [("viewer", False, 0), ("viewer", True, 8), ("admin", False, 8)],
)
def test_recovery_codes_go_only_with_a_viewer_s_last_way_to_use_them(
    conn, role, two_step, codes_left
):
    conn.execute("UPDATE admin_users SET role = ? WHERE username = 'bob'", (role,))
    conn.commit()
    # An admin keeps a passkey, so theirs is the second of two.
    for _ in range(2 if role == "admin" else 1):
        _enrol(conn, "bob")
    make_codes(conn, "bob", "0123456789abcdef" * 4)
    if two_step:
        conn.execute(
            "UPDATE sign_in_security SET totp_on_at = '2026'"
            " WHERE user_id = (SELECT id FROM admin_users WHERE username = 'bob')"
        )
        conn.commit()

    assert _remove(conn, "bob", 0) == "removed"

    shown = conn.execute("SELECT COUNT(codes_shown) FROM sign_in_security").fetchone()[0]
    assert (codes_left_for(conn, "bob"), shown) == (codes_left, int(codes_left > 0))


def test_an_admin_keeps_one_passkey_for_the_site_among_old_ones(conn):
    _enrol(conn, "amy")
    _address(conn, "https://new.example.com")
    _enrol(conn, "amy", Authenticator("https://new.example.com"))

    assert [p.can_remove for p in passkeys.list_for(conn, "amy")] == [True, False]
    assert _remove(conn, "amy", 1) == "last"
    assert _remove(conn, "amy", 0) == "removed"


@pytest.mark.parametrize("url", ["https://new.example.com", ""], ids=["another", "none"])
def test_an_admin_keeps_the_last_passkey_whatever_the_address_becomes(conn, url):
    _enrol(conn, "amy")
    _enrol(conn, "amy")
    _address(conn, url)

    assert _remove(conn, "amy", 0) == "removed"
    assert _remove(conn, "amy", 0) == "last"


def test_nobody_removes_another_persons_passkey(conn):
    _enrol(conn, "amy")
    _enrol(conn, "amy")
    public_id = passkeys.list_for(conn, "amy")[0].public_id

    assert passkeys.remove(conn, "bob", public_id, keep_session="s") == "missing"
    assert len(passkeys.list_for(conn, "amy")) == 2


def test_two_removals_at_once_leave_an_admin_one_passkey(conn, db_path):
    _enrol(conn, "amy")
    _enrol(conn, "amy")
    public_ids = [p.public_id for p in passkeys.list_for(conn, "amy")]
    together = threading.Barrier(2)
    answers: list[str] = []

    def one(public_id: str) -> None:
        own = init_db(str(db_path))
        try:
            together.wait(timeout=5)
            answers.append(passkeys.remove(own, "amy", public_id, keep_session="s"))
        finally:
            own.close()

    threads = [threading.Thread(target=one, args=(p,)) for p in public_ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert sorted(answers) == ["last", "removed"]
    assert len(passkeys.list_for(conn, "amy")) == 1


def test_a_removal_ends_the_other_sign_ins_that_used_the_passkey(conn):
    _enrol(conn, "amy")
    _enrol(conn, "amy")
    first, second = passkeys.list_for(conn, "amy")
    conn.execute("DELETE FROM admin_sessions")
    conn.commit()
    tokens = {}
    for name, passkey in [("current", first), ("other", first), ("unrelated", second)]:
        tokens[name] = create_session(conn, "amy")
        set_session_passkey(conn, tokens[name], passkey.id)
        grant_recent_reauth(conn, tokens[name], "amy")
    tokens["password"] = create_session(conn, "amy")
    conn.execute(
        "INSERT INTO mcp_connections (public_id, user_id, client_id, display_name, created_at,"
        " refresh_hash, refresh_expires) SELECT 'c', id, 'x', 'Claude', '2026-01-01', 'h',"
        " '2027-01-01' FROM admin_users WHERE username = 'amy'"
    )
    conn.commit()

    assert (
        passkeys.remove(conn, "amy", first.public_id, keep_session=tokens["current"]) == "removed"
    )

    left = dict(conn.execute("SELECT token_hash, passkey_id FROM admin_sessions").fetchall())
    by_name = {
        name: left.get(passkeys.hash_token(token), "ended") for name, token in tokens.items()
    }
    assert by_name == {
        "current": None,
        "other": "ended",
        "unrelated": second.id,
        "password": None,
    }
    ticketed = {r[0] for r in conn.execute("SELECT session_token_hash FROM reauth_tickets")}
    assert ticketed == {passkeys.hash_token(tokens[n]) for n in ("current", "unrelated")}
    assert conn.execute("SELECT COUNT(*) FROM mcp_connections").fetchone()[0] == 1


def _register(conn, username: str, token: str) -> None:
    challenge_id, options = passkeys.register_options(conn, username, session_token=token)
    passkeys.register(
        conn,
        username,
        challenge_id=challenge_id,
        credential=Authenticator().register(options),
        session_token=token,
        name="Phone",
    )


def test_a_new_passkey_ends_only_its_owners_other_unfinished_sign_ins(conn):
    _enrol(conn, "amy")
    passkey = passkeys.list_for(conn, "amy")[0]
    conn.execute("DELETE FROM admin_sessions")
    conn.commit()
    tokens = {
        "making": create_session(conn, "amy", stage="enrol"),
        "other": create_session(conn, "amy", stage="enrol"),
        "used a passkey": create_session(conn, "amy", stage="enrol", passkey_id=passkey.id),
        "full": create_session(conn, "amy"),
        "bob's": create_session(conn, "bob", stage="enrol"),
    }
    for name, token in tokens.items():
        grant_recent_reauth(conn, token, "bob" if name == "bob's" else "amy")
    conn.execute(
        "INSERT INTO mcp_connections (public_id, user_id, client_id, display_name, created_at,"
        " refresh_hash, refresh_expires) SELECT 'c', id, 'x', 'Claude', '2026-01-01', 'h',"
        " '2027-01-01' FROM admin_users WHERE username = 'amy'"
    )
    conn.commit()

    _register(conn, "amy", tokens["making"])

    kept = {passkeys.hash_token(token) for name, token in tokens.items() if name != "other"}
    assert {r[0] for r in conn.execute("SELECT token_hash FROM admin_sessions")} == kept
    assert {r[0] for r in conn.execute("SELECT session_token_hash FROM reauth_tickets")} == kept
    assert conn.execute("SELECT COUNT(*) FROM mcp_connections").fetchone()[0] == 1


def test_of_two_unfinished_sign_ins_making_a_passkey_at_once_one_wins(conn, monkeypatch):
    first = create_session(conn, "amy", stage="enrol")
    second = create_session(conn, "amy", stage="enrol")
    real = webauthn.verify_registration_response

    def the_second_finishes_meanwhile(**kwargs):
        monkeypatch.setattr(webauthn, "verify_registration_response", real)
        _register(conn, "amy", second)
        return real(**kwargs)

    monkeypatch.setattr(webauthn, "verify_registration_response", the_second_finishes_meanwhile)

    with pytest.raises(passkeys.PasskeyError):
        _register(conn, "amy", first)

    assert len(passkeys.list_for(conn, "amy")) == 1


def test_a_passkey_is_not_stored_for_a_session_that_ended_while_it_was_checked(conn, monkeypatch):
    real = webauthn.verify_registration_response

    def ends_meanwhile(**kwargs):
        conn.execute("DELETE FROM admin_sessions")
        conn.commit()
        return real(**kwargs)

    monkeypatch.setattr(webauthn, "verify_registration_response", ends_meanwhile)

    with pytest.raises(passkeys.PasskeyError):
        _enrol(conn, "amy")

    assert passkeys.list_for(conn, "amy") == []


def test_a_passkey_removed_while_it_is_checked_signs_nobody_in(conn, monkeypatch):
    device = _enrol(conn, "amy")
    real = webauthn.verify_authentication_response

    def removed_meanwhile(**kwargs):
        conn.execute("DELETE FROM passkeys")
        conn.commit()
        return real(**kwargs)

    monkeypatch.setattr(webauthn, "verify_authentication_response", removed_meanwhile)

    with pytest.raises(passkeys.PasskeyError):
        _sign_in(conn, device)
