"""The disks the libraries live on: how full each is, and whether it can be trusted."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import time
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, NamedTuple

from mediaman.domain.eviction.removed import read_watch
from mediaman.domain.eviction.removing import hanging_folders
from mediaman.platform.storage import configured_delete_roots
from mediaman.platform.storage.disk_reads import DiskReads, is_patient
from mediaman.platform.storage.disk_usage import is_same_disk
from mediaman.platform.storage.mounts import disk_key
from mediaman.shared.settings_reader import get_setting
from mediaman.shared.time import now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

# A mount that hangs must not hold the evictor: each read has a deadline, and a path
# whose read is stuck is not read again until it ends.
_usage_reads: DiskReads[tuple[int, int]] = DiskReads(4)
NO_ANSWER = "the disk does not answer"
MOUNTS = "/proc/mounts"
# Filesystems that spread one folder over several drives, so where a new file lands is
# the pool's choice ("fuse." prefixes are dropped before the lookup).
_POOLS = frozenset({"mergerfs", "shfs", "unionfs", "unionfs-fuse", "aufs", "mhddfs"})

if TYPE_CHECKING:
    from mediaman.domain.engine.library import presence


class _Reading(NamedTuple):
    total: int
    free: int
    device: Hashable
    real: str
    look: presence.Look


_reads: DiskReads[_Reading | str] = DiskReads(16)


# Whether a title's files have other links, as last read, with what the answer was read for and
# when. A link made or removed changes neither a path nor a size, so the answer also ages out:
# "linked" soon, as it holds a title back; a late "not linked" costs nothing, a removal reads anew.
_links: dict[str, tuple[object, float, bool]] = {}
_LINKED_HOLD_S = 300
_UNLINKED_HOLD_S = 3600
_link_reads: DiskReads[bool] = DiskReads(4)
# With each, the paths it is of: another caller may be given the read under way.
_now_reads: DiskReads[tuple[tuple[str, ...], int | None]] = DiskReads(16, keeps=False)
_shut_reads: DiskReads[tuple[tuple[str, ...], list[str] | None]] = DiskReads(16, keeps=False)
#: How many reads of a disk's files are waited for before one's own are not read in time.
_TURNS = 5
_root_reads: DiskReads[bool] = DiskReads(16, keeps=False)


def _has_links(path: str) -> bool:
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return stat.S_ISREG(st.st_mode) and st.st_nlink > 1


def _any_linked(paths: Sequence[str]) -> bool:
    return any(_has_links(p) for p in dict.fromkeys(paths))


def linked_titles(
    disk_key: str, titles: Mapping[str, tuple[Sequence[str], object]]
) -> dict[str, bool | None]:
    """Whether each title's files have other links, as ``{id: linked}``; None for one that could
    not be read, or not in time. *titles* maps an id to its file paths and a stamp that changes when
    they may have.

    The unread titles of a disk are read together under one deadline, and what a read that runs
    late finds is kept for the next pass, so a hung mount costs a pass nothing but those titles.
    """
    now = time.monotonic()

    def kept(key: str) -> bool | None:
        paths, stamp = titles[key]
        found = _links.get(key)
        if found is None or found[0] != (tuple(paths), stamp):
            return None
        hold = _LINKED_HOLD_S if found[2] else _UNLINKED_HOLD_S
        return found[2] if now - found[1] < hold else None

    stale = {key: paths for key, (paths, _) in titles.items() if kept(key) is None}
    if stale:

        def read(_: str) -> bool:
            for key, paths in stale.items():
                asked = (tuple(paths), titles[key][1])
                try:
                    linked = _any_linked(paths)
                except OSError:
                    continue  # nothing kept: asked again the next time
                _links[key] = (asked, time.monotonic(), linked)
            return True

        _link_reads.read(disk_key, read)
    return {key: kept(key) for key in titles}


def _read_of[T](
    reads: DiskReads[tuple[tuple[str, ...], T | None]],
    disk_key: str,
    paths: Sequence[str],
    reader: Callable[[Sequence[str]], T],
) -> T | None:
    """What *reader* finds of *paths*, by one read of the disk at a time. One already under way may
    be of another caller's files, and says nothing of these, whatever came of it: they are then
    read after it. None when these cannot be read, or not in time."""
    asked = tuple(paths)

    def read(_: str) -> tuple[tuple[str, ...], T | None]:
        try:
            return asked, reader(asked)
        except OSError:
            return asked, None  # told as of these paths

    for _ in range(_TURNS):
        found = reads.read(disk_key, read)
        if found is None or found[0] == asked:
            return None if found is None else found[1]
    return None


def frees_now(disk_key: str, paths: Sequence[str]) -> int | None:
    """The bytes the files at *paths* free if they go now, read afresh within a deadline. None
    when that is not read in time, or one has another link or lies where mediaman may not write."""

    def read(paths: Sequence[str]) -> int:
        freed = 0
        for path in dict.fromkeys(paths):
            try:
                found = os.lstat(path)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(found.st_mode):
                if _has_links(path) or not os.access(os.path.dirname(path), os.W_OK | os.X_OK):
                    raise PermissionError(path)
                freed += found.st_size
        return freed

    return _read_of(_now_reads, disk_key, paths, read)


def shut_folders(disk_key: str, paths: Sequence[str]) -> list[str]:
    """The folders of the files at *paths* in which mediaman may not write, each once, in their
    order; none where that is not read in time."""

    def read(paths: Sequence[str]) -> list[str]:
        folders = dict.fromkeys(os.path.dirname(path) for path in paths if os.path.isfile(path))
        return [folder for folder in folders if not os.access(folder, os.W_OK | os.X_OK)]

    return _read_of(_shut_reads, disk_key, paths, read) or [] if paths else []


def answering_roots() -> list[str]:
    """The folders mediaman may delete from but those that hang: every one of them is looked at
    before a file goes from any, so that one would hold up the evictor on all the disks."""
    roots = configured_delete_roots()
    # One that is missing answers too; what lies below it is refused as ever.
    answers = _root_reads.read_all(dict.fromkeys(roots), lambda root: os.path.isdir(root) or True)
    return [root for root in roots if answers[root]]


@dataclass(frozen=True)
class LibraryDisk:
    """One disk holding library folders.

    ``disk_key`` is one of its folders: the one eviction has stored a stop, a watch or a
    day's count under, else the oldest, so a folder added beside it changes nothing. An
    untrusted disk has a folder of its own, no bytes, and a ``reason``; nothing on it may be
    removed.
    """

    disk_key: str
    library_ids: tuple[str, ...]
    folders: tuple[str, ...]
    total_bytes: int
    free_bytes: int
    trusted: bool
    reason: str | None = None
    pooled: bool = False
    label: str = ""
    #: Untrusted at every look, for ``LONG_AWAY`` in all, as ``remember_disks`` tells it.
    long_away: bool = False
    #: Its ``engine_disks`` row, where its folders have one.
    disk_id: int | None = None

    @property
    def name(self) -> str:
        """What the disk is called: what its libraries hold, as "Films" or "TV & Anime"."""
        return self.label or self.disk_key


_KIND_NAMES = {"movie": "Films", "tv": "TV", "anime": "Anime"}


def _library_kind(conn: sqlite3.Connection, lib: str) -> str | None:
    """The kind of title *lib* mostly holds: "movie", "tv" or "anime"; None while it holds none."""
    row = conn.execute(
        "SELECT media_type FROM media_items WHERE plex_library_id = ? "
        "GROUP BY media_type ORDER BY COUNT(*) DESC LIMIT 1",
        (lib,),
    ).fetchone()
    kind = str(row[0]) if row else None
    if kind is not None and kind != "movie":
        kind = "anime" if kind.startswith("anime") else "tv"
    return kind


def _named(conn: sqlite3.Connection, disks: list[LibraryDisk]) -> list[LibraryDisk]:
    """*disks*, each called by the kinds its libraries hold, or with more than one disk in use
    by the disk's own name; where two would read the same, each also by its first folder's last
    part, so none is mistaken for another."""
    from mediaman.domain.engine.library import places

    in_use = places.disks(conn)
    names = {d.id: d.name for d in in_use} if len(in_use) > 1 else {}
    kinds: dict[str, str | None] = {}
    labels = []
    for disk in disks:
        held = {kinds.setdefault(lib, _library_kind(conn, lib)) for lib in disk.library_ids}
        by_kind = " & ".join(_KIND_NAMES[k] for k in _KIND_NAMES if k in held)
        labels.append(names.get(disk.disk_id or 0) or by_kind)
    out = []
    for disk, label in zip(disks, labels, strict=True):
        if not label or labels.count(label) > 1:
            last = os.path.basename(disk.disk_key.rstrip("/")) or disk.disk_key
            label = f"{label} ({last})" if label else last
        out.append(replace(disk, label=label))
    return out


def _library_folders(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Each folder of a library ticked in Settings, with the ids of the libraries in it."""
    from mediaman.domain.engine.library import places

    ticked = get_setting(conn, "plex_libraries", default=[])
    if not isinstance(ticked, list):
        return {}
    wanted = {str(lib) for lib in ticked}
    folders: dict[str, list[str]] = {}
    for lib, paths in places.folders(conn).items():
        for path in paths if lib in wanted else ():
            folders.setdefault(path, []).append(lib)
    return folders


