"""Import a finished download: plan it, place each file, record it, then remove what it replaced.

Every file's import is written down in engine_import_steps before anything on disk
changes, and moves one step at a time, each committed before the next begins:

    planned -> transferring -> verified -> recorded -> old_removed -> done

so an import a crash cut short picks up where it stopped. A file that has to be copied
to another disk is not copied here: its step waits at transferring and the import comes
back COPYING with the copies to make; once they are made, resume() is given their
outcomes and carries on from that step. The order keeps the owner's
media safe:

* every file's step is written in one transaction, before any of them runs, and the
  grab is imported only once each of them is recorded;
* the old file is never touched before the new one is in place and recorded, and it
  goes only through delete_tracked_files, within the configured delete folders, only
  once no episode or movie still has it as its current file, and only while its root
  folder is mounted; its subtitles first take the new file's name, but for those of a file
  that was another show's, which go with it. Where shows share a name, whether it may go is
  asked again at that moment;
* while someone watches the old file, the new one waits where the client put it: the grab stays
  importing, so that nothing else is fetched and a restart goes on from there, and is handed over
  again until they stop. So it does while an old file somebody began to watch since then is still
  to be deleted;
* an evicted title stops the import before a file is placed, and again when it would be
  recorded (the store refuses the record); a file placed by then is put back;
* a new file named as the file it replaces (letter case aside, on a share that ignores
  it) moves that file aside, in its own folder, only just before it takes the name (once
  its copy is made and checked, for a copy), so the title keeps its file until then; the
  old file is put back if the import stops, or deleted if the title was evicted meanwhile.

A new file that replaces several old ones carries the first on its step and lists the
others on steps of their own that only delete, written with it, which never get ahead
of the new file's step. A fault of ours holds the grab and tells the admin; a release with
nothing to import fails it, which blocklists it and grabs the next one (engine.failures). One
that fails and leaves a video nobody could place is then held, so that a person sees it.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import logging
import os
import posixpath
import sqlite3
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from typing import Any

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.clients.base import (
    DownloadClient,
    DownloadClientError,
    DownloadJob,
    JobStatus,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide.profiles import file_quality, quality_named
from mediaman.domain.engine.decide.reading import season_aside
from mediaman.domain.engine.decide.whose import (
    Place,
    Says,
    Show,
    film_name_of,
    fits,
    going_by,
    name_of,
    places_in,
    runs_as,
    same_words,
    whose_film,
)
from mediaman.domain.engine.failures import (
    CUT_SHORT,
    NO_VIDEO,
    NOT_A_VIDEO,
    NOTHING_TO_IMPORT,
    UNREAD_RUNTIME,
)
from mediaman.domain.engine.importing import cleanup, naming
from mediaman.domain.engine.importing.sample import (
    NotAVideo,
    RuntimeReader,
    SampleResult,
    is_cut_short,
    read_runtime,
)
from mediaman.domain.engine.importing.select import (
    AGREES,
    SMALL_BYTES,
    WHOLE,
    Chosen,
    Elsewhere,
    GrabMatch,
    JobTooLarge,
    Left,
    Reason,
    Selection,
    UnsafeJobPath,
    VideoFile,
    Videos,
    archive_bytes,
    find_grab,
    has_program,
    part_numbers,
    same_name,
    same_size,
    select_files,
    unplaceable_files,
    video_files,
)
from mediaman.domain.engine.importing.transfer import (
    Failed,
    Failure,
    Outcome,
    same_content,
    sync_placed,
    transfer,
)
from mediaman.domain.engine.importing.watching import Old, Playing, Watching
from mediaman.domain.engine.library import moves, namesakes, presence, store
from mediaman.domain.engine.release.parsed import ParsedRelease, parse_release
from mediaman.domain.engine.release.quality import UNKNOWN, Kind, Revision, rank
from mediaman.domain.eviction.removed import note_removal
from mediaman.domain.library.scanner._sync_library import mark_replaced
from mediaman.domain.library.scanner.removal import listed_for_another
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.platform.storage import (
    DeletionRefused,
    TrackedFilesResult,
    delete_tracked_files,
    unavailable_folder,
)
from mediaman.platform.storage.deletion import _SIDECAR_EXTENSIONS, _extension, _is_sidecar
from mediaman.shared.format import format_bytes
from mediaman.shared.time import now_iso

logger = logging.getLogger(__name__)

#: How far, as a share of it, the length of a new file of an episode may be from that of the file it
#: replaces, where another show has the show's name.
_NEAR = 0.15
#: The same for a film, whose length is known to the minute.
_NEAR_FILM = 0.05
#: The name an old file is moved aside to while a new file of the same name takes its place.
ASIDE_PREFIX = ".mediaman-old-"
#: The file that says a root folder is the library disk itself, so it counts as mounted
#: while it holds nothing else yet.
ROOT_MARKER = ".mediaman-root"
#: How long after an import's last step the sweep still looks at the folders it wrote to.
SWEEP_DAYS = 14

#: Why a grab is held whose download is still packed.
NOT_UNPACKED = "NZBGet did not unpack this download"
#: How the reason starts of a grab held because its download's folder could not be read.
CANNOT_READ = "the download cannot be read"
#: How the reason starts of a grab whose download is not where the client said.
NOT_AT = "the download is not at "
#: Why a grab is held while the disk of its download cannot be seen; shown to people as it is.
DISK_AWAY = "The disk with the download isn’t connected. It’s added by itself once the disk is back"
#: How the reason ends of one held as its library folder is new and mediaman cannot write there.
CANNOT_MARK = "cannot be marked as a library"
#: Why a grab is held that a person said is the title's, until it is put in its place.
USED = "It’s being put in its place"
#: Why a grab is held whose download the client could not move there; shown to people as it is.
FINISH_AWAY = (
    "The library’s disk isn’t connected. NZBGet finishes the download by itself once the disk is"
    " back"
)
#: How the reason starts of a failed download held so a person sees the video in its folder.
NOT_PLACED = "mediaman couldn’t place the video in this download"

#: Said of a download nobody will look through, after whose it is; shown to people as it is.
TOO_LARGE = "folder holds too many files, or folders too deep, to look through"


def is_not_placed(grab_state: str, last_error: str | None) -> bool:
    """Whether a grab is a finished download held only so a person sees the video it keeps:
    nothing of it is still to be downloaded or copied."""
    reason = str(last_error)
    return grab_state == "held" and (reason.startswith(NOT_PLACED) or failures.cannot_tell(reason))


def waits_for_disk(grab_state: str, last_error: str | None) -> bool:
    """Whether a grab is held only while a disk is away: it goes on by itself once it is back."""
    why = str(last_error)
    unmounted = why.startswith("the root folder ") and why.endswith(
        (" is not mounted", CANNOT_MARK)
    )
    return grab_state == "held" and (why in (DISK_AWAY, FINISH_AWAY) or unmounted)


def disk_is_away(grab_state: str, last_error: str | None) -> bool:
    """``waits_for_disk``, but for a disk that is there and mediaman cannot write to."""
    return waits_for_disk(grab_state, last_error) and not str(last_error).endswith(CANNOT_MARK)


#: ``is_not_placed`` of a row of ``engine_grabs`` named g.
KEPT_SQL = "(g.state = 'held' AND ({}))".format(
    " OR ".join(
        f"COALESCE(g.last_error, '') LIKE '{pattern}'"
        for pattern in (f"{NOT_PLACED}%", *failures.CANNOT_TELL)
    )
)


#: A row of ``engine_grabs`` named g that waits for a person to fix something. A download kept
#: only for its video (``KEPT_SQL``) does so only while something it was for is wanted and still
#: to be had: the film or episode, or for a better copy one imported since. A better copy a
#: person asked for is wanted whatever is followed, until they stop it (``state.end_asks``).
WAITS_FOR_A_FIX_SQL = (
    f"(g.state = 'held' AND g.our_fault = 1 AND (NOT {KEPT_SQL} OR EXISTS ("
    "SELECT 1 FROM engine_grab_items i"
    " LEFT JOIN engine_movies m ON m.id = i.movie_id"
    " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
    " LEFT JOIN engine_series s ON s.id = e.series_id"
    " LEFT JOIN engine_seasons n ON n.series_id = s.id AND n.season_number = e.season_number"
    " WHERE i.grab_id = g.id AND m.evicted_at IS NULL AND n.evicted_at IS NULL"
    " AND (m.monitored = 1 OR e.monitored = 1 AND s.monitored = 1 AND n.monitored = 1"
    "  OR g.origin = 'upgrade' AND g.asked = 1)"
    " AND CASE WHEN g.origin = 'upgrade' THEN"
    f"  json_extract(g.kept_file, '{state.ASK_OVER}') IS NULL AND NOT EXISTS ("
    "  SELECT 1 FROM engine_grab_items j JOIN engine_grabs later ON later.id = j.grab_id"
    "  WHERE (j.episode_id = i.episode_id OR j.movie_id = i.movie_id)"
    "  AND later.id > g.id AND later.state = 'imported')"
    " ELSE COALESCE(m.file_id, e.file_id) IS NULL"
    f"  OR e.file_id IN ({namesakes.NOT_THERE_SQL})"
    f"  OR m.file_id IN ({namesakes.FILMS_NOT_THERE_SQL}) END)))"
)


def _is_kept(conn: sqlite3.Connection, grab_id: int) -> bool:
    row = state.get_grab(conn, grab_id)
    return row is not None and is_not_placed(row["state"], row["last_error"])


def _doubts(flagged: Sequence[Left]) -> list[Left]:
    """Those of *flagged* that a person is asked about."""
    return [f for f in flagged if f.in_doubt or f.reason is Reason.WHOSE]


def not_placed_reason(video_bytes: int, detail: str = "") -> str:
    """*detail* says why, as "it runs 50 of 100 minutes"; no *video_bytes* are none known."""
    size = f" ({format_bytes(video_bytes)})" if video_bytes else ""
    return f"{NOT_PLACED}{size}" + (f": {detail}" if detail else "")


def why_kept(flagged: Sequence[Left]) -> tuple[int, str]:
    """The bytes of the files of *flagged* that keep a download's folder, and what is said of
    the largest of them there is something to say of, one that may be another title's before any."""
    kept = sorted(
        (f for f in flagged if f.reason not in GOES),
        key=lambda f: (f.reason is not Reason.WHOSE, -f.file.size),
    )
    return sum(f.file.size for f in kept), next((f.detail for f in kept if f.detail), "")


_GRAB_QUALITY = (
    "quality_source",
    "quality_resolution",
    "quality_modifier",
    "quality_name",
    "revision_version",
    "revision_real",
)
# Files nobody misses once their release has failed.
_WORTHLESS = frozenset({Reason.NOT_A_VIDEO, Reason.SAMPLE, Reason.EXTRA})
# The most a readable file beside a bad main file ten times its size may be, to be an extra.
_EXTRA_BYTES = 500 * 1024 * 1024
#: What may go with a download's folder: files that are no video, samples, extras, copies of
#: what the library has, and videos proved to be another show's.
GOES = _WORTHLESS | {Reason.DUPLICATE, Reason.OTHER_SHOW}
#: The key in engine_meta of the download folders kept for a video.
KEPT_FOLDERS = "kept_download_folders"
# Files that say nothing against the release while another's runtime is not known.
_UNREAD = _WORTHLESS | {
    Reason.UNKNOWN_RUNTIME,
    Reason.NOT_MAIN,
    Reason.DUPLICATE,
    Reason.PART,
    Reason.DISC,
}
_OPEN = ("planned", "transferring", "verified", "recorded", "old_removed")
_RECORDED = frozenset({"recorded", "old_removed", "done"})

Move = Callable[..., Outcome]
Delete = Callable[..., TrackedFilesResult]


class Result(StrEnum):
    IMPORTED = "imported"
    #: Mediaman did not add this job.
    NOT_OURS = "not_ours"
    #: The grab is not at a state an import starts from, or already finished.
    NOT_READY = "not_ready"
    #: A fault of ours (a disk, a mount, a permission, a missing root folder): the grab is held.
    HELD = "held"
    #: The release holds nothing to import: the grab failed.
    FAILED = "failed"
    #: The title was evicted or the grab cancelled: the import stopped.
    STOPPED = "stopped"
    #: Files wait at their transfer for copies to another disk (ImportResult.copies).
    COPYING = "copying"
    #: Someone watches a file to be replaced: to be handed over again until they stop.
    WATCHED = "watched"


class Folder(StrEnum):
    """What looking through a download's folder said of it."""

    #: Nobody has looked yet.
    UNSEEN = "unseen"
    #: It cannot be told now: the library is not mounted, or the folder cannot be read.
    UNJUDGED = "unjudged"
    #: It holds something no proof covers.
    KEPT = "kept"
    #: Every video in it is proved to be in the library, or worthless.
    MAY_GO = "may_go"


@dataclass(frozen=True)
class ImportResult:
    result: Result
    grab_id: int | None = None
    detail: str = ""
    #: Files left out that a person should look at.
    flagged: tuple[Left, ...] = ()
    #: An old file whose delete waits (its root folder was not mounted, or the delete failed).
    old_files_waiting: bool = False
    #: The copies a COPYING import waits for, as (step id, source, target, aside): aside is
    #: where the old file at the target goes just before the copy takes its name, or None.
    copies: tuple[tuple[int, str, str, str | None], ...] = ()

    folder: Folder = Folder.UNSEEN

    @property
    def folder_removable(self) -> bool:
        """Whether the job's folder and history entry may go."""
        return self.folder is Folder.MAY_GO


def _small_beside(bad: Sequence[int]) -> float:
    """The size under which a video beside main files that are no video, of the sizes *bad*, is
    only an extra of theirs."""
    return min(max(bad, default=0) / 10, _EXTRA_BYTES)


def _worthless(flagged: Sequence[Left]) -> bool:
    """Whether what a selection left says the release holds no video of its title."""
    small = _small_beside([f.file.size for f in flagged if f.reason is Reason.NOT_A_VIDEO])
    return all(
        f.reason in _WORTHLESS
        or (f.reason in (Reason.NOT_MAIN, Reason.PART) and f.file.size < small)
        for f in flagged
    )


class _Stop(Exception):
    """The title was evicted or the grab cancelled; the step is stopped."""


class _Copy(Exception):
    """The file is on another disk; its step waits at transferring for the copy."""


class _Watched(Exception):
    """Someone watches the file this one replaces; the step stays where it is."""


