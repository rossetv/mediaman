"""Answer a press that failed with 500 where a route said 502 or 504."""

from __future__ import annotations

from starlette.types import ASGIApp, Message, Receive, Scope, Send


class OwnFailureMiddleware:
    """Turn a 502 or 504 into a 500 for every method that changes something.

    A proxy in front of the site takes either as a server that is down, and puts a page of its
    own in place of the body: the reason a route gives a person never reaches them. A read keeps
    its status, as what loads by itself tries again by it.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return

        async def sending(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] in (502, 504):
                message = {**message, "status": 500}
            await send(message)

        await self.app(scope, receive, sending)
