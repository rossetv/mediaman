"""Tests for the signed pending authorise request."""

from __future__ import annotations

from unittest.mock import patch

from mediaman.domain.auth.oauth import pending as pending_mod
from mediaman.domain.auth.oauth.pending import Pending, make_pending, read_pending

SECRET = "0123456789abcdef" * 4
FIELDS = {
    "client_id": "client-1",
    "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
    "state": "xyz",
    "code_challenge": "A" * 43,
    "resource": "https://media.example.com/mcp",
}


def test_round_trip() -> None:
    token = make_pending(SECRET, **FIELDS)
    assert read_pending(SECRET, token) == Pending(**FIELDS)


def test_none_state_and_resource_survive() -> None:
    token = make_pending(SECRET, **{**FIELDS, "state": None, "resource": None})
    got = read_pending(SECRET, token)
    assert got is not None and got.state is None and got.resource is None


def test_tampered_token_is_refused() -> None:
    token = make_pending(SECRET, **FIELDS)
    head, sig = token.split(".")
    assert read_pending(SECRET, f"{head}.{'A' * len(sig)}") is None
    assert read_pending(SECRET, "not-a-token") is None
    assert read_pending(SECRET, "") is None


def test_wrong_key_is_refused() -> None:
    assert read_pending("another-key" * 6, make_pending(SECRET, **FIELDS)) is None


def test_expires_after_ten_minutes() -> None:
    token = make_pending(SECRET, **FIELDS)
    real = pending_mod.time.time()
    with patch("mediaman.platform.crypto.tokens.time.time", return_value=real + 601):
        assert read_pending(SECRET, token) is None
    with patch("mediaman.platform.crypto.tokens.time.time", return_value=real + 590):
        assert read_pending(SECRET, token) is not None


def test_other_purpose_token_is_refused() -> None:
    from mediaman.platform.crypto.tokens import _encode_signed

    forged = _encode_signed({"cid": "c", "uri": "u", "cc": "x", "exp": 2**40}, SECRET, b"other")
    assert read_pending(SECRET, forged) is None
