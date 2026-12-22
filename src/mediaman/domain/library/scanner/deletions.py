"""Deletion executor — removes files and reconciles the DB.

mediaman removes a title's files itself, once the download engine has forgotten them; while
the engine cannot be asked, off or not running yet, nothing is deleted.

All deletion-time concerns live here:

* Stuck-state recovery (recover_stuck_deletions) for rows left in
  the ``deleting`` state by a previous crash between the on-disk rm and
  the DB cleanup commit.
* Allowlist enforcement via repository.read_delete_allowed_roots_setting.
* The two-phase delete loop, which holds no SQLite write lock while the disk is read.
* The record of which delete roots or folders the last pass found
  missing or empty, for the storage panel.

Imports repository; MUST NOT import fetch or
engine (see engine.py header).
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypedDict

from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EngineUnavailable,
    MediaFile,
    TitleKey,
)
from mediaman.domain.eviction.playing import PlayingNow, playing_now
from mediaman.domain.eviction.removed import note_removal
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.library.scanner import repository
from mediaman.domain.library.scanner.repository import DeletionRow
from mediaman.domain.library.scanner.repository.rekeyed import (
    Ids,
    cancel_kept_deletion,
    fetch_title,
    files_held_for_gone_titles,
    ids_match,
    is_kept_deletion,
    is_watched_lately,
    title_files,
    title_ids,
    was_held_since_scheduled,
)
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    DELETION_ACTION,
    audit_lost_removal,
    book_deletion,
    book_removed_files,
    claim_due_deletion,
    claim_due_deletions_under,
    clear_removal_intent,
    fetch_deletion,
    fetch_due_deletions_under,
    fetch_eviction_ids,
    fetch_media_held_outside_pass,
    fetch_tracked_paths_in_folders,
    is_claimed_deletion,
    is_fully_removed,
    is_latest_audit,
    record_removal_intent,
    record_removed_files,
    tracked_paths,
)
from mediaman.platform.storage import (
    DeletionRefused,
    TrackedFilesResult,
    delete_tracked_files,
    path_on_delete_root_device,
    path_within_delete_roots,
    remove_empty_folders,
    unavailable_folder,
)
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.audit import log_audit
from mediaman.shared.delete_root_state import read_delete_root_state, write_delete_root_state
from mediaman.shared.settings_reader import plex_is_configured
from mediaman.shared.time import now_utc

if TYPE_CHECKING:
    from datetime import datetime

    from mediaman.domain.library.scanner.import_dates import ImportDates

logger = logging.getLogger(__name__)

_RECORD_ATTEMPTS = 3


class DeletionResult(TypedDict):
    deleted: int
    reclaimed_bytes: int


_SEASON_FOLDER = re.compile(r"(?:season|series|s)[ ._-]*(\d+)", re.IGNORECASE)


def _season_of_folder(folder: str) -> int | None:
    """Return the season number *folder*'s name plainly gives, else None."""
    name = os.path.basename(folder)
    if name.lower() == "specials":
        return 0
    match = _SEASON_FOLDER.fullmatch(name)
    return int(match.group(1)) if match else None


def _folder_limit(row: DeletionRow, path: str) -> str:
    """Return the highest folder a bare-folder walk from tracked file *path* may remove.

    A film's own folder; for a season, the series folder above a season
    folder, or the folder holding the episodes when it is not plainly a
    season folder (a show stored without season folders), so the walk never
    climbs above the show. A parent named like a season folder too may be a
    show stored without season folders, so the walk stays below it. The
    storage layer refuses a limit that is a delete root or above one.
    """
    folder = os.path.dirname(path)
    parent = os.path.dirname(folder)
    if (
        row.media_type != "movie"
        and row.season_number is not None
        and _season_of_folder(folder) == row.season_number
        and _season_of_folder(parent) is None
    ):
        return parent
    return folder


def _first_unavailable(paths: list[str], allowed_roots: list[str]) -> str | None:
    """Return the folder found missing or empty above any of *paths*, else None."""
    # One check per folder: files beside each other share the answer.
    for path in {os.path.dirname(path): path for path in paths}.values():
        if (folder := unavailable_folder(path, allowed_roots)) is not None:
            return folder
    return None


def _stamp(path: str) -> list[int] | None:
    """Return what tells the file at *path* from any put there after it, or None when there is none.

    A new file may reuse the inode, the size and a set modification time; its
    change time cannot be set. The last number tells its folder.
    """
    try:
        found = os.lstat(path)
        folder = os.stat(os.path.dirname(path))
    except (FileNotFoundError, NotADirectoryError):
        return None
    return [found.st_ino, found.st_ctime_ns, folder.st_ino]


def _saw_it_go(path: str, stamp: list[int]) -> bool:
    """Return True when the folder *path* was in is there and no longer holds its file.

    A folder moved away, or the bare mount point of one unmounted, tells nothing; nor
    does one that holds the file under another name.
    """
    inode, _, folder_inode = stamp
    folder = os.path.dirname(path)
    try:
        with os.scandir(folder) as entries:
            there = [entry.inode() for entry in entries]
        return inode not in there and (bool(there) or os.stat(folder).st_ino == folder_inode)
    except OSError:
        return False


def _stamps(rows: list[DeletionRow]) -> dict[str, list[int] | None]:
    """Return the stamp of each tracked file of *rows*; one that cannot be read counts as not there."""
    stamps: dict[str, list[int] | None] = {}
    for row in rows:
        for path in tracked_paths(row) or []:
            try:
                stamps[str(Path(path))] = _stamp(path)
            except (OSError, ValueError):
                stamps[str(Path(path))] = None
    return stamps


def _settle_intent(
    conn: sqlite3.Connection, row: DeletionRow, allowed_roots: list[str]
) -> DeletionRow | None:
    """Return *row* with the files its cut-off removal took recorded as removed.

    Those are the files it was about to remove that are gone from their
    folder. Their bytes are not credited: nobody counted them. While the disk
    cannot say what became of one, nothing is recorded, so the row still has
    its intent and is held until a scan says where its files are.

    Any other file at such a path, or a tracked one that was not there, may be a
    new copy: nothing proves it is what was due. The deletion is then cancelled,
    with only the files gone booked, so the item waits for a scan to schedule it
    afresh, and None returned.
    """
    if not row.removal_intent:
        return row
    expected = {path: stamp for path, stamp in row.removal_intent.items() if stamp}
    try:
        now = {path: _stamp(path) for path in expected}
    except OSError:
        return row
    absent = {path for path, stamp in now.items() if stamp is None}
    taken = {
        path
        for path in absent
        if path_within_delete_roots(path, allowed_roots) and _saw_it_go(path, expected[path])
    }
    changed = any(stamp not in (None, expected[path]) for path, stamp in now.items()) or (
        taken != absent
        and any(
            str(Path(path)) not in expected and os.path.lexists(path)
            for path in tracked_paths(row) or []
        )
    )
    if not changed and taken != absent:
        return row
    if taken:
        removed = row.removed_paths | taken
        left = (row.left_paths or frozenset()).union(row.removal_intent) - removed
        sizes = {**row.removed_sizes, **_tracked_sizes(row)}
        record_removed_files(conn, row.id, removed, row.removed_bytes, sizes, left)
        row = replace(row, removed_paths=removed, removed_sizes=sizes, left_paths=left)
    else:
        clear_removal_intent(conn, row.id)
    row = replace(row, removal_intent={})
    if not changed or row.action != DELETION_ACTION:
        return row
    logger.warning(
        "engine.delete.files_changed id=%s media_id=%s path=%r — its removal was cut off and "
        "its files are not those that were due; cancelling its deletion",
        row.id,
        row.media_item_id,
        row.file_path,
    )
    if row.removed_paths:
        book_deletion(conn, row, "Deleted (recovered)", row.removed_bytes or None)
    repository.delete_scheduled_action(conn, row.id)
    log_audit(
        conn,
        row.media_item_id,
        "delete_refused",
        f"Not deleted: {row.title} — its removal was cut off and its files changed since, so "
        "its scheduled deletion is cancelled",
    )
    return None


