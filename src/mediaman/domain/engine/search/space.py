"""How much room is left on the disk a title's releases land on, for the free-space rule."""

from __future__ import annotations

import os
import sqlite3

from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
from mediaman.domain.engine.decide.types import Unit

_TABLES = {"movie": "engine_movies", "tv": "engine_series"}


def free_bytes_for(conn: sqlite3.Connection, unit: Unit) -> int | None:
    """What is free on the title's library root, less what the downloads already heading to
    that root will still take; None when the title has no root or the root cannot be read.

    Disks are told apart by library root and not by device: inside the container every mount
    reports the same device. The store keeps no progress for a download, so a grab counts at its
    full size, which can only make the answer lower than the truth.
    """
    table = _TABLES[unit.kind]
    row = conn.execute(
        f"SELECT r.id, r.path FROM {table} t JOIN engine_root_folders r ON r.id = t.root_folder_id"
        " WHERE t.id = ?",
        (unit.title_id,),
    ).fetchone()
    if row is None:
        return None
    try:
        stat = os.statvfs(row["path"])
    except OSError:
        return None
    heading = conn.execute(
        "SELECT COALESCE(SUM(g.size_bytes), 0) FROM engine_grabs g WHERE g.id IN"
        " (SELECT grab_id FROM engine_grab_items WHERE active = 1) AND"
        " ((g.kind = 'movie' AND g.title_id IN"
        "   (SELECT id FROM engine_movies WHERE root_folder_id = ?))"
        " OR (g.kind = 'tv' AND g.title_id IN"
        "   (SELECT id FROM engine_series WHERE root_folder_id = ?)))",
        (row["id"], row["id"]),
    ).fetchone()[0]
    return int(stat.f_bavail * stat.f_frsize - heading)


def has_room(free: int | None, size_bytes: int) -> bool:
    """Whether a release of *size_bytes* leaves the free-space margin on a disk with *free*
    left (None: not known, so yes). The decision judges each release alone; a caller taking
    several of one title takes each one's size off *free* as it goes."""
    return free is None or free - size_bytes >= MIN_FREE_AFTER_BYTES
