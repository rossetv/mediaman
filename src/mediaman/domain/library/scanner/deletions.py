"""Deletion executor — removes files and reconciles the DB.

A title Radarr or Sonarr holds files of is deleted through it, so it never lists a file
that is gone; mediaman removes from the delete roots itself only the files of a title
neither holds, or whose service is not set up. With the download engine on, mediaman
removes every file itself, once the engine has forgotten the title's files.

All deletion-time concerns live here:

* Stuck-state recovery (recover_stuck_deletions) for rows left in
  the ``deleting`` state by a previous crash between the on-disk rm and
  the DB cleanup commit.
* Allowlist enforcement via repository.read_delete_allowed_roots_setting.
* The two-phase delete loop that unmonitors *arr clients only after the
  SQLite write lock has been released, and only an entry that matches.
* The record of which delete roots or folders the last pass found
  missing or empty, for the storage panel.

Imports repository; MUST NOT import fetch or
engine (see engine.py header).
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any, NamedTuple, TypedDict

import requests
import urllib3

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.acquisition.match import build_arr_index, index_match_movie, index_match_season
from mediaman.domain.acquisition.removal import (
    ArrDelete,
    ArrRefused,
    lookup_entry,
    plan_movie,
    plan_season,
)
from mediaman.domain.acquisition.removal import delete as arr_delete
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EngineUnavailable,
    MediaFile,
    TitleKey,
)
from mediaman.domain.eviction.playing import PlayingNow, playing_now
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
    await_rescan,
    book_deletion,
    book_removed_files,
    claim_due_deletion,
    claim_due_deletions_under,
    clear_removal_intent,
    fetch_arr_removals,
    fetch_deletion,
    fetch_due_deletions_under,
    fetch_eviction_ids,
    fetch_media_held_outside_pass,
    fetch_old_marks,
    fetch_pending_rescans,
    fetch_pending_unmonitors,
    fetch_tracked_paths_in_folders,
    finish_unmonitor,
    is_claimed_deletion,
    is_fully_removed,
    is_latest_audit,
    mark_unanswered,
    note_arr_freed,
    record_arr_delete_asked,
    record_removal_intent,
    record_removed_files,
    take_back_arr_delete_asked,
    tracked_paths,
    was_audited_since,
    was_requested_since,
)
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.storage import (
    DeletionRefused,
    TrackedFilesResult,
    delete_tracked_files,
    path_on_delete_root_device,
    path_within_delete_roots,
    remove_empty_folders,
    still_on_disk,
    unavailable_folder,
)
from mediaman.shared.audit import log_audit
from mediaman.shared.delete_root_state import read_delete_root_state, write_delete_root_state
from mediaman.shared.settings_reader import plex_is_configured
from mediaman.shared.time import now_utc

if TYPE_CHECKING:
    from datetime import datetime

    from mediaman.domain.acquisition.base import ArrClient
    from mediaman.domain.library.scanner.arr_dates import ArrDateCache

logger = logging.getLogger(__name__)

_RECORD_ATTEMPTS = 3
# How long a file may outlive the delete Radarr/Sonarr answered.
_ARR_GONE_WAIT_SECONDS = 5.0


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
        arr = {path: mark for path, mark in row.arr_removal.items() if path not in taken}
        record_removed_files(conn, row.id, removed, row.removed_bytes, sizes, left, arr=arr)
        row = replace(
            row, removed_paths=removed, removed_sizes=sizes, left_paths=left, arr_removal=arr
        )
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


def _gone_with_arr_delete(path: str, mark: list[int], allowed_roots: list[str]) -> bool:
    """Return True when the file Radarr/Sonarr was asked to delete is seen gone.

    Its folder still there must no longer hold it (_saw_it_go); a folder gone with it, as
    Radarr removes a movie's, counts only while the folder above still has content, so an
    unmounted file is never taken for one deleted.
    """
    if not path_within_delete_roots(path, allowed_roots) or os.path.lexists(path):
        return False
    if os.path.isdir(os.path.dirname(path)):
        return _saw_it_go(path, mark[:3])
    return unavailable_folder(path, allowed_roots) is None


def _settle_arr(conn: sqlite3.Connection, row: DeletionRow, allowed_roots: list[str]) -> None:
    """Record as removed the files of *row* that a delete Radarr/Sonarr was asked for took.

    Their bytes are credited as they were measured when it was asked, and noted with the same
    commit for the evictor to count to the day, and the folders they left bare go, as they would
    have had the files gone while the pass waited.
    """
    try:
        gone = {
            path: mark[-1]
            for path, mark in row.arr_removal.items()
            if _gone_with_arr_delete(path, mark, allowed_roots)
        }
    except OSError:
        return
    if not gone:
        return
    removed = row.removed_paths | set(gone)
    tracked = {str(Path(path)) for path in tracked_paths(row) or []}
    intent = {path: stamp for path, stamp in row.removal_intent.items() if path not in gone}
    record_removed_files(
        conn,
        row.id,
        removed,
        row.removed_bytes + sum(gone.values()),
        {**row.removed_sizes, **_tracked_sizes(row)},
        (tracked or (row.left_paths or frozenset())) - removed,
        intent=intent if any(intent.values()) else None,
        arr={path: mark for path, mark in row.arr_removal.items() if path not in gone},
    )
    note_arr_freed(conn, row.id, gone)
    # Committed before the folder walk reads the disk, so a hung mount holds no write lock.
    conn.commit()
    logger.info("engine.delete.arr_gone id=%s files=%s", row.id, sorted(gone))
    limits = {os.path.dirname(path): _folder_limit(row, path) for path in gone}
    _remove_bare_folders(conn, row, list(gone), allowed_roots, limits)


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

    Before any of that, every row, stuck or not, counts as removed the files a
    delete Radarr/Sonarr was asked for has taken since (_settle_arr). Then a row
    whose removal has no recorded outcome counts files gone from their folder as
    removed by it, and is cancelled if its files are not those that were due
    (_settle_intent).

    With *book* False a row that would be booked goes back to ``pending`` with
    its record kept, so the next live pass books it and unmonitors it in
    Radarr/Sonarr; startup recovery has no clients to unmonitor through.

    Idempotent and deletes no media files: only folders a Radarr/Sonarr delete
    left bare. Each row is committed before the next row's disk checks, so a
    hung mount never holds the write lock. Returns the rows booked as deleted.
    """
    booked: list[DeletionRow] = []
    # Read the allowlist once so the file-absent branch can confirm the
    # stored paths were ever deletable before crediting freed bytes.
    allowed_roots = repository.read_delete_allowed_roots_setting(conn)
    for asked in fetch_arr_removals(conn):
        _settle_arr(conn, asked, allowed_roots)
        conn.commit()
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
            book_deletion(
                conn, row, "Deleted (recovered)", row.removed_bytes or None, unmonitor=True
            )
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


