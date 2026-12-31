"""Delete a library item through the download engine: preview what a delete would do, then confirm it.

The engine forgets the title's files and mediaman removes them itself, through the same guarded
removal as a scheduled deletion.

The web route and the Claude tools both delete through `delete_confirm`, so they share one
safety path: admin only, the rate limit, the keep and running-deletion checks, the playing
check, the files checked against the delete folders, the delete intent written before anything
is removed, and the audit row after it. The web route also has a daily allowance, past which
the password is asked for again. A delete is refused while downloads are switched off or the
engine is not running yet.
`delete_preview` runs the checks that need no delete and deletes nothing.

Each item goes through the same two-phase, three-transaction layout, deliberately split:

1. Snapshot transaction: read the media row and capture identifiers, then release the lock.
2. The disk and the engine are read with no DB transaction held, since either may be slow and
   would block every other SQLite writer. The files of every item that will go are worked out
   there, once (``plan_removal``), and any failed check refuses with nothing written. A
   delete-intent row names each item’s files before the first goes, so one cut short is finished
   by the next start (``finish_delete``).
3. Cleanup transaction: audit row and deleted-media identity, prune scheduled_actions, drop
   the media_items row, mark the intent complete.

A slow disk takes seconds to give back a large file, and nobody waits for that: the files are
only put aside on their disk, which takes them out of the library at once, and
``eviction.aside`` removes them behind the answer.

Items are deleted in turn; a failure stops the rest and names the ids already deleted. What
went of an item that failed half way is taken off its row and off the engine's record.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import stat
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    import sqlite3

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.disks import claims
from mediaman.domain.downloads import requested
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EngineUnavailable,
    SeasonState,
    TitleKey,
)
from mediaman.domain.eviction import aside, removing
from mediaman.domain.eviction.disks import disk_of_path, library_disks
from mediaman.domain.eviction.playing import playing_now, plex_sessions
from mediaman.domain.eviction.removed import note_removal
from mediaman.domain.eviction.removing import entered, hanging_folders
from mediaman.domain.library.scanner.deletions import folder_limit
from mediaman.domain.library.scanner.removal import (
    RemovalItem,
    RemovalPlan,
    RemovalRefused,
    came_meanwhile,
    came_text,
    forget_gone,
    plan_removal,
)
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    fetch_others_paths,
    is_latest_audit,
)
from mediaman.platform.db import write_transaction
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import (
    DeletionRefused,
    configured_delete_roots,
    delete_tracked_files,
    remove_empty_folders,
    same_file,
    saw_it_go,
    still_on_disk,
    unavailable_folder,
)
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.arr_move import MOVE_IN_FIRST, library_still_in_arr
from mediaman.shared.audit import log_audit
from mediaman.shared.settings_reader import plex_is_configured
from mediaman.shared.time import now_utc
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.repository.delete_intents import (
    IntentFile,
    _confirm_delete_intent,
    _fail_delete_intent,
    _record_delete_intent,
    deleting,
    intent_files,
    open_intent_files,
)
from mediaman.web.repository.kept import KeepsAsRead, fetch_keep, fetch_show_kept_status
from mediaman.web.repository.library_api import (
    DeletionRunning,
    Kept,
    MediaDeleteSnapshot,
    NotFound,
    deleted_before,
    end_show_keep,
    finalise_delete_in_tx,
    recheck_deletable,
    record_files_left,
    snapshot_media_for_delete,
)

logger = logging.getLogger(__name__)

# Per-admin cap on delete triggers.  Each call removes files, so it
# may remove files; tighter than keep: 20 per minute /
# 300 per day per actor.
_DELETE_LIMITER = RateLimiter(
    max_attempts=20,
    window_seconds=60,
    max_per_day=300,
    key="actor",
)

# Deletes one session may make in a day without the password entered again lately.
_DELETES_WITHOUT_PASSWORD = RateLimiter(max_attempts=3, window_seconds=86_400, key="actor")

# The most seasons of one show a single request may delete.
MAX_SEASONS = 200


class DeleteRefused(Exception):
    """A delete was refused or did not finish; *deleted* lists the ids already deleted. *title*
    is the one it is about, where it is about one: *message* leaves it to be named by whoever
    tells it."""

    def __init__(
        self,
        message: str | None,
        *,
        status: int = 409,
        error: str = "delete_refused",
        extra: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message or error)
        self.message = message
        self.status = status
        self.error = error
        self.extra = extra or {}
        self.deleted: list[str] = []
        self.title = ""


def _about(
    refused: DeleteRefused, found: list[tuple[str, MediaDeleteSnapshot]], media_id: str
) -> DeleteRefused:
    """*refused* with the title of *media_id*, and with its season said where several go."""
    snapshot = dict(found)[media_id]
    refused.title = snapshot.title
    number = snapshot.season_number
    if len(found) > 1 and number is not None:
        season = f"Season {number}" if number else "Specials"
        refused.message = f"{season}: {refused.message}"
    return refused


def _kept() -> DeleteRefused:
    return DeleteRefused(
        "This item is kept, so it cannot be deleted. Remove its keep first.", error="kept"
    )


def _not_there(conn: sqlite3.Connection, media_id: str) -> DeleteRefused:
    if deleted_before(conn, media_id):
        return DeleteRefused("It is already deleted.", error="already_deleted")
    return DeleteRefused(
        "This item is no longer in the library. Refresh the page.", error="not_in_library"
    )


def _recheck(
    conn: sqlite3.Connection, media_id: str, even_if_kept: Mapping[str, KeepsAsRead]
) -> None:
    try:
        recheck_deletable(conn, media_id, read=even_if_kept.get(media_id))
    except Kept as exc:
        raise _kept() from exc
    except NotFound as exc:
        raise _not_there(conn, media_id) from exc
    except DeletionRunning as exc:
        raise DeleteRefused(_DELETION_RUNNING_MESSAGE) from exc


_DELETION_RUNNING_MESSAGE = (
    "A scheduled deletion of this item is in progress; nothing was deleted. "
    "Try again once it finishes."
)


def _tracked_paths(snapshot: MediaDeleteSnapshot) -> list[str]:
    return [
        path
        for entry in snapshot.tracked_files or ()
        if isinstance(path := entry.get("path"), str) and path
    ]


def _unconfirmed(message: str) -> DeleteRefused:
    return DeleteRefused(message, error="delete_unconfirmed")


_LOCAL_GONE_WAIT_SECONDS = 5.0


def _what(snapshot: MediaDeleteSnapshot) -> str:
    return "movie" if snapshot.media_type == "movie" else "season"


def _work_out(
    conn: sqlite3.Connection,
    engine: Engine,
    found: list[tuple[str, MediaDeleteSnapshot]],
    roots: list[str],
    recorded: Collection[str] = (),
) -> RemovalPlan:
    """Every file that goes with *found*, worked out before the first goes.

    The files Plex lists, and those the engine holds of the title that Plex does not. A title
    the engine does not hold, or holds in another folder, has only Plex's files removed.
    *recorded* are the files a delete that was cut short was to remove.

    Raises:
        DeleteRefused: when a check failed; nothing was changed.
    """
    if not roots:
        raise DeleteRefused(
            "No delete folders are set in Settings, so mediaman cannot remove files; "
            "nothing was deleted"
        )
    # Read only then: every disk is looked at for it.
    disks = library_disks(conn) if hanging_folders() else []
    items = []
    for each, snapshot in found:
        movie = snapshot.media_type == "movie"
        if not movie and snapshot.season_number is None:
            why = "mediaman does not know this season’s number; nothing was deleted"
            raise _about(DeleteRefused(why), found, each)
        tracked = _tracked_paths(snapshot)
        if not tracked:
            why = (
                f"mediaman does not know this {_what(snapshot)}’s files yet; the next library "
                "scan records them. Nothing was deleted"
            )
            raise _about(DeleteRefused(why), found, each)
        on = disk_of_path(tracked[0], disks) if disks else None
        if on is not None and not on.trusted:
            why = f"This {_what(snapshot)} cannot be deleted now: {on.reason}. Nothing was deleted"
            raise _about(DeleteRefused(why), found, each)
        season = None if movie else snapshot.season_number
        items.append(
            RemovalItem(
                each, movie, snapshot.tmdb_id, snapshot.tvdb_id, season, tracked, tuple(recorded)
            )
        )
    removed = {path for each, _ in found for path in open_intent_files(conn, each)}
    try:
        plan = plan_removal(conn, engine, items, roots, removed=removed)
    except EngineUnavailable as exc:
        raise DeleteRefused(str(exc), status=503, error="engine_starting") from exc
    except EngineError as exc:
        raise DeleteRefused(
            "The download engine could not be asked about it; nothing was deleted",
            status=502,
            error="upstream_check_failed",
        ) from exc
    except RemovalRefused as exc:
        logger.warning("Not deleted: %s", exc)
        why = exc.plain
        why = f"{why[0].upper()}{why[1:]}; nothing was deleted"
        raise _about(DeleteRefused(why), found, exc.media_id) from exc
    for item, (each, snapshot) in zip(items, found, strict=True):
        what = _what(snapshot)
        if not plan.used_elsewhere.isdisjoint(str(Path(path)) for path in item.paths):
            why = f"Another library item uses files of this {what}; nothing was deleted"
            raise _about(DeleteRefused(why), found, each)
        if plan.missing[each] and not plan.of(each):
            why = (
                f"This {what}’s files are not where the last library scan found them, so they "
                "may have been moved or renamed. Nothing was deleted; press Delete again once a "
                "scan has found them"
            )
            raise _about(DeleteRefused(why), found, each)
    return plan


# Ends the ``target_id`` of the intents of a show deleted as a whole.
_WHOLE_SHOW = ":whole"


def _begin(
    conn: sqlite3.Connection,
    plan: RemovalPlan,
    media_id: str,
    snapshot: MediaDeleteSnapshot,
    whole_show: bool,
    even_if_kept: Mapping[str, KeepsAsRead],
) -> tuple[int, dict[str, IntentFile]]:
    """Record the files that are to go, unless something now forbids the delete; the intent's id
    and those files, with what an earlier try that was cut short removed."""
    files = open_intent_files(conn, media_id)
    files |= {f.path: IntentFile(f.size_bytes, f.stamp) for f in plan.of(media_id)}
    movie = snapshot.media_type == "movie"
    target = f"{'movie' if movie else 'tv'}:{snapshot.tmdb_id or ''}:"
    target += "" if movie else str(snapshot.season_number)
    target += _WHOLE_SHOW if whole_show and not movie else ""
    # One transaction, so a deletion pass cannot claim the item in between.
    with write_transaction(conn):
        _recheck(conn, media_id, even_if_kept)
        for kind, title_id in _engine_ids(conn, snapshot):
            if claims.being_moved(conn, kind, title_id, snapshot.season_number):
                raise DeleteRefused(claims.BEING_MOVED, error="being_moved")
        return _record_delete_intent(conn, media_id, target, files), files


def _engine_ids(conn: sqlite3.Connection, snapshot: MediaDeleteSnapshot) -> list[tuple[str, int]]:
    """The kind and id of each of the engine's titles with the item's TMDB id."""
    movie = snapshot.media_type == "movie"
    table = "engine_movies" if movie else "engine_series"
    rows = conn.execute(f"SELECT id FROM {table} WHERE tmdb_id = ?", (snapshot.tmdb_id,))  # nosec B608
    return [("movie" if movie else "tv", row[0]) for row in rows]


class _Copy(NamedTuple):
    """A file the title let go of while its disk was not to be had."""

    kind: str
    file_id: int
    path: str
    there: bool


def _parted_copies(conn: sqlite3.Connection, snapshot: MediaDeleteSnapshot) -> list[_Copy]:
    found = []
    for kind, title_id in _engine_ids(conn, snapshot):
        files = "movie" if kind == "movie" else "episode"
        slots = (
            "p.slot_id = ?"
            if kind == "movie"
            else "p.slot_id IN (SELECT id FROM engine_episodes WHERE series_id = ?"
            " AND season_number IS ?)"
        )
        values = (title_id,) if kind == "movie" else (title_id, snapshot.season_number)
        for row in conn.execute(
            "SELECT DISTINCT p.file_id, f.path, d.state, d.away_since FROM engine_parted_files p"  # nosec B608
            " JOIN engine_file_places f ON f.kind = p.kind AND f.file_id = p.file_id"
            " JOIN engine_root_folders r ON r.id = f.root_folder_id"
            " LEFT JOIN engine_disks d ON d.id = r.disk_id"
            f" WHERE p.kind = ? AND {slots}",
            (files, *values),
        ):
            there = row["state"] != "gone" and row["away_since"] is None
            found.append(_Copy(files, row["file_id"], row["path"], there))
    return found


def _drop_copies(
    conn: sqlite3.Connection, copies: list[_Copy], roots: list[str], protected: Collection[str]
) -> None:
    """Delete the parted *copies* of a deleted title where their disk is there, and forget them
    where it is not: the title would else come back by itself once the disk does."""
    # Imported here: with the engine off none of its code is loaded, and there are no copies.
    from mediaman.domain.engine.library import store

    for copy in copies:
        if copy.there:
            try:
                failed = delete_tracked_files(
                    [{"path": copy.path}],
                    allowed_roots=roots,
                    protected_paths=protected,
                    note=partial(note_removal, conn),
                ).failed
            except (DeletionRefused, OSError) as exc:
                failed = [(copy.path, str(exc))]
            if failed:
                logger.warning("media.delete_copy_left path=%r %r", copy.path, failed)
                continue
        with write_transaction(conn):
            conn.execute(
                "DELETE FROM engine_parted_files WHERE kind = ? AND file_id = ?",
                (copy.kind, copy.file_id),
            )
            # The engine may have dropped the whole title, its file rows with it.
            with contextlib.suppress(ValueError):
                store.remove_file(conn, copy.kind, copy.file_id)


def drop_parted_copies(
    conn: sqlite3.Connection, media_id: str, snapshot: MediaDeleteSnapshot, roots: list[str]
) -> None:
    """Drop the parted copies of a title whose delete is about to be booked as confirmed."""
    copies = _parted_copies(conn, snapshot)
    others = fetch_others_paths(conn, [copy.path for copy in copies], [media_id])
    _drop_copies(conn, copies, roots, others)


def _look(paths: Iterable[str]) -> dict[str, os.stat_result]:
    """Each of *paths* that could be looked at."""
    found = {}
    for path in paths:
        with contextlib.suppress(OSError):
            found[path] = os.lstat(path)
    return found


def _frees_nothing(found: Mapping[str, os.stat_result], gone: Collection[str]) -> set[str]:
    """Those of the files *found* before they went whose removal gives no room back.

    A file's room comes back only when every one of its links is among those *gone*, and then
    once, however many of them there are.
    """
    links: dict[tuple[int, int] | str, list[str]] = {}
    for path, one in found.items():
        # Some disks give unrelated files one inode number, so one link is never grouped.
        key = (one.st_dev, one.st_ino) if one.st_nlink > 1 else path
        links.setdefault(key, []).append(path)
    nothing: set[str] = set()
    for names in links.values():
        if found[names[0]].st_nlink > len(names) or not set(names) <= set(gone):
            nothing.update(names)
        else:
            nothing.update(names[1:])
    return nothing


_preview_reads: DiskReads[dict[str, os.stat_result]] = DiskReads(16, keeps=False)


def _would_free(found: list[tuple[str, MediaDeleteSnapshot]]) -> tuple[int, bool]:
    """The bytes removing *found* would give back, and whether links leave that at nothing.

    A disk that does not answer in time is taken to hold no links.
    """
    size = sum(snap.file_size_bytes or 0 for _, snap in found)
    paths = list(dict.fromkeys(path for _, snap in found for path in _tracked_paths(snap)))
    files = _preview_reads.read("\0".join(paths), lambda _key: _look(paths)) or {}
    # A link or a folder is no file with other links.
    files = {path: one for path, one in files.items() if stat.S_ISREG(one.st_mode)}
    nothing = _frees_nothing(files, files)
    if not nothing:
        return size, False
    if len(nothing) == len(paths):
        return 0, True
    return max(size - sum(files[path].st_size for path in nothing), 0), False


def _run_delete(
    conn: sqlite3.Connection,
    engine: Engine,
    plan: RemovalPlan,
    media_id: str,
    snapshot: MediaDeleteSnapshot,
    *,
    intent_id: int,
    files: Mapping[str, IntentFile],
    before: Collection[str],
    roots: list[str],
    username: str | None,
) -> _Done:
    """Remove the *files* of one item, its intent's, and have the engine forget what went,
    with those an earlier try removed *before*.

    A file that came or changed since the plan stays. A file that also holds an episode of
    another season stays, and the season is deleted without it. What it returns is still to be
    booked.

    Raises:
        DeleteRefused: when any of it is left. The item's row and the engine then hold what is
            left, and the intent is closed; it stays open while the disk cannot say what went,
            or the engine did not forget the title.
    """
    what = _what(snapshot)
    removed: list[str] = []
    failed: dict[str, str] = {}
    broke: Exception | None = None
    folders, began = _disk_folders(conn, files), time.monotonic()
    noted: dict[str, int] = {}
    found: dict[str, os.stat_result] = {}
    try:
        with entered(folders) as got_on:
            # Read while the files are there: their links cannot be counted once they go.
            found = _look(files)

            def note(path: str, size: int) -> None:
                got_on()
                note_removal(conn, path, size)
                noted[path] = size

            result = delete_tracked_files(
                [{"path": path} for path in files],
                allowed_roots=roots,
                protected_paths=plan.protected,
                sweep_sidecars_of=before,
                note=note,
                stamps={path: file.stamp for path, file in files.items()},
                aside=[*folders, *roots],
            )
            removed, failed = result.removed, dict(result.failed)
            if time.monotonic() - began >= removing.ANSWERS_WITHIN:
                # Noted before the disk hung, but gone only now, and its space may still be late.
                for path in noted.keys() & set(result.removed):
                    note_removal(conn, path, noted[path])
    # rationale: whatever stopped it, what went must be told and recorded.
    except Exception as exc:
        broke = exc
        logger.warning("media.delete_engine_refused id=%s — %s", media_id, exc)
    gone = {
        path
        for path, file in files.items()
        if path in before
        or path in removed
        or (path not in failed and saw_it_go(path, file.stamp, files))
    }
    gone -= set(
        still_on_disk(
            {path: files[path].stamp for path in gone}, wait_seconds=_LOCAL_GONE_WAIT_SECONDS
        )
    )
    left = files.keys() - gone
    freed = sum(files[path].size_bytes for path in gone - _frees_nothing(found, gone))
    done = not left and not plan.missing[media_id]
    if done:
        _confirm_delete_intent(conn, intent_id)
        # Only once it is noted: with its folder gone too, nothing tells a file was removed.
        _remove_bare_folders(sorted(gone), snapshot, roots, folders)
    # The engine writes on this thread's connection, so nothing may be left open here.
    conn.commit()
    came: list[str] = []
    try:
        for target in plan.targets if gone or done else ():
            if target.media_id == media_id:
                forget_gone(engine, target, gone)
                came += came_meanwhile(engine, plan, target, gone)
    except EngineError as exc:
        logger.warning("media.delete_forget_failed id=%s — %s", media_id, exc)
        if done:
            # The intent stays open: the reconcile has the engine forget the title before it
            # books the delete, and closing it would leave a title wanted with dead files.
            raise DeleteRefused(
                f"The files were removed, but the download engine did not forget this {what}. "
                "Press Delete again.",
                status=502,
                error="upstream_delete_failed",
            ) from exc
    if came:
        with conn:
            log_audit(
                conn, media_id, "delete_incomplete", came_text(snapshot.title, came), actor=username
            )
    if not done:
        logger.warning("media.delete_unfinished id=%s left=%r failed=%r", media_id, left, failed)
        said, unknown = _what_is_left(files, gone, left, failed, plan.missing[media_id], roots)
        if broke is not None:
            said += f" ({broke})"
        if gone:
            still = {path: _size_of(path, files[path].size_bytes) for path in left - unknown}
            record_files_left(conn, media_id, gone, still)
        if unknown:
            # A kept one is closed by finish_delete, which finishes none.
            if _is_kept(conn, media_id, snapshot.show_rating_key):
                raise _unconfirmed(f"{said}. It is kept: press Delete again once the disk is back.")
            raise _unconfirmed(f"{said}. mediaman finishes it once the disk is back.")
        _fail_delete_intent(
            conn,
            intent_id,
            media_id,
            f"Not deleted: {snapshot.title} — {said}",
            said,
            actor=username,
            space_bytes=freed or None,
        )
        _remove_bare_folders(removed, snapshot, roots, folders)
        if broke is not None and not isinstance(broke, (DeletionRefused, OSError)):
            raise broke
        raise _unconfirmed(f"{said}. Press Delete again.")
    logger.info("Deleted '%s' through the download engine", snapshot.title)
    return _Done(_done_message(snapshot, plan), freed, came)


@dataclass(frozen=True)
class _Done:
    message: str
    freed: int
    #: The files that came while it was deleted, and stay.
    came: list[str]


def _is_kept(conn: sqlite3.Connection, media_id: str, show: str | None) -> bool:
    return bool(fetch_keep(conn, media_id) or (show and fetch_show_kept_status(conn, show)))


def _size_of(path: str, otherwise: int) -> int:
    try:
        return os.lstat(path).st_size
    except OSError:
        return otherwise


def _count(files: int) -> str:
    return "1 file" if files == 1 else f"{files} files"


def _what_is_left(
    files: Mapping[str, IntentFile],
    gone: set[str],
    left: set[str],
    failed: Mapping[str, str],
    missing: tuple[str, ...],
    roots: list[str],
) -> tuple[str, set[str]]:
    """What went and what stayed of a delete that did not finish, in words, and the files the
    disk cannot tell of."""
    stays = {path for path in left if os.path.lexists(path)}
    unknown = {path for path in left - stays if unavailable_folder(path, roots) is not None}
    total = len(files) + len(missing)
    went = f"{len(gone)} of {_count(total)} were deleted" if gone else "Nothing was deleted"
    parts = [went]
    if stays:
        first = min(stays)
        # An error of the disk repeats its number and the whole path.
        why = re.sub(r"^\[Errno \d+\] |: '.*$", "", failed.get(first, ""))
        are = "is" if len(stays) == 1 else "are"
        parts.append(
            f"{_count(len(stays))} {are} still on disk: {os.path.basename(first)}"
            + (f" ({why})" if why else "")
        )
    if unknown:
        parts.append(f"the disk of {_count(len(unknown))} is not there now")
    if moved := len(left - stays - unknown) + len(missing):
        where = "is not where" if moved == 1 else "are not where"
        parts.append(f"{_count(moved)} {where} the last library scan looked")
    return "; ".join(parts), unknown


def _that_came(came: list[str]) -> str:
    if not came:
        return ""
    stay = "stays" if len(came) == 1 else "stay"
    return f". {_count(len(came))} that came meanwhile {stay}: {os.path.basename(came[0])}"


def _done_message(snapshot: MediaDeleteSnapshot, plan: RemovalPlan) -> str:
    title, season = snapshot.title, snapshot.season_number
    if snapshot.media_type == "movie":
        return f"Deleted '{title}'; its files were removed"
    done = f"Season {season} of {title} deleted"
    tracked = {str(Path(path)) for path in _tracked_paths(snapshot)}
    if shared := len(tracked & plan.shared):
        also = (
            "One file stays: it also holds"
            if shared == 1
            else f"{shared} files stay: they also hold"
        )
        return f"{done}. {also} episodes of another season"
    return f"{done}; its files were removed"


def _title_of(conn: sqlite3.Connection, media_id: str) -> str:
    row = conn.execute("SELECT title FROM media_items WHERE id = ?", (media_id,)).fetchone()
    return str(row["title"]) if row else ""


# A TV or browser that played as mediaman stopped may go on with it for this long.
_MAY_GO_ON = timedelta(minutes=30)


def _why_wait(
    conn: sqlite3.Connection, secret_key: str, media_id: str, snapshot: MediaDeleteSnapshot
) -> str | None:
    """Why a delete that was cut short waits for whoever watches the title; None when nobody does."""
    plays, readable = _playing_ids(conn, secret_key, [(media_id, snapshot)])
    lately = conn.execute(
        "SELECT 1 FROM watch_progress WHERE media_item_id = ? AND updated_at > ?",
        (media_id, (now_utc() - _MAY_GO_ON).isoformat()),
    ).fetchone()
    if plays or lately:
        return "it is being watched, or was just now; the rest goes once nobody watches it"
    if not readable:
        return "mediaman cannot tell whether it is playing on Plex; the rest goes once it can"
    return None


def finish_delete(conn: sqlite3.Connection, intent: sqlite3.Row, secret_key: str) -> bool:
    """Finish a delete that was cut short: only the files it recorded go, and only while each is
    still the same file and no other title's, and nobody watches the title. True once its intent
    is closed; one that cannot finish yet stays open, and History says why.
    """
    media_id, intent_id = intent["media_item_id"], intent["id"]
    files = intent_files(intent) or {}
    with deleting([media_id]) as mine:
        if not mine:
            return False
        gone = open_intent_files(conn, media_id)
        try:
            found = [(media_id, snapshot_media_for_delete(conn, media_id))]
        except DeletionRunning:
            return False
        except Kept:
            record_files_left(conn, media_id, gone, {})
            said = (
                f"{len(gone)} of {_count(len(files))} were deleted before it was cut short, and "
                "it is kept now"
            )
            detail = f"Not deleted: {_title_of(conn, media_id)} — {said}"
            _fail_delete_intent(conn, intent_id, media_id, detail, said)
            return True
        engine = current.engine()
        roots = configured_delete_roots()
        try:
            plan = _work_out(conn, engine, found, roots, recorded=files)
            # One not on the disk may have been moved: that it is another's says nothing then.
            others = [path for path in files if path in plan.stays and os.path.lexists(path)]
            files = {path: file for path, file in files.items() if path not in others}
            known = tuple(
                f for f in plan.files if f.path in files and same_file(f.stamp, files[f.path].stamp)
            )
            since = [f.path for f in plan.files if f.path not in files]
            plan = replace(plan, files=known)
            if files.keys() - gone and (why := _why_wait(conn, secret_key, *found[0])):
                raise _unconfirmed(why)
            freed = 0
            copies = _parted_copies(conn, found[0][1])
            if files:
                freed = _run_delete(
                    conn,
                    engine,
                    plan,
                    media_id,
                    found[0][1],
                    intent_id=intent_id,
                    files=files,
                    before=gone,
                    roots=roots,
                    username=None,
                ).freed
        except DeleteRefused as refused:
            still_open = conn.execute(
                "SELECT 1 FROM delete_intents WHERE id = ? AND completed_at IS NULL", (intent_id,)
            ).fetchone()
            detail = f"Not deleted yet: {found[0][1].title} — {refused.message}"
            if still_open and not is_latest_audit(conn, media_id, "delete_incomplete", detail):
                with conn:
                    log_audit(conn, media_id, "delete_incomplete", detail)
            return not still_open
        if others:
            stay = "stays" if len(others) == 1 else "stay"
            detail = (
                f"Not deleted: {found[0][1].title} — {_count(len(others))} of it became another "
                f"title’s since, and {stay} ({os.path.basename(min(others))})"
            )
            with conn:
                log_audit(conn, media_id, "delete_incomplete", detail)
        if since or not files:
            record_files_left(conn, media_id, [*files, *others], {})
            total = _count(len(files) + len(others))
            said = f"{len(files)} of {total} were deleted" if files else "nothing was deleted"
            if since:
                said += f"; {_count(len(since))} came since: {os.path.basename(since[0])}"
            detail = f"Not deleted: {found[0][1].title} — {said}"
            _fail_delete_intent(conn, intent_id, media_id, detail, said, space_bytes=freed or None)
            return True
        # Before the booking: a delete cut short between the two is still to be finished.
        _drop_copies(conn, copies, roots, plan.protected)
        _finalise_delete(
            found[0][1],
            conn=conn,
            media_id=media_id,
            intent_id=intent_id,
            username=None,
            freed=freed,
        )
        whole = intent["target_id"].endswith(_WHOLE_SHOW)
        if whole and not _asked_since(conn, found[0][1], intent["started_at"]):
            # Who pressed is not on record, so nobody's ask is left out.
            _stop_following(conn, engine, plan, found, None, True)
        return True


def _disk_folders(conn: sqlite3.Connection, paths: Collection[str]) -> set[str]:
    """The library folders of the disks that hold *paths*."""
    disks = library_disks(conn)
    held = [disk_of_path(path, disks) for path in {os.path.dirname(path) for path in paths}]
    return {folder for disk in held if disk is not None for folder in disk.folders}


def _asked_since(conn: sqlite3.Connection, show: MediaDeleteSnapshot, since: str) -> bool:
    """Whether anything of the show has been asked for, or wanted on its page, after *since*."""
    ids = {"tmdb": show.tmdb_id, "tvdb": show.tvdb_id, "title": show.title, "since": since}
    row = conn.execute(
        "SELECT 1 FROM user_download_requests WHERE media_type = 'tv' AND tmdb_id = :tmdb"
        " AND requested_at > :since"
        " UNION ALL SELECT 1 FROM download_notifications WHERE media_type = 'tv'"
        " AND (tmdb_id = :tmdb OR tvdb_id = :tvdb) AND created_at > :since"
        # One more ask of somebody whose request was open already has only its history line.
        " UNION ALL SELECT 1 FROM audit_log WHERE action IN ('downloaded', 're_downloaded')"
        " AND (media_item_id IN (:title, 'tvdb:' || :tvdb)"
        " OR media_item_id LIKE 'tvdb:' || :tvdb || ':s%') AND created_at > :since"
        # Switching a season on or off starts its count of failed searches again.
        " UNION ALL SELECT 1 FROM engine_series s JOIN engine_seasons n ON n.series_id = s.id"
        " JOIN engine_wanted_attempts a ON a.kind = 'tv' AND a.title_id = s.id"
        " AND a.season_number = n.season_number WHERE (s.tmdb_id = :tmdb OR s.tvdb_id = :tvdb)"
        " AND n.monitored = 1 AND a.reset_at > :since LIMIT 1",
        ids,
    ).fetchone()
    return row is not None


def _drop_unbegun(
    conn: sqlite3.Connection,
    plan: RemovalPlan,
    begun: Mapping[str, tuple[int, Mapping[str, IntentFile]]],
) -> None:
    """Close the intents of items a delete that failed never came to, so that nothing removes
    them later. One an earlier delete was cut short on stays open, to be finished."""
    with conn:
        conn.executemany(
            "UPDATE delete_intents SET completed_at = ?, last_error = 'not begun' WHERE id = ?",
            [
                (now_utc().isoformat(), intent_id)
                for each, (intent_id, files) in begun.items()
                if files.keys() <= {f.path for f in plan.of(each)}
            ],
        )


def _remove_bare_folders(
    removed: list[str],
    snapshot: MediaDeleteSnapshot,
    roots: list[str],
    folders: Collection[str],
) -> None:
    """Remove the folders *removed* left bare, and the show's own once nothing at all is in it but
    those; never one of *folders*, the library's on their disk."""
    season = None if snapshot.media_type == "movie" else snapshot.season_number
    libraries = {os.path.realpath(folder) for folder in folders}
    removed = [p for p in removed if os.path.realpath(os.path.dirname(p)) not in libraries]
    own = {os.path.dirname(path) for path in removed}

    def limit(path: str) -> str:
        folder, highest = os.path.dirname(path), folder_limit(path, season)
        if highest == folder or os.path.realpath(highest) in libraries:
            return folder
        inside = {os.path.join(highest, name) for name in os.listdir(highest)}
        return highest if inside <= own else folder

    try:
        with entered(folders):
            remove_empty_folders(
                removed, allowed_roots=roots, boundaries={path: limit(path) for path in removed}
            )
    # rationale: the files are gone; a folder left behind must not undo the delete.
    except Exception:
        logger.warning("media.delete_folders_failed", exc_info=True)


