"""History rows for what Claude does, under the user's name and marked as done through Claude."""

from __future__ import annotations

import sqlite3

from mediaman.shared.audit import log_audit, security_event
from mediaman.web.mcp.caller import McpCaller


def via_claude(caller: McpCaller) -> str:
    return f"via Claude ({caller.client_name})"


def mcp_audit(
    conn: sqlite3.Connection, caller: McpCaller, action: str, media_item_id: str, detail: str
) -> int:
    """Write an audit row for *caller*'s action; the caller commits, as ``log_audit`` leaves it."""
    return log_audit(
        conn, media_item_id, action, f"{via_claude(caller)}: {detail}", actor=caller.username
    )


def mcp_play_event(conn: sqlite3.Connection, caller: McpCaller, *, title: str, device: str) -> None:
    """Record that *caller* started *title* on a TV; History shows it as ``mcp.play``."""
    security_event(
        conn,
        event="mcp.play",
        actor=caller.username,
        detail={"via": via_claude(caller), "title": title, "device": device},
    )
