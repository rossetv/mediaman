"""What the download engine is about to put on each library disk.

The engine names each download's title folder, and how much of it is still to be written. A
download is tied to a disk by that folder alone: the library folder at that path, else the one
whose path ends as the engine's root folder does (``/movies`` and ``/media/movies``).

Nothing is remembered of the room made for a download: while it is unwritten it is asked for,
and as it is written what is left falls with the disk's free space, so no byte counts twice. A
release too large for the space free is asked for in the same way before it is fetched.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from mediaman.domain.eviction.disks import LibraryDisk, disk_of_path
from mediaman.domain.eviction.removed import There

if TYPE_CHECKING:
    from mediaman.domain.engine import api as engine_api


@dataclass(frozen=True)
class Landing:
    """A download about to land, and the bytes it has still to write on the disk."""

    title: str
    bytes: int
    download_id: str = ""
    #: ``notice_key`` of the title it is of, by which a notice names it.
    key: str = ""
    #: Whether none of it stays on the disk: its library is on another.
    passing: bool = False
    #: What must be free at once for it to be written at all.
    at_once: int = 0
    #: What of it is on the disk already, for good.
    written: int = 0
    #: Whether nothing of it is there until those before it are done.
    waits: bool = False
    #: Whether it is a better copy nobody asked for, still being downloaded: it gives up its room
    #: before a title goes.
    yields: bool = False
    #: Whether it is not fetched yet, and will be only once there is room for it.
    wish: bool = False
    #: The files its import deletes from the disk.
    replaces: tuple[engine_api.OldFile, ...] = ()

    @property
    def id(self) -> tuple[str, bool]:
        """Its own on one disk, which one download may both pass through and stay on."""
        return self.download_id, self.passing

    @property
    def gives(self) -> int:
        """What its import frees."""
        return sum(old.bytes for old in self.replaces)


@dataclass(frozen=True)
class Incoming:
    """What downloads still do to one disk: those with something to write there, the bytes of
    any there now that go by themselves, and the files those written whole are to replace."""

    landings: tuple[Landing, ...] = ()
    leaving: int = 0
    #: What of ``leaving`` is only known from before, as the download client is silent.
    unsure: int = 0
    replaces: tuple[engine_api.OldFile, ...] = ()
    #: What each download has there now, by its id: what goes by itself, and what stays.
    there: Mapping[str, tuple[int, int]] = field(default_factory=dict)

    def without(self, download_id: str) -> Incoming:
        """The same but for that download and what is there of it."""
        going, _ = self.there.get(download_id, (0, 0))
        return replace(
            self,
            landings=tuple(one for one in self.landings if one.download_id != download_id),
            leaving=max(self.leaving - going, 0),
        )

    def counting(self, goes: Callable[[engine_api.OldFile], bool]) -> Incoming:
        """The same, with only the files to be replaced that *goes* says will go."""
        return replace(
            self,
            landings=tuple(
                replace(one, replaces=tuple(filter(goes, one.replaces))) for one in self.landings
            ),
            replaces=tuple(filter(goes, self.replaces)),
        )


@dataclass(frozen=True)
class CannotTell:
    """A download whose disk, or whose need, mediaman cannot tell; nothing is evicted for it."""

    title: str
    reason: str
    #: Whether an admin can put it right, with the library's folder or its disk.
    admin_fixes: bool = False
    #: The download's title, as a notice keys it.
    key: str | None = None


@dataclass(frozen=True)
class IncomingReport:
    by_disk: Mapping[str, Incoming]
    cannot_tell: tuple[CannotTell, ...]

    def there(self) -> There:
        """By download, what of it is on each disk now."""
        found: There = {}
        for key, incoming in self.by_disk.items():
            for ref, held in incoming.there.items():
                found.setdefault(ref, {})[key] = held
        return found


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
    by_root: Mapping[str, Sequence[engine_api.Landing]],
    disks: Sequence[LibraryDisk],
    uses: Mapping[str, tuple[engine_api.DiskUse, ...] | None],
    wishes: Sequence[tuple[engine_api.Landing, tuple[engine_api.DiskUse, ...]]] = (),
    known: Mapping[str, Mapping[str, tuple[int, int]]] | None = None,
) -> IncomingReport:
    """What the downloads still do to each disk, those that have begun first and *wishes*, the
    releases that wait for room, last, and the downloads of which that cannot be told. *by_root*
    is the download engine's ``landing_by_disk``, and *uses* its ``still_to_write``. *known* is
    what was on each disk of those of which nothing can be told now, as while the client is down.

    While the disk of its library is away a download asks for no room. What it has on another
    disk still counts as leaving that by itself, or a title would go there for each look the first
    disk misses, until that has long been away. One never measured may have all of it anywhere."""
    landings: dict[str, list[Landing]] = {}
    leaving: dict[str, int] = {}
    unsure: dict[str, int] = {}
    there: dict[str, dict[str, tuple[int, int]]] = {}
    replaces: dict[str, list[engine_api.OldFile]] = {}
    cannot: list[CannotTell] = []

    def on(use: engine_api.DiskUse, home: LibraryDisk | None) -> LibraryDisk | None:
        disk = _by_path(f"{use.folder}/-", disks) if use.passing else home
        return disk if disk is not None and disk.trusted and not disk.pooled else None

    fetched = [(item, uses.get(item.ref, ())) for items in by_root.values() for item in items]
    for item, found, wish in [
        *((*one, False) for one in fetched),
        *((*one, True) for one in wishes),
    ]:
        home = _by_path(item.folder, disks)
        silent = found is None or all(u.guessed and not (u.left or u.leaving) for u in found)
        for use in found or ():
            if silent or wish or (disk := on(use, home)) is None:
                continue
            goes, stays = there.setdefault(disk.disk_key, {}).get(item.ref, (0, 0))
            # What passes through is all counted as leaving.
            stays += 0 if use.passing else max(item.bytes - use.left, 0)
            there[disk.disk_key][item.ref] = goes + use.leaving, stays
        if found is not None and not any(
            u.left or u.leaving or u.guessed or u.replaces for u in found
        ):
            continue
        why = _untold(home, found)
        if why and wish:
            continue  # nothing goes for it, and it is told as having no room
        if why:
            cannot.append(CannotTell(item.title, *why, key=notice_key(item.key)))
        away = home is not None and not home.trusted
        if home is not None and home.long_away:
            continue
        if silent:
            held = (known or {}).get(item.ref)
            if held is None and away:
                held = {d.disk_key: (item.bytes, 0) for d in disks if d.trusted and not d.pooled}
                # Kept as well, for when it is stopped before anything can be told.
                for key, guess in held.items():
                    there.setdefault(key, {})[item.ref] = guess
            for folder, (going, _) in (held or {}).items():
                # The disk may go by another of its folders since; one not told may be any.
                at = disk_of_path(folder, list(disks))
                for key in [at.disk_key] if at else [each.disk_key for each in disks]:
                    leaving[key] = leaving.get(key, 0) + going
                    # Of one whose own disk is away that is told, and not the client's silence.
                    unsure[key] = unsure.get(key, 0) + (0 if away else going)
        for use in found or ():
            if (disk := on(use, home)) is None:
                continue
            key = disk.disk_key
            leaving[key] = leaving.get(key, 0) + use.leaving
            if away:
                continue
            if use.left:
                landings.setdefault(key, []).append(
                    Landing(
                        item.title,
                        use.left,
                        item.ref,
                        notice_key(item.key),
                        passing=use.passing,
                        at_once=use.at_once,
                        written=max(item.bytes - use.left, 0),
                        waits=use.waits,
                        yields=item.unasked and not use.fetched,
                        wish=wish,
                        replaces=use.replaces,
                    )
                )
            else:
                replaces.setdefault(key, []).extend(use.replaces)
    return IncomingReport(
        {
            key: Incoming(
                tuple(sorted(landings.get(key, ()), key=lambda one: (one.wish, not one.written))),
                leaving.get(key, 0),
                unsure.get(key, 0),
                tuple(replaces.get(key, ())),
                there.get(key, {}),
            )
            for key in leaving.keys() | there.keys()
        },
        tuple(cannot),
    )


def _untold(
    home: LibraryDisk | None, uses: tuple[engine_api.DiskUse, ...] | None
) -> tuple[str, bool] | None:
    """Why mediaman cannot tell the room a download needs on the disk of its library, *home*,
    and whether an admin can put that right; None where it can tell."""
    if home is None:
        return "Going to a folder on no library disk", True
    if not home.trusted:
        return "Going to a disk mediaman cannot read", True
    if home.pooled:
        why = "Going to a pooled disk, where mediaman cannot tell which drive each file lands on"
        return why, False
    if uses is None:
        why = "The size still to come cannot be read, so nothing is evicted to make room"
        return why, False
    if any(use.guessed for use in uses):
        why = "What NZBGet has downloaded cannot be found, so no more is evicted for that part"
        return why, False
    return None
