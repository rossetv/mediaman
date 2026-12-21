"""Tests for rotating ``MEDIAMAN_SECRET_KEY``: the previous key, the canary and re-encryption."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.exceptions import InvalidTag

from mediaman.platform.crypto import (
    RotationError,
    decrypt_value,
    device_token_is_of,
    encrypt_value,
    generate_device_token,
    generate_download_token,
    generate_keep_token,
    generate_poll_token,
    generate_poster_token,
    generate_tv_resume_ticket,
    generate_unsubscribe_token,
    generate_watch_next_cursor,
    is_canary_valid,
    reencrypt_settings,
    set_previous_secret_key,
    validate_device_token,
    validate_download_token,
    validate_keep_token,
    validate_poll_token,
    validate_poster_token,
    validate_tmdb_image_token,
    validate_tv_resume_ticket,
    validate_unsubscribe_token,
    validate_watch_next_cursor,
)
from mediaman.platform.crypto import rotation as rotation_mod
from mediaman.platform.crypto import tokens as tokens_mod
from mediaman.platform.crypto.tokens import generate_tmdb_image_token, rebuild_keep_token
from mediaman.platform.db import init_db

OLD_KEY = "0123456789abcdef" * 4
NEW_KEY = "fedcba9876543210" * 4
OTHER_KEY = "a1b2c3d4e5f60789" * 4
CANARY = "aes_kdf_canary"


@pytest.fixture
def conn(tmp_path) -> sqlite3.Connection:
    db = init_db(str(tmp_path / "mediaman.db"))
    yield db
    db.close()


def _store(conn: sqlite3.Connection, key: str, plaintext: str, secret: str) -> None:
    """Write *plaintext* as an encrypted settings row, the way the Settings page does."""
    ciphertext = encrypt_value(plaintext, secret, conn=conn, aad=key.encode())
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 1, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, encrypted=1",
        (key, ciphertext, "2026-01-01"),
    )
    conn.commit()


def _value(conn: sqlite3.Connection, key: str) -> str:
    return conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()["value"]


def _all_values(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM settings ORDER BY key").fetchall()
    return {r["key"]: r["value"] for r in rows}


def _engine_rows(conn: sqlite3.Connection, secret: str) -> None:
    """An indexer, a client with a password and one without, sealed as the engine seals them."""
    conn.execute(
        "INSERT INTO engine_indexers (id, name, base_url, api_key, added_at)"
        " VALUES (7, 'idx', 'http://idx', ?, '2026-01-01')",
        (encrypt_value("indexer-secret", secret, conn=conn, aad=b"engine_indexers:api_key:7"),),
    )
    conn.execute(
        "INSERT INTO engine_download_clients (id, kind, name, url, password)"
        " VALUES (3, 'sabnzbd', 'dl', 'http://dl', ?)",
        (
            encrypt_value(
                "client-secret", secret, conn=conn, aad=b"engine_download_clients:password:3"
            ),
        ),
    )
    conn.execute(
        "INSERT INTO engine_download_clients (id, kind, name, url, password)"
        " VALUES (4, 'sabnzbd', 'open', 'http://open', NULL)"
    )
    conn.commit()


def _engine_secret(conn: sqlite3.Connection, table: str, column: str, row_id: int, secret: str):
    value = conn.execute(f"SELECT {column} FROM {table} WHERE id=?", (row_id,)).fetchone()[0]
    try:
        return decrypt_value(value, secret, conn=conn, aad=f"{table}:{column}:{row_id}".encode())
    except InvalidTag:
        return None


def _reads_under(conn: sqlite3.Connection, key: str, secret: str) -> str | None:
    """The row decrypted under *secret* alone (no previous key in force), or None."""
    try:
        return decrypt_value(_value(conn, key), secret, conn=conn, aad=key.encode())
    except InvalidTag:
        return None


@pytest.fixture
def old_install(conn) -> sqlite3.Connection:
    """A database set up under OLD_KEY: canary and two secrets."""
    assert is_canary_valid(conn, OLD_KEY) is True
    _store(conn, "plex_token", "plex-secret-value", OLD_KEY)
    _store(conn, "sonarr_api_key", "sonarr-secret-value", OLD_KEY)
    return conn


class TestDecryptFallsBackToPreviousKey:
    def test_reads_a_value_under_the_previous_key(self, old_install):
        set_previous_secret_key(OLD_KEY)
        got = decrypt_value(
            _value(old_install, "plex_token"), NEW_KEY, conn=old_install, aad=b"plex_token"
        )
        assert got == "plex-secret-value"

    def test_without_a_previous_key_the_old_value_does_not_read(self, old_install):
        with pytest.raises(InvalidTag):
            decrypt_value(
                _value(old_install, "plex_token"), NEW_KEY, conn=old_install, aad=b"plex_token"
            )

    def test_a_value_under_neither_key_raises_invalid_tag(self, conn):
        _store(conn, "plex_token", "tok", OTHER_KEY)
        set_previous_secret_key(OLD_KEY)
        with pytest.raises(InvalidTag):
            decrypt_value(_value(conn, "plex_token"), NEW_KEY, conn=conn, aad=b"plex_token")

    def test_previous_key_still_honours_the_aad(self, old_install):
        """The fallback does not loosen the row binding: a value moved to another row fails."""
        set_previous_secret_key(OLD_KEY)
        with pytest.raises(InvalidTag):
            decrypt_value(
                _value(old_install, "plex_token"),
                NEW_KEY,
                conn=old_install,
                aad=b"sonarr_api_key",
            )

    def test_encrypt_uses_the_current_key_only(self, conn):
        set_previous_secret_key(OLD_KEY)
        _store(conn, "plex_token", "tok", NEW_KEY)
        set_previous_secret_key(None)
        assert _reads_under(conn, "plex_token", NEW_KEY) == "tok"
        assert _reads_under(conn, "plex_token", OLD_KEY) is None

    def test_clearing_the_previous_key_stops_the_fallback(self, old_install):
        set_previous_secret_key(OLD_KEY)
        set_previous_secret_key(None)
        assert _reads_under(old_install, "plex_token", NEW_KEY) is None


class TestCanaryDuringRotation:
    def test_canary_under_previous_key_passes_with_a_warning(self, old_install, caplog):
        before = _all_values(old_install)
        with caplog.at_level(logging.WARNING, logger="mediaman"):
            ok = is_canary_valid(old_install, NEW_KEY, previous_secret_key=OLD_KEY)
        assert ok is True
        assert "mediaman-rotate-key" in caplog.text
        # Nothing is rewritten at startup: the command does that.
        assert _all_values(old_install) == before
        assert "secret-value" not in caplog.text

    def test_canary_under_previous_key_without_it_configured_fails(self, old_install, caplog):
        failures = []
        with caplog.at_level(logging.WARNING, logger="mediaman"):
            ok = is_canary_valid(old_install, NEW_KEY, on_failure=failures.append)
        assert ok is False
        assert failures == ["canary_decrypt_invalid_tag"]
        assert "MEDIAMAN_SECRET_KEY_PREVIOUS" in caplog.text

    def test_wrong_previous_key_fails_as_before(self, old_install):
        failures = []
        ok = is_canary_valid(
            old_install, NEW_KEY, previous_secret_key=OTHER_KEY, on_failure=failures.append
        )
        assert ok is False
        assert failures == ["canary_decrypt_invalid_tag"]

    def test_reseal_counts_only_the_current_key(self, old_install):
        """A setting readable only under the previous key must not let the canary move on."""
        # The canary fails under both keys, so the reseal path is taken.
        _store(old_install, CANARY, "MEDIAMAN_KEY_CANARY", OTHER_KEY)
        canary_before = _value(old_install, CANARY)
        assert is_canary_valid(old_install, NEW_KEY, previous_secret_key=OLD_KEY) is False
        assert _value(old_install, CANARY) == canary_before

    def test_after_rotation_a_current_canary_passes(self, old_install, caplog):
        reencrypt_settings(old_install, NEW_KEY, OLD_KEY)
        with caplog.at_level(logging.INFO, logger="mediaman"):
            assert is_canary_valid(old_install, NEW_KEY, previous_secret_key=OLD_KEY) is True
        assert "no setting is encrypted under it" in caplog.text
        assert is_canary_valid(old_install, NEW_KEY) is True

    def test_a_current_canary_with_a_row_left_under_previous_names_it(self, conn, caplog):
        is_canary_valid(conn, NEW_KEY)
        _store(conn, "plex_token", "tok", NEW_KEY)
        _store(conn, "omdb_api_key", "omdb-secret-value", OLD_KEY)
        with caplog.at_level(logging.WARNING, logger="mediaman"):
            assert is_canary_valid(conn, NEW_KEY, previous_secret_key=OLD_KEY) is True
        assert "'omdb_api_key'" in caplog.text
        assert "'plex_token'" not in caplog.text
        assert "omdb-secret-value" not in caplog.text


class TestReencryptSettings:
    def test_moves_every_row_and_the_canary_to_the_current_key(self, old_install):
        report = reencrypt_settings(old_install, NEW_KEY, OLD_KEY)

        assert report.reencrypted == (CANARY, "plex_token", "sonarr_api_key")
        assert report.already_current == ()
        assert _reads_under(old_install, "plex_token", NEW_KEY) == "plex-secret-value"
        assert _reads_under(old_install, "sonarr_api_key", NEW_KEY) == "sonarr-secret-value"
        assert _reads_under(old_install, "plex_token", OLD_KEY) is None
        # The canary now passes under the new key alone, with no previous key.
        assert is_canary_valid(old_install, NEW_KEY) is True

    def test_leaves_rows_already_current_untouched(self, old_install):
        _store(old_install, "plex_token", "re-entered", NEW_KEY)
        current_before = _value(old_install, "plex_token")

        report = reencrypt_settings(old_install, NEW_KEY, OLD_KEY)

        assert report.already_current == ("plex_token",)
        assert report.reencrypted == (CANARY, "sonarr_api_key")
        assert _value(old_install, "plex_token") == current_before

    def test_running_it_again_changes_nothing(self, old_install):
        reencrypt_settings(old_install, NEW_KEY, OLD_KEY)
        after_first = _all_values(old_install)

        report = reencrypt_settings(old_install, NEW_KEY, OLD_KEY)

        assert report.reencrypted == ()
        assert report.already_current == (CANARY, "plex_token", "sonarr_api_key")
        assert _all_values(old_install) == after_first

    def test_moves_engine_secrets_to_the_current_key(self, old_install):
        _engine_rows(old_install, OLD_KEY)

        report = reencrypt_settings(old_install, NEW_KEY, OLD_KEY)

        assert "engine_indexers:api_key:7" in report.reencrypted
        assert "engine_download_clients:password:3" in report.reencrypted
        assert not any(":4" in name for name in report.reencrypted)
        assert _engine_secret(old_install, "engine_indexers", "api_key", 7, NEW_KEY) == (
            "indexer-secret"
        )
        assert _engine_secret(old_install, "engine_download_clients", "password", 3, NEW_KEY) == (
            "client-secret"
        )
        assert _engine_secret(old_install, "engine_indexers", "api_key", 7, OLD_KEY) is None
        null_password = old_install.execute(
            "SELECT password FROM engine_download_clients WHERE id=4"
        ).fetchone()[0]
        assert null_password is None

    def test_an_unreadable_engine_secret_blocks_every_row_and_is_named(self, old_install):
        _engine_rows(old_install, OLD_KEY)
        old_install.execute(
            "UPDATE engine_indexers SET api_key=? WHERE id=7",
            (encrypt_value("x", OTHER_KEY, conn=old_install, aad=b"engine_indexers:api_key:7"),),
        )
        old_install.commit()
        before = _all_values(old_install)

        with pytest.raises(RotationError, match="engine_indexers:api_key:7") as excinfo:
            reencrypt_settings(old_install, NEW_KEY, OLD_KEY)

        assert "client-secret" not in str(excinfo.value)
        assert _all_values(old_install) == before
        assert (
            _engine_secret(old_install, "engine_download_clients", "password", 3, OLD_KEY)
            == "client-secret"
        )

    def test_a_failure_after_the_settings_rolls_the_engine_rows_back(
        self, old_install, monkeypatch
    ):
        _engine_rows(old_install, OLD_KEY)
        real_encrypt = rotation_mod.encrypt_value
        calls = []

        def encrypt_then_fail(*args, **kwargs):
            calls.append(1)
            if len(calls) == 4:  # the canary, two settings, then the first engine row
                raise sqlite3.OperationalError("disk I/O error")
            return real_encrypt(*args, **kwargs)

        monkeypatch.setattr(rotation_mod, "encrypt_value", encrypt_then_fail)

        with pytest.raises(sqlite3.OperationalError):
            reencrypt_settings(old_install, NEW_KEY, OLD_KEY)

        assert _reads_under(old_install, "plex_token", OLD_KEY) == "plex-secret-value"
        assert _engine_secret(old_install, "engine_indexers", "api_key", 7, OLD_KEY) == (
            "indexer-secret"
        )

    def test_works_when_the_engine_tables_do_not_exist(self, old_install):
        old_install.execute("PRAGMA foreign_keys=OFF")
        for table in ("engine_indexers", "engine_download_clients"):
            old_install.execute(f"DROP TABLE {table}")
        old_install.commit()

        report = reencrypt_settings(old_install, NEW_KEY, OLD_KEY)

        assert report.reencrypted == (CANARY, "plex_token", "sonarr_api_key")

    def test_engine_rows_already_current_are_left_alone(self, old_install):
        _engine_rows(old_install, NEW_KEY)
        before = old_install.execute("SELECT api_key FROM engine_indexers").fetchone()[0]

        report = reencrypt_settings(old_install, NEW_KEY, OLD_KEY)

        assert "engine_indexers:api_key:7" in report.already_current
        assert old_install.execute("SELECT api_key FROM engine_indexers").fetchone()[0] == before

    def test_plain_rows_are_not_touched(self, old_install):
        old_install.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES "
            "('base_url', 'http://x', 0, '2026-01-01')"
        )
        old_install.commit()
        reencrypt_settings(old_install, NEW_KEY, OLD_KEY)
        assert _value(old_install, "base_url") == "http://x"

    def test_wrong_previous_key_changes_nothing_and_names_the_rows(self, old_install):
        before = _all_values(old_install)

        with pytest.raises(RotationError) as excinfo:
            reencrypt_settings(old_install, NEW_KEY, OTHER_KEY)

        message = str(excinfo.value)
        assert "'plex_token'" in message and "'sonarr_api_key'" in message
        assert "secret-value" not in message
        assert OLD_KEY not in message and NEW_KEY not in message and OTHER_KEY not in message
        assert _all_values(old_install) == before
        assert not old_install.in_transaction

    def test_one_unreadable_row_blocks_every_row(self, old_install):
        _store(old_install, "omdb_api_key", "omdb", OTHER_KEY)
        before = _all_values(old_install)

        with pytest.raises(RotationError, match="'omdb_api_key'"):
            reencrypt_settings(old_install, NEW_KEY, OLD_KEY)

        assert _all_values(old_install) == before

    def test_a_failure_part_way_through_the_writes_rolls_every_row_back(
        self, old_install, monkeypatch
    ):
        before = _all_values(old_install)
        real_encrypt = rotation_mod.encrypt_value
        calls = []

        def encrypt_then_fail(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise sqlite3.OperationalError("disk I/O error")
            return real_encrypt(*args, **kwargs)

        monkeypatch.setattr(rotation_mod, "encrypt_value", encrypt_then_fail)

        with pytest.raises(sqlite3.OperationalError):
            reencrypt_settings(old_install, NEW_KEY, OLD_KEY)

        # The first row's UPDATE ran before the failure; it is rolled back with the rest.
        assert len(calls) == 2
        assert _all_values(old_install) == before
        assert not old_install.in_transaction

    def test_a_ciphertext_that_does_not_read_back_is_never_committed(
        self, old_install, monkeypatch
    ):
        before = _all_values(old_install)
        real_encrypt = rotation_mod.encrypt_value

        def encrypt_wrongly(plaintext, secret_key, **kwargs):
            return real_encrypt(plaintext, OTHER_KEY, **kwargs)

        monkeypatch.setattr(rotation_mod, "encrypt_value", encrypt_wrongly)

        with pytest.raises(RotationError, match="did not decrypt back"):
            reencrypt_settings(old_install, NEW_KEY, OLD_KEY)
        assert _all_values(old_install) == before

    @pytest.mark.parametrize(
        ("current", "previous"),
        [(NEW_KEY, NEW_KEY), (NEW_KEY, ""), ("", OLD_KEY)],
    )
    def test_refuses_missing_or_equal_keys(self, old_install, current, previous):
        before = _all_values(old_install)
        with pytest.raises(RotationError):
            reencrypt_settings(old_install, current, previous)
        assert _all_values(old_install) == before

    def test_waits_for_a_concurrent_writer_and_sees_what_it_wrote(self, old_install):
        """The app saving a setting mid-rotation: the rotation waits for its write lock, then
        finds the new row already under the current key and leaves it as it is."""
        db_file = old_install.execute("PRAGMA database_list").fetchone()[2]
        writer = sqlite3.connect(db_file)
        writer.execute("BEGIN IMMEDIATE")
        saved = encrypt_value("omdb-new", NEW_KEY, conn=old_install, aad=b"omdb_api_key")
        writer.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) "
            "VALUES ('omdb_api_key', ?, 1, '2026-01-01')",
            (saved,),
        )
        result: dict[str, object] = {}

        def rotate() -> None:
            conn = sqlite3.connect(db_file)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=10000")
            try:
                result["report"] = reencrypt_settings(conn, NEW_KEY, OLD_KEY)
            except BaseException as exc:
                result["error"] = exc
            finally:
                conn.close()

        thread = threading.Thread(target=rotate)
        thread.start()
        try:
            thread.join(timeout=0.3)
            # It cannot finish while the writer holds the lock.
            assert thread.is_alive()
        finally:
            writer.commit()
            writer.close()
            thread.join(timeout=10)

        assert not thread.is_alive()
        assert "error" not in result
        report = result["report"]
        assert report.already_current == ("omdb_api_key",)
        assert report.reencrypted == (CANARY, "plex_token", "sonarr_api_key")
        assert _value(old_install, "omdb_api_key") == saved
        assert _reads_under(old_install, "plex_token", NEW_KEY) == "plex-secret-value"

    def test_works_while_the_process_also_accepts_the_previous_key(self, old_install):
        """The app's fallback must not make an old row look current to the rotation."""
        set_previous_secret_key(OLD_KEY)
        report = reencrypt_settings(old_install, NEW_KEY, OLD_KEY)
        assert report.reencrypted == (CANARY, "plex_token", "sonarr_api_key")
        set_previous_secret_key(None)
        assert _reads_under(old_install, "plex_token", NEW_KEY) == "plex-secret-value"


