"""Build the MCP server, mount it at ``/mcp`` and run its session manager with the app."""

from __future__ import annotations

import logging
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import Tool
from starlette.applications import Starlette
from starlette.responses import JSONResponse

from mediaman.web.mcp import registry
from mediaman.web.mcp.auth import BearerWrapper
from mediaman.web.mcp.caller import current_caller
from mediaman.web.mcp.tools import load_all

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)


class _RoleServer(MCPServer):
    """An MCP server that lists a tool only to a caller whose role may call it."""

    async def list_tools(self) -> list[Tool]:
        is_admin = current_caller().role == "admin"
        tools = await super().list_tools()
        return [t for t in tools if is_admin or registry.TOOLS[t.name].role == "any"]


def build_app() -> Starlette:
    """The streamable-HTTP app for every registered tool, stateless and answering in JSON."""
    load_all()
    server = _RoleServer(name="mediaman")
    for spec in registry.TOOLS.values():
        server.add_tool(
            spec.handler,
            name=spec.name,
            description=spec.description,
            annotations=spec.annotations,
        )
    # The Host is checked per request against the configured base URL by the bearer wrapper.
    return server.streamable_http_app(
        stateless_http=True,
        streamable_http_path="/",
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


async def _unavailable(scope, receive, send):  # type: ignore[no-untyped-def]
    await JSONResponse({"error": "mcp_unavailable"}, status_code=503)(scope, receive, send)


def mount(app: FastAPI) -> None:
    """Serve ``/mcp`` on *app*; a failure here turns only ``/mcp`` off.

    It is a route and not a mount, so that a POST to ``/mcp`` is not redirected to ``/mcp/``.
    """
    app.state.mcp_ready = False
    try:
        sub: Starlette | None = build_app()
    except Exception:  # rationale: /mcp alone goes down; the rest of the app must still start
        logger.exception("MCP server could not be built; /mcp is disabled")
        sub = None
    app.state.mcp_app = sub
    inner = sub if sub is not None else _unavailable
    app.add_route(
        "/mcp",
        BearerWrapper(inner, available=lambda: bool(app.state.mcp_ready)),  # type: ignore[arg-type]
        include_in_schema=False,
    )


async def start(app: FastAPI) -> AsyncExitStack:
    """Run the session manager; the stack closes it. A failure is logged and leaves /mcp at 503."""
    stack = AsyncExitStack()
    sub: Starlette | None = getattr(app.state, "mcp_app", None)
    if sub is None:
        return stack
    try:
        await stack.enter_async_context(sub.router.lifespan_context(sub))
    except Exception:  # rationale: /mcp alone goes down; the rest of the app must still start
        logger.exception("MCP session manager failed to start; /mcp is disabled")
        return stack
    app.state.mcp_ready = True
    return stack
