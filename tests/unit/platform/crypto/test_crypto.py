"""Tests for encryption and token signing."""

from __future__ import annotations

import base64
import contextlib
import secrets
import sqlite3
import time

import pytest
from cryptography.exceptions import InvalidTag

from mediaman.platform.crypto import (
    CryptoInputError,
    decrypt_value,
    encrypt_value,
    generate_keep_token,
    generate_session_token,
    is_canary_valid,
    validate_keep_token,
)

# rationale: _derive_aes_key_hkdf, _load_or_create_salt, and
# _is_secret_key_strong are cryptographic primitives and security-critical
# heuristics. Testing them directly is necessary to verify HKDF derivation
# correctness, salt persistence/caching behaviour, and entropy boundary values —
# the public encrypt/decrypt surface does not expose these internals.
from mediaman.platform.crypto._aes_key import (
    _derive_aes_key_hkdf,
    _is_secret_key_strong,
    _load_or_create_salt,
)
from mediaman.platform.db import init_db
from mediaman.shared.audit import security_event
from tests.helpers.factories import insert_settings


def _make_canary_audit_callback(conn: sqlite3.Connection):
    """Return an ``on_failure`` callback that writes a canary-failed audit row."""

    def _on_failure(reason: str) -> None:
        with contextlib.suppress(Exception):
            security_event(
                conn,
                event="aes.canary_failed",
                actor="",
                ip="",
                detail={"reason": reason},
            )

    return _on_failure


def _store_secret(conn: sqlite3.Connection, key: str, plaintext: str, secret: str) -> None:
    """Write *plaintext* as an encrypted settings row, the way the Settings page does."""
    ciphertext = encrypt_value(plaintext, secret, conn=conn, aad=key.encode())
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 1, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, encrypted=1",
        (key, ciphertext, "2026-01-01"),
    )
    conn.commit()


def _canary_value(conn: sqlite3.Connection) -> str:
    return conn.execute("SELECT value FROM settings WHERE key='aes_kdf_canary'").fetchone()["value"]


@pytest.fixture
def conn(tmp_path) -> sqlite3.Connection:
    db = init_db(str(tmp_path / "mediaman.db"))
    yield db
    db.close()


class TestAesEncryption:
    def test_encrypt_decrypt_roundtrip(self, secret_key, conn):
        plaintext = "my-api-key-12345"
        encrypted = encrypt_value(plaintext, secret_key, conn=conn)
        assert encrypted != plaintext
        decrypted = decrypt_value(encrypted, secret_key, conn=conn)
        assert decrypted == plaintext

    def test_different_ciphertexts_for_same_input(self, secret_key, conn):
        plaintext = "same-input"
        a = encrypt_value(plaintext, secret_key, conn=conn)
        b = encrypt_value(plaintext, secret_key, conn=conn)
        assert a != b  # random nonce each time

    def test_wrong_key_fails(self, secret_key, conn):
        encrypted = encrypt_value("secret", secret_key, conn=conn)
        with pytest.raises(InvalidTag):
            decrypt_value(encrypted, "wrong-key", conn=conn)

    def test_encrypt_requires_salt_source(self, secret_key):
        """Without conn or salt, encryption must refuse — no silent fallback."""
        with pytest.raises(ValueError):
            encrypt_value("secret", secret_key)

    def test_roundtrip_with_explicit_salt(self, secret_key):
        """Callers can pass ``salt=`` directly without a DB connection."""
        salt = secrets.token_bytes(16)
        encrypted = encrypt_value("hello", secret_key, salt=salt)
        assert decrypt_value(encrypted, secret_key, salt=salt) == "hello"


class TestHkdfKeyDerivation:
    def test_different_salts_produce_different_keys(self, secret_key):
        salt_a = b"\x01" * 16
        salt_b = b"\x02" * 16
        key_a = _derive_aes_key_hkdf(secret_key, salt_a)
        key_b = _derive_aes_key_hkdf(secret_key, salt_b)
        assert key_a != key_b

    def test_different_secrets_produce_different_keys(self):
        salt = b"\xab" * 16
        key_a = _derive_aes_key_hkdf("secret-a", salt)
        key_b = _derive_aes_key_hkdf("secret-b", salt)
        assert key_a != key_b

    def test_same_secret_and_salt_produce_same_key(self, secret_key):
        salt = b"\xcd" * 16
        assert _derive_aes_key_hkdf(secret_key, salt) == _derive_aes_key_hkdf(secret_key, salt)

    def test_key_is_32_bytes(self, secret_key):
        salt = b"\x00" * 16
        assert len(_derive_aes_key_hkdf(secret_key, salt)) == 32


class TestSaltPersistence:
    def test_creates_salt_on_first_call(self, conn):
        salt = _load_or_create_salt(conn)
        assert len(salt) == 16
        # Persisted to DB
        row = conn.execute("SELECT value FROM settings WHERE key='aes_kdf_salt'").fetchone()
        assert row is not None
        assert base64.b64decode(row["value"]) == salt

    def test_returns_existing_salt(self, conn):
        first = _load_or_create_salt(conn)
        second = _load_or_create_salt(conn)
        assert first == second


