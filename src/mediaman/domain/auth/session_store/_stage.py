"""The stage of a session, the passkey of its sign-in, and what a replacing session takes over."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Literal, NamedTuple

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.platform.db.connection import write_transaction

#: ``enrol`` reaches only the page that makes a passkey.
Stage = Literal["full", "enrol"]


class SessionEnded(Exception):
    """The session to be replaced has ended: nothing was changed and none was made."""


class Carried(NamedTuple):
    """What a session that replaces another takes from it, as `create_session`'s arguments."""

    #: The end to keep; None for a fresh one.
    ends_at: datetime | None
    remember: bool
    stage: Stage
    passkey_id: int | None


def stage_of(conn: sqlite3.Connection, token: str) -> str | None:
    """The stored stage of the session of *token*; None when there is none."""
    row = conn.execute(
        "SELECT stage FROM admin_sessions WHERE token_hash = ?", (hash_token(token),)
    ).fetchone()
    return None if row is None else str(row["stage"])


def set_session_passkey(
    conn: sqlite3.Connection, token: str, passkey_id: int, *, only_if_none: bool = False
) -> None:
    """Note that the session of *token* made or used the passkey *passkey_id*.

    With *only_if_none*, a session that has a passkey keeps it.
    """
    with write_transaction(conn):
        conn.execute(
            "UPDATE admin_sessions SET passkey_id = ?"
            " WHERE token_hash = ? AND (passkey_id IS NULL OR NOT ?)",
            (passkey_id, hash_token(token), only_if_none),
        )