def _root_folders(conn: sqlite3.Connection) -> dict[str, tuple[int, int | None]]:
    """Each root folder's id, the lower the older, and its ``engine_disks`` row."""
    rows = conn.execute("SELECT id, path, disk_id FROM engine_root_folders")
    return {os.path.normpath(row["path"]): (row["id"], row["disk_id"]) for row in rows}


def _key_of(
    conn: sqlite3.Connection, members: Sequence[str], roots: Mapping[str, tuple[int, int | None]]
) -> str:
    """The folder a disk of *members* is stored under. A stop, a watch and a day's count must
    not be lost with the key; with none of them, the oldest folder."""

    def stored(folder: str) -> tuple[bool, bool, str]:
        stopped = conn.execute(
            "SELECT 1 FROM eviction_notices WHERE disk_key = ? AND kind = 'stopped'", (folder,)
        ).fetchone()
        day = conn.execute(
            "SELECT MAX(day) FROM eviction_days WHERE disk_key = ?", (folder,)
        ).fetchone()[0]
        return stopped is not None, read_watch(conn, folder) is not None, day or ""

    oldest_first = sorted(members, key=lambda f: (roots[f][0] if f in roots else float("inf"), f))
    return max(oldest_first, key=stored)  # the first of equals


def _device(folder: str) -> Hashable:
    """What names the disk *folder* is on: its mount, as the mount table tells it."""
    return disk_key(folder)


