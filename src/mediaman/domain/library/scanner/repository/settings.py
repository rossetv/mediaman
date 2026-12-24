"""SQL operations for reading scanner settings from the `settings` table."""

from __future__ import annotations

import sqlite3


def read_setting(conn: sqlite3.Connection, key: str) -> str | None:
    """Return the raw ``settings.value`` for *key*, or ``None`` if absent.

    The single repository entry point for
    ``SELECT value FROM settings WHERE key=?`` reads (the repository owns
    the SQL). The value is returned verbatim (no JSON / bool coercion);
    callers parse it for their own needs. A missing row and a row with a
    SQL ``NULL`` value both yield ``None``.
    """
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    value = row["value"]
    return None if value is None else str(value)


# Temporary, until the last caller has moved.
def read_delete_allowed_roots_setting(conn: sqlite3.Connection, quiet: bool = False) -> list[str]:
    from mediaman.platform.storage import configured_delete_roots

    return configured_delete_roots()
