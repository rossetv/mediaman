"""Tests for the ``mediaman-rotate-key`` command."""

from __future__ import annotations

import sqlite3
import sys

import pytest
from cryptography.exceptions import InvalidTag

from mediaman.cli import rotate_key
from mediaman.platform.crypto import decrypt_value, encrypt_value, is_canary_valid
from mediaman.platform.db import init_db

# Random-looking keys: a patterned one is warned of, and the warning would land in stderr.
OLD_KEY = "6a1f9c3e8b2d7f405e9c1a6b3d8f2e7c0b5a9d4e1f6c3b8a2d7e0f5c9b4a1e63"
NEW_KEY = "d84b2e7f1c9a5d30e6b8f2c4a7d1e9b5f0c3a8e6d2b7f4c1a9e5d0b3f8c6a274"
OTHER_KEY = "3c7e1a9f5b2d8c40f6a3e9b1d7c5f2a8e0b4d6c9a1f3e7b5d2c8a6f0e4b9d153"
PATTERNED_KEY = "0123456789abcdef" * 4


def _store(conn: sqlite3.Connection, key: str, plaintext: str, secret: str) -> None:
    ciphertext = encrypt_value(plaintext, secret, conn=conn, aad=key.encode())
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 1, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, encrypted=1",
        (key, ciphertext, "2026-01-01"),
    )
    conn.commit()


@pytest.fixture
def old_db(tmp_path):
    """A data dir whose database was set up under OLD_KEY."""
    conn = init_db(str(tmp_path / "mediaman.db"))
    is_canary_valid(conn, OLD_KEY)
    _store(conn, "plex_token", "plex-secret-value", OLD_KEY)
    _store(conn, "openai_api_key", "openai-secret-value", OLD_KEY)
    conn.close()
    return tmp_path


def _env(monkeypatch, data_dir, *, current=NEW_KEY, previous: str | None = OLD_KEY) -> None:
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", current)
    if previous is None:
        monkeypatch.delenv("MEDIAMAN_SECRET_KEY_PREVIOUS", raising=False)
    else:
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS", previous)
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(data_dir))
    monkeypatch.setattr(sys, "argv", ["mediaman-rotate-key"])


def _values(data_dir) -> dict[str, str]:
    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    try:
        rows = conn.execute("SELECT key, value FROM settings ORDER BY key").fetchall()
    finally:
        conn.close()
    return dict(rows)


def _reads_under(data_dir, key: str, secret: str) -> str | None:
    conn = init_db(str(data_dir / "mediaman.db"))
    try:
        value = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()["value"]
        return decrypt_value(value, secret, conn=conn, aad=key.encode())
    except InvalidTag:
        return None
    finally:
        conn.close()


def _no_secret_in(text: str) -> None:
    for secret in (OLD_KEY, NEW_KEY, "plex-secret-value", "openai-secret-value"):
        assert secret not in text


