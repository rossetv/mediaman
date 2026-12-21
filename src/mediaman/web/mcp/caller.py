"""Who a tool call runs as: set per request by the bearer wrapper, never by the client."""

from __future__ import annotations

import contextvars
from dataclasses import dataclass


@dataclass(frozen=True)
class McpCaller:
    """The user behind one MCP call, with the role read fresh for it."""

    user_id: int
    username: str
    role: str
    connection_id: int
    client_name: str
    public_id: str = ""
    """The connection's public id, for links such as the password re-entry page."""


_caller: contextvars.ContextVar[McpCaller | None] = contextvars.ContextVar(
    "mcp_caller", default=None
)


def set_caller(caller: McpCaller) -> contextvars.Token[McpCaller | None]:
    return _caller.set(caller)


def reset_caller(token: contextvars.Token[McpCaller | None]) -> None:
    _caller.reset(token)


def current_caller() -> McpCaller:
    """The caller of this call; raises when none is set, so that nothing runs as nobody."""
    caller = _caller.get()
    if caller is None:
        raise RuntimeError("no MCP caller is set")
    return caller
