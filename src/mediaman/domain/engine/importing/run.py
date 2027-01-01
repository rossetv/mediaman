"""Import a finished download: plan it, place each file, record it, then delete what it replaced.

Every file's import is written down in engine_import_steps before anything on disk
changes, and moves one step at a time, each committed before the next begins:

    planned -> transferring -> verified -> done

so an import a crash cut short picks up where it stopped. A file that has to be copied
to another disk is not copied here: its step waits at transferring and the import comes
back COPYING with the copies to make; once they are made, resume() is given their
outcomes and carries on from that step. The order keeps the owner's
media safe:

* every file's step is written in one transaction, before any of them runs, and the
  grab is imported only once each of them is recorded;
* the record says on the row of each old file that no episode or movie still has as its current
  one what took its place (``replaced_by``), and only delete_replaced deletes those: once the new
  file is there whole, through delete_tracked_files, within the configured delete folders, and
  only while its root folder is mounted. What cannot go then is tried again with each tidy. Its
  subtitles first take the new file's name, but for those of a file that was another show's,
  which go with it. Where shows share a name, whether it may go is asked again at that moment;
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

A release with nothing to import fails the grab, which blocklists it and grabs the next one
(engine.failures); anything else that stops it holds the grab, and ``ending`` says how that ends
by itself.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import functools
import json
import logging
import os
import posixpath
import re
import secrets
import sqlite3
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from typing import Any

from mediaman.domain.disks import faults, trash
from mediaman.domain.engine import failures, state
from mediaman.domain.engine.clients.base import (
    DownloadClientError,
    DownloadJob,
    JobStatus,
)
from mediaman.domain.engine.decide.profiles import file_quality
from mediaman.domain.engine.decide.reading import season_aside
from mediaman.domain.engine.decide.types import Unit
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
    is_cut_short,
    read_parts,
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
from mediaman.domain.engine.library import namesakes, places, presence, store
from mediaman.domain.engine.problems import CannotFile, CannotFileFor
from mediaman.domain.engine.release.parsed import ParsedRelease, parse_release
from mediaman.domain.engine.release.quality import UNKNOWN, Kind, Revision
from mediaman.domain.engine.release.upgrade import Standing, is_upgrade
from mediaman.domain.eviction.removed import note_removal
from mediaman.domain.library.scanner._sync_library import mark_replaced
from mediaman.domain.library.scanner.removal import listed_for_another
from mediaman.platform.storage import (
    DeletionRefused,
    TrackedFilesResult,
    configured_delete_roots,
    delete_tracked_files,
    unavailable_folder,
)
from mediaman.platform.storage.deletion import _SIDECAR_EXTENSIONS, _extension, _is_sidecar
from mediaman.shared.time import now_iso, parse_iso_utc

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
#: Why a grab is held whose download the client could not move there; shown to people as it is.
FINISH_AWAY = (
    "The library’s disk isn’t connected. NZBGet finishes the download by itself once the disk is"
    " back"
)
#: Why a grab is held whose job the client no longer lists, with no folder of it found either, and
#: one whose finished job and folder went before its import.
MISSING = "the download client no longer lists the download and its folder was not found"
REMOVED_BEFORE_IMPORT = "the download was removed from the download client before it was imported"
#: Why a grab is held whose finished job names no folder, or one that is no path of ours.
NO_FOLDER = "the client gave no folder for the download"
UNUSABLE = "the download's folder is unusable"
#: Why a grab is held whose title has no library folder.
NO_ROOT = "the title has no root folder to import into"
NO_MOVIE = "the grab names no movie"
#: Why a grab is held whose import has raised too often.
IMPORT_RAISES = "Adding it to the library keeps failing"
_PLACED_GONE = "the placed file is gone: "
_CAME_MEANWHILE = "another file of it came in meanwhile"
_NONE_PLANNED = "no file of the download was planned"
_NOT_IMPORTED = " was not imported"
_NO_EPISODES = "the episodes of "
_NO_PLACE = "the folder for "
#: Said of a download nobody will look through, after whose it is; shown to people as it is.
TOO_LARGE = "folder holds too many files, or folders too deep, to look through"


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


class Ending(StrEnum):
    """How a stopped download ends, or goes on, with nobody doing anything."""

    #: The release is bad: it fails at once, and the next one comes.
    FAILS = "fails"
    #: It may come right: it is tried again for ``watcher.PATIENCE_SECONDS``, then its release fails.
    RETRIES = "retries"
    #: So may this, but it says nothing of the release: then it is fetched again, the same or not.
    AGAIN = "again"
    #: The cause is ours and lasts until it is put right: it is tried again, and nothing blamed.
    OURS = "ours"
    #: It waits for room or a disk, and goes on once that is there.
    WAITS = "waits"


#: The endings by how the reason starts. Any other is ``AGAIN``: no release is blocked on a guess.
_ENDINGS = {
    NO_FOLDER: Ending.RETRIES,
    NOT_UNPACKED: Ending.RETRIES,
    UNREAD_RUNTIME: Ending.RETRIES,
    "unpack ": Ending.RETRIES,
    # The next release may be named or numbered otherwise, and fetching this one again changes nothing.
    f"{Failure.TARGET_EXISTS}:": Ending.RETRIES,
    "another file is already at ": Ending.RETRIES,
    "the file at ": Ending.RETRIES,
    "no place in the library for ": Ending.RETRIES,
    _NO_PLACE: Ending.RETRIES,
    f"{Failure.NOT_A_FILE}:": Ending.FAILS,
    NO_MOVIE: Ending.FAILS,
    _NO_EPISODES: Ending.FAILS,
    NO_ROOT: Ending.OURS,
    UNUSABLE: Ending.OURS,
    f"{Failure.PERMISSION_DENIED}:": Ending.OURS,
    f"{Failure.NO_ROOM}:": Ending.WAITS,
    DISK_AWAY: Ending.WAITS,
    FINISH_AWAY: Ending.WAITS,
    "the root folder ": Ending.WAITS,
}
#: What the system answers where mediaman may not write or read, or the disk is full.
_OURS = {errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOSPC, errno.EDQUOT}
#: Which of the causes that may stop every download a reason is of, by how it starts: each has one
#: that ends a download with nothing blamed, but for a job that was lost.
_CAUSES: dict[str, CannotFileFor] = {
    NO_FOLDER: "no_folder",
    UNUSABLE: "no_folder",
    NO_ROOT: "no_folder",
    CANNOT_READ: "no_folder",
    NOT_UNPACKED: "not_unpacked",
    f"{Failure.PERMISSION_DENIED}:": "not_writable",
    f"{Failure.IO_ERROR}:": "not_writable",
    _NO_PLACE: "not_writable",
    "[Errno ": "not_writable",
    **dict.fromkeys(
        (
            IMPORT_RAISES,
            NOT_AT,
            cleanup.SHARED,
            _PLACED_GONE,
            _CAME_MEANWHILE,
            _NONE_PLANNED,
            f"{Failure.VERIFY_FAILED}:",
            f"{Failure.SOURCE_VANISHED}:",
            f"{Failure.TARGET_FOLDER_MISSING}:",
            f"{Failure.IN_USE}:",
            f"{Failure.NEEDS_COPY}:",
            # What NZBGet says where its folder is not found.
            "move ",
            "script ",
        ),
        "not_filed",
    ),
}
#: So many different titles in a row stopped for one cause are no fault of theirs.
TITLES_IN_A_ROW = 3
_ERRNO = re.compile(r"\[Errno (\d+)\]")


def ending(reason: str) -> Ending:
    """How a download stopped for *reason*, as the store keeps it, ends or goes on."""
    said = _ERRNO.search(reason)
    if said and int(said[1]) in _OURS:
        return Ending.OURS
    if said and int(said[1]) == errno.EIO:
        return Ending.AGAIN
    return next((how for start, how in _ENDINGS.items() if reason.startswith(start)), Ending.AGAIN)


def cause(reason: str) -> CannotFileFor | None:
    """Which cause that may stop every download *reason* is of; None for one of this one alone,
    and for a full disk."""
    said = _ERRNO.search(reason)
    if said and int(said[1]) in (errno.ENOSPC, errno.EDQUOT):
        return None
    if reason.endswith(_NOT_IMPORTED):
        return "not_filed"
    return next((what for start, what in _CAUSES.items() if reason.startswith(start)), None)


def cannot_file(conn: sqlite3.Connection) -> CannotFile | None:
    """The one cause for which downloads of ``TITLES_IN_A_ROW`` titles sent since the last import
    were not put in the library; None where there is none. While there is, no release is blamed for
    it."""
    stopped: dict[CannotFileFor, list[sqlite3.Row]] = {}
    for row in conn.execute(
        "SELECT kind, title_id, tracking_id, last_error, created_at FROM engine_grabs"
        " WHERE state IN ('held', 'importing', 'failed') AND last_error IS NOT NULL"
        " AND created_at > COALESCE("
        "(SELECT MAX(state_since) FROM engine_grabs WHERE state = 'imported'), '') ORDER BY id"
    ):
        if what := cause(row["last_error"]):
            stopped.setdefault(what, []).append(row)
    for what, rows in stopped.items():
        if len({(row["kind"], row["title_id"]) for row in rows}) >= TITLES_IN_A_ROW:
            since = parse_iso_utc(min(row["created_at"] for row in rows))
            kinds = tuple(sorted({row["kind"] for row in rows}))
            return CannotFile(what, since, kinds, library_root(conn, rows[-1]["tracking_id"]))
    return None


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
# Files that say nothing against the release while another's runtime is not known.
_UNREAD = _WORTHLESS | {
    Reason.UNKNOWN_RUNTIME,
    Reason.NOT_MAIN,
    Reason.DUPLICATE,
    Reason.PART,
    Reason.DISC,
}
# The most a readable file beside a bad main file ten times its size may be, to be an extra.
_EXTRA_BYTES = 500 * 1024 * 1024
_OPEN = state.IMPORT_STEPS[:-1]
# The store's name for the files of each kind of grab, and their table.
_FILES = {"movie": ("movie", "engine_movie_files"), "tv": ("episode", "engine_episode_files")}

Move = Callable[..., Outcome]
Delete = Callable[..., TrackedFilesResult]


class Result(StrEnum):
    IMPORTED = "imported"
    #: Mediaman did not add this job.
    NOT_OURS = "not_ours"
    #: The grab is not at a state an import starts from, or already finished.
    NOT_READY = "not_ready"
    #: Something stopped it that may pass, or is ours: the grab is held (``ending``).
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
    """Whether the folder of a download that is over may go."""

    #: Nobody has looked yet.
    UNSEEN = "unseen"
    #: It cannot be told now, as a disk is away.
    UNJUDGED = "unjudged"
    #: What was not taken of it is fetched again.
    MAY_GO = "may_go"


@dataclass(frozen=True)
class ImportResult:
    result: Result
    grab_id: int | None = None
    detail: str = ""
    #: Files left out, with why.
    flagged: tuple[Left, ...] = ()
    #: The copies a COPYING import waits for, as (step id, source, target, aside): aside is
    #: where the old file at the target goes just before the copy takes its name, or None.
    copies: tuple[tuple[int, str, str, str | None], ...] = ()

    folder: Folder = Folder.UNSEEN

    @property
    def folder_removable(self) -> bool:
        """Whether the job's folder and history entry may go."""
        return self.folder is Folder.MAY_GO


