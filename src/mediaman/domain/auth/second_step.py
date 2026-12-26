"""What comes after a right password: authenticator codes, recovery codes and the step between.

Every code checked here is counted by `login_lockout` under the account's `code_key`, so no
caller can offer an unlimited number of guesses. Which account needs which step is for
`sign_in_policy` to say.

Using up a code, or a time step, is one statement that says whether it did it, so of two
requests at once only one succeeds.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import sqlite3
from collections.abc import Callable
from datetime import timedelta
from typing import Literal, NamedTuple
from urllib.parse import quote

from cryptography.exceptions import InvalidTag

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.login_lockout import (
    code_key,
    is_locked_out,
    lock_minutes,
    one_attempt_at_a_time,
    record_failure,
    record_success,
)
from mediaman.platform.crypto import CryptoInputError, decrypt_value, encrypt_value
from mediaman.platform.db.connection import write_transaction
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

_TOTP_DIGITS = 6
_TOTP_STEP_SECONDS = 30
_TOTP_SECRET_BYTES = 20

_CODE_COUNT = 8
_CODE_LENGTH = 8
#: 32 characters, none of which looks like another.
_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_CODE_SALT_BYTES = 16

_STEP_LIFETIME = timedelta(minutes=10)

_USER_ID = "(SELECT id FROM admin_users WHERE username = ?)"

StepKind = Literal["passkey", "recovery", "code"]


class CodeCheck(NamedTuple):
    """What came of offering a code."""

    ok: bool
    #: Minutes until a code is looked at again, when wrong ones have locked the account's codes.
    locked_minutes: int | None = None
    #: The recovery codes to show, once two-step sign-in has just been turned on.
    codes: tuple[str, ...] = ()


class Step(NamedTuple):
    """A sign-in whose password was right and which has one thing left to do."""

    username: str
    kind: StepKind
    remember: bool
    next: str


def _counted(
    conn: sqlite3.Connection, username: str, check: Callable[[], bool | None]
) -> CodeCheck:
    """Run *check* under *username*'s lock on codes and count what it says.

    None from *check* means there was nothing to check the code against: not counted.
    """
    key = code_key(username)
    with one_attempt_at_a_time(key):
        if is_locked_out(conn, key):
            record_failure(conn, key)
            return CodeCheck(False, lock_minutes(conn, key))
        right = check()
        if right:
            record_success(conn, key)
            return CodeCheck(True)
        if right is not None:
            record_failure(conn, key)
        return CodeCheck(False, lock_minutes(conn, key))


# -- the authenticator app ----------------------------------------------------


def totp_code(secret: bytes, step: int) -> str:
    """The code of *secret* for the 30-second *step* (RFC 6238, SHA-1)."""
    digest = hmac.new(secret, step.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{number % 10**_TOTP_DIGITS:0{_TOTP_DIGITS}d}"


def _matching_step(secret: bytes, code: str) -> int | None:
    """The step, of now and one either side, whose code is *code*."""
    offered = "".join(code.split()).encode("utf-8", "replace")
    now_step = int(now_utc().timestamp()) // _TOTP_STEP_SECONDS
    found = None
    for step in (now_step - 1, now_step, now_step + 1):
        if hmac.compare_digest(totp_code(secret, step).encode(), offered):
            found = step
    return found


def _secret_label(user_id: int) -> bytes:
    # The label `platform.crypto.rotation` re-encrypts the value under.
    return f"sign_in_security:totp_secret:{user_id}".encode()


def _totp_row(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT user_id, totp_secret, totp_on_at FROM sign_in_security"
        f" WHERE user_id = {_USER_ID} AND totp_secret IS NOT NULL",
        (username,),
    ).fetchone()
    return row


def _open_secret(conn: sqlite3.Connection, row: sqlite3.Row, secret_key: str) -> bytes | None:
    try:
        text = decrypt_value(
            row["totp_secret"], secret_key, conn=conn, aad=_secret_label(row["user_id"])
        )
        return base64.b32decode(text)
    except (InvalidTag, CryptoInputError, ValueError):
        logger.warning("auth.totp_secret_unreadable user_id=%d", row["user_id"])
        return None


def start_two_step(
    conn: sqlite3.Connection, username: str, secret_key: str
) -> tuple[str, str] | None:
    """Make a new authenticator secret and return it with its ``otpauth://`` address.

    Two-step sign-in is not on until `confirm_two_step`. None, with nothing changed, where it
    is on already.
    """
    user = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
    if user is None:
        return None
    secret = base64.b32encode(secrets.token_bytes(_TOTP_SECRET_BYTES)).decode()
    sealed = encrypt_value(secret, secret_key, conn=conn, aad=_secret_label(user["id"]))
    with write_transaction(conn):
        stored = conn.execute(
            "INSERT INTO sign_in_security (user_id, totp_secret) VALUES (?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET totp_secret = excluded.totp_secret,"
            " totp_last_step = NULL WHERE totp_on_at IS NULL",
            (user["id"], sealed),
        ).rowcount
    if not stored:
        return None
    uri = f"otpauth://totp/mediaman:{quote(username, safe='')}?secret={secret}&issuer=mediaman"
    return secret, uri


def confirm_two_step(
    conn: sqlite3.Connection, username: str, code: str, secret_key: str
) -> CodeCheck:
    """Turn two-step sign-in on if *code* is right for the secret just made.

    The answer then holds a new set of recovery codes.
    """
    shown: list[str] = []

    def check() -> bool | None:
        row = _totp_row(conn, username)
        if row is None or row["totp_on_at"] is not None:
            return None
        secret = _open_secret(conn, row, secret_key)
        if secret is None:
            return None
        step = _matching_step(secret, code)
        if step is None:
            return False
        codes, salt, hashes = _new_codes()
        with write_transaction(conn):
            turned_on = conn.execute(
                "UPDATE sign_in_security SET totp_on_at = ?, totp_last_step = ?"
                " WHERE user_id = ? AND totp_on_at IS NULL AND totp_secret = ?",
                (now_utc().isoformat(), step, row["user_id"], row["totp_secret"]),
            ).rowcount
            if not turned_on:
                return None
            _store_codes(conn, row["user_id"], salt, hashes)
        shown.extend(codes)
        return True

    return _counted(conn, username, check)._replace(codes=tuple(shown))


def verify_code(conn: sqlite3.Connection, username: str, code: str, secret_key: str) -> CodeCheck:
    """Use up the authenticator *code* of *username*, who has two-step sign-in on.

    A code, and every one before it, works once.
    """

    def check() -> bool | None:
        row = _totp_row(conn, username)
        if row is None or row["totp_on_at"] is None:
            return None
        secret = _open_secret(conn, row, secret_key)
        if secret is None:
            return None
        step = _matching_step(secret, code)
        if step is None:
            return False
        with write_transaction(conn):
            used = conn.execute(
                "UPDATE sign_in_security SET totp_last_step = ?"
                " WHERE user_id = ? AND totp_on_at IS NOT NULL AND totp_secret = ?"
                " AND (totp_last_step IS NULL OR totp_last_step < ?)",
                (step, row["user_id"], row["totp_secret"], step),
            ).rowcount
        return used == 1

    return _counted(conn, username, check)


def stop_two_step(conn: sqlite3.Connection, username: str) -> bool:
    """Turn two-step sign-in off and drop its recovery codes; False where it was not on."""
    with write_transaction(conn):
        stopped = conn.execute(
            "UPDATE sign_in_security SET totp_secret = NULL, totp_on_at = NULL,"
            " totp_last_step = NULL, codes_salt = NULL, codes_saved_at = NULL"
            f" WHERE user_id = {_USER_ID} AND totp_on_at IS NOT NULL",
            (username,),
        ).rowcount
        if stopped:
            conn.execute(f"DELETE FROM recovery_codes WHERE user_id = {_USER_ID}", (username,))
    return stopped == 1


# -- recovery codes -----------------------------------------------------------


def _hash_code(code: str, salt: bytes) -> bytes:
    # Not keyed with the server's secret: a lost or changed key must not lock anyone out.
    return hashlib.scrypt(code.encode("utf-8", "replace"), salt=salt, n=2**14, r=8, p=1, dklen=32)


def _new_codes() -> tuple[list[str], bytes, list[bytes]]:
    """A new set as it is shown, with its salt and the hashes to store."""
    plain: set[str] = set()
    while len(plain) < _CODE_COUNT:
        plain.add("".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH)))
    salt = secrets.token_bytes(_CODE_SALT_BYTES)
    half = _CODE_LENGTH // 2
    return (
        [f"{code[:half]}-{code[half:]}" for code in plain],
        salt,
        [_hash_code(code, salt) for code in plain],
    )


def _store_codes(conn: sqlite3.Connection, user_id: int, salt: bytes, hashes: list[bytes]) -> None:
    conn.execute(
        "INSERT INTO sign_in_security (user_id, codes_salt) VALUES (?, ?)"
        " ON CONFLICT(user_id) DO UPDATE SET codes_salt = excluded.codes_salt,"
        " codes_saved_at = NULL",
        (user_id, salt),
    )
    conn.execute("DELETE FROM recovery_codes WHERE user_id = ?", (user_id,))
    conn.executemany(
        "INSERT INTO recovery_codes (user_id, code_hash) VALUES (?, ?)",
        [(user_id, code_hash) for code_hash in hashes],
    )


def make_codes(conn: sqlite3.Connection, username: str) -> list[str]:
    """Replace *username*'s recovery codes with a new set, not yet saved, and return it.

    The one time the codes can be read. Empty for an unknown name.
    """
    codes, salt, hashes = _new_codes()
    with write_transaction(conn):
        user = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
        if user is None:
            return []
        _store_codes(conn, user["id"], salt, hashes)
    return codes


def mark_saved(conn: sqlite3.Connection, username: str) -> None:
    """Note that *username* has saved the codes they were shown."""
    with write_transaction(conn):
        conn.execute(
            "UPDATE sign_in_security SET codes_saved_at = ?"
            f" WHERE user_id = {_USER_ID} AND codes_salt IS NOT NULL",
            (now_utc().isoformat(), username),
        )


def codes_left(conn: sqlite3.Connection, username: str) -> int:
    row = conn.execute(
        f"SELECT COUNT(*) FROM recovery_codes WHERE user_id = {_USER_ID} AND used_at IS NULL",
        (username,),
    ).fetchone()
    return int(row[0])


def use_code(conn: sqlite3.Connection, username: str, code: str) -> CodeCheck:
    """Use up one of *username*'s recovery codes. Spaces, dashes and small letters are taken."""
    offered = "".join(code.split()).replace("-", "").upper()

    def check() -> bool | None:
        row = conn.execute(
            f"SELECT codes_salt FROM sign_in_security WHERE user_id = {_USER_ID}", (username,)
        ).fetchone()
        if row is None or row["codes_salt"] is None:
            return None
        code_hash = _hash_code(offered, row["codes_salt"])
        with write_transaction(conn):
            used = conn.execute(
                "UPDATE recovery_codes SET used_at = ?"
                f" WHERE user_id = {_USER_ID} AND code_hash = ? AND used_at IS NULL",
                (now_utc().isoformat(), username, code_hash),
            ).rowcount
        return used == 1

    return _counted(conn, username, check)