def _finalise_delete(
    snapshot: MediaDeleteSnapshot,
    *,
    conn: sqlite3.Connection,
    media_id: str,
    intent_id: int,
    username: str | None,
    freed: int,
    via: str = "web",
) -> None:
    """Cleanup transaction: audit, deleted-media identity, scheduled_actions prune, row drop
    and the delete intent's completion, wrapped in BEGIN IMMEDIATE so a SQLite failure rolls
    everything back (no half-deleted row). *freed* are the bytes that went.

    Raises:
        DeleteRefused: when the row is gone, as when another delete booked it; not booked again.
    """
    title = snapshot.title
    rk = snapshot.plex_rating_key or ""
    detail = f"Deleted '{title}' by {username or 'mediaman, once it was cut short'}"
    if via != "web":
        detail += f" via {via}"
    if rk:
        detail += f" [rk:{rk}]"
    try:
        finalise_delete_in_tx(
            conn,
            replace(snapshot, file_size_bytes=freed),
            media_id=media_id,
            intent_id=intent_id,
            audit_detail=detail,
            actor=username,
        )
    except NotFound as exc:
        raise _not_there(conn, media_id) from exc
    logger.info("Deleted %s (%s) by %s", media_id, title, _sanitise_log_field(username or "-"))


class Shown(NamedTuple):
    """What a person was shown of an item: its season number, None for a film, and its size."""

    season: int | None
    size_bytes: int


