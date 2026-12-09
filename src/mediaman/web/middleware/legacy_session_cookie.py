"""Expire the plain ``session_token`` cookie wherever cookies are ``Secure``.

While cookies are ``Secure`` the session lives in ``__Host-session_token`` alone (see
`mediaman.web.cookies`).  A plain ``session_token`` a browser still sends is either the
cookie every session had before the prefix, or one planted by a sibling subdomain or an
http:// page of this host.  It is never read as the session; this middleware adds an
expiring Set-Cookie for it to the response, so the browser stops sending it.

rationale: expiring it, not reading it once and swapping it for a ``__Host-`` cookie,
is what closes cookie tossing: a fallback that honoured the old name would sign a victim
into whatever account a planted cookie belongs to.  The cost is that everyone signs in
again once after the upgrade.

Pure ASGI, like every middleware here: the app's response passes through as it is sent.
"""

from __future__ import annotations

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mediaman.web.cookies import (
    PLAIN_SESSION_COOKIE,
    carries_unused_plain_cookie,
    expire_plain_session_cookie,
)


def _expiring_header() -> str:
    """The Set-Cookie value that expires the plain cookie, as `expire_plain_session_cookie`
    writes it."""
    scratch = Response()
    expire_plain_session_cookie(scratch)
    return scratch.headers["set-cookie"]


# rationale: built once, so its ``expires=`` is the process's start time; that is always past
# and ``Max-Age=0`` wins anyway, so the header expires the cookie whenever it is sent.
_EXPIRING_HEADER = _expiring_header()


class LegacySessionCookieMiddleware:
    """Add an expiring Set-Cookie for a plain ``session_token`` cookies being ``Secure`` makes
    unusable."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not carries_unused_plain_cookie(Request(scope)):
            await self.app(scope, receive, send)
            return

        async def sending(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                # A response that clears the session cookie (sign-out) expires it already.
                already = any(
                    value.startswith(f"{PLAIN_SESSION_COOKIE}=")
                    for value in headers.getlist("set-cookie")
                )
                if not already:
                    headers.append("set-cookie", _EXPIRING_HEADER)
            await send(message)

        await self.app(scope, receive, sending)
