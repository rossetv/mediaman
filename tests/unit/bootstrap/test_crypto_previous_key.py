"""bootstrap_crypto accepts the previous key and passes a canary still under it."""

from __future__ import annotations

import logging
from types import SimpleNamespace

from mediaman.bootstrap.crypto import bootstrap_crypto
from mediaman.crypto import encrypt_value, is_canary_valid, validate_unsubscribe_token
from mediaman.crypto._keyring import previous_secret_key
from mediaman.crypto.tokens import generate_unsubscribe_token
from mediaman.db import init_db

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