@dataclass(frozen=True)
class DeletePlan:
    """What a preview showed, to hand back to `delete_confirm`."""

    ids: tuple[str, ...]
    #: The preview's digest; None when there was no preview, as on the web.
    digest: str | None
    #: By id, what the web page showed of each item; None when it did not say.
    shown: Mapping[str, Shown] | None = None
    #: The seasons are the whole show, so that nothing more of it is wanted once they are gone,
    #: unless another season is on its way or asked for: that one stays.
    whole_show: bool = False
    #: The person was told that no new episode is fetched once these are gone.
    ends_following: bool = False

    def is_still(self, found: list[tuple[str, MediaDeleteSnapshot]]) -> bool:
        """Whether every item *found* is as the person was shown it, where that is known."""
        if self.digest is not None and _digest(found) != self.digest:
            return False
        return self.shown is None or self.shown == {
            each: Shown(snap.season_number, snap.file_size_bytes or 0) for each, snap in found
        }


@dataclass(frozen=True)
class DeletePreview:
    ids: tuple[str, ...]
    #: One entry per title: its name, year, kind and the seasons of it to delete.
    titles: list[dict[str, object]]
    bytes_freed: int
    #: Nothing comes back, as every file is also linked from outside what goes.
    hardlinked: bool
    playing_now: bool
    plex_unreadable: bool
    #: Each id that plays now, with its title.
    playing: dict[str, str]
    kept: bool
    deletion_running: bool
    #: More titles this user may delete today without entering the password again.
    allowance_left: int
    digest: str

    @property
    def plan(self) -> DeletePlan:
        return DeletePlan(ids=self.ids, digest=self.digest)


