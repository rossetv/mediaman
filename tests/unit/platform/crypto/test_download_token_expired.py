"""download_token_expired is true only for a genuine download token whose days are over."""

from __future__ import annotations

import pytest

from mediaman.platform.crypto import (
    download_token_expired,
    generate_download_token,
)
from tests.helpers.factories import make_keep_token

_KEY = "0123456789abcdef" * 4


def _download(ttl_days: int, key: str = _KEY) -> str:
    return generate_download_token(
        email=None,
        action="download",
        title="Dune",
        media_type="movie",
        tmdb_id=42,
        recommendation_id=None,
        secret_key=key,
        ttl_days=ttl_days,
    )


def test_a_genuine_token_past_its_days_is_expired() -> None:
    assert download_token_expired(_download(-1), _KEY) is True


def test_a_genuine_token_within_its_days_is_not_expired() -> None:
    assert download_token_expired(_download(14), _KEY) is False


@pytest.mark.parametrize("token", ["abc.def", "", "x" * 5000])
def test_a_token_that_is_not_genuine_is_not_expired(token: str) -> None:
    assert download_token_expired(token, _KEY) is False


def test_a_past_token_signed_with_another_key_is_not_expired() -> None:
    assert download_token_expired(_download(-1, key="fedcba9876543210" * 4), _KEY) is False


def test_a_past_token_of_another_kind_is_not_expired() -> None:
    keep = make_keep_token(media_item_id="1", action_id=1, expires_at=1, secret_key=_KEY)

    assert download_token_expired(keep, _KEY) is False


def test_a_genuine_download_token_with_no_exp_is_expired_not_an_error() -> None:
    from mediaman.platform.crypto.tokens import _TOKEN_PURPOSE_DOWNLOAD, _encode_signed

    token = _encode_signed({"email": "x@y.com"}, _KEY, _TOKEN_PURPOSE_DOWNLOAD)

    assert download_token_expired(token, _KEY) is True
