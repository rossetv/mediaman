"""A download link names its recipient by account id, never by a readable address."""

import base64
import json

import pytest

from mediaman.platform.crypto import generate_download_token, validate_download_token

_KEY = "0123456789abcdef" * 4


def _mint(**recipient):
    return generate_download_token(
        **recipient,
        action="download",
        title="Dune",
        media_type="movie",
        tmdb_id=42,
        recommendation_id=None,
        secret_key=_KEY,
    )


def test_a_link_for_an_account_carries_its_id_and_no_address():
    token = _mint(user_id=7)
    body = token.split(".")[0]
    readable = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    assert readable["uid"] == 7
    assert "email" not in readable
    assert validate_download_token(token, _KEY)["uid"] == 7


def test_a_link_cannot_name_its_recipient_both_ways():
    with pytest.raises(ValueError):
        _mint(user_id=7, email="viewer@example.com")
