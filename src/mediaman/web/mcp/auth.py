"""The bearer wrapper around ``/mcp``: a token in, a caller out, or a refusal."""

from __future__ import annotations

import logging
from collections.abc import Callable
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from mediaman.domain.auth.oauth import provider, store
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit.ip_resolver import get_client_ip
from mediaman.platform.rate_limit.limiters import RateLimiter
from mediaman.web.mcp.caller import McpCaller, reset_caller, set_caller

logger = logging.getLogger(__name__)

# Module-level: a per-request limiter would forget what it counted. A tool call is about three
# HTTP requests, and Claude's servers share few addresses, so the address cap sits well above
# the per-connection one.
_IP_LIMITER = RateLimiter(max_attempts=6000, window_seconds=60, key="ip")
_CONNECTION_LIMITER = RateLimiter(max_attempts=600, window_seconds=60, key="actor")

_TOKEN_MAX = 512


def configured_base() -> str:
    """The public base URL where the feature is on, else "" (the feature is then off)."""
    try:
        return provider.oauth_base_url(get_db()) or ""
    except RuntimeError:
        return ""


def _host_of(base: str) -> str:
    return urlsplit(base).netloc.lower().removesuffix(":443")


def _presented(request: Request) -> bool:
    """Whether the request offered a bearer token at all, usable or not."""
    return request.headers.get("authorization", "").partition(" ")[0].lower() == "bearer"


def _bearer(request: Request) -> str | None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or len(token) > _TOKEN_MAX:
        return None
    return token


class BearerWrapper:
    """Serve *app* at ``/mcp`` to callers who hold a live access token.

    Everything the caller is, role included, is read from the database for each request; the
    client sends nothing but the token.
    """

    def __init__(self, app: ASGIApp, *, available: Callable[[], bool] = lambda: True) -> None:
        self._app = app
        self._available = available

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        request = Request(scope)
        base = configured_base()
        if not base:
            await JSONResponse({"detail": "Not Found"}, status_code=404)(scope, receive, send)
            return
        if not self._available():
            await JSONResponse({"error": "mcp_unavailable"}, status_code=503)(scope, receive, send)
            return
        if request.headers.get("host", "").lower().removesuffix(":443") != _host_of(base):
            await JSONResponse({"error": "invalid_host"}, status_code=421)(scope, receive, send)
            return
        if not _IP_LIMITER.check(get_client_ip(request)):
            await _too_many(_IP_LIMITER, get_client_ip(request))(scope, receive, send)
            return
        token = _bearer(request)
        conn = get_db()
        found = store.connection_for_token(conn, token) if token else None
        if found is None:
            challenge = (
                f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource/mcp"'
            )
            if _presented(request):
                challenge += ', error="invalid_token"'
            response = JSONResponse(
                {"error": "invalid_token"},
                status_code=401,
                headers={"WWW-Authenticate": challenge},
            )
            await response(scope, receive, send)
            return
        key = str(found.connection_id)
        if not _CONNECTION_LIMITER.check(key):
            await _too_many(_CONNECTION_LIMITER, key)(scope, receive, send)
            return
        store.touch(conn, found.connection_id)
        caller = McpCaller(
            user_id=found.user_id,
            username=found.username,
            role=found.role,
            connection_id=found.connection_id,
            client_name=found.display_name,
            public_id=found.public_id,
        )
        # The sub-app serves its one endpoint at "/".
        inner = {**scope, "path": "/", "raw_path": b"/"}
        marker = set_caller(caller)
        try:
            await self._app(inner, receive, send)
        finally:
            reset_caller(marker)


def _too_many(limiter: RateLimiter, key: str) -> JSONResponse:
    """A 429 whose body is a JSON-RPC error, so the client can show its message."""
    wait = limiter.retry_after(key)
    return JSONResponse(
        {
            "jsonrpc": "2.0",
            "id": None,
            "error": {
                "code": -32000,
                "message": f"Too many requests. Try again in {wait} seconds.",
            },
        },
        status_code=429,
        headers={"Retry-After": str(wait)},
    )
