"""What each running download has still to write, and on which disk, measured from its files.

The download client's folder for a category is normally inside the title's library: there the
client itself fills the disk, unpacking or moving a finished download into that folder, and the
import is a rename. Where that folder is on another mount the import copies: the download then
passes through one disk and stays on the other. Archives are only ever passing, wherever they
lie: what is unpacked from them is written anew.

Every figure is worked out from the database and the files when it is asked for, and none is
kept. Titles are evicted by them, so whatever is written, moved or recorded while they are read,
and whatever cannot be seen, may make them ask for too little room, never for too much. Read free
space first.
"""

from __future__ import annotations

import contextlib
import logging
import os
import posixpath
import re
import shutil
import sqlite3
import stat
import threading
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import NamedTuple

from mediaman.domain.engine.api import NO_ROOM, DiskUse, OldFile, Way
from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadClient,
    DownloadClientError,
    DownloadJob,
    JobStatus,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.cleanup import INCOMING
from mediaman.domain.engine.importing.run import (
    FINISH_AWAY,
    _old_file_at,
    is_not_placed,
    waits_for_disk,
)
from mediaman.domain.engine.importing.select import _ARCHIVE
from mediaman.domain.engine.importing.transfer import ROOM_MARGIN, TEMP_PREFIX
from mediaman.domain.engine.importing.watcher import _PAST_TRANSFER, NOT_FINISHED
from mediaman.domain.engine.library import presence
from mediaman.domain.engine.live.reads import _ACTIVE, _ACTIVE_MARKS
from mediaman.domain.engine.reasons import plain_reason
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.platform.storage.disk_usage import is_same_disk
from mediaman.platform.storage.mounts import same_mount, same_source
from mediaman.shared.time import now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

# What st_blocks counts in, whatever the filesystem's own block size is.
_BLOCK = 512
# What the client deletes once a download is repaired.
_REPAIR = re.compile(r"\.(?:par2|sfv)$", re.IGNORECASE)
# One each for the process, so that a disk that hangs is waited for once and not by every call,
# and keeps one thread and not one for each try.
_root_reads: DiskReads[str] = DiskReads(16)
_inter_reads: DiskReads[bool] = DiskReads(16)
_temp_reads: DiskReads[int] = DiskReads(4, keeps=False)
_way_reads: DiskReads[tuple[Way, ...]] = DiskReads(16, keeps=False)
_part_reads: DiskReads[dict[str, int]] = DiskReads(16, keeps=False)
_use_reads: DiskReads[bool] = DiskReads(32, keeps=False)
_moves: DiskReads[bool] = DiskReads(16, keeps=False)
#: Held while downloads are measured: a read found under way is then one that hangs, never one
#: another caller began before this one read the free space.
_measuring = threading.Lock()
#: A replacement paused for this long is no longer counted on to give its old file's space back.
_PAUSED_LONG = timedelta(days=3)

# A grab and the latest step of each of its files.
_Look = tuple[sqlite3.Row, list[sqlite3.Row]]


class _Files(NamedTuple):
    """The bytes on disk in a folder: archives and repair files, which go once unpacked, and
    everything else."""

    kept: int = 0
    going: int = 0


class ClientFolders(NamedTuple):
    """Where the download client writes: finished downloads by category, and those on their way
    in ``inter``, as seen here ("" when it writes them straight into the category's folder)."""

    categories: Sequence[ClientCategory]
    inter: str
    #: Whether ``inter`` is on the disk of each library root, by its path; None where unknown.
    inter_on: Mapping[str, bool | None]
    #: Whether mediaman sees ``inter``; where not, the size of its disk and what is free there,
    #: as the client tells them.
    seen: bool | None = False
    told: tuple[int, int] | None = None


