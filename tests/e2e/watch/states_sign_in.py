"""The sign-in states of the stand-in app, and the made-up passkeys and codes they hold.

In these states mediaman's web address is the stand-in's own by the name localhost, since a
passkey cannot belong to 127.0.0.1. A browser test seeds the same passkey (``passkey``) into
its virtual authenticator.
"""

from __future__ import annotations

import base64
import hashlib
import os
import sqlite3
from typing import Any

from tests.e2e.watch import library as lib

PASSWORDS = {"amy": "Quiet-Engines-at-dawn-2026", "bob": "Lantern-Keepers-on-the-coast"}
ROLES = {"amy": "admin", "bob": "viewer"}

#: The site's name in these states.
RP_ID = "localhost"
#: amy's passkeys in ``sign_in_passkeys``: name, the day made and the day last used.
PASSKEYS = (
    ("iPhone", "2026-12-04", "2026-12-12"),
    ("Mac", "2026-12-05", "2026-12-11"),
    ("Security key", "2026-12-06", None),
)
AMY_CODES = tuple(f"AMY{n}-{str(n) * 4}" for n in range(2, 10))
BOB_CODES = tuple(f"BBB{n}-{str(n) * 4}" for n in range(2, 10))
#: bob's authenticator app in ``sign_in_two_step``, as the key is typed into one.
BOB_TOTP = "MFRGGZDFMZTWQ2LKNNWG23TPOBYXE43U"

_CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"


def restore(conn: sqlite3.Connection) -> None:
    """amy an admin and bob a viewer again, whatever was done to them in the state before."""
    from mediaman.domain.auth.password_hash import create_user

    for name, role in ROLES.items():
        found = conn.execute(
            "UPDATE admin_users SET role = ? WHERE username = ?", (role, name)
        ).rowcount
        conn.commit()
        if not found:
            create_user(conn, name, PASSWORDS[name], role=role)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _key(name: str) -> Any:
    from cryptography.hazmat.primitives.asymmetric import ec

    seed = hashlib.sha256(f"e2e passkey: {name}".encode()).digest()
    return ec.derive_private_key(int.from_bytes(seed), ec.SECP256R1())


def passkey(name: str) -> dict[str, str]:
    """amy's passkey *name*, as ``context.credentials.create`` takes it beside the site."""
    from cryptography.hazmat.primitives import serialization as s

    key = _key(name)
    private = key.private_bytes(s.Encoding.DER, s.PrivateFormat.PKCS8, s.NoEncryption())
    public = key.public_key().public_bytes(s.Encoding.DER, s.PublicFormat.SubjectPublicKeyInfo)
    return {
        "id": _b64(hashlib.sha256(name.encode()).digest()),
        "user_handle": _b64(_handle("amy")),
        "private_key": _b64(private),
        "public_key": _b64(public),
    }


def _handle(username: str) -> bytes:
    return hashlib.sha256(f"e2e handle: {username}".encode()).digest()


def _user_id(conn: sqlite3.Connection, username: str) -> int:
    row = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
    return int(row[0])


def _site(conn: sqlite3.Connection) -> None:
    from tests.e2e.watch import states

    states._set(conn, "base_url", f"http://{RP_ID}:{os.environ['MEDIAMAN_PORT']}")


def _codes(conn: sqlite3.Connection, username: str, codes: tuple[str, ...]) -> None:
    from mediaman.domain.auth import second_step

    salt = hashlib.sha256(username.encode()).digest()[:16]
    hashes = [second_step._hash_code(code.replace("-", ""), salt) for code in codes]
    shown = second_step.CodeSet(second_step._codes_id(salt), codes)
    new = second_step._NewCodes(shown, salt, hashes, sealed=None)
    second_step._store_codes(conn, _user_id(conn, username), new)
    conn.commit()
    second_step.mark_saved(conn, username, shown.id)


def _passkeys(conn: sqlite3.Connection) -> None:
    import cbor2

    for name, made, used in PASSKEYS:
        point = _key(name).public_key().public_numbers()
        cose = {1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32), -3: point.y.to_bytes(32)}
        conn.execute(
            "INSERT INTO passkeys (public_id, user_id, credential_id, public_key, rp_id, name,"
            " created_at, last_used_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"e2e-{name.replace(' ', '-').lower()}",
                _user_id(conn, "amy"),
                hashlib.sha256(name.encode()).digest(),
                cbor2.dumps(cose),
                RP_ID,
                name,
                f"{made}T09:00:00+00:00",
                used and f"{used}T09:00:00+00:00",
            ),
        )
    conn.execute(
        "INSERT INTO sign_in_security (user_id, passkey_handle) VALUES (?, ?)",
        (_user_id(conn, "amy"), _handle("amy")),
    )


def _claude(conn: sqlite3.Connection, username: str) -> None:
    """One Claude of *username*'s, connected as the code exchange makes it."""
    from mediaman.domain.auth.oauth import store

    client = store.register_client(
        conn, {"redirect_uris": [_CLAUDE_CALLBACK], "client_name": "Claude"}
    )
    verifier = "e" * 50
    user_id = _user_id(conn, username)
    store.open_window(conn, user_id)
    code = store.issue_code(
        conn,
        client_id=client,
        user_id=user_id,
        display_name="Claude on the web",
        redirect_uri=_CLAUDE_CALLBACK,
        code_challenge=_b64(hashlib.sha256(verifier.encode()).digest()),
    )
    store.exchange_code(
        conn, code=code, client_id=client, redirect_uri=_CLAUDE_CALLBACK, code_verifier=verifier
    )
    store.stop_window(conn, user_id)


def _first(conn: sqlite3.Connection, _secret_key: str) -> None:
    _site(conn)


def _with_passkeys(conn: sqlite3.Connection, secret_key: str) -> None:
    from tests.e2e.watch import states

    states._mail_setup(conn, secret_key, on=True)
    _site(conn)
    states._email(conn, "amy", "amy@example.com")
    states._email(conn, "bob", "bob@example.com")  # or bob is asked for one as he arrives
    _passkeys(conn)
    _codes(conn, "amy", AMY_CODES)
    _claude(conn, "amy")


def _two_step(conn: sqlite3.Connection, secret_key: str) -> None:
    from mediaman.domain.auth import second_step
    from mediaman.platform.crypto import encrypt_value

    _site(conn)
    user_id = _user_id(conn, "bob")
    label = second_step._secret_label(user_id)
    conn.execute(
        "INSERT INTO sign_in_security (user_id, totp_secret, totp_on_at) VALUES (?, ?, ?)",
        (user_id, encrypt_value(BOB_TOTP, secret_key, conn=conn, aad=label), lib.NOW),
    )
    _codes(conn, "bob", BOB_CODES)


STATES = {
    "sign_in_first": _first,  # amy, an admin, has no passkey yet
    "sign_in_passkeys": _with_passkeys,  # amy has three passkeys, codes and a Claude; bob plain
    "sign_in_two_step": _two_step,  # bob has the authenticator app
}