def recover_stuck_deletions(conn: sqlite3.Connection, *, book: bool = True) -> list[DeletionRow]:
    """Reconcile ``scheduled_actions`` rows left in the ``deleting`` state.

    Runs at the start of a live ``DeletionExecutor.execute`` pass (never under
    dry-run) and at scheduler startup. Per row, by what is on disk:

    * No tracked files recorded, or any tracked file still present: reset to
      ``pending`` so a later pass retries.
    * An absent file outside the configured delete roots: mediaman could not
      have removed it, so no "deleted N bytes" row is fabricated (it would
      corrupt the audit trail and reclaimed-bytes stats). Reset to ``pending``
      and log loudly.
    * An absent file whose delete root is missing or empty: the media mount is
      likely down and absence proves nothing. Reset to ``pending``. These two
      cases look only at files not recorded as removed.
    * An absent file not recorded as removed by this deletion (it may only have
      moved): reset to ``pending`` and audit once that it waits for a scan.
    * Every tracked file absent and recorded as removed: the removal finished
      but its bookkeeping was never committed. Audit the recorded bytes and drop
      the row; folders holding only artwork do not count as files. If a keep or
      snooze was written over the row meanwhile, the keep stands: reset to
      ``pending`` and the live pass books it.

    Before any of that, a row whose removal has no recorded outcome counts files gone from their folder as
    removed by it, and is cancelled if its files are not those that were due
    (_settle_intent).

    With *book* False a row that would be booked goes back to ``pending`` with
    its record kept, so the next live pass books it and has the engine forget
    it; startup recovery does not wait for the engine.

    Idempotent and deletes no media files. Each row is committed before the next row's disk checks, so a
    hung mount never holds the write lock. Returns the rows booked as deleted.
    """
    booked: list[DeletionRow] = []
    # Read the allowlist once so the file-absent branch can confirm the
    # stored paths were ever deletable before crediting freed bytes.
    allowed_roots = repository.read_delete_allowed_roots_setting(conn)
    rows = repository.fetch_stuck_deletions(conn)
    if not rows:
        return booked

    for row in rows:
        settled = _settle_intent(conn, row, allowed_roots)
        # Before the disk is read again, so a hung mount cannot hold the write lock.
        conn.commit()
        if settled is None:
            continue
        row = settled
        paths = tracked_paths(row)
        # A file this deletion removed is expected to be gone, whatever became of its
        # root since, and the folder walk after it may have emptied the folder above.
        unrecorded = [p for p in paths or () if str(Path(p)) not in row.removed_paths]
        if row.removal_intent and (paths is None or unrecorded):
            # Still not settled: the pass says why it waits.
            repository.mark_delete_status(conn, row.id, "pending")
        elif paths is None:
            logger.warning(
                "engine.delete.recover id=%s — no tracked files recorded, reverting "
                "status to 'pending'",
                row.id,
            )
            repository.mark_delete_status(conn, row.id, "pending")
        elif any(os.path.lexists(path) for path in paths):
            logger.warning(
                "engine.delete.recover id=%s path=%r — tracked files still present, "
                "reverting status to 'pending'",
                row.id,
                row.file_path,
            )
            repository.mark_delete_status(conn, row.id, "pending")
        elif not all(path_within_delete_roots(path, allowed_roots) for path in unrecorded):
            # Files are gone but an unrecorded path was never inside an allowed root —
            # mediaman did not (and could not) delete it. Do NOT write a
            # phantom "deleted" audit row. Reset to pending and shout.
            logger.error(
                "engine.delete.recover id=%s path=%r — files absent but a tracked path "
                "is outside the configured delete roots (the delete_allowed_roots setting or "
                "MEDIAMAN_DELETE_ROOTS), or no roots are configured. Refusing to fabricate a "
                "'deleted' audit entry; "
                "reverting status to 'pending' for operator review.",
                row.id,
                row.file_path,
            )
            repository.mark_delete_status(conn, row.id, "pending")
        elif (unavailable := _first_unavailable(unrecorded, allowed_roots)) is not None:
            logger.error(
                "engine.delete.recover id=%s path=%r — files absent but their delete "
                "root is missing or empty (media mount down?); reverting status "
                "to 'pending' instead of booking it as deleted.",
                row.id,
                row.file_path,
            )
            _audit_root_unavailable(conn, row, unavailable)
            repository.mark_delete_status(conn, row.id, "pending")
        elif unrecorded:
            logger.warning(
                "engine.delete.recover id=%s path=%r — files gone, but this deletion did not "
                "record removing them all; reverting status to 'pending' until a scan "
                "records where they are",
                row.id,
                row.file_path,
            )
            _audit_once(
                conn,
                row,
                "delete_awaiting_scan",
                f"Not deleted yet: {row.title} — its files are gone, but mediaman did not "
                "record removing them; the deletion waits for the next scan to record "
                "where they are",
            )
            repository.mark_delete_status(conn, row.id, "pending")
        elif row.action != DELETION_ACTION:
            logger.warning(
                "engine.delete.recover id=%s path=%r action=%r — files gone, but the "
                "item was kept during its removal; keeping the row",
                row.id,
                row.file_path,
                row.action,
            )
            repository.mark_delete_status(conn, row.id, "pending")
        elif not book:
            logger.warning(
                "engine.delete.recover id=%s path=%r — files already gone; reverting status "
                "to 'pending' for the next live pass to book",
                row.id,
                row.file_path,
            )
            repository.mark_delete_status(conn, row.id, "pending")
        else:
            logger.warning(
                "engine.delete.recover id=%s path=%r — files already gone, completing cleanup",
                row.id,
                row.file_path,
            )
            audit_lost_removal(conn, row, booked=True)
            book_deletion(conn, row, "Deleted (recovered)", row.removed_bytes or None)
            booked.append(row)
        conn.commit()
    return booked


def why_not_deletable(path: str, allowed_roots: list[str]) -> str | None:
    """Why ``delete_tracked_files`` would refuse or fail to remove *path*, or None when it
    would not. Read before anything is removed or forgotten, so a title is never left half gone.
    """
    if not path_within_delete_roots(path, allowed_roots):
        return f"{path} is not inside a delete folder"
    if os.path.islink(path):
        return f"{path} is a symlink"
    if os.path.lexists(path) and not os.path.isfile(path):
        return f"{path} is not a regular file"
    if not path_on_delete_root_device(path, allowed_roots):
        return f"{path} is on another disk than its delete folder"
    folder = os.path.dirname(path)
    if os.path.lexists(path) and not os.access(folder, os.W_OK | os.X_OK):
        return f"mediaman cannot remove files in {folder}: it is not allowed to write there"
    return None


def _norm(path: str) -> str:
    return os.path.normpath(path)


def _within(path: str, folder: str) -> bool:
    folder = _norm(folder) if folder else ""
    path = _norm(path)
    return bool(folder) and (path == folder or path.startswith(folder.rstrip(os.sep) + os.sep))


_ALL_SHARED = "every file of it also holds episodes of another season, which stays"
_USED_ELSEWHERE = "another title uses its files, so they stay"


class EngineItem(NamedTuple):
    """A library item about to be removed, as the download engine is asked about it."""

    movie: bool
    tmdb_id: int | None
    tvdb_id: int | None
    #: None for a movie.
    season: int | None
    #: The files Plex lists for it.
    paths: list[str]


@dataclass(frozen=True)
class EngineTarget:
    """A movie or season the engine forgets once its *files* are off the disk."""

    key: TitleKey
    season: int | None
    files: tuple[MediaFile, ...]


@dataclass(frozen=True)
class EngineRemoval:
    """What the engine holds of items about to be removed.

    ``shared`` are the files that also hold an episode of a season that stays; ``kept`` those
    and every other file the engine tracks for another title: none of them may be removed.
    """

    targets: tuple[EngineTarget, ...]
    shared: frozenset[str]
    kept: frozenset[str]


def _engine_item(row: DeletionRow) -> EngineItem:
    movie = row.media_type == "movie"
    return EngineItem(
        movie,
        row.tmdb_id,
        row.tvdb_id,
        None if movie else row.season_number,
        list(tracked_paths(row) or []),
    )


class _Removal(NamedTuple):
    """What the engine says of a removal, the files looked at, the paths of them and of other
    titles that are kept, and those that go."""

    found: EngineRemoval
    entries: list[dict[str, Any]]
    protected: set[str]
    goes: set[str]


def read_engine_removal(engine: Engine, items: Iterable[EngineItem]) -> EngineRemoval:
    """What the engine holds of *items*, read before any file goes.

    A title counts as an item's only when its folder holds a file Plex lists: one found by its
    id alone is another copy, elsewhere, which stays as it is. Paths are normalised.

    Raises:
        EngineError: when the engine cannot be asked.
    """
    found: dict[tuple[TitleKey, int | None], tuple[MediaFile, ...]] = {}
    for item in items:
        title = engine.title_for(
            "movie" if item.movie else "tv",
            tmdb_id=item.tmdb_id,
            tvdb_id=item.tvdb_id,
            path=item.paths[0] if item.paths else None,
        )
        if title is None or not any(_within(path, title.folder) for path in item.paths):
            continue
        try:
            found[(title.key, item.season)] = engine.files_of(title.key, item.season)
        except ValueError:
            # A season the engine does not have: there is nothing of it to forget.
            continue
    closing: dict[TitleKey, set[int | None]] = {}
    for key, season in found:
        closing.setdefault(key, set()).add(season)
    shared: set[str] = set()
    for key, seasons in closing.items():
        if key.kind == "tv" and None not in seasons:
            shared |= {
                _norm(f.path)
                for f in engine.files_of(key)
                if any(episode.season not in seasons for episode in f.episodes)
            }
    own = {_norm(f.path) for files in found.values() for f in files}
    held = {_norm(path) for path in engine.imported_at()} - own
    targets = tuple(
        EngineTarget(key, season, tuple(f for f in files if _norm(f.path) not in shared))
        for (key, season), files in found.items()
    )
    return EngineRemoval(targets, frozenset(shared), frozenset(shared | held))


