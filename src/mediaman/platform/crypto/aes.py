"""AES-256-GCM encryption-at-rest for settings.

Provides symmetric encryption for storing secrets (API keys, tokens) in
the SQLite ``settings`` table. Key derivation uses HKDF-SHA256 with a
per-install random 16-byte salt; ciphertexts are v2-prefixed (``0x02``).
The setting key name is passed as GCM AAD on every encrypt/decrypt so
each ciphertext is bound to the row it lives in — moving a ciphertext
between rows fails authentication.

During a key rotation decrypt_value also tries ``MEDIAMAN_SECRET_KEY_PREVIOUS``
(see mediaman.platform.crypto._keyring); encrypt_value always uses the current key.
The canary check and mediaman.platform.crypto.rotation decrypt with one named key at a
time (_decrypt_with_key), so they can tell which key a value is under.
"""

from __future__ import annotations

import base64
import binascii
import collections.abc
import logging
import secrets
import sqlite3

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mediaman.shared.time import now_iso as _now_iso

from ._aes_key import (
    _CANARY_PLAINTEXT,
    _CANARY_SETTING_KEY,
    _GCM_NONCE_BYTES,
    _GCM_TAG_BYTES,
    _MAX_CIPHERTEXT_LEN,
    _V2_PREFIX,
    CryptoInputError,
    _derive_aes_key_hkdf,
    _get_db_path,
    _resolve_salt,
    _salt_cache_pop,
)
from ._keyring import previous_secret_key

logger = logging.getLogger(__name__)


def encrypt_value(
    plaintext: str,
    secret_key: str,
    *,
    conn: sqlite3.Connection | None = None,
    salt: bytes | None = None,
    aad: bytes | None = None,
) -> str:
    """Encrypt a string with AES-256-GCM using an HKDF-derived key.

    Raises:
        ValueError: If neither *conn* nor *salt* is provided — a salt source
            is required to derive the encryption key.
    """
    resolved_salt = _resolve_salt(conn, salt)
    if resolved_salt is None:
        raise ValueError("encrypt_value requires a salt source — pass conn=... or salt=...")
    key = _derive_aes_key_hkdf(secret_key, resolved_salt)
    aesgcm = AESGCM(key)
    nonce = secrets.token_bytes(_GCM_NONCE_BYTES)
    ciphertext = aesgcm.encrypt(nonce, plaintext.encode(), aad)
    return base64.urlsafe_b64encode(_V2_PREFIX + nonce + ciphertext).decode()


def decrypt_value(
    encrypted: str,
    secret_key: str,
    *,
    conn: sqlite3.Connection | None = None,
    salt: bytes | None = None,
    aad: bytes | None = None,
) -> str:
    """Decrypt an AES-256-GCM v2 value produced by encrypt_value.

    Tries *secret_key*, then the previous key set at startup (if any), so a
    setting not yet re-encrypted by ``mediaman-rotate-key`` still reads.

    Args:
        encrypted: Base64url-encoded ciphertext.
        secret_key: Master ``MEDIAMAN_SECRET_KEY``.
        conn: Optional SQLite connection — used to look up the per-install
            HKDF salt.
        salt: Optional explicit salt. Wins over ``conn``.
        aad: Optional Additional Authenticated Data — typically the
            settings row's key name.

    Raises:
        CryptoInputError: If *encrypted* is empty, exceeds the maximum
            ciphertext length, or is not valid base64url.
        ValueError: On a v2-shaped ciphertext when no salt source is
            supplied (neither *conn* nor *salt*) — a key-material
            configuration error, distinct from an authentication failure.
        InvalidTag: When the ciphertext fails authentication under every
            accepted key.
    """
    try:
        return _decrypt_with_key(encrypted, secret_key, conn=conn, salt=salt, aad=aad)
    except InvalidTag:
        previous = previous_secret_key()
        if previous is None:
            raise
        # rationale: a settings ciphertext comes from the local DB, not from a
        # request, so which key opened it is no timing oracle worth hiding.
        try:
            return _decrypt_with_key(encrypted, previous, conn=conn, salt=salt, aad=aad)
        except InvalidTag:
            raise InvalidTag() from None


