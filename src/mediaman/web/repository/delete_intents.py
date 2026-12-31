"""Delete-intent durability helpers.

The intent log opens before the files are removed and closes after the
local DB cleanup so a crash between those two events can be reconciled
at startup and before each scan.  The write helpers here are used by
`mediaman.domain.media_actions.deletion`; the startup reconciler and its
`build_verify_gone` check are wired in `mediaman.app`.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import NamedTuple

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError
from mediaman.domain.eviction import aside
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.library.scanner.removal import RemovalItem, engine_targets, forget_gone
from mediaman.domain.library.scanner.repository import (
    audit_lost_removals,
    is_protected,
)
from mediaman.domain.library.scanner.repository.rekeyed import hand_keeps_to_copies
from mediaman.domain.library.scanner.repository.scheduled_actions import fetch_others_paths
from mediaman.platform.db import write_transaction
from mediaman.platform.storage import (
    Stamp,
    configured_delete_roots,
    saw_it_go,
    unavailable_folder,
)
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.time import now_utc
from mediaman.web.repository.library_api import MediaDeleteSnapshot, _parse_tracked_files

logger = logging.getLogger(__name__)

# Far longer than any delete takes.
_IN_FLIGHT = timedelta(hours=1)


@contextmanager
def deleting(media_ids: Collection[str]) -> Iterator[bool]:
    """Hold *media_ids* for one delete, which is all this process may run of them at a time;
    yields False, holding nothing, when another holds one."""
    with _deleting_lock:
        free = _deleting.isdisjoint(media_ids)
        if free:
            _deleting.update(media_ids)
    try:
        yield free
    finally:
        if free:
            with _deleting_lock:
                _deleting.difference_update(media_ids)


_deleting: set[str] = set()
_deleting_lock = threading.Lock()


class IntentFile(NamedTuple):
    """A file a delete is to remove, as it was when that was worked out."""

    size_bytes: int
    stamp: Stamp


def _files_json(files: Mapping[str, IntentFile]) -> str:
    return json.dumps({path: list(file) for path, file in files.items()})


def intent_files(intent: sqlite3.Row) -> dict[str, IntentFile] | None:
    """The files the delete was to remove; None for one recorded before they were."""
    if intent["files"] is None:
        return None
    return {
        path: IntentFile(size, stamp) for path, (size, stamp) in json.loads(intent["files"]).items()
    }


def open_intent_files(conn: sqlite3.Connection, media_item_id: str) -> dict[str, IntentFile]:
    """The files known to be gone by a delete of the item that was cut short; not one whose
    path holds another file since."""
    gone: dict[str, IntentFile] = {}
    for intent in conn.execute(
        "SELECT files, confirmed_at FROM delete_intents "
        "WHERE media_item_id = ? AND completed_at IS NULL AND files IS NOT NULL",
        (media_item_id,),
    ).fetchall():
        files = intent_files(intent) or {}
        for path, file in files.items():
            if intent["confirmed_at"] is not None or (
                saw_it_go(path, file.stamp, files) and not os.path.lexists(path)
            ):
                gone[path] = file
    return gone


def _record_delete_intent(
    conn: sqlite3.Connection,
    media_item_id: str,
    target_id: str,
    files: Mapping[str, IntentFile] | None = None,
) -> int:
    """Insert a delete intent row, with the *files* that are to go, and return its ``id``.
    It takes the place of any the item still has open.

    Must be called *before* anything is removed so that a
    crash between the removal and the local DB cleanup can be
    detected and reconciled on startup via
    `reconcile_pending_delete_intents`.
    """
    now = now_utc().isoformat()
    with write_transaction(conn):
        conn.execute(
            "UPDATE delete_intents SET completed_at = ?, last_error = 'started again' "
            "WHERE media_item_id = ? AND completed_at IS NULL",
            (now, media_item_id),
        )
        cur = conn.execute(
            "INSERT INTO delete_intents "
            "(media_item_id, target_id, started_at, files) "
            "VALUES (?, ?, ?, ?)",
            (
                media_item_id,
                str(target_id),
                now,
                None if files is None else _files_json(files),
            ),
        )
    return cur.lastrowid  # type: ignore[return-value]


def _confirm_delete_intent(conn: sqlite3.Connection, intent_id: int) -> None:
    """Note that the delete is done, and only left to be booked.

    A failed write is logged, never raised: the cleanup that follows may still
    go through.
    """
    try:
        with conn:
            conn.execute(
                "UPDATE delete_intents SET confirmed_at = ? WHERE id = ?",
                (now_utc().isoformat(), intent_id),
            )
    except sqlite3.Error:
        logger.exception("delete_intent.confirm_failed intent_id=%s", intent_id)


def _complete_delete_intent(conn: sqlite3.Connection, intent_id: int) -> None:
    with conn:
        conn.execute(
            "UPDATE delete_intents SET completed_at = ? WHERE id = ?",
            (now_utc().isoformat(), intent_id),
        )


def _fail_delete_intent(
    conn: sqlite3.Connection,
    intent_id: int,
    media_item_id: str,
    detail: str,
    error: str,
    *,
    actor: str | None = None,
    space_bytes: int | None = None,
) -> None:
    """Close a delete intent whose delete failed, and audit the failure, with the
    *space_bytes* of what went.

    The intent is completed with ``last_error`` set so the startup reconcile
    never books the item as deleted: it was not confirmed gone, so the
    media row and its scheduled actions stay for the operator to retry.
    """
    from mediaman.shared.audit import log_audit

    with conn:
        closed = conn.execute(
            "UPDATE delete_intents SET completed_at = ?, last_error = ? "
            "WHERE id = ? AND completed_at IS NULL",
            (now_utc().isoformat(), str(error)[:2000], intent_id),
        )
        # Another run may have closed it, or booked the delete, first.
        if closed.rowcount:
            log_audit(
                conn, media_item_id, "delete_failed", detail, space_bytes=space_bytes, actor=actor
            )


_INTERRUPTED_DETAIL = "Delete interrupted; not confirmed — press Delete again"

_FILE_LEFT_DETAIL = (
    "A file of it is still on disk or its folder may not be mounted; "
    "nothing was booked as deleted. The next library scan will update it."
)

VerifyGone = Callable[[sqlite3.Row], bool | None]
"""Says whether an intent's item is gone: True, False, or None when unknown."""