@dataclass(frozen=True)
class DeleteResult:
    id: str
    ids: list[str]
    message: str


def _require_admin(role: str) -> None:
    if role != "admin":
        raise DeleteRefused("Only an admin can delete.", status=403, error="forbidden")


def _require_moved_in(conn: sqlite3.Connection) -> None:
    if library_still_in_arr():
        raise DeleteRefused(MOVE_IN_FIRST, error="library_not_moved_in")


def _ids(item_refs: list[str], seasons: list[str]) -> list[str]:
    return list(dict.fromkeys([*item_refs, *seasons]))


def _snapshots(
    conn: sqlite3.Connection, ids: list[str], batch: bool, even_if_kept: Mapping[str, KeepsAsRead]
) -> list[tuple[str, MediaDeleteSnapshot]]:
    """The rows to delete by id, first id first.

    Raises:
        DeleteRefused: when an id is unknown (answered as forbidden, so nobody learns which
            ids exist), already deleted, kept other than *even_if_kept* says, being deleted, or,
            unless *batch*, the ids are not seasons of one show.
    """
    found: list[tuple[str, MediaDeleteSnapshot]] = []
    for each in ids:
        try:
            read = even_if_kept.get(each)
            found.append((each, snapshot_media_for_delete(conn, each, read=read)))
        except NotFound:
            if deleted_before(conn, each):
                raise _not_there(conn, each) from None
            raise DeleteRefused(None, status=403, error="forbidden") from None
        except Kept:
            raise _kept() from None
        except DeletionRunning:
            raise DeleteRefused(_DELETION_RUNNING_MESSAGE) from None
    if not batch:
        _check_one_show(found)
    return found