def _decrypt_with_key(
    encrypted: str,
    secret_key: str,
    *,
    conn: sqlite3.Connection | None = None,
    salt: bytes | None = None,
    aad: bytes | None = None,
) -> str:
    """Decrypt *encrypted* under *secret_key* alone; same contract as decrypt_value."""
    if not encrypted:
        raise CryptoInputError("decrypt_value: empty ciphertext")
    if len(encrypted) > _MAX_CIPHERTEXT_LEN:
        raise CryptoInputError("decrypt_value: ciphertext exceeds max length")

    # ``encrypted`` is attacker/DB-controlled; a malformed base64 string
    # raises ``binascii.Error`` (a ``ValueError`` subclass). Surface it as
    # the documented ``CryptoInputError`` so callers catching the contract
    # don't see an unexpected error type escape.
    try:
        raw = base64.urlsafe_b64decode(encrypted)
    except (binascii.Error, ValueError) as exc:
        raise CryptoInputError("decrypt_value: ciphertext is not valid base64") from exc

    if len(raw) >= 1 + _GCM_NONCE_BYTES + _GCM_TAG_BYTES and raw[:1] == _V2_PREFIX:
        resolved_salt = _resolve_salt(conn, salt)
        if resolved_salt is None:
            # v2-shaped input but no key material — a programming/config
            # error, not a tampered ciphertext. Raise a distinct ValueError
            # (matching encrypt_value) rather than a misleading InvalidTag.
            raise ValueError("decrypt_value requires a salt source — pass conn=... or salt=...")
        key = _derive_aes_key_hkdf(secret_key, resolved_salt)
        aesgcm = AESGCM(key)
        nonce = raw[1 : 1 + _GCM_NONCE_BYTES]
        ciphertext = raw[1 + _GCM_NONCE_BYTES :]
        return aesgcm.decrypt(nonce, ciphertext, aad).decode()

    raise InvalidTag()


def _opens_under(
    conn: sqlite3.Connection, key: str, value: str, secret_key: str | None, plaintext: str | None
) -> bool:
    """True when the settings row *key* holding *value* decrypts under *secret_key* alone.

    With *plaintext*, it must also decrypt to exactly that. ``None`` as the
    key (no previous key configured) never opens anything.
    """
    if not secret_key:
        return False
    try:
        got = _decrypt_with_key(value, secret_key, conn=conn, aad=key.encode())
    except (InvalidTag, ValueError, CryptoInputError):
        return False
    return plaintext is None or got == plaintext


def is_canary_valid(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    previous_secret_key: str | None = None,
    on_failure: collections.abc.Callable[[str], None] | None = None,
) -> bool:
    """Verify the AES key can decrypt a stored canary value.

    When the canary no longer decrypts (the key changed), it is rewritten
    under *secret_key* only if every other encrypted setting decrypts
    with that key; otherwise the check fails and logs which settings
    still need re-entering or clearing.

    During a rotation (*previous_secret_key* set), a canary that decrypts
    under the previous key passes with a warning to run
    ``mediaman-rotate-key``: decrypt_value falls back to that key, so every
    setting still reads. Each key is tried on its own here, never through
    that fallback, so the verdict says which key the database is under.

    Args:
        conn:       Open SQLite connection.
        secret_key: Master ``MEDIAMAN_SECRET_KEY``.
        previous_secret_key: ``MEDIAMAN_SECRET_KEY_PREVIOUS``, or ``None``.
        on_failure: Optional callback invoked with the failure-reason string
                    when the check fails.  The caller (typically
                    ``bootstrap_crypto`` in ``app``) passes a closure
                    that writes a ``security_event`` audit row.  Keeping the
                    audit-write out of ``crypto/`` preserves the leaf-package
                    invariant: ``crypto/`` must not import from
                    ``mediaman.shared.audit``.

    Returns:
        ``True`` on success, ``False`` on any failure.
    """
    row = conn.execute("SELECT value FROM settings WHERE key=?", (_CANARY_SETTING_KEY,)).fetchone()

    if row is None or not row["value"]:
        other = conn.execute(
            "SELECT 1 FROM settings WHERE encrypted=1 AND key != ? LIMIT 1",
            (_CANARY_SETTING_KEY,),
        ).fetchone()
        if other is not None:
            logger.error(
                "AES canary row is missing but encrypted settings exist — "
                "possible database tampering. Refusing to re-seed the "
                "canary; investigate the DB before restarting."
            )
            _invoke_on_failure(on_failure, "canary_missing_with_encrypted_rows")
            return False

        ciphertext = encrypt_value(
            _CANARY_PLAINTEXT,
            secret_key,
            conn=conn,
            aad=_CANARY_SETTING_KEY.encode(),
        )
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 1, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value, encrypted = 1,"
            " updated_at = excluded.updated_at",
            (_CANARY_SETTING_KEY, ciphertext, _now_iso()),
        )
        conn.commit()
        return True

    try:
        decrypted = _decrypt_with_key(
            row["value"],
            secret_key,
            conn=conn,
            aad=_CANARY_SETTING_KEY.encode(),
        )
    except (InvalidTag, ValueError, CryptoInputError):
        if _opens_under(
            conn, _CANARY_SETTING_KEY, row["value"], previous_secret_key, _CANARY_PLAINTEXT
        ):
            logger.warning(
                "Encrypted settings are still under MEDIAMAN_SECRET_KEY_PREVIOUS. They "
                "are read with it for now; run mediaman-rotate-key to re-encrypt them "
                "under MEDIAMAN_SECRET_KEY."
            )
            return True
        return _reseal_canary_or_fail(conn, secret_key, on_failure)

    if decrypted != _CANARY_PLAINTEXT:
        return _fail_canary(
            conn,
            on_failure,
            "canary_plaintext_mismatch",
            "AES key mismatch — canary decrypted to unexpected value. "
            "Rotate all encrypted settings (API keys, tokens) by re-entering "
            "them on the Settings page.",
        )

    if previous_secret_key:
        _log_rows_left_under_previous(conn, previous_secret_key)
    return True


