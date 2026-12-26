"""Session-cookie primitives and the secure-cookie scheme resolver.

Single source of truth for everything that touches the session cookie:
its name, the canonical ``max_age``, the helpers that read, write and
clear the cookie with the agreed attributes, and the ``is_request_secure``
resolver that decides whether the ``Secure`` flag should be set on a given
request.

The cookie is named ``__Host-session_token`` whenever it is ``Secure``, and
plain ``session_token`` only when the operator has turned ``Secure`` off for
plain http.  A browser accepts a ``__Host-`` cookie only when it is
``Secure``, has ``Path=/`` and carries no ``Domain``, and only from the host
itself, so a sibling subdomain or a tampered http:// page on the same host
cannot plant one ("cookie tossing").  Every module reads, writes and clears
the cookie through the helpers here; none spells the name itself.

The known-device cookie (see `mediaman.domain.auth.known_device`) is named and
written here in the same way.

Centralising the secure-cookie decision here keeps the auth, force-password-change,
users.passwords and users.sessions routes on one answer; all four import
`is_request_secure` from this module.

rationale: the cookie's name follows ``is_request_secure``, so a request
that wrote the cookie under one name and a later request that looked for it
under the other would sign the person out on every page (a login loop).
``is_request_secure`` therefore answers False only for the process-wide
``MEDIAMAN_FORCE_SECURE_COOKIES=false``; nothing a request carries
(scheme, ``X-Forwarded-Proto``, a trusted proxy or not) can turn ``Secure``
off for it.  Keep it so.

Allowed dependencies: `mediaman.shared.time` for the clock, plus FastAPI / Starlette
primitives.  Must NOT
import from `mediaman.web.routes` or `mediaman.domain.auth` — those
layers import from here.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from functools import lru_cache

from fastapi import HTTPException, Request
from starlette.responses import Response

from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)


# Single source of truth for the session-cookie max_age. Duplicating 86400
# across auth.py / users.py / force_password_change.py created a silent
# drift risk where one file was updated and the others weren't.
SESSION_COOKIE_MAX_AGE: int = 86400  # 24 hours


#: The session cookie's name while cookies are ``Secure``: the default, and every https
#: deployment.
HOST_SESSION_COOKIE = "__Host-session_token"

#: The session cookie's name while ``MEDIAMAN_FORCE_SECURE_COOKIES=false``.  A browser refuses
#: a ``__Host-`` cookie without ``Secure``, so plain http keeps the unprefixed name.
PLAIN_SESSION_COOKIE = "session_token"


def session_cookie_name(*, secure: bool) -> str:
    """The name the session cookie has while cookies are, or are not, ``Secure``."""
    return HOST_SESSION_COOKIE if secure else PLAIN_SESSION_COOKIE


def read_session_token(request: Request) -> str | None:
    """The session token *request* carries, or None.  Also a FastAPI dependency.

    While cookies are ``Secure`` only ``__Host-session_token`` counts.  A plain
    ``session_token`` alongside it is never taken as the session: anyone who can set a
    cookie for a sibling subdomain, or on an http:// page of this host, can plant that one,
    and accepting it would sign the victim into the planter's account (session fixation).
    """
    return request.cookies.get(session_cookie_name(secure=is_request_secure())) or None


def require_session_token(request: Request) -> str:
    """`read_session_token` for a route that already needs a signed-in person: 401 without one.

    The route's own ``get_current_user`` dependency normally refuses first, with the same
    answer.
    """
    token = read_session_token(request)
    if token is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return token


def set_session_cookie(
    response: Response, token: str, *, secure: bool, ends_at: datetime | None = None
) -> None:
    """Set the session cookie: for 24 hours, or for a remembered session until its *ends_at*.

    A remembered cookie lives as long as its session can; the server keeps the session's idle
    end, so the cookie needs no renewing while it is used.  ``Path=/`` and no ``Domain`` are
    what the ``__Host-`` name requires; they are spelled out so a change of Starlette's
    defaults cannot make browsers drop the cookie.

    ``SameSite=Lax``, not ``Strict``: a browser leaves a ``Strict`` cookie out of a page it
    opens from a link in a message, another app or another site, so the person signed in
    would be shown the sign-in page.  ``Lax`` still goes with no write another site starts,
    and `mediaman.web.middleware.csrf` refuses those by their Origin besides.
    """
    max_age = SESSION_COOKIE_MAX_AGE
    if ends_at is not None:
        max_age = max(int((ends_at - now_utc()).total_seconds()), 0)
    response.set_cookie(
        session_cookie_name(secure=secure),
        token,
        path="/",
        domain=None,
        httponly=True,
        samesite="lax",
        max_age=max_age,
        secure=secure,
    )


def clear_session_cookie(response: Response, *, secure: bool) -> None:
    """Clear the session cookie under both its names.

    A deletion Set-Cookie matches by (name, domain, path), so the attributes are pinned to
    the ones `set_session_cookie` writes.  Clearing the other name too means signing out
    leaves no session cookie behind after the operator has switched ``Secure`` on or off.
    The ``__Host-`` deletion must itself be
    ``Secure``, or the browser ignores it.
    """
    response.delete_cookie(
        HOST_SESSION_COOKIE, path="/", samesite="strict", secure=True, httponly=True
    )
    response.delete_cookie(
        PLAIN_SESSION_COOKIE, path="/", samesite="strict", secure=secure, httponly=True
    )


#: The known-device cookie's names, prefixed as the session cookie's are and for the same reason:
#: one planted from a sibling subdomain would take the place of the browser's own.
HOST_DEVICE_COOKIE = "__Host-known_device"
PLAIN_DEVICE_COOKIE = "known_device"


def read_device_token(request: Request) -> str | None:
    """The known-device token *request* carries, or None; under the one name, as the session's."""
    name = HOST_DEVICE_COOKIE if is_request_secure() else PLAIN_DEVICE_COOKIE
    return request.cookies.get(name) or None