_ARR_ERRORS = (SafeHTTPError, requests.RequestException, ArrError, ValueError)


def _is_not_found(exc: Exception) -> bool:
    if getattr(exc, "status_code", None) == 404:
        return True
    return getattr(getattr(exc, "response", None), "status_code", None) == 404


def _gave_no_answer(exc: Exception) -> bool:
    """Return True when *exc* says the service did not deal with the request, rather than refused it."""
    if isinstance(exc, SafeHTTPError):
        # 0 is a transport error; a proxy answers 502-504 for a service that is down.
        return exc.status_code in (0, 401, 403, 502, 503, 504)
    return isinstance(exc, (requests.ConnectionError, requests.Timeout))


def _never_sent(exc: BaseException) -> bool:
    """Return True when *exc* shows the request never reached the service: no connection was made."""
    seen: set[int] = set()
    cause: BaseException | None = exc
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, requests.ConnectTimeout):
            return True
        if isinstance(cause, requests.ConnectionError) and cause.args:
            reason = getattr(cause.args[0], "reason", None)
            if isinstance(reason, urllib3.exceptions.ConnectTimeoutError):
                return True
        cause = cause.__cause__ or cause.__context__
    return False


def _is_down(exc: Exception) -> bool:
    """Return True when *exc* says the service would answer no other request now either."""
    if isinstance(exc, SafeHTTPError):
        return exc.status_code in (401, 403) or isinstance(exc.__cause__, requests.ConnectionError)
    return isinstance(exc, requests.ConnectionError)


# The time one pass may spend waiting for answers a service does not give.
_MAX_WAIT_SECONDS = 120.0
# A mark left longer is dropped: the title may have been added back in Radarr/Sonarr since.
_MARK_MAX_AGE = timedelta(days=7)


@dataclass
class ArrTurn:
    """What one pass has found out about Radarr and Sonarr.

    *unusable* names those not to ask anything more; *unanswered* holds the
    marks, by audit id, not to ask about again.
    """

    unusable: set[str] = field(default_factory=set)
    unanswered: set[int] = field(default_factory=set)
    waited: dict[str, float] = field(default_factory=dict)

    def note_no_answer(self, service: str, exc: Exception, began: float) -> None:
        self.waited[service] = self.waited.get(service, 0.0) + monotonic() - began
        if _is_down(exc) or self.waited[service] >= _MAX_WAIT_SECONDS:
            self.unusable.add(service)


def _arr_file_key(arr_file: object) -> tuple[str, int] | None:
    """Return ``(name, size)`` of a Radarr/Sonarr file payload, or None when it says neither."""
    if not isinstance(arr_file, Mapping):
        return None
    path = arr_file.get("relativePath") or arr_file.get("path")
    name = re.split(r"[\\/]", path)[-1] if isinstance(path, str) else ""
    size = arr_file.get("size")
    if not name or not isinstance(size, int) or isinstance(size, bool):
        return None
    return name, size


def _tracked_sizes(row: DeletionRow) -> dict[str, int]:
    """Return the size the scan recorded for each of *row*'s tracked files that has one."""
    sizes = {}
    for entry in row.tracked_files or []:
        path, size = entry.get("path"), entry.get("size")
        if isinstance(path, str) and isinstance(size, int) and not isinstance(size, bool):
            sizes[str(Path(path))] = size
    return sizes


def _removed_file_keys(row: DeletionRow) -> set[tuple[str, int]]:
    """Return ``(name, size)`` of each file *row*'s deletion removed.

    Only a booked row is unmonitored, and a row is booked only once every
    tracked file of it is gone by this deletion's hand, so its tracked files
    were removed. So were the files its record holds, which a scan between
    passes may have dropped from the tracked files; one recorded without a
    size matches nothing.
    """
    sizes = {**row.removed_sizes, **_tracked_sizes(row)}
    return {(os.path.basename(path), size) for path, size in sizes.items()}


def _no_entry(is_movie: bool) -> str:
    return "Radarr has no entry for this movie" if is_movie else "Sonarr has no entry for this show"


def _unmonitor_movie(row: DeletionRow, client: ArrClient) -> int | str:
    """Unmonitor the Radarr entry matching *row*; return its id, or why none matches."""
    tmdb_id = row.tmdb_id
    if not tmdb_id:
        return "Plex has no TMDB id for this movie"
    entry = lookup_entry(row.radarr_id, client.get_movie_by_id, client.get_movie_by_tmdb, tmdb_id)
    if not entry or not isinstance(entry.get("id"), int):
        return _no_entry(True)
    if entry.get("tmdbId") != tmdb_id:
        return "Radarr’s entry is a different movie (TMDB id differs)"
    index = build_arr_index([entry], [])
    radarr_id = next(
        (
            found
            for path in tracked_paths(row) or []
            if (found := index_match_movie(index, tmdb_id=tmdb_id, plex_file_path=path)) is not None
        ),
        None,
    )
    if radarr_id is None:
        return "Radarr’s folder for this movie is not the one Plex used"
    # A second copy (a 4K library, say) can share the id and the folder name;
    # unmonitoring its entry would stop Radarr upgrading the copy that was kept.
    movie_file = entry.get("movieFile")
    if movie_file is not None or entry.get("hasFile"):
        key = _arr_file_key(movie_file)
        if key is None or key not in _removed_file_keys(row):
            return "Radarr’s file for this movie is not one mediaman deleted"
    client.unmonitor_movie(radarr_id)
    return radarr_id