# -- the step between the password and the session ----------------------------


def begin_step(
    conn: sqlite3.Connection, username: str, kind: StepKind, *, remember: bool, next_path: str
) -> str:
    """Start the second step of a sign-in and return the token that names it."""
    token = secrets.token_urlsafe(32)
    now = now_utc()
    with write_transaction(conn):
        conn.execute("DELETE FROM sign_in_steps WHERE expires_at <= ?", (now.isoformat(),))
        conn.execute(
            "INSERT INTO sign_in_steps (token_hash, user_id, kind, remember, next, expires_at)"
            f" VALUES (?, {_USER_ID}, ?, ?, ?, ?)",
            (
                hash_token(token),
                username,
                kind,
                int(remember),
                next_path,
                (now + _STEP_LIFETIME).isoformat(),
            ),
        )
    return token


def read_step(conn: sqlite3.Connection, token: str) -> Step | None:
    """The step *token* names; None once it is over or ended."""
    row = conn.execute(
        "SELECT u.username, s.kind, s.remember, s.next FROM sign_in_steps AS s"
        " JOIN admin_users AS u ON u.id = s.user_id"
        " WHERE s.token_hash = ? AND s.expires_at > ?",
        (hash_token(token), now_utc().isoformat()),
    ).fetchone()
    if row is None:
        return None
    return Step(row["username"], row["kind"], bool(row["remember"]), row["next"])


def end_step(conn: sqlite3.Connection, token: str) -> bool:
    """End the step; True for the one call that ended it while it still held."""
    with write_transaction(conn):
        ended = conn.execute(
            "DELETE FROM sign_in_steps WHERE token_hash = ? AND expires_at > ?",
            (hash_token(token), now_utc().isoformat()),
        ).rowcount
    return ended == 1