# rationale: four distinct exception types (DeletionRefused, FileNotFoundError,
# PermissionError/OSError, Exception) each require different recovery
# actions; splitting by exception type would separate try from except.
def _delete_files_on_disk(
    conn: sqlite3.Connection,
    row: DeletionRow,
    tracked_files: list[dict[str, Any]],
    allowed_roots: list[str],
    protected_paths: set[str],
    removed_paths: set[str],
    closing: list[DeletionRow],
) -> TrackedFilesResult | None:
    """Remove *tracked_files*, those of the *closing* rows, with their sidecars.

    A tracked file in *removed_paths*, already removed by an earlier pass,
    still has its sidecars swept, so one that failed to go then goes now.

    Returns what was removed, or None on an error: the row is then left in
    the appropriate state so the caller can ``continue`` to the next row. A failed removal
    goes back to ``pending``: the pass reads its rows once, so the next pass
    retries it. ``deleting`` means a removal running now, or a leftover whose
    files are already gone (missing at the rm, or a crash) awaiting recovery.  All
    try/except branches are contained here so no except clause is ever
    stranded in a different scope from its try.
    """
    try:
        result = delete_tracked_files(
            tracked_files,
            allowed_roots=allowed_roots,
            protected_paths=protected_paths,
            sweep_sidecars_of=removed_paths,
            note=partial(note_removal, conn),
        )
    except DeletionRefused as exc:
        # Safety refusal: the path or its mount is wrong, but the
        # action row is still valid — reset to pending so a later
        # run (e.g. once the operator fixes the path) can retry.
        logger.error("Refusing to delete '%s': %s", row.file_path, exc)
        for done in closing:
            clear_removal_intent(conn, done.id)
        repository.mark_delete_status(conn, row.id, "pending")
        detail = f"Not deleted: {row.title} — {exc}"
        # The refusal repeats every pass until something changes; audit it once.
        if not is_latest_audit(conn, row.media_item_id, "delete_refused", detail):
            log_audit(conn, row.media_item_id, "delete_refused", detail)
        conn.commit()
        return None
    except FileNotFoundError as exc:
        # The file vanished between fetch and rm, maybe deleted
        # out-of-band. Leave the row in 'deleting' for the next
        # run's recover_stuck_deletions: it books the deletion
        # only once _settle_intent has recorded the files as
        # removed, and otherwise resets the row or cancels it.
        logger.info(
            "engine.delete.file_missing id=%s path=%r — "
            "leaving row in 'deleting' state; next run will "
            "complete cleanup via recover_stuck_deletions: %s",
            row.id,
            row.file_path,
            exc,
        )
        return None
    except (PermissionError, OSError) as exc:
        # Likely permanent without operator intervention
        # (read-only filesystem, ACL refusal, low-level I/O
        # error, IsADirectoryError, etc.). Audit it now so the
        # failure is visible to the operator without waiting
        # for the next scan.
        logger.exception(
            "engine.delete.permanent_failure id=%s path=%r — "
            "resetting row to 'pending' for the next run to "
            "retry (file may need manual intervention)",
            row.id,
            row.file_path,
        )
        repository.mark_delete_status(conn, row.id, "pending")
        log_audit(
            conn,
            row.media_item_id,
            "delete_failed_permanent",
            f"Permanent delete error: {row.title} — {exc.__class__.__name__}: {exc}",
        )
        conn.commit()
        return None
    except Exception as exc:
        # Unexpected exception type. Log + audit and treat as
        # permanent so the operator can investigate.
        logger.exception(
            "engine.delete.unexpected_failure id=%s path=%r — "
            "resetting row to 'pending' for the next run to "
            "retry (programming error or unhandled exception)",
            row.id,
            row.file_path,
        )
        repository.mark_delete_status(conn, row.id, "pending")
        log_audit(
            conn,
            row.media_item_id,
            "delete_failed_permanent",
            f"Unexpected delete error: {row.title} — {exc.__class__.__name__}: {exc}",
        )
        conn.commit()
        return None
    return result


def _remove_bare_folders(
    conn: sqlite3.Connection,
    row: DeletionRow,
    removed: list[str],
    allowed_roots: list[str],
    folder_limits: dict[str, str],
) -> None:
    """Remove the folders *removed* left bare; a failure is logged and audited, never raised."""
    # A sidecar shares its video's folder, so it shares the limit too.
    boundaries = {
        path: limit
        for path in removed
        if (limit := folder_limits.get(os.path.dirname(path))) is not None
    }
    try:
        remove_empty_folders(removed, allowed_roots=allowed_roots, boundaries=boundaries)
    # rationale: the files are already gone, so whatever goes wrong here must
    # not stop the pass booking them.
    except Exception as exc:
        logger.exception(
            "engine.delete.folders_failed id=%s path=%r — files removed, but removing the "
            "folders they left bare failed",
            row.id,
            row.file_path,
        )
        _audit_once(
            conn,
            row,
            "delete_folders_failed",
            f"Folders left: {row.title} — its files were removed, but the folders they left "
            f"bare could not be removed ({exc.__class__.__name__}: {exc})",
        )


def _tracked_sizes(row: DeletionRow) -> dict[str, int]:
    """Return the size the scan recorded for each of *row*'s tracked files that has one."""
    sizes = {}
    for entry in row.tracked_files or []:
        path, size = entry.get("path"), entry.get("size")
        if isinstance(path, str) and isinstance(size, int) and not isinstance(size, bool):
            sizes[str(Path(path))] = size
    return sizes


def _unavailable(path: str, allowed_roots: list[str]) -> str | None:
    """Name the folder found missing or empty when the target is gone, else None.

    None too for a path outside the delete roots: its mount is not the cause,
    and the removal refuses it with that reason.
    """
    if os.path.lexists(path) or not path_within_delete_roots(path, allowed_roots):
        return None
    return unavailable_folder(path, allowed_roots)


def _audit_once(
    conn: sqlite3.Connection, row: DeletionRow, action: str, detail: str, **kw: Any
) -> None:
    # A hold repeats every pass until something changes; audit it once.
    if not is_latest_audit(conn, row.media_item_id, action, detail):
        log_audit(conn, row.media_item_id, action, detail, **kw)


def _audit_files_unrecorded(conn: sqlite3.Connection, row: DeletionRow) -> None:
    _audit_once(
        conn,
        row,
        "delete_awaiting_scan",
        f"Not deleted yet: {row.title} — its files are not recorded yet; the deletion "
        "waits for the next scan to record them",
    )


def _audit_unsettled(conn: sqlite3.Connection, row: DeletionRow) -> None:
    _audit_once(
        conn,
        row,
        "delete_awaiting_scan",
        f"Not deleted yet: {row.title} — its removal was cut off and what it took is not known "
        "yet; the deletion waits for a scan to record where its files are",
    )


def _files(count: int) -> str:
    return f"{count} file" if count == 1 else f"{count} files"


def _audit_files_left(conn: sqlite3.Connection, row: DeletionRow, left: _FilesLeft) -> None:
    parts = []
    if left.not_found:
        parts.append(f"{_files(left.not_found)} not found at stored path")
    if left.protected:
        parts.append(f"{_files(left.protected)} kept because another item tracks them")
    if left.failed:
        parts.append(f"{_files(len(left.failed))} could not be removed ({left.failed[0]})")
    then = (
        "the deletion waits for the next scan to record where they are"
        if left.not_found
        else "the next pass tries again"
    )
    _audit_once(
        conn,
        row,
        "delete_incomplete",
        f"Not deleted yet: {row.title} — {'; '.join(parts)}; {then}",
    )


@dataclass(frozen=True)
class _FilesLeft:
    """The files of one item a removal left on disk, by why."""

    not_found: int
    protected: int
    failed: list[str]

    def __bool__(self) -> bool:
        return bool(self.not_found or self.protected or self.failed)


def _files_left(row: DeletionRow, result: TrackedFilesResult, tracked: set[str]) -> _FilesLeft:
    """Return what *result* left of *row*'s files; *tracked* holds every closing row's paths.

    A failed sidecar counts against each row with a tracked file in its folder.
    A file an earlier pass of this deletion removed is not left, though not found.
    """
    own = {str(Path(path)) for path in tracked_paths(row) or []}
    folders = {os.path.dirname(path) for path in own}
    missing = own - row.removed_paths
    return _FilesLeft(
        not_found=sum(1 for path in result.not_found if str(Path(path)) in missing),
        protected=sum(1 for path in result.skipped_protected if str(Path(path)) in own),
        failed=[
            reason
            for path, reason in result.failed
            if str(Path(path)) in own
            or (str(Path(path)) not in tracked and os.path.dirname(path) in folders)
        ],
    )


def _own_removed(row: DeletionRow, result: TrackedFilesResult) -> set[str]:
    """Return *row*'s tracked files that *result* removed."""
    removed = {str(Path(path)) for path in result.removed}
    return {str(Path(path)) for path in tracked_paths(row) or []} & removed


def _joined(mine: TrackedFilesResult, theirs: TrackedFilesResult) -> TrackedFilesResult:
    """Return what two removals took between them."""
    return TrackedFilesResult(
        removed=[*mine.removed, *theirs.removed],
        bytes_freed=mine.bytes_freed + theirs.bytes_freed,
        not_found=[*mine.not_found, *theirs.not_found],
        skipped_protected=[*mine.skipped_protected, *theirs.skipped_protected],
        failed=[*mine.failed, *theirs.failed],
    )


def _unavailable_for(row: DeletionRow, allowed_roots: list[str]) -> str | None:
    """Name the folder found missing or empty above *row*'s files, else None.

    The tracked files' folders decide; ``file_path`` stands in until a scan
    records the files. A file an earlier pass of this deletion removed is
    expected to be gone, so it says nothing about the mount.
    """
    stored = row.file_path or ""
    tracked = tracked_paths(row)
    if tracked is not None:
        paths = [path for path in tracked if str(Path(path)) not in row.removed_paths]
    else:
        paths = [stored] if stored.strip() else []
    # One check per folder: files beside each other share the answer.
    for path in {os.path.dirname(path): path for path in paths}.values():
        if (folder := _unavailable(path, allowed_roots)) is not None:
            return folder
    return None


def _new_copy(row: DeletionRow) -> bool:
    """Return True when the disk holds a copy of *row*'s item that came after its removal began.

    A file this deletion removed is there again, or its item tracks a file
    that was not among those still to remove.
    """
    if any(os.path.lexists(path) for path in row.removed_paths):
        return True
    if not row.removed_paths or row.left_paths is None:
        return False
    known = row.removed_paths | row.left_paths
    return any(
        str(Path(path)) not in known and os.path.lexists(path) for path in tracked_paths(row) or []
    )


# Audit rows about a folder rather than an item carry this prefix and the
# folder, so each folder's row is deduped on its own.
_FOLDER_AUDIT_ID = "_delete_root:"