def _worthless(flagged: Sequence[Left]) -> bool:
    """Whether what a selection left says the release holds no video of its title."""
    bad = [f.file.size for f in flagged if f.reason is Reason.NOT_A_VIDEO]
    small = min(max(bad, default=0) / 10, _EXTRA_BYTES)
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
    """Whether the download's folder or file at *path* is in a library whose disk is away, so that
    what is not found there may be again. Of a folder outside the libraries nothing says that
    mediaman could ever see it, as of the one NZBGet downloads in, or that it will again, as of a
    library's that was moved: to wait for that would be to wait for ever."""
    library = _library_of(path, _libraries(conn))
    return library is not None and not _mounted(conn, library)


def _disk_fault(
    conn: sqlite3.Connection, grab: GrabMatch, local_path: str, flagged: Sequence[Left]
) -> str:
    """What is wrong with the disks a download was looked through on, by which nothing found there
    speaks against its release; "" where they are well."""
    try:
        for left in flagged:
            if left.reason is Reason.UNKNOWN_RUNTIME:
                read_parts(left.file.path)
    except OSError as exc:
        return unreadable_reason(conn, local_path, exc)
    if disk_away(conn, local_path):
        return DISK_AWAY
    title = _title(conn, grab)
    if title is not None and (fault := _root_fault(conn, title.root)):
        return fault
    return "" if _listable(local_path) else f"{NOT_AT}{local_path}"


def _libraries(conn: sqlite3.Connection) -> set[str]:
    return {root["path"] for root in store.list_root_folders(conn)}


def _library_of(path: str, libraries: Collection[str]) -> str | None:
    """Which of the *libraries* has *path* in its incoming folder; None outside them."""
    parts = Path(path).parts
    if cleanup.INCOMING not in parts:
        return None
    library = str(Path(*parts[: parts.index(cleanup.INCOMING)]))
    return library if library in libraries else None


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
    latest = {s["source_path"]: s for s in steps}
    left = [s for s in latest.values() if s["step"] != "done"]
    libraries = _libraries(conn)

    def look(folder: str) -> Judge:
        library = _library_of(folder, libraries)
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
            if root is not None and (fault := _fault(conn, root, seen[root])):
                return fault
            if not around:
                return f"{NOT_AT}{folder}"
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
    # A word of its own tells it from the marker of a mount point below; a full disk goes without.
    with contextlib.suppress(OSError), os.fdopen(fd, "w") as file:
        file.write(secrets.token_hex(8))
    return True


