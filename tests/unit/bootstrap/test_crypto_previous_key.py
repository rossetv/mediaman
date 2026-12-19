"""bootstrap_crypto accepts the previous key and passes a canary still under it."""

from __future__ import annotations

import logging
from datetime import timedelta
from types import SimpleNamespace

from mediaman.platform.crypto import (
    decrypt_value,
    encrypt_value,
    is_canary_valid,
    validate_unsubscribe_token,
)
from mediaman.platform.crypto._keyring import previous_secret_key
from mediaman.platform.crypto.canary import bootstrap_crypto
from mediaman.platform.crypto.tokens import generate_unsubscribe_token
from mediaman.platform.db import init_db

OLD_KEY = "0123456789abcdef" * 4
NEW_KEY = "fedcba9876543210" * 4


def _app(db_path):
    conn = init_db(str(db_path))
    is_canary_valid(conn, OLD_KEY)
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 1, ?)",
        ("plex_token", encrypt_value("tok", OLD_KEY, conn=conn, aad=b"plex_token"), "2026-01-01"),
    )
    conn.commit()
    return SimpleNamespace(state=SimpleNamespace(db=conn))


def test_canary_under_the_previous_key_passes_and_old_links_validate(db_path, caplog):
    app = _app(db_path)
    old_link = generate_unsubscribe_token(email="a@example.com", secret_key=OLD_KEY)
    config = SimpleNamespace(secret_key=NEW_KEY, secret_key_previous=OLD_KEY)

    with caplog.at_level(logging.WARNING, logger="mediaman"):
        bootstrap_crypto(app, config)

    assert app.state.canary_ok is True
    assert "mediaman-rotate-key" in caplog.text
    assert OLD_KEY not in caplog.text and NEW_KEY not in caplog.text
    assert previous_secret_key() == OLD_KEY
    assert validate_unsubscribe_token(old_link, NEW_KEY) is not None
    app.state.db.close()


def test_without_the_previous_key_the_canary_fails_and_none_is_accepted(db_path):
    app = _app(db_path)
    config = SimpleNamespace(secret_key=NEW_KEY, secret_key_previous=None)

    bootstrap_crypto(app, config)

    assert app.state.canary_ok is False
    assert previous_secret_key() is None
    app.state.db.close()


OTHER_OLD_KEY = "00112233445566778899aabbccddeeff" * 2
WINDOW = timedelta(days=181)


def _old_link() -> str:
    # Minted far ahead so only the key window, not the link's own expiry, decides.
    return generate_unsubscribe_token(email="a@example.com", secret_key=OLD_KEY, ttl_days=400)


def _start(app, previous=OLD_KEY):
    bootstrap_crypto(app, SimpleNamespace(secret_key=NEW_KEY, secret_key_previous=previous))


class TestPreviousKeyTokenWindow:
    def test_old_links_open_inside_the_window(self, db_path, freezer):
        app = _app(db_path)
        link = _old_link()
        _start(app)
        freezer.tick(WINDOW - timedelta(minutes=1))
        assert validate_unsubscribe_token(link, NEW_KEY) is not None
        app.state.db.close()

    def test_old_links_are_refused_after_the_window_without_a_restart(self, db_path, freezer):
        app = _app(db_path)
        link = _old_link()
        _start(app)
        freezer.tick(WINDOW)
        assert validate_unsubscribe_token(link, NEW_KEY) is None
        app.state.db.close()

    def test_a_restart_keeps_the_first_seen_time(self, db_path, freezer, caplog):
        app = _app(db_path)
        link = _old_link()
        _start(app)
        freezer.tick(WINDOW + timedelta(days=1))
        with caplog.at_level(logging.WARNING, logger="mediaman"):
            _start(app)
        assert validate_unsubscribe_token(link, NEW_KEY) is None
        assert "MEDIAMAN_SECRET_KEY_PREVIOUS_FILE" in caplog.text
        assert OLD_KEY not in caplog.text
        app.state.db.close()

    def test_settings_still_read_with_the_previous_key_after_the_window(self, db_path, freezer):
        app = _app(db_path)
        _start(app)
        freezer.tick(WINDOW + timedelta(days=1))
        _start(app)
        stored = app.state.db.execute(
            "SELECT value FROM settings WHERE key = 'plex_token'"
        ).fetchone()[0]
        assert app.state.canary_ok is True
        assert decrypt_value(stored, NEW_KEY, conn=app.state.db, aad=b"plex_token") == "tok"
        app.state.db.close()

    def test_a_new_previous_key_starts_a_new_window(self, db_path, freezer):
        app = _app(db_path)
        _start(app)
        freezer.tick(WINDOW + timedelta(days=1))
        _start(app, previous=OTHER_OLD_KEY)
        link = generate_unsubscribe_token(email="a@example.com", secret_key=OTHER_OLD_KEY)
        assert validate_unsubscribe_token(link, NEW_KEY) is not None
        app.state.db.close()

    def test_the_key_itself_is_never_stored(self, db_path, freezer):
        app = _app(db_path)
        _start(app)
        stored = app.state.db.execute(
            "SELECT value FROM settings WHERE key = 'secret_key_previous_seen'"
        ).fetchone()[0]
        assert OLD_KEY not in stored
        app.state.db.close()

    def test_the_current_key_is_unaffected_after_the_window(self, db_path, freezer):
        app = _app(db_path)
        _start(app)
        freezer.tick(WINDOW + timedelta(days=1))
        link = generate_unsubscribe_token(email="a@example.com", secret_key=NEW_KEY)
        assert validate_unsubscribe_token(link, NEW_KEY) is not None
        app.state.db.close()