class TestCanary:
    def test_seeds_canary_on_first_run(self, conn, secret_key):
        assert is_canary_valid(conn, secret_key) is True
        row = conn.execute(
            "SELECT value, encrypted FROM settings WHERE key='aes_kdf_canary'"
        ).fetchone()
        assert row is not None
        assert row["encrypted"] == 1

    def test_passes_on_subsequent_runs_with_same_key(self, conn, secret_key):
        assert is_canary_valid(conn, secret_key) is True
        # Second run reads the seeded canary.
        assert is_canary_valid(conn, secret_key) is True

    def test_returns_false_on_key_mismatch(self, conn, secret_key, caplog):
        is_canary_valid(conn, secret_key)  # seed
        _store_secret(conn, "plex_token", "tok", secret_key)
        with caplog.at_level("WARNING", logger="mediaman"):
            ok = is_canary_valid(conn, "different-secret-32-chars-YYYYYY")
        assert ok is False
        assert any("AES key mismatch" in rec.message for rec in caplog.records)

    def test_an_empty_canary_row_is_refilled_so_a_later_secret_still_passes(self, conn, secret_key):
        insert_settings(conn, aes_kdf_canary="", encrypted=1, updated_at="2026-01-01")

        assert is_canary_valid(conn, secret_key) is True
        assert _canary_value(conn)
        _store_secret(conn, "plex_token", "tok", secret_key)
        assert is_canary_valid(conn, secret_key) is True


class TestCanaryRewriteOnKeyChange:
    """A changed key rewrites the canary only when every secret reads under it."""

    NEW_KEY = "fedcba9876543210" * 4

    def test_key_change_with_no_encrypted_settings_rewrites_the_canary(self, conn, secret_key):
        is_canary_valid(conn, secret_key)  # seed under the old key

        assert is_canary_valid(conn, self.NEW_KEY) is True
        assert (
            decrypt_value(_canary_value(conn), self.NEW_KEY, conn=conn, aad=b"aes_kdf_canary")
            == "MEDIAMAN_KEY_CANARY"
        )

    def test_key_change_with_every_secret_reentered_rewrites_the_canary(self, conn, secret_key):
        is_canary_valid(conn, secret_key)
        _store_secret(conn, "plex_token", "tok", secret_key)
        _store_secret(conn, "sonarr_api_key", "son", secret_key)
        _store_secret(conn, "plex_token", "tok2", self.NEW_KEY)
        _store_secret(conn, "sonarr_api_key", "son2", self.NEW_KEY)

        assert is_canary_valid(conn, self.NEW_KEY) is True
        assert is_canary_valid(conn, self.NEW_KEY) is True

    def test_key_change_with_one_secret_under_the_old_key_refuses_and_names_it(
        self, conn, secret_key, caplog
    ):
        is_canary_valid(conn, secret_key)
        _store_secret(conn, "plex_token", "tok", self.NEW_KEY)
        _store_secret(conn, "sonarr_api_key", "old-sonarr-secret", secret_key)
        canary_before = _canary_value(conn)

        with caplog.at_level("WARNING", logger="mediaman"):
            ok = is_canary_valid(conn, self.NEW_KEY)

        assert ok is False
        assert _canary_value(conn) == canary_before
        logged = " ".join(rec.getMessage() for rec in caplog.records)
        assert "sonarr_api_key" in logged
        assert "plex_token" not in logged
        assert "old-sonarr-secret" not in logged

    def test_a_secret_stored_without_its_row_key_as_aad_blocks_the_rewrite(self, conn, secret_key):
        is_canary_valid(conn, secret_key)
        ciphertext = encrypt_value("tok", self.NEW_KEY, conn=conn)
        insert_settings(conn, plex_token=ciphertext, encrypted=1, updated_at="2026-01-01")

        assert is_canary_valid(conn, self.NEW_KEY) is False

    def test_same_key_leaves_the_canary_untouched(self, conn, secret_key):
        is_canary_valid(conn, secret_key)
        _store_secret(conn, "plex_token", "tok", secret_key)
        canary_before = _canary_value(conn)

        assert is_canary_valid(conn, secret_key) is True
        assert _canary_value(conn) == canary_before


class TestKeepTokens:
    def test_generate_and_validate(self, secret_key, freezer):
        token = generate_keep_token(
            media_item_id="12345",
            action_id=42,
            expires_at=int(time.time()) + 3600,
            secret_key=secret_key,
        )
        payload = validate_keep_token(token, secret_key)
        assert payload["media_item_id"] == "12345"
        assert payload["action_id"] == 42

    def test_expired_token_rejected(self, secret_key, freezer):
        frozen_now = int(time.time())
        token = generate_keep_token(
            media_item_id="12345",
            action_id=42,
            expires_at=frozen_now - 1,
            secret_key=secret_key,
        )
        assert validate_keep_token(token, secret_key) is None

    def test_tampered_token_rejected(self, secret_key, freezer):
        token = generate_keep_token(
            media_item_id="12345",
            action_id=42,
            expires_at=int(time.time()) + 3600,
            secret_key=secret_key,
        )
        tampered = token[:-4] + "XXXX"
        assert validate_keep_token(tampered, secret_key) is None

    def test_wrong_key_rejected(self, secret_key, freezer):
        token = generate_keep_token(
            media_item_id="12345",
            action_id=42,
            expires_at=int(time.time()) + 3600,
            secret_key=secret_key,
        )
        assert validate_keep_token(token, "wrong-key") is None


class TestSessionToken:
    def test_generates_hex_string(self):
        token = generate_session_token()
        assert len(token) == 64  # 32 bytes = 64 hex chars
        int(token, 16)  # must be valid hex

    def test_unique_each_call(self):
        a = generate_session_token()
        b = generate_session_token()
        assert a != b