_ACCOUNT = "7.$2b$12$a-password-hash"


def _validate_device(token: str, secret: str) -> object:
    """A device token's payload, when the token is also of the account it was minted for."""
    payload = validate_device_token(token, secret)
    return payload if payload and device_token_is_of(payload, _ACCOUNT, secret) else None


def _tokens_under(secret: str) -> dict[str, tuple[str, object]]:
    """One token of every signed type, minted under *secret*, with its validator."""
    exp = int(time.time()) + 3600
    return {
        "keep": (
            generate_keep_token(media_item_id="1", action_id=2, expires_at=exp, secret_key=secret),
            validate_keep_token,
        ),
        "download": (
            generate_download_token(
                email="a@example.com",
                action="download",
                title="T",
                media_type="movie",
                tmdb_id=1,
                recommendation_id=None,
                secret_key=secret,
            ),
            validate_download_token,
        ),
        "unsubscribe": (
            generate_unsubscribe_token(email="a@example.com", secret_key=secret),
            validate_unsubscribe_token,
        ),
        "poster": (generate_poster_token(rating_key="7", secret_key=secret), validate_poster_token),
        "tmdb_image": (
            generate_tmdb_image_token(size="w342", name="a.jpg", expires_at=exp, secret_key=secret),
            validate_tmdb_image_token,
        ),
        "watch_next": (
            generate_watch_next_cursor(state={"a": 1}, ttl_s=60, secret_key=secret),
            validate_watch_next_cursor,
        ),
        "tv_resume": (
            generate_tv_resume_ticket(state={"a": 1}, ttl_s=60, secret_key=secret),
            validate_tv_resume_ticket,
        ),
        "poll": (
            generate_poll_token(media_item_id="1", service="radarr", tmdb_id=1, secret_key=secret),
            validate_poll_token,
        ),
        "device": (
            generate_device_token(
                device="0" * 32, account=_ACCOUNT, expires_at=exp, secret_key=secret
            ),
            _validate_device,
        ),
    }


