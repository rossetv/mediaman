"""When a disk's speed is measured again, and measuring it.

A disk can write at a fraction of its speed for minutes on end, while it tidies its fast cache. So
it is tested three times a week, at least an hour apart, and the best of its last three tests
counts."""

from __future__ import annotations

import json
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
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

_GB = 1024**3
# Free room a test asks for beyond what is to be kept free.
_ROOM = 5 * _GB
# What a small test asks for, on a disk that stays full. It takes less of what is kept free than
# would have a title evicted.
_LITTLE = _GB
# The least time between two tests, longer than a slow spell lasts.
_APART = timedelta(hours=1)
# The tests that count, and how old the first of them is when the next is due.
_TESTS = 3
_DUE = timedelta(days=7)
# From this age on the night is not waited for.
_OVERDUE = timedelta(days=10)
_NIGHT = range(2, 6)
_RETRY = timedelta(days=1)

# The ``engine_meta`` key of a disk's size.
_SIZE = "disks:size:{}"
# That of its last tests, oldest first, as JSON [[when, bytes a second], ...].
_LAST = "disks:speeds:{}"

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
    rows = conn.execute(
        "SELECT id FROM engine_disks WHERE state IN ('in_use', 'emptying') ORDER BY measured_at"
    ).fetchall()
    for row in rows:
        ages = [now - datetime.fromisoformat(at) for at, _ in _last_tests(conn, row["id"])]
        if ages and ages[-1] < _APART:
            continue
        overdue = len(ages) < _TESTS or ages[0] >= _OVERDUE
        if not overdue and not (night and ages[0] >= _DUE):
            continue
        if row["id"] in _failed and now - _failed[row["id"]] < _RETRY:
            continue
        disk = places.disk(conn, row["id"])
        if disk is None or disk.bad or any(presence.root_away(conn, r) for r in disk.roots):
            continue
        try:
            if shutil.disk_usage(_folder(disk)).free >= (_LITTLE if overdue else _roomy(conn)):
                return disk
        except OSError:
            continue
    return None


def run(conn: sqlite3.Connection, disk: places.Disk, *, stop: Callable[[], bool]) -> bool:
    """Test *disk* and store the best of its last tests; whether it was tested. Not begun, or
    given up, once *stop* says so, which is asked between every few MB and so has to be cheap."""
    if stop():
        return False
    folder = _folder(disk)
    try:
        small = shutil.disk_usage(folder).free < _roomy(conn)
        figure = speed.measure(folder, stop=stop, small=small)
    except speed.Stopped:
        return False
    except OSError as exc:
        logger.warning("disk %s not measured: %s", disk.name, exc)
        _failed[disk.id] = now_utc()
        faults.note(conn, folder, exc)
        return False
    at = now_utc().isoformat()
    tests = [*_last_tests(conn, disk.id), (at, figure)][-_TESTS:]
    with write_transaction(conn):
        _keep(conn, _LAST.format(disk.id), json.dumps(tests))
        conn.execute(
            "UPDATE engine_disks SET speed = ?, measured_at = ? WHERE id = ?",
            (max(rate for _, rate in tests), at, disk.id),
        )
    return True


def note_sizes(conn: sqlite3.Connection) -> None:
    """Note how many bytes each disk that is there holds, for while it is not."""
    for disk in places.disks(conn):
        if not disk.roots or any(presence.root_away(conn, r) for r in disk.roots):
            continue
        try:
            total = shutil.disk_usage(_folder(disk)).total
        except OSError:
            continue
        if total and total != size(conn, disk.id):
            with write_transaction(conn):
                _keep(conn, _SIZE.format(disk.id), str(total))


def size(conn: sqlite3.Connection, disk_id: int) -> int:
    """The bytes the disk held when it was last there; 0 where nobody has looked."""
    return int(_kept(conn, _SIZE.format(disk_id)) or 0)


def _last_tests(conn: sqlite3.Connection, disk_id: int) -> list[tuple[str, int]]:
    """When the disk was last tested and what each test gave, oldest first."""
    return [(at, rate) for at, rate in json.loads(_kept(conn, _LAST.format(disk_id)) or "[]")]


def _kept(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _keep(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", (key, value))


def _roomy(conn: sqlite3.Connection) -> int:
    """The free bytes a test of the usual size asks for."""
    return read_eviction_config(conn).keep_free_gb * _GB + _ROOM


def _folder(disk: places.Disk) -> str:
    """Where the test file goes: a root folder, which mediaman can write to."""
    return disk.roots[0].path if disk.roots else disk.path
