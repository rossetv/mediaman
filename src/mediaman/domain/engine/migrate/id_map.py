"""Which engine row each adopted Sonarr or Radarr record became.

Tables still keyed by arr ids are rebuilt from this map when the engine takes over.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

SERVICES = frozenset({"sonarr", "radarr"})
ARR_KINDS = frozenset({"series", "episode", "movie", "episodefile", "moviefile"})


def record(
    conn: sqlite3.Connection, service: str, arr_kind: str, arr_id: int, engine_id: int
) -> None:
    """Note that the arr record became the engine row, in place of any row it became
    before; joins the caller's transaction."""
    if service not in SERVICES:
        raise ValueError(f"unknown service: {service!r}")
    if arr_kind not in ARR_KINDS:
        raise ValueError(f"unknown arr kind: {arr_kind!r}")
    conn.execute(
        "INSERT OR REPLACE INTO arr_id_map (service, arr_kind, arr_id, engine_id) VALUES (?, ?, ?, ?)",
        (service, arr_kind, arr_id, engine_id),
    )


def forget(conn: sqlite3.Connection, service: str, arr_kind: str, arr_ids: Iterable[int]) -> None:
    """Drop what the arr records were mapped to; joins the caller's transaction."""
    conn.executemany(
        "DELETE FROM arr_id_map WHERE service = ? AND arr_kind = ? AND arr_id = ?",
        [(service, arr_kind, arr_id) for arr_id in arr_ids],
    )


def engine_id(conn: sqlite3.Connection, service: str, arr_kind: str, arr_id: int) -> int | None:
    """The engine row the arr record became, or None when it was never adopted."""
    row = conn.execute(
        "SELECT engine_id FROM arr_id_map WHERE service = ? AND arr_kind = ? AND arr_id = ?",
        (service, arr_kind, arr_id),
    ).fetchone()
    return None if row is None else int(row[0])
