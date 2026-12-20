"""The authorise request that waits while a person signs in and decides.

It travels as a signed, expiring token, so nothing is stored before sign-in.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from mediaman.platform.crypto.tokens import _encode_signed, _validate_signed

_PURPOSE = b"mediaman-token-oauth-pending-v1"
PENDING_TTL_SECONDS = 600


@dataclass(frozen=True)
class Pending:
    client_id: str
    redirect_uri: str
    state: str | None
    code_challenge: str
    resource: str | None


def make_pending(
    secret_key: str,
    *,
    client_id: str,
    redirect_uri: str,
    state: str | None,
    code_challenge: str,
    resource: str | None,
) -> str:
    """Sign an authorise request for ten minutes."""
    payload = {
        "cid": client_id,
        "uri": redirect_uri,
        "st": state,
        "cc": code_challenge,
        "res": resource,
        "exp": int(time.time()) + PENDING_TTL_SECONDS,
    }
    return _encode_signed(payload, secret_key, _PURPOSE)


def read_pending(secret_key: str, token: str) -> Pending | None:
    """The request behind *token*, or None when it is expired, altered or malformed."""
    data = _validate_signed(token, secret_key, _PURPOSE)
    if data is None:
        return None
    cid, uri, state, challenge, resource = (
        data.get("cid"),
        data.get("uri"),
        data.get("st"),
        data.get("cc"),
        data.get("res"),
    )
    if not (isinstance(cid, str) and isinstance(uri, str) and isinstance(challenge, str)):
        return None
    if not (state is None or isinstance(state, str)) or not (
        resource is None or isinstance(resource, str)
    ):
        return None
    return Pending(cid, uri, state, challenge, resource)