def _unmonitor_season(row: DeletionRow, client: ArrClient) -> int | str:
    """Unmonitor the Sonarr season matching *row*; return its show's id, or why none matches."""
    tvdb_id = row.tvdb_id
    if not tvdb_id:
        return "Plex has no TVDB id for this show"
    season = row.season_number
    if season is None:
        return "mediaman does not know this season’s number"
    series = lookup_entry(
        row.sonarr_id, client.get_series_by_id, client.get_series_by_tvdb, tvdb_id
    )
    if not series or not isinstance(series.get("id"), int):
        return _no_entry(False)
    if series.get("tvdbId") != tvdb_id:
        return "Sonarr’s entry is a different show (TVDB id differs)"
    index = build_arr_index([], [series])
    ref = index.series.get(tvdb_id)
    if ref is None or season not in ref.seasons:
        return "Sonarr does not have this season"
    sonarr_id = next(
        (
            found
            for folder in {os.path.dirname(path) for path in tracked_paths(row) or []}
            if (
                found := index_match_season(
                    index, tvdb_id=tvdb_id, season_number=season, plex_file_path=folder
                )
            )
            is not None
        ),
        None,
    )
    if sonarr_id is None:
        return "Sonarr’s folder for this show is not the one Plex used"
    # Sonarr still lists the removed files until its own rescan; any other
    # file in the season is a copy that was kept.
    removed = _removed_file_keys(row)
    for episode_file in client.get_episode_files(sonarr_id):
        if (
            isinstance(episode_file, Mapping)
            and episode_file.get("seasonNumber") == season
            and _arr_file_key(episode_file) not in removed
        ):
            return "Sonarr has a file in this season that mediaman did not delete"
    client.unmonitor_season(sonarr_id, season)
    return sonarr_id


def _unmonitor(row: DeletionRow, client: ArrClient) -> int | str | None:
    """Stop Radarr/Sonarr re-downloading a deleted item.

    Returns the id of the entry unmonitored, or why none was when that must be
    told. Only ever unmonitors, after checking it is the same item: the files are
    already gone, so a wrong match could at worst stop a download, never delete
    anything. With no entry for the item, there is nothing to unmonitor. Raises
    when the service gives no answer.
    """
    is_movie = row.media_type == "movie"
    service = _service(row)
    try:
        outcome = _unmonitor_movie(row, client) if is_movie else _unmonitor_season(row, client)
    except _ARR_ERRORS as exc:
        if _gave_no_answer(exc):
            raise
        logger.warning("Unmonitor in %s failed for %r", service, row.title, exc_info=True)
        outcome = f"{service} returned an error"
    if isinstance(outcome, int):
        return outcome
    reason = outcome
    if reason == _no_entry(is_movie):
        # Nothing to unmonitor, and nothing it could download again.
        logger.info("engine.delete.unmonitor_none media_id=%s — %s", row.media_item_id, reason)
        return None
    return _not_unmonitored(row, reason)


def _service(row: DeletionRow) -> str:
    return "Radarr" if row.media_type == "movie" else "Sonarr"


def _not_unmonitored(row: DeletionRow, reason: str) -> str:
    logger.warning("engine.delete.unmonitor_skipped media_id=%s — %s", row.media_item_id, reason)
    return (
        f"Not unmonitored in {_service(row)}: {row.title} — {reason}; it was deleted, but "
        f"{_service(row)} may download it again"
    )


def _not_told_yet(row: DeletionRow) -> str:
    service = _service(row)
    return (
        f"Not unmonitored in {service} yet: {row.title} — {service} cannot be used now; "
        "it may download it again until it is told"
    )


def _warned_not_told(conn: sqlite3.Connection, row: DeletionRow) -> bool:
    """Return True if History warned that *row*'s service was not told of its deletion.

    Matched by action alone, not its wording: while the mark waits, that warning is the
    only ``unmonitor_skipped`` its deletion gets.
    """
    found = conn.execute(
        "SELECT 1 FROM audit_log WHERE media_item_id = ? AND id > ? "
        "AND action = 'unmonitor_skipped' LIMIT 1",
        (row.media_item_id, row.id),
    ).fetchone()
    return found is not None


def _on_disk_again(row: DeletionRow) -> bool:
    paths = row.removed_paths.union(tracked_paths(row) or [])
    return any(os.path.lexists(path) for path in paths)


def _entry_to_rescan(row: DeletionRow, client: ArrClient) -> int | None:
    """Return the id of the Radarr/Sonarr entry with *row*'s TMDB/TVDB id, or None."""
    if row.media_type == "movie":
        own_id, key, stored_id = row.tmdb_id, "tmdbId", row.radarr_id
        lookups: tuple[Callable[[int], Any], Callable[[int], Any]] = (
            client.get_movie_by_id,
            client.get_movie_by_tmdb,
        )
    else:
        own_id, key, stored_id = row.tvdb_id, "tvdbId", row.sonarr_id
        lookups = client.get_series_by_id, client.get_series_by_tvdb
    if not own_id:
        return None
    entry = lookup_entry(stored_id, *lookups, own_id)
    if not entry or entry.get(key) != own_id or not isinstance(entry.get("id"), int):
        return None
    return int(entry["id"])


class _Told(NamedTuple):
    """What became of a booked deletion's mark: the entry left to rescan, and what to audit.

    With *keep* the mark stays as it is, for the next call to try again. *unlisted*
    is set when the service answered that it has no entry for the title.
    """

    rescan_id: int | None = None
    note: str | None = None
    keep: bool = False
    unlisted: bool = False


def _tell(
    conn: sqlite3.Connection,
    row: DeletionRow,
    *,
    radarr_client: ArrClient | None,
    sonarr_client: ArrClient | None,
    turn: ArrTurn,
) -> _Told:
    """Unmonitor a booked deletion, or find why not; *turn* learns of a service giving no answer."""
    service = _service(row)
    client = radarr_client if row.media_type == "movie" else sonarr_client
    if client is None and service not in turn.unusable:
        return _Told()
    left = f"Left monitored in {service}: {row.title}"
    if _on_disk_again(row):
        return _Told(note=f"{left} — a copy of it is on disk again")
    later = _Told(note=_not_told_yet(row), keep=True)
    if client is None or service in turn.unusable:
        return later
    began = monotonic()
    if was_requested_since(conn, row):
        note = f"{left} — it was asked for again after its deletion"
        try:
            return _Told(_entry_to_rescan(row, client), note)
        except _ARR_ERRORS as exc:
            logger.warning("Lookup for a rescan failed for %r", row.title, exc_info=True)
            if _gave_no_answer(exc):
                turn.note_no_answer(service, exc, began)
            turn.unanswered.add(row.id)
            return _Told(keep=True)
    try:
        outcome = _unmonitor(row, client)
    except _ARR_ERRORS as exc:
        logger.warning("%s gave no answer to unmonitor %r", service, row.title, exc_info=True)
        turn.note_no_answer(service, exc, began)
        turn.unanswered.add(row.id)
        return later
    if outcome is None:
        return _Told(unlisted=True)
    return _Told(rescan_id=outcome) if isinstance(outcome, int) else _Told(note=outcome)