class _Hold(Exception):
    """A fault of ours; the step stays where it is, or fails when *fail* says so."""

    def __init__(self, detail: str, *, fail: bool = False) -> None:
        super().__init__(detail)
        self.fail = fail


@dataclass(frozen=True)
class _Title:
    kind: str  # "series" or "movie"
    row: sqlite3.Row
    root_id: int
    root: str


def shows_library(root: str) -> bool:
    """What the disk alone says of a library folder: it holds something that is neither
    mediaman's own nor hidden, or the marker mediaman writes into a root it has seen mounted
    (the download client can recreate the incoming folder on the boot disk under a mount point
    left empty). A bare mount point may keep the marker, so this never says it is there."""
    try:
        seen = presence.look(root)
    except OSError:
        return False
    return seen.holds or seen.marked


def there(conn: sqlite3.Connection, root: str, seen: presence.Look) -> bool:
    """Whether what a look at the library folder *root* found is the library: it shows one, and
    presence does not take it for what an absent disk left behind."""
    return (seen.holds or seen.marked) and not presence.is_away(conn, root, seen)


def _fault(conn: sqlite3.Connection, root: str, seen: presence.Look | None) -> str:
    """Why nothing goes into the library folder *root*, by what a look at it found (None: it
    could not be read); "" where all is well."""
    if seen is not None and there(conn, root, seen):
        return ""
    unmarked = presence.is_unmarked(conn, root)
    return f"the root folder {root} {CANNOT_MARK if unmarked else 'is not mounted'}"


def _root_fault(conn: sqlite3.Connection, root: str) -> str:
    try:
        return _fault(conn, root, presence.look(root))
    except OSError:
        return _fault(conn, root, None)


def _mounted(conn: sqlite3.Connection, root: str) -> bool:
    try:
        return there(conn, root, presence.look(root))
    except OSError:
        return False


def disk_away(conn: sqlite3.Connection, path: str) -> bool:
    """Whether the disk of the download's folder or file at *path* cannot be seen, so that what
    is not found there may be again. In a library's incoming folder that is a library that is
    not mounted; elsewhere a folder around it that cannot be read."""
    library = _library_of(path)
    return not (_listable(path) if library is None else _mounted(conn, library))


def _library_of(path: str) -> str | None:
    """The library folder whose incoming folder *path* is in; None outside one."""
    parts = Path(path).parts
    if cleanup.INCOMING not in parts:
        return None
    return str(Path(*parts[: parts.index(cleanup.INCOMING)]))


def _listable(path: str) -> bool:
    try:
        with os.scandir(os.path.dirname(path)):
            return True
    except OSError:
        return False


def unreadable_reason(conn: sqlite3.Connection, path: str, exc: Exception) -> str:
    """Why a grab is held whose download at *path* could not be read, failing with *exc*."""
    if isinstance(exc, TimeoutError):
        return DISK_AWAY  # it gave no answer in time: asked again here, it could hang for ever
    return DISK_AWAY if disk_away(conn, path) else f"{CANNOT_READ}: {exc}"


def library_root(conn: sqlite3.Connection, tracking_id: str) -> str | None:
    """The library folder the download's files go to; None when it is not known."""
    grab = find_grab(conn, _tracking(tracking_id))
    title = None if grab is None else _title(conn, grab)
    return None if title is None else title.root


#: What a look at a held download's disks found, to be judged by what the database knows.
Judge = Callable[[sqlite3.Connection], str]


def disk_look(conn: sqlite3.Connection, tracking_id: str) -> Callable[[str], Judge]:
    """A look at the disks of a download held for one of them, given its folder. The look reads
    only the disks, so it may run on another thread, and raises OSError; what it returns says,
    on the caller's thread, "" when all the import needs is there, else the reason it is not."""
    grab = find_grab(conn, _tracking(tracking_id))
    title = None if grab is None else _title(conn, grab)
    root = None if title is None else title.root
    steps = [] if grab is None else _steps(conn, grab.grab_id)
    latest = {s["source_path"]: s for s in steps if s["target_path"]}
    left = [s for s in latest.values() if s["step"] not in _RECORDED]

    def look(folder: str) -> Judge:
        library = _library_of(folder)
        seen: dict[str, presence.Look | None] = {}
        for at in filter(None, (library, root)):
            try:
                seen[at] = presence.look(at)
            except OSError:
                seen[at] = None
        around = library is not None or _listable(folder)
        gone = None
        for step in left:
            # A step a crash cut short may have its file at the target already.
            moved = step["step"] != state.IMPORT_FAILED and _plain_file(step["target_path"])
            if not (moved or os.path.lexists(step["source_path"])):
                gone = step["source_path"]
                break
        try:
            with os.scandir(folder) as entries:
                holds = any(entries)
        except FileNotFoundError:
            holds = False
        except NotADirectoryError:
            holds = True  # the download is one file

        def judge(conn: sqlite3.Connection) -> str:
            if library is not None and (fault := _fault(conn, library, seen[library])):
                return fault if fault.endswith(CANNOT_MARK) else DISK_AWAY
            if not around:
                return DISK_AWAY
            if root is not None and (fault := _fault(conn, root, seen[root])):
                return fault
            if gone is not None:
                return f"{Failure.SOURCE_VANISHED}: {gone}"
            return "" if left or holds else f"{NOT_AT}{folder}"

        return judge

    return look


def mark_root(root: str) -> bool:
    """Write the marker into a library folder, so that it counts as there while it is still
    empty. Only for one a person has just added or presence calls new: the folder an absent disk
    leaves behind looks the same. Returns whether it is marked, which a missing one never is."""
    return os.path.isfile(posixpath.join(root, ROOT_MARKER)) or _write_marker(root)


def _write_marker(root: str) -> bool:
    try:
        fd = os.open(
            posixpath.join(root, ROOT_MARKER),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o644,
        )
    except FileExistsError:
        return True
    except OSError as exc:
        logger.warning("the marker of the root folder %s was not written: %s", root, exc)
        return False
    os.close(fd)
    return True


def _mark_seen(root: str) -> None:
    """Mark a root seen holding real content, so it still counts as mounted if emptied."""
    try:
        marked = os.path.isfile(posixpath.join(root, ROOT_MARKER))
        if not marked and presence.look(root).holds:
            _write_marker(root)
    except OSError as exc:
        logger.warning("the root folder %s was not marked: %s", root, exc)


def aside_path(target: str) -> str:
    """Where the old file at *target* waits while the new one takes its name."""
    digest = sha256(target.encode("utf-8")).hexdigest()[:16]
    return posixpath.join(posixpath.dirname(target), f"{ASIDE_PREFIX}{digest}")


def kept_folders(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """The download folders kept for a video, as KEPT_FOLDERS has them, by where they are."""
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (KEPT_FOLDERS,)).fetchone()
    try:
        found = json.loads(row[0]) if row is not None else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


#: Set in a folder's record once a person has said that it may go.
CLEAR = "clear"