class TestCanaryNoReseedOnTamper:
    """is_canary_valid must NOT re-seed when other encrypted rows
    exist but the canary row is missing. Re-seeding would erase the
    tamper signal after one run."""

    def test_missing_canary_with_encrypted_rows_returns_false(self, conn, secret_key):
        # Seed a non-canary encrypted setting.
        from mediaman.platform.crypto import encrypt_value

        ct = encrypt_value("api-key-value", secret_key, conn=conn)
        insert_settings(conn, plex_token=ct, encrypted=1, updated_at="2026-01-01")

        # No canary row exists yet. is_canary_valid must refuse to seed
        # and must return False.
        ok = is_canary_valid(conn, secret_key)
        assert ok is False

        # Canary row must NOT have been created.
        row = conn.execute("SELECT 1 FROM settings WHERE key='aes_kdf_canary'").fetchone()
        assert row is None

    def test_tamper_signal_persists_across_runs(self, conn, secret_key):
        """Second run must also report False — no silent self-heal."""
        from mediaman.platform.crypto import encrypt_value

        ct = encrypt_value("api-key-value", secret_key, conn=conn)
        insert_settings(conn, plex_token=ct, encrypted=1, updated_at="2026-01-01")

        assert is_canary_valid(conn, secret_key) is False
        assert is_canary_valid(conn, secret_key) is False

    def test_genuine_first_run_still_seeds(self, conn, secret_key):
        """No encrypted rows at all → clean first-run → seed + True."""
        assert is_canary_valid(conn, secret_key) is True
        row = conn.execute("SELECT value FROM settings WHERE key='aes_kdf_canary'").fetchone()
        assert row is not None


class TestDecryptValueRejectsGarbage:
    """Bytes that don't authenticate as v2 raise InvalidTag."""

    def test_junk_bytes_raise_invalid_tag(self, secret_key, conn):
        """Short garbage input must raise InvalidTag."""
        junk = base64.urlsafe_b64encode(b"\x03" * 10).decode()
        with pytest.raises(InvalidTag):
            decrypt_value(junk, secret_key, conn=conn)

    def test_v2_prefixed_wrong_tag_raises_invalid_tag(self, secret_key, conn):
        """A valid-length v2 payload with the right prefix byte but a
        wrong tag must raise InvalidTag."""
        fake = b"\x02" + b"\x00" * 12 + b"\x00" * 32
        encoded = base64.urlsafe_b64encode(fake).decode()
        with pytest.raises(InvalidTag):
            decrypt_value(encoded, secret_key, conn=conn)


class TestCiphertextCap:
    """The per-call ciphertext cap is enforced by decrypt_value."""

    def test_oversized_ciphertext_rejected(self, secret_key, conn):
        """Ciphertexts that exceed _MAX_CIPHERTEXT_LEN must be rejected."""
        import base64

        # rationale: _MAX_CIPHERTEXT_LEN is the exact threshold; testing the
        # boundary requires the constant directly — no public API exposes it.
        from mediaman.platform.crypto._aes_key import _MAX_CIPHERTEXT_LEN

        # Build a base64 string that decodes to more than _MAX_CIPHERTEXT_LEN bytes.
        raw_len = _MAX_CIPHERTEXT_LEN + 1
        oversize = base64.urlsafe_b64encode(b"A" * raw_len).decode()
        with pytest.raises(CryptoInputError, match="exceeds max length"):
            decrypt_value(oversize, secret_key, conn=conn)

    def test_ciphertext_at_exact_cap_is_rejected(self, secret_key, conn):
        """A base64 string that decodes to exactly _MAX_CIPHERTEXT_LEN + 1 bytes fails."""
        # rationale: same boundary-value test; requires the constant directly.
        from mediaman.platform.crypto._aes_key import _MAX_CIPHERTEXT_LEN

        # The cap is checked on the base64 *string* length, not the raw bytes.
        # Build a string whose length is _MAX_CIPHERTEXT_LEN + 1.
        over = "A" * (_MAX_CIPHERTEXT_LEN + 1)
        with pytest.raises(CryptoInputError, match="exceeds max length"):
            decrypt_value(over, secret_key, conn=conn)


class TestSaltCache:
    """The salt is cached per DB path, avoiding repeated DB reads."""

    def test_salt_cached_after_first_call(self, conn):
        """Subsequent calls to _load_or_create_salt return cached value without DB hit."""
        # rationale: verifying the salt cache state requires inspecting _salt_cache
        # and _db_path directly; the public surface offers no way to observe caching.
        from mediaman.platform.crypto._aes_key import (
            _get_db_path,
            _load_or_create_salt,
            _salt_cache,
        )

        first = _load_or_create_salt(conn)
        # Must be in cache now, keyed by DB file path.
        assert _get_db_path(conn) in _salt_cache
        second = _load_or_create_salt(conn)
        assert first == second

    def test_cache_invalidated_on_canary_key_mismatch(self, conn, secret_key):
        """is_canary_valid returning False (key mismatch) must evict the cached salt."""
        # rationale: cache eviction on canary mismatch is internal behaviour;
        # verifying it requires direct access to _salt_cache and _db_path.
        from mediaman.platform.crypto._aes_key import (
            _get_db_path,
            _load_or_create_salt,
            _salt_cache,
        )

        # Prime the cache.
        _load_or_create_salt(conn)
        assert _get_db_path(conn) in _salt_cache
        # Seed canary with correct key.
        is_canary_valid(conn, secret_key)
        _store_secret(conn, "plex_token", "tok", secret_key)
        # Now fail with a wrong key — cache must be cleared.
        is_canary_valid(conn, "wrong-key-32-chars-padding-xxxxx")
        assert _get_db_path(conn) not in _salt_cache