def _mark_seen(root: str) -> None:
    """Mark a root seen holding real content, so it still counts as mounted if emptied."""
    try:
        marked = os.path.isfile(posixpath.join(root, ROOT_MARKER))
        if not marked and presence.look(root).holds:
            _write_marker(root)
    except OSError as exc:
        logger.warning("the root folder %s was not marked: %s", root, exc)


def aside_path(target: str, old_id: int) -> str:
    """Where the old file at *target* waits while the new one takes its name: a place of its own,
    as one replaced before it may still be waiting there."""
    digest = sha256(f"{old_id}:{target}".encode()).hexdigest()[:16]
    return posixpath.join(posixpath.dirname(target), f"{ASIDE_PREFIX}{digest}")


def unfinished_titles(conn: sqlite3.Connection, *, but: str | None = None) -> list[cleanup.Grabbed]:
    """The grabs not finished yet, *but* the one with that tracking id: the folder named as
    one's release may hold its files."""
    rows = conn.execute(
        "SELECT release_title, tracking_id, state FROM engine_grabs"
        " WHERE state NOT IN ('imported', 'failed', 'cancelled') AND tracking_id IS NOT ?",
        (but,),
    ).fetchall()
    return [cleanup.Grabbed(str(r[0]), str(r[1]), str(r[2])) for r in rows]