def set_device_cookie(response: Response, token: str, *, secure: bool, max_age: int) -> None:
    """Set the known-device cookie, with the session cookie's attributes.

    ``Path=/`` is what the ``__Host-`` name requires, and what lets a signed-in page see
    whether the browser has the cookie yet.  Signing out does not clear it.
    """
    response.set_cookie(
        HOST_DEVICE_COOKIE if secure else PLAIN_DEVICE_COOKIE,
        token,
        path="/",
        domain=None,
        httponly=True,
        samesite="strict",
        max_age=max_age,
        secure=secure,
    )


#: The cookie that names a sign-in waiting for its second step. It goes to ``/login`` alone,
#: which rules ``__Host-`` out.
SECURE_STEP_COOKIE = "__Secure-login_step"
PLAIN_STEP_COOKIE = "login_step"


def _step_cookie_name() -> str:
    return SECURE_STEP_COOKIE if is_request_secure() else PLAIN_STEP_COOKIE


def read_step_token(request: Request) -> str | None:
    return request.cookies.get(_step_cookie_name()) or None


def set_step_cookie(response: Response, token: str) -> None:
    """Set the step's cookie, for as long as a step lasts."""
    response.set_cookie(
        _step_cookie_name(),
        token,
        path="/login",
        httponly=True,
        samesite="lax",
        max_age=600,
        secure=is_request_secure(),
    )


def clear_step_cookie(response: Response) -> None:
    response.delete_cookie(
        _step_cookie_name(),
        path="/login",
        httponly=True,
        samesite="lax",
        secure=is_request_secure(),
    )


@lru_cache(maxsize=1)
def _secure_cookie_override() -> str | None:
    """Return the resolved value of ``MEDIAMAN_FORCE_SECURE_COOKIES``.

    Cached at first call: the env var is read once and not re-checked
    on every request.  Tests that mutate the env mid-process must call
    `_secure_cookie_override.cache_clear` to invalidate.

    Returns ``"true"``, ``"false"``, or ``None`` (meaning "not set").
    """
    raw = os.environ.get("MEDIAMAN_FORCE_SECURE_COOKIES", "").strip().lower()
    if raw in ("true", "false"):
        return raw
    return None


def is_request_secure() -> bool:
    """Whether cookies carry ``Secure``: yes unless ``MEDIAMAN_FORCE_SECURE_COOKIES=false``.

    Secure is the default whatever a request looks like, so that a misconfigured reverse
    proxy cannot put a session cookie on plaintext.  The answer is the same for every
    request a process serves, which the session cookie's name relies on (see the module
    docstring).
    """
    return _secure_cookie_override() != "false"


# Startup warning: log once when an operator has explicitly opted out of
# Secure cookies.  This is fine for local dev / loopback but a bad idea
# in any deployment that is reachable over the network — the admin's
# session cookie will travel in plaintext on every request.
if _secure_cookie_override() == "false":
    logger.warning(
        "auth.secure_cookies_disabled — MEDIAMAN_FORCE_SECURE_COOKIES=false; "
        "session cookies will NOT carry the Secure flag.  Only safe for "
        "loopback / development.  Unset the env var to restore the default."
    )