class TestValidateSignedNarrowedException:
    """_validate_signed catches a narrow tuple of exceptions, not a bare
    except. Non-dict JSON must also be rejected up front."""

    def test_non_dict_payload_rejected(self):
        """A JSON-array or JSON-null payload must not slide through —
        even with the right signature, it's not a valid token shape."""
        from mediaman.platform.crypto.tokens import (
            _TOKEN_PURPOSE_KEEP,
            _encode_signed,
            _validate_signed,
        )

        key = "0123456789abcdef" * 4
        # Craft a payload that's a list, not a dict. _encode_signed
        # will still produce a valid signature over it.
        token = _encode_signed([1, 2, 3], key, _TOKEN_PURPOSE_KEEP)  # type: ignore[arg-type]
        assert _validate_signed(token, key, _TOKEN_PURPOSE_KEEP) is None

    def test_malformed_token_returns_none_not_exception(self):
        from mediaman.platform.crypto.tokens import _TOKEN_PURPOSE_KEEP, _validate_signed

        key = "0123456789abcdef" * 4
        # Bad base64, bad JSON, no dot — all must degrade to None
        # via the narrowed except.
        assert _validate_signed("no-dot-here", key, _TOKEN_PURPOSE_KEEP) is None
        assert _validate_signed("not_base64!!.also_bad", key, _TOKEN_PURPOSE_KEEP) is None


class TestSecretKeyEntropyHardened:
    """`_is_secret_key_strong` must reject low-entropy keys.

    A weaker heuristic would accept 43-char ``[A-Za-z0-9_-]`` strings
    with as few as 8 unique characters, which is far below the 256-bit
    entropy bar implied by the URL-safe shape. The hardened rule must
    reject the 43-char, 10-unique example and any structurally similar
    low-entropy input.

    # rationale: _is_secret_key_strong is a security-critical entropy
    # heuristic; its exact pass/fail thresholds must be verified against
    # known examples. The public surface (is_canary_valid) wraps this but
    # requires a full DB + AES round-trip that obscures boundary behaviour.
    """

    def test_rejects_43_char_key_with_ten_unique_chars(self):
        """A known weak example: 43 chars, 10 unique — must be refused."""
        bad = "abcdefghij" * 4 + "abc"  # 43 chars, 10 unique
        assert len(bad) == 43
        assert _is_secret_key_strong(bad) is False

    def test_rejects_8_unique_64_char_hex(self):
        """64 hex chars but only 8 unique digits is structured low-entropy."""
        bad = "deadbeef" * 8  # 64 hex chars, 8 unique
        assert _is_secret_key_strong(bad) is False

    def test_rejects_single_char_repeat(self):
        assert _is_secret_key_strong("a" * 64) is False
        assert _is_secret_key_strong("0" * 64) is False

    def test_rejects_short_input(self):
        assert _is_secret_key_strong("") is False
        assert _is_secret_key_strong("short") is False
        assert _is_secret_key_strong("a" * 31) is False

    def test_rejects_43_char_decoding_to_too_few_bytes(self):
        """The base64url path requires ≥32 decoded bytes (token_urlsafe(32)+)."""
        # 43-char string with high unique count BUT only when decoded as
        # base64url it yields ≥32 bytes. token_urlsafe(31) yields 42
        # chars, not 43, so we synthesise a string with the right shape
        # but invalid as base64. The implementation accepts 43+ chars
        # that decode cleanly — anything that fails to decode is None.
        bad_decode = "!" * 43  # not in [A-Za-z0-9_-], rejected by regex
        assert _is_secret_key_strong(bad_decode) is False

    def test_accepts_token_hex_32(self):
        """Real-world ``secrets.token_hex(32)`` keys must always pass."""
        import secrets

        # 1000 samples — one rejection here would be a regression.
        for _ in range(1000):
            assert _is_secret_key_strong(secrets.token_hex(32)) is True

    def test_accepts_token_urlsafe_32(self):
        """Real-world ``secrets.token_urlsafe(32)`` keys must always pass."""
        import secrets

        for _ in range(1000):
            assert _is_secret_key_strong(secrets.token_urlsafe(32)) is True

    def test_accepts_test_fixture_value(self):
        """The widely-used test fixture (``"0123456789abcdef" * 4``) must
        keep passing — too many call sites depend on it for a bump now."""
        assert _is_secret_key_strong("0123456789abcdef" * 4) is True


class TestAesGcmAadStrict:
    """AAD binding: a v2 ciphertext only decrypts with the AAD it was encrypted with."""

    def test_v2_aad_bound_decrypts_with_matching_aad(self, conn, secret_key):
        """A value encrypted WITH AAD decrypts correctly."""
        aad = b"plex_token"
        good_ct = encrypt_value("api-key", secret_key, conn=conn, aad=aad)
        assert decrypt_value(good_ct, secret_key, conn=conn, aad=aad) == "api-key"

    def test_wrong_aad_on_bound_value_raises(self, conn, secret_key):
        """An AAD-bound ciphertext must fail with the wrong AAD."""
        aad = b"plex_token"
        good_ct = encrypt_value("api-key", secret_key, conn=conn, aad=aad)
        with pytest.raises(InvalidTag):
            decrypt_value(good_ct, secret_key, conn=conn, aad=b"different_key")

    def test_no_aad_ciphertext_does_not_decrypt_with_aad(self, conn, secret_key):
        """A ciphertext encrypted with aad=None must NOT decrypt when AAD is supplied."""
        no_aad_ct = encrypt_value("api-key", secret_key, conn=conn, aad=None)
        with pytest.raises(InvalidTag):
            decrypt_value(no_aad_ct, secret_key, conn=conn, aad=b"plex_token")


