"""Which engine row each adopted Sonarr or Radarr record became.

Tables still keyed by arr ids are rebuilt from this map when the engine takes over.
"""

from __future__ import annotations

import sqlite3

SERVICES = frozenset({"sonarr", "radarr"})
ARR_KINDS = frozenset({"series", "episode", "movie", "episodefile", "moviefile"})


def record(
    conn: sqlite3.Connection, service: str, arr_kind: str, arr_id: int, engine_id: int
) -> None:
    """Note that the arr record became the engine row, in place of any row it became
    before, and in place of any other record of the arr's that became that row: one arr
    record per engine row, so a row keyed by the engine's id turns back into one arr id.
    Joins the caller's transaction."""
    if service not in SERVICES:
        raise ValueError(f"unknown service: {service!r}")
    if arr_kind not in ARR_KINDS:
        raise ValueError(f"unknown arr kind: {arr_kind!r}")
    conn.execute(
        "DELETE FROM arr_id_map WHERE service = ? AND arr_kind = ? AND engine_id = ?"
        " AND arr_id != ?",
        (service, arr_kind, engine_id, arr_id),
    )
    conn.execute(
        "INSERT OR REPLACE INTO arr_id_map (service, arr_kind, arr_id, engine_id) VALUES (?, ?, ?, ?)",
        (service, arr_kind, arr_id, engine_id),
    )


# The engine table each child kind maps into; a parent is checked as it is adopted.
_CHILD_TABLES = {
    "episode": "engine_episodes",
    "episodefile": "engine_episode_files",
    "moviefile": "engine_movie_files",
}


def drop_orphans(conn: sqlite3.Connection) -> None:
    """Drop the episode and file rows whose engine row is gone, before a new one can take
    its id; joins the caller's transaction."""
    for kind, table in _CHILD_TABLES.items():
        conn.execute(
            f"DELETE FROM arr_id_map WHERE arr_kind = ? AND engine_id NOT IN (SELECT id FROM {table})",
            (kind,),
        )


def engine_id(conn: sqlite3.Connection, service: str, arr_kind: str, arr_id: int) -> int | None:
    """The engine row the arr record became, or None when it was never adopted."""
    row = conn.execute(
        "SELECT engine_id FROM arr_id_map WHERE service = ? AND arr_kind = ? AND arr_id = ?",
        (service, arr_kind, arr_id),
    ).fetchone()
    return None if row is None else int(row[0])