_TOKEN_TYPES = sorted(_tokens_under(OLD_KEY))


class TestTokensDuringRotation:
    @pytest.mark.parametrize("kind", _TOKEN_TYPES)
    def test_a_token_minted_under_the_previous_key_validates(self, kind):
        token, validate = _tokens_under(OLD_KEY)[kind]
        set_previous_secret_key(OLD_KEY)
        assert validate(token, NEW_KEY) is not None

    @pytest.mark.parametrize("kind", _TOKEN_TYPES)
    def test_a_token_minted_under_the_current_key_validates(self, kind):
        token, validate = _tokens_under(NEW_KEY)[kind]
        set_previous_secret_key(OLD_KEY)
        assert validate(token, NEW_KEY) is not None

    @pytest.mark.parametrize("kind", _TOKEN_TYPES)
    def test_a_token_under_neither_key_is_rejected(self, kind):
        token, validate = _tokens_under(OTHER_KEY)[kind]
        set_previous_secret_key(OLD_KEY)
        assert validate(token, NEW_KEY) is None

    @pytest.mark.parametrize("kind", _TOKEN_TYPES)
    def test_once_the_previous_key_is_removed_its_tokens_are_rejected(self, kind):
        token, validate = _tokens_under(OLD_KEY)[kind]
        assert validate(token, NEW_KEY) is None

    def test_purposes_stay_separate_under_the_previous_key(self):
        """A previous-key unsubscribe token is not a previous-key download token."""
        token, _ = _tokens_under(OLD_KEY)["unsubscribe"]
        set_previous_secret_key(OLD_KEY)
        assert validate_download_token(token, NEW_KEY) is None

    def test_tokens_are_signed_with_the_current_key_only(self):
        set_previous_secret_key(OLD_KEY)
        token, validate = _tokens_under(NEW_KEY)["keep"]
        set_previous_secret_key(None)
        assert validate(token, NEW_KEY) is not None
        assert validate(token, OLD_KEY) is None

    def test_both_signatures_are_compared_whichever_key_matches(self, monkeypatch):
        """No early exit: the comparisons run the same whether the current key matched or not."""
        compared = []
        real = tokens_mod.hmac.compare_digest

        def counting(a, b):
            compared.append(1)
            return real(a, b)

        monkeypatch.setattr(tokens_mod.hmac, "compare_digest", counting)
        set_previous_secret_key(OLD_KEY)
        for secret in (NEW_KEY, OLD_KEY, OTHER_KEY):
            compared.clear()
            token, validate = _tokens_under(secret)["unsubscribe"]
            validate(token, NEW_KEY)
            assert len(compared) == 2, secret

    def test_subkey_cache_holds_digests_not_either_key(self):
        set_previous_secret_key(OLD_KEY)
        token, validate = _tokens_under(OLD_KEY)["poster"]
        assert validate(token, NEW_KEY) is not None
        cached = {k for k, _ in tokens_mod._subkey_cache}
        assert hashlib.sha256(OLD_KEY.encode()).digest() in cached
        assert hashlib.sha256(NEW_KEY.encode()).digest() in cached
        for key_digest, _purpose in tokens_mod._subkey_cache:
            assert OLD_KEY.encode() not in key_digest
            assert NEW_KEY.encode() not in key_digest