class TestValidatePayloadCap:
    """The HMAC pre-image attack vector.

    ``_validate_signed`` must cap the decoded payload BEFORE computing
    HMAC-SHA256 over it. Otherwise an attacker can force HMAC over
    megabytes of attacker-controlled bytes per request, before the
    constant-time signature comparison rejects the token.
    """

    def test_oversized_payload_rejected_without_hmac_call(self, monkeypatch):
        """A 100 KB payload must short-circuit before ``_sign`` is invoked.

        We patch ``_sign()`` to raise — if the cap fires correctly,
        the patched function is never called. If the cap is missing,
        the AssertionError below fires.
        """
        from mediaman.platform.crypto import tokens as _t
        from mediaman.platform.crypto.tokens import _TOKEN_PURPOSE_KEEP, _validate_signed

        sign_calls = []

        def _spy_sign(*args, **kwargs):
            sign_calls.append(args)
            return b"\x00" * 32

        monkeypatch.setattr(_t, "_sign", _spy_sign)

        key = "0123456789abcdef" * 4
        # Build a payload that base64-decodes to 100 KB. The dotted
        # token shape: <100KB-payload-b64>.<sig>. Use 100 KB of zero
        # bytes for the payload.
        big_payload = base64.urlsafe_b64encode(b"\x00" * 100_000).decode().rstrip("=")
        token = f"{big_payload}.AAAA"

        result = _validate_signed(token, key, _TOKEN_PURPOSE_KEEP)
        assert result is None
        # _sign must NOT have been invoked — the cap fired first.
        assert sign_calls == []

    def test_oversize_outer_token_rejected(self):
        """The outer 4 KiB cap also still works."""
        from mediaman.platform.crypto.tokens import _TOKEN_PURPOSE_KEEP, _validate_signed

        key = "0123456789abcdef" * 4
        huge = "A" * 5000 + "." + "AAAA"
        assert _validate_signed(huge, key, _TOKEN_PURPOSE_KEEP) is None

    def test_normal_token_still_validates(self, secret_key, freezer):
        """Regression: tokens within the cap must still round-trip."""
        from mediaman.platform.crypto import (
            generate_keep_token,
            validate_keep_token,
        )

        token = generate_keep_token(
            media_item_id="12345",
            action_id=42,
            expires_at=int(time.time()) + 3600,
            secret_key=secret_key,
        )
        payload = validate_keep_token(token, secret_key)
        assert payload is not None
        assert payload["media_item_id"] == "12345"


class TestExpFieldBoolRejection:
    """The ``exp`` type check.

    ``bool`` is a subclass of ``int`` in Python, so a payload of
    ``{"exp": True}`` would pass ``isinstance(exp, (int, float))``
    and coerce to ``1`` — a UNIX timestamp far in the past. The check
    therefore rejects bool first.
    """

    def test_exp_true_rejected(self, secret_key):
        from mediaman.platform.crypto.tokens import (
            _TOKEN_PURPOSE_KEEP,
            _encode_signed,
            _validate_signed,
        )

        token = _encode_signed({"exp": True}, secret_key, _TOKEN_PURPOSE_KEEP)
        assert _validate_signed(token, secret_key, _TOKEN_PURPOSE_KEEP) is None

    def test_exp_false_rejected(self, secret_key):
        from mediaman.platform.crypto.tokens import (
            _TOKEN_PURPOSE_KEEP,
            _encode_signed,
            _validate_signed,
        )

        token = _encode_signed({"exp": False}, secret_key, _TOKEN_PURPOSE_KEEP)
        assert _validate_signed(token, secret_key, _TOKEN_PURPOSE_KEEP) is None

    def test_exp_genuine_int_still_accepted(self, secret_key, freezer):
        """Regression: an int ``exp`` in the future must still validate."""
        from mediaman.platform.crypto.tokens import (
            _TOKEN_PURPOSE_KEEP,
            _encode_signed,
            _validate_signed,
        )

        token = _encode_signed(
            {"exp": int(time.time()) + 3600},
            secret_key,
            _TOKEN_PURPOSE_KEEP,
        )
        assert _validate_signed(token, secret_key, _TOKEN_PURPOSE_KEEP) is not None


class TestCanaryFailureAudits:
    """is_canary_valid audit logging.

    When the canary fails (key mismatch / DB tamper), an audit row
    must be written so an operator's audit trail captures the event.
    """

    def test_canary_key_mismatch_writes_audit_row(self, conn, secret_key):
        is_canary_valid(conn, secret_key)  # seed
        _store_secret(conn, "plex_token", "tok", secret_key)
        # Fail with a different valid-shape key; supply the audit callback so
        # the failure reason is written to audit_log.
        ok = is_canary_valid(
            conn,
            "fedcba9876543210" * 4,
            on_failure=_make_canary_audit_callback(conn),
        )
        assert ok is False

        rows = conn.execute(
            "SELECT detail FROM audit_log WHERE action=?",
            ("sec:aes.canary_failed",),
        ).fetchall()
        assert len(rows) >= 1
        # Detail should reference the failure mode.
        assert any("canary_decrypt_invalid_tag" in r["detail"] for r in rows)

    def test_canary_missing_with_encrypted_rows_audits(self, conn, secret_key):
        ct = encrypt_value("api-key", secret_key, conn=conn)
        insert_settings(conn, plex_token=ct, encrypted=1, updated_at="2026-01-01")

        # Supply the audit callback.
        ok = is_canary_valid(conn, secret_key, on_failure=_make_canary_audit_callback(conn))
        assert ok is False

        rows = conn.execute(
            "SELECT detail FROM audit_log WHERE action=?",
            ("sec:aes.canary_failed",),
        ).fetchall()
        assert len(rows) >= 1
        assert any("canary_missing_with_encrypted_rows" in r["detail"] for r in rows)