def libraries_without_folder(conn: sqlite3.Connection) -> list[dict[str, str | None]]:
    """The ticked libraries with no folder set, which nothing is evicted from: each one's id
    and the kind of title it mostly holds ("movie", "tv" or "anime"; None while it holds none)."""
    ticked = get_setting(conn, "plex_libraries", default=[])
    if not isinstance(ticked, list):
        return []
    with_folder = {lib for ids in _library_folders(conn).values() for lib in ids}
    out: list[dict[str, str | None]] = []
    for lib in (str(lib) for lib in ticked):
        if lib in with_folder:
            continue
        out.append({"id": lib, "kind": _library_kind(conn, lib)})
    return out


def _read(folder: str) -> _Reading | str:
    """The disk behind *folder*, or why it cannot be trusted."""
    if not os.path.isdir(folder):
        return "the folder is missing"
    # Imported where used: with downloads off the app loads no engine code as it starts.
    from mediaman.domain.engine.library import presence

    try:
        look = presence.look(folder)
    except OSError:
        return "the folder cannot be read"
    # A disk that fails answers as one that is not there.
    if look.missing:
        return "the folder cannot be read"
    try:
        usage = shutil.disk_usage(folder)
        device = _device(folder)
    except OSError:
        return "the disk cannot be read"
    if usage.total <= 0:
        return "the disk cannot be read"
    return _Reading(usage.total, usage.free, device, look.real, look)


