"""Which disks give errors: told from what mediaman's own reading and writing on them met.

A disk that no longer shows its marker is away, not failing.
"""

from __future__ import annotations

import errno
import json
import logging
import sqlite3
from datetime import datetime, timedelta

from mediaman.domain.disks import rules
from mediaman.domain.engine.library import places, presence
from mediaman.platform.db import write_transaction
from mediaman.platform.storage import speed
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.time import now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

# The errors that are the disk's own; not every system has them all.
_DISK_ERRORS = frozenset(
    code
    for name in ("EIO", "ENXIO", "EROFS", "EUCLEAN", "EREMOTEIO")
    if (code := getattr(errno, name, None)) is not None
)
_TEST_EVERY = timedelta(days=1)
_HEALED_AFTER = timedelta(days=3)

_looks: DiskReads[presence.Look] = DiskReads(2, keeps=False)


def note(conn: sqlite3.Connection, path: str, exc: object) -> None:
    """Count *exc*, met at *path*, against the disk that holds it, where it is one a failing
    disk gives. Takes anything with an ``errno``."""
    code = getattr(exc, "errno", None)
    if not isinstance(code, int) or code not in _DISK_ERRORS:
        return
    holding = [
        d
        for d in places.disks(conn, "adding", "in_use", "emptying", "empty")
        if path == d.path or path.startswith(d.path.rstrip("/") + "/")
    ]
    if not holding:
        return
    disk = max(holding, key=lambda d: len(d.path))
    if _marked_folder(conn, disk) is not None:
        _record(conn, disk, errno.errorcode[code])


def look(conn: sqlite3.Connection) -> None:
    """Test each failing disk once a day, and take it as well again after three days with no
    new error. To be called outside a write transaction."""
    rows = conn.execute(
        "SELECT id, errors, bad_since, tested_at FROM engine_disks"
        " WHERE bad_since IS NOT NULL AND state != 'gone'"
    ).fetchall()
    for row in rows:
        disk = places.disk(conn, row["id"])
        folder = None if disk is None else _marked_folder(conn, disk)
        if disk is None or folder is None:
            continue
        now = now_utc()
        tested = parse_iso_utc(row["tested_at"])
        if tested is None or now - tested >= _TEST_EVERY:
            with write_transaction(conn):
                conn.execute(
                    "UPDATE engine_disks SET tested_at = ? WHERE id = ?",
                    (now.isoformat(), disk.id),
                )
            try:
                speed.clean_test(folder)
            except OSError as exc:
                # Whatever stopped it, the day was not a clean one.
                _record(conn, disk, errno.errorcode.get(exc.errno or 0, "failed"))
                continue
            tested = now
        last = max(_times(row["errors"]), default=parse_iso_utc(row["bad_since"]))
        if last is not None and now - last >= _HEALED_AFTER and tested > last:
            with write_transaction(conn):
                conn.execute(
                    "UPDATE engine_disks SET bad_since = NULL, errors = NULL WHERE id = ?",
                    (disk.id,),
                )
            logger.info("disk %s gives no errors any more", disk.name)


def _marked_folder(conn: sqlite3.Connection, disk: places.Disk) -> str | None:
    """A root folder of *disk* whose marker can be read from the disk now."""
    for root in disk.roots:
        found = _looks.read(root.path, presence.look)
        if found and found.marked and not presence.is_away(conn, root.path, found):
            return root.path
    return None


def _times(errors: str | None) -> list[datetime]:
    return [at for e in json.loads(errors or "[]") if (at := parse_iso_utc(e["at"]))]


def _record(conn: sqlite3.Connection, disk: places.Disk, code: str) -> None:
    now = now_utc()
    with write_transaction(conn):
        row = conn.execute(
            "SELECT errors, bad_since FROM engine_disks WHERE id = ?", (disk.id,)
        ).fetchone()
        kept = [
            e
            for e in json.loads(row["errors"] or "[]")
            if (at := parse_iso_utc(e["at"])) and now - at < _HEALED_AFTER
        ]
        kept.append({"at": now.isoformat(), "code": code})
        text = json.dumps(kept)
        bad_since = row["bad_since"]
        if bad_since is None and rules.is_failing(_times(text), now):
            bad_since = now.isoformat()
            logger.warning("disk %s gives errors: it gets nothing new", disk.name)
        conn.execute(
            "UPDATE engine_disks SET errors = ?, bad_since = ? WHERE id = ?",
            (text, bad_since, disk.id),
        )
