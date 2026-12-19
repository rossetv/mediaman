"""Log how long each request took: one line of method, path, status, milliseconds and client address.

Pure ASGI. The time runs until the app returns, so a streamed answer counts in full.
Only the path is logged, never the query, encoded again so that no line break in it can
start a line of its own, and a credential in it is masked as in uvicorn's access log.
"""

from __future__ import annotations

import logging
from time import perf_counter
from urllib.parse import quote

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mediaman.platform.rate_limit.ip_resolver import get_client_ip
from mediaman.shared.scrub_filter import AccessLogFilter, is_routine_request

logger = logging.getLogger(__name__)
logger.addFilter(AccessLogFilter())

_SLOW_SECONDS = 1.0


class RequestTimingMiddleware:
    """Log each HTTP request's method, path, status and duration."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # An app that raises before it answers is answered 500 by Starlette, outside here.
        status = 500

        async def send_noting_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        start = perf_counter()
        try:
            await self.app(scope, receive, send_noting_status)
        finally:
            seconds = perf_counter() - start
            # The decoded path, as routed, so that an encoded spelling of a credential is masked.
            path = quote(scope["path"], safe="/:@!$&'()*+,;=~")
            try:
                client = get_client_ip(Request(scope), quiet=True)
            except Exception:
                client = "unknown"
            routine = seconds < _SLOW_SECONDS and is_routine_request(scope["method"], path, status)
            logger.log(
                logging.DEBUG if routine else logging.INFO,
                "%s %s %d %dms %s",
                scope["method"],
                path,
                status,
                round(seconds * 1000),
                client,
            )
