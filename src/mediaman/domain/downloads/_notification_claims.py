"""Claim/release mechanics for download notification rows.

A row is 0 while it waits, 2 while a tick has it and 1 once it is done with. A row whose mail
is about to go is stamped ``ready_sent_at`` first. Provides atomic claim, per-row and bulk
release, that stamp, a reconcile sweep of the rows a crashed worker left at 2 (the claim runs
it first), which frees one no mail went for and closes one that may have been mailed, and the
release at shutdown.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Literal

from mediaman.shared.time import now_iso, now_utc

logger = logging.getLogger(__name__)

#: How long an in-flight claim is allowed before reconcile treats the row as
#: stranded by a crashed worker.  Generous enough to outlast the slowest
#: legitimate notify pipeline (mail provider retries, slow SMTP), short enough that
#: a stranded row is recovered on the next tick after it rather than waiting
#: for the operator to notice.
STRANDED_CLAIM_GRACE_SECONDS = 3600

#: A notification still unsent after this long is of a title that is not coming: it is no
#: longer checked, and asking for the title again starts a new one.
PENDING_EXPIRES_AFTER = timedelta(days=90)

#: SQL true of a row still young enough to be checked, given the time ``live_since`` returns.
STILL_LIVE = "julianday(created_at) >= julianday(?)"


def live_since() -> str:
    """The time before which an unsent notification has expired."""
    return (now_utc() - PENDING_EXPIRES_AFTER).isoformat()


@dataclass(frozen=True, slots=True)
class ClaimedNotificationRow:
    """A row returned by the atomic claim; fields mirror the claim's SELECT columns,
    and claimed_at is the stamp that says whose claim it is."""

    id: int
    email: str
    title: str
    media_type: str
    tmdb_id: int | None
    tvdb_id: int | None
    service: str
    claimed_at: str
    season_number: int | None = None
    #: The user who asked, whose current address the mail goes to; None for an emailed link.
    username: str | None = None


def _row_to_claimed(row: sqlite3.Row, claimed_at: str) -> ClaimedNotificationRow:
    return ClaimedNotificationRow(
        id=int(row["id"]),
        email=str(row["email"]),
        title=str(row["title"]),
        media_type=str(row["media_type"]),
        tmdb_id=int(row["tmdb_id"]) if row["tmdb_id"] is not None else None,
        tvdb_id=int(row["tvdb_id"]) if row["tvdb_id"] is not None else None,
        service=str(row["service"]),
        claimed_at=claimed_at,
        season_number=int(row["season_number"]) if row["season_number"] is not None else None,
        username=row["username"],
    )


def _claim_pending_notifications(conn: sqlite3.Connection) -> list[ClaimedNotificationRow]:
    """Atomically claim every un-notified row with UPDATE ... WHERE notified=0 RETURNING,
    so a concurrent worker or re-entrant tick cannot claim the same row.

    Without RETURNING support (SQLite before 3.35) it falls back to SELECT-then-UPDATE
    inside an IMMEDIATE transaction so the write lock blocks any concurrent claim.
    """
    # A claim a crash left behind is freed here, every tick, not only at startup; the
    # one-hour grace keeps a send still in flight from being claimed a second time.
    if _ending.is_set():
        return []
    reconcile_stranded_notifications(conn)
    claim_iso = now_iso()
    try:
        with conn:
            rows = conn.execute(
                "UPDATE download_notifications SET notified=2, claimed_at=? "
                f"WHERE notified=0 AND {STILL_LIVE} "
                "RETURNING id, email, title, media_type, tmdb_id, tvdb_id, service, season_number, "
                "username",
                (claim_iso, live_since()),
            ).fetchall()
            # Build the return value before the commit so the rows are safely in a
            # local variable — a Python exception between commit and return would
            # otherwise strand them at notified=2.
            claimed = [_row_to_claimed(r, claim_iso) for r in rows]
        _note_claim(claim_iso, len(claimed))
        return claimed
    except sqlite3.OperationalError:
        # Older SQLite without RETURNING — fall back to lock-then-claim.
        # ``with conn:`` commits on normal exit and rolls back on exception;
        # BEGIN IMMEDIATE here preserves write-lock semantics so a sibling
        # worker cannot pick up the same rows concurrently.
        #
        # NOTE: this pattern is correct ONLY because db/connection.py
        # creates connections with the DEFAULT isolation_level (legacy mode),
        # meaning ``with conn:`` does NOT auto-BEGIN — the explicit
        # ``BEGIN IMMEDIATE`` below is the first and only transaction start.
        # Do NOT change connection.py to use isolation_level=None (autocommit)
        # without updating this fallback path.
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT id, email, title, media_type, tmdb_id, tvdb_id, service, season_number, "
                "username "
                f"FROM download_notifications WHERE notified=0 AND {STILL_LIVE}",
                (live_since(),),
            ).fetchall()
            if rows:
                ids = [r["id"] for r in rows]
                # rationale: placeholder list built from integer row IDs only; no user input reaches the SQL string
                placeholders = ",".join("?" * len(ids))
                conn.execute(
                    f"UPDATE download_notifications SET notified=2, claimed_at=? WHERE id IN ({placeholders})",
                    (claim_iso, *ids),
                )
            # Materialise the rows into a local list BEFORE exiting the
            # ``with conn:`` block (which issues the commit). The RETURNING
            # path above commits first and then returns, so the fallback must
            # match that ordering: commit-then-return, not return-inside-with.
            # A deferred commit failure in the ``with`` block would otherwise
            # cause emails to be sent for rows that were never marked notified
            # → duplicate emails on the next tick.
            claimed = [_row_to_claimed(r, claim_iso) for r in rows]
        _note_claim(claim_iso, len(claimed))
        return claimed


# The stamps of this process's claims within the grace; a row still carrying one has not
# begun to send, since begin_send restamps its row first.
_batch_stamps: set[str] = set()
_stamps_lock = threading.Lock()


# Set once the process is told to end: a tick after that claims nothing, since a kill may
# come before the claims it made could be freed.
_ending = threading.Event()


def _note_claim(claim_iso: str, count: int) -> None:
    if not count:
        return
    logger.debug("notifications.claim n=%d", count)
    cutoff = (now_utc() - timedelta(seconds=STRANDED_CLAIM_GRACE_SECONDS)).isoformat()
    with _stamps_lock:
        _batch_stamps.difference_update([s for s in _batch_stamps if s < cutoff])
        _batch_stamps.add(claim_iso)


def release_claims_on_shutdown(conn: sqlite3.Connection) -> int:
    """Free the rows this process claimed and has not begun to send, and stop new claims, so
    the next start sends them at once rather than an hour on. A row whose email is on its way
    out keeps its claim. Returns the number freed.
    """
    _ending.set()
    with _stamps_lock:
        stamps = sorted(_batch_stamps)
        _batch_stamps.clear()
    if not stamps:
        return 0
    try:
        with conn:
            cur = conn.executemany(
                "UPDATE download_notifications SET notified=0, claimed_at=NULL "
                "WHERE notified=2 AND claimed_at=?",
                [(stamp,) for stamp in stamps],
            )
    except sqlite3.Error:
        logger.warning("failed to release notification claims at shutdown", exc_info=True)
        return 0
    released = cur.rowcount or 0
    if released:
        logger.info("notifications.release_on_shutdown n=%d", released)
    return released


def _release_claim(conn: sqlite3.Connection, row: ClaimedNotificationRow) -> None:
    """Roll a claimed row back to notified=0 so a later tick can retry. Clears claimed_at
    so a reconcile sweep does not see a phantom in-flight stamp.
    """
    _release_claims_bulk(conn, [row])


def _release_claims_bulk(conn: sqlite3.Connection, rows: list[ClaimedNotificationRow]) -> None:
    """Roll claimed rows back to notified=0 in one transaction; a no-op for empty *rows*.
    Per-row release cost an fsync per row on every tick while email is unconfigured. A
    row another tick has claimed since is left to it.
    """
    if not rows:
        return
    try:
        with conn:
            conn.executemany(
                "UPDATE download_notifications "
                "SET notified=0, claimed_at=NULL, ready_sent_at=NULL "
                "WHERE id=? AND notified=2 AND claimed_at=?",
                [(row.id, row.claimed_at) for row in rows],
            )
        logger.debug("notifications.release n=%d", len(rows))
    except sqlite3.Error:
        logger.warning("failed to release notification claims (n=%d)", len(rows), exc_info=True)


def begin_send(
    conn: sqlite3.Connection, rows: list[ClaimedNotificationRow]
) -> list[ClaimedNotificationRow]:
    """Write *rows* down as mailed, before their mail goes: a crash in the middle then loses the
    mail rather than sending it twice. Returns those whose claim is still this one, with their
    new stamp; another tick, or the person who took the request back, has the others.
    """
    stamp = now_iso()
    taken = []
    with conn:
        for row in rows:
            cur = conn.execute(
                "UPDATE download_notifications SET claimed_at=?, ready_sent_at=? "
                "WHERE id=? AND notified=2 AND ready_sent_at IS NULL AND claimed_at=?",
                (stamp, stamp, row.id, row.claimed_at),
            )
            if cur.rowcount:
                taken.append(replace(row, claimed_at=stamp))
    return taken


def end_send(
    conn: sqlite3.Connection, rows: list[ClaimedNotificationRow], outcome: Literal["sent", "again"]
) -> None:
    """Close *rows* once their mail is out, or free them for another try of one that is not.

    Where that cannot be written, they stay as mailed: ``reconcile_stranded_notifications``
    closes them later.
    """
    state = "notified=1" if outcome == "sent" else "notified=0, claimed_at=NULL, ready_sent_at=NULL"
    try:
        with conn:
            conn.executemany(
                f"UPDATE download_notifications SET {state} "
                "WHERE id=? AND notified=2 AND ready_sent_at=?",
                [(row.id, row.claimed_at) for row in rows],
            )
    except sqlite3.Error:
        logger.exception("Could not write how the mail of %d notification(s) went", len(rows))


def reconcile_stranded_notifications(
    conn: sqlite3.Connection,
    *,
    grace_seconds: int = STRANDED_CLAIM_GRACE_SECONDS,
) -> int:
    """Free the rows a crashed worker left at notified=2, once older than *grace_seconds*, and
    close those among them whose mail had begun to go, since it may be out.

    The claim flips notified 0 to 2 before the send, so an OOM, restart or SIGKILL in
    between pins the row; the in-process release only fires on Python exceptions. Runs at
    the start of every claim, so a stranded row is freed on the next tick. Returns the number
    freed.
    """
    cutoff = (now_utc() - timedelta(seconds=grace_seconds)).isoformat()
    with conn:
        conn.execute(
            "UPDATE download_notifications SET notified=1 WHERE notified=2 AND ready_sent_at < ?",
            (cutoff,),
        )
        cur = conn.execute(
            "UPDATE download_notifications "
            "SET notified=0, claimed_at=NULL "
            "WHERE notified=2 AND ready_sent_at IS NULL "
            "  AND (claimed_at IS NULL OR claimed_at < ?)",
            (cutoff,),
        )
    reset = cur.rowcount or 0
    if reset:
        logger.info("notifications.reconcile reset=%d cutoff=%s", reset, cutoff)
    return reset
