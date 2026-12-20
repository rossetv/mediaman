"""The authorise request that waits while a person signs in and decides.

It travels as a signed, expiring token, so nothing is stored before sign-in.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass

from mediaman.platform.crypto.tokens import _encode_signed, _validate_signed

_PURPOSE = b"mediaman-token-oauth-pending-v1"
PENDING_TTL_SECONDS = 600

# Nonces already decided, each kept until no token carrying it can still be read. Held in
# memory: a restart forgets them, which leaves a replay open only for the rest of the window.
_spent: dict[str, float] = {}
_spent_lock = threading.Lock()


@dataclass(frozen=True)
class Pending:
    client_id: str
    redirect_uri: str
    state: str | None
    code_challenge: str
    resource: str | None
    nonce: str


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
        "n": secrets.token_urlsafe(16),
        "exp": int(time.time()) + PENDING_TTL_SECONDS,
    }
    return _encode_signed(payload, secret_key, _PURPOSE)


def read_pending(secret_key: str, token: str) -> Pending | None:
    """The request behind *token*, or None when it is expired, altered or malformed."""
    data = _validate_signed(token, secret_key, _PURPOSE)
    if data is None:
        return None
    cid, uri, state, challenge, resource, nonce = (
        data.get("cid"),
        data.get("uri"),
        data.get("st"),
        data.get("cc"),
        data.get("res"),
        data.get("n"),
    )
    if not (
        isinstance(cid, str)
        and isinstance(uri, str)
        and isinstance(challenge, str)
        and isinstance(nonce, str)
    ):
        return None
    if not (state is None or isinstance(state, str)) or not (
        resource is None or isinstance(resource, str)
    ):
        return None
    return Pending(cid, uri, state, challenge, resource, nonce)


def spend(request: Pending) -> bool:
    """Use up *request*: True the first time, False for every later try."""
    now = time.time()
    with _spent_lock:
        for nonce in [n for n, until in _spent.items() if until <= now]:
            del _spent[nonce]
        if request.nonce in _spent:
            return False
        _spent[request.nonce] = now + PENDING_TTL_SECONDS
        return True
