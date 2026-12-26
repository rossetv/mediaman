"""Who needs which proof: each kind of account, with and without a site for passkeys."""

from __future__ import annotations

import pytest

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.second_step import make_codes, mark_saved
from mediaman.domain.auth.sign_in_policy import (
    Site,
    after_password,
    codes_saved,
    has_passkey,
    opens_at,
    passkey_site,
    proof_needed,
    two_step_on,
)
from mediaman.platform.db import init_db
from tests.helpers.opened_dbs import close_opened_dbs  # noqa: F401

_SITE = "https://media.example.com"


@pytest.fixture
def conn(db_path):
    c = init_db(str(db_path))
    create_user(c, "amy", "pass", enforce_policy=False)
    yield c
    c.close()


def _address(conn, url: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('base_url', ?, 0, '2026-01-01')",
        (url,),
    )
    conn.commit()


def _passkey(conn, rp_id: str) -> None:
    conn.execute(
        "INSERT INTO passkeys (public_id, user_id, credential_id, public_key, rp_id, name,"
        " created_at) SELECT ?, id, ?, x'00', ?, 'iPhone', '2026-01-01' FROM admin_users",
        (rp_id, rp_id.encode(), rp_id),
    )
    conn.commit()


def _two_step(conn) -> None:
    conn.execute(
        "INSERT INTO sign_in_security (user_id, totp_on_at) SELECT id, '2026-01-01'"
        " FROM admin_users"
    )
    conn.commit()


@pytest.mark.parametrize(
    ("url", "site"),
    [
        (_SITE, Site("media.example.com", _SITE)),
        (" HTTPS://Media.Example.com:443/app/ ", Site("media.example.com", _SITE)),
        (
            "https://media.example.com:8443",
            Site("media.example.com", "https://media.example.com:8443"),
        ),
        ("http://localhost:8282", Site("localhost", "http://localhost:8282")),
        ("https://localhost", Site("localhost", "https://localhost")),
        ("http://media.example.com", None),
        ("https://192.0.2.10", None),
        ("https://[2001:db8::1]", None),
        ("https://media.example.com:port", None),
        ("media.example.com", None),
        ("", None),
    ],
)
def test_passkeys_work_on_https_with_a_name_or_on_localhost(conn, url, site):
    _address(conn, url)

    assert passkey_site(conn) == site


# The passkeys an account has: none, one for the saved address, or one for another.
_NONE, _HERE, _ELSEWHERE = (), ("media.example.com",), ("old.example.com",)


@pytest.mark.parametrize(
    ("role", "url", "passkeys", "two_step", "saved", "asked", "opens", "after_recovery", "proof"),
    [
        ("viewer", _SITE, _NONE, False, False, "open", "full", "full", "password"),
        ("viewer", _SITE, _HERE, False, False, "open", "full", "full", "either"),
        ("viewer", _SITE, _ELSEWHERE, True, False, "code", "full", "full", "password"),
        ("viewer", "", _HERE, True, False, "code", "full", "full", "password"),
        ("admin", _SITE, _HERE, False, True, "passkey", "full", "enrol", "passkey"),
        ("admin", _SITE, _HERE, False, False, "passkey", "enrol", "enrol", "passkey"),
        ("admin", _SITE, _HERE, True, True, "passkey", "full", "enrol", "passkey"),
        ("admin", _SITE, _NONE, False, False, "open", "enrol", "enrol", "make"),
        ("admin", _SITE, _NONE, True, True, "code", "enrol", "enrol", "make"),
        ("admin", _SITE, _ELSEWHERE, True, True, "recovery", "enrol", "enrol", "make"),
        ("admin", "", _NONE, False, False, "open", "full", "full", "password"),
        ("admin", "", _NONE, True, False, "code", "full", "full", "password"),
        ("admin", "", _HERE, True, False, "recovery", "full", "full", "password"),
    ],
)
def test_the_account_and_the_saved_address_decide_the_proof(
    conn, role, url, passkeys, two_step, saved, asked, opens, after_recovery, proof
):
    conn.execute("UPDATE admin_users SET role = ?", (role,))
    _address(conn, url)
    for rp_id in passkeys:
        _passkey(conn, rp_id)
    if two_step:
        _two_step(conn)
    if saved:
        mark_saved(conn, "amy", make_codes(conn, "amy", "0123456789abcdef" * 4).id)

    assert after_password(conn, "amy") == asked
    assert opens_at(conn, "amy", by_recovery=False) == opens
    assert opens_at(conn, "amy", by_recovery=True) == after_recovery
    assert proof_needed(conn, "amy") == proof


def test_what_an_account_holds_is_read_for_that_account_alone(conn):
    _address(conn, _SITE)
    _passkey(conn, "old.example.com")
    _two_step(conn)
    create_user(conn, "bob", "pass", enforce_policy=False)

    assert has_passkey(conn, "amy")
    assert not has_passkey(conn, "amy", here=True)
    assert two_step_on(conn, "amy")
    assert not codes_saved(conn, "amy")
    assert not has_passkey(conn, "bob")
    assert not two_step_on(conn, "bob")

    conn.execute("UPDATE sign_in_security SET codes_saved_at = '2026-01-01'")

    assert codes_saved(conn, "amy")
    assert not codes_saved(conn, "bob")