def build_verify_gone(conn: sqlite3.Connection) -> VerifyGone:
    """Return a `VerifyGone` that looks at the disk.

    A delete is gone once none of its files is on disk, or may be; with no delete folders
    set, or no files recorded, that cannot be told and the answer is ``None``.
    """

    def engine_gone(media_item_id: str) -> bool | None:
        roots = configured_delete_roots()
        row = conn.execute(
            "SELECT tracked_files FROM media_items WHERE id = ?", (media_item_id,)
        ).fetchone()
        if not roots or not (_parse_tracked_files(row["tracked_files"]) if row else None):
            return None
        return not _tracked_file_on_disk(conn, media_item_id, roots)

    def verify_gone(intent: sqlite3.Row) -> bool | None:
        # rationale: a reconcile must never book an item deleted on doubt;
        # any failure to look counts as "cannot tell".
        try:
            return engine_gone(intent["media_item_id"])
        except Exception as exc:
            logger.warning("delete_intent.verify_failed intent_id=%s error=%s", intent["id"], exc)
        return None

    return verify_gone


def _tracked_file_on_disk(
    conn: sqlite3.Connection,
    media_item_id: str,
    delete_roots: list[str],
    removed: Collection[str] = (),
) -> bool:
    """True when any file tracked for the item still exists locally, or may; one of
    *removed* is only looked for, as its folder may be left empty.

    With *delete_roots* set, a tracked path whose folder looks unmounted counts
    too: a missing path under a down mount proves nothing.
    """
    row = conn.execute(
        "SELECT tracked_files FROM media_items WHERE id = ?", (media_item_id,)
    ).fetchone()
    entries = _parse_tracked_files(row["tracked_files"]) if row else None
    paths = [path for entry in entries or () if isinstance(path := entry.get("path"), str) and path]
    return any(os.path.lexists(path) for path in paths) or (
        bool(delete_roots)
        and any(
            unavailable_folder(path, delete_roots)
            for path in paths
            if str(Path(path)) not in removed
        )
    )


def _engine_forgets(
    conn: sqlite3.Connection,
    item: sqlite3.Row,
    media_item_id: str,
    removed: Collection[str] | None,
) -> None:
    """Have the engine forget the title whose files an admin delete *removed*; None when it
    recorded none, and every file of the title must then be off the disk.

    A delete cut short between the unlink and the forget leaves the engine holding a title
    whose files are gone. Raises when the engine cannot be asked (off or not running yet
    included) or fails, or has a file of the title that is still on disk: the intent then stays
    pending, not booked.
    """
    engine = current.engine()
    entries = _parse_tracked_files(item["tracked_files"])
    paths = [path for entry in entries or () if isinstance(path := entry.get("path"), str) and path]
    movie = item["media_type"] == "movie"
    # The engine writes on this thread's connection, so nothing may be left open.
    conn.commit()
    season = None if movie else item["season_number"]
    targets = engine_targets(
        engine,
        [RemovalItem(media_item_id, movie, item["tmdb_id"], item["tvdb_id"], season, paths)],
    )
    for target in targets:
        gone = removed
        if gone is None:
            gone = [f.path for f in engine.files_of(target.key, target.season)]
            if left := [path for path in gone if os.path.lexists(path)]:
                raise LookupError(f"{left[0]} is still on disk")
        forget_gone(engine, target, gone)


