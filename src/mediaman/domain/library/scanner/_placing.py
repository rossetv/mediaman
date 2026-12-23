"""Where mediaman has the files Plex lists, for what a scan stores.

Plex may keep a library at another path than mediaman does. Its paths are mapped as they are
read, so that every stored path is mediaman's own, and what is stored already is moved along
whenever the way they are mapped changes: keeps and watches are found by path.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Any, cast

from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import plex_paths
from mediaman.domain.library.metadata._plex_types import PlexMovieItem, PlexSeasonItem
from mediaman.domain.library.scanner.repository.media_items import HISTORY_UNREAD_KEY
from mediaman.shared.time import now_iso

# Every column that holds the paths of library files, as one path or in JSON.
_PATH_COLUMNS = {
    "media_items": ("file_path", "tracked_files", "episode_keys"),
    "pruned_keeps": ("file_path", "tracked_files"),
    "pruned_show_seasons": ("file_path", "tracked_files"),
    "pruned_watches": ("file_path", "tracked_files"),
    "pruned_progress": ("file_path", "episode_path"),
    "scheduled_actions": ("removed_files",),
    "delete_intents": ("files",),
}


def placed_item[Item: (PlexMovieItem, PlexSeasonItem)](mapper: PathMapper, item: Item) -> Item:
    """*item*, as Plex lists it, with every path where mediaman has the file; one that cannot be
    placed stays Plex's own."""
    out: dict[str, Any] = dict(item)
    out["file_path"] = plex_paths.placed(mapper, out.get("file_path") or "")
    for files in ("tracked_files", "episodes"):
        if out.get(files):
            out[files] = [{**f, "path": plex_paths.placed(mapper, f["path"])} for f in out[files]]
    return cast(Item, out)


def _moved(value: object, move: Callable[[str], str]) -> object:
    """*value*, read from JSON, with each path in it moved, the keys that are paths too."""
    if isinstance(value, str):
        return move(value) if value.startswith("/") else value
    if isinstance(value, list):
        return [_moved(one, move) for one in value]
    if isinstance(value, dict):
        return {_moved(key, move): _moved(one, move) for key, one in value.items()}
    return value


def _moved_text(text: str, move: Callable[[str], str]) -> str:
    if not text.startswith(("[", "{")):
        return move(text) if text else text
    try:
        before = json.loads(text)
    except ValueError:
        return text
    after = _moved(before, move)
    return text if after == before else json.dumps(after)


def _move_column(
    conn: sqlite3.Connection, table: str, column: str, move: Callable[[str], str], where: str = "1"
) -> None:
    # rationale: the names and the condition are the constants of this module, never a value.
    rows = conn.execute(  # nosec B608
        f"SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL AND {where}"
    )
    changed = [(new, row[0]) for row in rows if (new := _moved_text(row[1], move)) != row[1]]
    conn.executemany(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", changed)  # nosec B608


def move_stored_paths(conn: sqlite3.Connection) -> bool:
    """Move every stored path to where mediaman has the file now, and say whether the way they
    are mapped had changed. No commit."""
    now = plex_paths.rules(conn)
    if now == plex_paths.stored_by(conn):
        return False
    move = plex_paths.stored_mapper(conn)
    for table, columns in _PATH_COLUMNS.items():
        for column in columns:
            _move_column(conn, table, column, move)
    _move_column(conn, "eviction_meta", "value", move, f"key = '{HISTORY_UNREAD_KEY}'")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (plex_paths.STORED_BY_KEY, json.dumps(now), now_iso()),
    )
    return True
