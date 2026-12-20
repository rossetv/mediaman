"""The bearer wrapper around ``/mcp``: a token in, a caller out, or a refusal."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from mediaman.domain.auth.oauth import store
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit.ip_resolver import get_client_ip
from mediaman.platform.rate_limit.limiters import RateLimiter
from mediaman.shared.settings_reader import get_string_setting
from mediaman.web.mcp.caller import McpCaller, reset_caller, set_caller

logger = logging.getLogger(__name__)

# Module-level: a per-request limiter would forget what it counted.
_IP_LIMITER = RateLimiter(max_attempts=2000, window_seconds=60, key="ip")
_CONNECTION_LIMITER = RateLimiter(max_attempts=120, window_seconds=60, key="actor")

_TOKEN_MAX = 512


def configured_base() -> str:
    """The public base URL when it is https, else "" (the feature is then off)."""
    try:
        parts = urlsplit((get_string_setting(get_db(), "base_url") or "").strip())
    except (ValueError, RuntimeError):
        return ""
    if parts.scheme != "https" or not parts.hostname:
        return ""
    return f"https://{parts.netloc.rpartition('@')[2]}{parts.path}".rstrip("/")


def _host_of(base: str) -> str:
    return urlsplit(base).netloc.lower().removesuffix(":443")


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

    def __init__(
        self,
        app: ASGIApp,
        *,
        db: Callable[[], sqlite3.Connection] = get_db,
        base_url: Callable[[], str] = configured_base,
        available: Callable[[], bool] = lambda: True,
    ) -> None:
        self._app = app
        self._db = db
        self._base_url = base_url
        self._available = available

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        request = Request(scope)
        base = self._base_url()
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
        conn = self._db()
        found = store.connection_for_token(conn, token) if token else None
        if found is None:
            challenge = (
                f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource/mcp"'
            )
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
    return JSONResponse(
        {"error": "rate_limited"},
        status_code=429,
        headers={"Retry-After": str(limiter.retry_after(key))},
    )
