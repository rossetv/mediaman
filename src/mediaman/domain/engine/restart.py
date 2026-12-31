"""Pick up what a stopped process left part-way.

``reconcile`` runs once when the engine starts, before any search runs: each search the old
process had started and never finished is closed and queued again in its old place.

The download side is settled by the watcher as it reads the client, with the calls below:

* a grab the old process left in ``sending`` is adopted when the client has its job, by its
  tracking id; when the client keeps lacking it, it is imported from its folder if that is
  on disk, and ``lost_send`` fails it as ours when nothing of it is there, so that it is
  searched for again; it is never sent again (its NZB went with the old process). A job of it
  that shows up after that (``late``) is followed again, or removed once something replaced it;
* a finished job is imported, and a failed one goes through engine.failures, as at any time;
* a job the client reports as deleted by hand cancels its grab
  (engine.failures.job_deleted); one it merely lacks is held, as it may have left the
  client's history while the engine was off;
* ``ended`` finds the grabs the old process imported, or failed for their release, whose folder
  and history entry it may never have removed, so that they are cleaned up after;
* ``stray`` finds the grabs lately over whose job the client may still hold: an add that
  landed after a cancel, or a job whose removal the old process forgot or the client did not
  answer. The watcher removes a cancelled one before it downloads what is no longer wanted;
* the watcher's first round sweeps the copy temp files and moved-aside files a crash left.
"""

from __future__ import annotations

import logging
import sqlite3

from mediaman.domain.engine import state
from mediaman.domain.engine.decide.search_state import requeue_interrupted
from mediaman.platform.db.connection import write_transaction
from mediaman.platform.db.engine_schema import SWITCHED_ON_KEY

logger = logging.getLogger(__name__)

LOST_SEND = "the engine stopped before the download client took it"
#: How long after its cancel a grab's job is still looked for in the client. One let go for its
#: disk has no such end: the disk may be back at any time, with the download's folder on it.
STRAY_DAYS = 30

_OPEN = "s.step IN ({})".format(", ".join(f"'{step}'" for step in state.IMPORT_STEPS[:-1]))
#: Whether an import step of the grab g is still open.
_IS_OPEN = f"EXISTS (SELECT 1 FROM engine_import_steps s WHERE s.grab_id = g.id AND {_OPEN})"


def reconcile(conn: sqlite3.Connection, *, now: str) -> int:
    """Queue again each search the old process left running; returns how many. Call before
    the search runner starts: a search running in this process would look the same."""
    count = requeue_interrupted(conn, now)
    if count:
        logger.info(
            "%d searches the engine stopped part-way were closed, each queued again"
            " unless stopped too often",
            count,
        )
    return count


def mark_switched_on(conn: sqlite3.Connection, *, now: str) -> None:
    """Note when the engine first ran switched on, to download and import; a later start
    keeps the first time. From then on its tables hold what a schema change must keep."""
    with write_transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO engine_meta (key, value) VALUES (?, ?)", (SWITCHED_ON_KEY, now)
        )


def lost_send(conn: sqlite3.Connection, grab_id: int, *, now: str) -> bool:
    """The old process left the grab in ``sending`` and the client never had it: fail it
    as ours, with nothing blocklisted or counted, so what it was for is searched for again.
    False when it had moved on."""
    return state.fail_sending_grab(conn, grab_id, now, error=LOST_SEND, our_fault=True)


def late(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The grabs failed by ``lost_send``, whose job may still show up, or wait for as long as what
    replaced it is held."""
    return conn.execute(
        "SELECT id, tracking_id, state, state_since FROM engine_grabs"
        " WHERE state = 'failed' AND last_error = ? ORDER BY id",
        (LOST_SEND,),
    ).fetchall()


def ended(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The grabs imported, or failed for their release, whenever that was, each with whether an
    import step of it is ``open``."""
    return conn.execute(
        f"SELECT g.tracking_id, g.kind, g.release_title, g.state, {_IS_OPEN} AS open"
        " FROM engine_grabs g WHERE g.state = 'imported' OR (g.state = 'failed' AND g.our_fault = 0)"
        " ORDER BY g.id"
    ).fetchall()


def left_open(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """The grabs that are over with an import step still open, as (tracking id, release title)."""
    rows = conn.execute(
        "SELECT g.tracking_id, g.release_title FROM engine_grabs g"
        f" WHERE g.state IN ('imported', 'cancelled', 'failed') AND {_IS_OPEN}"
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def stray(conn: sqlite3.Connection, *, since: str) -> list[sqlite3.Row]:
    """The grabs over at or after *since* with no import step open: a job the client holds for one
    is nobody's. One whose import is still open keeps its job until the import stops, and one that
    is ``late`` is seen to as such."""
    return conn.execute(
        "SELECT g.tracking_id, g.kind, g.release_title, g.state, g.state_since, g.last_error"
        " FROM engine_grabs g"
        " WHERE g.state IN ('cancelled', 'failed', 'imported')"
        " AND (g.state_since >= ? OR g.last_error IN (?, ?))"
        f" AND COALESCE(g.last_error, '') != ? AND NOT {_IS_OPEN} ORDER BY g.id",
        (since, state.ELSEWHERE, state.DISK_GONE, LOST_SEND),
    ).fetchall()
