"""How much room is left on the disk a title's releases land on, for the free-space rule."""

from __future__ import annotations

import os
import sqlite3

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable
from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.live import reads

_TABLES = {"movie": "engine_movies", "tv": "engine_series"}


def free_bytes_for(conn: sqlite3.Connection, unit: Unit) -> int | None:
    """What is free on the title's library root, less what the downloads heading to that root
    have still to write; None when the title has no root or the root cannot be read.

    Where what is still to write cannot be told, or while the engine starts, a download counts
    at its full size.
    """
    table = _TABLES[unit.kind]
    row = conn.execute(
        f"SELECT r.path FROM {table} t JOIN engine_root_folders r ON r.id = t.root_folder_id"
        " WHERE t.id = ?",
        (unit.title_id,),
    ).fetchone()
    if row is None:
        return None
    root = str(row["path"])
    try:
        stat = os.statvfs(root)
    except OSError:
        return None
    return int(stat.f_bavail * stat.f_frsize) - _heading(conn, root)


def _heading(conn: sqlite3.Connection, root: str) -> int:
    """The bytes the downloads heading to *root* have still to take there. What one is to give
    back is taken off its own need alone: until it is gone it is not free."""
    landings = reads.landing_by_disk(conn).get(root, ())
    try:
        uses = current.engine().still_to_write() if landings else {}
    except EngineUnavailable:
        return sum(landing.bytes for landing in landings)
    total = 0
    for landing in landings:
        found = uses.get(landing.ref, ())
        if found is None:
            total += landing.bytes
        else:
            total += sum(max(use.left - use.leaving, 0) for use in found if not use.passing)
    return total


def has_room(free: int | None, size_bytes: int) -> bool:
    """Whether a release of *size_bytes* leaves the free-space margin on a disk with *free*
    left (None: not known, so yes). The decision judges each release alone; a caller taking
    several of one title takes each one's size off *free* as it goes."""
    return free is None or free - size_bytes >= MIN_FREE_AFTER_BYTES