class TestRotateKeyCli:
    def test_re_encrypts_and_says_what_it_did(self, old_db, monkeypatch, capsys):
        _env(monkeypatch, old_db)

        rotate_key.rotate_key_cli()

        out = capsys.readouterr()
        assert "Re-encrypted 3 setting(s)" in out.out
        assert "plex_token" in out.out and "openai_api_key" in out.out
        assert "181 days" in out.out
        _no_secret_in(out.out + out.err)
        assert _reads_under(old_db, "plex_token", NEW_KEY) == "plex-secret-value"
        assert _reads_under(old_db, "plex_token", OLD_KEY) is None

    def test_re_encrypts_engine_secrets_too(self, old_db, monkeypatch, capsys):
        conn = init_db(str(old_db / "mediaman.db"))
        conn.execute(
            "INSERT INTO engine_indexers (id, name, base_url, api_key, added_at)"
            " VALUES (2, 'idx', 'http://idx', ?, '2026-01-01')",
            (
                encrypt_value(
                    "indexer-secret", OLD_KEY, conn=conn, aad=b"engine_indexers:api_key:2"
                ),
            ),
        )
        conn.commit()
        conn.close()
        _env(monkeypatch, old_db)

        rotate_key.rotate_key_cli()

        out = capsys.readouterr()
        assert "engine_indexers:api_key:2" in out.out
        assert "indexer-secret" not in out.out + out.err
        conn = init_db(str(old_db / "mediaman.db"))
        try:
            token = conn.execute("SELECT api_key FROM engine_indexers").fetchone()[0]
            got = decrypt_value(token, NEW_KEY, conn=conn, aad=b"engine_indexers:api_key:2")
        finally:
            conn.close()
        assert got == "indexer-secret"

    def test_a_patterned_old_key_is_not_told_to_rotate(self, old_db, monkeypatch, caplog):
        """The old key is on its way out; telling the operator to rotate it is wrong advice."""
        _env(monkeypatch, old_db, previous=PATTERNED_KEY)

        # The database is under OLD_KEY, so the run stops after the config is read.
        with caplog.at_level("WARNING", logger="mediaman.config"), pytest.raises(SystemExit):
            rotate_key.rotate_key_cli()

        assert not any("pattern" in r.getMessage() for r in caplog.records)

    def test_reads_both_keys_from_files(self, old_db, monkeypatch, tmp_path, capsys):
        """Keys kept as Docker secrets reach the command through the same config."""
        new_file, old_file = tmp_path / "new.key", tmp_path / "old.key"
        new_file.write_text(NEW_KEY + "\n")
        old_file.write_text(OLD_KEY + "\n")
        _env(monkeypatch, old_db, current="", previous=None)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(new_file))
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS_FILE", str(old_file))

        rotate_key.rotate_key_cli()

        assert "Re-encrypted 3 setting(s)" in capsys.readouterr().out
        assert _reads_under(old_db, "plex_token", NEW_KEY) == "plex-secret-value"

    def test_writes_an_audit_row_without_values(self, old_db, monkeypatch):
        _env(monkeypatch, old_db)
        rotate_key.rotate_key_cli()
        conn = sqlite3.connect(str(old_db / "mediaman.db"))
        try:
            rows = conn.execute(
                "SELECT detail FROM audit_log WHERE action = 'sec:aes.key_rotated'"
            ).fetchall()
        finally:
            conn.close()
        assert len(rows) == 1
        _no_secret_in(rows[0][0])

    def test_running_it_again_changes_nothing(self, old_db, monkeypatch, capsys):
        _env(monkeypatch, old_db)
        rotate_key.rotate_key_cli()
        after_first = _values(old_db)
        capsys.readouterr()

        rotate_key.rotate_key_cli()

        out = capsys.readouterr().out
        assert "Nothing to re-encrypt" in out
        assert _values(old_db) == after_first

    def test_wrong_previous_key_exits_one_and_changes_nothing(self, old_db, monkeypatch, capsys):
        _env(monkeypatch, old_db, previous=OTHER_KEY)
        before = _values(old_db)

        with pytest.raises(SystemExit) as excinfo:
            rotate_key.rotate_key_cli()

        assert excinfo.value.code == 1
        err = capsys.readouterr().err
        assert "plex_token" in err and "Nothing was changed" in err
        assert OTHER_KEY not in err
        _no_secret_in(err)
        assert _values(old_db) == before

    def test_without_a_previous_key_it_exits_one(self, old_db, monkeypatch, capsys):
        _env(monkeypatch, old_db, previous=None)
        before = _values(old_db)

        with pytest.raises(SystemExit) as excinfo:
            rotate_key.rotate_key_cli()

        assert excinfo.value.code == 1
        assert "MEDIAMAN_SECRET_KEY_PREVIOUS is not set" in capsys.readouterr().err
        assert _values(old_db) == before

    def test_previous_equal_to_current_is_a_config_error(self, old_db, monkeypatch, capsys):
        _env(monkeypatch, old_db, previous=NEW_KEY)
        with pytest.raises(SystemExit) as excinfo:
            rotate_key.rotate_key_cli()
        assert excinfo.value.code == 1
        assert "configuration is invalid" in capsys.readouterr().err

    def test_a_missing_database_is_not_created(self, tmp_path, monkeypatch, capsys):
        _env(monkeypatch, tmp_path)
        with pytest.raises(SystemExit) as excinfo:
            rotate_key.rotate_key_cli()
        assert excinfo.value.code == 1
        assert "no database at" in capsys.readouterr().err
        assert not (tmp_path / "mediaman.db").exists()

    def test_a_database_error_exits_one(self, old_db, monkeypatch, capsys):
        _env(monkeypatch, old_db)

        def locked(*_a, **_kw):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(rotate_key, "reencrypt_settings", locked)
        with pytest.raises(SystemExit) as excinfo:
            rotate_key.rotate_key_cli()
        assert excinfo.value.code == 1
        assert "Nothing was changed" in capsys.readouterr().err

    def test_a_corrupt_salt_exits_one_without_a_traceback(self, old_db, monkeypatch, capsys):
        conn = sqlite3.connect(str(old_db / "mediaman.db"))
        conn.execute("UPDATE settings SET value = 'not-base64!!' WHERE key = 'aes_kdf_salt'")
        conn.commit()
        conn.close()
        _env(monkeypatch, old_db)
        before = _values(old_db)

        with pytest.raises(SystemExit) as excinfo:
            rotate_key.rotate_key_cli()

        assert excinfo.value.code == 1
        err = capsys.readouterr().err
        assert err.startswith("Error: ") and "salt" in err
        assert ".." not in err and err.rstrip().endswith("Nothing was changed.")
        assert "Traceback" not in err
        _no_secret_in(err)
        assert _values(old_db) == before


def test_a_configured_engine_at_another_schema_version_exits_one_without_a_traceback(
    old_db, monkeypatch, capsys
):
    conn = sqlite3.connect(old_db / "mediaman.db")
    conn.execute(
        "INSERT INTO engine_root_folders (kind, path, added_at) VALUES ('movie', '/media/films', 'x')"
    )
    conn.execute("UPDATE engine_meta SET value = '0' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    _env(monkeypatch, old_db, previous=OLD_KEY)

    with pytest.raises(SystemExit) as excinfo:
        rotate_key.rotate_key_cli()

    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "engine schema changed" in err and "Traceback" not in err
