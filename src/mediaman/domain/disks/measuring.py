"""When a disk's speed is measured again, and measuring it."""

from __future__ import annotations

import logging
import shutil
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta

from mediaman.domain.disks import faults
from mediaman.domain.engine.library import places, presence
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.platform.db import write_transaction
from mediaman.platform.storage import speed
from mediaman.shared.time import now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

_GB = 1024**3
# Free room a test asks for beyond what is to be kept free.
_ROOM = 5 * _GB
_DUE = timedelta(days=7)
# From this age on the night is not waited for.
_OVERDUE = timedelta(days=10)
_NIGHT = range(2, 6)
_RETRY = timedelta(days=1)

# Disks whose last test failed, and when.
_failed: dict[int, datetime] = {}


def due(conn: sqlite3.Connection, now: datetime) -> places.Disk | None:
    """The disk to measure now, the longest unmeasured first; None while something downloads,
    imports or moves. Who watches is for ``run``'s *stop* to say."""
    if conn.execute(
        "SELECT 1 FROM engine_grabs WHERE state IN"
        " ('sending', 'queued', 'downloading', 'completed', 'importing')"
        " UNION ALL SELECT 1 FROM engine_moves WHERE state = 'copying'"
    ).fetchone():
        return None
    night = now.astimezone().hour in _NIGHT
    keep = read_eviction_config(conn).keep_free_gb * _GB
    rows = conn.execute(
        "SELECT id, measured_at FROM engine_disks WHERE state IN ('in_use', 'emptying')"
        " ORDER BY measured_at"
    ).fetchall()
    for row in rows:
        at = parse_iso_utc(row["measured_at"])
        if at is not None and now - at <= (_DUE if night else _OVERDUE):
            continue
        if row["id"] in _failed and now - _failed[row["id"]] < _RETRY:
            continue
        disk = places.disk(conn, row["id"])
        if disk is None or disk.bad or any(presence.root_away(conn, r) for r in disk.roots):
            continue
        try:
            if shutil.disk_usage(_folder(disk)).free >= keep + _ROOM:
                return disk
        except OSError:
            continue
    return None


def run(conn: sqlite3.Connection, disk: places.Disk, *, stop: Callable[[], bool]) -> bool:
    """Measure *disk* and store the figure; whether it was. Not begun, or given up, once
    *stop* says so, which is asked between every few MB and so has to be cheap."""
    if stop():
        return False
    folder = _folder(disk)
    try:
        figure = speed.measure(folder, stop=stop)
    except speed.Stopped:
        return False
    except OSError as exc:
        logger.warning("disk %s not measured: %s", disk.name, exc)
        _failed[disk.id] = now_utc()
        faults.note(conn, folder, exc)
        return False
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_disks SET speed = ?, measured_at = ? WHERE id = ?",
            (figure, now_utc().isoformat(), disk.id),
        )
    return True


def _folder(disk: places.Disk) -> str:
    """Where the test file goes: a root folder, which mediaman can write to."""
    return disk.roots[0].path if disk.roots else disk.path