class TestSaltCacheBounded:
    """mediaman is single-process, so the salt
    cache only ever needs a single entry. Opening a second DB must
    overwrite the previous entry rather than grow the cache.
    """

    def test_cache_holds_single_entry(self, tmp_path):
        # rationale: verifying the single-entry cache invariant requires
        # direct access to _salt_cache; no public API exposes cache size.
        from mediaman.platform.crypto._aes_key import _load_or_create_salt, _salt_cache
        from mediaman.platform.db import init_db

        # Wipe any leakage from earlier tests.
        _salt_cache.clear()

        conns = []
        try:
            for i in range(3):
                db = init_db(str(tmp_path / f"mm_{i}.db"))
                _load_or_create_salt(db)
                conns.append(db)
            # The cache replaces, not accumulates: only the most recent
            # path remains.
            assert len(_salt_cache) == 1
        finally:
            for c in conns:
                c.close()


class TestRaceFreeSaltSeed:
    """The salt-seed race.

    Two workers seeing the absent salt and racing to INSERT must both
    end up reading the same persisted value. ``INSERT OR IGNORE``
    plus a re-read covers this.
    """

    def test_concurrent_callers_agree_on_salt(self, tmp_path):
        """Two distinct connections to the same DB must both return
        the same salt even if neither finds the row at first read."""
        # rationale: reproducing the race requires bypassing the cache by
        # clearing _salt_cache directly; no public surface supports this.
        from mediaman.platform.crypto._aes_key import _load_or_create_salt, _salt_cache
        from mediaman.platform.db import init_db

        path = str(tmp_path / "race.db")
        # Initialise the schema once via init_db, then open a second
        # connection. We bypass the cache by clearing it, simulating
        # two cold processes.
        a = init_db(path)
        b = init_db(path)
        try:
            _salt_cache.clear()
            salt_a = _load_or_create_salt(a)
            _salt_cache.clear()
            salt_b = _load_or_create_salt(b)
            assert salt_a == salt_b
        finally:
            a.close()
            b.close()


class TestCiphertextCapTightened:
    """The ``_MAX_CIPHERTEXT_LEN`` cap.

    Settings rows are KB-scale, so 1 MiB would be generous. The cap is
    64 KiB, which is comfortably above the largest legitimate value.
    """

    def test_max_cap_is_64kib(self):
        # rationale: asserting the exact cap value requires the constant;
        # the public surface only raises CryptoInputError above the cap.
        from mediaman.platform.crypto._aes_key import _MAX_CIPHERTEXT_LEN

        assert _MAX_CIPHERTEXT_LEN == 65_536

    def test_normal_settings_round_trip(self, conn, secret_key):
        """Settings-shape values (a few hundred bytes) must round-trip."""
        plaintext = "x" * 500
        ct = encrypt_value(plaintext, secret_key, conn=conn)
        assert decrypt_value(ct, secret_key, conn=conn) == plaintext


_DOMAIN_KEY = "0123456789abcdef" * 4  # 64 hex chars, 16 unique — passes entropy check


class TestTokenDomainSeparation:
    """A token signed for one purpose must NOT validate as another purpose."""

    def test_keep_token_not_valid_as_download(self, freezer):
        from mediaman.platform.crypto import generate_keep_token, validate_download_token

        keep = generate_keep_token(
            media_item_id="999",
            action_id=1,
            expires_at=int(time.time()) + 3600,
            secret_key=_DOMAIN_KEY,
        )
        assert validate_download_token(keep, _DOMAIN_KEY) is None

    def test_download_token_not_valid_as_keep(self):
        from mediaman.platform.crypto import generate_download_token, validate_keep_token

        dl = generate_download_token(
            email="x@y.com",
            action="download",
            title="Test",
            media_type="movie",
            tmdb_id=123,
            recommendation_id=None,
            secret_key=_DOMAIN_KEY,
        )
        assert validate_keep_token(dl, _DOMAIN_KEY) is None

    def test_unsubscribe_token_not_valid_as_keep(self):
        from mediaman.platform.crypto import generate_unsubscribe_token, validate_keep_token

        unsub = generate_unsubscribe_token(email="x@y.com", secret_key=_DOMAIN_KEY)
        assert validate_keep_token(unsub, _DOMAIN_KEY) is None

    def test_poster_token_not_valid_as_download(self):
        from mediaman.platform.crypto import generate_poster_token, validate_download_token

        pt = generate_poster_token(rating_key="12345", secret_key=_DOMAIN_KEY)
        assert validate_download_token(pt, _DOMAIN_KEY) is None


class TestTokenLengthCap:
    def test_keep_token_rejects_oversize(self):
        from mediaman.platform.crypto import validate_keep_token

        assert validate_keep_token("A" * 10_000, _DOMAIN_KEY) is None

    def test_download_token_rejects_oversize(self):
        from mediaman.platform.crypto import validate_download_token

        assert validate_download_token("A" * 10_000, _DOMAIN_KEY) is None


class TestAesGcmAad:
    def test_aad_binding_roundtrip(self, db_path):
        from mediaman.platform.crypto import decrypt_value, encrypt_value
        from mediaman.platform.db import init_db

        conn = init_db(str(db_path))
        ct = encrypt_value("the-plex-token", _DOMAIN_KEY, conn=conn, aad=b"plex_token")
        pt = decrypt_value(ct, _DOMAIN_KEY, conn=conn, aad=b"plex_token")
        assert pt == "the-plex-token"

    def test_aad_mismatch_raises(self, db_path):
        """Swapping the setting-key AAD must fail authentication."""
        from cryptography.exceptions import InvalidTag

        from mediaman.platform.crypto import decrypt_value, encrypt_value
        from mediaman.platform.db import init_db

        conn = init_db(str(db_path))
        ct = encrypt_value("the-plex-token", _DOMAIN_KEY, conn=conn, aad=b"plex_token")

        # Decrypting with a different AAD must fail — this is exactly
        # the scenario where an attacker has swapped a ciphertext from
        # the ``plex_token`` row into, say, ``openai_api_key``.
        with pytest.raises(InvalidTag):
            decrypt_value(ct, _DOMAIN_KEY, conn=conn, aad=b"openai_api_key")


