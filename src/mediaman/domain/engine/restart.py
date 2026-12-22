"""Pick up what a stopped process left part-way.

``reconcile`` runs once when the engine starts, before any search runs: each search the old
process had started and never finished is closed and queued again in its old place, and
episodes held for review only because their source lacks them are given back.

The download side is settled by the watcher as it reads the client, with the calls below:

* a grab the old process left in ``sending`` is adopted when the client has its job, by its
  tracking id; when the client keeps lacking it, it is imported from its folder if that is
  on disk, ``lost_send`` fails it as ours when the client never took it (``UNSENT``) or could
  not have dropped it (its history reaches back past the send), so that it is searched for
  again, and otherwise it is held; it is never sent again (its NZB went with the old
  process);
* a finished job is imported, and a failed one goes through engine.failures, as at any time;
* a job the client reports as deleted by hand cancels its grab
  (engine.failures.job_deleted); one it merely lacks is held, as it may have left the
  client's history while the engine was off;
* ``uncleaned`` finds the finished jobs of grabs imported by the old process whose folder
  and history entry it never removed, so they are handed over once more and cleaned up after
  only when nothing in them was left for a person;
* ``stray`` finds the grabs cancelled lately whose job the client may still hold: an add that
  landed after the cancel, whether the old process forgot it or the client was not answering
  when the cancel tried to take it back. The watcher removes such a job before it downloads
  what is no longer wanted;
* the watcher's first round sweeps the copy temp files and moved-aside files a crash left.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.decide.search_state import requeue_interrupted
from mediaman.domain.engine.library.store import release_unlisted_episodes
from mediaman.platform.db.connection import write_transaction
from mediaman.platform.db.engine_schema import SWITCHED_ON_KEY

logger = logging.getLogger(__name__)

LOST_SEND = "the engine stopped before the download client took it"
#: What a grab still in ``sending`` says while the download client has not taken its NZB.
UNSENT = "the download client has not taken it yet"
#: How long after its cancel a grab's job is still looked for in the client.
STRAY_DAYS = 30


def reconcile(conn: sqlite3.Connection, *, now: str) -> int:
    """Queue again each search the old process left running; returns how many. Call before
    the search runner starts: a search running in this process would look the same."""
    released = release_unlisted_episodes(conn)
    if released:
        logger.info("%d episodes their source merely lacks are no longer held for review", released)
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


def note_unsent(conn: sqlite3.Connection, grab_id: int, *, now: str) -> None:
    """Note on the grab that the client never took its NZB, which lives in memory only: after a
    restart there is then nothing to look for in the client."""
    with state.own_transaction(conn):
        conn.execute(
            "UPDATE engine_grabs SET last_error = ?, updated_at = ?"
            " WHERE id = ? AND state = 'sending'",
            (UNSENT, now, grab_id),
        )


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


def stray(conn: sqlite3.Connection, *, since: str) -> list[tuple[str, str]]:
    """The grabs cancelled at or after *since* with no import step open, as (tracking id,
    when cancelled): a job the client holds for one is nobody's. One whose import is still
    open keeps its job until the import stops, as the cancel left it."""
    marks = ", ".join("?" for _ in state.IMPORT_STEPS[:-1])
    rows = conn.execute(
        "SELECT g.tracking_id, g.state_since FROM engine_grabs g"
        " WHERE g.state = 'cancelled' AND g.state_since >= ?"
        " AND NOT EXISTS (SELECT 1 FROM engine_import_steps s WHERE s.grab_id = g.id"
        f" AND s.step IN ({marks})) ORDER BY g.id",
        (since, *state.IMPORT_STEPS[:-1]),
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]