def _check_one_show(found: list[tuple[str, MediaDeleteSnapshot]]) -> None:
    first = found[0][1]
    if len(found) > 1 and (
        first.media_type == "movie"
        or not first.show_rating_key
        or any(
            other.media_type == "movie" or other.show_rating_key != first.show_rating_key
            for _, other in found[1:]
        )
    ):
        raise DeleteRefused(
            "Only seasons of the same show can be deleted together; nothing was deleted"
        )


def _playing_ids(
    conn: sqlite3.Connection, secret_key: str, found: list[tuple[str, MediaDeleteSnapshot]]
) -> tuple[dict[str, str], bool]:
    """The ids of *found* that play now, on mediaman or on Plex, each with its title, and
    whether Plex could say what plays. Nothing plays on a Plex that is not set up."""
    configured = plex_is_configured(conn)
    playing = playing_now(conn, lambda: plex_sessions(conn, secret_key) if configured else [])
    plays = {
        each: snap.title
        for each, snap in found
        if each in playing.media_ids
        or (snap.show_rating_key and snap.show_rating_key in playing.show_keys)
    }
    return plays, playing.readable


def _playing(
    conn: sqlite3.Connection, secret_key: str, found: list[tuple[str, MediaDeleteSnapshot]]
) -> tuple[str, bool] | None:
    """Why *found* waits for a second yes, and whether that is only that Plex could not say
    what plays: the first of it plays now, on mediaman or on Plex; None when nothing of it
    plays."""
    plays, readable = _playing_ids(conn, secret_key, found)
    if plays:
        return f"{next(iter(plays.values()))} is playing now. Delete it anyway?", False
    if not readable:
        return (
            f"mediaman couldn’t check whether {found[0][1].title} is playing on Plex. "
            "Delete it anyway?",
            True,
        )
    return None


