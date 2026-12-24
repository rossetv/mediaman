"""Tests for mediaman.web.routes.download._tokens, the single-use store of download links."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import pytest

from mediaman.web.routes.download._tokens import _mark_token_used, _unmark_token_used

EXP = 4_000_000_000


@pytest.fixture(autouse=True)
def _db(conn):
    return conn


def _rows(conn):
    return conn.execute("SELECT token_hash, expires_at FROM used_download_tokens").fetchall()


def test_a_token_is_claimed_once_and_others_are_not_touched():
    assert _mark_token_used("token-alpha", EXP) is True
    assert _mark_token_used("token-alpha", EXP) is False
    assert _mark_token_used("token-beta", EXP) is True


def test_the_row_holds_the_digest_and_the_expiry_not_the_token(conn):
    _mark_token_used("secret-token", EXP)

    (row,) = _rows(conn)
    assert tuple(row) == (
        hashlib.sha256(b"secret-token").hexdigest(),
        datetime.fromtimestamp(EXP, tz=UTC).isoformat(),
    )


def test_a_released_token_can_be_claimed_again(conn):
    _mark_token_used("retry-token", EXP)
    _unmark_token_used("retry-token")

    assert _rows(conn) == []
    assert _mark_token_used("retry-token", EXP) is True


def test_releasing_a_token_never_claimed_is_safe():
    _unmark_token_used("never-seen-before")


def test_a_release_the_database_refuses_leaves_the_token_used(conn, caplog):
    _mark_token_used("stuck-token", EXP)
    conn.execute(
        "CREATE TRIGGER no BEFORE DELETE ON used_download_tokens BEGIN SELECT RAISE(ABORT, 'no'); END"
    )

    _unmark_token_used("stuck-token")

    assert "release failed" in caplog.text
    assert _mark_token_used("stuck-token", EXP) is False
