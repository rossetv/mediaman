"""How much may be downloaded to replace files nobody asked to have replaced, whether the
sweep, the feed or a retry of a failed download found the release.

What a person asks for, and what brings a missing episode or movie, is never held back.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta

from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.live.reads import landing_by_disk
from mediaman.domain.engine.search.space import free_bytes_for, has_room
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.disks import library_disks
from mediaman.domain.eviction.incoming import _by_path

GB = 1024**3
#: With no bound, one day's upgrades were enough to fill a library disk within a week.
UPGRADE_BYTES_A_DAY = 100 * GB
#: The download client's priority for an upgrade nobody asked for; it also marks the grab,
#: so that what was sent can be counted.
UNASKED_UPGRADE_PRIORITY = -50


def _sent(conn: sqlite3.Connection, now: datetime) -> tuple[int, int]:
    """The number and bytes of the upgrades nobody asked for that were sent in the last 24
    hours, leaving out those that failed or were cancelled."""
    count, size = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM engine_grabs"
        " WHERE origin = 'upgrade' AND priority = ? AND state NOT IN ('failed', 'cancelled')"
        " AND created_at > ?",
        (UNASKED_UPGRADE_PRIORITY, (now - timedelta(hours=24)).isoformat()),
    ).fetchone()
    return int(count), int(size)


def used_up(conn: sqlite3.Connection, now: datetime) -> bool:
    return _sent(conn, now)[1] >= UPGRADE_BYTES_A_DAY


def held_back(conn: sqlite3.Connection, unit: Unit, size: int, now: datetime) -> str | None:
    """Why an upgrade of *size* bytes for *unit* is not to be sent now, or None when it may."""
    count, sent = _sent(conn, now)
    # The first of a day goes whatever its size, or a very large movie would never be upgraded.
    if count and sent + size > UPGRADE_BYTES_A_DAY:
        return "the day's amount for upgrades does not cover it"
    if not _leaves_free_space(conn, unit, size):
        return "it would leave the disk too little free space"
    return None


def _leaves_free_space(conn: sqlite3.Connection, unit: Unit, size: int) -> bool:
    """Whether *size* more bytes, with all downloads under way, leave the title's disk what
    eviction keeps free, so that an upgrade never has a title evicted for it."""
    cfg = read_eviction_config(conn)
    if cfg.mode != "on":
        return has_room(free_bytes_for(conn, unit), size)
    table = "engine_movies" if unit.kind == "movie" else "engine_series"
    row = conn.execute(
        f"SELECT r.path, t.path FROM {table} t JOIN engine_root_folders r"
        " ON r.id = t.root_folder_id WHERE t.id = ?",
        (unit.title_id,),
    ).fetchone()
    disks = library_disks(conn)
    disk = None if row is None else _by_path(os.path.join(row[0], row[1]), disks)
    if disk is None or not disk.trusted:
        free = free_bytes_for(conn, unit)
    else:
        # Movies and shows can share a disk, so what heads to any of its folders counts.
        free = disk.free_bytes - sum(
            landing.bytes
            for landings in landing_by_disk(conn).values()
            for landing in landings
            if _by_path(landing.folder, disks) == disk
        )
    return free is None or free - size >= cfg.keep_free_gb * GB