def past_folders(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """The kept folders that nobody was asked about: all of the downloads they are of are over, and
    none is held for a person. One whose videos could not be read is left out."""
    over = {
        row[0]
        for row in conn.execute(
            "SELECT tracking_id FROM engine_grabs WHERE state IN ('imported', 'failed')"
        )
    }
    return {
        folder: kept
        for folder, kept in kept_folders(conn).items()
        if kept.get("videos") and kept.get("by") and set(kept["by"]) <= over and CLEAR not in kept
    }


def past_ref(folders: Mapping[str, Mapping[str, Any]]) -> str:
    """What stands for *folders* with the videos they hold."""
    held = sorted((folder, kept["videos"]) for folder, kept in folders.items())
    return sha256(json.dumps(held).encode()).hexdigest()[:16]


def let_go_past(conn: sqlite3.Connection, ref: str) -> bool:
    """Mark the past folders, for the watcher to delete, where *ref* still stands for them."""
    with state.own_transaction(conn):
        going = past_folders(conn)
        if not going or past_ref(going) != ref:
            return False
        kept = kept_folders(conn)
        for folder, of in going.items():
            kept[folder] = {k: v for k, v in of.items() if k != "stays"} | {CLEAR: True}
        conn.execute(
            "UPDATE engine_meta SET value = ? WHERE key = ?", (json.dumps(kept), KEPT_FOLDERS)
        )
    return True


def folder_owners(conn: sqlite3.Connection, *, but: str | None = None) -> list[cleanup.Grabbed]:
    """Who may have files in a folder of the client's, besides its jobs (cleanup.sharer_of):
    unfinished_titles, and the finished downloads whose folder is kept for a video. A new
    download of the same name lands in that folder, and must not take it along."""
    return unfinished_titles(conn, but=but) + [
        cleanup.Grabbed(posixpath.basename(folder), tracking, "held")
        for folder, kept in kept_folders(conn).items()
        if CLEAR not in kept and os.path.isdir(folder)
        for tracking in kept.get("by", [""])
        if tracking != but
    ]


def unfinished_titles(conn: sqlite3.Connection, *, but: str | None = None) -> list[cleanup.Grabbed]:
    """The grabs not finished yet, *but* the one with that tracking id: the folder named as
    one's release may hold its files."""
    rows = conn.execute(
        "SELECT release_title, tracking_id, state FROM engine_grabs"
        " WHERE state NOT IN ('imported', 'failed', 'cancelled') AND tracking_id IS NOT ?",
        (but,),
    ).fetchall()
    return [cleanup.Grabbed(str(r[0]), str(r[1]), str(r[2])) for r in rows]


def stop_for_eviction(
    conn: sqlite3.Connection,
    grab_ids: Sequence[int],
    now: str,
    *,
    client: DownloadClient | None,
    mapper: PathMapper,
) -> list[int]:
    """Cancel the grabs an eviction returned (mark_evicted's list), and remove their jobs
    and job folders from the download client, so nothing more of the evicted title is
    downloaded or left on disk. *client* is None when none is set up.

    A grab still being sent is cancelled too, and its sender takes back out a send that
    lands. A grab being imported cannot be cancelled from outside, and its files are not
    touched: an import stops at its next eviction check. Returns those grabs' ids."""
    left: list[int] = []
    cancelled: list[str] = []
    for grab_id in grab_ids:
        row = state.get_grab(conn, grab_id)
        if row is None or "cancelled" not in state.GRAB_TRANSITIONS[row["state"]]:
            if row is not None and row["state"] == "importing":
                left.append(grab_id)
            continue
        try:
            # The row first: once cancelled, no import can start on the folder removed below.
            state.set_grab_state(conn, grab_id, "cancelled", now, error="the title was evicted")
        except ValueError:
            # An import took the grab since it was read.
            left.append(grab_id)
            continue
        if any(step["step"] in _OPEN for step in _steps(conn, grab_id)):
            # A file it placed and did not record goes back to the folder when it resumes.
            logger.info("the job of evicted grab %s is kept until its import stops", grab_id)
        else:
            cancelled.append(row["tracking_id"])
    if client is not None:
        removed = cleanup.remove_jobs(client, cancelled, mapper=mapper, titles=folder_owners(conn))
        for tracking, done in removed.items():
            if done.outcome not in (cleanup.Outcome.REMOVED, cleanup.Outcome.ALREADY_GONE):
                logger.warning(
                    "the job of an evicted title was kept (%s): %s", tracking, done.detail
                )
    return left


class Importer:
    """Imports finished downloads. Each call takes its connection from *connect*, so a
    worker thread uses its own; nothing here starts a thread."""

    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        *,
        request_scan: Callable[[str], Any] | None = None,
        clock: Callable[[], str] = now_iso,
        next_release: failures.NextRelease | None = None,
        read: RuntimeReader = read_runtime,
        move: Move = transfer,
        delete: Delete = delete_tracked_files,
        renamed_alike: Callable[[DownloadJob], int | None] = lambda _job: None,
        playing: Playing | None = None,
    ) -> None:
        """*next_release* grabs the next release for a season or movie whose release turned out
        bad; without it a retry search is queued. *renamed_alike* tells how many videos of a job
        the download client renamed to one name, None when that cannot be told. *playing* reads
        what plays now; without it no import waits for anyone."""
        self._renamed_alike = renamed_alike
        self._connect = connect
        self._next_release = next_release
        self._request_scan = request_scan
        self._clock = clock
        self._read = read
        self._move = move
        self._delete = delete
        self._watching = None if playing is None else Watching(playing, clock)
        # What the plan of each import that waits for someone to stop watching left, by grab.
        self._waiting: dict[int, tuple[Left, ...]] = {}
        # The steps resumed at recorded whose file was announced again in this process: one
        # whose old file's delete keeps waiting is resumed again and again.
        self._announced: set[int] = set()
        # The grabs whose files this process looked at as it planned them.
        self._planned: set[int] = set()

    # --- entry points -------------------------------------------------------

    def is_look_over(self, tracking_id: str) -> bool:
        """Whether handing this grab over only looks through a finished download's folder."""
        conn = self._connect()
        row = conn.execute(
            "SELECT id, state FROM engine_grabs WHERE tracking_id = ?", (tracking_id,)
        ).fetchone()
        return (
            row is not None
            and row["state"] in ("imported", "failed")
            and not any(s["step"] in _OPEN for s in _steps(conn, row["id"]))
        )

    def import_job(self, job: DownloadJob, local_path: str) -> ImportResult:
        """Import the finished *job*, whose files are at *local_path* (mapped already).

        Handing the same job over again resumes its import rather than starting another,
        and so does handing over a grab imported or cancelled with a step still open (an
        old file whose delete waited): its files are not read again. A grab imported already
        only has its folder looked at, for what was left for a person, and so does a failed one.
        """
        conn = self._connect()
        grab = _grab_for(conn, job)
        if grab is None:
            return ImportResult(Result.NOT_OURS)
        open_steps = any(s["step"] in _OPEN for s in _steps(conn, grab.grab_id))
        done = ImportResult(Result.IMPORTED, grab.grab_id)
        if grab.state in ("imported", "cancelled") and open_steps:
            done = self._finish(conn, grab, ())
            return self._look_through(conn, grab, done, local_path, unpacked=job.unpacked)
        if grab.state in ("imported", "failed") and not open_steps:
            if grab.state == "failed":
                done = ImportResult(Result.FAILED, grab.grab_id)
            done = self._look_through(conn, grab, done, local_path, unpacked=job.unpacked)
            self._hold_kept(conn, grab, done)
            return done
        if grab.state == "held" and not grab.used and _is_kept(conn, grab.grab_id):
            return self._look_again(conn, grab, job, local_path)
        if grab.state not in ("completed", "held", "importing"):
            return ImportResult(Result.NOT_READY, grab.grab_id, f"the grab is {grab.state}")
        if grab.state != "importing":
            state.set_grab_state(conn, grab.grab_id, "importing", self._clock())
        flagged = self._waiting.get(grab.grab_id)
        try:
            # Its files are not read again each time it asks whether they still watch, unless one
            # of them failed: that one does not wait for it.
            again = flagged is None or grab.state != "importing" or _failed(conn, grab.grab_id)
            if again and local_path:  # not without its job, as when only an old file is to go
                flagged = self._plan(conn, grab, local_path, job)
        except _Hold as hold:
            return self._held(conn, grab.grab_id, str(hold))
        except _Stop as stop:
            return self._stopped(conn, grab.grab_id, str(stop))
        except _AskAgain as again:
            state.ask_again(conn, grab.grab_id, self._clock())
            return ImportResult(Result.HELD, grab.grab_id, str(again))
        except _CannotTell as untold:
            failed = ImportResult(Result.FAILED, grab.grab_id, str(untold), untold.flagged)
            # Before the next release is grabbed, which may land in a folder of the same name.
            failed = self._look_through(conn, grab, failed, local_path, unpacked=job.unpacked)
            now, keep = self._clock(), failed.folder is not Folder.MAY_GO
            if failures.set_aside(conn, grab.grab_id, str(untold), now=now, keep=keep):
                failures.grab_next(conn, grab.grab_id, now=now, next_release=self._next_release)
            return failed
        except _NothingToImport as nothing:
            failed = ImportResult(Result.FAILED, grab.grab_id, str(nothing), nothing.flagged)
            # Before the next release is grabbed, which may land in a folder of the same name.
            failed = self._look_through(conn, grab, failed, local_path, unpacked=job.unpacked)
            # While what this one left waits for a person's answer, no other is fetched.
            asks = failed.folder is Folder.KEPT and bool(_doubts(failed.flagged))
            failures.release_failed(
                conn,
                grab.grab_id,
                str(nothing),
                now=self._clock(),
                next_release=self._next_release,
                follow=not asks,
            )
            self._hold_kept(conn, grab, failed)
            return failed
        done = self._finish(conn, grab, flagged or ())
        return self._look_through(conn, grab, done, local_path, unpacked=job.unpacked)

    def _hold_kept(self, conn: sqlite3.Connection, grab: GrabMatch, done: ImportResult) -> None:
        """Hold a failed grab whose folder stays for a video, so that a person sees it."""
        if done.result is Result.FAILED and done.folder is Folder.KEPT and done.grab_id is not None:
            reason, in_doubt, usable = self._asks_of(grab, done.flagged)
            now = self._clock()
            if state.hold_failed_grab(
                conn, done.grab_id, now, error=reason, in_doubt=in_doubt, kept_file=usable
            ):
                held = state.get_grab(conn, done.grab_id)
                if held is not None and in_doubt:
                    _trim_in_doubt(conn, held["kind"], held["title_id"], now)

    def _asks_of(self, grab: GrabMatch, flagged: Sequence[Left]) -> tuple[str, bool, str | None]:
        """Why a download is held for *flagged*, all that is left of it; whether a person is asked of
        it; and what of it they could use, as ``_usable`` gives it."""
        doubts = _doubts(flagged)
        short = {f.file.relative for f in doubts if f.reason is Reason.PART}
        by_length = short if len(short) == len(doubts) else set()
        usable = self._usable(grab, flagged, by_length) if doubts else None
        return not_placed_reason(*why_kept(flagged)), bool(doubts), usable

    def _look_again(
        self, conn: sqlite3.Connection, grab: GrabMatch, job: DownloadJob, local_path: str
    ) -> ImportResult:
        """Import a download held for a person if nothing speaks against it any more, as when it was
        held for a file they have had replaced since. Else it stays held, with what is said of it now,
        and nothing is fetched, counted or removed for it."""
        held = ImportResult(Result.HELD, grab.grab_id)
        if not state.take_up(conn, grab.grab_id, self._clock()):
            return held  # another for the same is on its way, or a person has answered
        looked = state.marked_for(conn, grab.grab_id)
        try:
            flagged = self._plan(conn, grab, local_path, job)
        except (_NothingToImport, _CannotTell) as why:
            left = ImportResult(Result.FAILED, grab.grab_id, str(why), why.flagged)
            left = self._look_through(conn, grab, left, local_path, unpacked=job.unpacked)
            says = self._asks_of(grab, left.flagged) if left.folder is Folder.KEPT else None
            state.put_back(conn, grab.grab_id, looked=looked, says=says)
            return held
        except (_Stop, _AskAgain):
            state.put_back(conn, grab.grab_id, looked=looked)
            return held
        except _Hold:
            state.put_back(conn, grab.grab_id)  # a disk is away, say: another time
            return held
        except BaseException:
            state.put_back(conn, grab.grab_id)
            raise
        done = self._finish(conn, grab, flagged)
        return self._look_through(conn, grab, done, local_path, unpacked=job.unpacked)

    def _usable(self, grab: GrabMatch, flagged: Sequence[Left], by_length: Collection[str]) -> str:
        """What would be imported of *flagged*, all that is left of a download, were a person to say
        that it is the title's, as ``engine_grabs.kept_file`` keeps it. *by_length* are
        the videos they are asked of for their length alone, which then no longer speaks against
        these."""
        files = [f.file for f in flagged if f.reason is not Reason.DISC]
        said = dataclasses.replace(grab, picked=True, used=True, whole=frozenset(by_length))
        chosen = [c.file for c in select_files(files, said, read=self._read).chosen]
        shown = chosen or sorted(files, key=lambda f: -f.size)[:1]
        return _as_kept(grab, shown, len(chosen), by_length)

    def _look_through(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        done: ImportResult,
        local_path: str,
        *,
        unpacked: bool,
    ) -> ImportResult:
        """*done*, an import that is over, with whether the download's folder may go. Every
        removal of a finished download that nobody dropped rests on this one look, at what is
        in the folder now."""
        if done.result not in (Result.IMPORTED, Result.FAILED) or not local_path:
            # Handed over without its job (Path("") would read the working folder).
            return done
        try:
            left = self._left_in(conn, grab, Path(local_path), done.flagged, unpacked=unpacked)
        except _Unjudged as exc:
            logger.info("the folder of %s stays for now: %s", grab.release_title, exc)
            return dataclasses.replace(done, folder=Folder.UNJUDGED)
        folder = Folder.MAY_GO if all(f.reason in GOES for f in left) else Folder.KEPT
        return dataclasses.replace(done, folder=folder, flagged=tuple(left))

    def _left_in(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        folder: Path,
        flagged: Sequence[Left],
        *,
        unpacked: bool,
    ) -> list[Left]:
        """Each file in *folder* that may hold a video, with what lets it go (GOES), or else
        with why the import left it, by *flagged*. A file goes only by proof: it is no video,
        another show's of the same name,
        too short to be what the grab is for, far smaller than the main video and named as a
        sample or an extra (Videos.aside) or beside a main file that is bad, or in the library.
        Raises _Unjudged when that cannot be told now."""
        title = _title(conn, grab)
        if title is not None and not _mounted(conn, title.root):
            raise _Unjudged("the library is not mounted")
        steps = [s for s in _steps(conn, grab.grab_id) if s["target_path"] is not None]
        taken = {s["source_path"]: s["target_path"] for s in steps if s["step"] in _RECORDED}
        try:
            # A file copied from here is done with while its copy is there.
            videos = [f for f in video_files(folder) if not _copied(taken.get(str(f.path)), f.size)]
            stays = [Left(f, Reason.DISC) for f in unplaceable_files(folder)]
            packed = archive_bytes(folder)
        except JobTooLarge as exc:
            # No later look finds it smaller: it is a person's to see to.
            logger.warning("the folder of %s stays: %s", grab.release_title, exc)
            return [Left(VideoFile(folder, "", 0), Reason.NOT_MAIN, f"its {TOO_LARGE}")]
        except (UnsafeJobPath, OSError) as exc:
            if isinstance(exc, FileNotFoundError) and not os.path.lexists(folder):
                return []
            raise _Unjudged(f"{CANNOT_READ}: {exc}") from None
        # What the import took is still what a sample or an extra is small beside.
        imported = [
            VideoFile(Path(src), os.path.relpath(src, folder), size)
            for src, target in taken.items()
            if (size := _size(target)) is not None
        ]
        # Archives left in an unpacked download may only be what its videos came out of.
        beside = [*videos, *imported]
        if packed >= SMALL_BYTES and not (unpacked and packed <= 2 * sum(f.size for f in beside)):
            detail = "it holds archives that were not unpacked"
            stays.append(Left(VideoFile(folder, "", packed), Reason.PACKED, detail))
        # An imported file is read where it is now.
        moved = {f.path: Path(taken[str(f.path)]) for f in imported}
        for file in videos:
            moved.pop(file.path, None)
        look = Videos(
            beside,
            grab,
            lambda path: self._read(moved.get(path, path)),
            self._elsewhere(conn, grab),
        )
        bad = [f.size for f in videos if look.unread(f) is Reason.NOT_A_VIDEO]
        small = 0.0 if taken else _small_beside(bad)
        covered = _coverage(conn, grab, imported, look)
        why = {f.file.path: f for f in flagged if f.reason not in GOES}

        def goes(file: VideoFile) -> Reason | None:
            other = look.other_show(file)
            if other is not None and other.reason is Reason.OTHER_SHOW:
                return Reason.OTHER_SHOW
            if aside := look.aside(file):
                return aside
            seen, claim = look.check(file), look.claim(file)
            if seen is SampleResult.NOT_A_VIDEO:
                return Reason.NOT_A_VIDEO
            # One that names an episode the grab is not for may be a short episode.
            if seen is SampleResult.SAMPLE and claim is not Reason.NOT_IN_GRAB:
                return Reason.SAMPLE
            if seen is not SampleResult.INDETERMINATE:
                # Where nothing says how long the title runs, it may be the good copy of it.
                if file.size < small and claim is None and look.whole(file) is False:
                    return Reason.EXTRA
                if covered(file):
                    return Reason.DUPLICATE
            return None

        def judge(file: VideoFile) -> Left:
            if reason := goes(file):
                return Left(file, reason)
            if other := look.other_show(file):
                return other
            if short := look.short(file):
                return Left(file, Reason.PART, short, in_doubt=look.listed_wrong(file))
            return why.get(file.path, Left(file, Reason.NOT_MAIN))

        return [judge(f) for f in videos] + stays

    def resume(self, grab_id: int, copied: Mapping[int, Outcome] | None = None) -> ImportResult:
        """Carry on the unfinished steps of a grab's import, as after a crash. *copied*
        holds, by step id, the outcome of each copy a COPYING import asked for."""
        conn = self._connect()
        row = conn.execute(
            "SELECT tracking_id FROM engine_grabs WHERE id = ?", (grab_id,)
        ).fetchone()
        if row is None:
            return ImportResult(Result.NOT_OURS, grab_id)
        grab = _grab_for(conn, _tracking(row["tracking_id"]))
        assert grab is not None  # found by its own tracking id
        return self._finish(conn, grab, (), copied or {})

    def root_for(self, tracking_id: str) -> str | None:
        """The root folder a grab's files go to, or None when it is not known yet."""
        conn = self._connect()
        grab = find_grab(conn, _tracking(tracking_id))
        if grab is None:
            return None
        title = _title(conn, grab)
        return None if title is None else title.root

    def unfinished(self) -> list[tuple[int, str]]:
        """The grabs with an import step still open, as (grab id, tracking id)."""
        marks = ", ".join("?" for _ in _OPEN)
        rows = (
            self._connect()
            .execute(
                "SELECT DISTINCT g.id, g.tracking_id FROM engine_import_steps s"
                f" JOIN engine_grabs g ON g.id = s.grab_id WHERE s.step IN ({marks}) ORDER BY g.id",
                _OPEN,
            )
            .fetchall()
        )
        return [(int(r[0]), str(r[1])) for r in rows]

    def _recent(self) -> tuple[str, tuple[str, ...]]:
        """The SQL condition, and what is bound to it, of the steps open or lately moved."""
        since = datetime.fromisoformat(self._clock()) - timedelta(days=SWEEP_DAYS)
        marks = ", ".join("?" for _ in _OPEN)
        return f"(step IN ({marks}) OR updated_at >= ?)", (*_OPEN, since.isoformat())

    def note_removal(self, path: str, size: int) -> None:
        """Note a file about to go from the library, on the calling thread's connection."""
        note_removal(self._connect(), path, size)

    def sweep_copies(self, older_than: float | None = None) -> None:
        """Remove the copy temp files a crash left, those *older_than* so many seconds or, before
        any copy can run, all of them: until then they take the room their copy needs again."""
        now = datetime.fromisoformat(self._clock()).timestamp()
        recent, bound = self._recent()
        targets = (
            self._connect()
            .execute(
                "SELECT DISTINCT target_path FROM engine_import_steps"
                f" WHERE target_path IS NOT NULL AND {recent}",
                bound,
            )
            .fetchall()
        )
        folders = {posixpath.dirname(r[0]) for r in targets}
        for folder in sorted({*folders, *moves.moved_to(self._connect(), bound[-1])}):
            try:
                cleanup.sweep_temp(folder, now, older_than, self.note_removal)
            except FileNotFoundError:
                continue
            except OSError as exc:
                logger.warning("temp files in %s not swept: %s", folder, exc)

    def sweep_leftovers(self) -> None:
        """Tidy what a crash left in the folders of imports still open or whose last step is
        under SWEEP_DAYS old: copy temp files older than cleanup.MIN_TEMP_AGE, and old files
        moved aside whose import no longer runs. Such an old file goes back to its name while
        it is still current (beside it, under a free name, when the name is taken), and is
        deleted otherwise. So is an old file a stopped import of a title evicted meanwhile
        left at its own name, when the stop could not delete it."""
        conn = self._connect()
        self.sweep_copies(cleanup.MIN_TEMP_AGE)
        recent, bound = self._recent()
        asides = conn.execute(
            f"SELECT DISTINCT temp_path FROM engine_import_steps WHERE temp_path IS NOT NULL AND {recent}",
            bound,
        ).fetchall()
        for (aside,) in asides:
            if os.path.lexists(aside):
                self._settle_aside(conn, aside)
        stopped = conn.execute(
            "SELECT s.*, g.tracking_id FROM engine_import_steps s"
            " JOIN engine_grabs g ON g.id = s.grab_id"
            " WHERE s.step = ? AND s.old_file_id IS NOT NULL AND s.updated_at >= ?",
            (state.IMPORT_FAILED, bound[-1]),
        ).fetchall()
        for step in stopped:
            grab = find_grab(conn, _tracking(step["tracking_id"]))
            if grab is not None:
                self._drop_evicted_old(conn, grab, step, tuple(e.id for e in grab.episodes))

    def _settle_aside(self, conn: sqlite3.Connection, aside: str) -> None:
        steps = conn.execute(
            "SELECT s.*, g.tracking_id FROM engine_import_steps s"
            " JOIN engine_grabs g ON g.id = s.grab_id WHERE s.temp_path = ? ORDER BY s.id DESC",
            (aside,),
        ).fetchall()
        if any(step["step"] in _OPEN for step in steps):
            return
        step = steps[0]
        grab = find_grab(conn, _tracking(step["tracking_id"]))
        title = None if grab is None else _title(conn, grab)
        if grab is None or title is None or not _mounted(conn, title.root):
            return
        old_id, target = step["old_file_id"], step["target_path"]
        if old_id is None or not _still_current(conn, grab.kind, old_id):
            self._delete_aside(conn, grab, aside)
            return
        try:
            # rename replaces silently, so the name is checked just before.
            if os.path.lexists(target):
                _keep_aside(conn, grab.kind, title, old_id, aside, target)
            else:
                os.rename(aside, target)
        except OSError as exc:
            logger.warning("could not put the old file %s back at %s: %s", aside, target, exc)

    # --- how long the same thing runs elsewhere --------------------------------

    def _elsewhere(self, conn: sqlite3.Connection, grab: GrabMatch) -> Elsewhere:
        """How long what *grab* is for runs in the library, and in the downloads of other groups
        kept because of their length. Those may be parts too, so they never speak against a longer
        file in the library, nor where that one cannot be read."""
        library = functools.cache(functools.partial(self._library_length, conn, grab))
        kept = functools.cache(lambda: list(self._kept_short(conn, grab)))
        replaced = functools.cache(lambda: namesakes.given_up(conn, films=grab.kind == "movie"))

        def lengths(file: VideoFile, ids: tuple[int, ...]) -> Iterator[float]:
            had = library(ids)
            if had:
                yield had
            elif not set(_old_files(conn, grab, ids)) <= replaced():
                return
            groups = _groups(grab, file)
            for other, held, length, by in kept():
                # The same bytes are the same upload, whoever posted them.
                apart = groups and by and groups.isdisjoint(by) and other.size != file.size
                if held == ids and apart and length >= AGREES * (had or 0):
                    yield length

        # Kept for the grab, as each file of a season's pack asks for the same.
        show = functools.cache(lambda: namesakes.files_of(conn, grab.title_id))
        read = functools.cache(self._read)

        def itself(places: Collection[Place], other: Show, length: float) -> bool:
            return namesakes.runs_so_itself(conn, show(), places, other, length, read=read)

        return Elsewhere(library, lengths, lambda: self._usual_length(conn, grab), itself)

    def _library_length(
        self, conn: sqlite3.Connection, grab: GrabMatch, ids: tuple[int, ...]
    ) -> float | None:
        """How long the library's files of the episodes *ids*, or of the film, run together; 0
        when that cannot be read, None when it has none, or they hold other episodes too."""
        files = _old_files(conn, grab, ids)
        if any(
            row is not None
            and _other_show_state(row) not in (None, namesakes.KEPT, namesakes.DUBBED)
            for row in (_file_row(conn, grab.kind, f) for f in files)
        ):
            # Another show's, or it may be, or a person has it replaced as it is wrong, be it for
            # its language alone: it says nothing of this one's length.
            return None
        title = _title(conn, grab)
        if files and title is not None and (fault := _root_fault(conn, title.root)):
            raise _Hold(fault)
        if grab.kind == "tv":
            marks = ", ".join("?" for _ in files)
            held = conn.execute(f"SELECT id FROM engine_episodes WHERE file_id IN ({marks})", files)
            if {r[0] for r in held} != set(ids):
                return None
        total = 0.0
        for file_id in files:
            path = _file_path(conn, grab.kind, file_id)
            try:
                length = self._read(Path(path)) if path and _plain_file(path) else None
            except NotAVideo:
                length = None
            if not length:
                return 0.0
            total += length
        places = [(e.season, e.number) for e in grab.episodes if e.id in ids]
        if grab.show is not None and any(
            runs_as(total, grab.show, places, other) is Says.OTHER for other in grab.namesakes
        ):
            return None  # as the other show's does: this show's own is not to be measured by it
        return total or None

    def _usual_length(self, conn: sqlite3.Connection, grab: GrabMatch) -> float | None:
        """How long another episode of the show runs, in seconds: by a file of one alone, of the
        season first, else as listed; None where nothing tells."""
        if grab.kind == "movie" or not grab.episodes:
            return None
        ids, season = [e.id for e in grab.episodes], grab.episodes[0].season
        marks = ", ".join("?" for _ in ids)
        files = conn.execute(
            "SELECT f.id FROM engine_episodes e JOIN engine_episode_files f ON f.id = e.file_id"
            f" WHERE e.series_id = ? AND e.season_number > 0 AND e.id NOT IN ({marks})"
            f" AND {namesakes.OWN_SQL} AND f.id NOT IN ({namesakes.NOT_THERE_SQL})"
            " GROUP BY f.id HAVING COUNT(*) = 1 ORDER BY e.season_number != ?, f.id DESC LIMIT 3",
            (grab.title_id, *ids, season),
        ).fetchall()
        for (file_id,) in files:
            path = _file_path(conn, "tv", file_id)
            with contextlib.suppress(NotAVideo):
                if path and _plain_file(path) and (length := self._read(Path(path))):
                    return length
        listed = conn.execute(
            "SELECT AVG(runtime_minutes) FROM engine_episodes WHERE series_id = ?"
            " AND season_number > 0",
            (grab.title_id,),
        ).fetchone()[0]
        return listed * 60 if listed else None

    def _kept_short(
        self, conn: sqlite3.Connection, grab: GrabMatch
    ) -> Iterator[tuple[VideoFile, tuple[int, ...], float, frozenset[str]]]:
        """Each video of *grab*'s title that another download's folder is kept for because of its
        length, with the episodes it holds, how long it runs and who posted it."""
        for folder, kept in kept_folders(conn).items():
            for tracking in kept.get("by", ()):
                other = find_grab(conn, _tracking(tracking))
                if (
                    other is None
                    or other.grab_id == grab.grab_id
                    or (other.kind, other.title_id) != (grab.kind, grab.title_id)
                ):
                    continue
                taken = [s["source_path"] for s in _steps(conn, other.grab_id)
                         if s["target_path"] and s["step"] in _RECORDED]  # fmt: skip
                # What is left of a film or episode the download gave is not it.
                had = list(_items(other, taken).values())
                try:
                    look = Videos(video_files(Path(folder)), other, self._read)
                except (JobTooLarge, UnsafeJobPath, OSError):
                    continue
                for file in look.files:
                    ids, length = look.episodes(file), look.length(file)
                    if length and ids not in had and look.lone_short(file):
                        yield file, ids, length, _groups(other, file)

    # --- planning -------------------------------------------------------------

    def _plan(
        self, conn: sqlite3.Connection, grab: GrabMatch, local_path: str, job: DownloadJob
    ) -> tuple[Left, ...]:
        """Write a step for each chosen file not planned yet; returns the flagged files."""
        unpacked = job.unpacked
        live = [r for r in _steps(conn, grab.grab_id) if r["step"] != "failed"]
        planned = {r["source_path"] for r in live}
        try:
            files = video_files(Path(local_path))
            discs = unplaceable_files(Path(local_path))
        except FileNotFoundError:
            if planned:
                return ()
            gone = f"{NOT_AT}{local_path}"
            raise _Hold(DISK_AWAY if disk_away(conn, local_path) else gone) from None
        except UnsafeJobPath as exc:
            raise _NothingToImport(str(exc), ()) from None
        except JobTooLarge as exc:
            logger.warning("%s is not looked through: %s", grab.release_title, exc)
            raise _Hold(f"The download’s {TOO_LARGE}") from None
        except OSError as exc:
            raise _Hold(unreadable_reason(conn, local_path, exc)) from None
        # Under an empty mount point the client may have made the folder again, with nothing.
        if not (files or discs or planned) and disk_away(conn, local_path):
            raise _Hold(DISK_AWAY)
        selection = select_files(
            files, grab, read=self._read, elsewhere=self._elsewhere(conn, grab)
        )
        # What a live step covers is not planned again: after a crash the folder holds only
        # what is left, and the smaller file left of a movie would pass for its main file.
        mains = [r["source_path"] for r in live if r["target_path"] is not None]
        covered = {e for ids in _items(grab, mains).values() for e in ids}
        chosen = [
            c
            for c in selection.chosen
            if str(c.file.path) not in planned
            and not (grab.kind == "movie" and mains)
            and not covered.intersection(c.episode_ids)
        ]
        if grab.used and (
            new := _new_files(conn, grab, [e for c in chosen for e in c.episode_ids])
        ):
            raise _AskAgain(f"file {new[0]} came in since a person said to use this one")
        # A file nothing shows to be a video may fill a gap, never replace what is there.
        doubtful = [
            c
            for c in chosen
            if c.file.path in selection.unchecked and _old_files(conn, grab, c.episode_ids)
        ]
        chosen = [c for c in chosen if c not in doubtful]
        kept = [
            (c, why)
            for c in chosen
            if (why := self._stays(conn, grab, c.episode_ids, selection, c))
        ]
        chosen = [c for c in chosen if all(c is not k for k, _why in kept)]
        flagged = (
            *selection.flagged,
            *(Left(c.file, Reason.UNKNOWN_RUNTIME) for c in doubtful),
            *(why for _c, why in kept),
            *(Left(f, Reason.DISC) for f in discs),
        )
        # Videos smaller than the archives beside them are samples or extras of what is in them.
        # With no video at all, a program beside a pack too small to hold one is bait.
        if not (unpacked or planned):
            packed = archive_bytes(Path(local_path))
            if packed > sum(f.size for f in (*files, *discs)) and (
                files or discs or packed >= SMALL_BYTES or not has_program(Path(local_path))
            ):
                raise _Hold(NOT_UNPACKED)
        if not planned and (untold := self._untold(grab, job, chosen, flagged)):
            raise _CannotTell(untold, flagged)
        if not chosen:
            if planned:
                left = (Reason.SAMPLE, Reason.EXTRA)
                return tuple(f for f in flagged if f.reason not in left)
            reasons = {f.reason for f in flagged}
            if Reason.UNKNOWN_RUNTIME in reasons and reasons <= _UNREAD:
                raise _Hold(UNREAD_RUNTIME)
            first = {f.reason: f.detail for f in reversed(flagged)}
            if Reason.SPARED in first:
                raise _Stop(first[Reason.SPARED])
            if Reason.TWICE in first:
                raise _Hold(first[Reason.TWICE])
            if Reason.OTHER_SHOW in first:
                raise _NothingToImport(f"{state.OTHER_SHOW}{first[Reason.OTHER_SHOW]}", flagged)
            if Reason.WHOSE in first:
                raise _NothingToImport(f"{state.MAYBE_OTHER_SHOW}{first[Reason.WHOSE]}", flagged)
            if _worthless(flagged):
                bad = [f.file.path for f in flagged if f.reason is Reason.NOT_A_VIDEO]
                if any(map(is_cut_short, bad)):
                    raise _NothingToImport(CUT_SHORT, flagged)
                raise _NothingToImport(NOT_A_VIDEO if bad else NO_VIDEO, flagged)
            raise _NothingToImport(NOTHING_TO_IMPORT, flagged)
        title = _title(conn, grab)
        if title is None:
            raise _Hold("the title has no root folder to import into")
        if fault := _root_fault(conn, title.root):
            raise _Hold(fault)
        _mark_seen(title.root)
        ids = [c.episode_ids for c in chosen] if grab.kind == "tv" else []
        if store.is_evicted(conn, episode_ids=[e for i in ids for e in i], movie_id=grab.movie_id):
            raise _Stop("the title was evicted")
        parsed = _parsed(grab)
        # (source, target, aside, old file ids, size) of each file, all written in one go below.
        plans: list[tuple[str, str, str | None, list[int], int]] = []
        for one in chosen:
            try:
                target = self._target(conn, title, one.episode_ids, one.file, parsed)
                if title.row["path"] is None:
                    store.set_title_path(
                        conn, title.kind, title.row["id"], title.root_id, target.folder
                    )
                    title = _title(conn, grab) or title
            except ValueError as exc:
                raise _Hold(f"no place in the library for {one.file.path}: {exc}") from None
            full = posixpath.join(title.root, target.relative_path)
            old = _old_files(conn, grab, one.episode_ids)
            at_target = [f for f in old if _is_at(_file_path(conn, grab.kind, f), full)]
            old = at_target + [f for f in old if f not in at_target]
            aside = aside_path(full) if at_target else None
            plans.append((str(one.file.path), full, aside, old, one.file.size))
            shared = at_target and (
                _others_file(conn, grab, full) or _listed_for_another(conn, grab, title, full)
            )
            if shared:
                raise _Hold(f"the file at {full} is another title's too")
        _begin_steps(conn, grab.grab_id, plans, self._clock())
        self._planned.add(grab.grab_id)
        return flagged

    def _untold(
        self,
        grab: GrabMatch,
        job: DownloadJob,
        chosen: Sequence[Chosen],
        flagged: Sequence[Left],
    ) -> str:
        """Why nobody can tell the episode of any video of the download, for a person; empty when
        that is not what is wrong with it. One video left of a season's pack may be any of its
        episodes, even where only one was wanted."""
        if grab.kind == "movie":
            return ""
        look = Videos([c.file for c in chosen], grab, self._read)
        if any(look.claim(c.file) for c in chosen):
            return ""
        unnamed = [f for f in flagged if f.reason not in (Reason.SAMPLE, Reason.EXTRA)]
        if (chosen and not look.is_pack) or any(f.reason is not Reason.UNPARSED for f in unnamed):
            return ""
        if not chosen and not unnamed:
            return ""
        try:
            alike = self._renamed_alike(job)
        except DownloadClientError as exc:
            logger.warning("the download client's log of a job not read: %s", exc)
            alike = None
        if alike is not None and alike > 1:
            return failures.one_name(alike)
        if chosen:
            # Named after the pack, it may be the last of many where nothing says it is not.
            named = {grab.release_title.casefold(), job.name.casefold()}
            unsure = alike is None and any(c.file.path.stem.casefold() in named for c in chosen)
            return failures.UNNAMED_ONE if unsure else ""
        return failures.UNNAMED if len(unnamed) > 1 else failures.UNNAMED_ONE

    def _stays(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        ids: tuple[int, ...],
        selection: Selection,
        chosen: Chosen,
    ) -> Left | None:
        """*chosen* as left out, where the title's file there is not to go for it: that file may no
        longer be replaced, or is a good one and nothing shows the new one to be this title's."""
        if grab.used:
            return None  # a person who knew of the file there said so
        why = self._strange(conn, grab, ids, chosen.seconds)
        if why:
            return Left(chosen.file, Reason.WHOSE, why)
        fetched = state.get_grab(conn, grab.grab_id)
        upgrades = fetched is not None and fetched["origin"] == "upgrade"
        for file_id in _old_files(conn, grab, ids):
            if why := _spared(conn, grab, file_id):
                row = _file_row(conn, grab.kind, file_id)
                known = None if row is None else _other_show_state(row)
                # One fetched for want of a file, and overtaken by a better one, is no copy of it
                # that may go: nothing has weighed the one against the other.
                stays = upgrades if known is None else known != namesakes.TAKEN
                reason = Reason.SPARED if stays else Reason.WHOSE
                return Left(chosen.file, reason, f"{state.FILE_STAYS}{why}")
        if chosen.file.path in selection.unproved:
            why = _nothing_tells(conn, grab, ids)
        why = why or self._runs_unlike(conn, grab, ids, chosen.seconds)
        return Left(chosen.file, Reason.WHOSE, why) if why else None

    def _strange(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        ids: tuple[int, ...],
        seconds: float | None,
    ) -> str | None:
        """Why a video is not to take the place of a file, for a person, where its release goes by
        a name the title is not known by, and so was taken by the indexer's id alone: it has to
        run as the title does."""
        if not _old_files(conn, grab, ids) or not _by_id_alone(grab):
            return None
        if _runs_like(grab, seconds, _listed(grab, ids), self._library_length(conn, grab, ids)):
            return None
        runs = f"it runs {round(seconds / 60)} minutes" if seconds else "its length is not known"
        return f"its name says {_parsed(grab).title}, and {runs}"

    def _doubt(
        self, conn: sqlite3.Connection, grab: GrabMatch, step: sqlite3.Row, ids: tuple[int, ...]
    ) -> dict[str, str | None]:
        """What the store keeps of the file of *step*, placed now, where it may be another title's
        for all its names and its length say, and no person picked it: nothing else has looked at
        whose a file is that replaces none."""
        if _a_person_says(state.get_grab(conn, grab.grab_id)):
            return {}
        named = _by_id_alone(grab)
        if not (named or grab.namesakes):
            return {}
        source, target = Path(step["source_path"]), Path(step["target_path"])
        look = Videos(
            [VideoFile(source, source.name, 0)],
            grab,
            lambda _path: self._read(target),
            self._elsewhere(conn, grab),
        )
        [file] = look.files
        marked = {"other_show_state": namesakes.TAKEN}
        if named and not _runs_like(grab, look.length(file), _listed(grab, ids)):
            return {**marked, "other_show": None}
        if grab.namesakes and look.unproved(file) and not look.runs_as_named(file):
            return {**marked, "other_show": _likeliest(grab).label}
        return {}

    def _runs_unlike(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        ids: tuple[int, ...],
        seconds: float | None,
    ) -> str | None:
        """How a video that runs *seconds* differs from the file it would replace, for a person;
        None where it does not, or nothing tells. What is known of the other shows of the name may
        lack this very episode, so only the file there shows the new one to be another's. A
        recording with adverts, or cut short, gives way to one that runs as the source lists; one a
        little shorter than listed does not, as many a source counts the adverts in. Where the
        length of the file there cannot be read, the one listed stands for it, and one without the
        adverts is as good unless it runs more like another show's. A person who picked the copy
        has said it is the one."""
        fetched = state.get_grab(conn, grab.grab_id)
        if not seconds or grab.show is None or _a_person_says(fetched):
            return None
        there = self._library_length(conn, grab, ids)
        if there is None or _near(seconds, there):
            return None
        places = [(e.season, e.number) for e in grab.episodes if e.id in ids]
        listed = (grab.show.runs(places) or 0) * 60
        if not there:
            if not listed or _near(seconds, listed):
                return None
            named = [series] if (series := _parsed(grab).series) else []
            if WHOLE * listed <= seconds < listed and not any(
                fits(seconds, other, at)
                and abs(seconds - (other.runs(at) or 0) * 60) < listed - seconds
                for other in grab.namesakes
                for at in [places_in(other, named, places)]
            ):
                return None
            return (
                f"it runs {round(seconds / 60)} minutes, the source lists {round(listed / 60)},"
                " and the length of the file there cannot be read"
            )
        if _near(seconds, listed) and not WHOLE * listed <= there <= (1 + _NEAR) * listed:
            return None
        return f"it runs {round(seconds / 60)} minutes, and the file there {round(there / 60)}"

    def _target(
        self,
        conn: sqlite3.Connection,
        title: _Title,
        episode_ids: tuple[int, ...],
        file: VideoFile,
        parsed: ParsedRelease,
    ) -> naming.Target:
        row = title.row
        folder = row["path"]
        if folder is None:
            folder = store.free_folder(
                conn,
                title.kind,
                title.root_id,
                naming.title_folder(row["title"], row["year"], row["tmdb_id"]),
                year=row["year"],
                tmdb_id=row["tmdb_id"],
                tvdb_id=_tvdb_id(row),
            )
        if title.kind == "movie":
            return naming.movie_target(row["title"], row["year"], file.path.suffix, folder=folder)
        episodes = [store.get_episode(conn, e) for e in episode_ids]
        named = [
            naming.NamedEpisode(e["season_number"], e["episode_number"], e["title"])
            for e in episodes
            if e
        ]
        if not named:
            raise ValueError("none of its episodes is in the library")
        named.sort(key=lambda e: (e.season, e.number))
        return naming.episode_target(
            row["title"],
            named,
            parsed.quality,
            parsed.revision,
            file.path.suffix,
            folder=folder,
            season_folder=_season_folder(conn, row["id"], named[0].season),
        )

    # --- running the steps ----------------------------------------------------

    def _finish(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        flagged: Sequence[Left],
        copied: Mapping[int, Outcome] | None = None,
    ) -> ImportResult:
        """Run every open step of the grab, then settle the grab's state."""
        steps = [r for r in _steps(conn, grab.grab_id) if r["step"] in _OPEN]
        cancelled = _grab_state(conn, grab.grab_id) == "cancelled"
        title = _title(conn, grab)
        held = stopped = ""
        waiting = watched = False
        copies: list[tuple[int, str, str, str | None]] = []
        mains = [s for s in steps if s["target_path"] is not None]
        items = _items(grab, [s["source_path"] for s in mains])
        wrong = self._judged_again(conn, grab, mains, items)
        for step in mains:
            try:
                if title is None:
                    raise _Hold("the title has no root folder to import into")
                if step["id"] in wrong:
                    raise _Hold(wrong[step["id"]], fail=True)
                outcome = (copied or {}).get(step["id"])
                waiting |= not self._run_main(conn, grab, title, step, items, cancelled, outcome)
            except _Watched:
                watched = True
                state.wait_import_step(conn, step["id"])
            except _Copy:
                copies.append(
                    (step["id"], step["source_path"], step["target_path"], step["temp_path"])
                )
            except _Stop as stop:
                self._fail_and_put_back(conn, step, str(stop), grab=grab, items=items, stopped=True)
                stopped = str(stop)
            except _Hold as hold:
                if hold.fail:
                    self._fail_and_put_back(conn, step, str(hold), grab=grab, items=items)
                held = held or str(hold)
            except OSError as exc:
                self._fail_and_put_back(conn, step, str(exc), grab=grab, items=items)
                held = held or str(exc)
        for step in (s for s in steps if s["target_path"] is None):
            parent = _parent(conn, step)
            if parent is None or parent["step"] == "failed":
                self._fail(conn, step, "the file it was to be replaced by was not imported")
            elif parent["step"] in _RECORDED and title is not None:
                try:
                    waiting |= not self._run_delete_only(conn, grab, title, step)
                except _Watched:
                    watched = True
        if copies and not stopped:
            return ImportResult(
                Result.COPYING, grab.grab_id, flagged=tuple(flagged), copies=tuple(copies)
            )
        if watched and not stopped:
            if grab.grab_id not in self._waiting:
                logger.info(
                    "%s waits: someone may be watching what it replaces", grab.release_title
                )
            # A fault of another file of it is told once this one is through.
            self._waiting[grab.grab_id] = tuple(flagged)
            _move_grab(conn, grab.grab_id, "importing", self._clock(), None)
            return ImportResult(Result.WATCHED, grab.grab_id, flagged=tuple(flagged))
        self._waiting.pop(grab.grab_id, None)
        if (
            held
            and grab.used
            and _new_files(conn, grab, [e for ids in items.values() for e in ids])
        ):
            state.ask_again(conn, grab.grab_id, self._clock())
            return ImportResult(Result.HELD, grab.grab_id, held)
        return self._settle(conn, grab, flagged, held=held, stopped=stopped, waiting=waiting)

    def _judged_again(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        mains: Sequence[sqlite3.Row],
        items: Mapping[str, tuple[int, ...]],
    ) -> dict[int, str]:
        """Why files not placed yet are not to be, by step: an import carried on from before a
        restart was planned by what was known then of the shows that share a name."""
        if not grab.namesakes or grab.grab_id in self._planned:
            return {}
        at = {
            s["id"]: Path(s["source_path"] if _plain_file(s["source_path"]) else s["target_path"])
            for s in mains
        }
        files = {i: VideoFile(p, p.name, _size(str(p)) or 0) for i, p in at.items()}
        look = Videos(list(files.values()), grab, self._read, self._elsewhere(conn, grab))
        wrong = {}
        for step in mains:
            if step["step"] not in ("planned", "transferring"):
                continue
            file, ids = files[step["id"]], items.get(step["source_path"], ())
            if not _plain_file(step["source_path"]):
                continue
            other = look.other_show(file)
            why = other.detail if other else self._runs_unlike(conn, grab, ids, look.length(file))
            if not why and look.unproved(file):
                why = _nothing_tells(conn, grab, ids)
            if why:
                noun = "film" if grab.kind == "movie" else "show"
                wrong[step["id"]] = f"it may be another {noun}'s: {why}"
        if not wrong:
            self._planned.add(grab.grab_id)
        return wrong

    def _run_main(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        title: _Title,
        step: sqlite3.Row,
        items: dict[str, tuple[int, ...]],
        cancelled: bool,
        copied: Outcome | None = None,
    ) -> bool:
        """Take one file's step to done; False when its old file's delete has to wait, and
        _Watched raised while someone may be watching that.
        *copied* is the outcome of the copy the step waited for; without one, a file on
        another disk raises _Copy."""
        step_id, src, target, aside = (
            step["id"],
            step["source_path"],
            step["target_path"],
            step["temp_path"],
        )
        current = step["step"]
        episode_ids = items.get(src, ())
        if (
            current in ("transferring", "verified")
            and copied is None
            and (fault := _root_fault(conn, title.root))
        ):
            # Whether its file is in place already cannot be seen: it goes on from here once the
            # disk is back, and is never taken for one that only waits.
            raise _Hold(fault)
        if current == "transferring" and copied is None and cancelled:
            # Nothing is moved for it any more; what it placed is taken back.
            raise _Stop("the grab was cancelled")
        if (
            current in ("planned", "transferring")
            and copied is None
            # One a crash left aside is at no name to be watched by: the new one takes it at once.
            and not (aside and os.path.lexists(aside))
            # Nor is one a crash caught after the new one was put in place beside it held up: that
            # is to be the title's before anything can stop the import.
            and os.path.lexists(src)
            and not _same_file(src, target)
            and self._is_watched(conn, grab, title, episode_ids, at_last=False) is not False
        ):
            self._check_live(conn, grab, episode_ids, cancelled)
            raise _Watched
        if current == "planned":
            self._check_live(conn, grab, episode_ids, cancelled)
            if fault := _root_fault(conn, title.root):
                raise _Hold(fault)
            if (
                os.path.lexists(target)
                and not _same_file(src, target)
                and not _old_file_at(target, aside)
            ):
                raise _Hold(f"another file is already at {target}", fail=True)
            try:
                os.makedirs(posixpath.dirname(target), exist_ok=True)
            except OSError as exc:
                raise _Hold(f"the folder for {target} cannot be made: {exc}", fail=True) from None
            current = self._advance(conn, step_id, "transferring")
        if current == "transferring":
            outcome = copied
            if outcome is None:
                outcome = self._move(src, target, copy=False, aside=aside or None)
                if isinstance(outcome, Failed) and outcome.failure is Failure.NEEDS_COPY:
                    self._check_live(conn, grab, episode_ids, cancelled)
                    raise _Copy
            if isinstance(outcome, Failed):
                if outcome.failure is Failure.IN_USE:
                    raise _Watched
                # A rename a crash cut short of its step: the file is at the target already.
                vanished = outcome.failure is Failure.SOURCE_VANISHED
                if not (vanished and _plain_file(target) and not _old_file_at(target, aside)):
                    away = not os.path.lexists(src) and disk_away(conn, src)
                    fault = DISK_AWAY if away else f"{outcome.failure}: {outcome.detail}"
                    raise _Hold(fault, fail=True)
            current = self._advance(conn, step_id, "verified")
        if current == "verified":
            if cancelled:
                raise _Stop("the grab was cancelled")
            for file_id in _old_files(conn, grab, episode_ids):
                if (grab.namesakes or grab.used) and not _weighed(conn, grab, file_id):
                    raise _Hold("another file of it came in meanwhile", fail=True)
                if why := _spared(conn, grab, file_id):
                    raise _Stop(f"{state.FILE_STAYS}{why}")
            self._record(conn, grab, title, step, episode_ids)
            current = self._advance(conn, step_id, "recorded")
            self._announce(conn, title, target)
        elif current == "recorded" and step_id not in self._announced:
            # A stop may have come between the record and telling Plex and the library sync.
            self._announced.add(step_id)
            self._announce(conn, title, target)
        return self._remove_old(conn, grab, title, step, current, aside or None)

    def _announce(self, conn: sqlite3.Connection, title: _Title, target: str) -> None:
        """Have the library sync read the title again and Plex scan the new file's folder."""
        self._mark_for_reread(conn, title)
        if self._request_scan is not None:
            try:
                self._request_scan(posixpath.dirname(target))
            except sqlite3.Error as exc:
                # The file is recorded already; Plex finds it at its next scan.
                logger.warning("plex scan of %s not planned: %s", target, exc)

    def _mark_for_reread(self, conn: sqlite3.Connection, title: _Title) -> None:
        """Have mediaman's own library sync read the title again: Plex dates no change when a
        file is replaced, so an incremental sync would not see it until the next full walk."""
        row = title.row
        try:
            with state.own_transaction(conn):
                mark_replaced(
                    conn,
                    show=title.kind == "series",
                    tmdb_id=row["tmdb_id"],
                    tvdb_id=row["tvdb_id"] if title.kind == "series" else None,
                    library_id=row["plex_library_id"],
                )
        except (sqlite3.Error, ValueError) as exc:
            # The file is recorded already; the daily full walk reads it.
            logger.warning("library re-read of %s not marked: %s", row["title"], exc)

    def _run_delete_only(
        self, conn: sqlite3.Connection, grab: GrabMatch, title: _Title, step: sqlite3.Row
    ) -> bool:
        current = step["step"]
        while current not in _RECORDED:
            current = self._advance(
                conn, step["id"], state.IMPORT_STEPS[state.IMPORT_STEPS.index(current) + 1]
            )
        return self._remove_old(conn, grab, title, step, current, None)

    def _remove_old(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        title: _Title,
        step: sqlite3.Row,
        current: str,
        aside: str | None,
    ) -> bool:
        """From recorded on: delete the old file once nothing has it as its current file,
        drop its row, and finish the step. False when the delete has to wait."""
        old_id = step["old_file_id"]
        kind = "movie" if grab.kind == "movie" else "episode"
        if current == "recorded":
            if old_id is not None and not self._delete_old(conn, grab, title, step, aside):
                return False
            current = self._advance(conn, step["id"], "old_removed")
        if current == "old_removed":
            if old_id is not None and not _still_current(conn, grab.kind, old_id):
                try:
                    store.remove_file(conn, kind, old_id)
                except ValueError as exc:
                    # Another import still names it; the last one to finish drops the row.
                    logger.info("file row %s kept: %s", old_id, exc)
            self._advance(conn, step["id"], "done")
        return True

    def _delete_old(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        title: _Title,
        step: sqlite3.Row,
        aside: str | None,
    ) -> bool:
        """Delete the step's old file from disk; True when it is gone or is to stay. Raises
        _Watched while someone may be watching it."""
        old_id = step["old_file_id"]
        row = _file_row(conn, grab.kind, old_id)
        if row is None:
            return True
        if _still_current(conn, grab.kind, old_id):
            # It still holds an episode this import did not replace.
            if aside and os.path.lexists(aside):
                _keep_aside(conn, grab.kind, title, old_id, aside, step["target_path"])
            return True
        ids = _items(grab, [step["source_path"]])[step["source_path"]]
        path = aside or _file_path(conn, grab.kind, old_id)
        why = _spared(conn, grab, old_id)
        if not why and path and _is_another_now(row, path):
            why = "another file was put in its place since a person was asked about it"
        if why:
            logger.warning("old file %s kept: %s", row["relative_path"], why)
            if aside and os.path.lexists(aside):
                _keep_aside(conn, grab.kind, title, old_id, aside, step["target_path"])
            return True
        if path is None:
            logger.warning("old file %s kept: its title has no folder", old_id)
            return False
        if not _mounted(conn, title.root) or unavailable_folder(path, [title.root]) is not None:
            logger.warning("old file %s kept for now: its root folder is not mounted", path)
            return False
        named = _file_path(conn, grab.kind, old_id)
        if self._is_watched(conn, grab, title, ids, [named or path]) is not False:
            raise _Watched
        protected = _current_paths(conn, grab, path)
        if not aside and _listed_for_another(conn, grab, title, path):
            logger.warning("old file %s kept: the library has it for another title", path)
            protected.add(path)
        target = step["target_path"]
        if target is None:
            parent = _parent(conn, step)
            target = None if parent is None else parent["target_path"]
        if target:
            protected.add(target)
            # What goes with another show's file is of that show: it goes with it.
            others = (
                _other_show_state(row) in namesakes.NOT_THERE
                and row["other_show_why"] != namesakes.DUBBED
            )
            if aside and others:
                _move_sidecars(target, aside)
            elif not (aside or others):
                _move_sidecars(path, target)
            try:
                # A power cut must not find the old file gone and the new one not written.
                sync_placed(target)
            except OSError as exc:
                logger.warning("old file %s kept for now, the new one is not synced: %s", path, exc)
                return False
        try:
            done = self._delete(
                [{"path": path, "size": row["size_bytes"]}],
                allowed_roots=read_delete_allowed_roots_setting(conn),
                protected_paths=protected,
                note=functools.partial(note_removal, conn),
            )
        except DeletionRefused as exc:
            logger.warning("old file %s kept: %s", path, exc)
            return False
        if done.failed:
            logger.warning("old file %s kept: %s", path, done.failed)
            return False
        return True

    def _record(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        title: _Title,
        step: sqlite3.Row,
        episode_ids: tuple[int, ...],
    ) -> None:
        target = step["target_path"]
        try:
            size = os.stat(target).st_size
        except OSError as exc:
            raise _Hold(f"the placed file is gone: {exc}", fail=True) from None
        relative = posixpath.relpath(target, posixpath.join(title.root, title.row["path"]))
        fields = {**_file_fields(conn, grab, size), **self._doubt(conn, grab, step, episode_ids)}
        try:
            if grab.kind == "movie":
                if grab.movie_id is None:
                    raise _Hold("the grab names no movie", fail=True)
                store.record_movie_file(conn, grab.movie_id, relative, self._clock(), **fields)
            else:
                if not episode_ids:
                    raise _Hold(f"the episodes of {target} cannot be told", fail=True)
                store.record_episode_file(conn, episode_ids, relative, self._clock(), **fields)
        except store.TitleEvicted as exc:
            raise _Stop(str(exc)) from None
        if "other_show_state" in fields:
            return
        # What waited for a person as it may be another title's is no better than this one.
        kind: Kind = "movie" if grab.kind == "movie" else "tv"
        slots = (grab.movie_id,) if grab.movie_id is not None else episode_ids
        for kept in state.kept_in_doubt(conn, kind, grab.title_id, slots):
            known = kept["quality_name"]
            held = (
                quality_named(known)
                if known
                else parse_release(kept["release_title"], kind).quality
            )
            better = (rank(kind, held) or 0) > (
                rank(kind, quality_named(fields["quality_name"])) or 0
            )
            # Once a person has said which one it is, there is nothing left to ask.
            if grab.used or not better:
                state.drop_in_doubt(conn, kept["id"], self._clock())

    def _is_watched(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        title: _Title,
        episode_ids: tuple[int, ...],
        old: Sequence[str] | None = None,
        *,
        at_last: bool = True,
    ) -> bool | None:
        """Whether someone may be watching the files at *old*, by default those the title has now
        of the film or the episodes, None where Plex did not say; never where there is none."""
        if self._watching is None:
            return False
        if old is None:
            files = _old_files(conn, grab, episode_ids)
            old = [p for f in files if (p := _file_path(conn, grab.kind, f))]
        if not old:
            return False
        places = [(e.season, e.number) for e in grab.episodes if e.id in episode_ids]
        what = Old(title.row, grab.titles, places, old)
        return self._watching.is_watched(conn, grab.grab_id, what, at_last=at_last)

    def in_use(self, target: str) -> bool | None:
        """Whether someone may be watching the file at *target*, which an import is about to
        replace, on the calling thread's connection; None where Plex did not say."""
        conn = self._connect()
        step = conn.execute(
            "SELECT s.source_path, g.tracking_id FROM engine_import_steps s"
            " JOIN engine_grabs g ON g.id = s.grab_id"
            " WHERE s.target_path = ? AND s.step = 'transferring' ORDER BY s.id DESC LIMIT 1",
            (target,),
        ).fetchone()
        grab = None if step is None else find_grab(conn, _tracking(step["tracking_id"]))
        title = None if grab is None else _title(conn, grab)
        if grab is None or title is None:
            return False
        ids = _items(grab, [step["source_path"]])[step["source_path"]]
        return self._is_watched(conn, grab, title, ids)

    def _check_live(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        episode_ids: tuple[int, ...],
        cancelled: bool,
    ) -> None:
        if cancelled:
            raise _Stop("the grab was cancelled")
        if store.is_evicted(conn, episode_ids=episode_ids, movie_id=grab.movie_id):
            raise _Stop("the title was evicted")

    def _fail_and_put_back(
        self,
        conn: sqlite3.Connection,
        step: sqlite3.Row,
        error: str,
        *,
        grab: GrabMatch,
        items: dict[str, tuple[int, ...]],
        stopped: bool = False,
    ) -> None:
        """Fail a step that stopped before it was recorded, and undo what it placed: the new
        file back to the download, the old file back to its name. What came to be at the new
        file's place since then stays (_is_anothers). Where the new file cannot go back, as its
        download is gone, a *stopped* import deletes it, and otherwise the step stays open, so
        that the file is not forgotten. An old file of a title
        evicted meanwhile is deleted instead: the eviction no longer tracks it,
        so put back it would stay in the library for good."""
        reached = _step_now(conn, step["id"])
        if reached in _RECORDED:
            return
        src, target, aside = step["source_path"], step["target_path"], step["temp_path"]
        try:
            # Only a step that got to its transfer can have put a file at the target.
            placed = _plain_file(target) and not _old_file_at(target, aside)
            if (
                reached in ("transferring", "verified")
                and placed
                and not _is_anothers(conn, grab, step)
            ):
                goes = os.path.lexists(src) and same_content(src, target)
                if not os.path.lexists(src):
                    try:
                        os.rename(target, src)
                    except OSError as exc:
                        if not stopped or step["size_bytes"] is None:
                            logger.warning("%s stays for now: %s", target, exc)
                            return
                        goes = True
                if goes:
                    # A copy or a link of a download that is still there, or that is not wanted.
                    found = os.lstat(target)
                    if found.st_nlink == 1:
                        note_removal(conn, target, found.st_size)
                    os.unlink(target)
        except OSError as exc:
            logger.warning("could not put back %s: %s", target, exc)
        self._fail(conn, step, error)
        if aside and os.path.lexists(aside):
            episode_ids = items.get(src, ())
            old_id = step["old_file_id"]
            if store.is_evicted(conn, episode_ids=episode_ids, movie_id=grab.movie_id) and (
                old_id is None or not _still_current(conn, grab.kind, old_id)
            ):
                self._delete_aside(conn, grab, aside)
                return
        else:
            self._drop_evicted_old(conn, grab, step, items.get(src, ()))
        try:
            if aside and os.path.lexists(aside) and not os.path.lexists(target):
                os.rename(aside, target)
        except OSError as exc:
            logger.warning("could not put the old file %s back at %s: %s", aside, target, exc)

    def _drop_evicted_old(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        step: sqlite3.Row,
        episode_ids: tuple[int, ...],
    ) -> None:
        """Delete the old file a stopped step named, still at its own name, with its row,
        when its title was evicted and nothing has it as its current file or still plans to
        replace it: the eviction no longer tracks it, so left there it would stay for good.
        Only from inside the title's mounted root folder; one that cannot go now is left to
        sweep_leftovers."""
        old_id = step["old_file_id"]
        if old_id is None or _still_current(conn, grab.kind, old_id):
            return
        if not store.is_evicted(conn, episode_ids=episode_ids, movie_id=grab.movie_id):
            return
        if _named_by_open_step(conn, grab.kind, old_id):
            return
        title = _title(conn, grab)
        path = _file_path(conn, grab.kind, old_id)
        if title is None or path is None:
            return
        target = step["target_path"]
        if target and _is_at(path, target) and not _old_file_at(target, step["temp_path"]):
            # What is at the old name may be the new file that could not be put back.
            return
        if not _mounted(conn, title.root) or unavailable_folder(path, [title.root]) is not None:
            return
        try:
            done = self._delete(
                [{"path": path, "size": 0}],
                allowed_roots=read_delete_allowed_roots_setting(conn),
                protected_paths=_current_paths(conn, grab, path),
                note=functools.partial(note_removal, conn),
            )
        except DeletionRefused as exc:
            logger.warning("old file %s of an evicted title kept for now: %s", path, exc)
            return
        if done.failed:
            logger.warning("old file %s of an evicted title kept for now: %s", path, done.failed)
            return
        try:
            store.remove_file(conn, "movie" if grab.kind == "movie" else "episode", old_id)
        except ValueError as exc:
            logger.info("file row %s kept: %s", old_id, exc)

    def _delete_aside(self, conn: sqlite3.Connection, grab: GrabMatch, aside: str) -> None:
        """Delete an evicted title's old file from where it waits; if it cannot go, it stays
        there, hidden, rather than back in the library untracked."""
        try:
            done = self._delete(
                [{"path": aside, "size": 0}],
                allowed_roots=read_delete_allowed_roots_setting(conn),
                protected_paths=_current_paths(conn, grab),
                note=functools.partial(note_removal, conn),
            )
        except DeletionRefused as exc:
            logger.warning("old file %s of an evicted title kept: %s", aside, exc)
            return
        if done.failed:
            logger.warning("old file %s of an evicted title kept: %s", aside, done.failed)

    # --- state ----------------------------------------------------------------

    def _advance(self, conn: sqlite3.Connection, step_id: int, step: str) -> str:
        try:
            state.advance_import_step(conn, step_id, step, self._clock())
        except ValueError:
            # Stopped from elsewhere since this run read it.
            raise _Stop("the import step was stopped") from None
        return step

    def _fail(self, conn: sqlite3.Connection, step: sqlite3.Row, error: str) -> None:
        with contextlib.suppress(ValueError):
            state.advance_import_step(
                conn, step["id"], state.IMPORT_FAILED, self._clock(), error=error
            )

    def _settle(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        flagged: Sequence[Left],
        *,
        held: str,
        stopped: str,
        waiting: bool,
    ) -> ImportResult:
        grab_id = grab.grab_id
        if stopped:
            return self._stopped(conn, grab_id, stopped)
        if held:
            return self._held(conn, grab_id, held)
        left = _not_imported(conn, grab_id)
        if left:
            return self._held(conn, grab_id, left)
        _move_grab(conn, grab_id, "importing", self._clock(), None)
        _move_grab(conn, grab_id, "imported", self._clock(), None)
        return ImportResult(
            Result.IMPORTED, grab_id, flagged=tuple(flagged), old_files_waiting=waiting
        )

    def _held(self, conn: sqlite3.Connection, grab_id: int, detail: str) -> ImportResult:
        failures.hold(conn, grab_id, detail, now=self._clock())
        return ImportResult(Result.HELD, grab_id, detail)

    def _stopped(self, conn: sqlite3.Connection, grab_id: int, detail: str) -> ImportResult:
        now = self._clock()
        _move_grab(conn, grab_id, "held", now, detail)
        _move_grab(conn, grab_id, "cancelled", now, detail)
        return ImportResult(Result.STOPPED, grab_id, detail)