def _end_show_keep_after(conn: sqlite3.Connection, item: sqlite3.Row) -> None:
    """End the show's keep where *item*, just booked deleted, was the last there was of it."""
    from mediaman.domain.media_actions.deletion import end_show_keep_unless_to_come

    engine = current.engine()
    title = engine.title_for(
        "tv", tmdb_id=item["tmdb_id"], tvdb_id=item["tvdb_id"], path=item["file_path"]
    )
    keys = {title.key} if title else set()
    gone = {item["season_number"]}
    end_show_keep_unless_to_come(conn, engine, item["show_rating_key"], keys, gone, None)


def _reconcile_one_intent(
    conn: sqlite3.Connection,
    intent: sqlite3.Row,
    verify_gone: VerifyGone | None = None,
    delete_roots: list[str] | None = None,
    secret_key: str = "",
) -> bool:
    """Reconcile a single pending intent.  Returns ``True`` on resolution."""
    from mediaman.shared.audit import log_audit

    intent_id = intent["id"]
    media_item_id = intent["media_item_id"]
    last_error = intent["last_error"]
    item = conn.execute(
        "SELECT title, media_type, tmdb_id, tvdb_id, season_number, file_size_bytes, "
        "file_path, tracked_files, plex_rating_key, show_rating_key "
        "FROM media_items WHERE id = ?",
        (media_item_id,),
    ).fetchone()
    if item is None:
        # The delete must have succeeded — mark intent complete.
        _complete_delete_intent(conn, intent_id)
        logger.info(
            "delete_intent.reconciled intent_id=%s media_id=%s reason=already_gone",
            intent_id,
            media_item_id,
        )
        return True
    if last_error is not None:
        # A pending intent carrying an error is a failed delete: nothing
        # confirmed it, so the item must not be booked gone.
        _fail_delete_intent(
            conn,
            intent_id,
            media_item_id,
            "Delete not confirmed; closed by cleanup",
            last_error,
        )
        logger.info(
            "delete_intent.reconciled intent_id=%s media_id=%s reason=upstream_failed",
            intent_id,
            media_item_id,
        )
        return True
    # rationale: cold-start — the reconciler processes the whole intent
    # backlog; every error must roll back the current intent's transaction
    # and leave it pending so the next run retries without aborting the rest.
    try:
        confirmed = intent["confirmed_at"] is not None
        if intent["files"] is not None and not confirmed:
            from mediaman.domain.media_actions.deletion import finish_delete

            return finish_delete(conn, intent, secret_key)
        gone = confirmed or (verify_gone is not None and bool(verify_gone(intent)))
        on_disk = gone and _tracked_file_on_disk(
            conn, media_item_id, delete_roots or [], intent_files(intent) or ()
        )
        copies = []
        if gone and not on_disk:
            from mediaman.domain.media_actions.deletion import _drop_copies, _parted_copies

            # Read first: the engine may forget the title with its files.
            copies = _parted_copies(conn, MediaDeleteSnapshot(**item))
            _engine_forgets(conn, item, media_item_id, intent_files(intent))
        if on_disk and not confirmed:
            _fail_delete_intent(
                conn, intent_id, media_item_id, _FILE_LEFT_DETAIL, _FILE_LEFT_DETAIL
            )
            logger.info(
                "delete_intent.reconciled intent_id=%s media_id=%s reason=files_remain",
                intent_id,
                media_item_id,
            )
            return True
        if gone:
            with conn:
                closed = conn.execute(
                    "UPDATE delete_intents SET completed_at = ? "
                    "WHERE id = ? AND completed_at IS NULL",
                    (now_utc().isoformat(), intent_id),
                )
                if not closed.rowcount:
                    # Another run closed it first.
                    return False
                audit_id = log_audit(
                    conn,
                    media_item_id,
                    "deleted",
                    "Confirmed gone",
                    space_bytes=item["file_size_bytes"] if confirmed else None,
                )
                record_deleted_media(
                    conn,
                    audit_id,
                    media_type=item["media_type"],
                    tmdb_id=item["tmdb_id"],
                    tvdb_id=item["tvdb_id"],
                    season_number=item["season_number"],
                    title=item["title"],
                )
                if not on_disk:
                    from mediaman.domain.engine.importing.plex_scan import plan_removed

                    plan_removed(
                        conn, item["media_type"], item["file_path"], intent_files(intent) or ()
                    )
                if on_disk:
                    # A new copy came since, or may have, so the item and its keeps stay;
                    # only the old copy's schedule is over.
                    audit_lost_removals(
                        conn,
                        "media_item_id = ? AND action = 'scheduled_deletion' "
                        "AND delete_status IS NOT 'deleting'",
                        (media_item_id,),
                        booked=True,
                    )
                    conn.execute(
                        "DELETE FROM scheduled_actions WHERE media_item_id = ? "
                        "AND action = 'scheduled_deletion' AND delete_status IS NOT 'deleting'",
                        (media_item_id,),
                    )
                else:
                    if is_protected(conn, media_item_id):
                        season = item["season_number"]
                        which = f" · Season {season}" if season else " · Specials"
                        name = item["title"] + ("" if season is None else which)
                        log_audit(
                            conn,
                            media_item_id,
                            "unprotected",
                            f"Protection removed from '{name}' by mediaman",
                        )
                    hand_keeps_to_copies(conn, media_item_id)
                    audit_lost_removals(conn, "media_item_id = ?", (media_item_id,), booked=True)
                    conn.execute(
                        "DELETE FROM scheduled_actions WHERE media_item_id = ?", (media_item_id,)
                    )
                    conn.execute(
                        "DELETE FROM watch_progress WHERE media_item_id = ?", (media_item_id,)
                    )
                    conn.execute("DELETE FROM media_items WHERE id = ?", (media_item_id,))
            if not on_disk and item["show_rating_key"]:
                try:
                    _end_show_keep_after(conn, item)
                except EngineError as exc:
                    # The delete is booked; the keep stays, which loses nothing.
                    logger.warning("delete_intent.show_keep_left intent_id=%s — %s", intent_id, exc)
            if copies:
                others = fetch_others_paths(conn, [c.path for c in copies], [media_item_id])
                _drop_copies(conn, copies, delete_roots or [], others)
            watch_catalog.clear_library_index()
            logger.info(
                "delete_intent.reconciled intent_id=%s media_id=%s reason=verified_gone",
                intent_id,
                media_item_id,
            )
            return True
        # Cut off before anything confirmed it: keep the row for the
        # operator to delete again.
        _fail_delete_intent(
            conn, intent_id, media_item_id, _INTERRUPTED_DETAIL, _INTERRUPTED_DETAIL
        )
        logger.info(
            "delete_intent.reconciled intent_id=%s media_id=%s reason=interrupted",
            intent_id,
            media_item_id,
        )
        return True
    except Exception as exc:
        logger.warning(
            "delete_intent.reconcile_failed intent_id=%s media_id=%s error=%s",
            intent_id,
            media_item_id,
            exc,
            exc_info=True,
        )
        return False