def _record_folders_unavailable(conn: sqlite3.Connection, waiting: dict[str, list[int]]) -> None:
    """Store *waiting* (folder -> ids of the rows held back) and audit how it differs from the last pass.

    A folder newly held, or holding a different count, gets a row; a folder no
    longer held gets one saying nothing waits on it any more, which does not
    mean it has content: its last waiting row may simply have gone.
    """
    previous = read_delete_root_state(conn)
    write_delete_root_state(conn, {f: len(ids) for f, ids in waiting.items()}, waiting)
    for folder, ids in waiting.items():
        count = len(ids)
        if previous.get(folder) == count:
            continue
        items = "1 scheduled deletion waits" if count == 1 else f"{count} scheduled deletions wait"
        log_audit(
            conn,
            _FOLDER_AUDIT_ID + folder,
            "delete_root_unavailable",
            f"Delete root or folder '{folder}' is missing or empty, so the media mount may "
            f"be down; {items} until it has content again",
        )
    for folder in previous.keys() - waiting.keys():
        log_audit(
            conn,
            _FOLDER_AUDIT_ID + folder,
            "delete_root_available",
            f"Delete root or folder '{folder}': no scheduled deletions wait on it any more",
        )


def _audit_root_unavailable(conn: sqlite3.Connection, row: DeletionRow, folder: str) -> None:
    detail = (
        f"Not deleted yet: {row.title} — {folder} is missing or empty, so the media "
        "mount may be down; the deletion waits until that folder has content again"
    )
    _audit_once(conn, row, "delete_root_unavailable", detail)


# What the history says of a title whose keep or watch holds a file: the deletion waits for it.
_GONE = "Plex lists no more"
# What it says of a deletion that waits for a library, and of one whose library is unticked.
_UNLISTED_LIBRARY = "library Plex does not list now"
_UNSELECTED = "its library is not selected in Settings"
# A deletion that waited for one of these is decided afresh once the wait is over.
_ENDS_NOTICE = (_GONE, _UNLISTED_LIBRARY, _UNSELECTED)
# What it says of a title of a library Plex does not list now.
_WAITS_FOR_LIBRARY = (
    "the deletion waits while mediaman still has that one and Plex does not list its library"
)


class _Title(NamedTuple):
    """What tells whether two items are one title; its files as normalised paths."""

    is_film: bool
    ids: Ids
    files: set[str]
    is_kept: bool
    is_watched_lately: bool

    def may_be(self, other: _Title) -> bool:
        return self.is_film == other.is_film and (
            ids_match(self.ids, other.ids) or not self.files.isdisjoint(other.files)
        )


def _title(conn: sqlite3.Connection, media_id: str, inactivity_days: int) -> _Title | None:
    title = fetch_title(conn, media_id)
    if title is None:
        return None
    return _Title(
        title["media_type"] == "movie",
        title_ids(title),
        set(map(os.path.normpath, title_files(title))),
        repository.is_protected(conn, media_id)
        or repository.is_show_kept_pure(conn, title["show_rating_key"]),
        is_watched_lately(conn, media_id, inactivity_days),
    )


#: What a claimed row can have against its removal, in the order it is asked.
_Obstacle = Literal["waits", "released", "no path", "unsettled", "unrecorded"]


class _MayNotGo(Exception):
    """A removal is refused, or with *waits* is to be tried again; its text says why."""

    def __init__(self, why: str, *, waits: bool = False) -> None:
        super().__init__(why)
        self.waits = waits


