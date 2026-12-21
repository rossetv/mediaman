"""Pick up what a stopped process left part-way.

``reconcile`` runs once when the engine starts, before any search runs: each search the old
process had started and never finished is closed and queued again in its old place.

The download side is settled by the watcher as it reads the client, with the calls below:

* a grab the old process left in ``sending`` is adopted when the client has its job, by its
  tracking id; when the client keeps lacking it, it is imported from its folder if that is
  on disk, ``lost_send`` fails it as ours when the client could not have dropped it (its
  history reaches back past the send), and otherwise it is held; it is never sent again
  (its NZB went with the old process);
* a finished job is imported, and a failed one goes through engine.failures, as at any time;
* a job the client reports as deleted by hand cancels its grab
  (engine.failures.job_deleted); one it merely lacks is held, as it may have left the
  client's history while the engine was off;
* ``uncleaned`` finds the finished jobs of grabs imported by the old process whose folder
  and history entry it never removed, so they are handed over once more and cleaned up after
  only when nothing in them was left for a person;
* the watcher's first round sweeps the copy temp files and moved-aside files a crash left.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.decide.search_state import requeue_interrupted

logger = logging.getLogger(__name__)

LOST_SEND = "the engine stopped before the download client took it"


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


def lost_send(conn: sqlite3.Connection, grab_id: int, *, now: str) -> bool:
    """The old process left the grab in ``sending`` and the client never had it: fail it
    as ours, with nothing blocklisted or counted, so what it was for is searched for again.
    False when it had moved on."""
    return state.fail_sending_grab(conn, grab_id, now, error=LOST_SEND, our_fault=True)


def uncleaned(conn: sqlite3.Connection, history: Mapping[str, DownloadJob]) -> list[DownloadJob]:
    """The finished jobs, from *history* by tracking id, of grabs imported with every import
    step closed: their cleanup never ran. One with a step still open is the tidy's to finish."""
    if not history:
        return []
    rows = conn.execute(
        "SELECT g.tracking_id FROM engine_grabs g WHERE g.state = 'imported'"
        " AND NOT EXISTS (SELECT 1 FROM engine_import_steps s WHERE s.grab_id = g.id"
        " AND s.step NOT IN (?, ?)) ORDER BY g.id",
        (state.IMPORT_STEPS[-1], state.IMPORT_FAILED),
    ).fetchall()
    return [history[r[0]] for r in rows if r[0] in history]
