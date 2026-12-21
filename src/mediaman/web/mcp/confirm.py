"""Two-step actions: a preview hands out a code, and the confirm spends it.

The code is bound to the user, the connection and the action. A confirm reads it first, so a
refusal that comes before the action runs (the state changed, a password is due) leaves it
unspent; ``Preview.take`` spends it, once, at the moment the action will run.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from mediaman.domain.auth.oauth import store
from mediaman.platform.db import get_db
from mediaman.web.mcp.caller import current_caller

INVALID_CODE = "That confirmation code is not valid or has expired. Preview again."


@dataclass(frozen=True)
class Preview:
    """What a preview stored, still unspent."""

    payload: dict[str, Any]
    digest: str
    _conn: sqlite3.Connection
    _code: str
    _action: str

    def take(self) -> None:
        """Spend the code. Raises when it was spent meanwhile, so a code runs one action."""
        caller = current_caller()
        taken = store.confirmation_take(
            self._conn,
            code=self._code,
            connection_id=caller.connection_id,
            user_id=caller.user_id,
            action=self._action,
        )
        if taken is None:
            raise ToolError(INVALID_CODE)


def preview(
    action: str,
    payload: dict[str, Any],
    digest: str,
    *,
    conn: sqlite3.Connection | None = None,
) -> str:
    """Store what a preview showed for the current caller and return the code that confirms it."""
    caller = current_caller()
    return store.confirmation_put(
        conn or get_db(),
        connection_id=caller.connection_id,
        user_id=caller.user_id,
        action=action,
        payload=payload,
        digest=digest,
    )


def confirm(action: str, code: str, *, conn: sqlite3.Connection | None = None) -> Preview:
    """The unspent preview behind *code*; raises when it is spent, expired or not the caller's."""
    caller = current_caller()
    db = conn or get_db()
    found = store.confirmation_peek(
        db,
        code=code,
        connection_id=caller.connection_id,
        user_id=caller.user_id,
        action=action,
    )
    if found is None:
        raise ToolError(INVALID_CODE)
    return Preview(found.payload, found.digest, db, code, action)