class DeletionExecutor:
    """Executes pending deletions whose grace period has elapsed.

    Runs the deletion loop:
    allowlist read, stuck-state recovery, two-phase on-disk rm, audit
    logging, and
    the record of delete roots or folders found missing or empty.

    Args:
        conn: Open SQLite connection.
        dry_run: When True, skip the on-disk rm (and the row deletion +
            audit-log entry that would normally follow). A
            ``dry_run_skip`` audit row is written instead so an operator
            can see what *would* have been deleted; the record of roots or
            folders found missing or empty is still refreshed. Snooze cleanup is
            controlled separately via ``cleanup_snoozes``.
        cleanup_snoozes: When True (default), expired snoozes are
            removed so the items re-enter the scan pipeline. Set to
            False when the caller is performing a true dry-run preview
            and must not mutate ``scheduled_actions``.
        inactivity_days: Days without a watch before the scan schedules a title.
        read_sessions: Reads what plays on Plex now; raises when Plex cannot say.
            Without it, a Plex that is set up cannot be read, so the scheduled
            pass deletes nothing.
    """

    def __init__(
        self,
        *,
        conn: sqlite3.Connection,
        dry_run: bool = False,
        cleanup_snoozes: bool = True,
        inactivity_days: int = 30,
        read_sessions: Callable[[], Sequence[PlexSession]] | None = None,
        roots: list[str] | None = None,
    ) -> None:
        self._conn = conn
        # The folders files may go from, those of the settings unless given.
        self._roots = roots
        self._read_sessions = read_sessions
        # What plays now, read once by the scheduled pass; None in a pass run for the evictor.
        self._playing: PlayingNow | None = None
        # The rows the evictor lined up, which the scheduled pass leaves to it.
        self._evicting: frozenset[int] = frozenset()
        self._dry_run = dry_run
        self._cleanup_snoozes = cleanup_snoozes
        self._inactivity_days = inactivity_days
        # Action row id -> the folder found missing or empty that holds it back.
        self._waiting: dict[int, str] = {}
        self._unread_libraries: Collection[str] = ()
        self._gone_libraries: Collection[str] = ()
        # The titles of the libraries Plex does not list now.
        self._gone_titles: list[_Title] = []
        # The scan's added dates, which say whose date it could not read.
        self._import_dates: ImportDates | None = None
        # The files held for titles removed from the library: True by a keep, False by a watch.
        self._held_files: dict[str, bool] = {}
        # The download engine, resolved at the start of each live pass.
        self._engine: Engine

    def execute(
        self,
        *,
        unread_libraries: Collection[str] = (),
        gone_libraries: Collection[int] = (),
        import_dates: ImportDates | None = None,
        only: Collection[int] | None = None,
    ) -> DeletionResult:
        """Run the deletion pass; the items of *unread_libraries* (Plex ids) wait.

        With *only*, the pass takes no due row but those of these ids; the evictor
        removes one title at a time and reads the disk between them.

        So does an item that may be one of *gone_libraries*, those with items stored
        that Plex does not list: while their items are stored, what keeps them
        has not come to it. And one with a file that a keep or a late watch of a
        title removed from the library still holds: a title listed with that file
        may be one the keep or the watch is never given to. And one whose
        added date *import_dates* could not read: it may have a new episode
        since it was scheduled.

        Returns a dict with ``deleted`` count and ``reclaimed_bytes``
        total. Cleans up expired snoozes before returning unless
        ``cleanup_snoozes`` was set to ``False`` at construction, ensuring
        a real dry-run preview never mutates ``scheduled_actions``.

        Pipeline:
        1. Recover stuck rows (skipped in dry-run — preview mutates nothing).
        2. Dry-run: write a ``dry_run_skip`` audit per pending row not kept,
           record which roots or folders would hold rows back, and stop.
        3. Live: load allowlist (fail closed if unset), then for each row
           mark 'deleting', delete its tracked files, commit the audit.
        4. Live: record which roots or folders held rows back, for the storage panel.
        5. Clean up expired snoozes unless dry-run.

        A live pass removes each title's files once the engine has forgotten them; while
        downloads are switched off, the engine is not running yet, or Sonarr or Radarr still
        holds the library, it deletes nothing.
        """
        now = now_utc()
        if not self._dry_run:
            if library_still_in_arr(self._conn):
                logger.warning(
                    "engine.delete.library_not_moved_in — Sonarr or Radarr is set up and its "
                    "library was never brought in; deleting nothing"
                )
                return {"deleted": 0, "reclaimed_bytes": 0}
            try:
                self._engine = current.engine()
            except EngineUnavailable as exc:
                logger.warning(
                    "engine.delete.engine_unavailable — %s Deleting nothing this pass", exc
                )
                return {"deleted": 0, "reclaimed_bytes": 0}
        self.take_up(unread_libraries, gone_libraries, import_dates)
        rows = self._recover_then_fetch_pending(now)
        if only is not None:
            rows = [row for row in rows if row.id in only]
        elif rows:
            # The evictor checks what plays and whether the disk needs room before it removes.
            self._evicting = frozenset(fetch_eviction_ids(self._conn))
            rows = [row for row in rows if row.id not in self._evicting]
            self._playing = playing_now(self._conn, self._plex_sessions)
            if not self._playing.readable:
                logger.warning(
                    "engine.delete.playing_unknown — what plays on Plex cannot be read; "
                    "deleting nothing this pass"
                )
                return {"deleted": 0, "reclaimed_bytes": 0}
        if self._dry_run:
            self._preview(rows, now)
            return {"deleted": 0, "reclaimed_bytes": 0}
        return self._execute_live(rows, now)

    def take_up(
        self,
        unread_libraries: Collection[str] = (),
        gone_libraries: Collection[int] = (),
        import_dates: ImportDates | None = None,
    ) -> None:
        """Take what Plex answered, as ``execute`` has it."""
        self._unread_libraries = unread_libraries
        self._gone_libraries = {str(library) for library in gone_libraries}
        self._gone_titles = self._titles_of(gone_libraries)
        self._import_dates = import_dates
        self._held_files = files_held_for_gone_titles(self._conn, self._inactivity_days)
        self._playing = None
        self._evicting = frozenset()

    def would_remove(self, action_id: int) -> tuple[DeletionRow, set[str]] | None:
        """The deletion *action_id* and the files a pass would remove for it now, by what was
        taken up; None where it would hold it back. With ``disk_lets_go`` it asks all that
        ``_delete_one`` does before it removes a file, and changes nothing. It reads no disk."""
        try:
            self._engine = current.engine()
        except EngineUnavailable:
            return None
        row, now_iso = fetch_deletion(self._conn, action_id), now_utc().isoformat()
        if (
            row is None
            or not row.library_selected
            or is_kept_deletion(self._conn, row.id, now_iso)
            or self._obstacle(row, now_iso)
            or self._held_with(row, now_iso)
        ):
            return None
        try:
            return row, self._plan_removal([row]).goes
        except _MayNotGo:
            return None

    def disk_lets_go(self, row: DeletionRow, goes: Iterable[str]) -> bool:
        """Whether the disk holds nothing against removing the files *goes* of *row*. For after
        any open transaction: a disk that hangs would hold up every write."""
        roots = self._allowed_roots()
        return (
            _unavailable_for(row, roots) is None
            and not _new_copy(row)
            and all(why_not_deletable(path, roots) is None for path in goes)
        )

    def _obstacle(self, row: DeletionRow, now_iso: str) -> _Obstacle | None:
        """What *row* itself has against its removal now, None when nothing."""
        if self._held_back(row, now_iso):
            return "waits"
        if was_held_since_scheduled(self._conn, row.id, _ENDS_NOTICE):
            return "released"
        if not (row.file_path or "").strip():
            return "no path"
        if row.removal_intent:
            return "unsettled"
        return "unrecorded" if tracked_paths(row) is None else None

    def _held_with(self, row: DeletionRow, now_iso: str) -> list[sqlite3.Row]:
        """The media under *row*'s path that is not due for deletion."""
        return fetch_media_held_outside_pass(
            self._conn, row.media_item_id, row.file_path or "", now_iso
        )

    def _plex_sessions(self) -> Sequence[PlexSession]:
        if self._read_sessions is not None:
            return self._read_sessions()
        if plex_is_configured(self._conn):
            raise LookupError("no way to read what plays on Plex was given")
        return []

    def _plays(self, row: DeletionRow) -> bool:
        playing = self._playing
        return playing is not None and (
            row.media_item_id in playing.media_ids or row.show_rating_key in playing.show_keys
        )

    def _titles_of(self, libraries: Iterable[int]) -> list[_Title]:
        ids = repository.fetch_ids_in_libraries(self._conn, list(libraries))
        titles = (_title(self._conn, media_id, self._inactivity_days) for media_id in ids)
        return [title for title in titles if title is not None]

    def _preview(self, rows: list[DeletionRow], now: datetime) -> None:
        """Record what *would* be deleted and which folders would hold rows back.

        Mutates no deletion: only ``dry_run_skip`` rows, why a row waits past its
        notice and the record of unavailable folders, which the storage panel would
        otherwise keep showing from the last live pass however long the passes stay
        dry runs. A wait that starts and ends in dry runs must still end the notice.
        """
        allowed_roots = repository.read_delete_allowed_roots_setting(self._conn)
        held = {row.id: self._held_back(row, now.isoformat()) for row in rows}
        due = [
            row
            for row in rows
            if row.library_selected
            and not held[row.id]
            and not was_held_since_scheduled(self._conn, row.id, _ENDS_NOTICE)
            and not is_kept_deletion(self._conn, row.id, now.isoformat())
        ]
        # Read the disk before writing anything, so a hung mount cannot hold the lock.
        waiting: dict[str, list[int]] = {}
        for row in due:
            if allowed_roots and (folder := _unavailable_for(row, allowed_roots)) is not None:
                waiting.setdefault(folder, []).append(row.id)
        for row in rows:
            if not row.library_selected:
                _audit_once(
                    self._conn,
                    row,
                    "delete_awaiting_scan",
                    f"Not deleted yet: {row.title} — {_UNSELECTED}",
                )
            elif held[row.id]:
                self._say_it_waits(row, held[row.id])
        for row in due:
            log_audit(self._conn, row.media_item_id, "dry_run_skip", f"Would delete: {row.title}")
        _record_folders_unavailable(self._conn, waiting)
        self._conn.commit()

    def _recover_then_fetch_pending(self, now: datetime) -> list[DeletionRow]:
        """Recover stuck rows (live only) and return the pending-deletion set.

        Recovery commits real state changes, so a dry-run preview must NOT
        run it: the periodic 30-min library sync is a dry-run and
        genuine crash recovery already runs at boot via the scheduler and at
        the start of every live deletion pass below. Guarding here keeps the
        documented "dry-run mutates nothing" contract honest.
        """
        if not self._dry_run:
            self._forget_booked(recover_stuck_deletions(self._conn))
        return repository.fetch_pending_deletions(self._conn, now.isoformat())

    def _execute_live(self, rows: list[DeletionRow], now: datetime) -> DeletionResult:
        """Delete each eligible row from disk, fail-closed on an empty allowlist."""
        deleted_count = 0
        reclaimed_bytes = 0
        self._waiting = {}
        book_removed_files(self._conn)
        self._conn.commit()
        allowed_roots = self._allowed_roots()
        # Booking what was removed deletes nothing, so it does not wait for roots.
        rows = self._book_over(rows, allowed_roots, now.isoformat())
        # Fail closed once, before the loop: deletion must refuse when
        # MEDIAMAN_DELETE_ROOTS is unset. Checked outside the per-row
        # loop so the refusal is logged a single time, not once per pending
        # row. Snooze cleanup below still runs so expired snoozes
        # re-enter the pipeline once roots are configured.
        if not allowed_roots:
            # Cancelling deletes nothing, so it does not wait for roots either.
            for row in rows:
                if not row.library_selected and self._claim(row, now.isoformat()) is not None:
                    repository.mark_delete_status(self._conn, row.id, "pending")
                    self._conn.commit()
            rows = [row for row in rows if row.library_selected]
            for row in rows:
                if waiting := self._held_back(row, now.isoformat()):
                    self._say_it_waits(row, waiting)
            self._conn.commit()
            if rows:
                logger.error(
                    "Skipping %d pending deletion(s): no delete folders are configured. "
                    "Set the delete_allowed_roots setting or the MEDIAMAN_DELETE_ROOTS env var "
                    "(colon-separated).",
                    len(rows),
                )
        else:
            for row in rows:
                closed, freed = self._delete_one(row, allowed_roots, now.isoformat())
                deleted_count += len(closed)
                reclaimed_bytes += freed
        by_folder: dict[str, list[int]] = {}
        for row_id, folder in self._waiting.items():
            by_folder.setdefault(folder, []).append(row_id)
        _record_folders_unavailable(self._conn, by_folder)
        if self._cleanup_snoozes:
            repository.cleanup_expired_snoozes(self._conn, now.isoformat())
        self._conn.commit()
        return {"deleted": deleted_count, "reclaimed_bytes": reclaimed_bytes}

    def _allowed_roots(self) -> list[str]:
        if self._roots is not None:
            return self._roots
        return repository.read_delete_allowed_roots_setting(self._conn)

    def _must_wait(self, row: DeletionRow) -> bool:
        """Return True while what Plex answered does not tell whether *row*'s item may go.

        Or while a file of it is held for a title removed from the library.
        """
        return (
            row.id in self._evicting
            or self._plays(row)
            or row.library_id in self._unread_libraries
            or self._date_unknown()
            or bool(self._gone_twins(row))
            or self._is_file_held(row)
        )

    def _held_back(self, row: DeletionRow, now_iso: str) -> list[DeletionRow]:
        """Return what holds *row* back now: itself, else the due rows in the folder it would remove.

        Asked once, before anything else is decided: nothing is removed, no row
        in the folder is claimed and no wait is told as over while it names a row.
        """
        if self._must_wait(row):
            return [row]
        path = row.file_path or ""
        if not path.strip():
            return []
        under = fetch_due_deletions_under(self._conn, row.media_item_id, path, now_iso)
        return [other for other in under if self._must_wait(other)]

    def _date_unknown(self) -> bool:
        return self._import_dates is not None and self._import_dates.date_unknown()

    def _is_file_held(self, row: DeletionRow) -> bool:
        return self._held_by(row) is not None

    def _held_by(self, row: DeletionRow) -> bool | None:
        """Return what holds a file of *row* for a title removed from the library.

        True for a keep, False for a late watch alone, None when nothing does.
        """
        files = map(os.path.normpath, tracked_paths(row) or [])
        folders = tuple(place for place in self._held_files if place.endswith(os.sep))
        holds = [
            self._held_files[place]
            for file in (row.media_item_id, *files)
            for place in (file, *filter(file.startswith, folders))
            if place in self._held_files
        ]
        return any(holds) if holds else None

    def _gone_twins(self, row: DeletionRow) -> list[_Title]:
        """Return the titles of libraries Plex does not list that *row*'s item may be."""
        return self._twins(row, self._gone_titles)

    def _twins(self, row: DeletionRow, titles: list[_Title]) -> list[_Title]:
        if not titles:
            return []
        own = _title(self._conn, row.media_item_id, self._inactivity_days)
        return [title for title in titles if own is not None and own.may_be(title)]

    def _why_it_waits(self, row: DeletionRow) -> str:
        """Say which title or library Plex does not list holds *row* back, and for how long."""
        if self._plays(row):
            return "it is playing now; the deletion waits until it is not"
        if self._date_unknown():
            return (
                "its added date could not be read in this scan; the deletion waits for "
                "a scan that reads it"
            )
        if row.library_id in self._gone_libraries:
            return f"it is of a {_UNLISTED_LIBRARY}; the deletion waits until Plex lists that one"
        twins = self._gone_twins(row)
        if any(gone.is_kept for gone in twins):
            return f"it may be a title that is kept in a {_UNLISTED_LIBRARY}; {_WAITS_FOR_LIBRARY}"
        files = set(map(os.path.normpath, tracked_paths(row) or []))
        # Only a file of its own makes a watch hold: the watch of a copy with other files does not.
        if any(gone.is_watched_lately and not gone.files.isdisjoint(files) for gone in twins):
            return (
                f"it has a file of a title watched lately in a {_UNLISTED_LIBRARY}; "
                f"{_WAITS_FOR_LIBRARY}"
            )
        if twins:
            return f"it may be a title of a {_UNLISTED_LIBRARY}; {_WAITS_FOR_LIBRARY}"
        if self._held_by(row):
            return (
                f"one of its files is of a kept title {_GONE}; the deletion waits while that "
                "one is kept"
            )
        return (
            f"one of its files is of a title watched lately that {_GONE}; the deletion waits "
            "until that watch is too long ago"
        )

    def _book_over(
        self, rows: list[DeletionRow], allowed_roots: list[str], now_iso: str
    ) -> list[DeletionRow]:
        """Book each row with nothing to remove any more; return the other rows.

        That is an item with a new copy on disk: the notice was for the copy
        already removed, so the new one starts afresh. Or an item whose files are all removed, which the
        removal could not close. Runs over every row first, as a row may
        close with another's.
        """
        others = []
        for row in rows:
            replaced = _new_copy(row)
            if not replaced and not self._cannot_close(row, allowed_roots, now_iso):
                others.append(row)
                continue
            booked = claim_due_deletion(self._conn, row.id, now_iso) and not self._cancel_if_kept(
                row, now_iso
            )
            if booked:
                logger.warning(
                    "engine.delete.over id=%s media_id=%s path=%r new_copy=%s — booking what "
                    "was removed; removing nothing more",
                    row.id,
                    row.media_item_id,
                    row.file_path,
                    replaced,
                )
                if replaced:
                    log_audit(
                        self._conn,
                        row.media_item_id,
                        "delete_refused",
                        f"Not deleted: {row.title} — a new copy is on disk, so only the removal "
                        "of the old one is recorded",
                    )
                audit_lost_removal(self._conn, row, booked=True)
                book_deletion(self._conn, row, "Deleted (recovered)", row.removed_bytes or None)
            self._conn.commit()
            if booked and not replaced:
                self._forget_booked([row])
        return others

    def _cannot_close(self, row: DeletionRow, allowed_roots: list[str], now_iso: str) -> bool:
        """Return True for a fully removed row the removal would hold back, refuse or drop."""
        path = row.file_path or ""
        files = tracked_paths(row)
        return is_fully_removed(row) and (
            not row.library_selected
            or self._must_wait(row)
            or files is None
            or not all(path_within_delete_roots(file, allowed_roots) for file in files)
            or not path.strip()
            or bool(fetch_media_held_outside_pass(self._conn, row.media_item_id, path, now_iso))
        )

    def _claim(self, row: DeletionRow, now_iso: str) -> DeletionRow | None:
        """Claim *row* and return it as it is now, its transaction left open.

        None, committed, when it is no longer due, or was cancelled: its item is
        kept, or its library is not ticked.
        """
        if not claim_due_deletion(self._conn, row.id, now_iso):
            self._conn.commit()
            logger.info(
                "engine.delete.skipped id=%s media_id=%s — no longer a due deletion",
                row.id,
                row.media_item_id,
            )
            return None
        # A row that closed with another's removal may hold a newer record.
        row = fetch_deletion(self._conn, row.id) or row
        if self._cancel_if_kept(row, now_iso):
            self._conn.commit()
            return None
        if not row.library_selected:
            self._refuse_unselected(row)
            self._conn.commit()
            return None
        return row

    def _delete_one(
        self,
        row: DeletionRow,
        allowed_roots: list[str],
        now_iso: str,
    ) -> tuple[list[DeletionRow], int]:
        """Delete a single eligible row's files; return the rows closed as deleted and bytes freed.

        A row with an empty ``file_path`` is parked (permanent-failure audit, action
        dropped): without a path the checks for other media held under it cannot
        run, so it would livelock between 'deleting' and 'pending'.

        Two-phase: the row is claimed as 'deleting' and committed BEFORE any file
        goes, so a crash in between is settled by recover_stuck_deletions(). The
        claim also records the files about to go, to tell a removal with no
        recorded outcome from a new copy put there since.

        Only the tracked files go, and those the engine holds of the title, with their
        sidecars and the folders they leave bare.
        A row whose files are not recorded yet waits for a scan, and one with a
        tracked file missing (moved since the scan) stays pending: it is never
        booked deleted while its media may still be elsewhere.

        Due rows of other items stored at or under the path are claimed in the
        same transaction and their files removed too; each closes once all its own
        files are gone. They go back to pending if the removal fails or a keep or
        clear made after the claim stops it.
        """
        # Read the disk before the claim opens a write transaction, so a hung
        # mount cannot hold the database lock.
        unavailable = _unavailable_for(row, allowed_roots)
        path = row.file_path or ""
        with_it = (
            fetch_due_deletions_under(self._conn, row.media_item_id, path, now_iso)
            if path.strip()
            else []
        )
        stamps = _stamps([row, *with_it])
        claimed_row = self._claim(row, now_iso)
        if claimed_row is None:
            return [], 0
        row = claimed_row
        path = row.file_path or ""

        obstacle = self._obstacle(row, now_iso)
        if obstacle == "waits":
            repository.mark_delete_status(self._conn, row.id, "pending")
            self._say_it_waits(row, self._held_back(row, now_iso))
            self._conn.commit()
            return [], 0

        if obstacle == "released":
            self._cancel_if_released(row)
            self._conn.commit()
            return [], 0

        if obstacle == "no path":
            logger.error(
                "engine.delete.empty_path id=%s media_id=%s — scheduled deletion "
                "has no file_path; parking the action so it cannot livelock "
                "between 'deleting' and 'pending'.",
                row.id,
                row.media_item_id,
            )
            log_audit(
                self._conn,
                row.media_item_id,
                "delete_failed_permanent",
                f"Permanent delete error: {row.title} — empty file_path, action parked",
            )
            audit_lost_removal(self._conn, row, booked=False)
            repository.delete_scheduled_action(self._conn, row.id)
            self._conn.commit()
            return [], 0

        if obstacle == "unsettled":
            logger.warning(
                "engine.delete.unsettled id=%s media_id=%s — what its last removal took "
                "is not known yet; leaving the row pending",
                row.id,
                row.media_item_id,
            )
            repository.mark_delete_status(self._conn, row.id, "pending")
            if unavailable is not None:
                _audit_root_unavailable(self._conn, row, unavailable)
                self._waiting[row.id] = unavailable
            else:
                _audit_unsettled(self._conn, row)
            self._conn.commit()
            return [], 0

        if obstacle == "unrecorded":
            logger.warning(
                "engine.delete.unrecorded id=%s media_id=%s — the item's files are not "
                "recorded yet; leaving the row pending until a scan records them",
                row.id,
                row.media_item_id,
            )
            repository.mark_delete_status(self._conn, row.id, "pending")
            _audit_files_unrecorded(self._conn, row)
            if unavailable is not None:
                self._waiting[row.id] = unavailable
            self._conn.commit()
            return [], 0

        if not self._may_remove(row, path, now_iso, unavailable=unavailable):
            repository.mark_delete_status(self._conn, row.id, "pending")
            self._conn.commit()
            return [], 0
        # An item cancelled here, kept or with a wait that is over, no longer counts
        # as due, so the check before the removal finds its media held and leaves the path.
        co_located = [
            other
            for other in claim_due_deletions_under(self._conn, row.media_item_id, path, now_iso)
            if not self._cancel_if_kept(other, now_iso) and not self._cancel_if_released(other)
        ]
        # A co-located row whose files are not recorded stays claimed through
        # the removal, so a keep on it is still refused, but it cannot close.
        closing = [row, *(other for other in co_located if tracked_paths(other) is not None)]
        # Their own files must not go now, nor their record be written over.
        waiting = [other for other in co_located if other.removal_intent or self._must_wait(other)]
        for done in closing if not waiting else []:
            intent = {
                str(Path(file)): stamps.get(str(Path(file))) for file in tracked_paths(done) or []
            }
            if any(intent.values()):
                record_removal_intent(self._conn, done, intent)
        self._conn.commit()
        logger.info(
            "engine.delete.intent id=%s media_id=%s path=%r also_closes=%s",
            row.id,
            row.media_item_id,
            path,
            [other.id for other in co_located],
        )
        # The mount may have dropped since the check before the claim, and
        # removing a target that is gone does nothing: check its root again.
        unavailable = _unavailable_for(row, allowed_roots)
        replaced = [claimed.id for claimed in (row, *co_located) if _new_copy(claimed)]
        if replaced:
            logger.warning(
                "engine.delete.new_copy_after_claim id=%s path=%r replaced_rows=%s — a new copy "
                "is on disk; leaving the files",
                row.id,
                path,
                replaced,
            )
        # A file put there since the claim read the disk is not in its intent.
        changed = [file for file, stamp in _stamps(closing).items() if stamp != stamps.get(file)]
        if waiting:
            self._hold_with(row, waiting)
        elif changed and not replaced:
            logger.warning(
                "engine.delete.files_changed_after_claim id=%s path=%r files=%r — put there or "
                "changed since the claim; leaving the files",
                row.id,
                path,
                changed,
            )
            _audit_once(
                self._conn,
                row,
                "delete_incomplete",
                f"Not deleted yet: {row.title} — {changed[0]} was put there or changed as it was "
                "about to be removed; the next pass tries again",
            )
        # A keep or clear may have landed while the disk was read; read the
        # rows after the disk, so the window left before the removal is small.
        if (
            waiting
            or replaced
            or changed
            or not self._still_removable(row, co_located, path, now_iso, unavailable=unavailable)
        ):
            for claimed in (row, *co_located):
                if not waiting:
                    clear_removal_intent(self._conn, claimed.id)
                repository.mark_delete_status(self._conn, claimed.id, "pending")
            self._conn.commit()
            return [], 0
        owned = [(done, file) for done in closing for file in tracked_paths(done) or []]
        limits: dict[str, str] = {}
        for done, file in owned:
            folder, limit = str(Path(file).parent), _folder_limit(done, file)
            # Files sharing a folder walk only as far as the lowest limit allows.
            if folder not in limits or len(Path(limit).parts) > len(Path(limits[folder]).parts):
                limits[folder] = limit
        result = self._remove_with_engine(row, closing, allowed_roots)
        if result is None:
            for other in co_located:
                repository.mark_delete_status(self._conn, other.id, "pending")
            self._conn.commit()
            return [], 0
        # Recovery books a stuck row only from this record, so it is committed
        # before anything else can fail or the process can die.
        unrecorded = self._commit_record(row, closing, result)
        if result.removed:
            _remove_bare_folders(self._conn, row, result.removed, allowed_roots, limits)
        closed = self._settle(row, closing, co_located, result, unrecorded)
        self._conn.commit()
        return closed, result.bytes_freed

    def _remove_with_engine(
        self,
        row: DeletionRow,
        closing: list[DeletionRow],
        allowed_roots: list[str],
    ) -> TrackedFilesResult | None:
        """Remove *closing*'s files and those the engine holds of them that Plex does not list,
        then have the engine forget each movie or season whose files all went.

        Every path to go is checked first. A file that also holds an episode of a season that
        stays, or that another title uses, is kept and does not hold its row back, unless that
        is every file of the row, which is then refused. One that fails to go keeps its title in
        the engine, and its row pending, so the next pass removes it and forgets the title then.
        None, the rows left pending and History told why, when the removal must wait or is
        refused; a title the engine does not hold has only Plex's files removed.
        """
        engine = self._engine
        try:
            plan = self._plan_removal(closing)
            for path in sorted(plan.goes):
                if (refusal := why_not_deletable(path, allowed_roots)) is not None:
                    raise _MayNotGo(refusal)
        except _MayNotGo as why:
            (self._wait_for_engine if why.waits else self._refuse)(row, closing, str(why))
            return None
        found, entries, protected, _ = plan
        plex = {_norm(path) for done in closing for path in tracked_paths(done) or []}
        staying = {_norm(path) for path in protected}
        result = _delete_files_on_disk(
            self._conn,
            row,
            entries,
            allowed_roots,
            protected,
            {path for done in closing for path in done.removed_paths},
            closing,
        )
        if result is None:
            return None
        failed = {_norm(path) for path, _ in result.failed}
        tried = {_norm(entry["path"]) for entry in entries}
        # Some file of the row another item tracks stays; the title is still forgotten and the
        # row done, since that file is protected whatever the engine holds.
        kept_back = plex & {_norm(path) for path in result.skipped_protected}
        late: list[MediaFile] = []
        held: list[str] = []
        # The engine writes on this thread's connection, so nothing may be left open here.
        self._conn.commit()
        for target in found.targets:
            if {_norm(f.path) for f in target.files} & failed:
                held.append("a file of it could not be removed")
                continue
            try:
                given = engine.forget_files(target.key, target.season)
            except EngineError as exc:
                logger.warning("engine.delete.forget_failed id=%s — %s", row.id, exc)
                held.append(f"the download engine could not forget it ({exc})")
                continue
            late += [f for f in given if _norm(f.path) not in tried | staying]
        if late:
            # Imported between the read and the forget: given back, so mediaman's to remove.
            try:
                result = _joined(
                    result,
                    delete_tracked_files(
                        [{"path": f.path, "size": f.size_bytes} for f in late],
                        allowed_roots=allowed_roots,
                        protected_paths=protected,
                        note=partial(note_removal, self._conn),
                    ),
                )
            except (DeletionRefused, OSError) as exc:
                logger.warning("engine.delete.late_files_left id=%s — %s", row.id, exc)
        if shared_here := found.shared & plex:
            logger.info(
                "engine.delete.shared_kept id=%s files=%d — they hold episodes of a season "
                "that stays",
                row.id,
                len(shared_here),
            )
        stays = found.shared | kept_back
        kept_out = [path for path in result.skipped_protected if _norm(path) not in stays]
        result = replace(result, skipped_protected=kept_out)
        if held:
            # Counted against *row*, so it stays pending for the next pass to finish.
            first = next(iter(tracked_paths(row) or [row.file_path or ""]))
            result = replace(result, failed=[*result.failed, (first, held[0])])
        return result

    def _plan_removal(self, closing: Sequence[DeletionRow]) -> _Removal:
        """What the removal of *closing* takes and leaves. Raises ``_MayNotGo`` when it must wait
        or is refused; changes nothing, and reads no disk."""
        if any(done.media_type != "movie" and done.season_number is None for done in closing):
            raise _MayNotGo("its season number is not known", waits=True)
        try:
            found = read_engine_removal(self._engine, [_engine_item(done) for done in closing])
        except EngineError as exc:
            logger.warning("engine.delete.engine_refused id=%s — %s", closing[0].id, exc)
            raise _MayNotGo(f"the download engine could not be asked ({exc})", waits=True) from None
        plex = {_norm(path) for done in closing for path in tracked_paths(done) or []}
        extra = {
            _norm(f.path): f
            for target in found.targets
            for f in target.files
            if _norm(f.path) not in plex
        }
        beside = fetch_tracked_paths_in_folders(
            self._conn,
            {
                os.path.dirname(path)
                for path in (*extra, *(p for done in closing for p in tracked_paths(done) or []))
            },
            [done.media_item_id for done in closing],
        )
        protected = beside | found.kept
        staying = {_norm(path) for path in protected}
        # Removing nothing is no deletion: the title is neither booked nor forgotten.
        for done in closing:
            own = {_norm(path) for path in tracked_paths(done) or []}
            if own and own <= staying:
                raise _MayNotGo(_ALL_SHARED if own <= found.shared else _USED_ELSEWHERE)
        entries = [
            *(entry for done in closing for entry in done.tracked_files or []),
            *({"path": f.path, "size": f.size_bytes} for f in extra.values()),
        ]
        return _Removal(found, entries, protected, (plex | set(extra)) - staying)

    def _forget_booked(self, rows: Sequence[DeletionRow]) -> None:
        """Have the engine forget the titles of *rows*, booked as deleted with no removal of
        this pass: their files went in a pass that stopped before the engine was told. What it
        gives back that is still on disk is removed."""
        engine = self._engine
        items = [
            _engine_item(done)
            for done in rows
            if done.media_type == "movie" or done.season_number is not None
        ]
        if not items:
            return
        try:
            found = read_engine_removal(engine, items)
            self._conn.commit()
            given = [f for t in found.targets for f in engine.forget_files(t.key, t.season)]
        except EngineError as exc:
            logger.warning("engine.delete.forget_booked_failed — %s", exc)
            return
        left = [f for f in given if _norm(f.path) not in found.kept]
        roots = self._allowed_roots()
        if not left or not roots:
            return
        beside = fetch_tracked_paths_in_folders(
            self._conn,
            {os.path.dirname(f.path) for f in left},
            [done.media_item_id for done in rows],
        )
        try:
            delete_tracked_files(
                [{"path": f.path, "size": f.size_bytes} for f in left],
                allowed_roots=roots,
                protected_paths=beside | found.kept,
                note=partial(note_removal, self._conn),
            )
        except (DeletionRefused, OSError) as exc:
            logger.warning("engine.delete.forgotten_files_left — %s", exc)

    def _refuse(self, row: DeletionRow, closing: list[DeletionRow], why: str) -> None:
        logger.warning("engine.delete.refused id=%s — %s", row.id, why)
        for done in closing:
            clear_removal_intent(self._conn, done.id)
        repository.mark_delete_status(self._conn, row.id, "pending")
        _audit_once(self._conn, row, "delete_refused", f"Not deleted: {row.title} — {why}")
        self._conn.commit()

    def _wait_for_engine(self, row: DeletionRow, closing: list[DeletionRow], why: str) -> None:
        for done in closing:
            clear_removal_intent(self._conn, done.id)
        repository.mark_delete_status(self._conn, row.id, "pending")
        _audit_once(
            self._conn,
            row,
            "delete_awaiting_scan",
            f"Not deleted yet: {row.title} — {why}; the next pass tries again",
        )
        self._conn.commit()

    def _commit_record(
        self,
        row: DeletionRow,
        closing: list[DeletionRow],
        result: TrackedFilesResult,
    ) -> set[int]:
        """Write and commit the record of *result*, trying again on a database error.

        Returns the ids of the rows a clear made during the removal left without
        one. Not rolled back in between: once the files are gone nothing but this
        record says so.
        """
        attempt = 0
        while True:
            attempt += 1
            try:
                unrecorded = self._record_removal(row, closing, result)
                self._conn.commit()
                return unrecorded
            except sqlite3.OperationalError:
                if attempt == _RECORD_ATTEMPTS:
                    raise
                logger.warning(
                    "engine.delete.record_failed id=%s attempt=%d — trying again",
                    row.id,
                    attempt,
                    exc_info=True,
                )

    def _record_removal(
        self,
        row: DeletionRow,
        closing: list[DeletionRow],
        result: TrackedFilesResult,
    ) -> set[int]:
        """Add what *result* removed to each closing row's record of removed files.

        The bytes freed are credited to *row* alone, so the audit total matches
        what left the disk.
        Returns the ids of the rows that are gone.
        """
        unrecorded: set[int] = set()
        for done in closing:
            gone = _own_removed(done, result)
            freed = result.bytes_freed if done is row else 0
            own = {str(Path(path)) for path in tracked_paths(done) or []}
            if not gone and not freed:
                clear_removal_intent(self._conn, done.id)
            elif not record_removed_files(
                self._conn,
                done.id,
                done.removed_paths | gone,
                done.removed_bytes + freed,
                {**done.removed_sizes, **_tracked_sizes(done)},
                own - gone - done.removed_paths,
            ):
                unrecorded.add(done.id)
        return unrecorded

    def _settle(
        self,
        row: DeletionRow,
        closing: list[DeletionRow],
        co_located: list[DeletionRow],
        result: TrackedFilesResult,
        unrecorded: set[int],
    ) -> list[DeletionRow]:
        """Book each closing row whose files are all gone; return the rest to pending.

        A row with a tracked file not found, kept for another item or failed
        (or a sidecar failed beside one) stays pending; its record of the files
        removed so far lets the pass that finishes it close it. The bytes freed
        are credited to *row* alone, and reach its ``deleted`` audit entry
        once it closes. A row a clear took once its record was written was
        booked by the clear with that record; one it took before, in
        *unrecorded*, was booked with what earlier passes freed.
        """
        tracked = {str(Path(path)) for done in closing for path in tracked_paths(done) or []}
        closed: list[DeletionRow] = []
        # The lock comes before the reads, so no clear lands between them and the booking.
        if not self._conn.in_transaction:
            self._conn.execute("BEGIN IMMEDIATE")
        for done in closing:
            cleared = fetch_deletion(self._conn, done.id) is None
            if cleared and done.id not in unrecorded:
                continue
            space = (0 if cleared else done.removed_bytes) + (
                result.bytes_freed if done is row else 0
            )
            left = _files_left(done, result, tracked)
            if left:
                logger.warning(
                    "engine.delete.incomplete id=%s media_id=%s not_found=%d protected=%d "
                    "failed=%d — leaving the row pending",
                    done.id,
                    done.media_item_id,
                    left.not_found,
                    left.protected,
                    len(left.failed),
                )
                repository.mark_delete_status(self._conn, done.id, "pending")
                _audit_files_left(self._conn, done, left)
                # No later pass will book what this one removed.
                if cleared and _own_removed(done, result):
                    book_deletion(self._conn, done, "Deleted", space or None)
            else:
                book_deletion(self._conn, done, "Deleted", space or None)
                closed.append(done)
        for other in co_located:
            if other not in closing:
                repository.mark_delete_status(self._conn, other.id, "pending")
        return closed

    def _say_it_waits(self, row: DeletionRow, waiting: list[DeletionRow]) -> None:
        """Log and audit that *row* waits for itself or for the rows *waiting* under its path.

        A failure to read the library of *row* alone is told with the scan.
        """
        if waiting != [row]:
            self._hold_with(row, waiting)
            return
        logger.info(
            "engine.delete.library_unread id=%s media_id=%s — its library, or one it "
            "may have moved from, was not read from Plex; leaving the row pending",
            row.id,
            row.media_item_id,
        )
        if (
            row.library_id not in self._unread_libraries
            or self._date_unknown()
            or self._waits_for_library(row)
        ):
            _audit_once(
                self._conn,
                row,
                "delete_awaiting_scan",
                f"Not deleted yet: {row.title} — {self._why_it_waits(row)}",
            )

    def _waits_for_library(self, row: DeletionRow) -> bool:
        """Return True while Plex does not list the library of *row*, or of a title it may be."""
        return row.library_id in self._gone_libraries or bool(self._gone_twins(row))

    def _hold_with(self, row: DeletionRow, waiting: list[DeletionRow]) -> None:
        """Log and audit that *row* waits, as the rows *waiting* under its path must."""
        logger.warning(
            "engine.delete.held_with id=%s media_id=%s path=%r waiting_rows=%s — leaving the files",
            row.id,
            row.media_item_id,
            row.file_path,
            [other.id for other in waiting],
        )
        names = ", ".join(str(other.title) for other in waiting)
        # Said so that this row too is scheduled afresh once the wait is over.
        whom = ""
        if any(map(self._is_file_held, waiting)):
            whom = f" for a title {_GONE}"
        elif any(map(self._waits_for_library, waiting)):
            whom = f" for a {_UNLISTED_LIBRARY}"
        _audit_once(
            self._conn,
            row,
            "delete_awaiting_scan",
            f"Not deleted yet: {row.title} — its folder also holds media whose own deletion "
            f"waits{whom} ({names})",
        )

    def _refuse_unselected(self, row: DeletionRow) -> None:
        """Cancel a claimed row whose library is not ticked, booking what it removed.

        Cancelled rather than left pending, so ticking the library again cannot
        fire it with no fresh scan, grace and notice.
        """
        logger.info(
            "engine.delete.library_unselected id=%s media_id=%s — its library is not selected",
            row.id,
            row.media_item_id,
        )
        self._cancel(row, f"{_UNSELECTED}, so its scheduled deletion is cancelled")

    def _cancel_if_released(self, row: DeletionRow) -> bool:
        """Cancel a claimed row that waited for what is gone from Plex or unticked in Settings.

        Run it only once _held_back found nothing holding the row or its folder.
        Its notice named a day long past, and it may have been watched since:
        the next scan decides afresh, with a new notice.
        """
        if not was_held_since_scheduled(self._conn, row.id, _ENDS_NOTICE):
            return False
        logger.info(
            "engine.delete.released id=%s media_id=%s — what it waited for is over; cancelling "
            "the deletion, whose notice is past",
            row.id,
            row.media_item_id,
        )
        self._cancel(
            row,
            "what it waited for is over, but the day its notice named is past, so its scheduled "
            "deletion is cancelled and the next scan decides afresh",
        )
        return True

    def _cancel(self, row: DeletionRow, why: str) -> None:
        """Cancel a claimed row, booking what it removed and auditing *why* it is not deleted."""
        audit_lost_removal(self._conn, row)
        finished = is_fully_removed(row)
        if row.removed_paths:
            book_deletion(self._conn, row, "Deleted", row.removed_bytes or None)
        if finished:
            return
        repository.delete_scheduled_action(self._conn, row.id)
        log_audit(
            self._conn, row.media_item_id, "delete_refused", f"Not deleted: {row.title} — {why}"
        )

    def _cancel_if_kept(self, row: DeletionRow, now_iso: str) -> bool:
        """Cancel a claimed row, logging and auditing why, when a keep the scan honours covers it.

        Cancelled rather than left pending, so it cannot fire later with no fresh notice.
        """
        if not cancel_kept_deletion(self._conn, row.id, now_iso):
            return False
        audit_lost_removal(self._conn, row)
        if row.removed_paths:
            book_deletion(self._conn, row, "Deleted", row.removed_bytes or None)
        if is_fully_removed(row):
            logger.warning(
                "engine.delete.kept_too_late id=%s media_id=%s — kept after its files were "
                "removed; booking their removal",
                row.id,
                row.media_item_id,
            )
            return True
        logger.warning(
            "engine.delete.kept id=%s media_id=%s — the item is kept; cancelling its "
            "scheduled deletion",
            row.id,
            row.media_item_id,
        )
        log_audit(
            self._conn,
            row.media_item_id,
            "delete_refused",
            f"Not deleted: {row.title} — it is kept, so its scheduled deletion is cancelled",
        )
        return True

    def _still_removable(
        self,
        row: DeletionRow,
        co_located: list[DeletionRow],
        path: str,
        now_iso: str,
        *,
        unavailable: str | None,
    ) -> bool:
        """Return False, logging why, when a keep, clear or unmount since the claim stops the removal.

        The row must still be a claimed ``scheduled_deletion`` of a selected library, no keep the scan
        honours may cover it or a co-located row, and _may_remove must still
        pass, so an item under *path* kept since the claim blocks it as it
        would have before.
        """
        if not is_claimed_deletion(self._conn, row.id):
            logger.warning(
                "engine.delete.kept_after_claim id=%s media_id=%s path=%r — kept, "
                "cleared or its library unselected since the claim; leaving the files",
                row.id,
                row.media_item_id,
                path,
            )
            return False
        # A show keep leaves a claimed row's action as it is; its next claim cancels it.
        kept = [c.id for c in (row, *co_located) if is_kept_deletion(self._conn, c.id, now_iso)]
        if kept:
            logger.warning(
                "engine.delete.kept_after_claim id=%s media_id=%s path=%r kept_rows=%s — "
                "kept since the claim; leaving the files",
                row.id,
                row.media_item_id,
                path,
                kept,
            )
            return False
        return self._may_remove(row, path, now_iso, unavailable=unavailable)

    def _may_remove(
        self, row: DeletionRow, path: str, now_iso: str, *, unavailable: str | None
    ) -> bool:
        """Return False, logging why, when removing *path* now could lose media.

        Before the claim it runs inside the claim's transaction, so the other
        items it reads cannot change before the claim commits; it runs again
        just before the removal. *unavailable* names the folder found missing or
        empty when neither the target nor its delete root's content was on
        disk, else None; it is read before any transaction opens.
        """
        held = self._held_with(row, now_iso)
        if held:
            names = ", ".join(
                f"{h['title']} season {h['season_number']}"
                if h["season_number"] is not None
                else str(h["title"])
                for h in held
            )
            logger.warning(
                "engine.delete.shared_path id=%s path=%r — also holds media not due "
                "for deletion: %s; leaving the row pending",
                row.id,
                path,
                names,
            )
            detail = (
                f"Not deleted: {row.title} — {path} also holds media that is not "
                f"due for deletion ({names})"
            )
            # The refusal repeats every pass until something changes; audit it once.
            if not is_latest_audit(self._conn, row.media_item_id, "delete_refused", detail):
                log_audit(self._conn, row.media_item_id, "delete_refused", detail)
            return False
        if unavailable is not None:
            logger.error(
                "engine.delete.root_unavailable id=%s path=%r folder=%r — target is "
                "missing and its delete root is missing or empty (media mount down?); "
                "leaving the row pending",
                row.id,
                path,
                unavailable,
            )
            _audit_root_unavailable(self._conn, row, unavailable)
            self._waiting[row.id] = unavailable
            return False
        return True
