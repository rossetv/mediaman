"""History rows for what Claude does, under the user's name and marked as done through Claude."""

from __future__ import annotations

import sqlite3

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.shared.audit import log_audit, security_event
from mediaman.web.mcp.caller import McpCaller

_VIA_NAME_MAX = 60


def via_claude(caller: McpCaller) -> str:
    """How *caller*'s client is named in history lines and logs, as ``via Claude (<name>)``.

    The name is the client's own choice, so it is flattened to one line, cut short and kept free
    of the brackets that tag a history line (``[rk:…]``), so it cannot forge or change one.
    """
    words = [_sanitise_log_field(word, _VIA_NAME_MAX) for word in caller.client_name.split()]
    name = " ".join(words)[:_VIA_NAME_MAX].translate({ord("["): None, ord("]"): None})
    return f"via Claude ({name or 'unnamed client'})"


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