class TestRebuildKeepTokenDuringRotation:
    SCHEDULED = datetime(2026, 12, 1, tzinfo=UTC)
    EXECUTE = SCHEDULED + timedelta(days=14)

    def _mailed_under(self, secret: str) -> tuple[str, str]:
        token = generate_keep_token(
            media_item_id="mi1",
            action_id=9,
            expires_at=tokens_mod.keep_token_expiry(self.SCHEDULED, self.EXECUTE),
            secret_key=secret,
        )
        return token, hashlib.sha256(token.encode()).hexdigest()

    def _rebuild(self, token_hash: str) -> str | None:
        return rebuild_keep_token(
            media_item_id="mi1",
            action_id=9,
            scheduled_at=self.SCHEDULED,
            execute_at=self.EXECUTE,
            token_hash=token_hash,
            secret_key=NEW_KEY,
        )

    def test_finds_a_token_minted_under_the_previous_key(self, freezer):
        freezer.move_to(self.SCHEDULED)
        token, token_hash = self._mailed_under(OLD_KEY)
        set_previous_secret_key(OLD_KEY)
        assert self._rebuild(token_hash) == token
        assert validate_keep_token(token, NEW_KEY) is not None

    def test_finds_a_token_minted_under_the_current_key(self, freezer):
        freezer.move_to(self.SCHEDULED)
        token, token_hash = self._mailed_under(NEW_KEY)
        set_previous_secret_key(OLD_KEY)
        assert self._rebuild(token_hash) == token

    def test_without_the_previous_key_an_old_token_is_not_found(self):
        _token, token_hash = self._mailed_under(OLD_KEY)
        assert self._rebuild(token_hash) is None

    def test_a_token_under_neither_key_is_not_found(self):
        _token, token_hash = self._mailed_under(OTHER_KEY)
        set_previous_secret_key(OLD_KEY)
        assert self._rebuild(token_hash) is None