def _log_rows_left_under_previous(conn: sqlite3.Connection, previous_secret_key: str) -> None:
    """Say whether any setting is still under the previous key, once the canary is current.

    A setting re-entered under the old key after ``mediaman-rotate-key`` ran
    cannot happen (the app encrypts under the current key only), but a
    database restored from a backup taken before the rotation can hold one.
    Names are logged, never values.
    """
    rows = conn.execute(
        "SELECT key, value FROM settings WHERE encrypted=1 AND key != ? ORDER BY key",
        (_CANARY_SETTING_KEY,),
    ).fetchall()
    left = [
        r["key"]
        for r in rows
        if _opens_under(conn, r["key"], r["value"], previous_secret_key, None)
    ]
    if left:
        logger.warning(
            "These encrypted settings are still under MEDIAMAN_SECRET_KEY_PREVIOUS: %s. "
            "Run mediaman-rotate-key before removing it.",
            ", ".join(map(repr, left)),
        )
    else:
        logger.info(
            "MEDIAMAN_SECRET_KEY_PREVIOUS is set and no setting is encrypted under it. "
            "Remove it once the links mailed before the rotation have expired."
        )


def _reseal_canary_or_fail(
    conn: sqlite3.Connection,
    secret_key: str,
    on_failure: collections.abc.Callable[[str], None] | None,
) -> bool:
    """Rewrite the canary under *secret_key* if every secret reads under it.

    The canary no longer decrypts, so the key changed. Once every
    encrypted setting has been re-entered or cleared under the new key,
    scans can read all their credentials again and the canary is
    rewritten. While any one still fails, the canary is left alone and
    the check fails, naming those settings (never their values).

    Only *secret_key* counts here, not the previous key: rewriting the
    canary while a setting is readable only under the previous key would
    hide that setting until the previous key is removed and it stops
    reading.
    """
    # The cached salt may belong to a database swapped in under the same
    # path; re-read it so the probe and any rewrite use this DB's salt.
    cache_key = _get_db_path(conn)
    if cache_key:
        _salt_cache_pop(cache_key)

    rows = conn.execute(
        "SELECT key, value FROM settings WHERE encrypted=1 AND key != ? ORDER BY key",
        (_CANARY_SETTING_KEY,),
    ).fetchall()
    unreadable = [
        row["key"]
        for row in rows
        if not _opens_under(conn, row["key"], row["value"], secret_key, None)
    ]

    if unreadable:
        return _fail_canary(
            conn,
            on_failure,
            "canary_decrypt_invalid_tag",
            "AES key mismatch — MEDIAMAN_SECRET_KEY changed and these encrypted "
            f"settings cannot be decrypted with it: {', '.join(map(repr, unreadable))}. "
            "Set MEDIAMAN_SECRET_KEY_PREVIOUS to the old key and run mediaman-rotate-key, "
            "or put the old MEDIAMAN_SECRET_KEY back, or re-enter or clear each of these "
            "settings on the Settings page, then restart mediaman — the key is checked "
            "only at startup.",
        )

    ciphertext = encrypt_value(
        _CANARY_PLAINTEXT,
        secret_key,
        conn=conn,
        aad=_CANARY_SETTING_KEY.encode(),
    )
    conn.execute(
        "UPDATE settings SET value=?, updated_at=? WHERE key=?",
        (ciphertext, _now_iso(), _CANARY_SETTING_KEY),
    )
    conn.commit()
    logger.warning(
        "MEDIAMAN_SECRET_KEY changed; every encrypted setting decrypts with the "
        "new key, so the AES canary was rewritten under it."
    )
    return True


def _fail_canary(
    conn: sqlite3.Connection,
    on_failure: collections.abc.Callable[[str], None] | None,
    reason: str,
    message: str,
) -> bool:
    """Record a canary decrypt/compare failure and return ``False``.

    Logs *message* at WARNING, evicts the cached HKDF salt (so the next
    encrypt/decrypt re-reads it from the DB rather than trusting a salt
    that may belong to a swapped database), and fires the audit callback
    with *reason*. Always returns ``False`` so callers can
    ``return _fail_canary(...)``.
    """
    logger.warning(message)
    cache_key = _get_db_path(conn)
    if cache_key:
        _salt_cache_pop(cache_key)
    _invoke_on_failure(on_failure, reason)
    return False


def _invoke_on_failure(
    on_failure: collections.abc.Callable[[str], None] | None, reason: str
) -> None:
    """Safely invoke *on_failure* (the caller-supplied audit callback).

    Swallows all exceptions so a broken audit path never overrides the
    security verdict returned to the caller.
    """
    if on_failure is None:
        return
    try:
        on_failure(reason)
    except Exception:  # pragma: no cover; rationale: a buggy or slow audit closure (e.g. a signature-mismatch TypeError) must not flip the canary's security verdict — log it and return the verdict the crypto check produced
        logger.exception("canary on_failure callback raised reason=%s", reason)
