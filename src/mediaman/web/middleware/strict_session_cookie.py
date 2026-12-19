"""Set again, as ``SameSite=Lax``, the cookie of a session that was issued a ``Strict`` one.

A browser keeps a cookie's ``SameSite`` until the cookie is set again, and leaves a
``Strict`` one out of any page opened from a link outside the site, which shows the person
signed in the sign-in page.  Such a cookie lasts as long as its session, a remembered one
for months, so each page the session opens from inside the site carries the cookie anew,
with the token and the end it has.

Pure ASGI, like every middleware here: the app's response passes through as it is sent.
"""

from __future__ import annotations

from datetime import datetime

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mediaman.web.cookies import (
    is_request_secure,
    read_session_token,
    session_cookie_name,
    set_session_cookie,
)
from mediaman.web.middleware.viewer_guard import run_session_check


def _strict_cookie_ends(token: str) -> datetime | None:
    """`strict_cookie_ends` for *token*, or None while there is no database to ask."""
    from mediaman.domain.auth.session_store import strict_cookie_ends
    from mediaman.platform.db import get_db

    try:
        conn = get_db()
    except RuntimeError:
        return None
    return strict_cookie_ends(conn, token)


class StrictSessionCookieMiddleware:
    """Add the session cookie to a page answered to a session whose browser holds a
    ``Strict`` one.

    It sits outside `ViewerGuardMiddleware`, which says whose session the request is.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "GET":
            await self.app(scope, receive, send)
            return

        async def sending(message: Message) -> None:
            if message["type"] == "http.response.start":
                await _renew(scope, message)
            await send(message)

        await self.app(scope, receive, sending)


async def _renew(scope: Scope, message: Message) -> None:
    """Add the cookie to *message*, the start of a page's answer, when its session needs it."""
    if message["status"] != 200 or "username" not in scope.get("state", {}):
        return
    headers = MutableHeaders(scope=message)
    if not headers.get("content-type", "").startswith("text/html"):
        return
    # A cookie on an answer a cache may keep would be handed to whoever is served the copy.
    # An answer with no Cache-Control of its own is made no-store by SecurityHeaders, outside.
    cache = headers.get("cache-control")
    if cache is not None and "no-store" not in cache:
        return
    request = Request(scope)
    token = read_session_token(request)
    if token is None:
        return
    secure = is_request_secure(request)
    name = session_cookie_name(secure=secure)
    # An answer that sets or clears the cookie itself has the last word on it.
    if any(value.startswith(f"{name}=") for value in headers.getlist("set-cookie")):
        return
    ends = await run_session_check(_strict_cookie_ends, token)
    if ends is None:
        return
    scratch = Response()
    set_session_cookie(scratch, token, secure=secure, ends_at=ends)
    headers.append("set-cookie", scratch.headers["set-cookie"])
