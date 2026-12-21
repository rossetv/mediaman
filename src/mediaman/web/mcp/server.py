"""Mount the MCP server at ``/mcp`` and run its session manager with the app.

The server is built, and its libraries loaded, on the first request that holds a valid
bearer token, so an install that never connects Claude never pays for them.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

import anyio.to_thread
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from mediaman.web.mcp.auth import BearerWrapper

if TYPE_CHECKING:
    from fastapi import FastAPI
    from starlette.applications import Starlette

logger = logging.getLogger(__name__)


async def _unavailable(scope: Scope, receive: Receive, send: Send) -> None:
    await JSONResponse({"error": "mcp_unavailable"}, status_code=503)(scope, receive, send)


class _Mcp:
    """The MCP app of one FastAPI app, built and started by the first call it serves.

    The session manager runs in a task of its own: it holds a task group, which must be
    entered and left by the same task, and a request's task ends with the request.
    """

    def __init__(self) -> None:
        self.sub: Starlette | None = None
        self._settled = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def serve(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._task is None:
            # A fresh context: the task outlives this request and must not hold its caller.
            self._task = asyncio.create_task(self._run(), context=contextvars.Context())
        await self._settled.wait()
        await (self.sub or _unavailable)(scope, receive, send)

    async def _run(self) -> None:
        """A failure here is logged and leaves /mcp at 503; the rest of the app is unharmed."""
        try:
            from mediaman.web.mcp.build import build_app

            # Off the event loop: the imports and tool registration take long enough to stall it.
            sub = await anyio.to_thread.run_sync(build_app)
            async with sub.router.lifespan_context(sub):
                self.sub = sub
                self._settled.set()
                await self._stop.wait()
        except Exception:  # rationale: /mcp alone goes down; the rest of the app must still run
            logger.exception("MCP server could not run; /mcp is disabled")
        finally:
            self.sub = None
            self._settled.set()

    async def close(self) -> None:
        if self._task is not None:
            self._stop.set()
            await self._task


def mount(app: FastAPI) -> None:
    """Serve ``/mcp`` on *app*.

    It is a route and not a mount, so that a POST to ``/mcp`` is not redirected to ``/mcp/``.
    """
    mcp = _Mcp()
    app.state.mcp = mcp
    app.add_route("/mcp", BearerWrapper(mcp.serve), include_in_schema=False)  # type: ignore[arg-type]


async def start(app: FastAPI) -> AsyncExitStack:
    """The stack that stops the session manager, if a request has started it by then."""
    stack = AsyncExitStack()
    mcp: _Mcp | None = getattr(app.state, "mcp", None)
    if mcp is not None:
        stack.push_async_callback(mcp.close)
    return stack