def _digest(found: list[tuple[str, MediaDeleteSnapshot]]) -> str:
    """A fingerprint of the ids and file sizes of *found*, so a plan notices the state moved."""
    parts = [f"{each}:{snap.file_size_bytes or 0}:ok" for each, snap in found]
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()


def _digest_of_flagged(ids: list[str], statuses: dict[str, str]) -> str:
    parts = [f"{each}:0:{statuses[each]}" for each in ids]
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()


def _title_rows(conn: sqlite3.Connection, ids: list[str]) -> dict[str, sqlite3.Row]:
    marks = ",".join("?" * len(ids))
    return {
        row["id"]: row
        for row in conn.execute(
            "SELECT id, title, show_title, year, media_type, show_rating_key, season_number "
            f"FROM media_items WHERE id IN ({marks})",
            ids,
        )
    }


def _title_key(each: str, row: sqlite3.Row | None) -> object:
    """What names the title *each* belongs to: a movie is its own, the seasons of a show share one."""
    if row is not None and row["media_type"] != "movie" and row["show_rating_key"]:
        return ("show", row["show_rating_key"])
    return each


def _title_groups(conn: sqlite3.Connection, ids: list[str]) -> list[list[str]]:
    """*ids* grouped by title, in order."""
    rows = _title_rows(conn, ids)
    groups: dict[object, list[str]] = {}
    for each in ids:
        groups.setdefault(_title_key(each, rows.get(each)), []).append(each)
    return list(groups.values())


def _titles(conn: sqlite3.Connection, ids: list[str]) -> list[dict[str, object]]:
    """The titles *ids* make up, in order: a movie is one, and the seasons of a show are one."""
    rows = _title_rows(conn, ids)
    titles: dict[object, dict[str, object]] = {}
    for each in ids:
        row = rows.get(each)
        if row is None:
            titles[each] = {"name": "", "year": None, "kind": "movie", "seasons": []}
            continue
        is_season = row["media_type"] != "movie"
        title = titles.setdefault(
            _title_key(each, row),
            {
                "name": (row["show_title"] if is_season and row["show_title"] else row["title"]),
                "year": row["year"],
                "kind": "tv" if is_season else "movie",
                "seasons": [],
            },
        )
        seasons = title["seasons"]
        if is_season and row["season_number"] is not None and isinstance(seasons, list):
            seasons.append(row["season_number"])
    for title in titles.values():
        if isinstance(title["seasons"], list):
            title["seasons"].sort()
    return list(titles.values())


def _over_allowance(left: int, needed: int) -> DeleteRefused:
    titles = f"{needed} title" if needed == 1 else f"{needed} titles"
    deletes = f"{left} delete" if left == 1 else f"{left} deletes"
    return DeleteRefused(
        "Confirm it’s you to go on deleting.",
        status=403,
        error="reauth_required",
        extra={
            "reauth_required": True,
            "allowance_left": left,
            "titles_needed": needed,
            "detail": f"{titles} would use {needed} of the {deletes} left today.",
        },
    )


def _allowance_key(username: str, session_key: str | None) -> str:
    return hash_token(session_key) if session_key else username


def spend_allowance(
    conn: sqlite3.Connection, user: str, ids: list[str], *, session_key: str | None
) -> list[float]:
    """Count the deletes of *ids*, a show once however many of its seasons go, against those that
    may be made today without the password entered lately, all of them or none; what each was
    counted at, to be given back.

    Raises:
        DeleteRefused: where that is more than are left.
    """
    limiter = _DELETES_WITHOUT_PASSWORD
    key = _allowance_key(user, session_key)
    titles = len(_title_groups(conn, ids))
    reserved: list[float] = []
    while len(reserved) < titles and (at := limiter.reserve(key)) is not None:
        reserved.append(at)
    if len(reserved) < titles:
        left = len(reserved) + limiter.remaining(key)
        for at in reserved:
            limiter.release(key, at)
        logger.info("media.delete_needs_password user=%s", _sanitise_log_field(user))
        raise _over_allowance(left, titles)
    return reserved


def delete_preview(
    conn: sqlite3.Connection,
    item_refs: list[str],
    seasons: list[str],
    *,
    user: str,
    role: str,
    reauthed: bool,
    secret_key: str,
    session_key: str | None = None,
    batch: bool = False,
) -> DeletePreview:
    """What deleting *item_refs* (and the other *seasons* of the same show) would do.

    Deletes nothing and uses none of the day's allowance, and refuses a batch with more titles
    than the allowance left unless *reauthed*.

    Raises:
        DeleteRefused: for a non-admin, an unknown id, or more titles than the day's allowance without a recent
            password.
    """
    _require_admin(role)
    _require_moved_in(conn)
    ids = _ids(item_refs, seasons)
    if not ids:
        raise DeleteRefused("Nothing to delete.")
    if len(ids) > MAX_SEASONS + 1:
        raise DeleteRefused("Too many seasons in one delete; nothing was deleted")
    found: list[tuple[str, MediaDeleteSnapshot]] = []
    statuses: dict[str, str] = {}
    for each in ids:
        try:
            found.append((each, snapshot_media_for_delete(conn, each)))
            statuses[each] = "ok"
        except NotFound:
            if deleted_before(conn, each):
                raise _not_there(conn, each) from None
            raise DeleteRefused(None, status=403, error="forbidden") from None
        except Kept:
            statuses[each] = "kept"
        except DeletionRunning:
            statuses[each] = "running"
    if not batch and len(found) == len(ids):
        _check_one_show(found)
    kept = "kept" in statuses.values()
    running = "running" in statuses.values()
    playing: dict[str, str] = {}
    readable = True
    if found and not kept and not running:
        playing, readable = _playing_ids(conn, secret_key, found)
    titles = _titles(conn, ids)
    allowance = _DELETES_WITHOUT_PASSWORD.remaining(_allowance_key(user, session_key))
    if not (reauthed or kept or running) and len(titles) > allowance:
        raise _over_allowance(allowance, len(titles))
    digest = _digest(found) if len(found) == len(ids) else _digest_of_flagged(ids, statuses)
    freed, hardlinked = _would_free(found)
    return DeletePreview(
        ids=tuple(ids),
        titles=titles,
        bytes_freed=freed,
        hardlinked=hardlinked,
        playing_now=bool(playing),
        plex_unreadable=not playing and not readable,
        playing=playing,
        kept=kept,
        deletion_running=running,
        allowance_left=allowance,
        digest=digest,
    )


