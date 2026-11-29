"""The base of a middleware that may answer a request itself before the app sees it.

Pure ASGI: a response from the app passes through untouched, as it is sent, so a body
that breaks off part way reaches the client broken off.
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send


class AnswerFirstMiddleware:
    """Ask ``answer`` of each HTTP request: its response goes in place of the app's."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        answer = await self.answer(Request(scope, receive))
        if answer is None:
            await self.app(scope, receive, send)
        else:
            await answer(scope, receive, send)

    async def answer(self, request: Request) -> Response | None:
        """The response to give in place of the app's, or None to let the app answer."""
        raise NotImplementedError