def read_client(
    client: DownloadClient, mapper: PathMapper, roots: Iterable[str]
) -> ClientFolders | None:
    """The client's folders; None when it does not answer."""
    try:
        categories, remote = client.categories(), client.inter_dir()
        inter = mapper.map(remote) if remote else ""
        seen = _inter_reads.read(inter, _is_seen) if inter else False
        told = client.inter_disk() if inter and not seen else None
    except (DownloadClientError, ValueError) as exc:
        logger.warning("download client folders not read: %s", exc)
        return None
    on: dict[str, bool | None] = {}
    for root in roots if inter else ():
        on[root] = None
        if told is not None or seen:
            on[root] = _inter_reads.read(
                root,
                lambda lib: is_same_disk(*told, *_usage(lib)) if told else _same_disk(inter, lib),
            )
    return ClientFolders(categories, inter, on, seen, told)


def _is_seen(folder: str) -> bool:
    """Whether mediaman sees *folder*. Raises OSError where its disk fails, which is no word on it."""
    try:
        return stat.S_ISDIR(os.stat(folder).st_mode)
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return False


def temp_room(client: ClientFolders | None, jobs: Mapping[str, DownloadJob]) -> int | None:
    """What is free on the disk the client downloads to before it finishes a download elsewhere,
    less what is still to come there of those it has begun: it writes one at a time, and one that
    is finished goes from there. None where a library is on that disk, or nothing tells; 0 where
    it does not answer."""
    if client is None or not client.inter or any(client.inter_on.values()):
        return None
    if client.seen is None and client.told is None:
        return 0
    if not client.seen and client.told is None:
        return None

    def read(inter: str) -> int:
        free = client.told[1] if client.told else free_on(inter)
        return free - sum(max(j.remaining_bytes, 0) for j in jobs.values() if _begun(client, j))

    return _temp_reads.read(client.inter, read) or 0


def way_in(
    conn: sqlite3.Connection,
    client: ClientFolders | None,
    mapper: PathMapper,
    root: str,
    category: str,
) -> tuple[Way, ...] | None:
    """``Engine.way_in``, for a download the client finishes in its folder for *category*."""
    if client is None:
        return None
    libraries = library_disks(conn)
    return _way_reads.read(
        f"{root}\0{category}", lambda _: _way(client, mapper, root, category, libraries)
    )


def _way(
    client: ClientFolders,
    mapper: PathMapper,
    root: str,
    category: str,
    libraries: Mapping[str, str],
) -> tuple[Way, ...]:
    try:
        dest = next(mapper.map(c.dest_dir) for c in client.categories if c.name == category)
    except (StopIteration, ValueError):
        raise OSError("the download client's folder is not known") from None
    if not _in_sight(dest):
        raise FileNotFoundError("the download client's folder is not in sight")
    home, at = libraries.get(root, root), _library_on(_nearest(dest), libraries)
    copied = not same_mount(_nearest(dest), root)
    ends = [home, at] if at else [home]
    there = [lib for lib in dict.fromkeys([*ends, *client.inter_on]) if lib in libraries.values()]

    def way(lib: str, *, archives: bool, unsure: bool = False) -> Way:
        # It is unpacked beside its archives, then copied beside what was unpacked.
        times = max(archives + (lib == at), (lib == home) + (copied and lib == at))
        margin = ROOM_MARGIN if copied and lib == home else 0
        return Way(root if lib == home else lib, times, margin, lib != home, unsure)

    on: Mapping[str, bool | None] = client.inter_on if client.inter else {at or "": True}
    found = [way(lib, archives=on.get(lib) is True) for lib in there]
    found = [one for one in found if one.times]
    found += [way(lib, archives=True, unsure=True) for lib in there if on.get(lib, False) is None]
    if at is None:
        folder = _nearest(dest)
        beside = not client.inter or (bool(client.seen) and _same_disk(client.inter, folder))
        found.append(Way(folder, 1 + beside, passing=True, apart=True))
    return tuple(found)


def _begun(client: ClientFolders, job: DownloadJob) -> bool:
    """Whether the client has begun to write *job*. What it reports leaves out repair files it
    has paused, so of one that waits it tells only where its files cannot be seen."""
    if job.status not in (JobStatus.QUEUED, JobStatus.PAUSED):
        return True
    if client.inter and os.path.isdir(client.inter):
        return any(_under_way(client.inter, job) or ())
    return job.remaining_bytes < job.total_bytes


