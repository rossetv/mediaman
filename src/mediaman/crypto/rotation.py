"""Re-encrypt every encrypted setting from the previous ``MEDIAMAN_SECRET_KEY`` to the current one.

The core of ``mediaman-rotate-key`` (mediaman.bootstrap.rotate_key). It decrypts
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

from mediaman.core.time import now_iso as _now_iso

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
            decrypts under neither key (its name is given, never its value).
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


def _reencrypt_in_transaction(
    conn: sqlite3.Connection, secret_key: str, previous_secret_key: str
) -> RotationReport:
    rows = conn.execute("SELECT key, value FROM settings WHERE encrypted=1 ORDER BY key").fetchall()

    current: list[str] = []
    moved: list[tuple[str, str]] = []
    unreadable: list[str] = []
    for row in rows:
        key, value = row["key"], row["value"]
        if _opens_under(conn, key, value, secret_key, None):
            current.append(key)
            continue
        plaintext = _plaintext_under(conn, key, value, previous_secret_key)
        if plaintext is None:
            unreadable.append(key)
        else:
            moved.append((key, plaintext))

    if unreadable:
        raise RotationError(
            "These encrypted settings decrypt under neither MEDIAMAN_SECRET_KEY nor "
            f"MEDIAMAN_SECRET_KEY_PREVIOUS: {', '.join(map(repr, unreadable))}. Check that "
            "MEDIAMAN_SECRET_KEY_PREVIOUS is the old key. Nothing was changed."
        )

    now = _now_iso()
    for key, plaintext in moved:
        ciphertext = encrypt_value(plaintext, secret_key, conn=conn, aad=key.encode())
        if not _opens_under(conn, key, ciphertext, secret_key, plaintext):
            # rationale: cannot happen with a working AES-GCM; checked so a
            # broken build never commits a value nobody can read back.
            raise RotationError(f"Re-encrypted {key!r} did not decrypt back. Nothing was changed.")
        conn.execute(
            "UPDATE settings SET value=?, updated_at=? WHERE key=? AND encrypted=1",
            (ciphertext, now, key),
        )

    return RotationReport(
        reencrypted=tuple(key for key, _ in moved), already_current=tuple(current)
    )


def _plaintext_under(conn: sqlite3.Connection, key: str, value: str, secret_key: str) -> str | None:
    """The row's value decrypted under *secret_key* alone, or ``None`` where it does not decrypt."""
    try:
        return _decrypt_with_key(value, secret_key, conn=conn, aad=key.encode())
    except (InvalidTag, ValueError, CryptoInputError):
        return None