class Importer:
    """Imports finished downloads. Each call takes its connection from *connect*, so a
    worker thread uses its own; nothing here starts a thread."""

    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        *,
        request_scan: Callable[[str], Any] | None = None,
        note_credits: Callable[[str], Any] | None = None,
        clock: Callable[[], str] = now_iso,
        next_release: failures.NextRelease | None = None,
        read: RuntimeReader = read_runtime,
        move: Move = transfer,
        delete: Delete = delete_tracked_files,
        renamed_alike: Callable[[DownloadJob], int | None] = lambda _job: None,
        playing: Playing | None = None,
        trash_stays: Callable[[], bool] = lambda: False,
    ) -> None:
        """*next_release* grabs the next release for a season or movie whose release turned out
        bad; without it a retry search is queued. *renamed_alike* tells how many videos of a job
        the download client renamed to one name, None when that cannot be told. *playing* reads
        what plays now; without it no import waits for anyone. *trash_stays* sees to it that Plex
        keeps what a scan finds gone; unless it says so, a file replaced on another disk stays."""
        self._renamed_alike = renamed_alike
        self._connect = connect
        self._next_release = next_release
        self._request_scan = request_scan
        self._note_credits = note_credits
        self._clock = clock
        self._read = read
        self._move = move
        self._delete = delete
        self._trash_stays = trash_stays
        self._watching = None if playing is None else Watching(playing, clock)
        # What the plan of each import that waits for someone to stop watching left, by grab.
        self._waiting: dict[int, tuple[Left, ...]] = {}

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
        and so does handing over a grab cancelled with a step still open: its files are not
        read again. Of a grab imported already, or failed, only how long what is left runs is
        noted.
        """
        conn = self._connect()
        grab = _grab_for(conn, job)
        if grab is None:
            return ImportResult(Result.NOT_OURS)
        open_steps = any(s["step"] in _OPEN for s in _steps(conn, grab.grab_id))
        done = ImportResult(Result.IMPORTED, grab.grab_id)
        if grab.state in ("imported", "cancelled", "failed") and open_steps:
            return self._over(conn, grab, self._finish(conn, grab, ()), local_path)
        if grab.state in ("imported", "failed"):
            if grab.state == "failed":
                done = ImportResult(Result.FAILED, grab.grab_id)
            return self._over(conn, grab, done, local_path)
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
                flagged = self._plan_surely(conn, grab, local_path, job)
        except _Hold as hold:
            return self._held(conn, grab.grab_id, str(hold))
        except _Stop as stop:
            return self._stopped(conn, grab.grab_id, str(stop))
        except _NothingToImport as nothing:
            failed = ImportResult(Result.FAILED, grab.grab_id, str(nothing), nothing.flagged)
            # Its lengths first: they may be what lets the next one in.
            failed = self._over(conn, grab, failed, local_path)
            failures.release_failed(
                conn,
                grab.grab_id,
                str(nothing),
                now=self._clock(),
                next_release=self._next_release,
            )
            return failed
        return self._over(conn, grab, self._finish(conn, grab, flagged or ()), local_path)

    def _over(
        self, conn: sqlite3.Connection, grab: GrabMatch, done: ImportResult, local_path: str
    ) -> ImportResult:
        """*done*, with whether the download's folder may go: what was not taken of it is no loss, as
        it can be fetched again. How long what runs as nothing listed does is kept."""
        if done.result not in (Result.IMPORTED, Result.FAILED) or not local_path:
            # Handed over without its job (Path("") would read the working folder).
            return done
        title = _title(conn, grab)
        away = title is not None and not _mounted(conn, title.root)
        try:
            os.scandir(local_path).close()
        except FileNotFoundError:
            pass
        except OSError:
            away = True
        if away:
            logger.info("the folder of %s stays until its disk is back", grab.release_title)
            return dataclasses.replace(done, folder=Folder.UNJUDGED)
        self._keep_lengths(conn, grab, local_path)
        return dataclasses.replace(done, folder=Folder.MAY_GO)

    def _keep_lengths(self, conn: sqlite3.Connection, grab: GrabMatch, local_path: str) -> None:
        """Remember how long each video of the download runs that only the length listed speaks
        against. Where another release runs so too the list is wrong (failures.lift_refusals)."""
        try:
            files = video_files(Path(local_path))
            look = Videos(files, grab, self._read, self._elsewhere(conn, grab, refused=False))
            ran = [
                state.Ran(look.episodes(f), runs, f.size)
                for f in files
                if look.by_length(f) and (runs := look.length(f))
            ]
        except (JobTooLarge, UnsafeJobPath, OSError, _Hold) as exc:
            logger.info("the lengths of %s are not known: %s", grab.release_title, exc)
            return
        if ran:
            state.keep_lengths(conn, grab.grab_id, ran)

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
        """The grabs with an import step still open, or an import that is not over as an old file
        waits to be deleted, as (grab id, tracking id)."""
        rows = self._connect().execute(
            "SELECT DISTINCT g.id, g.tracking_id FROM engine_import_steps s"
            f" JOIN engine_grabs g ON g.id = s.grab_id WHERE s.step IN {_OPEN}"
            " OR (s.step = 'done' AND g.state = 'importing') ORDER BY g.id"
        )
        return [(int(r[0]), str(r[1])) for r in rows]

    def _lately(self, column: str) -> list[str]:
        """The *column* of the steps open or lately moved."""
        since = datetime.fromisoformat(self._clock()) - timedelta(days=SWEEP_DAYS)
        rows = self._connect().execute(
            f"SELECT DISTINCT {column} FROM engine_import_steps WHERE {column} IS NOT NULL"
            f" AND (step IN {_OPEN} OR updated_at >= ?)",
            (since.isoformat(),),
        )
        return [row[0] for row in rows]

    def note_removal(self, path: str, size: int) -> None:
        """Note a file about to go from the library, on the calling thread's connection."""
        note_removal(self._connect(), path, size)

    def sweep_copies(self, older_than: float | None = None) -> None:
        """Remove the copy temp files a crash left, those *older_than* so many seconds or, before
        any copy can run, all of them: until then they take the room their copy needs again."""
        now = datetime.fromisoformat(self._clock()).timestamp()
        folders = {posixpath.dirname(target) for target in self._lately("target_path")}
        for folder in sorted(folders):
            try:
                cleanup.sweep_temp(folder, now, older_than, self.note_removal)
            except FileNotFoundError:
                continue
            except OSError as exc:
                logger.warning("temp files in %s not swept: %s", folder, exc)

    def sweep_leftovers(self) -> None:
        """Delete the old files that waited, and tidy what a crash left in the folders of imports
        still open or whose last step is under SWEEP_DAYS old: copy temp files older than
        cleanup.MIN_TEMP_AGE, and old files moved aside whose import no longer runs."""
        conn = self._connect()
        self.sweep_copies(cleanup.MIN_TEMP_AGE)
        for aside in self._lately("temp_path"):
            if os.path.lexists(aside):
                self._settle_aside(conn, aside)
        self.delete_replaced(conn)

    def _settle_aside(self, conn: sqlite3.Connection, aside: str) -> None:
        """See to an old file moved aside whose import no longer runs. It goes back to its name
        while it is still current (beside it, under a free name, when the name is taken), stays
        where delete_replaced is to delete it, and is deleted where nothing knows of it."""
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
        old = _file_row(conn, grab.kind, step["old_file_id"])
        if old is not None and _still_current(conn, grab.kind, old["id"]):
            _keep_aside(conn, grab.kind, title, old["id"], aside, step["target_path"])
        elif old is None or old["replaced_by"] is None:
            self._unlink(conn, aside, _current_paths(conn, grab))

    # --- how long the same thing runs elsewhere --------------------------------

    def _elsewhere(
        self, conn: sqlite3.Connection, grab: GrabMatch, *, refused: bool = True
    ) -> Elsewhere:
        """How long what *grab* is for runs in the library and, if *refused*, ran in the other
        releases refused for their length. Those may be parts too, so they never speak against a
        longer file in the library, nor where that one cannot be read."""
        library = functools.cache(functools.partial(self._library_length, conn, grab))
        others = functools.cache(lambda: _refused(conn, grab) if refused else [])
        replaced = functools.cache(lambda: namesakes.given_up(conn, films=grab.kind == "movie"))

        def lengths(file: VideoFile, ids: tuple[int, ...]) -> Iterator[float]:
            had = library(ids)
            if had:
                yield had
            elif not set(_old_files(conn, grab, ids)) <= replaced():
                return
            own = (grab.release_title, file.size)
            for release, ran in others():
                if (
                    ran.items == ids
                    and failures.are_independent(grab.kind, own, (release, ran.size))
                    and ran.seconds >= (1 - AGREES) * (had or 0)
                ):
                    yield ran.seconds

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
            row is not None and _other_show_state(row) not in (None, namesakes.DUBBED)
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
            length = None
            if path and _plain_file(path):
                with contextlib.suppress(NotAVideo):
                    # Read once more where it cannot be read, as one of the download is.
                    length = self._read(Path(path)) or self._read(Path(path))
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

    # --- planning -------------------------------------------------------------

    def _plan_surely(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        local_path: str,
        job: DownloadJob,
        *,
        again: bool = True,
    ) -> tuple[Left, ...]:
        """``_plan``, whose word against the release counts only while the disks are there after it,
        and where a file could not be read only when a second look says so too: one on a disk that
        goes for a moment looks like a bad file."""
        try:
            return self._plan(conn, grab, local_path, job)
        except _NothingToImport as nothing:
            if fault := _disk_fault(conn, grab, local_path, nothing.flagged):
                raise _Hold(fault) from None
            if not again or all(f.reason is not Reason.UNKNOWN_RUNTIME for f in nothing.flagged):
                raise
        return self._plan_surely(conn, grab, local_path, job, again=False)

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
            raise _NothingToImport(f"the download’s {TOO_LARGE}", ()) from None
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
        covered = {e for ids in _items(grab, sorted(planned)).values() for e in ids}
        chosen = [
            c
            for c in selection.chosen
            if str(c.file.path) not in planned
            and not (grab.kind == "movie" and planned)
            and not covered.intersection(c.episode_ids)
        ]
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
            raise _NothingToImport(untold, flagged)
        if not chosen:
            if planned:
                left = (Reason.SAMPLE, Reason.EXTRA)
                return tuple(f for f in flagged if f.reason not in left)
            reasons = {f.reason for f in flagged}
            if Reason.UNKNOWN_RUNTIME in reasons and reasons <= _UNREAD:
                raise _NothingToImport(UNREAD_RUNTIME, flagged)
            first = {f.reason: f.detail for f in reversed(flagged)}
            if Reason.OTHER_SHOW in first:
                raise _NothingToImport(f"{state.OTHER_SHOW}{first[Reason.OTHER_SHOW]}", flagged)
            if whose := first.get(Reason.WHOSE) or first.get(Reason.TWICE):
                raise _NothingToImport(f"{state.MAYBE_OTHER_SHOW}{whose}", flagged)
            if _worthless(flagged):
                bad = [f.file.path for f in flagged if f.reason is Reason.NOT_A_VIDEO]
                if any(map(is_cut_short, bad)):
                    raise _NothingToImport(CUT_SHORT, flagged)
                raise _NothingToImport(NOT_A_VIDEO if bad else NO_VIDEO, flagged)
            detail = next((f": {f.detail}" for f in flagged if f.detail), "")
            raise _NothingToImport(f"{NOTHING_TO_IMPORT}{detail}", flagged)
        title = _title(conn, grab)
        if title is None:
            raise _Hold(NO_ROOT)
        if fault := _root_fault(conn, title.root):
            raise _Hold(fault)
        _mark_seen(title.root)
        ids = [c.episode_ids for c in chosen] if grab.kind == "tv" else []
        if store.is_evicted(conn, episode_ids=[e for i in ids for e in i], movie_id=grab.movie_id):
            raise _Stop("the title was evicted")
        parsed = _parsed(grab)
        # (source, target, aside, old file id, size) of each file, all written in one go below.
        plans: list[tuple[str, str, str | None, int | None, int]] = []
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
            aside = aside_path(full, at_target[0]) if at_target else None
            replaces = next(iter(at_target or old), None)
            plans.append((str(one.file.path), full, aside, replaces, one.file.size))
            shared = at_target and (
                _others_file(conn, grab, full) or _listed_for_another(conn, grab, title, full)
            )
            if shared:
                raise _Hold(f"the file at {full} is another title's too")
        _begin_steps(conn, grab.grab_id, plans, self._clock())
        return flagged

    def _untold(
        self,
        grab: GrabMatch,
        job: DownloadJob,
        chosen: Sequence[Chosen],
        flagged: Sequence[Left],
    ) -> str:
        """Why nobody can tell the episode of any video of the download; empty when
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
        """*chosen* as left out, where the title's file there is not to go for it: it is a good one
        that this is no better than, or nothing shows this to be the title's."""
        for file_id in _old_files(conn, grab, ids):
            if not self._may_go_for(conn, grab, file_id):
                return Left(chosen.file, Reason.DUPLICATE, "it is no better than the file there")
        why = self._strange(conn, grab, ids, chosen.seconds)
        if not why and chosen.file.path in selection.unproved:
            why = _nothing_tells(conn, grab, ids)
        why = why or self._runs_unlike(conn, grab, ids, chosen.seconds)
        return Left(chosen.file, Reason.WHOSE, why) if why else None

    def _may_go_for(self, conn: sqlite3.Connection, grab: GrabMatch, file_id: int) -> bool:
        """Whether a file of the title may go for what *grab* brings: it is to be replaced, and not
        for a language this is in too, a person chose the very release, this was sent for in its
        place, or this is better by the title's rules."""
        # Imported here: the search leads back to this module.
        from mediaman.domain.engine.search.context import NoProfile, load_context

        row, fetched = _file_row(conn, grab.kind, file_id), state.get_grab(conn, grab.grab_id)
        if row is None or fetched is None or _a_person_says(fetched):
            return True
        wrong = _other_show_state(row) in namesakes.NOT_THERE
        dubbed = wrong and row["other_show_why"] == namesakes.DUBBED
        if (wrong and not dubbed) or row["imported_from_grab_id"] == grab.grab_id:
            return True
        came = _good_files(conn, grab)
        # Where any of it had no good file, it was sent for that one.
        if (
            not dubbed
            and fetched["origin"] == "upgrade"
            and all(at is not None and at <= fetched["created_at"] for _file, at in came.values())
        ):
            return True
        kind: Kind = "movie" if grab.kind == "movie" else "tv"
        now = datetime.fromisoformat(self._clock())
        try:
            ctx = load_context(conn, Unit(kind, grab.title_id), now)
        except NoProfile:
            return True  # no rules to weigh the two by
        if dubbed:
            return not ctx.merged.is_foreign(_parsed(grab).languages, ctx.original_language)
        parsed, fields = _parsed(grab), _file_fields(conn, grab, 0)
        offered = Standing(
            quality=file_quality(fields),
            revision=Revision(fields["revision_real"], fields["revision_version"]),
            score=ctx.merged.language_score(list(parsed.languages), ctx.original_language),
            sound=ctx.merged.sound(list(parsed.languages), ctx.original_language),
            third=ctx.merged.is_third(list(parsed.languages), ctx.original_language),
            release_group=parsed.release_group,
        )
        return all(
            is_upgrade(ctx.merged, ctx.standings[slot], offered, series_type=ctx.series_type)
            for slot, (file, _at) in came.items()
            if file == file_id and slot in ctx.standings
        )

    def _strange(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        ids: tuple[int, ...],
        seconds: float | None,
    ) -> str | None:
        """Why a video is not to take the place of a file, where its release goes by
        a name the title is not known by, and so was taken by the indexer's id alone: it has to
        run as the title does."""
        if not _old_files(conn, grab, ids) or not _by_id_alone(grab):
            return None
        if _runs_like(grab, seconds, _listed(grab, ids), self._library_length(conn, grab, ids)):
            return None
        runs = f"it runs {round(seconds / 60)} minutes" if seconds else "its length is not known"
        return f"its name says {_parsed(grab).title}, and {runs}"

    def _runs_unlike(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        ids: tuple[int, ...],
        seconds: float | None,
    ) -> str | None:
        """How a video that runs *seconds* differs from the file it would replace;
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
        cancelled = _grab_state(conn, grab.grab_id) in ("cancelled", "failed")
        title = _title(conn, grab)
        held = stopped = ""
        watched = False
        copies: list[tuple[int, str, str, str | None]] = []
        items = _items(grab, [s["source_path"] for s in steps])
        for step in steps:
            try:
                if title is None:
                    raise _Hold(NO_ROOT)
                outcome = (copied or {}).get(step["id"])
                self._run_main(conn, grab, title, step, items, cancelled, outcome)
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
        if self.delete_replaced(conn, grab):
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
        return self._settle(conn, grab, flagged, held=held, stopped=stopped)

    def _run_main(
        self,
        conn: sqlite3.Connection,
        grab: GrabMatch,
        title: _Title,
        step: sqlite3.Row,
        items: dict[str, tuple[int, ...]],
        cancelled: bool,
        copied: Outcome | None = None,
    ) -> None:
        """Take one file's step to done; _Watched is raised while someone may be watching the
        file it replaces. *copied* is the outcome of the copy the step waited for; without one, a file on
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
                raise _Hold(f"{_NO_PLACE}{target} cannot be made: {exc}", fail=True) from None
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
                faults.note(conn, src if outcome.side == "source" else target, outcome)
                # A rename cut short of its step: the step's own file is at the target already.
                if not (
                    outcome.failure is Failure.SOURCE_VANISHED
                    and _plain_file(target)
                    and not _old_file_at(target, aside)
                    and not _is_anothers(conn, grab, step)
                ):
                    # The file may be in place on a disk that went: the step stays open for it.
                    if fault := _root_fault(conn, title.root):
                        raise _Hold(fault)
                    away = not os.path.lexists(src) and disk_away(conn, src)
                    fault = DISK_AWAY if away else f"{outcome.failure}: {outcome.detail}"
                    raise _Hold(fault, fail=True)
            current = self._advance(conn, step_id, "verified")
        if current == "verified":
            if cancelled:
                raise _Stop("the grab was cancelled")
            for file_id in _old_files(conn, grab, episode_ids):
                if grab.namesakes and not _weighed(conn, grab, file_id):
                    raise _Hold(_CAME_MEANWHILE, fail=True)
            self._record(conn, grab, title, step, episode_ids)
            # Before the step ends: one cut short here is announced as it goes on.
            self._announce(conn, title, target)
            self._advance(conn, step_id, "done")
            if aside and os.path.lexists(aside):
                self._settle_aside(conn, aside)

    def _announce(self, conn: sqlite3.Connection, title: _Title, target: str) -> None:
        """Have the library sync read the title again, and Plex scan the new file's folder and
        look for its credits."""
        self._mark_for_reread(conn, title)
        self._scan_folder(target)
        if self._note_credits is not None:
            try:
                self._note_credits(target)
            except sqlite3.Error as exc:
                # The file is recorded already; Plex looks for its credits at night.
                logger.warning("plex credits of %s not noted: %s", target, exc)

    def _scan_folder(self, file: str) -> None:
        """Have Plex scan the folder of *file*, which came or went."""
        if self._request_scan is not None:
            try:
                self._request_scan(posixpath.dirname(file))
            except sqlite3.Error as exc:
                # The library is right already; Plex sees it at its next scan.
                logger.warning("plex scan of %s not planned: %s", file, exc)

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

    def delete_replaced(self, conn: sqlite3.Connection, grab: GrabMatch | None = None) -> bool:
        """Delete the files that new ones took the place of, or only those the files of *grab*
        did; whether someone may be watching any of them. One that cannot go now stays on record,
        and is tried again."""
        watched = False
        for kind, owner in (("movie", "movie_id"), ("tv", "series_id")):
            files = _FILES[kind][1]
            # One of an evicted title is seen to as its last grab's.
            for file_id, tracking in conn.execute(
                "SELECT f.id, coalesce((SELECT tracking_id FROM engine_grabs WHERE kind = ?1"
                f" AND title_id = f.{owner} AND id = n.imported_from_grab_id),"
                " (SELECT tracking_id FROM engine_grabs WHERE kind = ?1"
                f" AND title_id = f.{owner} ORDER BY id DESC LIMIT 1))"
                f" FROM {files} f LEFT JOIN {files} n ON n.id = f.replaced_by"
                " WHERE f.replaced_by IS NOT NULL"
                " AND (?2 IS NULL OR n.imported_from_grab_id = ?2)"
                " AND NOT EXISTS (SELECT 1 FROM engine_parted_files p"
                " WHERE p.kind = ?3 AND p.file_id = f.id)",
                (kind, grab and grab.grab_id, _FILES[kind][0]),
            ).fetchall():
                by = grab or _grab_for(conn, _tracking(tracking))
                try:
                    if by is not None and by.kind == kind:
                        self._delete_old(conn, by, file_id)
                except _Watched:
                    watched = True
        return watched

    def _delete_old(self, conn: sqlite3.Connection, grab: GrabMatch, old_id: int) -> None:
        """Delete one replaced file from disk, then its row, unless it is to wait. Raises _Watched
        while someone may be watching it."""
        kind, title = grab.kind, _title(conn, grab)
        row, path = _file_row(conn, kind, old_id), _file_path(conn, kind, old_id)
        if row is None or path is None or title is None or row["replaced_by"] is None:
            return
        new = _file_row(conn, kind, row["replaced_by"])
        target = None if new is None else _file_path(conn, kind, new["id"])
        aside = posixpath.basename(path).startswith(ASIDE_PREFIX)
        if _still_current(conn, kind, old_id):
            with state.own_transaction(conn):
                conn.execute(
                    f"UPDATE {_FILES[kind][1]} SET replaced_by = NULL WHERE id = ?", (old_id,)
                )
            if aside and target and os.path.lexists(path):
                _keep_aside(conn, kind, title, old_id, path, target)
            return
        at = places.root_of_file(conn, _FILES[kind][0], old_id)
        if (
            at is None
            or not _mounted(conn, at.path)
            or unavailable_folder(path, [at.path]) is not None
        ):
            logger.warning("old file %s kept for now: its root folder is not mounted", path)
            return
        to = None if new is None else places.root_of_file(conn, _FILES[kind][0], new["id"])
        elsewhere = to is not None and _other_disk(at, to)
        if new is not None and target and _size(target) != new["size_bytes"]:
            logger.warning("old file %s kept for now: the new one is not whole", path)
            return
        if _is_being_placed(conn, path):
            return
        everything = tuple(e.id for e in grab.episodes)
        ids = tuple(i for i in everything if new and _old_files(conn, grab, (i,)) == [new["id"]])
        # One moved aside is played by the name it had.
        named = target if aside and target else path
        if self._is_watched(conn, grab, title, ids or everything, [named]) is not False:
            raise _Watched
        protected = _current_paths(conn, grab, path)
        if not aside and _listed_for_another(conn, grab, title, path):
            logger.warning("old file %s kept: the library has it for another title", path)
            protected.add(path)
        # A title's current file is never deleted, by whatever name or letter case it is known here.
        if not _is_at(path, *protected):
            # With Plex emptying its trash by itself, losing the file of one disk can drop the
            # whole title and its history.
            if elsewhere and not self._trash_stays():
                logger.warning("old file %s kept for now: Plex may drop its title with it", path)
                return
            if target:
                # What goes with another show's file is of that show: it goes with it.
                others = (
                    _other_show_state(row) in namesakes.NOT_THERE
                    and row["other_show_why"] != namesakes.DUBBED
                )
                if aside and others:
                    _move_sidecars(target, path)
                elif not (aside or others):
                    _move_sidecars(path, target)
                try:
                    # A power cut must not find the old file gone and the new one not written.
                    sync_placed(target)
                except OSError as exc:
                    logger.warning(
                        "old file %s kept for now, the new one is not synced: %s", path, exc
                    )
                    return
            if not self._unlink(conn, path, protected):
                return
            if elsewhere:
                if target:
                    _expect_in_trash(conn, path, target)
                self._scan_folder(path)
        with contextlib.suppress(ValueError):  # it came to be current, or is to be replaced again
            store.remove_file(conn, _FILES[kind][0], old_id)

    def _unlink(self, conn: sqlite3.Connection, path: str, protected: Collection[str]) -> bool:
        """Delete an old file with its subtitles, from inside the delete folders; whether it is
        gone."""
        try:
            done = self._delete(
                [{"path": path, "size": 0}],
                allowed_roots=configured_delete_roots(),
                protected_paths=protected,
                note=functools.partial(note_removal, conn),
            )
        except DeletionRefused as exc:
            logger.warning("old file %s kept: %s", path, exc)
            return False
        if done.failed:
            logger.warning("old file %s kept: %s", path, done.failed)
        return not done.failed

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
            # Gone with its disk, it is recorded once that is back.
            if fault := _root_fault(conn, title.root):
                raise _Hold(fault) from None
            raise _Hold(f"{_PLACED_GONE}{exc}", fail=True) from None
        if step["size_bytes"] not in (None, size):
            # Its disk went before all of it was written: the old file is not to go for this.
            raise _Hold(f"{Failure.VERIFY_FAILED}: {target} is not whole", fail=True)
        relative = posixpath.relpath(target, posixpath.join(title.root, title.row["path"]))
        fields = _file_fields(conn, grab, size)
        if title.root_id != title.row["root_folder_id"]:
            fields["root_folder_id"] = title.root_id
        if step["temp_path"] and os.path.lexists(step["temp_path"]):
            _point_at(conn, grab.kind, title, step["old_file_id"], step["temp_path"])
        old = {*_old_files(conn, grab, episode_ids), step["old_file_id"]} - {None}
        try:
            if grab.kind == "movie":
                if grab.movie_id is None:
                    raise _Hold(NO_MOVIE, fail=True)
                store.record_movie_file(
                    conn, grab.movie_id, relative, self._clock(), old=old, **fields
                )
            else:
                if not episode_ids:
                    raise _Hold(f"{_NO_EPISODES}{target} cannot be told", fail=True)
                store.record_episode_file(
                    conn, episode_ids, relative, self._clock(), old=old, **fields
                )
        except store.TitleEvicted as exc:
            raise _Stop(str(exc)) from None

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
        file's place since then stays (_is_anothers). A new file found cut short since it was
        placed is deleted, as it would keep every other one from its place. Where the new file
        cannot go back, as its download is gone, a *stopped* import deletes it, and otherwise the
        step stays open, so that the file is not forgotten. An old file of a title evicted
        meanwhile is deleted instead: the eviction no longer tracks it, so put back it would
        stay for good."""
        reached = _step_now(conn, step["id"])
        if reached == "done":
            return
        src, target, aside = step["source_path"], step["target_path"], step["temp_path"]
        try:
            # Only a step that got to its transfer can have put a file at the target.
            placed = _plain_file(target) and not _old_file_at(target, aside)
            # It was whole there once, so a shorter one by its name is what is left of it.
            cut = reached == "verified" and placed and _is_shorter(target, step["size_bytes"])
            if (
                reached in ("transferring", "verified")
                and placed
                and not _is_anothers(conn, grab, step, cut=cut)
            ):
                goes = cut or (os.path.lexists(src) and same_content(src, target))
                if not goes and not os.path.lexists(src):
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
        old_id, title = step["old_file_id"], _title(conn, grab)
        hidden = bool(aside) and os.path.lexists(aside)
        evicted = (
            old_id is not None
            and not _still_current(conn, grab.kind, old_id)
            and store.is_evicted(conn, episode_ids=items.get(src, ()), movie_id=grab.movie_id)
        )
        if evicted:
            if hidden and title is not None:
                _point_at(conn, grab.kind, title, old_id, aside)
            store.let_go(conn, _FILES[grab.kind][0], old_id, step["id"])
        self._fail(conn, step, error)
        if evicted:
            with contextlib.suppress(_Watched):
                self._delete_old(conn, grab, old_id)
        if hidden:
            self._settle_aside(conn, aside)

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
        return ImportResult(Result.IMPORTED, grab_id, flagged=tuple(flagged))

    def _held(self, conn: sqlite3.Connection, grab_id: int, detail: str) -> ImportResult:
        if ending(detail) is Ending.FAILS:
            failures.release_failed(
                conn, grab_id, detail, now=self._clock(), next_release=self._next_release
            )
            return ImportResult(Result.FAILED, grab_id, detail)
        failures.hold(conn, grab_id, detail, now=self._clock())
        return ImportResult(Result.HELD, grab_id, detail)

    def _stopped(self, conn: sqlite3.Connection, grab_id: int, detail: str) -> ImportResult:
        now = self._clock()
        _move_grab(conn, grab_id, "held", now, detail)
        _move_grab(conn, grab_id, "cancelled", now, detail)
        return ImportResult(Result.STOPPED, grab_id, detail)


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


def _refused(conn: sqlite3.Connection, grab: GrabMatch) -> list[tuple[str, state.Ran]]:
    """The videos of the title that were refused for their length alone, each with its release. None
    where another title has the name, as it would not show which of them it is."""
    if grab.namesakes:
        return []
    return [
        (release, ran)
        for _, release, videos in state.kept_lengths(conn, grab.kind, grab.title_id)
        for ran in videos
    ]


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
    latest = {s["source_path"]: s["step"] for s in _steps(conn, grab_id)}
    return state.IMPORT_FAILED in latest.values()


def _steps(conn: sqlite3.Connection, grab_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM engine_import_steps WHERE grab_id = ? ORDER BY id", (grab_id,)
    ).fetchall()


def _not_imported(conn: sqlite3.Connection, grab_id: int) -> str:
    """Why the grab is not imported yet, or "" once every file of it is recorded: the
    folder of a grab marked imported may be deleted, with any file still in it."""
    latest = {s["source_path"]: s for s in _steps(conn, grab_id)}
    if not latest:
        return _NONE_PLANNED
    left = [latest[src] for src in sorted(latest) if latest[src]["step"] != "done"]
    return str(left[0]["error"] or f"{left[0]['source_path']}{_NOT_IMPORTED}") if left else ""


def _keep_aside(
    conn: sqlite3.Connection, grab_kind: str, title: _Title, file_id: int, aside: str, target: str
) -> None:
    """Bring an old file moved aside that still holds an episode back into sight, under its name
    or, where a new file took that, a free one beside it, and point its row there."""
    stem, ext = posixpath.splitext(target)
    kept, number = target, 2
    # rename replaces silently, so the name is checked just before.
    while os.path.lexists(kept):
        kept, number = f"{stem} ({number}){ext}", number + 1
    try:
        os.rename(aside, kept)
    except OSError as exc:
        logger.warning("old file %s still in use kept aside: %s", aside, exc)
        return
    _point_at(conn, grab_kind, title, file_id, kept)


def _point_at(
    conn: sqlite3.Connection, grab_kind: str, title: _Title, file_id: int, path: str
) -> None:
    """Have the row of a file of *title* say that it is at *path* now."""
    relative = posixpath.relpath(path, posixpath.join(title.root, title.row["path"]))
    with state.own_transaction(conn):
        conn.execute(
            f"UPDATE {_FILES[grab_kind][1]} SET relative_path = ? WHERE id = ?",
            (relative, file_id),
        )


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
            # Across disks it is copied, and the original goes with the old video.
            failed = exc.errno != errno.EXDEV or isinstance(
                transfer(sidecar, moved, keep_source=True), Failed
            )
            if failed:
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
    plans: Sequence[tuple[str, str, str | None, int | None, int]],
    now: str,
) -> None:
    """Write every file's step in one transaction: a crash part-way would leave a file of the
    download out of the import for good."""
    with state.own_transaction(conn):
        for source, target, aside, old, size in plans:
            row = (grab_id, source, aside, target, old)
            # Those of a try before that went no further say nothing this does not.
            conn.execute(
                "DELETE FROM engine_import_steps WHERE grab_id = ? AND source_path = ?"
                " AND temp_path IS ? AND target_path IS ? AND old_file_id IS ? AND step = 'failed'",
                row,
            )
            conn.execute(
                "INSERT INTO engine_import_steps (grab_id, source_path, temp_path, target_path,"
                " old_file_id, size_bytes, step, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'planned', ?)",
                (*row, size, now),
            )


def _is_at(path: str | None, *targets: str) -> bool:
    """Whether the file at *path* is one of those at *targets*: the same name, or on a share that
    ignores letter case, a name that differs only by case."""
    if path is None or path in targets:
        return path is not None
    for target in targets:
        with contextlib.suppress(OSError):
            if os.path.samefile(path, target):
                return True
    return False


def _is_being_placed(conn: sqlite3.Connection, path: str, *, but: int | None = None) -> bool:
    """Whether an import under way, *but* that of one grab, puts its file at *path*: until it is
    recorded nothing else says whose it is."""
    sql = (
        "SELECT 1 FROM engine_import_steps WHERE lower(target_path) = lower(?)"
        f" AND grab_id IS NOT ? AND step IN {_OPEN}"
    )
    return conn.execute(sql, (path, but)).fetchone() is not None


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


def _is_shorter(path: str, size: int | None) -> bool:
    now = _size(path)
    return size is not None and now is not None and now < size


def _is_anothers(
    conn: sqlite3.Connection, grab: GrabMatch, step: sqlite3.Row, *, cut: bool = False
) -> bool:
    """Whether the file at the target of a stopped *step* is not its own to take back: a title has
    it as its current file, but for the one the step was to replace, whose name it took; another
    import still open is putting one there; or it is not of the size the step's is, unless the
    step's own was *cut* short."""
    target, size = step["target_path"], step["size_bytes"]
    if not cut and size is not None and _size(target) != size:
        return True
    if _is_being_placed(conn, target, but=grab.grab_id):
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