def delete_confirm(
    conn: sqlite3.Connection,
    plan: DeletePlan,
    *,
    user: str,
    role: str,
    via: str,
    reauthed: bool,
    even_if_playing: bool,
    secret_key: str,
    session_key: str | None = None,
    batch: bool = False,
    before: Callable[[], None] | None = None,
    even_if_kept: Mapping[str, KeepsAsRead] | None = None,
) -> DeleteResult:
    """Delete the items of *plan*, the first with the seasons of its show named after it.

    The request counts once against the rate limit however many titles it deletes, and each
    title counts against the deletes made without a recent password (all of them, or none,
    and none when nothing is deleted); a recent password, *reauthed*, lets it past that count. A title playing
    now, or any while Plex cannot say what plays, is deleted only with *even_if_playing*.
    *even_if_kept* are, by id, the keeps a person was told of and still wants deleted over: such
    a keep ends with its title, and a title kept otherwise is refused. Only the web page of an
    admin may send it.
    *batch* lets the plan hold several titles; otherwise it is one title, or seasons of one show.
    *via* names the door the delete came through, for the log. *before* runs once every check
    has passed, and just before the first title is sent, so that whatever it spends is spent
    only on a delete that is tried.

    Raises:
        DeleteRefused: for a non-admin, a missing password, a limit, a check that failed or a
            delete the other side did not confirm; its *deleted* lists the ids already done.
    """
    _require_admin(role)
    _require_moved_in(conn)
    limiter = _DELETES_WITHOUT_PASSWORD
    key = _allowance_key(user, session_key)
    if not plan.ids:
        raise DeleteRefused("Nothing to delete.")
    groups = _title_groups(conn, list(plan.ids))
    reserved: list[float] = []
    if not reauthed:
        reserved = spend_allowance(conn, user, list(plan.ids), session_key=session_key)
    sent: list[str] = []
    try:
        return _delete_all(
            conn,
            plan,
            user,
            via,
            even_if_playing,
            even_if_kept or {},
            secret_key,
            batch,
            sent,
            len(groups),
            before,
        )
    finally:
        # The list of downloads is told of what went at once, not at its next build.
        if sent:
            forget_built()
            aside.free(conn)
        # Titles the delete never reached give their slot back; one that was sent keeps it.
        untouched = sum(1 for group in groups if not any(each in sent for each in group))
        for at in reserved[len(reserved) - untouched :]:
            limiter.release(key, at)


def _more_to_come(engine: Engine, key: TitleKey, gone: Collection[int | None] = ()) -> bool:
    """Whether the engine wants, fetches or holds anything of the show, besides the seasons *gone*."""
    state = engine.states([key]).get(key)
    return state is not None and (
        state.progress is not None
        or any(s.wanted or s.with_file for s in state.seasons if s.number not in gone)
    )


def fetches_more(season: SeasonState) -> bool:
    """Whether anything of the season is still to be fetched, which deleting it ends: one with
    no episode listed yet has them all to come."""
    to_come = not season.episodes or season.episodes > season.with_file + season.stopped
    return season.wanted and (to_come or season.sought > 0)


def still_to_come(
    conn: sqlite3.Connection,
    engine: Engine,
    key: TitleKey,
    gone: set[int | None],
    username: str | None,
) -> list[int]:
    """The seasons of the show, besides those *gone*, that are on their way, looked for, there
    already for the engine alone, or asked for by somebody."""
    state = engine.states([key]).get(key)
    seasons = state.seasons if state is not None else ()
    coming = {e.season for q in engine.queue() if q.key == key for e in q.episodes}
    coming |= {s.number for s in seasons if s.with_file or s.missing}
    # One that was switched off since comes no more, whoever asked for it.
    wanted = frozenset(s.number for s in seasons if s.wanted)
    coming |= wanted & requested.seasons_asked_for(conn, key.tmdb_id, wanted, besides=username)
    return sorted(n for n in coming if n not in gone)


def here_already(engine: Engine, key: TitleKey, stays: Collection[int]) -> list[int]:
    """Those of the seasons *stays* that are in rather than on their way: what of them is out has
    its files, and nothing is fetched of them but a better copy."""
    state = engine.states([key]).get(key)
    coming = {
        e.season
        for q in engine.queue()
        if q.key == key and not q.replaces_existing
        for e in q.episodes
    }
    return sorted(
        s.number
        for s in (state.seasons if state is not None else ())
        if s.number in stays and s.with_file and not s.missing and s.number not in coming
    )


def _that_stay(seasons: list[int], here: Collection[int] = ()) -> str:
    said = ""
    for those, one, more in (
        ([n for n in seasons if n not in here], "still on its way", "still on their way"),
        ([n for n in seasons if n in here], "here already", "here already"),
    ):
        if len(those) == 1:
            name = f"Season {those[0]}" if those[0] else "Specials"
            said += f". {name} is {one} and stays"
        elif those:
            names = [str(n) for n in those if n]
            name = (
                f"Seasons {', '.join(names[:-1])} and {names[-1]}"
                if names[1:]
                else f"Season {names[0]}"
            )
            if 0 in those:
                name += " and the specials"
            said += f". {name} are {more} and stay"
    return said


def _numbered_seasons(conn: sqlite3.Connection, show: str | None) -> set[str]:
    """The ids of the library's seasons of *show*; a row with no season number is none of them,
    as it can be neither named nor deleted."""
    rows = conn.execute(
        "SELECT id FROM media_items WHERE show_rating_key = ? AND season_number IS NOT NULL",
        (show,),
    )
    return {row["id"] for row in rows}


def _show_keys(
    engine: Engine, plan: RemovalPlan, seasons: list[tuple[str, MediaDeleteSnapshot]]
) -> set[TitleKey]:
    """The engine's titles of the show *seasons* are of: those whose files go; where it holds the
    show in a folder with none of them, the one the show's page tells of. Only for whether it is
    followed: nothing more is removed for it."""
    ids = {each for each, _ in seasons}
    if keys := {target.key for target in plan.targets if target.media_id in ids}:
        return keys
    for _, snap in seasons:
        title = engine.title_for(
            "tv", tmdb_id=snap.tmdb_id, tvdb_id=snap.tvdb_id, path=snap.file_path
        )
        if title is None:
            continue
        # By its folder alone another show may be found, whose ids say so.
        pairs = ((snap.tmdb_id, title.key.tmdb_id), (snap.tvdb_id, title.tvdb_id))
        known = [mine == its for mine, its in pairs if mine is not None and its is not None]
        if not known or any(known):
            return {title.key}
    return set()


def _stop_following(
    conn: sqlite3.Connection,
    engine: Engine,
    plan: RemovalPlan,
    found: list[tuple[str, MediaDeleteSnapshot]],
    username: str | None,
    whole_show: bool,
) -> tuple[list[int], list[int]]:
    """Have the engine want nothing more of a show the library has no season left of: a season
    that comes later is not fetched then. Without *whole_show* only where several seasons went
    and the engine wants, fetches or holds no other. A show with a season still to come that the
    delete did not name is followed on, *whole_show* or not; returns those of a *whole_show*, and
    which of them are here already."""
    staying: list[int] = []
    here: list[int] = []
    shows: dict[str, list[tuple[str, MediaDeleteSnapshot]]] = {}
    for each, snap in found:
        if snap.media_type != "movie" and snap.show_rating_key:
            shows.setdefault(snap.show_rating_key, []).append((each, snap))
    for show, seasons in shows.items():
        if _numbered_seasons(conn, show) or (len(seasons) < 2 and not whole_show):
            continue
        try:
            for key in _show_keys(engine, plan, seasons):
                if whole_show:
                    gone = {snap.season_number for _, snap in seasons}
                    staying += (coming := still_to_come(conn, engine, key, gone, username))
                    here += here_already(engine, key, coming)
                    drop = not coming
                else:
                    drop = not _more_to_come(engine, key)
                if drop:
                    engine.forget_files(key, None, ())
        except EngineError as exc:
            # The seasons are deleted and booked; only what comes later is still wanted.
            logger.warning("media.delete_still_followed show=%s — %s", show, exc)
    return staying, here


def season_to_come(conn: sqlite3.Connection, show: str, username: str) -> bool:
    """Whether a delete of every season the library holds of *show* leaves one still to come."""
    rows = conn.execute(
        "SELECT season_number, tmdb_id, tvdb_id, file_path FROM media_items"
        " WHERE show_rating_key = ?",
        (show,),
    ).fetchall()
    gone = {r["season_number"] for r in rows}
    try:
        engine = current.engine()
        for r in rows:
            title = engine.title_for(
                "tv", tmdb_id=r["tmdb_id"], tvdb_id=r["tvdb_id"], path=r["file_path"]
            )
            if title is not None:
                return bool(still_to_come(conn, engine, title.key, gone, username))
    except EngineError as exc:
        logger.info("media.delete_to_come_unknown show=%s — %s", show, exc)
    return False