def certain_file(
    conn: sqlite3.Connection, job: DownloadJob, files: Sequence[VideoFile], read: RuntimeReader
) -> str | None:
    """``engine_grabs.kept_file`` for a download kept in doubt before that was: what would be
    imported of its *files*, were a person to say that it is the title's. None unless each of them
    is that, or a sample or an extra beside it."""
    grab = _grab_for(conn, job)
    if grab is None:
        return None
    found = select_files(files, dataclasses.replace(grab, picked=True, used=True), read=read)
    if not found.chosen or found.flagged or found.unchecked:
        return None
    return _as_kept(grab, [c.file for c in found.chosen], len(found.chosen))


def _as_kept(
    grab: GrabMatch, files: Sequence[VideoFile], videos: int, by_length: Collection[str] = ()
) -> str:
    name = files[0].path.name if len(files) == 1 else grab.release_title
    kept: dict[str, object] = {"file": name, "videos": videos, "bytes": sum(f.size for f in files)}
    if by_length:
        kept["by_length"] = sorted(by_length)
    return json.dumps(kept)


class _Unjudged(Exception):
    """What a download's folder holds cannot be told now."""


class _AskAgain(Exception):
    """A person said that a download is the title's, and a file came in since that it would replace."""


class _CannotTell(Exception):
    """Nobody can tell which episode each video of the download is, which says nothing against
    what was posted."""

    def __init__(self, reason: str, flagged: Sequence[Left]) -> None:
        super().__init__(reason)
        self.flagged = tuple(flagged)