def _same_file(src: str, target: str) -> bool:
    try:
        return _plain_file(target) and same_content(src, target)
    except OSError:
        return False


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
            # A good file but for its language, until it is being replaced.
            or (
                row["other_show_why"] == namesakes.DUBBED
                and _other_show_state(row) not in namesakes.NOT_THERE
            )
        )
        for row in rows
    ):
        return None
    noun = "film" if grab.kind == "movie" else "episode"
    likeliest = _likeliest(grab).label
    return f"{failures.NOTHING_TELLS}{likeliest}, and the {noun}{failures.HAS_A_FILE}"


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
    """The grab's title with the root folder the grab's files go to: the grab's own, else the
    title's, else its library's. None without one."""
    kind, table = (
        ("movie", "engine_movies") if grab.kind == "movie" else ("series", "engine_series")
    )
    title_id = grab.movie_id if grab.kind == "movie" else grab.title_id
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (title_id,)).fetchone()
    if row is None:
        return None
    root = places.root_of_grab(conn, grab.grab_id)
    if root is not None:
        return _Title(kind, row, root.id, root.path)
    if row["path"] is not None or row["plex_library_id"] is None:
        return None
    found = conn.execute(
        "SELECT r.id, r.path FROM engine_library_settings l"
        " JOIN engine_root_folders r ON r.id = l.root_folder_id WHERE l.plex_library_id = ?",
        (row["plex_library_id"],),
    ).fetchone()
    return None if found is None else _Title(kind, row, found["id"], found["path"])