def _drop_old_marks(
    conn: sqlite3.Connection,
    *,
    radarr_client: ArrClient | None,
    sonarr_client: ArrClient | None,
    turn: ArrTurn,
) -> None:
    """Drop, auditing each, the marks older than _MARK_MAX_AGE of a service that is set up."""
    for row, rescan in fetch_old_marks(conn, (now_utc() - _MARK_MAX_AGE).isoformat()):
        service = _service(row)
        client = radarr_client if row.media_type == "movie" else sonarr_client
        if client is None and service not in turn.unusable:
            continue
        # Said alike whether it was asked and gave no answer, or never asked (dry run, app off).
        waited = f"within {_MARK_MAX_AGE.days} days of its deletion"
        note = (
            f"Not rescanned in {service}: {row.title} — {service} was not asked to rescan {waited}; "
            "it may still list the deleted files"
            if rescan
            else f"Left monitored in {service}: {row.title} — {service} was not told "
            f"{waited}, so it may download it again"
        )
        logger.warning("engine.delete.mark_dropped media_id=%s — %s", row.media_item_id, note)
        with conn:
            if finish_unmonitor(conn, row.id):
                log_audit(conn, row.media_item_id, "unmonitor_skipped", note)


def unmonitor_deleted(
    conn: sqlite3.Connection,
    *,
    radarr_client: ArrClient | None,
    sonarr_client: ArrClient | None,
    turn: ArrTurn,
) -> None:
    """Unmonitor in Radarr/Sonarr every booked deletion still marked for it.

    The mark of an entry unmonitored then waits for rescan_deleted. A service
    without a client is not set up, so there is nothing to unmonitor; one *turn*
    finds unusable is set up but cannot be used now. *turn* is the pass's own,
    so a title given no answer is not waited for again.

    Runs after the deletion committed, so a slow response never holds the write
    lock, and commits each item's outcome as it goes: one a dead process left
    marked is done by the next call. It is tried once, or kept marked while its
    service gives no answer, but not for ever; a skip is audited once as
    ``unmonitor_skipped`` and the deletion stays booked either way. A title
    that came back meanwhile is left monitored; one asked for again is only
    rescanned, as Radarr/Sonarr would not fetch files it still lists.

    With the download engine on, nothing is told: the marks stay, so Radarr and Sonarr are
    still told should the engine be switched off again.
    """
    if arr_or_engine.engine_on():
        return
    _drop_old_marks(conn, radarr_client=radarr_client, sonarr_client=sonarr_client, turn=turn)
    for row in fetch_pending_unmonitors(conn):
        if row.id in turn.unanswered:
            continue
        try:
            told = _tell(
                conn,
                row,
                radarr_client=radarr_client,
                sonarr_client=sonarr_client,
                turn=turn,
            )
        except sqlite3.Error:
            raise
        # rationale: the mark of a row that always fails would stop every later pass and sync.
        except Exception as exc:
            logger.exception("engine.delete.unmonitor_failed media_id=%s", row.media_item_id)
            told = _Told(
                note=_not_unmonitored(
                    row, f"an unexpected error stopped it ({exc.__class__.__name__})"
                )
            )
        with conn:
            if told.keep:
                news = told.note is not None and not was_audited_since(
                    conn, row.id, row.media_item_id, "unmonitor_skipped", told.note
                )
                if row.id in turn.unanswered:
                    mark_unanswered(conn, row.id)
            elif told.rescan_id is not None:
                news = await_rescan(conn, row.id, told.rescan_id)
            else:
                news = finish_unmonitor(conn, row.id)
            if news and told.note is not None:
                log_audit(conn, row.media_item_id, "unmonitor_skipped", told.note)
            # History said it may download it again; say it no longer can, once the service said so.
            elif (
                news
                and (told.rescan_id is not None or told.unlisted)
                and _warned_not_told(conn, row)
            ):
                service = _service(row)
                if told.unlisted:
                    action = "delete_unlisted"
                    detail = (
                        f"Not monitored in {service}: {row.title} — once it answered, it no "
                        "longer listed it, so it will not download it again"
                    )
                else:
                    action = "delete_unmonitored"
                    detail = f"Unmonitored in {service}: {row.title} — once it answered"
                log_audit(conn, row.media_item_id, action, detail)


def rescan_deleted(
    conn: sqlite3.Connection,
    *,
    radarr_client: ArrClient | None,
    sonarr_client: ArrClient | None,
    turn: ArrTurn,
) -> None:
    """Ask Radarr/Sonarr to look at the disk again for the entries whose files were deleted.

    Until it does it still lists the files, so a title asked for again reads as
    already there. An entry's mark goes once its rescan is asked for or the
    service refused the entry itself, so the next call asks for one a dead
    process or a failure left. A service *turn* finds unusable is asked nothing
    more. The marks of one without a client, so not set up, go. With the download engine on,
    nothing is asked and every mark stays.
    """
    if arr_or_engine.engine_on():
        return
    for movies, client in ((True, radarr_client), (False, sonarr_client)):
        service = "Radarr" if movies else "Sonarr"
        try:
            for entry_id, audit_ids in fetch_pending_rescans(conn, movies=movies).items():
                if service in turn.unusable:
                    break
                asked = client is None or _ask_rescan(client, entry_id, service, turn)
                with conn:
                    for audit_id in audit_ids:
                        if asked:
                            finish_unmonitor(conn, audit_id)
                        else:
                            mark_unanswered(conn, audit_id)
        # rationale: the deletions are booked and the marks stay for the next call.
        except Exception:
            logger.warning("Rescan of deleted titles failed (%s)", service, exc_info=True)