def reconcile_pending_delete_intents(
    conn: sqlite3.Connection,
    verify_gone: VerifyGone | None = None,
    *,
    started_before: str | None = None,
    delete_roots: list[str] | None = None,
    secret_key: str = "",
) -> int:
    """Find unresolved delete intents and close each one.

    What deletes put aside is looked for too, whatever becomes of the intents.

    A delete cut short is finished: the files it recorded and had not removed go now
    (``finish_delete``). One with no files recorded, whose item the optional
    *verify_gone* cannot confirm gone, is closed as failed; the media row stays. One
    confirmed before its cleanup failed is booked without asking again.

    With *started_before* (an ISO timestamp as ``now_utc().isoformat()``
    writes it) only intents started earlier are touched, so a run that
    overlaps live requests leaves their in-flight deletes alone.

    *secret_key* reads what plays on Plex, as a title playing now is not finished.

    With *delete_roots*, an item whose tracked files are missing under a folder
    that looks unmounted is kept even when its delete was confirmed.

    Takes an explicit connection so the caller can give it one owned by
    the thread it runs on.

    Returns the number of intents resolved during this call.
    """
    sql = (
        "SELECT id, media_item_id, target_id, started_at, last_error, confirmed_at,"
        " files "
        "FROM delete_intents WHERE completed_at IS NULL"
    )
    params: tuple[str, ...] = ()
    if started_before is not None:
        sql += " AND started_at < ?"
        params = (started_before,)
    pending = conn.execute(sql, params).fetchall()
    resolved = 0
    try:
        for row in pending:
            if _reconcile_one_intent(conn, row, verify_gone, delete_roots, secret_key):
                resolved += 1
    finally:
        aside.free(conn)
    return resolved


def reconcile_before_scan(conn: sqlite3.Connection, secret_key: str = "") -> None:
    """Close the delete intents a failed cleanup or a crash left open, before a scan runs.

    An open intent holds its item through the scan. A delete that may still be
    in flight is left to its request. A failure is logged: it must not stop
    the scan.
    """
    # rationale: housekeeping before a scan; a scan must run even when it fails.
    try:
        reconcile_pending_delete_intents(
            conn,
            verify_gone=build_verify_gone(conn),
            started_before=(now_utc() - _IN_FLIGHT).isoformat(),
            delete_roots=configured_delete_roots(),
            secret_key=secret_key,
        )
    except Exception:
        logger.exception("delete-intent reconciliation failed before a scan; continuing")
        if conn.in_transaction:
            conn.rollback()
