"""The one-time change from deleting on a calendar to evicting when a disk needs room."""

from __future__ import annotations

import sqlite3

from mediaman.domain.library.scanner.repository import (
    clear_pending_deletions,
)
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    ClearedDeletions,
    book_finished_deletions,
)
from mediaman.platform.db import write_transaction
from mediaman.platform.db.engine_schema import SWITCHED_ON_KEY
from mediaman.shared.arr_move import arr_is_configured
from mediaman.shared.audit import log_audit
from mediaman.shared.time import now_iso

UPGRADE_DONE = "upgrade_done"
UPGRADE_NOTICE = "upgrade_notice"
# Where the History line about the deletions called off is kept: it belongs to no title.
_AUDIT_ID = "_upgrade"
# Settings a person only has where they had set up cleanup before.
_CLEANUP_SETTINGS = ("dry_run", "min_age_days", "inactivity_days", "grace_days", "disk_thresholds")


def run_upgrade(conn: sqlite3.Connection) -> None:
    """Book deletions that took all their files, call off the rest, store the mode, ready the notice.

    Runs once: a row in ``eviction_meta`` says it has. A fresh install, with no media and no
    cleanup settings, changes nothing and gets no notice. Keeps stay as they are. A scheduled
    deletion that had removed all its files but was not booked is booked as the deletion it
    was: only evictions are finished now, so nothing later would.

    Where no mode is stored, off is: eviction is for an admin to turn on. The exception is an
    install already upgraded that could download a title again, by Radarr, Sonarr or the
    engine switched on: with no mode stored it was evicting, so on is. Every run, a saved
    mode of "trial" (a mode that no longer exists) becomes off.
    """
    _retire_trial(conn)
    if _meta(conn, UPGRADE_DONE) is not None:
        _keep_evicting(conn)
        return
    if _is_fresh(conn):
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            _set_mode_if_unset(conn, "off")
            _set_meta(conn, UPGRADE_DONE, "1")
        return
    book_finished_deletions(conn)
    clear_pending_deletions(conn, then=_finish)


def _retire_trial(conn: sqlite3.Connection) -> None:
    """Rewrite a saved "trial" mode as off, so that nothing reading the raw value would evict."""
    with conn:
        conn.execute(
            "UPDATE settings SET value = 'off' WHERE key = 'eviction_mode' AND value = 'trial'"
        )


def _keep_evicting(conn: sqlite3.Connection) -> None:
    """Store the mode an upgraded install with none saved was running by."""
    if conn.execute("SELECT 1 FROM settings WHERE key = 'eviction_mode'").fetchone():
        return
    with write_transaction(conn):
        switched_on = conn.execute(
            "SELECT 1 FROM engine_meta WHERE key = ?", (SWITCHED_ON_KEY,)
        ).fetchone()
        _set_mode_if_unset(conn, "on" if switched_on or arr_is_configured(conn) else "off")


def _finish(conn: sqlite3.Connection, found: ClearedDeletions) -> None:
    """Write the rest of the upgrade in the transaction that called off *found*."""
    if found.cleared:
        log_audit(conn, _AUDIT_ID, "deletions_called_off", str(found.cleared))
    _set_mode_if_unset(conn, "off")
    _set_meta(conn, UPGRADE_NOTICE, "pending")
    _set_meta(conn, UPGRADE_DONE, "1")


def _meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM eviction_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row["value"]


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO eviction_meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _is_fresh(conn: sqlite3.Connection) -> bool:
    if conn.execute("SELECT 1 FROM media_items LIMIT 1").fetchone():
        return False
    marks = ",".join("?" * len(_CLEANUP_SETTINGS))
    # rationale: only "?" placeholders are interpolated; every value is bound
    stored = conn.execute(
        f"SELECT 1 FROM settings WHERE key IN ({marks}) LIMIT 1",  # nosec B608
        _CLEANUP_SETTINGS,
    ).fetchone()
    return stored is None


def _set_mode_if_unset(conn: sqlite3.Connection, mode: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
        ("eviction_mode", mode, now_iso()),
    )