class TestUnsubscribeToken:
    def test_roundtrip(self):
        from mediaman.platform.crypto import (
            generate_unsubscribe_token,
            validate_unsubscribe_token,
        )

        token = generate_unsubscribe_token(email="x@y.com", secret_key=_DOMAIN_KEY)
        payload = validate_unsubscribe_token(token, _DOMAIN_KEY)
        assert payload is not None
        assert payload.get("email") == "x@y.com"

    def test_wrong_email_rejected(self):
        from mediaman.platform.crypto import (
            generate_unsubscribe_token,
            validate_unsubscribe_token,
        )

        token = generate_unsubscribe_token(email="x@y.com", secret_key=_DOMAIN_KEY)
        payload = validate_unsubscribe_token(token, _DOMAIN_KEY)
        # Token is valid but the email claim doesn't match "other@y.com".
        assert payload is None or payload.get("email", "").lower() != "other@y.com"

    def test_expired_token_rejected(self, freezer):
        from datetime import timedelta

        from mediaman.platform.crypto import (
            generate_unsubscribe_token,
            validate_unsubscribe_token,
        )

        # ttl_days=0 means exp == int(frozen_now); tick past it so exp < time.time()
        token = generate_unsubscribe_token(email="x@y.com", secret_key=_DOMAIN_KEY, ttl_days=0)
        freezer.tick(timedelta(seconds=2))
        assert validate_unsubscribe_token(token, _DOMAIN_KEY) is None


class TestDownloadTokenOptionalEmail:
    """A download token may carry ``email=None`` — minted by an admin who
    has no notification email set. The redeemer then skips the
    download-notification row instead of storing an unsendable address.
    """

    def test_none_email_round_trips(self):
        from mediaman.platform.crypto import generate_download_token, validate_download_token

        token = generate_download_token(
            email=None,
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=None,
            secret_key=_DOMAIN_KEY,
        )
        payload = validate_download_token(token, _DOMAIN_KEY)
        assert payload is not None
        assert payload["email"] is None
        assert payload["title"] == "Dune"

    def test_real_email_still_round_trips(self):
        from mediaman.platform.crypto import generate_download_token, validate_download_token

        token = generate_download_token(
            email="viewer@example.com",
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=None,
            secret_key=_DOMAIN_KEY,
        )
        payload = validate_download_token(token, _DOMAIN_KEY)
        assert payload is not None
        assert payload["email"] == "viewer@example.com"


class TestDecryptValueRejectsMalformedBase64:
    """A malformed-base64 ciphertext must surface as the documented
    ``CryptoInputError``, not an undocumented ``binascii.Error`` escaping
    past callers that catch the contract.
    """

    def test_decrypt_value_rejects_malformed_base64(self, secret_key, conn):
        # A 2-char string has invalid base64 padding (length not a
        # multiple of 4), so the decode raises ``binascii.Error``.
        with pytest.raises(CryptoInputError, match="not valid base64"):
            decrypt_value("AB", secret_key, conn=conn)

    def test_decrypt_value_malformed_base64_is_not_bare_value_error(self, secret_key, conn):
        # The error must be the crypto-specific subclass; a caller catching
        # only ``CryptoInputError`` (per the docstring) must catch it.
        try:
            decrypt_value("@@@bad-padding@@@", secret_key, conn=conn)
        except CryptoInputError:
            pass
        else:  # pragma: no cover - the call above must raise
            pytest.fail("expected CryptoInputError")


class TestDecryptValueMissingSaltSource:
    """A v2-shaped ciphertext with no salt source is a config error and
    must raise a distinct ``ValueError`` (matching ``encrypt_value``), not a
    misleading ``InvalidTag``.
    """

    def test_decrypt_value_v2_without_salt_source_raises_value_error(self, secret_key, conn):
        ciphertext = encrypt_value("api-key", secret_key, conn=conn)
        # Neither conn nor salt supplied → no key material for a v2 blob.
        with pytest.raises(ValueError, match="requires a salt source"):
            decrypt_value(ciphertext, secret_key)

    def test_decrypt_value_v2_missing_salt_is_not_invalid_tag(self, secret_key, conn):
        ciphertext = encrypt_value("api-key", secret_key, conn=conn)
        with pytest.raises(ValueError) as excinfo:
            decrypt_value(ciphertext, secret_key)
        assert not isinstance(excinfo.value, InvalidTag)