def _ask_rescan(client: ArrClient, entry_id: int, service: str, turn: ArrTurn) -> bool:
    """Ask for a rescan of the entry; return False when it is to be asked for again later."""
    began = monotonic()
    try:
        (client.rescan_movie if service == "Radarr" else client.rescan_series)(entry_id)
    # rationale: one entry's failure, whatever it is, must not hold up the others.
    except Exception as exc:
        if isinstance(exc, SafeHTTPError) and exc.status_code in (400, 404):
            logger.info("engine.delete.rescan_refused entry_id=%s", entry_id)
            return True
        logger.warning("Rescan failed (%s entry %s)", service, entry_id, exc_info=True)
        turn.note_no_answer(service, exc, began)
        return False
    return True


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
    """Return what mediaman's removal and Radarr/Sonarr's delete took between them."""
    return TrackedFilesResult(
        removed=[*mine.removed, *theirs.removed],
        bytes_freed=mine.bytes_freed + theirs.bytes_freed,
        not_found=[*mine.not_found, *theirs.not_found],
        skipped_protected=[*mine.skipped_protected, *theirs.skipped_protected],
        failed=[*mine.failed, *theirs.failed],
    )


def _held_in_folder(conn: sqlite3.Connection, folder: str, exclude: Collection[str]) -> list[str]:
    """Return the titles of the items, but those in *exclude*, with a file at or under *folder*."""
    inside = folder.rstrip(os.sep) + os.sep
    titles = []
    for item in conn.execute("SELECT id, title, file_path, tracked_files FROM media_items"):
        if item["id"] in exclude:
            continue
        try:
            tracked = json.loads(item["tracked_files"] or "[]")
        except ValueError:
            tracked = []
        entries = tracked if isinstance(tracked, list) else []
        paths = [item["file_path"], *(e.get("path") for e in entries if isinstance(e, dict))]
        if any(isinstance(p, str) and (p == folder or p.startswith(inside)) for p in paths):
            titles.append(str(item["title"]))
    return titles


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


