"""What Radarr and Sonarr, or the download engine when it is on, are about to put on each
library disk.

A download is tied to a disk by its title's folder: the library folder at that path, else
the one whose path ends as the service's root folder does (``/movies`` and
``/media/movies``), else the service's disk with the longest mount above the folder,
matched to one of mediaman's disks by its size and free bytes.

Where downloads land on a disk of their own, the import copies the whole file to the
library disk, so room is needed once the download is complete. Where they share the
library's disk, room is needed as soon as the download moves: what is left to fetch, plus
the whole size again for unpacking. Which of the two holds is learnt from where the
service's recent imports were picked up from. A download that is only queued needs none.

Once room has been made for a download it is not asked for again while it stays in the
queue: as it is copied in or unpacked, free space falls by what it writes, which the room
made already covers. Until a covered download has landed its bytes still count against free
space for the downloads that come after it, less what the disk's fall in free space shows it
has written; one a service holds for lack of space is asked for again.

The download engine names each download's title folder in mediaman's own paths and asks for
its whole size, so its downloads are tied to a disk by that folder alone.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import requests

from mediaman.domain.acquisition._transport import ArrError
from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.acquisition.stuck_modes import held_for_space
from mediaman.domain.downloads.format._classify import attention_reason
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.storage.disk_usage import is_same_disk

if TYPE_CHECKING:
    from mediaman.domain.acquisition.base import ArrClient
    from mediaman.domain.engine import api as engine_api

logger = logging.getLogger(__name__)

_READ_ERRORS = (SafeHTTPError, requests.RequestException, ArrError, ValueError)
# eventType 3 is downloadFolderImported in both Radarr and Sonarr.
_IMPORTS_PATH = (
    "/api/v3/history?eventType=3&page=1&pageSize=50&sortKey=date&sortDirection=descending"
)
_FINISHED = frozenset({"imported", "failed", "failedpending", "ignored"})
_AWAITING_IMPORT = frozenset({"importpending", "importblocked"})
# Disks read seconds apart by mediaman and the service, while a download moves fast.
_DRIFT_SHARE = 0.01

# The downloads room has been made for, by ``downloadId``, with their disk and bytes, until they
# leave the queue.
_room_made: dict[str, tuple[str, int]] = {}


@dataclass
class _Reserve:
    """What the downloads room was made for on one disk have still to write: ``left`` bytes,
    as the disk read ``free`` when last looked."""

    free: int
    left: int


_reserve: dict[str, _Reserve] = {}


@dataclass(frozen=True)
class Landing:
    """A download about to land, and the bytes it needs on the disk."""

    title: str
    bytes: int
    download_id: str = ""


@dataclass(frozen=True)
class DiskIncoming:
    disk_key: str
    bytes: int
    landings: tuple[Landing, ...]
    reserved: int = 0


@dataclass(frozen=True)
class CannotTell:
    """A download whose disk, or whose need, mediaman cannot tell; nothing is evicted for it."""

    title: str
    reason: str


@dataclass(frozen=True)
class IncomingReport:
    by_disk: Mapping[str, DiskIncoming]
    cannot_tell: tuple[CannotTell, ...]


@dataclass(frozen=True)
class ArrView:
    """What one service said: its queue, its disks and its recent imports from downloads.

    ``readable`` is False when the queue or the disks could not be read.
    """

    name: str
    queue: Sequence[Mapping[str, Any]]
    diskspace: Sequence[Mapping[str, Any]]
    imports: Sequence[Mapping[str, Any]]
    readable: bool = True


def _bytes(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return max(int(value), 0)


def _slashed(path: str) -> str:
    """*path* with forward slashes and a lower-case drive letter, so a Windows mount compares."""
    path = path.replace("\\", "/")
    return path[0].lower() + path[1:] if path[1:2] == ":" else path


def _arr_disk(path: str, diskspace: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The service's disk with the longest mount above *path*, when it gives its bytes."""
    path = _slashed(path)
    best: Mapping[str, Any] | None = None
    best_len = -1
    for disk in diskspace:
        mount = _slashed(str(disk.get("path") or "")).rstrip("/")
        if not disk.get("path") or not (path == mount or path.startswith(mount + "/")):
            continue
        if _bytes(disk.get("totalSpace")) <= 0 or not isinstance(disk.get("freeSpace"), int):
            continue
        if len(mount) > best_len:
            best, best_len = disk, len(mount)
    return best