def _usage(folder: str) -> tuple[int, int]:
    """The size of the disk *folder* is on, and what is free there."""
    usage = shutil.disk_usage(folder)
    return usage.total, usage.free


def free_on(folder: str) -> int:
    """What is free on the disk of *folder*, for one that is not root to use."""
    room = os.statvfs(folder)
    return int(room.f_bavail * room.f_frsize)


def _same_disk(folder: str, other: str) -> bool:
    """Whether both are on one disk: two of one size may have as much free by chance."""
    return is_same_disk(*_usage(folder), *_usage(other)) and same_source(folder, other)


def still_to_write(
    conn: sqlite3.Connection,
    jobs: Mapping[str, DownloadJob],
    folders: Callable[[], ClientFolders | None],
    mapper: PathMapper,
    now: datetime | None = None,
) -> dict[str, tuple[DiskUse, ...] | None]:
    """By tracking id, what each active download still does to each disk; None where that
    cannot be told, and nothing where it has nothing to do. One that moved on while it was looked
    at is left out.

    *jobs* are the client's by tracking id, and *folders* where it writes, None when it does not
    answer; it is asked only when a download not yet being imported needs it."""
    now = now or now_utc()
    libraries = library_disks(conn)
    roots = conn.execute("SELECT path FROM engine_root_folders").fetchall()
    unseen = frozenset(root for (root,) in roots if root not in libraries)
    every = _looks(conn)
    # All of it is here, and nothing imports it by itself.
    stuck = {ref for ref, (g, _) in every.items() if is_not_placed(g["state"], g["last_error"])}
    looks = {ref: look for ref, look in every.items() if ref not in stuck}
    client = folders() if any(not steps for _, steps in looks.values()) else None
    olds = _old_files(conn)
    found: dict[str, tuple[DiskUse, ...] | None] = dict.fromkeys(looks)
    found.update(dict.fromkeys(stuck, ()))
    # Those of one library and category are read together: a disk that hangs keeps one thread,
    # and the others' are read all the same.
    groups: dict[str, list[tuple[str, Callable[[], tuple[DiskUse, ...]]]]] = defaultdict(list)

    def measure(group: str) -> bool:
        for ref, uses in groups[group]:
            with contextlib.suppress(OSError):
                read[ref] = uses()
        return True

    with _measuring:
        # Before the targets: a copy that ends in between then has its target.
        parts = _parts(looks.values())
        for ref, (grab, steps) in looks.items():
            root = grab["root"]
            job = jobs.get(ref) or _to_unpack_again(grab, steps)
            old = [] if _stays(grab) or _long_paused(grab, job, now) else olds[grab["id"]]
            if root in unseen:
                old = []
            uses = (
                partial(_import_uses, grab, steps, parts, libraries, unseen)
                if steps
                else partial(_client_uses, grab, job, client, mapper, libraries, unseen)
            )
            groups[f"{root}\0{job.category if job else ''}\0{bool(steps)}"].append(
                (ref, partial(_replacing, uses, old, root, steps))
            )
        read: dict[str, tuple[DiskUse, ...]] = {}
        _use_reads.read_all(groups, measure)
        found.update(read.copy())
    _take_off_parts(looks, found, parts)
    after = _looks(conn)
    return {ref: uses for ref, uses in found.items() if after.get(ref) == every[ref]}


def _none_on(unseen: Collection[str], folder: str) -> None:
    """Raise OSError where *folder* is in one of the library folders not seen now: what is there
    cannot be told, and a disk that hangs is not to be asked."""
    if any(f"{folder}/".startswith(f"{root.rstrip('/')}/") for root in unseen):
        raise OSError("it is on a disk that is away")