class _NothingToImport(Exception):
    def __init__(self, detail: str, flagged: tuple[Left, ...]) -> None:
        super().__init__(detail)
        self.flagged = flagged


def _move_grab(
    conn: sqlite3.Connection,
    grab_id: int,
    to: str,
    now: str,
    error: str | None,
) -> None:
    row = state.get_grab(conn, grab_id)
    if row is not None and to in state.GRAB_TRANSITIONS[row["state"]]:
        state.set_grab_state(conn, grab_id, to, now, error=error)


def _tracking(tracking_id: str) -> DownloadJob:
    """A stand-in job that carries only the tracking id, to find a grab by."""
    return DownloadJob(
        client_id="", tracking_id=tracking_id, name="", status=JobStatus.COMPLETED,
        category="", total_bytes=0, remaining_bytes=0, in_history=True,
    )  # fmt: skip


def _grab_state(conn: sqlite3.Connection, grab_id: int) -> str:
    row = state.get_grab(conn, grab_id)
    return "" if row is None else str(row["state"])


def _step_now(conn: sqlite3.Connection, step_id: int) -> str:
    row = conn.execute("SELECT step FROM engine_import_steps WHERE id = ?", (step_id,)).fetchone()
    return "" if row is None else str(row["step"])


def _failed(conn: sqlite3.Connection, grab_id: int) -> bool:
    """Whether the latest step of a file of the grab failed."""
    latest = {s["source_path"]: s["step"] for s in _steps(conn, grab_id) if s["target_path"]}
    return state.IMPORT_FAILED in latest.values()


