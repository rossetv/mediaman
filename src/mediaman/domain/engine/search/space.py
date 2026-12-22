"""How much room a title's releases can have on the disk they land on, for the free-space rule."""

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
    have still to write, or what eviction can make of it where that is more; None when the title
    has no root or the root cannot be read.

    What is still to write is what eviction makes room by; where it cannot be told, or while the
    engine starts, a download counts at its full size.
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
    free = int(stat.f_bavail * stat.f_frsize) - _heading(conn, root)
    return max(free, free + _room_to_make(conn, root))


def _heading(conn: sqlite3.Connection, root: str) -> int:
    """The bytes the downloads heading to *root* have still to take there."""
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
            total += sum(use.left - use.leaving for use in found if not use.passing)
    return total


def _room_to_make(conn: sqlite3.Connection, root: str) -> int:
    """How far eviction can bring the free space of *root*'s disk above what it keeps free
    today, less that amount; 0 while it makes no room there."""
    # The evictor stands on the engine, so it is reached only when asked.
    from mediaman.domain.eviction.config import read_eviction_config
    from mediaman.domain.eviction.disks import library_disks
    from mediaman.domain.eviction.incoming import room_disk
    from mediaman.domain.eviction.line import left_today, reclaimable_by_disk
    from mediaman.domain.eviction.playing import PlayingNow
    from mediaman.shared.time import now_utc

    cfg = read_eviction_config(conn)
    if cfg.mode != "on":
        return 0
    try:
        queue = current.engine().queue()
    except EngineUnavailable:
        return 0
    disk = room_disk(f"{root}/-", library_disks(conn))
    if disk is None:
        return 0
    # The evictor asks Plex what plays before a title goes; this is only how much could.
    nobody = PlayingNow(frozenset(), frozenset(), True)
    [figures] = reclaimable_by_disk(conn, [disk], playing=nobody, queue=queue, cfg=cfg)
    today = left_today(conn, disk.disk_key, cfg, now_utc())
    could = figures.reclaimable_bytes
    return (could if today is None else min(could, today)) - figures.keep_free_bytes


def has_room(free: int | None, size_bytes: int) -> bool:
    """Whether a release of *size_bytes* leaves the free-space margin on a disk with *free*
    left (None: not known, so yes). The decision judges each release alone; a caller taking
    several of one title takes each one's size off *free* as it goes."""
    return free is None or free - size_bytes >= MIN_FREE_AFTER_BYTES