def _to_unpack_again(grab: sqlite3.Row, steps: Sequence[sqlite3.Row]) -> DownloadJob | None:
    """The client's job of a download held as the client had no room to unpack or move it: it
    has all of it, and does that again once there is room."""
    if steps or grab["state"] != "held" or not grab["client_job_id"]:
        return None
    if grab["last_error"] != FINISH_AWAY and plain_reason(grab["last_error"] or "") != NO_ROOM:
        return None
    size = int(grab["size_bytes"] or 0)
    return DownloadJob(
        client_id=grab["client_job_id"], tracking_id=grab["tracking_id"],
        name=str(grab["release_title"] or ""), status=JobStatus.WARNING, category="",
        total_bytes=size, remaining_bytes=0, in_history=True,
    )  # fmt: skip


def _long_paused(grab: sqlite3.Row, job: DownloadJob | None, now: datetime) -> bool:
    """Whether the download is paused and has been where it is for days: it may never finish."""
    if job is None or not (job.status is JobStatus.PAUSED or job.client_paused):
        return False
    since = parse_iso_utc(grab["state_since"])
    return since is None or now - since > _PAUSED_LONG


def _old_files(conn: sqlite3.Connection) -> dict[int, list[tuple[str, bool]]]:
    """By grab, the path of each current file of what it brings that is not its own, and whether
    it holds an episode the grab does not bring; and of each file it replaced that is still to go."""
    found: dict[int, list[tuple[str, bool]]] = defaultdict(list)
    for grab, path, shared in conn.execute(
        "SELECT g.id, r.path || '/' || t.path || '/' || f.relative_path, 0 FROM engine_grabs g"
        " JOIN engine_movies t ON g.kind = 'movie' AND t.id = g.title_id"
        " JOIN engine_movie_files f ON f.id = t.file_id"
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
        f" WHERE g.state IN ({_ACTIVE_MARKS}) AND f.imported_from_grab_id IS NOT g.id"
        " UNION SELECT g.id, r.path || '/' || t.path || '/' || f.relative_path,"
        "  EXISTS (SELECT 1 FROM engine_episodes o WHERE o.file_id = f.id AND o.id NOT IN"
        "   (SELECT episode_id FROM engine_grab_items WHERE grab_id = g.id AND active = 1"
        "    AND episode_id IS NOT NULL))"
        " FROM engine_grabs g"
        " JOIN engine_series t ON g.kind = 'tv' AND t.id = g.title_id"
        " JOIN engine_grab_items i ON i.grab_id = g.id AND i.active = 1"
        " JOIN engine_episodes e ON e.id = i.episode_id"
        " JOIN engine_episode_files f ON f.id = e.file_id"
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
        f" WHERE g.state IN ({_ACTIVE_MARKS}) AND f.imported_from_grab_id IS NOT g.id"
        " UNION SELECT g.id, r.path || '/' || t.path || '/' || f.relative_path, 0"
        " FROM engine_grabs g JOIN engine_import_steps s ON s.grab_id = g.id AND s.step = 'recorded'"
        " JOIN engine_movies t ON g.kind = 'movie' AND t.id = g.title_id"
        " JOIN engine_movie_files f ON f.id = s.old_file_id AND f.id IS NOT t.file_id"
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
        f" WHERE g.state IN ({_ACTIVE_MARKS})"
        " UNION SELECT g.id, r.path || '/' || t.path || '/' || f.relative_path, 0"
        " FROM engine_grabs g JOIN engine_import_steps s ON s.grab_id = g.id AND s.step = 'recorded'"
        " JOIN engine_series t ON g.kind = 'tv' AND t.id = g.title_id"
        " JOIN engine_episode_files f ON f.id = s.old_file_id"
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
        f" WHERE g.state IN ({_ACTIVE_MARKS})"
        " AND NOT EXISTS (SELECT 1 FROM engine_episodes o WHERE o.file_id = f.id)",
        _ACTIVE * 4,
    ):
        if path is not None:
            found[grab].append((posixpath.normpath(path), bool(shared)))
    return found


