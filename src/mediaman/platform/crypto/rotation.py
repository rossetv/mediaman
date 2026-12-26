"""Re-encrypt every encrypted setting and stored secret from the previous key to the current one.

The core of ``mediaman-rotate-key`` (mediaman.cli.rotate_key). It decrypts
each row with one named key at a time, never through decrypt_value's fallback,
so it knows which rows are already under the current key and leaves them alone.

The whole pass runs in one ``BEGIN IMMEDIATE`` transaction: the write lock is
held from the first read to the commit, so a setting saved by the running app
cannot slip in between, and any failure rolls every row back. Running it again
after it succeeded finds every row current and changes nothing.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag

from mediaman.shared.time import now_iso as _now_iso

from ._aes_key import CryptoInputError, _get_db_path, _load_or_create_salt, _salt_cache_pop
from .aes import _decrypt_with_key, _opens_under, encrypt_value

_KEYS_UNUSABLE = (
    "Cannot re-encrypt: MEDIAMAN_SECRET_KEY_PREVIOUS must be set, and differ from "
    "MEDIAMAN_SECRET_KEY."
)


class RotationError(Exception):
    """Raised when the settings cannot all be moved to the current key; nothing was changed."""


@dataclass(frozen=True)
class RotationReport:
    """What a rotation pass did, by setting name (values are never held here)."""

    reencrypted: tuple[str, ...]
    """Rows moved from the previous key to the current one, the canary among them."""
    already_current: tuple[str, ...]
    """Rows that already decrypted under the current key and were left as they were."""


def reencrypt_settings(
    conn: sqlite3.Connection, secret_key: str, previous_secret_key: str
) -> RotationReport:
    """Move every encrypted setting, the canary among them, from the previous key to *secret_key*.

    All or nothing: every row is decrypted before any is written, each new
    ciphertext is checked to decrypt back to its value, and a failure at any
    step rolls the transaction back.

    Raises:
        RotationError: A key is missing or the two are the same, or a row
            decrypts under neither key (its name is given, never its value),
            recovery codes still to be saved aside: those are dropped.
            The database is unchanged.
        sqlite3.Error: The database could not be written; it is unchanged.
    """
    if not secret_key or not previous_secret_key or secret_key == previous_secret_key:
        raise RotationError(_KEYS_UNUSABLE)

    # Re-read this DB's salt rather than trust one cached for another file at this path.
    cache_key = _get_db_path(conn)
    if cache_key:
        _salt_cache_pop(cache_key)
    # The salt row must exist before the write lock is taken: its first-run
    # seeding commits, which would end the transaction below.
    _load_or_create_salt(conn)

    # Raises if the caller left a transaction open, rather than commit it unseen.
    conn.execute("BEGIN IMMEDIATE")
    try:
        report = _reencrypt_in_transaction(conn, secret_key, previous_secret_key)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return report


# Secret columns outside settings, as (table, column, key), sealed with the aad
# "<table>:<column>:<key's value>".
_ROW_SECRETS = (
    ("engine_indexers", "api_key", "id"),
    ("engine_download_clients", "password", "id"),
    ("sign_in_security", "totp_secret", "user_id"),
    ("sign_in_security", "codes_shown", "user_id"),
)
# Of those, the ones emptied where neither key reads them: their person is given a new value.
_REPLACEABLE = frozenset({("sign_in_security", "codes_shown")})


@dataclass(frozen=True)
class _Secret:
    label: str  # the aad the value was sealed with, and the name reported
    value: str
    write: str  # UPDATE taking (ciphertext, *write_args)
    write_args: tuple[object, ...]
    replaceable: bool = False


def _stored_secrets(conn: sqlite3.Connection) -> list[_Secret]:
    rows = conn.execute("SELECT key, value FROM settings WHERE encrypted=1 ORDER BY key").fetchall()
    secrets = [
        _Secret(
            r["key"],
            r["value"],
            "UPDATE settings SET value=?, updated_at=? WHERE key=? AND encrypted=1",
            (_now_iso(), r["key"]),
        )
        for r in rows
    ]
    # An install that never set the engine up may lack its tables.
    present = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    for table, column, key in _ROW_SECRETS:
        if table not in present:
            continue
        # rationale: table and columns come from _ROW_SECRETS, never from a caller.
        for r in conn.execute(
            f"SELECT {key}, {column} FROM {table} WHERE {column} IS NOT NULL AND {column} != ''"
            f" ORDER BY {key}"
        ).fetchall():
            secrets.append(
                _Secret(
                    f"{table}:{column}:{r[key]}",
                    r[column],
                    f"UPDATE {table} SET {column}=? WHERE {key}=?",
                    (r[key],),
                    (table, column) in _REPLACEABLE,
                )
            )
    return secrets


def _reencrypt_in_transaction(
    conn: sqlite3.Connection, secret_key: str, previous_secret_key: str
) -> RotationReport:
    current: list[str] = []
    moved: list[tuple[_Secret, str]] = []
    unreadable: list[str] = []
    for secret in _stored_secrets(conn):
        if _opens_under(conn, secret.label, secret.value, secret_key, None):
            current.append(secret.label)
            continue
        plaintext = _plaintext_under(conn, secret.label, secret.value, previous_secret_key)
        if plaintext is not None:
            moved.append((secret, plaintext))
        elif secret.replaceable:
            conn.execute(secret.write, (None, *secret.write_args))
        else:
            unreadable.append(secret.label)

    if unreadable:
        raise RotationError(
            "These encrypted values decrypt under neither MEDIAMAN_SECRET_KEY nor "
            f"MEDIAMAN_SECRET_KEY_PREVIOUS: {', '.join(map(repr, unreadable))}. Check that "
            "MEDIAMAN_SECRET_KEY_PREVIOUS is the old key. Nothing was changed."
        )

    for secret, plaintext in moved:
        label = secret.label
        ciphertext = encrypt_value(plaintext, secret_key, conn=conn, aad=label.encode())
        if not _opens_under(conn, label, ciphertext, secret_key, plaintext):
            # rationale: cannot happen with a working AES-GCM; checked so a
            # broken build never commits a value nobody can read back.
            raise RotationError(
                f"Re-encrypted {label!r} did not decrypt back. Nothing was changed."
            )
        conn.execute(secret.write, (ciphertext, *secret.write_args))

    return RotationReport(
        reencrypted=tuple(s.label for s, _ in moved), already_current=tuple(current)
    )


def _plaintext_under(conn: sqlite3.Connection, key: str, value: str, secret_key: str) -> str | None:
    """The row's value decrypted under *secret_key* alone, or ``None`` where it does not decrypt."""
    try:
        return _decrypt_with_key(value, secret_key, conn=conn, aad=key.encode())
    except (InvalidTag, ValueError, CryptoInputError):
        return None