def end_show_keep_unless_to_come(
    conn: sqlite3.Connection,
    engine: Engine,
    show: str,
    keys: Collection[TitleKey],
    gone: Collection[int | None],
    username: str | None,
) -> None:
    """End the keep of a show the library has no season left of. One the engine still wants,
    fetches or holds something of, besides the seasons *gone*, keeps it, so that what comes
    later is kept too."""
    try:
        if any(_more_to_come(engine, key, gone) for key in keys):
            return
    except EngineError as exc:
        logger.warning("media.delete_show_keep_left show=%s — %s", show, exc)
        return
    with write_transaction(conn):
        end_show_keep(conn, show, username)


def _end_show_keeps(
    conn: sqlite3.Connection,
    engine: Engine,
    plan: RemovalPlan,
    found: list[tuple[str, MediaDeleteSnapshot]],
    username: str | None,
) -> None:
    for show in {snap.show_rating_key for _, snap in found if snap.media_type != "movie"}:
        if not show:
            continue
        seasons = [(each, snap) for each, snap in found if snap.show_rating_key == show]
        try:
            keys = _show_keys(engine, plan, seasons)
        except EngineError as exc:
            logger.warning("media.delete_show_keep_left show=%s — %s", show, exc)
            continue
        gone = {snap.season_number for _, snap in seasons}
        end_show_keep_unless_to_come(conn, engine, show, keys, gone, username)


def _still_followed(
    conn: sqlite3.Connection,
    engine: Engine,
    plan: RemovalPlan,
    found: list[tuple[str, MediaDeleteSnapshot]],
    username: str | None,
) -> bool:
    """Whether the show of *found* would be followed on with all of them deleted."""
    ids = {each for each, _ in found}
    gone = {snap.season_number for _, snap in found}
    if _numbered_seasons(conn, found[0][1].show_rating_key) - ids:
        return True
    try:
        keys = _show_keys(engine, plan, found)
        return any(still_to_come(conn, engine, key, gone, username) for key in keys)
    except EngineError as exc:
        raise DeleteRefused(
            "The download engine could not be asked about it; nothing was deleted",
            status=502,
            error="upstream_check_failed",
        ) from exc


def _changed() -> DeleteRefused:
    return DeleteRefused(
        "This changed since it was shown; look at it again before deleting. Nothing was deleted",
        error="plan_changed",
    )


def _batch_summary(done: list[MediaDeleteSnapshot]) -> str:
    """What a batch deleted, by name: the films, and the shows with their seasons."""
    films = [snap.title for snap in done if snap.media_type == "movie"]
    shows: dict[str, tuple[str, list[int]]] = {}
    for snap in done:
        if snap.media_type != "movie":
            name, seasons = shows.setdefault(snap.show_rating_key or snap.title, (snap.title, []))
            if snap.season_number is not None:
                seasons.append(snap.season_number)
    show_names = []
    for name, seasons in shows.values():
        word = "season" if len(seasons) == 1 else "seasons"
        which = f" ({word} {', '.join(str(n) for n in sorted(seasons))})" if seasons else ""
        show_names.append(f"{name}{which}")
    count = len(films) + len(shows)
    return f"Deleted {count} titles: {', '.join([*films, *show_names])}."


def _delete_all(
    conn: sqlite3.Connection,
    plan: DeletePlan,
    username: str,
    via: str,
    even_if_playing: bool,
    even_if_kept: Mapping[str, KeepsAsRead],
    secret_key: str,
    batch: bool,
    sent: list[str],
    titles: int,
    before: Callable[[], None] | None = None,
) -> DeleteResult:
    """Each item whose removal begins is added to *sent*, whatever comes of it.

    A request counts once against the rate limit, and a batch once for each of its *titles*.
    While the download engine cannot be asked, off or not running yet, nothing is deleted."""
    try:
        engine = current.engine()
    except EngineUnavailable as exc:
        raise DeleteRefused(str(exc), status=503, error="engine_starting") from exc
    taken: list[float] = []
    for _ in range(titles if batch else 1):
        if (at := _DELETE_LIMITER.reserve(username)) is None:
            for earlier in taken:
                _DELETE_LIMITER.release(username, earlier)
            logger.warning("media.delete_throttled user=%s", _sanitise_log_field(username))
            raise DeleteRefused(
                refusal(_DELETE_LIMITER, username), status=429, error="too_many_requests"
            )
        taken.append(at)

    found = _snapshots(conn, list(plan.ids), batch, even_if_kept)
    if not plan.is_still(found):
        raise _changed()
    if not even_if_playing and (why := _playing(conn, secret_key, found)) is not None:
        message, unreadable = why
        # "playing" stays for older clients; plex_unreadable says it is only unknown.
        extra: dict[str, object] = {"playing": True}
        if unreadable:
            extra["plex_unreadable"] = True
        raise DeleteRefused(message, error="playing", extra=extra)

    with deleting(plan.ids) as mine:
        if not mine:
            raise DeleteRefused("It is already being deleted.", error="already_deleting")
        roots = configured_delete_roots()
        removal = _work_out(conn, engine, found, roots)
        # Somebody may have asked for a season since the person was told the show ends.
        if plan.ends_following and _still_followed(conn, engine, removal, found, username):
            raise _changed()
        if before is not None:
            try:
                before()
            except Exception:
                # Nothing was sent, so the request's slots are not spent.
                for earlier in taken:
                    _DELETE_LIMITER.release(username, earlier)
                raise
        deleted: list[str] = []
        outcome = ""
        came: list[str] = []
        # All of them before the first goes, so that a restart finishes every one.
        begun: dict[str, tuple[int, dict[str, IntentFile]]] = {}
        try:
            for each, snapshot in found:
                begun[each] = _begin(conn, removal, each, snapshot, plan.whole_show, even_if_kept)
        except Exception as exc:
            _drop_unbegun(conn, removal, begun)
            if isinstance(exc, DeleteRefused):
                _about(exc, found, each)
            raise
        for each, snapshot in found:
            try:
                _recheck(conn, each, even_if_kept)
                intent_id, files = begun.pop(each)
                sent.append(each)
                # Read first: the engine may forget the title with its files.
                copies = _parted_copies(conn, snapshot)
                done = _run_delete(
                    conn,
                    engine,
                    removal,
                    each,
                    snapshot,
                    intent_id=intent_id,
                    files=files,
                    before=files.keys() - {f.path for f in removal.of(each)},
                    roots=roots,
                    username=username,
                )
                _drop_copies(conn, copies, roots, removal.protected)
                _finalise_delete(
                    snapshot,
                    conn=conn,
                    media_id=each,
                    intent_id=intent_id,
                    username=username,
                    freed=done.freed,
                    via=via,
                )
            except DeleteRefused as refused:
                logger.info(
                    "media.delete_refused id=%s reason=%s via=%s", each, refused.message, via
                )
                refused.deleted = list(deleted)
                _about(refused, found, each)
                _drop_unbegun(conn, removal, begun)
                raise
            except Exception:
                _drop_unbegun(conn, removal, begun)
                raise
            deleted.append(each)
            outcome, came = done.message, came + done.came
        staying, here = _stop_following(conn, engine, removal, found, username, plan.whole_show)
        _end_show_keeps(conn, engine, removal, found, username)
    if len(deleted) > 1:
        outcome = (
            _batch_summary([snap for _, snap in found])
            if batch and titles > 1
            else f"{len(deleted)} seasons of {found[0][1].title} deleted"
        )
    if came:
        outcome = outcome.rstrip(".") + _that_came(came)
    if staying:
        outcome = outcome.rstrip(".") + _that_stay(staying, here)
    return DeleteResult(id=plan.ids[0], ids=deleted, message=outcome)