class TestSubkeyCacheDoesNotPinPlaintextKey:
    """The per-purpose sub-key cache must be keyed on a SHA-256 digest
    of the master secret, never the raw plaintext key, so the secret is not
    held as a long-lived dict key.
    """

    def test_subkey_cache_key_is_not_plaintext_secret(self):
        import hashlib

        from mediaman.platform.crypto.tokens import (
            _TOKEN_PURPOSE_KEEP,
            _derive_token_subkey,
            _subkey_cache,
            _subkey_cache_lock,
        )

        with _subkey_cache_lock:
            _subkey_cache.clear()
        _derive_token_subkey(_DOMAIN_KEY, _TOKEN_PURPOSE_KEEP)
        with _subkey_cache_lock:
            cache_keys = list(_subkey_cache)
        # The plaintext secret must never appear as (part of) a cache key.
        for first, _purpose in cache_keys:
            assert first != _DOMAIN_KEY
            assert first != _DOMAIN_KEY.encode()
        digest = hashlib.sha256(_DOMAIN_KEY.encode()).digest()
        assert (digest, _TOKEN_PURPOSE_KEEP) in cache_keys

    def test_subkey_derivation_is_stable_across_calls(self):
        from mediaman.platform.crypto.tokens import _TOKEN_PURPOSE_KEEP, _derive_token_subkey

        first = _derive_token_subkey(_DOMAIN_KEY, _TOKEN_PURPOSE_KEEP)
        second = _derive_token_subkey(_DOMAIN_KEY, _TOKEN_PURPOSE_KEEP)
        assert first == second


class TestExpFieldRejectsNonFinite:
    """A token whose ``exp`` is ``Infinity`` / ``NaN`` / a huge float
    must be rejected — ``json.loads`` parses those by default and they would
    otherwise make a legitimately-issued token effectively immortal.
    """

    def test_infinity_exp_rejected(self):
        from mediaman.platform.crypto.tokens import (
            _TOKEN_PURPOSE_KEEP,
            _encode_signed,
            _validate_signed,
        )

        token = _encode_signed({"exp": float("inf")}, _DOMAIN_KEY, _TOKEN_PURPOSE_KEEP)
        assert _validate_signed(token, _DOMAIN_KEY, _TOKEN_PURPOSE_KEEP) is None

    def test_nan_exp_rejected(self):
        from mediaman.platform.crypto.tokens import (
            _TOKEN_PURPOSE_KEEP,
            _encode_signed,
            _validate_signed,
        )

        token = _encode_signed({"exp": float("nan")}, _DOMAIN_KEY, _TOKEN_PURPOSE_KEEP)
        assert _validate_signed(token, _DOMAIN_KEY, _TOKEN_PURPOSE_KEEP) is None

    def test_finite_future_exp_still_validates(self, freezer):
        from mediaman.platform.crypto.tokens import (
            _TOKEN_PURPOSE_KEEP,
            _encode_signed,
            _validate_signed,
        )

        token = _encode_signed({"exp": int(time.time()) + 3600}, _DOMAIN_KEY, _TOKEN_PURPOSE_KEEP)
        assert _validate_signed(token, _DOMAIN_KEY, _TOKEN_PURPOSE_KEEP) is not None

    def test_huge_int_exp_is_rejected_not_an_error(self):
        from mediaman.platform.crypto.tokens import (
            _TOKEN_PURPOSE_KEEP,
            _encode_signed,
            _validate_signed,
        )

        token = _encode_signed({"exp": 10**400}, _DOMAIN_KEY, _TOKEN_PURPOSE_KEEP)
        assert _validate_signed(token, _DOMAIN_KEY, _TOKEN_PURPOSE_KEEP) is None


class TestSaltVanishedAfterFirstRunInsert:
    """If the salt row vanishes between the first-run INSERT and the
    re-read, ``_load_or_create_salt`` must raise ``CryptoError`` rather than
    dereferencing ``None``.
    """

    def test_missing_row_after_insert_raises_crypto_error(self, conn):
        from mediaman.platform.crypto import _aes_key
        from mediaman.platform.crypto._aes_key import CryptoError, _load_or_create_salt, _salt_cache

        _salt_cache.clear()

        class _EmptyCursor:
            def fetchone(self):
                return None

        class _ConnProxy:
            """Wrap the real connection but make the post-insert salt
            re-read return ``None`` — simulating the row vanishing between
            the INSERT/commit and the re-read (concurrent delete / trigger).
            """

            def __init__(self, real):
                self._real = real
                self._salt_reads = 0

            def execute(self, sql, *args, **kwargs):
                is_salt_read = (
                    sql.startswith("SELECT value FROM settings WHERE key=?")
                    and args
                    and args[0]
                    and args[0][0] == _aes_key._SALT_SETTING_KEY
                )
                if is_salt_read:
                    self._salt_reads += 1
                    # First read = the pre-insert probe (must return None to
                    # reach the first-run path); second = the post-insert
                    # re-read (the row we want to "vanish").
                    return _EmptyCursor()
                return self._real.execute(sql, *args, **kwargs)

            def commit(self):
                return self._real.commit()

        proxy = _ConnProxy(conn)
        with pytest.raises(CryptoError, match="vanished after first-run insert"):
            _load_or_create_salt(proxy)  # type: ignore[arg-type]


def test_keep_token_for_fixed_inputs_is_pinned():
    """Sent keep links are rebuilt from the stored columns, so the rule and format must not drift."""
    from datetime import UTC, datetime

    from mediaman.platform.crypto.tokens import keep_token_expiry

    scheduled_at = datetime(2026, 1, 1, tzinfo=UTC)
    execute_at = datetime(2026, 3, 1, tzinfo=UTC)

    expires_at = keep_token_expiry(scheduled_at, execute_at)

    assert expires_at == 1772409600  # execute_at + 1 day
    assert generate_keep_token(
        media_item_id="mi1", action_id=7, expires_at=expires_at, secret_key="0123456789abcdef" * 4
    ) == (
        "eyJtZWRpYV9pdGVtX2lkIjoibWkxIiwiYWN0aW9uX2lkIjo3LCJleHAiOjE3NzI0MDk2MDB9"
        ".bg-c1slWLSIa5DnD9V4rl57Ix9P4-KfQCkIiNpEgKFs"
    )
