"""The cookie by which a browser that signed in to an account is known to it.

It is no credential. All it earns is that a sign-in attempt on that one account is
not held back by the slowing of guesses from many addresses (see
`mediaman.domain.auth.login_lockout`), so the owner is not kept out with them when
away from every address they signed in from.

The cookie is a signed token (`mediaman.platform.crypto.generate_device_token`) and nothing
is stored for it. It is bound to the account's id and password hash: a changed or
reset password ends it, and so does deleting the account, whatever is made again
under its name. It is given at sign-in, and by `KnownDeviceMiddleware` to a browser
that is signed in without one. One that does not hold, for whatever reason, is the
same as none.
"""

from __future__ import annotations

import hashlib
import sqlite3

from fastapi import Request
from starlette.responses import Response

from mediaman.domain.auth.login_lockout import _KNOWN_CLIENT_DAYS
from mediaman.platform.crypto import (
    device_token_is_of,
    generate_device_token,
    validate_device_token,
)
from mediaman.shared.time import now_utc
from mediaman.web.cookies import is_request_secure, read_device_token, set_device_cookie

_MAX_AGE = _KNOWN_CLIENT_DAYS * 86400


def _secret_key(request: Request) -> str | None:
    """The key the tokens are signed with; None in an app put together without its config,
    where no browser is known and none is made so."""
    config = getattr(request.app.state, "config", None)
    return None if config is None else str(config.secret_key)


def _account(row: sqlite3.Row) -> str:
    """What a token is bound to: the account's id, never used again, and its password hash."""
    return f"{row['id']}.{row['password_hash']}"


def _device_id(session_token: str) -> str:
    """The id of the browser that holds *session_token*.

    Made from the session, so that a session, however it was come by, yields one id and not
    a fresh five guesses each time its cookie is thrown away.
    """
    return hashlib.sha256(f"known-device:{session_token}".encode()).hexdigest()[:32]


def known_device(request: Request, conn: sqlite3.Connection, username: str) -> str | None:
    """Return the id of the browser *request*'s cookie shows known to *username*'s account.

    None for no cookie and for one that does not hold. The signature is checked before the
    account is read, and the account compared even when there is none, so a cookie costs the
    same whether or not the name has an account.
    """
    secret_key = _secret_key(request)
    cookie = read_device_token(request)
    if secret_key is None or cookie is None:
        return None
    payload = validate_device_token(cookie, secret_key)
    if payload is None:
        return None
    row = conn.execute(
        "SELECT id, password_hash FROM admin_users WHERE username = ?", (username,)
    ).fetchone()
    account = _account(row) if row is not None else ""
    return payload["dev"] if device_token_is_of(payload, account, secret_key) else None


def device_cookie_due(request: Request, session_token: str) -> bool:
    """Whether the browser signed in with *session_token* still lacks the cookie of that sign-in.

    Reads nothing stored: a cookie given for this session was given to its account.
    """
    secret_key = _secret_key(request)
    if secret_key is None:
        return False
    payload = validate_device_token(read_device_token(request) or "", secret_key)
    return payload is None or payload["dev"] != _device_id(session_token)


def set_known_device(
    request: Request,
    response: Response,
    conn: sqlite3.Connection,
    username: str,
    session_token: str,
) -> None:
    """Set on *response* the cookie of the browser signed in to *username* as *session_token*.

    Not while the account must still change its password: that sign-in is not finished, and
    the cookie would end with the change.
    """
    secret_key = _secret_key(request)
    if secret_key is None:
        return
    row = conn.execute(
        "SELECT id, password_hash, must_change_password FROM admin_users WHERE username = ?",
        (username,),
    ).fetchone()
    if row is None or row["must_change_password"]:
        return
    token = generate_device_token(
        device=_device_id(session_token),
        account=_account(row),
        expires_at=int(now_utc().timestamp()) + _MAX_AGE,
        secret_key=secret_key,
    )
    set_device_cookie(response, token, secure=is_request_secure(request), max_age=_MAX_AGE)
