"""Replace ``405 Method-Not-Allowed`` with ``401 Unauthorised`` on the
JSON API to close the pre-auth method-enumeration gap.
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class Obscure405Middleware:
    """Replace 405 Method-Not-Allowed with 401 on auth-gated paths.

    FastAPI checks method-match before dependency resolution, so an
    unauthenticated attacker can tell real endpoints from non-existent
    ones by seeing 401 vs 405 vs 404. That's a free API enumeration
    gift. This middleware normalises: on ``/api/*`` paths, a 405
    becomes a generic 401 with no ``Allow`` header so the method
    surface is not readable pre-auth.

    We deliberately scope this to ``/api/*`` only.  HTML pages at
    ``/login``, ``/watch``, ``/force-password-change`` etc. can
    legitimately return 405 (form misposted with the wrong verb) and
    UX callers / browsers expect that shape — converting to 401 there
    would either trigger a credential prompt or hide a genuine
    misconfiguration.  The HTML surface is also visible to anyone who
    can hit ``/login``, so the enumeration concern only really applies
    to the JSON API.

    If a future endpoint outside ``/api/*`` becomes auth-gated (e.g. a
    new ``/admin/...`` HTML console), update the prefix list here at
    that time.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Convert 405 Method Not Allowed to 401 for ``/api/*`` routes.

        Prevents method enumeration by returning an indistinguishable 401
        response instead of the 405 that would reveal which HTTP methods are
        accepted. Also strips the ``Allow`` header that advertises accepted methods.
        """
        if scope["type"] != "http" or not Request(scope).url.path.startswith("/api/"):
            await self.app(scope, receive, send)
            return
        replaced = False

        async def sending(message: Message) -> None:
            nonlocal replaced
            if message["type"] == "http.response.start" and message["status"] == 405:
                replaced = True
                # Keep the security headers the outer middleware will apply;
                # drop the Allow header that leaked method info.
                answer = Response(
                    content=b'{"detail":"Not authenticated"}',
                    status_code=401,
                    media_type="application/json",
                )
                await answer(scope, receive, send)
            elif not replaced:
                await send(message)

        await self.app(scope, receive, sending)