def _steps(conn: sqlite3.Connection, grab_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM engine_import_steps WHERE grab_id = ? ORDER BY id", (grab_id,)
    ).fetchall()


def _not_imported(conn: sqlite3.Connection, grab_id: int) -> str:
    """Why the grab is not imported yet, or "" once every file of it is recorded: the
    folder of a grab marked imported may be deleted, with any file still in it."""
    latest = {s["source_path"]: s for s in _steps(conn, grab_id) if s["target_path"]}
    if not latest:
        return "no file of the download was planned"
    left = [latest[src] for src in sorted(latest) if latest[src]["step"] not in _RECORDED]
    return str(left[0]["error"] or f"{left[0]['source_path']} was not imported") if left else ""


def _parent(conn: sqlite3.Connection, step: sqlite3.Row) -> sqlite3.Row | None:
    """The new file's step a delete-only step belongs to: the latest one for its source."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM engine_import_steps WHERE grab_id = ? AND source_path = ?"
        " AND target_path IS NOT NULL AND id < ? ORDER BY id DESC LIMIT 1",
        (step["grab_id"], step["source_path"], step["id"]),
    ).fetchone()
    return row


def _keep_aside(
    conn: sqlite3.Connection, grab_kind: str, title: _Title, file_id: int, aside: str, target: str
) -> None:
    """Bring an old file moved aside that still holds an episode back into sight, under a
    free name beside the new file that took its name, and point its row there."""
    folder, name = posixpath.split(target)
    stem, ext = posixpath.splitext(name)
    number = 2
    while os.path.lexists(kept := posixpath.join(folder, f"{stem} ({number}){ext}")):
        number += 1
    try:
        os.rename(aside, kept)
    except OSError as exc:
        logger.warning("old file %s still in use kept aside: %s", aside, exc)
        return
    relative = posixpath.relpath(kept, posixpath.join(title.root, title.row["path"]))
    table = "engine_movie_files" if grab_kind == "movie" else "engine_episode_files"
    with state.own_transaction(conn):
        conn.execute(f"UPDATE {table} SET relative_path = ? WHERE id = ?", (relative, file_id))


def _move_sidecars(old: str, new: str) -> None:
    """Give the old video's sidecars (subtitles and the like, as the deleter tells them)
    the new video's name, so its delete does not take them; one whose new name is taken
    already is left to go with the old video."""
    old_stem = Path(old).stem
    new_stem = posixpath.join(posixpath.dirname(new), Path(new).stem)
    try:
        sidecars = _sidecars(old)
    except OSError as exc:
        logger.warning("sidecars of %s not looked for: %s", old, exc)
        return
    for sidecar in sidecars:
        moved = new_stem + posixpath.basename(sidecar)[len(old_stem) :]
        try:
            # rename replaces silently, so the name is checked just before.
            if not os.path.lexists(moved):
                os.rename(sidecar, moved)
        except OSError as exc:
            logger.warning("sidecar %s not moved to %s: %s", sidecar, moved, exc)


def _sidecars(video: str) -> list[str]:
    """The sidecars delete_tracked_files would take with *video*, told by its rules while
    the video is still there: none while another video of the same stem owns them, and
    none a longer stem claims."""
    folder, name = posixpath.split(video)
    stem = Path(name).stem
    with os.scandir(folder) as entries:
        regular = {
            e.name: e.is_file(follow_symlinks=False)
            for e in entries
            if not e.is_dir(follow_symlinks=False)
        }
    owners = {
        Path(n).stem for n in regular if n != name and _extension(n) not in _SIDECAR_EXTENSIONS
    }
    if stem in owners:
        return []
    owners.add(stem)
    return [
        posixpath.join(folder, n)
        for n, plain in regular.items()
        if plain and _is_sidecar(n, stem, owners)
    ]


def _begin_steps(
    conn: sqlite3.Connection,
    grab_id: int,
    plans: Sequence[tuple[str, str, str | None, list[int], int]],
    now: str,
) -> None:
    """Write every file's step, and the delete-only steps of its other old files, in one
    transaction: a crash part-way would leave a file of the download, or an old file it
    replaces, out of the import for good."""
    with state.own_transaction(conn):
        for source, target, aside, old, size in plans:
            rows: list[tuple[str | None, str | None, int | None]] = [
                (aside, target, old[0] if old else None)
            ]
            rows += [(None, None, extra) for extra in old[1:]]
            # Those of a try before that went no further say nothing these do not.
            conn.executemany(
                "DELETE FROM engine_import_steps WHERE grab_id = ? AND source_path = ?"
                " AND temp_path IS ? AND target_path IS ? AND old_file_id IS ? AND step = 'failed'",
                [(grab_id, source, *row) for row in rows],
            )
            conn.executemany(
                "INSERT INTO engine_import_steps (grab_id, source_path, temp_path, target_path,"
                " old_file_id, size_bytes, step, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'planned', ?)",
                [(grab_id, source, *row, size, now) for row in rows],
            )


def _is_at(path: str | None, target: str) -> bool:
    """Whether the file at *path* is the one at *target*: the same name, or on a share that
    ignores letter case, a name that differs only by case."""
    if path is None:
        return False
    if path == target:
        return True
    try:
        return os.path.samefile(path, target)
    except OSError:
        return False


def _old_file_at(target: str, aside: str | None) -> bool:
    """Whether the file at *target* is the old one the step replaces: it goes aside only
    just before the new file takes its name, so it is there for as long as the aside is not."""
    if not aside:
        return False
    return _plain_file(target) and not os.path.lexists(aside)


def _plain_file(path: str) -> bool:
    return os.path.isfile(path) and not os.path.islink(path)


def _size(path: str) -> int | None:
    """The size of the plain file at *path*; None when there is none."""
    try:
        return os.path.getsize(path) if _plain_file(path) else None
    except OSError:
        return None


def _is_anothers(conn: sqlite3.Connection, grab: GrabMatch, step: sqlite3.Row) -> bool:
    """Whether the file at the target of a stopped *step* is not its own to take back: a title has
    it as its current file, but for the one the step was to replace, whose name it took; another
    import still open is putting one there; or it is not of the size the step's is."""
    target, size = step["target_path"], step["size_bytes"]
    if size is not None and _size(target) != size:
        return True
    marks = ", ".join("?" for _ in _OPEN)
    if conn.execute(
        "SELECT 1 FROM engine_import_steps WHERE target_path = ? AND grab_id != ?"
        f" AND step IN ({marks}) LIMIT 1",
        (target, grab.grab_id, *_OPEN),
    ).fetchone():
        return True
    name = posixpath.basename(target)
    for kind, files, titles in (
        ("tv", "engine_episode_files", "engine_episodes"),
        ("movie", "engine_movie_files", "engine_movies"),
    ):
        for (file_id,) in conn.execute(
            f"SELECT id FROM {files} WHERE id IN (SELECT file_id FROM {titles})"
            " AND lower(substr(relative_path, -length(?))) = lower(?)",
            (name, name),
        ).fetchall():
            own = kind == grab.kind and file_id == step["old_file_id"]
            if not own and _is_at(_file_path(conn, kind, file_id), target):
                return True
    return False