def _replacing(
    measure: Callable[[], tuple[DiskUse, ...]],
    old: Sequence[tuple[str, bool]],
    root: str,
    steps: Sequence[sqlite3.Row],
) -> tuple[DiskUse, ...]:
    """What *measure* finds, on the library's disk with those of the *old* files that are there.
    Where it finds nothing out, as while the client is silent, the old files go all the same once
    the new ones are in: they are told, of a use that is only guessed."""
    try:
        uses = measure()
    except OSError:
        if not old:
            raise
        uses = (DiskUse(root, 0, guessed=True),)
    if not uses or not old:
        return uses
    aside = {s["target_path"]: s["temp_path"] for s in steps if s["temp_path"]}
    found = []
    for path, shared in old:
        # One the new file takes the name of is moved aside just before it does.
        moved = aside.get(path)
        try:
            info = os.lstat(moved if moved and os.path.lexists(moved) else path)
        except FileNotFoundError:
            continue
        doubt = ""
        if shared:
            doubt = "it holds an episode that stays"
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            doubt = "it is linked"
        elif not same_mount(posixpath.dirname(path), root):
            doubt = "it is on another disk"
        found.append(OldFile(path, info.st_blocks * _BLOCK, doubt))
    # The old file makes up for the new one only in the end: until then the disk is not run dry.
    spare = uses[0].left + ROOM_MARGIN if uses[0].left and any(not f.doubt for f in found) else 0
    home = replace(uses[0], replaces=tuple(found), at_once=max(uses[0].at_once, spare))
    return (home, *uses[1:])


def library_disks(conn: sqlite3.Connection) -> dict[str, str]:
    """Each library root that is there and can be read, with the first of those on its disk,
    which stands for the disk."""
    found: dict[str, str] = {}
    away = presence.away(conn)
    for (root,) in conn.execute("SELECT path FROM engine_root_folders ORDER BY id"):
        if root in away:
            continue
        before = dict(found)
        disk = _root_reads.read(root, lambda folder, before=before: _disk_of(folder, before))  # type: ignore[misc]
        if disk is not None:
            found[root] = disk
    return found


def _disk_of(root: str, libraries: Mapping[str, str]) -> str:
    _usage(root)
    return _library_on(root, libraries) or root


def _library_on(folder: str, libraries: Mapping[str, str]) -> str | None:
    """What stands in *libraries* for the disk *folder* is on; None when no library is on it."""
    return next((lib for lib in dict.fromkeys(libraries.values()) if _same_disk(folder, lib)), None)


def _looks(conn: sqlite3.Connection) -> dict[str, _Look]:
    grabs = conn.execute(
        "SELECT g.id, g.tracking_id, g.kind, g.state, g.state_since, g.client_job_id,"
        " g.release_title, g.size_bytes, g.last_error, r.path AS root FROM engine_grabs g"
        " LEFT JOIN engine_movies m ON g.kind = 'movie' AND m.id = g.title_id"
        " LEFT JOIN engine_series t ON g.kind = 'tv' AND t.id = g.title_id"
        " JOIN engine_root_folders r ON r.id = COALESCE(m.root_folder_id, t.root_folder_id)"
        f" WHERE g.state IN ({_ACTIVE_MARKS}) ORDER BY g.id",
        _ACTIVE,
    ).fetchall()
    steps: dict[int, dict[str, sqlite3.Row]] = defaultdict(dict)
    for step in conn.execute(
        "SELECT s.grab_id, s.source_path, s.target_path, s.temp_path, s.step"
        " FROM engine_import_steps s JOIN engine_grabs g ON g.id = s.grab_id"
        f" WHERE s.target_path IS NOT NULL AND g.state IN ({_ACTIVE_MARKS}) ORDER BY s.id",
        _ACTIVE,
    ):
        steps[step["grab_id"]][step["source_path"]] = step
    return {g["tracking_id"]: (g, list(steps[g["id"]].values())) for g in grabs}


# --- while the client has it -----------------------------------------------------


