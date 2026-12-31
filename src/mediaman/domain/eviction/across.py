"""Which of several disks gives up titles for a title that none of them has room for."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.disks import library_disks
from mediaman.domain.eviction.line import left_today, reclaimable_by_disk
from mediaman.domain.eviction.playing import playing_now
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.time import now_utc

if TYPE_CHECKING:
    from mediaman.domain.engine.library import places


def gives_up(
    conn: sqlite3.Connection, disks: Sequence[places.Disk], size: int
) -> places.Disk | None:
    """The one of *disks* to make room for *size* bytes on: the one whose titles that have to go
    have been untouched longest. None where no disk's line, within its daily limit, covers it.

    An estimate, which the evictor asks again before anything goes: Plex is not asked what
    plays on it.
    """
    # Imported here: what this reads through leads back to the search queue.
    from mediaman.domain.engine.search.space import Rooms

    cfg = read_eviction_config(conn)
    if cfg.mode != "on" or library_still_in_arr():
        return None
    by_id = {disk.id: disk for disk in disks}
    mine = [d for d in library_disks(conn) if d.disk_id in by_id and d.trusted and not d.pooled]
    if not mine:
        return None
    try:
        queue = current.engine().queue()
    except EngineUnavailable:
        queue = None
    now = now_utc()
    rooms = Rooms(conn)
    found: list[tuple[datetime, int, places.Disk]] = []
    for figures in reclaimable_by_disk(
        conn, mine, playing=playing_now(conn, lambda: ()), queue=queue, cfg=cfg, now=now
    ):
        disk = by_id[figures.disk.disk_id or 0]
        spare = rooms.free_in(disk.roots[0].path)
        if figures.held_by or spare is None:
            continue
        short = size + figures.keep_free_bytes - spare - figures.leaving_bytes
        if short <= 0:
            return disk
        total = 0
        touched: list[datetime] = []
        for title in figures.line:
            if total >= short:
                break
            if title.evictable and title.untouched_at is not None:
                total += title.size_bytes
                touched.append(title.untouched_at)
        left = left_today(conn, figures.disk.disk_key, cfg, now)
        if total >= short and (left is None or total <= left):
            found.append((max(touched), disk.id, disk))
    return min(found)[2] if found else None