class DeletionExecutor:
    """Executes pending deletions whose grace period has elapsed.

    Runs the deletion loop:
    allowlist read, stuck-state recovery, two-phase on-disk rm, audit
    logging, best-effort Radarr/Sonarr unmonitor calls after a match, and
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
        sonarr_client: Optional Sonarr API client; it deletes the files of the
            seasons it holds, then unmonitors them.
        radarr_client: Optional Radarr API client; it deletes the movies it
            holds files of, with their folders.
        unusable_arrs: The services set up that cannot be used: a title of
            theirs waits, rather than mediaman removing its files itself.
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
        sonarr_client: ArrClient | None = None,
        radarr_client: ArrClient | None = None,
        unusable_arrs: Collection[str] = (),
        read_sessions: Callable[[], Sequence[PlexSession]] | None = None,
    ) -> None:
        self._conn = conn
        self._read_sessions = read_sessions
        # What plays now, read once by the scheduled pass; None in a pass run for the evictor.
        self._playing: PlayingNow | None = None
        # The rows the evictor lined up, which the scheduled pass leaves to it.
        self._evicting: frozenset[int] = frozenset()
        self._dry_run = dry_run
        self._cleanup_snoozes = cleanup_snoozes
        self._inactivity_days = inactivity_days
        self._sonarr = sonarr_client
        self._radarr = radarr_client
        # Action row id -> the folder found missing or empty that holds it back.
        self._waiting: dict[int, str] = {}
        self._unread_libraries: Collection[str] = ()
        self._gone_libraries: Collection[str] = ()
        # The titles of the libraries Plex does not list now.
        self._gone_titles: list[_Title] = []
        # The scan's Radarr/Sonarr dates, which say whose date it could not read.
        self._arr_dates: ArrDateCache | None = None
        # The files held for titles removed from the library: True by a keep, False by a watch.
        self._held_files: dict[str, bool] = {}
        # Radarr/Sonarr set up but not to be used, so their titles stay marked.
        self._unusable_arrs = frozenset(unusable_arrs)
        self._turn = ArrTurn()
        # The download engine when it is on, resolved at the start of each live pass.
        self._engine: Engine | None = None

    def execute(
        self,
        *,
        unread_libraries: Collection[str] = (),
        gone_libraries: Collection[int] = (),
        arr_dates: ArrDateCache | None = None,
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
        Radarr/Sonarr date *arr_dates* could not read: it may have a new episode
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
           mark 'deleting', delete its tracked files, commit audit + unmonitor.
        4. Live: record which roots or folders held rows back, for the storage panel.
        5. Clean up expired snoozes unless dry-run.
        6. Live: ask Radarr/Sonarr to rescan what was unmonitored, then or by an earlier run.

        With the download engine on, a live pass asks no Radarr/Sonarr and removes each title's
        files itself once the engine has forgotten them; while the engine is not running yet it
        deletes nothing.
        """
        now = now_utc()
        self._engine = None
        if not self._dry_run and arr_or_engine.engine_on():
            try:
                self._engine = arr_or_engine.engine_or_none()
            except EngineUnavailable:
                logger.warning(
                    "engine.delete.engine_starting — the download engine is not running yet; "
                    "deleting nothing this pass"
                )
                return {"deleted": 0, "reclaimed_bytes": 0}
            self._radarr = self._sonarr = None
            self._unusable_arrs = frozenset()
        self._unread_libraries = unread_libraries
        self._gone_libraries = {str(library) for library in gone_libraries}
        self._gone_titles = self._titles_of(gone_libraries)
        self._arr_dates = arr_dates
        self._held_files = files_held_for_gone_titles(self._conn, self._inactivity_days)
        self._turn = ArrTurn(unusable=set(self._unusable_arrs))
        self._playing = None
        self._evicting = frozenset()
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
        result = self._execute_live(rows, now)
        # Last, so a slow answer delays no deletion.
        rescan_deleted(
            self._conn,
            radarr_client=self._radarr,
            sonarr_client=self._sonarr,
            turn=self._turn,
        )
        return result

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
            self._unmonitor()
        return repository.fetch_pending_deletions(self._conn, now.isoformat())

    def _unmonitor(self) -> None:
        try:
            unmonitor_deleted(
                self._conn,
                radarr_client=self._radarr,
                sonarr_client=self._sonarr,
                turn=self._turn,
            )
        # rationale: the deletions are committed and the marks stay for the next pass, so
        # nothing here may leave the rows still due unhandled.
        except Exception:
            logger.exception("engine.delete.unmonitor_pass_failed — the next pass tries again")

    def _execute_live(self, rows: list[DeletionRow], now: datetime) -> DeletionResult:
        """Delete each eligible row from disk, fail-closed on an empty allowlist."""
        deleted_count = 0
        reclaimed_bytes = 0
        self._waiting = {}
        book_removed_files(self._conn)
        self._conn.commit()
        allowed_roots = repository.read_delete_allowed_roots_setting(self._conn)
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

    def _must_wait(self, row: DeletionRow) -> bool:
        """Return True while what Plex answered does not tell whether *row*'s item may go.

        Or while a file of it is held for a title removed from the library.
        """
        return (
            row.id in self._evicting
            or self._plays(row)
            or row.library_id in self._unread_libraries
            or self._date_unknown(row)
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

    def _date_unknown(self, row: DeletionRow) -> bool:
        return self._arr_dates is not None and self._arr_dates.date_unknown(
            row.file_path or "", movie=row.media_type == "movie"
        )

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
        if self._date_unknown(row):
            return (
                "its Radarr/Sonarr date could not be read in this scan; the deletion waits for "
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
        already removed, so the new one starts afresh, and Radarr/Sonarr keep
        monitoring it. Or an item whose files are all removed, which the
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
                book_deletion(
                    self._conn,
                    row,
                    "Deleted (recovered)",
                    row.removed_bytes or None,
                    unmonitor=not replaced,
                )
            self._conn.commit()
            if booked:
                if not replaced:
                    self._forget_booked([row])
                self._unmonitor()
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

        Only the tracked files go. Radarr or Sonarr deletes those of a title it
        holds (_plan_arr); mediaman removes the rest itself, with their sidecars
        and the folders they leave bare.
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

        waiting = self._held_back(row, now_iso)
        if waiting:
            repository.mark_delete_status(self._conn, row.id, "pending")
            self._say_it_waits(row, waiting)
            self._conn.commit()
            return [], 0

        if self._cancel_if_released(row):
            self._conn.commit()
            return [], 0

        if not path.strip():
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

        if row.removal_intent:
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

        if tracked_paths(row) is None:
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
        # Radarr/Sonarr is asked before the rows are read again below.
        plans = None if waiting or replaced or changed else self._plan_arr(closing)
        # A keep or clear may have landed while the disk was read; read the
        # rows after the disk, so the window left before the removal is small.
        if plans is None or not self._still_removable(
            row, co_located, path, now_iso, unavailable=unavailable
        ):
            for claimed in (row, *co_located):
                if not waiting:
                    clear_removal_intent(self._conn, claimed.id)
                repository.mark_delete_status(self._conn, claimed.id, "pending")
            self._conn.commit()
            return [], 0
        owned = [(done, file) for done in closing for file in tracked_paths(done) or []]
        protected = fetch_tracked_paths_in_folders(
            self._conn,
            {os.path.dirname(file) for _, file in owned},
            [done.media_item_id for done in closing],
        )
        limits: dict[str, str] = {}
        for done, file in owned:
            folder, limit = str(Path(file).parent), _folder_limit(done, file)
            # Files sharing a folder walk only as far as the lowest limit allows.
            if folder not in limits or len(Path(limit).parts) > len(Path(limits[folder]).parts):
                limits[folder] = limit
        removal = self._remove(row, closing, plans, allowed_roots, protected)
        if removal is None:
            for other in co_located:
                repository.mark_delete_status(self._conn, other.id, "pending")
            self._conn.commit()
            return [], 0
        result, asked = removal
        # Recovery books a stuck row only from this record, so it is committed
        # before anything else can fail or the process can die.
        unrecorded = self._commit_record(row, closing, result, asked)
        if result.removed:
            _remove_bare_folders(self._conn, row, result.removed, allowed_roots, limits)
        closed = self._settle(row, closing, co_located, result, unrecorded)
        # Commit *before* the Radarr/Sonarr unmonitor HTTP calls: the unmonitor
        # is best-effort and a slow response must not hold the write lock.
        self._conn.commit()
        if closed:
            self._unmonitor()
        return closed, result.bytes_freed

    def _plan_arr(self, closing: list[DeletionRow]) -> dict[int, ArrDelete] | None:
        """Ask Radarr/Sonarr which of *closing* it holds files of; their deletes by row id.

        A row whose service is not set up is left out, for mediaman to remove its files
        itself. None, with History told why, when the removal must wait: the service is set
        up but cannot be used, gave no answer or an error, or holds the title but not as
        mediaman tracks it.
        """
        # No write may be held through the requests below.
        self._conn.commit()
        plans: dict[int, ArrDelete] = {}
        for done in closing:
            service = _service(done)
            client = self._radarr if done.media_type == "movie" else self._sonarr
            if service in self._turn.unusable:
                self._audit_arr_wait(done, f"{service} cannot be used now")
                return None
            if client is None:
                continue
            began = monotonic()
            try:
                plan = (
                    plan_movie(
                        client,
                        stored_id=done.radarr_id,
                        tmdb_id=done.tmdb_id,
                        tracked_files=done.tracked_files or [],
                    )
                    if done.media_type == "movie"
                    else plan_season(
                        client,
                        stored_id=done.sonarr_id,
                        tvdb_id=done.tvdb_id,
                        season=done.season_number,
                        tracked_files=done.tracked_files or [],
                    )
                )
            except ArrRefused as exc:
                logger.warning(
                    "engine.delete.arr_refused media_id=%s — %s", done.media_item_id, exc
                )
                _audit_once(
                    self._conn,
                    done,
                    "delete_refused",
                    f"Not deleted: {done.title} — {exc}, so {service} is not asked to delete it",
                )
                return None
            except sqlite3.Error:
                raise
            # rationale: a title whose lookup always fails must not stop every later one.
            except Exception as exc:
                logger.warning(
                    "%s lookup before a delete failed for %r", service, done.title, exc_info=True
                )
                if _gave_no_answer(exc):
                    self._turn.note_no_answer(service, exc, began)
                    self._audit_arr_wait(done, f"{service} gave no answer")
                else:
                    self._audit_arr_wait(done, f"{service} returned an error")
                return None
            if plan is not None:
                plans[done.id] = plan
        return plans

    def _audit_arr_wait(self, row: DeletionRow, why: str) -> None:
        _audit_once(
            self._conn,
            row,
            "delete_awaiting_scan",
            f"Not deleted yet: {row.title} — {why}; the deletion waits until it can be asked to "
            "delete the files",
        )

    def _remove(
        self,
        row: DeletionRow,
        closing: list[DeletionRow],
        plans: dict[int, ArrDelete],
        allowed_roots: list[str],
        protected: set[str],
    ) -> tuple[TrackedFilesResult, dict[str, list[int]]] | None:
        """Remove *closing*'s files: through Radarr/Sonarr those *plans* holds, the rest here.

        Returns what left the disk, and the marks of the files still on disk that a delete
        Radarr/Sonarr was asked for may yet take. None when the removal was refused or
        failed, the rows left as that says; then Radarr/Sonarr has not been asked.
        """
        if plans and (refusal := self._refuse_arr_delete(closing, plans, allowed_roots, protected)):
            logger.warning("engine.delete.arr_delete_refused id=%s — %s", row.id, refusal)
            for done in closing:
                clear_removal_intent(self._conn, done.id)
            repository.mark_delete_status(self._conn, row.id, "pending")
            _audit_once(self._conn, row, "delete_refused", f"Not deleted: {row.title} — {refusal}")
            self._conn.commit()
            return None
        here = [done for done in closing if done.id not in plans]
        mine = TrackedFilesResult(removed=[], bytes_freed=0, not_found=[])
        if here and self._engine is not None:
            removed = self._remove_with_engine(
                self._engine, row, closing, here, allowed_roots, protected
            )
            if removed is None:
                return None
            mine = removed
        elif here:
            removed = _delete_files_on_disk(
                self._conn,
                row,
                [entry for done in here for entry in done.tracked_files or []],
                allowed_roots,
                protected,
                {path for done in here for path in done.removed_paths},
                closing,
            )
            if removed is None:
                return None
            mine = removed
        if not plans:
            return mine, {}
        theirs, asked = self._delete_through_arr(row, closing, plans)
        return _joined(mine, theirs), asked

    def _remove_with_engine(
        self,
        engine: Engine,
        row: DeletionRow,
        closing: list[DeletionRow],
        here: list[DeletionRow],
        allowed_roots: list[str],
        protected: set[str],
    ) -> TrackedFilesResult | None:
        """Remove *here*'s files and those the engine holds of them that Plex does not list,
        then have the engine forget each movie or season whose files all went.

        Every path to go is checked first. A file that also holds an episode of a season that
        stays is kept, and does not hold its row back. One that fails to go keeps its title in
        the engine, and its row pending, so the next pass removes it and forgets the title then.
        None, the rows left pending and History told why, when the removal must wait or is
        refused; a title the engine does not hold has only Plex's files removed.
        """
        if any(done.media_type != "movie" and done.season_number is None for done in here):
            self._wait_for_engine(row, closing, "its season number is not known")
            return None
        try:
            found = read_engine_removal(engine, [_engine_item(done) for done in here])
        except EngineError as exc:
            logger.warning("engine.delete.engine_refused id=%s — %s", row.id, exc)
            self._wait_for_engine(row, closing, f"the download engine could not be asked ({exc})")
            return None
        plex = {_norm(path) for done in here for path in tracked_paths(done) or []}
        for done in here:
            own = {_norm(path) for path in tracked_paths(done) or []}
            if own and own <= found.shared:
                self._refuse(row, closing, _ALL_SHARED)
                return None
        extra = {
            _norm(f.path): f
            for target in found.targets
            for f in target.files
            if _norm(f.path) not in plex
        }
        beside = fetch_tracked_paths_in_folders(
            self._conn,
            {os.path.dirname(path) for path in extra},
            [done.media_item_id for done in closing],
        )
        protected = protected | found.kept | beside
        staying = {_norm(path) for path in protected}
        for path in sorted((plex | set(extra)) - staying):
            if (refusal := why_not_deletable(path, allowed_roots)) is not None:
                self._refuse(row, closing, refusal)
                return None
        entries = [
            *(entry for done in here for entry in done.tracked_files or []),
            *({"path": f.path, "size": f.size_bytes} for f in extra.values()),
        ]
        result = _delete_files_on_disk(
            self._conn,
            row,
            entries,
            allowed_roots,
            protected,
            {path for done in here for path in done.removed_paths},
            closing,
        )
        if result is None:
            return None
        failed = {_norm(path) for path, _ in result.failed}
        tried = {_norm(entry["path"]) for entry in entries}
        # A file of the row another item tracks stays; the title is still forgotten and the row
        # done, since that file is protected whatever the engine holds.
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
                    ),
                )
            except (DeletionRefused, OSError) as exc:
                logger.warning("engine.delete.late_files_left id=%s — %s", row.id, exc)
        if found.shared:
            logger.info(
                "engine.delete.shared_kept id=%s files=%d — they hold episodes of a season "
                "that stays",
                row.id,
                len(found.shared & plex),
            )
        stays = found.shared | kept_back
        kept_out = [path for path in result.skipped_protected if _norm(path) not in stays]
        result = replace(result, skipped_protected=kept_out)
        if held:
            # Counted against *row*, so it stays pending for the next pass to finish.
            first = next(iter(tracked_paths(row) or [row.file_path or ""]))
            result = replace(result, failed=[*result.failed, (first, held[0])])
        return result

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
        if engine is None or not items:
            return
        try:
            found = read_engine_removal(engine, items)
            self._conn.commit()
            given = [f for t in found.targets for f in engine.forget_files(t.key, t.season)]
        except EngineError as exc:
            logger.warning("engine.delete.forget_booked_failed — %s", exc)
            return
        left = [f for f in given if _norm(f.path) not in found.kept]
        roots = repository.read_delete_allowed_roots_setting(self._conn)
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

    def _refuse_arr_delete(
        self,
        closing: list[DeletionRow],
        plans: dict[int, ArrDelete],
        allowed_roots: list[str],
        protected: set[str],
    ) -> str | None:
        """Say why Radarr/Sonarr may not delete what *plans* holds, or None when it may.

        Its files must be inside the delete roots, and what it deletes must hold no file of
        an item not removed with them: Radarr deletes the movie's folder whole.
        """
        others = {str(Path(path)) for path in protected}
        exclude = [done.media_item_id for done in closing]
        for done in closing:
            plan = plans.get(done.id)
            if plan is None:
                continue
            for path in tracked_paths(done) or []:
                if not path_within_delete_roots(path, allowed_roots):
                    return f"{path} is not inside a delete folder"
                if str(Path(path)) in others:
                    return f"another item tracks {path}"
            if plan.folder is None:
                continue
            if not path_within_delete_roots(plan.folder, allowed_roots):
                return f"Radarr would delete {plan.folder}, which is not inside a delete folder"
            if held := _held_in_folder(self._conn, plan.folder, exclude):
                return (
                    f"Radarr would delete {plan.folder} whole, and it also holds files of "
                    f"{', '.join(held)}"
                )
        return None

    def _delete_through_arr(
        self, row: DeletionRow, closing: list[DeletionRow], plans: dict[int, ArrDelete]
    ) -> tuple[TrackedFilesResult, dict[str, list[int]]]:
        """Ask Radarr/Sonarr for the deletes *plans* holds; return what left the disk.

        A file still on disk once the service answered, or once it failed to, is left: its
        row is not booked, and History says why. Each row records the files it asks to go
        before it asks; those still on disk after a delete that was answered, or may have
        reached the service, are returned with their marks, so a later pass books them once
        they go; a delete refused, or never sent, takes its marks back.
        """
        # No write may be held through the requests below.
        self._conn.commit()
        target_of = {
            str(Path(path)): plans[done.id]
            for done in closing
            if done.id in plans
            for path in tracked_paths(done) or []
        }
        sizes: dict[str, int] = {}
        not_found: list[str] = []
        for path in target_of:
            try:
                sizes[path] = os.lstat(path).st_size
            except FileNotFoundError:
                not_found.append(path)
            except OSError:
                sizes[path] = 0
        unfinished: dict[ArrDelete, str] = {}
        refused: set[ArrDelete] = set()
        marks: dict[str, list[int]] = {}
        for target in dict.fromkeys(target_of.values()):
            client = self._radarr if target.service == "Radarr" else self._sonarr
            asking = [done for done in closing if plans.get(done.id) == target]
            for done in asking:
                own = {}
                for path in tracked_paths(done) or []:
                    key = str(Path(path))
                    if key in sizes and (stamp := _stamp(key)) is not None:
                        own[key] = marks[key] = [*stamp, sizes[key]]
                if own:
                    record_arr_delete_asked(self._conn, done.id, own)
            # Committed before the request: once the service is asked, only this record
            # tells a later pass that the files it takes went with this deletion.
            self._conn.commit()
            began = monotonic()
            try:
                if client is None:
                    raise ArrError(f"{target.service} is not set up")
                arr_delete(client, target)
                logger.info(
                    "engine.delete.arr id=%s service=%s entry=%s files=%s",
                    row.id,
                    target.service,
                    target.entry_id,
                    list(target.file_ids),
                )
            # rationale: whatever the error, the disk says below what the delete took.
            except Exception as exc:
                logger.warning(
                    "%s did not finish deleting %r", target.service, row.title, exc_info=True
                )
                if _gave_no_answer(exc):
                    self._turn.note_no_answer(target.service, exc, began)
                if not _gave_no_answer(exc) or _never_sent(exc):
                    refused.add(target)
                    # Nothing this request does can take the files now, so no later pass may
                    # book their going as its doing.
                    for done in asking:
                        own_paths = {str(Path(path)) for path in tracked_paths(done) or []}
                        take_back_arr_delete_asked(self._conn, done.id, own_paths, done.arr_removal)
                    self._conn.commit()
                unfinished[target] = (
                    f"{target.service} did not finish the delete ({exc.__class__.__name__})"
                )
        left = set(
            still_on_disk(list(sizes), wait_seconds=0 if unfinished else _ARR_GONE_WAIT_SECONDS)
        )
        removed = [path for path in sizes if path not in left]
        asked = {
            path: mark
            for path, mark in marks.items()
            if path in left and target_of[path] not in refused
        }
        result = TrackedFilesResult(
            removed=removed,
            bytes_freed=sum(sizes[path] for path in removed),
            not_found=not_found,
            failed=[
                (
                    path,
                    unfinished.get(target_of[path])
                    or f"{target_of[path].service} answered the delete, but it is still on disk",
                )
                for path in sizes
                if path in left
            ],
        )
        return result, asked

    def _commit_record(
        self,
        row: DeletionRow,
        closing: list[DeletionRow],
        result: TrackedFilesResult,
        asked: dict[str, list[int]],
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
                unrecorded = self._record_removal(row, closing, result, asked)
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
        asked: dict[str, list[int]],
    ) -> set[int]:
        """Add what *result* removed to each closing row's record of removed files.

        The bytes freed are credited to *row* alone, so the audit total matches
        what left the disk. Each row keeps the marks of its files still on disk
        that a delete Radarr/Sonarr was asked for may yet take, *asked* among them.
        Returns the ids of the rows that are gone.
        """
        unrecorded: set[int] = set()
        for done in closing:
            gone = _own_removed(done, result)
            freed = result.bytes_freed if done is row else 0
            own = {str(Path(path)) for path in tracked_paths(done) or []}
            arr = {
                **{path: mark for path, mark in done.arr_removal.items() if path not in gone},
                **{path: mark for path, mark in asked.items() if path in own},
            }
            if not gone and not freed and not arr:
                clear_removal_intent(self._conn, done.id)
            elif not record_removed_files(
                self._conn,
                done.id,
                done.removed_paths | gone,
                done.removed_bytes + freed,
                {**done.removed_sizes, **_tracked_sizes(done)},
                own - gone - done.removed_paths,
                arr=arr,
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
                book_deletion(self._conn, done, "Deleted", space or None, unmonitor=True)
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
            or self._date_unknown(row)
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
            book_deletion(self._conn, row, "Deleted", row.removed_bytes or None, unmonitor=finished)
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
        held = fetch_media_held_outside_pass(self._conn, row.media_item_id, path, now_iso)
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