def _items(grab: GrabMatch, sources: Sequence[str]) -> dict[str, tuple[int, ...]]:
    """The episodes each planned file holds, told again from the file names alone, since a
    file already moved can no longer be read."""
    files = [VideoFile(Path(s), posixpath.basename(s), 0) for s in sources]
    videos = Videos(files, grab, lambda _path: None)
    return {str(f.path): videos.episodes(f) for f in files}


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


def _file_row(conn: sqlite3.Connection, grab_kind: str, file_id: int) -> sqlite3.Row | None:
    if grab_kind == "movie":
        return store.get_movie_file(conn, file_id)
    return store.get_episode_file(conn, file_id)


def _file_path(conn: sqlite3.Connection, grab_kind: str, file_id: int) -> str | None:
    """The full path of a file row, on the disk it is on."""
    row = _file_row(conn, grab_kind, file_id)
    if row is None:
        return None
    store.clean_relative_path(row["relative_path"])  # one that leaves its folder is refused
    return places.file_path(conn, _FILES[grab_kind][0], file_id)


def _other_disk(one: places.Root, other: places.Root) -> bool:
    return one.id != other.id and (one.disk_id is None or one.disk_id != other.disk_id)


def _still_current(conn: sqlite3.Connection, grab_kind: str, file_id: int) -> bool:
    table = "engine_movies" if grab_kind == "movie" else "engine_episodes"
    return (
        conn.execute(f"SELECT 1 FROM {table} WHERE file_id = ?", (file_id,)).fetchone() is not None
    )