def _mount_table() -> list[tuple[str, str, str]]:
    """``(source, mount point, type)`` of each mount; empty where there is no table to read."""
    try:
        with open(MOUNTS, encoding="utf-8", errors="replace") as table:
            lines = table.read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        fields = line.split()
        if len(fields) >= 3:
            source, point, kind = (_unescaped(f) for f in fields[:3])
            out.append((source, os.path.normpath(point), kind))
    return out


def _unescaped(field: str) -> str:
    """*field* with the table's octal escapes (``\\040`` for a space) put back."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def _mount_of(real: str, table: list[tuple[str, str, str]]) -> tuple[str, str] | None:
    """``(source, type)`` of the mount with the longest point above *real*."""
    above = [(len(point), source, kind) for source, point, kind in table if _under(real, point)]
    if not above:
        return None
    _, source, kind = max(above)
    return source, kind


def _pooled(kind: str) -> bool:
    return kind.removeprefix("fuse.") in _POOLS


def _one_disk(a: _Reading, b: _Reading, table: list[tuple[str, str, str]]) -> bool:
    """Whether two readings are of one disk: they read alike and are on one device, or on
    one mounted source (btrfs subvolumes show one filesystem under several device ids)."""
    if not is_same_disk(a.total, a.free, b.total, b.free):
        return False
    if a.device == b.device:
        return True
    mount_a, mount_b = _mount_of(a.real, table), _mount_of(b.real, table)
    return mount_a is not None and mount_b is not None and mount_a[0] == mount_b[0]


def _usage(path: str) -> tuple[int, int]:
    usage = shutil.disk_usage(path)
    return usage.total, usage.free


# Why each folder that cannot be trusted was last logged as such.
_logged: dict[str, str] = {}


def _log_trust(folder: str, reading: _Reading | str) -> None:
    """Log that *folder* stopped or started being trusted, once for each change."""
    if not isinstance(reading, str):
        if _logged.pop(folder, None) is not None:
            logger.info("Library folder %s is trusted again", folder)
    # A request gives up too soon to tell a sleeping drive from one that is gone.
    elif (reading != NO_ANSWER or is_patient()) and _logged.get(folder) != reading:
        _logged[folder] = reading
        logger.warning(
            "Library folder %s is not trusted, and nothing is evicted from it: %s",
            folder,
            reading,
        )


def library_disks(conn: sqlite3.Connection) -> list[LibraryDisk]:
    """The disks the ticked libraries' folders are on, read now.

    Folders share an entry when they are on one device or mounted source and read alike;
    two drives of one size can hold the same free space, so the readings alone do not
    join them. A folder that is missing or cannot be read, or whose disk is away
    (``presence``), or on which a removal hangs, is an untrusted disk of its own. A disk on a pooled
    filesystem is marked ``pooled``.
    """
    groups: list[tuple[_Reading, list[str]]] = []
    out: list[LibraryDisk] = []
    folders = _library_folders(conn)
    readings = _reads.read_all(sorted(folders), _read)
    table = _mount_table()
    # Devices cannot tell an unplugged volume's empty mount point from a folder eviction
    # emptied: the records can, for a title eviction took is marked as evicted while an
    # unplugged drive's titles are still there. The folder may be a link to where they are recorded.
    from mediaman.domain.engine.library import presence

    for folder, found in list(readings.items()):
        if isinstance(found, _Reading) and presence.is_away(conn, folder, found.look):
            readings[folder] = "the folder is empty"
    hanging = hanging_folders()
    roots = _root_folders(conn)

    def disk_of(members: Sequence[str]) -> int | None:
        return next((roots[f][1] for f in members if f in roots and roots[f][1] is not None), None)

    for folder in sorted(folders):
        reading = NO_ANSWER if folder in hanging else readings[folder] or NO_ANSWER
        _log_trust(folder, reading)
        if isinstance(reading, str):
            libs = tuple(folders[folder])
            untrusted = LibraryDisk(folder, libs, (folder,), 0, 0, False, reading)
            out.append(replace(untrusted, disk_id=disk_of([folder])))
            continue
        for first, members in groups:
            if _one_disk(first, reading, table):
                members.append(folder)
                break
        else:
            groups.append((reading, [folder]))
    for first, members in groups:
        libs = tuple(lib for folder in members for lib in folders[folder])
        mount = _mount_of(first.real, table)
        pooled = mount is not None and _pooled(mount[1])
        key = _key_of(conn, members, roots)
        trusted = LibraryDisk(key, libs, tuple(members), first.total, first.free, True)
        out.append(replace(trusted, pooled=pooled, disk_id=disk_of(members)))
    return _named(conn, sorted(out, key=lambda disk: disk.disk_key))


#: After this long away, what waits for a disk is no longer expected to move on soon.
LONG_AWAY = timedelta(days=1)
#: The time between looks further apart than this, as while mediaman was off, does not count.
_UNWATCHED = timedelta(hours=1)
#: The ``eviction_meta`` key of the disks as the evictor last read them.
_KNOWN_KEY = "disks"


def remember_disks(
    conn: sqlite3.Connection,
    disks: Sequence[LibraryDisk],
    now: datetime | None = None,
) -> list[LibraryDisk]:
    """Keep what names and places each of *disks*, for a page that must not read a disk; returns
    them, each that is untrusted with whether it has long been so. Commits."""
    now = now or now_utc()
    before = {d["disk_key"]: d for d in _remembered(conn)}
    found, kept = [], []
    for d in disks:
        since = None if d.trusted else _away_since(before.get(d.disk_key, {}), now)
        found.append(replace(d, long_away=since is not None and now - since >= LONG_AWAY))
        kept.append(
            {
                "disk_key": d.disk_key,
                "folders": d.folders,
                "label": d.label,
                "trusted": d.trusted,
                "pooled": d.pooled,
                "away_since": since and since.isoformat(),
                "looked_at": now.isoformat(),
            }
        )
    conn.execute(
        "INSERT OR REPLACE INTO eviction_meta (key, value) VALUES (?, ?)",
        (_KNOWN_KEY, json.dumps(kept)),
    )
    conn.commit()
    return found


def _away_since(before: Mapping[str, str | None], now: datetime) -> datetime:
    """Since when a disk found away *now* has been so at every look, *before* being what was kept
    of the last one; moved on by the time in which nobody looked."""
    since = parse_iso_utc(before.get("away_since"))
    looked = parse_iso_utc(before.get("looked_at"))
    if since is None or looked is None or now < looked:
        return now
    gap = now - looked
    return since + gap if gap > _UNWATCHED else since


def _remembered(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    row = conn.execute("SELECT value FROM eviction_meta WHERE key = ?", (_KNOWN_KEY,)).fetchone()
    return list(json.loads(row[0])) if row else []


def known_disks(conn: sqlite3.Connection) -> list[LibraryDisk]:
    """The disks as last remembered, with no figures; none before the evictor's first pass."""
    return [
        LibraryDisk(
            d["disk_key"],
            (),
            tuple(d["folders"]),
            0,
            0,
            d["trusted"],
            pooled=d["pooled"],
            label=d["label"],
        )
        for d in _remembered(conn)
    ]


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def disk_name(disk_key: str, disks: Sequence[LibraryDisk]) -> str:
    """What to call the disk of *disk_key* to a person: the disk that has it as key or folder now
    (a folder is a disk of its own while it cannot be read), else the key itself."""
    found = next((d for d in disks if d.disk_key == disk_key), None)
    found = found or next((d for d in disks if disk_key in d.folders), None)
    return found.name if found else disk_key


def disk_of_path(path: str, disks: list[LibraryDisk]) -> LibraryDisk | None:
    """The disk holding *path*: the one with the deepest folder above it, else the one
    trusted disk its reading matches. None when no disk, or more than one, could be it."""
    path = os.path.normpath(path)
    above = [(len(f), disk) for disk in disks for f in disk.folders if _under(path, f)]
    if above:
        return max(above, key=lambda pair: pair[0])[1]
    usage = _usage_reads.read(path, _usage)
    if usage is None:
        return None
    matches = [
        disk
        for disk in disks
        if disk.trusted and is_same_disk(disk.total_bytes, disk.free_bytes, *usage)
    ]
    return matches[0] if len(matches) == 1 else None