def _client_uses(
    grab: sqlite3.Row,
    job: DownloadJob | None,
    client: ClientFolders | None,
    mapper: PathMapper,
    libraries: Mapping[str, str],
    unseen: Collection[str] = (),
) -> tuple[DiskUse, ...]:
    """What a download no import has planned yet does to each disk. Raises OSError when it
    cannot be told, as where any of it lies on a disk whose library folder is *unseen*."""
    if client is None:
        raise OSError("the download client does not answer")
    if client.inter and job is not None:
        _none_on(unseen, client.inter)
        if any(client.inter_on.get(root) for root in unseen):
            raise OSError("the client downloads to a disk that is away")
    root, where, size = grab["root"], grab["state"], int(grab["size_bytes"] or 0)
    # Before the folder it goes to: a file moved in between is then counted twice, never missed.
    raw = _under_way(client.inter, job) if job and client.inter else None
    dest, here = _finished_folder(grab, job, client, mapper, unseen)
    # One held that the client does not list is written no further.
    over = where in ("completed", "importing") or (where == "held" and job is None)
    if here is None and job is None:
        if over:
            return ()
        if where == "downloading":
            raise FileNotFoundError("neither the client nor its folder shows the download")
    here, begun = here or _Files(), here is not None
    # One just sent is not in the client's list as last read.
    unlisted = job is None and where in ("sending", "queued")
    waits = not any(here) and (unlisted or (job is not None and not _begun(client, job)))
    fetched = over or (job is not None and job.total_bytes > 0 and job.remaining_bytes <= 0)
    home, at = libraries.get(root, root), _library_on(_nearest(dest), libraries)
    renamed = root not in unseen and same_mount(_nearest(dest), root)

    done = 0 if job is None else max(job.total_bytes - job.remaining_bytes, 0)
    inter, guessed = _Files(), False
    if done and client.inter:
        assert job is not None
        if raw is not None:
            # From another mount it is copied in, and goes once it is.
            moved = same_mount(client.inter, _nearest(dest))
            inter = raw if moved else _Files(going=sum(raw))
        elif os.path.isdir(posixpath.join(dest, job.name, "_unpack")):
            inter = _Files(going=done)
        elif not begun:
            inter, guessed = _Files(kept=done), True
        elif not os.path.isdir(client.inter):
            # Moved, what is not here yet is still there; copied, all of it is until the end.
            inter, guessed = _Files(max(done - sum(here), 0), min(sum(here), done)), True
    elif done and not begun:
        inter, guessed = _Files(kept=done), True  # it is somewhere in *dest*
    # The libraries on whose disk that is, or will be, and whether that is sure.
    on: dict[str, bool] = {}
    if not client.inter and at:
        on = {at: True}
    elif job is not None:
        on = {
            lib: told is True
            for lib, told in client.inter_on.items()
            if told is not False and lib in libraries.values()
        }
    # Those where part of it may lie unseen.
    unsure = {lib for lib, sure in on.items() if guessed or (any(inter) and not sure)}

    def there(lib: str | None, *, of: str | None) -> _Files:
        """What of the download is on the disk of *lib*, its folder in *dest* on that of *of*."""
        mine = [here] if lib == of else []
        mine += [inter] if lib in on else []
        return _Files(sum(f.kept for f in mine), sum(f.going for f in mine))

    uses = []
    now = there(home, of=at)
    if renamed:
        left = 0 if over else max(size - now.kept, 0)
        uses.append(DiskUse(root, left, now.going, left, guessed=home in unsure, waits=waits))
    else:
        left = here.kept if over else size
        going = 0 if _stays(grab) else sum(now)
        # First it is finished in *dest*; what it was downloaded to is gone by the time it is
        # copied here from there.
        first = max(size - here.kept, 0) if at == home and not over else 0
        before = (sum(inter) if home in on else 0) + (here.going if at == home else 0)
        at_once = max(first + left + ROOM_MARGIN - before, first)
        uses.append(DiskUse(root, left, going, at_once, guessed=home in unsure, waits=waits))
        if at and at != home:
            now = there(at, of=at)
            left = 0 if over else max(size - now.kept, 0)
            going = 0 if _stays(grab) else sum(now)
            uses.append(
                DiskUse(at, left, going, left, passing=True, guessed=at in unsure, waits=waits)
            )
    for lib, sure in on.items():
        if lib not in (home, at) and job is not None:
            left = max(job.remaining_bytes, 0) if sure else 0
            going = sum(inter)
            uses.append(
                DiskUse(lib, left, going, left, passing=True, guessed=not sure, waits=waits)
            )
    return tuple(replace(use, fetched=fetched) for use in uses)