def _copied(target: str | None, size: int) -> bool:
    return target is not None and _size(target) == size


def _same_file(src: str, target: str) -> bool:
    try:
        return _plain_file(target) and same_content(src, target)
    except OSError:
        return False


def _trim_in_doubt(conn: sqlite3.Connection, kind: str, title_id: int, now: str) -> None:
    """Let go the oldest downloads kept in doubt, of the movie or of an episode that has
    ``MOST_IN_DOUBT`` newer ones; one of several episodes, once each of them has."""
    newer: Counter[int] = Counter()
    for row in state.kept_in_doubt(conn, kind, title_id):
        slots = state.grab_slots(conn, row["id"])
        if slots and all(newer[slot] >= state.MOST_IN_DOUBT for slot in slots):
            logger.info("%s is let go: newer ones wait for a person", row["release_title"])
            state.drop_in_doubt(conn, row["id"], now)
        else:
            newer.update(slots)


def _grab_for(conn: sqlite3.Connection, job: DownloadJob) -> GrabMatch | None:
    """The grab of *job* (``find_grab``); a film's with the other films its release may be of by its
    name, if any, and the film itself."""
    grab = find_grab(conn, job)
    if grab is None or grab.movie_id is None:
        return grab
    found = namesakes.films(conn, grab.movie_id)
    if len(found) < 2:
        return grab
    film, *others = found
    movie = _parsed(grab).movie
    if movie is not None and not movie.unparsed:
        names = (movie.title, *movie.alternative_titles)
        others = list(whose_film(names, movie.year, film, others).among)
    return dataclasses.replace(grab, show=film, namesakes=tuple(others)) if others else grab


def _nothing_tells(conn: sqlite3.Connection, grab: GrabMatch, ids: tuple[int, ...]) -> str | None:
    """Why a video neither its names nor its length show to be the title's is not to take the place
    of the file there; None where there is no good one, or a person picked the copy."""
    fetched = state.get_grab(conn, grab.grab_id)
    if _a_person_says(fetched):
        return None
    rows = [_file_row(conn, grab.kind, f) for f in _old_files(conn, grab, ids)]
    if not any(
        row is not None
        and (
            _other_show_state(row) in (None, namesakes.TAKEN)
            # A good file but for its language, whoever wants another in its place.
            or row["other_show_why"] == namesakes.DUBBED
        )
        for row in rows
    ):
        return None
    noun = "film" if grab.kind == "movie" else "episode"
    return f"nothing tells it from {_likeliest(grab).label}, and the {noun} has a file"


def _likeliest(grab: GrabMatch) -> Show:
    """The first of the other titles that the release of *grab* may be of by its name."""
    parsed, among = _parsed(grab), grab.namesakes
    if grab.show is not None and not parsed.unparsed:
        among = going_by((parsed.title,), grab.show, among) or among
    return among[0]


def _by_id_alone(grab: GrabMatch) -> bool:
    """Whether the release goes by a name the title is not known by, and so was taken by the id the
    indexer tags it with."""
    parsed = _parsed(grab)
    fold = film_name_of if grab.kind == "movie" else name_of
    titles = {parsed.title, *(parsed.movie.alternative_titles if parsed.movie else ())}
    if parsed.series and parsed.series.year:
        titles |= {f"{parsed.title} {parsed.series.year}"}  # a title may end in a year
    if grab.series_type == "anime":
        titles |= {season_aside(parsed.title)}
    return (
        not parsed.unparsed
        and {fold(t) for t in titles}.isdisjoint(map(fold, grab.titles))
        and not same_words(titles, grab.titles)
    )