def _good_files(conn: sqlite3.Connection, grab: GrabMatch) -> dict[int, tuple[int, str | None]]:
    """The file of each of what *grab* is for, by the episode or film, and when it came: 0 and None
    for one without, or with one that is to be replaced."""
    found: dict[int, tuple[int, str | None]] = {}
    for slot in state.grab_slots(conn, grab.grab_id):
        item = (store.get_movie if grab.kind == "movie" else store.get_episode)(conn, slot)
        file_id = None if item is None else item["file_id"]
        row = None if file_id is None else _file_row(conn, grab.kind, file_id)
        if row is None or _other_show_state(row) in namesakes.NOT_THERE:
            found[slot] = (0, None)
        else:
            found[slot] = (row["id"], row["added_at"])
    return found


def _weighed(conn: sqlite3.Connection, grab: GrabMatch, file_id: int) -> bool:
    """Whether the import of *grab* was planned with the file there, or brought it itself. A step
    names the first it replaces; any other of them was there as the import began."""
    row, fetched = _file_row(conn, grab.kind, file_id), state.get_grab(conn, grab.grab_id)
    if row is None or fetched is None:
        return False
    named = {s["old_file_id"] for s in _steps(conn, grab.grab_id)}
    return (
        row["imported_from_grab_id"] == grab.grab_id
        or file_id in named
        or (named != {None} and row["added_at"] <= fetched["state_since"])
    )