def _stays(grab: sqlite3.Row) -> bool:
    """Whether a download that has yet to be moved on waits for a person: it is not one that
    waits for room, for a disk that is away, or for the client to call it finished, and then
    goes on by itself."""
    why = grab["last_error"] or ""
    by_itself = plain_reason(why) == NO_ROOM or why.startswith(NOT_FINISHED)
    return grab["state"] == "held" and not (by_itself or waits_for_disk("held", why))


def _finished_folder(
    grab: sqlite3.Row,
    job: DownloadJob | None,
    client: ClientFolders,
    mapper: PathMapper,
    unseen: Collection[str],
) -> tuple[str, _Files | None]:
    """The category folder the client finishes the download in, and what is in the download's
    own folder there, None while there is none."""
    try:
        dests = {
            mapper.map(c.dest_dir)
            for c in client.categories
            # Nothing here keeps the category of one the client no longer has in its queue.
            if c.dest_dir.strip() and (job is None or job.in_history or c.name == job.category)
        }
    except ValueError as exc:
        raise OSError(f"the download client's folder is unusable: {exc}") from None
    for dest in dests:
        _none_on(unseen, dest)
    seen = [dest for dest in sorted(dests) if _in_sight(dest)]
    if not seen:
        raise FileNotFoundError("the download client's folder is not in sight")
    name = job.name if job else str(grab["release_title"] or "")
    if not name or name in (".", "..") or "/" in name:
        raise OSError("the download has no folder name")
    # One the client does not list, as before it is read again, may be in any of them.
    for dest in seen:
        with contextlib.suppress(FileNotFoundError):
            return dest, _files_in(posixpath.join(dest, name))
    near = grab["root"] not in unseen
    inside = (dest for dest in seen if near and same_mount(_nearest(dest), grab["root"]))
    return next(inside, seen[0]), None


def _under_way(inter: str, job: DownloadJob) -> _Files | None:
    """What is in the folder *job* downloads to below *inter*; None when it is not there."""
    try:
        return _files_in(posixpath.join(inter, f"{job.name}.#{job.client_id}"))
    except FileNotFoundError:
        return None


def _in_sight(dest: str) -> bool:
    """Whether the category folder *dest* is there, or will be made in a library that is."""
    if os.path.isdir(dest):
        return True
    parts = Path(dest).parts
    return INCOMING in parts and Path(*parts[: parts.index(INCOMING)]).is_dir()


def to_copy(root: str, size: int) -> DiskUse:
    """What a finished download of *size* does to the disk of the library folder *root*, copied."""
    return DiskUse(root, size, at_once=size + ROOM_MARGIN, fetched=True)


def is_moved(folder: str, into: str) -> bool:
    """Whether what is in *folder* only takes another name as it is put in the title's folder *into*;
    False where a disk does not answer."""
    return bool(_moves.read(f"{folder}\0{into}", lambda _: same_mount(folder, _nearest(into))))


def _nearest(folder: str) -> str:
    """*folder*, or the closest one above it that exists."""
    while not os.path.lexists(folder) and folder != posixpath.dirname(folder):
        folder = posixpath.dirname(folder)
    return folder


def _files_in(folder: str) -> _Files:
    """What the files in *folder* take up on disk, which for one being written is less than its
    size. The folders in it are read before its own files: a file the client moves up out of
    ``_unpack`` meanwhile is then counted twice, never missed. Raises FileNotFoundError when it
    is not there."""
    with os.scandir(folder) as entries:
        below = [entry.path for entry in entries if entry.is_dir(follow_symlinks=False)]
    kept = going = 0
    for path in below:
        with contextlib.suppress(FileNotFoundError):
            inner = _files_in(path)
            kept, going = kept + inner.kept, going + inner.going
    with os.scandir(folder) as entries:
        for entry in entries:
            if _ARCHIVE.search(entry.name) or _REPAIR.search(entry.name):
                going += _blocks(entry)
            else:
                kept += _blocks(entry)
    return _Files(kept, going)


