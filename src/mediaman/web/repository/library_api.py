"""Repository functions for the library JSON API routes.

Covers SQL operations driving the keep, delete, and redownload flows in
`mediaman.web.routes.library_api`. Tables touched here:
``media_items``, ``scheduled_actions``, ``audit_log``, and
``download_notifications`` (via `record_download_notification`).

Route handlers orchestrate and do not query. Multi-statement work runs inside a
single ``with conn:`` block so the audit row and the business mutation land in
the same commit.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path

from mediaman.domain.downloads.notifications import record_download_notification
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.library.scanner.repository import (
    audit_lost_removals,
    book_removed_files,
    is_kept_under_another_key,
    is_protected,
    is_show_kept_pure,
)
from mediaman.domain.library.scanner.repository.rekeyed import (
    end_handed_on_show_keeps,
    hand_keeps_to_copies,
)
from mediaman.platform.db import write_transaction
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.time import now_utc
from mediaman.web.repository.kept import (
    KeepRow,
    KeepsAsRead,
    delete_kept_show,
    fetch_keep,
    fetch_show_keep_row,
    fetch_show_kept_status,
    same_keep,
    show_rating_key_exists,
)


class NotFound(Exception):
    """Raised when a media row that the route expected to read is absent.

    The keep and delete handlers map this onto their respective wire
    responses (404 for keep, 403 for delete to avoid leaking existence).
    Defined here rather than at the call site so the SQL function can
    raise inside ``with conn:`` and the route does not need a generic
    ``RuntimeError`` sentinel.
    """


class Kept(Exception):
    """Raised when a delete targets an item the scanner would keep."""


class KeepChanged(Exception):
    """Raised when a keep is no longer the one the person changing it read."""


class DeletionRunning(Exception):
    """Raised when the scheduled deletion pass is removing the item right now."""


@dataclass(frozen=True)
class MediaDeleteSnapshot:
    """Captured media_items row used to drive the delete flow.

    The snapshot is taken under a write-locked transaction so the
    delete can run without holding a SQLite lock. Every
    identifier the cleanup transaction needs is denormalised here so the
    delete path never re-reads the row after the lock has been released.
    """

    title: str
    media_type: str
    file_path: str | None
    file_size_bytes: int | None
    season_number: int | None
    plex_rating_key: str | None
    show_rating_key: str | None
    tmdb_id: int | None
    tvdb_id: int | None
    tracked_files: list[dict[str, object]] | None


def apply_keep_in_tx(
    conn: sqlite3.Connection,
    *,
    media_id: str,
    action: str,
    execute_at: str | None,
    now_iso: str,
    snooze_label: str,
    new_token: str,
    audit_detail: str,
    actor: str,
    guarded: bool = False,
    read: KeepRow | None = None,
) -> bool:
    """Apply a keep / snooze decision atomically with an audit row.

    Turns the newest scheduled-deletion, snooze or keep-forever row of
    *media_id* (whether or not its email token was used) into the chosen
    keep and deletes the older ones, so the new keep replaces every earlier
    one; with none, inserts a fresh row. A row the deletion pass is working
    on is the one that carries the keep and is never deleted.  What a row's
    deletion already removed is booked first.  The audit row is written inside the same
    transaction so a SQLite failure rolls the keep back along with the
    audit record.

    Returns True when the deletion pass is removing the item right now. The
    keep is still written: if that removal fails, the item stays kept.

    With *guarded* the keep in force must still be *read* (None: no keep).

    Raises:
        NotFound: when the target media_items row does not exist. The
            ``with conn:`` block rolls back any partial writes.
        KeepChanged: when *guarded* and the keep in force is another.
    """
    # ``with conn:`` commits on normal exit and rolls back on exception;
    # BEGIN IMMEDIATE here preserves write-lock semantics.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        media_row = conn.execute("SELECT id FROM media_items WHERE id = ?", (media_id,)).fetchone()
        if media_row is None:
            raise NotFound(media_id)
        if guarded and not same_keep(read, fetch_keep(conn, media_id)):
            raise KeepChanged(media_id)

        rows = conn.execute(
            "SELECT id, action, snooze_duration, delete_status FROM scheduled_actions "
            "WHERE media_item_id = ? "
            "AND action IN ('scheduled_deletion', 'snoozed', 'protected_forever') "
            "ORDER BY id DESC",
            (media_id,),
        ).fetchall()
        deletion_running = any(row["delete_status"] == "deleting" for row in rows)
        # The deletion pass tracks its claimed row by id, so that row carries the keep
        # (it stays kept if the removal fails); the others are replaced.
        existing = sorted(rows, key=lambda row: row["delete_status"] != "deleting")
        replaced = [
            row["snooze_duration"] or row["action"]
            for row in existing
            if row["action"] != "scheduled_deletion"
        ]
        if replaced:
            audit_detail = f"{audit_detail}; replaced keep: {', '.join(replaced)}"

        if existing:
            book_removed_files(conn, [row["id"] for row in existing])
            conn.execute(
                "UPDATE scheduled_actions "
                "SET action=?, execute_at=?, snoozed_at=?, snooze_duration=?, token_used=0 "
                "WHERE id=?",
                (action, execute_at, now_iso, snooze_label, existing[0]["id"]),
            )
            for row in existing[1:]:
                audit_lost_removals(
                    conn, "id = ? AND delete_status IS NOT 'deleting'", (row["id"],)
                )
            conn.executemany(
                "DELETE FROM scheduled_actions WHERE id = ? AND delete_status IS NOT 'deleting'",
                [(row["id"],) for row in existing[1:]],
            )
        else:
            conn.execute(
                "INSERT INTO scheduled_actions "
                "(media_item_id, action, scheduled_at, execute_at, token, token_used, "
                "snoozed_at, snooze_duration) "
                "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    media_id,
                    action,
                    now_iso,
                    execute_at,
                    new_token,
                    now_iso,
                    snooze_label,
                ),
            )

        log_audit(
            conn,
            media_id,
            "kept" if action == "protected_forever" else "snoozed",
            audit_detail,
            actor=actor,
        )
    return deletion_running


def _parse_tracked_files(raw: str | None) -> list[dict[str, object]] | None:
    """Decode ``media_items.tracked_files``; ``None`` when absent or unreadable."""
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(value, list):
        return None
    return [entry for entry in value if isinstance(entry, dict)]


def _still_as_read(
    conn: sqlite3.Connection, media_id: str, show_rating_key: str | None, read: KeepsAsRead | None
) -> bool:
    """True when the item's keep and its show's are both still what the person read."""
    if read is None:
        return False
    show = fetch_show_kept_status(conn, show_rating_key) if show_rating_key else None
    return same_keep(read.own, fetch_keep(conn, media_id)) and same_keep(read.show, show)


def _refuse_if_not_deletable(
    conn: sqlite3.Connection, media_id: str, show_rating_key: str | None, read: KeepsAsRead | None
) -> None:
    """Raise when the item is kept, unless by the keeps a person *read*, or the deletion pass is
    removing it now.

    A delete racing the deletion pass would book the item deleted twice.
    """
    if (
        is_protected(conn, media_id)
        or is_show_kept_pure(conn, show_rating_key)
        or is_kept_under_another_key(conn, media_id)
    ) and not _still_as_read(conn, media_id, show_rating_key, read):
        raise Kept(media_id)
    running = conn.execute(
        "SELECT 1 FROM scheduled_actions WHERE media_item_id = ? AND delete_status = 'deleting'",
        (media_id,),
    ).fetchone()
    if running is not None:
        raise DeletionRunning(media_id)


def snapshot_media_for_delete(
    conn: sqlite3.Connection, media_id: str, *, read: KeepsAsRead | None = None
) -> MediaDeleteSnapshot:
    """Read the media row needed for a delete and release the write-lock.

    Runs under ``BEGIN IMMEDIATE`` so concurrent writers cannot mutate the
    row between read and release; ``with conn:`` commits on normal exit
    (or rolls back on `NotFound`).

    An item the scanner keeps (its own keep, or a keep on its show) is
    refused: dropping its row and keep would let the next scan re-add it
    unkept and schedule its files for deletion. Only an admin told how it
    is kept may delete it, with the keeps they *read*.

    Raises:
        NotFound: when no row matches *media_id*.
        Kept: when the item is kept.
        DeletionRunning: when the deletion pass is removing the item.
    """
    # Snapshot transaction: ``with conn:`` commits on normal exit and
    # rolls back on exception; BEGIN IMMEDIATE preserves write-lock
    # semantics.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id, title, media_type, file_path, file_size_bytes, "
            "season_number, plex_rating_key, show_rating_key, "
            "tmdb_id, tvdb_id, tracked_files "
            "FROM media_items WHERE id = ?",
            (media_id,),
        ).fetchone()
        if row is None:
            raise NotFound(media_id)
        _refuse_if_not_deletable(conn, media_id, row["show_rating_key"], read)
        return MediaDeleteSnapshot(
            title=row["title"],
            media_type=row["media_type"],
            file_path=row["file_path"],
            file_size_bytes=row["file_size_bytes"],
            season_number=row["season_number"],
            plex_rating_key=row["plex_rating_key"],
            show_rating_key=row["show_rating_key"],
            tmdb_id=row["tmdb_id"],
            tvdb_id=row["tvdb_id"],
            tracked_files=_parse_tracked_files(row["tracked_files"]),
        )


def recheck_deletable(
    conn: sqlite3.Connection, media_id: str, *, read: KeepsAsRead | None = None
) -> None:
    """Check again, just before the delete, that nothing now forbids it.

    A keep or a deletion run may have started while the item's files were
    being checked.

    Raises:
        NotFound: when the row is gone.
        Kept: when the item is now kept, other than by the keeps *read*.
        DeletionRunning: when the deletion pass is now removing the item.
    """
    row = conn.execute(
        "SELECT show_rating_key FROM media_items WHERE id = ?", (media_id,)
    ).fetchone()
    if row is None:
        raise NotFound(media_id)
    _refuse_if_not_deletable(conn, media_id, row["show_rating_key"], read)


def record_files_left(
    conn: sqlite3.Connection, media_id: str, gone: Collection[str], left: Mapping[str, int]
) -> None:
    """Take the files *gone* off the item, for a delete that did not finish, and put those it
    *left* on it with their sizes."""
    with write_transaction(conn):
        row = conn.execute(
            "SELECT tracked_files FROM media_items WHERE id = ?", (media_id,)
        ).fetchone()
        entries = _parse_tracked_files(row["tracked_files"]) if row else None
        files = {
            str(Path(path)): entry.get("size")
            for entry in entries or []
            if isinstance(path := entry.get("path"), str) and path
        }
        files = {path: size for path, size in {**files, **left}.items() if path not in gone}
        conn.execute(
            "UPDATE media_items SET tracked_files = ?, file_size_bytes = ? WHERE id = ?",
            (
                json.dumps([{"path": path, "size": size} for path, size in files.items()]),
                sum(size for size in files.values() if isinstance(size, int)),
                media_id,
            ),
        )
    watch_catalog.clear_library_index()


def deleted_before(conn: sqlite3.Connection, media_id: str) -> bool:
    """Whether the item, not in the library, was deleted or evicted by mediaman."""
    return (
        conn.execute(
            "SELECT 1 FROM audit_log WHERE media_item_id = ? AND action IN ('deleted', 'evicted')",
            (media_id,),
        ).fetchone()
        is not None
    )


def end_show_keep(conn: sqlite3.Connection, show_rating_key: str | None, actor: str | None) -> None:
    """End the keep of a show the library holds nothing more of, and tell the history."""
    if not show_rating_key or not is_show_kept_pure(conn, show_rating_key):
        return
    if show_rating_key_exists(conn, show_rating_key):
        return
    keep = fetch_show_keep_row(conn, show_rating_key)
    if keep is None:
        return
    kept_id, show_title = keep
    end_handed_on_show_keeps(conn, show_rating_key)
    delete_kept_show(conn, kept_id)
    log_audit(
        conn,
        show_rating_key,
        "removed_show_keep",
        f"Show keep removed for '{show_title}' by {actor or 'mediaman'}",
        actor=actor,
    )


def finalise_delete_in_tx(
    conn: sqlite3.Connection,
    snapshot: MediaDeleteSnapshot,
    *,
    media_id: str,
    intent_id: int,
    audit_detail: str,
    actor: str | None,
) -> None:
    """Run the cleanup transaction: audit, deleted-media identity, end the item's keep, prune
    scheduled_actions, drop row, complete the delete intent. Copies that were kept through the
    item get its keep. A show's keep is the caller's to end (``end_show_keep``).

    Called after the delete succeeds (or is detected
    as already-gone), so the files are gone and the row must go too. All
    writes land in the same commit so a SQLite failure rolls the lot back.
    A delete the intent reconcile already booked is not booked again.

    Raises:
        NotFound: when the row is gone, booked by another delete or dropped; nothing is booked.
    """
    # Cleanup transaction: ``with conn:`` commits on normal exit and
    # rolls back on exception; BEGIN IMMEDIATE preserves write-lock
    # semantics.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        booked = conn.execute(
            "SELECT 1 FROM delete_intents "
            "WHERE id = ? AND completed_at IS NOT NULL AND last_error IS NULL",
            (intent_id,),
        ).fetchone()
        if booked is not None:
            return
        if conn.execute("SELECT 1 FROM media_items WHERE id = ?", (media_id,)).fetchone() is None:
            raise NotFound(media_id)
        if is_protected(conn, media_id):
            season = snapshot.season_number
            which = "" if season is None else f" · Season {season}" if season else " · Specials"
            log_audit(
                conn,
                media_id,
                "unprotected",
                f"Protection removed from '{snapshot.title}{which}' by {actor or 'mediaman'}",
                actor=actor,
            )
        audit_id = log_audit(
            conn,
            media_id,
            "deleted",
            audit_detail,
            space_bytes=snapshot.file_size_bytes,
            actor=actor,
        )
        record_deleted_media(
            conn,
            audit_id,
            media_type=snapshot.media_type,
            tmdb_id=snapshot.tmdb_id,
            tvdb_id=snapshot.tvdb_id,
            season_number=snapshot.season_number,
            title=snapshot.title,
        )
        from mediaman.domain.engine.importing.plex_scan import plan_removed

        plan_removed(
            conn,
            snapshot.media_type,
            snapshot.file_path,
            [f.get("path") for f in snapshot.tracked_files or ()],
        )
        hand_keeps_to_copies(conn, media_id)
        audit_lost_removals(conn, "media_item_id = ?", (media_id,), booked=True)
        conn.execute("DELETE FROM scheduled_actions WHERE media_item_id = ?", (media_id,))
        conn.execute("DELETE FROM watch_progress WHERE media_item_id = ?", (media_id,))
        conn.execute("DELETE FROM media_items WHERE id = ?", (media_id,))
        conn.execute(
            "UPDATE delete_intents SET completed_at = ?, last_error = NULL WHERE id = ?",
            (now_utc().isoformat(), intent_id),
        )
    watch_catalog.clear_library_index()


def record_redownload(
    conn: sqlite3.Connection,
    *,
    audit_id: str,
    audit_detail: str,
    actor: str,
    email: str | None,
    title: str,
    media_type: str,
    service: str,
    tmdb_id: int | None = None,
    tvdb_id: int | None = None,
    season_number: int | None = None,
) -> None:
    """Persist the audit row and download-notification claim for a redownload.

    Audit and notification rows are written under a single commit so the
    user-facing "added" response is never returned with
    only half of the bookkeeping landed. With no *email* there is nowhere to
    send the notice, so only the audit row is written.
    """
    with conn:
        log_audit(
            conn,
            audit_id,
            "re_downloaded",
            audit_detail,
            actor=actor,
        )
        record_download_notification(
            conn,
            email=email or "",
            title=title,
            media_type=media_type,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            service=service,
            season_number=season_number,
            username=actor,
        )