def _same_arr_disk(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return a is b or is_same_disk(
        _bytes(a.get("totalSpace")),
        _bytes(a.get("freeSpace")),
        _bytes(b.get("totalSpace")),
        _bytes(b.get("freeSpace")),
    )


def _by_path(folder: str, disks: Sequence[LibraryDisk]) -> LibraryDisk | None:
    """The disk with a library folder at the service's *folder*, or whose folder's path ends
    as the service's root folder (the title folder's parent) does; None when none, or more
    than one, is."""
    folder = os.path.normpath(_slashed(folder))
    above = [
        (len(f), disk)
        for disk in disks
        for f in disk.folders
        if folder == f or folder.startswith(f.rstrip("/") + "/")
    ]
    if above:
        return max(above, key=lambda pair: pair[0])[1]
    root = [part for part in os.path.dirname(folder).split("/") if part]
    best: list[LibraryDisk] = []
    best_len = 0
    for disk in disks:
        for f in disk.folders:
            ours = [part for part in f.split("/") if part]
            shared = 0
            while shared < min(len(root), len(ours)) and root[-1 - shared] == ours[-1 - shared]:
                shared += 1
            if shared > best_len:
                best, best_len = [disk], shared
            elif shared == best_len and shared and disk not in best:
                best.append(disk)
    return best[0] if len(best) == 1 else None


def _by_reading(arr_disk: Mapping[str, Any], disks: Sequence[LibraryDisk]) -> LibraryDisk | str:
    """The trusted disk the service's *arr_disk* reads as, or why none can be told: of one
    size, a disk is matched despite what moved between the two reads; of several, only the
    one that reads alike."""
    total, free = _bytes(arr_disk.get("totalSpace")), _bytes(arr_disk.get("freeSpace"))
    sized = [disk for disk in disks if disk.trusted and disk.total_bytes == total]
    if len(sized) == 1 and abs(sized[0].free_bytes - free) <= total * _DRIFT_SHARE:
        return sized[0]
    alike = [disk for disk in sized if is_same_disk(disk.total_bytes, disk.free_bytes, total, free)]
    if len(alike) == 1:
        return alike[0]
    if alike:
        return "two disks look alike, so mediaman cannot tell which it lands on"
    return "it goes to a disk mediaman cannot read"


def room_is_made_on(
    folder: str,
    diskspace: Callable[[], Sequence[Mapping[str, Any]]],
    disks: Sequence[LibraryDisk],
) -> bool:
    """Whether the evictor makes room for what lands in the service's title *folder*: it is
    on a library disk mediaman can read, and not on a pool. *diskspace* reads the service's
    disks, only where the folder's path does not tell."""
    disk: LibraryDisk | str | None = _by_path(folder, disks)
    if disk is None:
        arr_disk = _arr_disk(folder, diskspace())
        disk = _by_reading(arr_disk, disks) if arr_disk is not None else None
    return isinstance(disk, LibraryDisk) and disk.trusted and not disk.pooled


def _title(row: Mapping[str, Any]) -> str:
    movie, series = row.get("movie"), row.get("series")
    if isinstance(movie, Mapping) and movie.get("title"):
        return str(movie["title"])
    if isinstance(series, Mapping) and series.get("title"):
        episode = row.get("episode")
        season = episode.get("seasonNumber") if isinstance(episode, Mapping) else None
        if not isinstance(season, int):
            return str(series["title"])
        label = "Specials" if season == 0 else f"Season {season}"
        return f"{series['title']} \u00b7 {label}"
    return str(row.get("title") or "a download")


def _folder(row: Mapping[str, Any]) -> str:
    owner = row.get("movie") or row.get("series")
    path = owner.get("path") if isinstance(owner, Mapping) else None
    return path if isinstance(path, str) else ""


def _one_row_per_download(queue: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The queue with a download that fills many rows, such as a season pack, kept once."""
    seen: set[str] = set()
    out = []
    for row in queue:
        download = row.get("downloadId")
        if isinstance(download, str) and download:
            if download in seen:
                continue
            seen.add(download)
        out.append(row)
    return out


def _shares_disk(view: ArrView, row: Mapping[str, Any], library: Mapping[str, Any]) -> bool | str:
    """Whether *row*'s downloads land on *library*, the disk of its title; or why that
    cannot be told. Judged by the imports from the same download client where there are any."""
    dropped = []
    for event in view.imports:
        data = event.get("data")
        if isinstance(data, Mapping) and isinstance(data.get("droppedPath"), str):
            dropped.append((data.get("downloadClientName"), data["droppedPath"]))
    client = row.get("downloadClient")
    own_client = [path for name, path in dropped if client and name == client]
    disks = [_arr_disk(path, view.diskspace) for path in own_client or [p for _, p in dropped]]
    known = [disk for disk in disks if disk is not None]
    if not known:
        return f"no import yet shows which disk {view.name} downloads to"
    shared = [_same_arr_disk(disk, library) for disk in known]
    if all(shared):
        return True
    if not any(shared):
        return False
    return f"{view.name}'s recent downloads were picked up from more than one disk"


def _landing(
    view: ArrView, row: Mapping[str, Any], disks: Sequence[LibraryDisk]
) -> tuple[str, int] | CannotTell | None:
    """``(disk_key, bytes needed)`` for *row*, why that cannot be told, or None when it
    needs no room now."""
    state = str(row.get("trackedDownloadState") or "").lower()
    size, left = _bytes(row.get("size")), _bytes(row.get("sizeleft"))
    if state in _FINISHED or str(row.get("status") or "").lower() == "delay" or size <= 0:
        return None
    complete = state in _AWAITING_IMPORT or left == 0
    if not complete and left >= size:
        return None
    title = _title(row)
    library = _arr_disk(_folder(row), view.diskspace) if _folder(row) else None
    if library is None:
        return CannotTell(title, f"{view.name} does not say which disk it goes to")
    disk = _by_path(_folder(row), disks) or _by_reading(library, disks)
    if isinstance(disk, str):
        return CannotTell(title, disk)
    if not disk.trusted:
        return CannotTell(title, "it goes to a disk mediaman cannot read")
    if disk.pooled:
        return CannotTell(
            title, "it goes to a pooled disk, where mediaman cannot tell which drive it lands on"
        )
    if complete:
        # Complete, it needs its size on either layout: a copy in, or room to unpack.
        return disk.disk_key, size
    shared = _shares_disk(view, row, library)
    if isinstance(shared, str):
        return CannotTell(title, shared)
    return (disk.disk_key, left + size) if shared else None


def foresee(views: Sequence[ArrView], disks: Sequence[LibraryDisk]) -> IncomingReport:
    """The bytes about to land on each disk, from what the services said, and the
    downloads whose disk or need cannot be told."""
    landings: dict[str, list[Landing]] = {}
    cannot: list[CannotTell] = []
    queued: set[str] = set()
    for view in views:
        if not view.readable:
            cannot.append(CannotTell(view.name, f"{view.name} could not be read"))
            continue
        for row in _one_row_per_download(view.queue):
            download = row.get("downloadId")
            download = download if isinstance(download, str) else ""
            queued.add(download)
            if download in _room_made and held_for_space(attention_reason(row)):
                del _room_made[download]
            if download in _room_made:
                continue
            found = _landing(view, row, disks)
            if isinstance(found, CannotTell):
                cannot.append(found)
            elif found is not None:
                landings.setdefault(found[0], []).append(Landing(_title(row), found[1], download))
    if all(view.readable for view in views):
        for gone in [d for d in _room_made if d not in queued]:
            del _room_made[gone]
    return _report(landings, cannot, disks)


def foresee_engine(
    by_root: Mapping[str, Sequence[engine_api.Landing]], disks: Sequence[LibraryDisk]
) -> IncomingReport:
    """The bytes about to land on each disk, from the download engine's
    ``landing_by_disk``, and the downloads whose disk cannot be told."""
    landings: dict[str, list[Landing]] = {}
    cannot: list[CannotTell] = []
    queued: set[str] = set()
    for items in by_root.values():
        for item in items:
            queued.add(item.ref)
            if item.ref in _room_made or item.bytes <= 0:
                continue
            disk = _by_path(item.folder, disks)
            if disk is None:
                cannot.append(CannotTell(item.title, "it goes to a folder on no library disk"))
            elif not disk.trusted:
                cannot.append(CannotTell(item.title, "it goes to a disk mediaman cannot read"))
            elif disk.pooled:
                cannot.append(
                    CannotTell(
                        item.title,
                        "it goes to a pooled disk, where mediaman cannot tell which drive it "
                        "lands on",
                    )
                )
            else:
                landings.setdefault(disk.disk_key, []).append(
                    Landing(item.title, item.bytes, item.ref)
                )
    for gone in [d for d in _room_made if d not in queued]:
        del _room_made[gone]
    return _report(landings, cannot, disks)


def _report(
    landings: Mapping[str, list[Landing]],
    cannot: list[CannotTell],
    disks: Sequence[LibraryDisk],
) -> IncomingReport:
    reserved = _reserved(disks)
    by_disk = {
        key: DiskIncoming(
            key, sum(landing.bytes for landing in items), tuple(items), reserved.get(key, 0)
        )
        for key, items in landings.items()
    }
    return IncomingReport(by_disk, tuple(cannot))


def _reserved(disks: Sequence[LibraryDisk]) -> dict[str, int]:
    """The bytes each disk's covered downloads have yet to write, less what its free space has
    fallen by since it was last read, so a download being copied in is not counted twice."""
    held: dict[str, int] = {}
    for key, size in _room_made.values():
        held[key] = held.get(key, 0) + size
    for key in [k for k in _reserve if k not in held]:
        del _reserve[key]
    out: dict[str, int] = {}
    for disk in disks:
        reserve = _reserve.get(disk.disk_key)
        if reserve is None or not disk.trusted:
            continue
        written = max(reserve.free - disk.free_bytes, 0)
        reserve.left = min(max(reserve.left - written, 0), held[disk.disk_key])
        reserve.free = disk.free_bytes
        out[disk.disk_key] = reserve.left
    return out


def room_made_for(disk_key: str, free: int, landings: Sequence[Landing]) -> None:
    """Note that room is made for *landings* on a disk reading *free*, so they are not asked
    for again while queued, and their bytes stay reserved until they are written."""
    new = [landing for landing in landings if landing.download_id]
    if not new:
        return
    # What is already reserved here is still unwritten, so it joins the new bytes.
    still = _reserve[disk_key].left if disk_key in _reserve else 0
    for landing in new:
        _room_made[landing.download_id] = (disk_key, landing.bytes)
    _reserve[disk_key] = _Reserve(free, still + sum(landing.bytes for landing in new))


def forget_room_made() -> None:
    _room_made.clear()
    _reserve.clear()


def _read(name: str, client: ArrClient) -> ArrView:
    try:
        queue = client.get_queue()
        diskspace = client.get_disk_space() if queue else []
    except _READ_ERRORS:
        logger.warning("Could not read %s's queue or disks", name, exc_info=True)
        return ArrView(name, (), (), (), readable=False)
    imports: list[dict[str, Any]] = []
    if queue:
        try:
            imports, _ = client._get_page(_IMPORTS_PATH)
        except _READ_ERRORS:
            logger.warning("Could not read %s's import history", name, exc_info=True)
    return ArrView(name, queue, diskspace, imports)


def incoming_by_disk(
    conn: sqlite3.Connection, secret_key: str, disks: Sequence[LibraryDisk]
) -> IncomingReport:
    """What Radarr and Sonarr are about to put on each of *disks*. With neither set up,
    nothing is coming."""
    views = []
    for name, build in (("Radarr", build_radarr_from_db), ("Sonarr", build_sonarr_from_db)):
        client = build(conn, secret_key)
        if client is not None:
            views.append(_read(name, client))
    return foresee(views, disks)
