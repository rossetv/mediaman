"""Date-parsing predicates and guarded UPDATE helpers for ``scheduled_actions``.

``parse_execute_at`` and ``is_pending`` are pure-logic helpers
used by both the display layer and the mutation layer.  The two ``apply_*``
functions issue guarded UPDATEs that atomically check action / delete_status /
token_used to prevent double-application of a keep decision;
``revert_keep_snooze`` undoes either under the same kind of guard.

All DB helpers take ``conn: sqlite3.Connection`` and never call
``conn.commit()`` — transaction boundaries belong to the caller.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from mediaman.domain.scheduled_actions._types import VerifiedKeepAction
from mediaman.shared.removed_files import FILES_GONE
from mediaman.shared.scheduled_action_kinds import (
    ACTION_PROTECTED_FOREVER,
    ACTION_SCHEDULED_DELETION,
    ACTION_SNOOZED,
)
from mediaman.shared.time import parse_iso_strict_utc

_HAS_FILES_LEFT = (
    "NOT EXISTS (SELECT 1 FROM scheduled_actions sa JOIN media_items mi "
    f"ON mi.id = sa.media_item_id WHERE sa.id = scheduled_actions.id AND {FILES_GONE})"
)


def parse_execute_at(raw: object, *, default: datetime) -> datetime:
    """Parse a stored ``execute_at`` string and return a tz-aware UTC datetime.

    Returns *default* (treat-as-expired) when *raw* is empty,
    unparseable, or otherwise invalid.

    Delegates to ``mediaman.shared.time.parse_iso_strict_utc``, so any value
    that is not strict ISO-8601 counts as unparseable → expired.  Naive
    datetimes are stamped UTC.
    """
    text = str(raw or "")
    parsed = parse_iso_strict_utc(text)
    return parsed if parsed is not None else default


def is_pending(verified: VerifiedKeepAction) -> bool:
    """Confirm a ``VerifiedKeepAction`` is still actionable.

    Returns ``True`` only when the row is a ``scheduled_deletion`` the
    deletion pass has not claimed (delete_status null or "pending") and
    that has files left to remove.  A date that has passed does not
    matter: until that claim the item is still there to keep.
    """
    if verified.action != ACTION_SCHEDULED_DELETION or verified.files_gone:
        return False
    return verified.delete_status in (None, "pending")


def apply_keep_snooze(
    conn: sqlite3.Connection,
    action_id: int,
    duration: str,
    days: int,
    now: datetime,
    *,
    expected_execute_at: str | None = None,
) -> int:
    """Apply a finite snooze to a ``scheduled_deletion`` row.

    The UPDATE is guarded by ``action='scheduled_deletion'``,
    ``delete_status='pending'``, ``token_used=0`` and files left to remove, so a
    concurrent mutation or a deletion the pass has claimed or finished cannot be
    accidentally overwritten; one whose date has passed unclaimed can.  With *expected_execute_at* the row must
    also still hold that deletion date, so a caller that read the date to
    restore it later knows it is the one the snooze replaced.  Returns the
    rowcount (0 means nothing happened — caller should respond 409).
    """
    new_execute = (now + timedelta(days=days)).isoformat()
    sql = (
        "UPDATE scheduled_actions SET action=?, token_used=1, "
        "execute_at=?, snoozed_at=?, snooze_duration=? "
        "WHERE id=? AND action='scheduled_deletion' "
        "AND (delete_status IS NULL OR delete_status='pending') "
        f"AND token_used=0 AND {_HAS_FILES_LEFT}"
    )
    params: list[object] = [
        ACTION_SNOOZED,
        new_execute,
        now.isoformat(),
        duration,
        action_id,
    ]
    if expected_execute_at is not None:
        sql += " AND execute_at = ?"
        params.append(expected_execute_at)
    return conn.execute(sql, params).rowcount


def revert_keep_snooze(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    kept_until: str,
    kept_at: str,
    execute_at: str,
    snoozed_at: str | None,
    snooze_duration: str | None,
    now: datetime,
    kept_action: str = ACTION_SNOOZED,
) -> int:
    """Undo a keep written by ``apply_keep_snooze`` or ``apply_keep_forever``,
    putting the deletion back.

    *kept_action*, *kept_until* and *kept_at* are the ``action``,
    ``execute_at`` and ``snoozed_at`` the keep wrote (a forever keep leaves
    the date as it was, so its time tells it from a later one); *execute_at*,
    *snoozed_at* and *snooze_duration* are the values it replaced.  The row
    must still be that keep and its deletion still pending, and the old date
    must not have passed.  ``token_used`` goes back to 0, which is what it
    was: both keeps only apply to a row whose emailed keep link is unused.  Returns the
    rowcount (0 means nothing was undone — caller should respond 409).
    """
    old_date = parse_iso_strict_utc(execute_at)
    if old_date is None or old_date < now:
        return 0
    cursor = conn.execute(
        "UPDATE scheduled_actions SET action=?, token_used=0, "
        "execute_at=?, snoozed_at=?, snooze_duration=? "
        "WHERE id=? AND action=? AND execute_at=? AND snoozed_at=? "
        "AND (delete_status IS NULL OR delete_status='pending')",
        (
            ACTION_SCHEDULED_DELETION,
            execute_at,
            snoozed_at,
            snooze_duration,
            action_id,
            kept_action,
            kept_until,
            kept_at,
        ),
    )
    return cursor.rowcount


def apply_keep_forever(
    conn: sqlite3.Connection,
    action_id: int,
    now: datetime,
    *,
    expected_execute_at: str | None = None,
) -> int:
    """Apply a forever-keep to a ``scheduled_deletion`` row.

    Same guards as ``apply_keep_snooze``, *expected_execute_at* included:
    action, delete_status, token_used and files left all checked atomically.
    Returns the rowcount (0 means nothing happened — caller should respond 409).
    """
    sql = (
        "UPDATE scheduled_actions SET action=?, token_used=1, "
        "snoozed_at=?, snooze_duration=? "
        "WHERE id=? AND action='scheduled_deletion' "
        "AND (delete_status IS NULL OR delete_status='pending') "
        f"AND token_used=0 AND {_HAS_FILES_LEFT}"
    )
    params: list[object] = [ACTION_PROTECTED_FOREVER, now.isoformat(), "forever", action_id]
    if expected_execute_at is not None:
        sql += " AND execute_at = ?"
        params.append(expected_execute_at)
    return conn.execute(sql, params).rowcount