def _listed(grab: GrabMatch, ids: Collection[int]) -> float | None:
    """How long the episodes *ids*, or the film, run by the source, in seconds."""
    each = [e.minutes for e in grab.episodes if e.id in ids] or [grab.minutes]
    return sum(m * 60.0 for m in each if m) if all(each) else None


def _runs_like(grab: GrabMatch, seconds: float | None, *wholes: float | None) -> bool:
    share = _NEAR_FILM if grab.kind == "movie" else _NEAR
    return any(seconds and w and abs(seconds - w) <= share * w for w in wholes)


def _a_person_says(fetched: sqlite3.Row | None) -> bool:
    """Whether a person picked this very release, and so has said that it is the title's. One the
    engine chose for them, as after a download that failed, they have not."""
    return fetched is not None and bool(fetched["picked"])


def _other_show_state(row: sqlite3.Row) -> str | None:
    """What is known of a file that is, or may be, another title's."""
    known: str | None = row["other_show_state"]
    return known


def _title(conn: sqlite3.Connection, grab: GrabMatch) -> _Title | None:
    """The grab's title with its root folder: its own, else its library's. None without one."""
    kind, table = (
        ("movie", "engine_movies") if grab.kind == "movie" else ("series", "engine_series")
    )
    title_id = grab.movie_id if grab.kind == "movie" else grab.title_id
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (title_id,)).fetchone()
    if row is None:
        return None
    root_id = row["root_folder_id"]
    if root_id is None and row["path"] is None and row["plex_library_id"] is not None:
        found = conn.execute(
            "SELECT root_folder_id FROM engine_library_settings WHERE plex_library_id = ?",
            (row["plex_library_id"],),
        ).fetchone()
        root_id = None if found is None else found["root_folder_id"]
    if root_id is None:
        return None
    root = conn.execute("SELECT path FROM engine_root_folders WHERE id = ?", (root_id,)).fetchone()
    return None if root is None else _Title(kind, row, root_id, root["path"])


def _items(grab: GrabMatch, sources: Sequence[str]) -> dict[str, tuple[int, ...]]:
    """The episodes each planned file holds, told again from the file names alone, since a
    file already moved can no longer be read."""
    files = [VideoFile(Path(s), posixpath.basename(s), 0) for s in sources]
    videos = Videos(files, grab, lambda _path: None)
    return {str(f.path): videos.episodes(f) for f in files}


def _groups(grab: GrabMatch, file: VideoFile) -> frozenset[str]:
    """The groups the release of *grab* and its *file* name."""
    named = (_parsed(grab).release_group, _parsed_name(grab, file.path.name).release_group)
    return frozenset(group.casefold() for group in named if group)


def _old_files(
    conn: sqlite3.Connection, grab: GrabMatch, episode_ids: tuple[int, ...]
) -> list[int]:
    if grab.kind == "movie":
        movie = store.get_movie(conn, grab.movie_id) if grab.movie_id is not None else None
        return [movie["file_id"]] if movie is not None and movie["file_id"] is not None else []
    found = {
        e["file_id"]
        for e in (store.get_episode(conn, i) for i in episode_ids)
        if e is not None and e["file_id"] is not None
    }
    return sorted(found)


def _new_files(conn: sqlite3.Connection, grab: GrabMatch, episode_ids: Sequence[int]) -> list[int]:
    """The files that a download a person said is the title's would replace, and they were not told
    of."""
    fetched = state.get_grab(conn, grab.grab_id)
    told = json.loads((fetched["kept_file"] if fetched else None) or "{}").get("replaces", ())
    known = {*told, *namesakes.given_up(conn, films=grab.kind == "movie")}
    return [f for f in _old_files(conn, grab, tuple(episode_ids)) if f not in known]


def _file_row(conn: sqlite3.Connection, grab_kind: str, file_id: int) -> sqlite3.Row | None:
    if grab_kind == "movie":
        return store.get_movie_file(conn, file_id)
    return store.get_episode_file(conn, file_id)


def _file_path(conn: sqlite3.Connection, grab_kind: str, file_id: int) -> str | None:
    """The full path of a file row: its title's folder joined with its relative path."""
    row = _file_row(conn, grab_kind, file_id)
    if row is None:
        return None
    if grab_kind == "movie":
        folder = store.get_title_path(conn, "movie", row["movie_id"])
    else:
        folder = store.get_title_path(conn, "series", row["series_id"])
    if folder is None:
        return None
    return posixpath.join(folder, store.clean_relative_path(row["relative_path"]))


def _named_by_open_step(conn: sqlite3.Connection, grab_kind: str, file_id: int) -> bool:
    """Whether an import still open plans to replace the file."""
    marks = ", ".join("?" for _ in _OPEN)
    return (
        conn.execute(
            "SELECT 1 FROM engine_import_steps s JOIN engine_grabs g ON g.id = s.grab_id"
            f" WHERE s.old_file_id = ? AND g.kind = ? AND s.step IN ({marks}) LIMIT 1",
            (file_id, grab_kind, *_OPEN),
        ).fetchone()
        is not None
    )


def _still_current(conn: sqlite3.Connection, grab_kind: str, file_id: int) -> bool:
    table = "engine_movies" if grab_kind == "movie" else "engine_episodes"
    return (
        conn.execute(f"SELECT 1 FROM {table} WHERE file_id = ?", (file_id,)).fetchone() is not None
    )


def _spared(conn: sqlite3.Connection, grab: GrabMatch, file_id: int) -> str | None:
    """Why the title's file is not to go for what *grab* brings (namesakes.spared), or None. Only
    asked where another title has its name, or the file is marked."""
    row = _file_row(conn, grab.kind, file_id)
    fetched = state.get_grab(conn, grab.grab_id)
    if row is None or fetched is None:
        return None
    if grab.used or row["imported_from_grab_id"] == grab.grab_id:
        return None  # what this import brought, recorded just before it was cut short
    if _other_show_state(row) is not None:
        upgrades, says = fetched["origin"] == "upgrade", _a_person_says(fetched)
        return namesakes.spared(row, upgrades=upgrades, asked=says)
    if grab.namesakes and not fetched["asked"]:
        kind: Kind = "movie" if grab.kind == "movie" else "tv"
        there = rank(kind, file_quality(row)) or 0
        if (rank(kind, file_quality(_file_fields(conn, grab, 0))) or 0) < there:
            return "it is better than what was fetched"
    return None


def _is_another_now(row: sqlite3.Row, path: str) -> bool:
    """Whether the file at *path*, which a person has replaced as another title's, is no more the
    one that person was asked about."""
    asked = _other_show_state(row) in namesakes.NOT_THERE and row["size_bytes"]
    return bool(asked) and os.path.lexists(path) and not namesakes.is_as_known(row, path)


def _weighed(conn: sqlite3.Connection, grab: GrabMatch, file_id: int) -> bool:
    """Whether the import of *grab* was planned with the file there, or brought it itself."""
    row = _file_row(conn, grab.kind, file_id)
    return (row is not None and row["imported_from_grab_id"] == grab.grab_id) or any(
        s["old_file_id"] == file_id for s in _steps(conn, grab.grab_id)
    )


def _near(seconds: float, whole: float) -> bool:
    return abs(seconds - whole) <= _NEAR * whole


def _others_file(conn: sqlite3.Connection, grab: GrabMatch, path: str) -> bool:
    """Whether more than one title of the library has the file at *path* for its own."""
    real = os.path.realpath(path)
    return len({who for who, p in _files_like(conn, grab, path) if os.path.realpath(p) == real}) > 1


def _tvdb_id(row: sqlite3.Row) -> int | None:
    return row["tvdb_id"] if "tvdb_id" in row.keys() else None  # noqa: SIM118


def _listed_for_another(
    conn: sqlite3.Connection, grab: GrabMatch, title: _Title, path: str
) -> bool:
    """Whether Plex lists the file at *path* for a title of other ids. Only asked where another
    show has the show's name."""
    return bool(grab.namesakes) and listed_for_another(
        conn,
        path,
        movie=title.kind == "movie",
        tmdb_id=title.row["tmdb_id"],
        tvdb_id=_tvdb_id(title.row),
    )


def _files_like(
    conn: sqlite3.Connection, grab: GrabMatch, path: str
) -> set[tuple[tuple[str, int], str]]:
    """The current files, of every title, that may be the one at *path* under any name: those of
    its name, or of its size, or of no known size, and all that a show of the grab's name has.
    Whose each is, and its full path."""
    size, name = _size(path) or 0, posixpath.basename(path)
    near = [n.series_id for n in grab.namesakes if n.series_id is not None]
    marks = ", ".join("?" for _ in near)
    found = set()
    for kind, files, titles, owner in (
        ("tv", "engine_episode_files", "engine_episodes", "series_id"),
        ("movie", "engine_movie_files", "engine_movies", "movie_id"),
    ):
        for file_id, title_id in conn.execute(
            f"SELECT f.id, f.{owner} FROM {files} f WHERE f.id IN"
            f" (SELECT file_id FROM {titles}) AND (f.size_bytes IN (0, ?)"
            " OR substr(f.relative_path, -length(?)) = ?"
            + (f" OR f.series_id IN ({marks}))" if kind == "tv" else ")"),
            (size, name, name, *(near if kind == "tv" else ())),
        ).fetchall():
            full = _file_path(conn, kind, file_id)
            if full is not None:
                found.add(((kind, title_id), full))
    return found


def _current_paths(conn: sqlite3.Connection, grab: GrabMatch, path: str = "") -> set[str]:
    """The full paths of every current file of the grab's title, and of any other title's that
    is the one at *path*, by its real place too: a delete must spare them."""
    if grab.kind == "movie":
        ids = conn.execute(
            "SELECT file_id FROM engine_movies WHERE id = ? AND file_id IS NOT NULL",
            (grab.movie_id,),
        ).fetchall()
    else:
        ids = conn.execute(
            "SELECT DISTINCT file_id FROM engine_episodes WHERE series_id = ? AND file_id IS NOT NULL",
            (grab.title_id,),
        ).fetchall()
    paths = {p for r in ids if (p := _file_path(conn, grab.kind, r[0])) is not None}
    if path:
        like = {p for _who, p in _files_like(conn, grab, path)}
        paths |= like | {os.path.realpath(p) for p in like}
    return paths


def _season_folder(conn: sqlite3.Connection, series_id: int, season: int) -> str | None:
    """The folder the season's files already sit in, so a new one joins them."""
    row = conn.execute(
        "SELECT f.relative_path FROM engine_episodes e JOIN engine_episode_files f ON f.id = e.file_id"
        " WHERE e.series_id = ? AND e.season_number = ? ORDER BY f.id DESC LIMIT 1",
        (series_id, season),
    ).fetchone()
    if row is None:
        return None
    parts = row["relative_path"].split("/")
    return parts[0] if len(parts) == 2 else None


def _coverage(
    conn: sqlite3.Connection, grab: GrabMatch, imported: Sequence[VideoFile], look: Videos
) -> Callable[[VideoFile], bool]:
    """Whether the library has what a file of the grab's download holds: the name of one of the
    *imported* files again at about its size, with what that was filed as still on disk in the
    same quality or better."""
    kind: Kind = "movie" if grab.kind == "movie" else "tv"
    # The latest posting imported of each name.
    names: dict[tuple[str, tuple[str, ...]], Revision] = {}
    for one in imported:
        key = (same_name(one), part_numbers(one))
        revision = parse_release(one.path.name, kind).revision
        names[key] = max(names.get(key, revision), revision)
    quality = rank(kind, file_quality(_file_fields(conn, grab, 0))) or 0

    def covered(file: VideoFile) -> bool:
        taken = names.get((same_name(file), part_numbers(file)))
        if taken is None:
            return False
        if kind == "movie":
            held = _old_files(conn, grab, ())
        else:
            ids = look.episodes(file)
            found = [store.get_episode(conn, i) for i in ids]
            held = [e["file_id"] for e in found if e is not None and e["file_id"] is not None]
            if len(held) != len(ids):
                return False
        # The file's own name may say it is better than the release it came in.
        own = parse_release(file.path.name, kind)
        needed = max(quality, rank(kind, own.quality) or 0)
        for file_id in held:
            current = _file_row(conn, grab.kind, file_id)
            path = _file_path(conn, grab.kind, file_id)
            size = None if path is None else _size(path)
            if current is None or size is None or not same_size(file.size, size):
                return False
            if _other_show_state(current) in namesakes.NOT_THERE:
                return False
            from_this = current["imported_from_grab_id"] == grab.grab_id and needed == quality
            revision = Revision(current["revision_real"], current["revision_version"])
            if own.revision > (max(revision, taken) if from_this else revision):
                return False
            if not from_this and not (
                needed and (rank(kind, file_quality(current)) or 0) >= needed
            ):
                return False
        return bool(held)

    return covered


def _parsed(grab: GrabMatch) -> ParsedRelease:
    return _parsed_name(grab, grab.release_title)


def _parsed_name(grab: GrabMatch, name: str) -> ParsedRelease:
    return parse_release(name, "movie" if grab.kind == "movie" else "tv", grab.series_type)


def _file_fields(conn: sqlite3.Connection, grab: GrabMatch, size: int) -> dict[str, Any]:
    """What the store keeps about the file: its size and its quality, as the grab judged it
    (read from the release name when the grab did not keep it)."""
    parsed = _parsed(grab)
    quality = parsed.quality
    fields: dict[str, Any] = {
        "size_bytes": size,
        "quality_source": quality.source.name.lower(),
        "quality_resolution": quality.resolution,
        "quality_modifier": quality.modifier.name.lower(),
        "quality_name": quality.name,
        "revision_version": parsed.revision.version,
        "revision_real": int(parsed.revision.real > 0),
        "dolby_vision": int(parsed.dolby_vision),
        "hdr": int(parsed.hdr),
        "languages": json.dumps(list(parsed.languages)),
        "release_group": parsed.release_group,
        "release_title": grab.release_title,
        "imported_from_grab_id": grab.grab_id,
    }
    row = state.get_grab(conn, grab.grab_id)
    if row is not None and row["quality_name"]:
        fields |= {name: row[name] for name in _GRAB_QUALITY}
    fields["quality_known"] = int(fields["quality_name"] != UNKNOWN.name)
    return fields
