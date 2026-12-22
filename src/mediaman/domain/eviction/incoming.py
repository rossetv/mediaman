"""What the download engine is about to put on each library disk.

The engine names each download's title folder and asks for its whole size. A download is
tied to a disk by that folder alone: the library folder at that path, else the one whose
path ends as the engine's root folder does (``/movies`` and ``/media/movies``).

Once room has been made for a download it is not asked for again while it stays in the
queue, unless its import finds none (ask_again): as it is copied in or unpacked, free space
falls by what it writes, which the room made already covers. Until a covered download has
landed its bytes still count against free space for the downloads that come after it, less
what the disk's fall in free space shows it has written.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from mediaman.domain.eviction.disks import LibraryDisk

if TYPE_CHECKING:
    from mediaman.domain.engine import api as engine_api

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
    #: ``notice_key`` of the title it is of, by which a notice names it.
    key: str = ""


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


def _by_path(folder: str, disks: Sequence[LibraryDisk]) -> LibraryDisk | None:
    """The disk with a library folder at the engine's *folder*, or whose folder's path ends
    as the engine's root folder (the title folder's parent) does; None when none, or more
    than one, is."""
    folder = os.path.normpath(folder)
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


def notice_key(key: engine_api.TitleKey) -> str:
    """The kind and TMDB id of a title, as an eviction notice stores it."""
    return f"{key.kind}:{key.tmdb_id}"


def room_is_made_on(folder: str, disks: Sequence[LibraryDisk]) -> bool:
    """Whether room is made for what lands in the engine's title *folder*: it is on a library
    disk mediaman can read, and not on a pool."""
    disk = _by_path(folder, disks)
    return disk is not None and disk.trusted and not disk.pooled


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
                    Landing(item.title, item.bytes, item.ref, notice_key(item.key))
                )
    for gone in [d for d in _room_made if d not in queued]:
        _let_go(gone)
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


def ask_again(download_ids: Iterable[str], *, but_on: Collection[str] = ()) -> None:
    """Let room be asked for again for *download_ids*, whose import found none: what was made
    was too small, or has been taken. A pass evicts only what free space is still short of.
    Those whose room was made on a disk in *but_on* are left as they are."""
    for download_id in download_ids:
        made = _room_made.get(download_id)
        if made is not None and made[0] not in but_on:
            _let_go(download_id)


def _let_go(download_id: str) -> None:
    """Forget the room made for a download, and take its bytes out of what is reserved.
    Which download wrote what cannot be told, so all of them go: with too little reserved a
    pass evicts less, never the same bytes twice."""
    disk_key, size = _room_made.pop(download_id)
    if reserve := _reserve.get(disk_key):
        reserve.left = max(reserve.left - size, 0)


def forget_room_made() -> None:
    _room_made.clear()
    _reserve.clear()
