"""What the engine's settings routes share: the gate, the checks on typed values, and the
refusals every write answers with.
"""

from __future__ import annotations

import sqlite3
from typing import Annotated
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, Field

from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.domain.engine.gate import engine_mode
from mediaman.platform.crypto import CryptoInputError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.responses import respond_err
from mediaman.web.routes.users.rate_limits import too_many

_URL_MAX = 2048

#: What opening a saved key raises when it was sealed under another secret key or is damaged.
KEY_UNREADABLE = (InvalidTag, CryptoInputError, ValueError)
KEY_UNREADABLE_WORDS = "A saved key could not be read; enter it again."


def require_engine() -> None:
    """Route dependency: the engine's routes do not exist while the engine is off."""
    if engine_mode() == "off":
        raise HTTPException(status_code=404)


def indexers_changed(request: Request) -> None:
    """Have the running engine take up the saved indexers now. While it is not running there
    is nothing to tell: its start reads them."""
    running = getattr(request.app.state, "engine", None)
    if running is not None:
        running.indexers_changed()


def _clean_url(value: str) -> str:
    value = value.strip()
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - reading it raises for a port that is not a number
    except ValueError:
        raise ValueError("must be an http:// or https:// address") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must be an http:// or https:// address")
    if parts.username is not None or parts.password is not None:
        raise ValueError("must not hold a user name or password")
    if parts.query or parts.fragment:
        raise ValueError("must not end in a query (?) or a fragment (#)")
    return value


def _clean_name(value: str) -> str:
    value = value.strip()
    if not value or any(ord(c) < 32 for c in value):
        raise ValueError("must be a name without line breaks")
    return value


def _clean_secret(value: str) -> str:
    # Sent in a header or a query: a blank or a control character would corrupt it.
    if value != value.strip() or any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise ValueError("must not hold spaces or control characters")
    return value


Url = Annotated[str, Field(min_length=1, max_length=_URL_MAX), AfterValidator(_clean_url)]
Name = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(_clean_name)]
#: A key or a password. An empty one is allowed so that an edit can leave the stored one alone.
Secret = Annotated[str, Field(max_length=1024), AfterValidator(_clean_secret)]


def place(url: str) -> tuple[str, str, str]:
    """What makes two addresses the same one."""
    parts = urlsplit(url)
    return parts.scheme, parts.netloc.lower(), parts.path.rstrip("/")


def not_working(field: str, said: str, new: bool) -> JSONResponse:
    """The 422 answer for what was typed at *field* and did not work when it was tried."""
    message = f"{said}, so nothing was {'saved' if new else 'changed'}."
    return respond_err("not_working", status=422, field=field, message=message)


def throttled(limiter: RateLimiter, admin: str, what: str) -> JSONResponse | None:
    """The 429 answer once *admin* is over *limiter*, else None; a try is counted."""
    return None if limiter.check(admin) else too_many(limiter, admin, what)


def reauth_refusal(
    conn: sqlite3.Connection, session_token: str | None, admin: str
) -> JSONResponse | None:
    """The 403 answer for a change of an address or a secret without a recent password check.

    Without it a stolen session could point a saved key at a host of its own.
    """
    if has_recent_reauth(conn, session_token, admin):
        return None
    return respond_err(
        "reauth_required",
        status=403,
        message="Recent password re-authentication required for this change",
        reauth_required=True,
    )


def keyed_ids(conn: sqlite3.Connection, table: str, column: str) -> set[int]:
    """Ids of the rows of *table* whose encrypted *column* holds a value."""
    # rationale: both names are literals of the calling modules, never request input.
    rows = conn.execute(  # nosec B608
        f"SELECT id FROM {table} WHERE {column} IS NOT NULL AND {column} != ''"
    )
    return {r[0] for r in rows}