def _blocks(entry: os.DirEntry[str]) -> int:
    with contextlib.suppress(FileNotFoundError):
        info = entry.stat(follow_symlinks=False)
        if stat.S_ISREG(info.st_mode):
            return info.st_blocks * _BLOCK
    return 0


# --- once its import is planned -----------------------------------------------------


def _parts(looks: Iterable[_Look]) -> dict[str, int]:
    """By target folder of an import that runs, the bytes in the temp files of copies there."""
    by_root: dict[str, set[str]] = defaultdict(set)
    for grab, steps in looks:
        if grab["state"] == "importing":
            by_root[grab["root"]].update(
                posixpath.dirname(step["target_path"])
                for step in steps
                if step["step"] not in _PAST_TRANSFER
            )
    read = _part_reads.read_all(by_root, lambda root: {f: _temp_bytes(f) for f in by_root[root]})
    found = {folder: 0 for folders in by_root.values() for folder in folders}
    for of_root in read.values():
        found.update(of_root or {})
    return found


def _temp_bytes(folder: str) -> int:
    try:
        with os.scandir(folder) as entries:
            return sum(_blocks(entry) for entry in entries if entry.name.startswith(TEMP_PREFIX))
    except FileNotFoundError:
        return 0


def _import_uses(
    grab: sqlite3.Row,
    steps: Sequence[sqlite3.Row],
    parts: Mapping[str, int],
    libraries: Mapping[str, str],
    unseen: Collection[str] = (),
) -> tuple[DiskUse, ...]:
    """What an import does to each disk: the files not at their place yet are copied, and what
    was copied goes from where it came. Raises OSError when it cannot be told."""
    root, left, spare = grab["root"], 0, 0
    home = libraries.get(root, root)
    going: dict[str, int] = defaultdict(int)
    for step in steps:
        source, target = step["source_path"], step["target_path"]
        came, folder = posixpath.dirname(source), posixpath.dirname(target)
        _none_on(unseen, came)
        try:
            info = os.lstat(source)
        except FileNotFoundError:
            continue
        if root not in unseen and same_mount(came, _nearest(folder)):
            continue
        if not _stays(grab) and (lib := _library_on(came, libraries)):
            going[lib] += info.st_blocks * _BLOCK
        if root in unseen:
            left += info.st_size  # what is there of it cannot be told
            continue
        if step["step"] in _PAST_TRANSFER or _placed(target, step["temp_path"], info.st_size):
            continue
        left += info.st_size
        if not parts.get(folder):
            # Room is looked for once more before the next file is copied.
            spare = ROOM_MARGIN
    uses = [DiskUse(root, left, going.pop(home, 0), left + spare)]
    uses += [DiskUse(lib, 0, bytes_, passing=True) for lib, bytes_ in going.items()]
    return tuple(replace(use, fetched=True) for use in uses)


def _take_off_parts(
    looks: Mapping[str, _Look],
    found: dict[str, tuple[DiskUse, ...] | None],
    parts: Mapping[str, int],
) -> None:
    """Take what is in the temp files of each folder off what its imports have left, the one
    with the most left first: a temp file does not say whose it is."""
    for folder, copied in parts.items():
        ours = [
            (uses[0].left, ref)
            for ref, (grab, steps) in looks.items()
            if grab["state"] == "importing"
            and (uses := found.get(ref))
            and any(posixpath.dirname(step["target_path"]) == folder for step in steps)
        ]
        for left, ref in sorted(ours, reverse=True):
            taken = min(left, copied)
            copied -= taken
            uses = found[ref]
            assert uses
            found[ref] = (
                replace(uses[0], left=left - taken, at_once=uses[0].at_once - taken),
                *uses[1:],
            )


def _placed(target: str, aside: str | None, size: int) -> bool:
    try:
        return os.lstat(target).st_size == size and not _old_file_at(target, aside)
    except FileNotFoundError:
        return False
