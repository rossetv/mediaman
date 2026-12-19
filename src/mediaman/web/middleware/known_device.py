"""Give a signed-in browser the known-device cookie it lacks.

The cookie (see `mediaman.domain.auth.known_device`) is set at sign-in.  A browser that
signed in before there was one, or whose cookie ended with a password change it made
itself, would stay unknown until it signed in again; this middleware adds the cookie to
the answer to its next page or poll.

rationale: only where all of these hold.  The request is a GET, so no form's answer
is touched, the sign-in form's least of all.  The session was found valid while this
request was answered: the middleware validates nothing itself, so a request no
session check ran for gets nothing.  And the answer is one no cache may keep, as
`SecurityHeadersMiddleware` marks every answer that is not a static file or a picture
with a cache time of its own; a cookie on an answer a proxy stores would be handed to
whoever is served the copy.  The middleware therefore sits outside that one.

The cookie is an extra: whatever fails while it is made, the answer goes out without it.

Pure ASGI, like every middleware here: the app's response passes through as it is sent.
"""

from __future__ import annotations

import logging

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mediaman.domain.auth.known_device import device_cookie_due, set_known_device
from mediaman.domain.auth.middleware import checked_session_user
from mediaman.platform.db import get_db
from mediaman.web.cookies import read_session_token
from mediaman.web.middleware.viewer_guard import run_session_check

logger = logging.getLogger(__name__)


def _session_lacking_cookie(request: Request) -> str | None:
    """The session token *request* carries, when its browser may still lack the cookie."""
    token = read_session_token(request)
    return token if token and device_cookie_due(request, token) else None


def _set_cookie_header(request: Request, username: str, token: str) -> str | None:
    """The Set-Cookie value for the browser signed in to *username* with *token*, or None when
    it gets none."""
    scratch = Response()
    set_known_device(request, scratch, get_db(), username, token)
    return scratch.headers.get("set-cookie")


async def _add_cookie(request: Request, token: str, headers: MutableHeaders) -> None:
    """Add the cookie to *headers*, the answer's, where the rationale above lets it."""
    username = checked_session_user(request, token)
    if username is None or "no-store" not in headers.get("cache-control", ""):
        return
    # A read of the database: off the event loop.
    header = await run_session_check(_set_cookie_header, request, username, token)
    if header is not None:
        headers.append("set-cookie", header)


class KnownDeviceMiddleware:
    """Add the known-device cookie to the answer to a signed-in browser that lacks it."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "GET":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        try:
            token = _session_lacking_cookie(request)
        # rationale: the cookie is an extra; whatever goes wrong with it, the page is answered.
        except Exception:
            logger.warning("auth.known_device_not_set", exc_info=True)
            token = None
        if token is None:
            await self.app(scope, receive, send)
            return

        async def sending(message: Message) -> None:
            if message["type"] == "http.response.start":
                try:
                    await _add_cookie(request, token, MutableHeaders(scope=message))
                # rationale: as above; the next request tries again.
                except Exception:
                    logger.warning("auth.known_device_not_set", exc_info=True)
            await send(message)

        await self.app(scope, receive, sending)