def _near(seconds: float, whole: float) -> bool:
    return abs(seconds - whole) <= _NEAR * whole


def _others_file(conn: sqlite3.Connection, grab: GrabMatch, path: str) -> bool:
    """Whether more than one title of the library has the file at *path* for its own."""
    real = os.path.realpath(path)
    return len({who for who, p in _files_like(conn, grab, path) if os.path.realpath(p) == real}) > 1


def _tvdb_id(row: sqlite3.Row) -> int | None:
    return row["tvdb_id"] if "tvdb_id" in row.keys() else None  # noqa: SIM118


def _expect_in_trash(conn: sqlite3.Connection, old: str, new: str) -> None:
    """Have Plex's trash wait until each film or episode it lists at *old* shows *new*."""
    listed = conn.execute(
        "SELECT plex_library_id, plex_rating_key FROM media_items"
        " WHERE media_type = 'movie' AND file_path IN (:old, :new)"
        " UNION SELECT m.plex_library_id, json_extract(e.value, '$.key')"
        " FROM media_items m, json_each(m.episode_keys) e"
        " WHERE json_extract(e.value, '$.path') IN (:old, :new)",
        {"old": old, "new": new},
    ).fetchall()
    for section, key in listed:
        trash.expect(conn, str(section), str(key), new)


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
