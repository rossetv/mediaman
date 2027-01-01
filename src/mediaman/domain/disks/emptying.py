"""Stop using a disk: its titles move to the other disks, and then it can be unplugged.

``stop_using`` says first what does not fit and takes the person's leave to evict for it. From then
on ``carry_on``, each minute, queues one move at a time. While not all that is left fits, the titles
leave was given for are evicted, in the order of the disk's line; once it does, all of it moves.

One account, ``_account``, says what becomes of all that is on the disk: it is still to go, or it
stays and why. Once nothing is still to go the admins are told that the disk can be unplugged, and
it is called empty where nothing stays.

A title that cannot be read is downloaded again to another disk; its file here is ``parted.UNREAD``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from bisect import bisect_left
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from datetime import datetime, timedelta
from typing import NamedTuple, cast

from mediaman.domain.disks import absence, adding, claims, moves
from mediaman.domain.engine import current, placing, state
from mediaman.domain.engine.api import EngineUnavailable, Kind
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.library import parted, places, presence
from mediaman.domain.engine.search.space import Rooms
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.disks import LibraryDisk, library_disks
from mediaman.domain.eviction.line import Candidate, line_for
from mediaman.domain.eviction.playing import playing_now, plex_sessions
from mediaman.domain.eviction.run import evict_named
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.mail import disks as mail
from mediaman.platform.db import write_transaction
from mediaman.platform.storage.disk_reads import DiskReads, patiently
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.time import now_iso, now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

_GB = 1024**3
# A mount that hangs without an error must not stop the minute's job. A large library on a share
# takes longer to walk than anybody waits: what was found counts for some minutes.
_walks: DiskReads[tuple[set[str], dict[str, list[str]], list[str]]] = DiskReads(16, late_ttl=300.0)
_sizes: DiskReads[dict[str, int]] = DiskReads(16, keeps=False)
# So long an emptying leaves the room to the downloads that wait for it.
_AFTER_DOWNLOADS = timedelta(days=1)
# So long a library folder that cannot be read, or a title, may only be so for a moment.
_SHUT_FOR = timedelta(hours=1)
# A longer time between two looks, as while the disk was away, counts for nothing.
_LOOKS_WITHIN = timedelta(minutes=10)
# Since when each has been so at every look, and the last of them.
_shut_since: dict[str, tuple[datetime, datetime]] = {}
_unread_since: dict[tuple[int, str], tuple[datetime, datetime]] = {}
_ACTIVE = "('queued', 'copying', 'copied', 'switched')"
# What the line says of a title that is not to be evicted, whatever leave was given.
_NOT_EVICTED = ("kept", "not_reclaimable", "unreadable", "outside_folders")
# How a search ends that found no copy to take.
_NO_COPY = (
    "none_found",
    "none_taken",
    search_state.UNNAMED_PACKS,
    search_state.ALL_LEFT_OUT,
)
# Why something stays, for one and for several, to follow their names; {disk} is the disk's name.
_WHY = {
    "again": (
        "can’t be read on {disk}, so mediaman downloads it again.",
        "can’t be read on {disk}, so mediaman downloads them again.",
    ),
    "unread": (
        "can’t be read, so it stays on {disk}.",
        "can’t be read, so they stay on {disk}.",
    ),
    "other_item": (
        "couldn’t be moved: Plex would list it as another title.",
        "couldn’t be moved: Plex would list them as other titles.",
    ),
    "target_exists": (
        "couldn’t be moved: another file is in its place on the other disk.",
        "couldn’t be moved: other files are in their place on the other disk.",
    ),
    "permission": (
        "couldn’t be moved: mediaman may not read it here, or not write on the other disk.",
        "couldn’t be moved: mediaman may not read them here, or not write on the other disk.",
    ),
    "no_leave": (
        "couldn’t be moved: mediaman may not delete from its folder.",
        "couldn’t be moved: mediaman may not delete from their folders.",
    ),
    "delete_failed": (
        "is on your other disks now, but its old file can’t be deleted from {disk}.",
        "are on your other disks now, but their old files can’t be deleted from {disk}.",
    ),
    "copy_failed": ("couldn’t be copied.", "couldn’t be copied."),
    "unlisted": (
        "couldn’t be moved: Plex didn’t list the copy.",
        "couldn’t be moved: Plex didn’t list the copies.",
    ),
    "file_changed": (
        "couldn’t be moved: its file changed meanwhile.",
        "couldn’t be moved: their files changed meanwhile.",
    ),
    "not_a_file": (
        "couldn’t be moved: it is a link, not a file.",
        "couldn’t be moved: they are links, not files.",
    ),
    "two_copies": (
        "isn’t moved: it has a second copy.",
        "aren’t moved: they have second copies.",
    ),
    "no_room": (
        "doesn’t fit on your other disks.",
        "don’t fit on your other disks.",
    ),
    "no_place": (
        "can’t be moved: no other disk takes titles of its library.",
        "can’t be moved: no other disk takes titles of their libraries.",
    ),
    "download": (
        "is a download that waits on {disk}. See to it in Downloads.",
        "are downloads that wait on {disk}. See to them in Downloads.",
    ),
    "old_copy": (
        "is a copy mediaman no longer uses, so it stays on {disk}.",
        "are copies mediaman no longer uses, so they stay on {disk}.",
    ),
    "unknown": (
        "isn’t in mediaman, so it stays on {disk}. Move it yourself if you want to keep it.",
        "aren’t in mediaman, so they stay on {disk}. Move them yourself if you want to keep them.",
    ),
    "folder": (
        "can’t be opened, so mediaman can’t tell what is in it.",
        "can’t be opened, so mediaman can’t tell what is in them.",
    ),
}
_COULD_NOT = ("couldn’t be moved.", "couldn’t be moved.")


class Refused(Exception):
    """Why the disk is not emptied. *code* is for the page."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Would(NamedTuple):
    fits: bool
    #: The bytes the other disks have no room for.
    short_bytes: int
    #: How many titles would be evicted for it.
    evicts: int
    #: Whether what may not be evicted fits.
    kept_fit: bool
    #: A digest of the answer, which the press that gives leave sends back.
    seen: str
    #: False where nothing on the disk is up for eviction, kept or not.
    may_evict: bool = True
    #: How many titles would stay for want of room, as nothing can be deleted from the disk.
    stays: int = 0


class Stays(NamedTuple):
    """What stays on the disk for one reason."""

    #: Titles, or paths from above the library folder: ``unknown``, ``old_copy``, ``folder``, and
    #: a side file that carries no title's name.
    code: str
    names: list[str]
    #: The reason, to follow the names.
    said: str
    #: How many of them are titles that have no other file.
    titles: int = 0


class Left(NamedTuple):
    stays: list[Stays]
    #: All that can go from the disk has, and *stays* is what is left.
    rest_moved: bool
    #: The bytes of the titles that fit on no other disk.
    no_room_bytes: int = 0


class _Title(NamedTuple):
    """A film, or a season, with files on the disk."""

    title: moves.Title
    name: str
    size: int
    #: What the library lists it as.
    items: frozenset[str]
    paths: frozenset[str]
    #: Titles of one library go to the same folders.
    library: tuple[object, ...]


class _Found(NamedTuple):
    """All that is on the disk, from one reading of it."""

    titles: list[_Title]
    #: The other videos, and what cannot be opened, by path.
    unknown: list[str]
    old: list[str]
    closed: list[str]
    #: The files that are no video and go with no title, as the walk saw them.
    loose: list[str]
    #: The videos the walk saw.
    seen: set[str]


class _Account(NamedTuple):
    #: Those that fit on another disk, to be moved.
    pending: list[_Title]
    takes: dict[moves.Title, list[int]]
    spare: dict[int, int]
    #: The titles to be evicted, the next one first.
    line: list[Candidate]
    #: What leave was given for, the last to be evicted first.
    given: list[str]
    #: Whether something is still to go from the disk, or on its way to it.
    going: bool
    stays: list[Stays]
    no_room_bytes: int
    #: Those that cannot be read, to be downloaded again to another disk.
    again: set[moves.Title]


_ON_DISK = (
    "SELECT 'movie' AS kind, t.id, NULL AS season, t.title AS name, t.tmdb_id,"
    " t.plex_library_id, t.root_folder_id AS home, NULL AS series_type,"
    " p.root, p.folder, p.path, f.size_bytes AS size"
    " FROM engine_movies t JOIN engine_movie_files f ON f.id = t.file_id"
    " JOIN engine_file_places p ON p.kind = 'movie' AND p.file_id = f.id"
    " JOIN engine_root_folders r ON r.id = p.root_folder_id WHERE r.disk_id = :disk"
    " UNION SELECT 'tv', t.id, e.season_number, t.title, t.tmdb_id,"
    " t.plex_library_id, t.root_folder_id, t.series_type, p.root, p.folder, p.path, f.size_bytes"
    " FROM engine_episodes e JOIN engine_series t ON t.id = e.series_id"
    " JOIN engine_episode_files f ON f.id = e.file_id"
    " JOIN engine_file_places p ON p.kind = 'episode' AND p.file_id = f.id"
    " JOIN engine_root_folders r ON r.id = p.root_folder_id WHERE r.disk_id = :disk"
)


def _walked(disk: places.Disk) -> tuple[set[str], dict[str, list[str]], list[str]] | None:
    """The videos on the disk, the names of the other files by folder, and what cannot be opened;
    None where it does not answer."""

    def walk(_: str) -> tuple[set[str], dict[str, list[str]], list[str]]:
        seen: set[str] = set()
        others: dict[str, list[str]] = {}
        closed: list[str] = []

        def note(error: OSError) -> None:
            if not isinstance(error, FileNotFoundError):
                closed.append(error.filename)

        for root in disk.roots:
            for folder, names in moves.files_in(root.path, note):
                for name in names:
                    if moves.is_video(name):
                        seen.add(os.path.join(folder, name))
                    else:
                        others.setdefault(folder, []).append(name)
        return seen, others, closed

    return _walks.read(disk.path, walk)


def _found(conn: sqlite3.Connection, disk: places.Disk) -> _Found | None:
    """What is on the disk, which is there; None where it does not answer. A title is on it
    only by a file that is."""
    walked = _walked(disk)
    if walked is None:
        return None
    seen, beside, closed = walked
    recorded = conn.execute(_ON_DISK, {"disk": disk.id}).fetchall()
    # What the walk and the records do not both have may have come or gone since the walk.
    sizes = _sizes_of(disk, seen ^ {row["path"] for row in recorded})
    if sizes is None:
        return None
    rows: dict[moves.Title, list[sqlite3.Row]] = {}
    for row in recorded:
        if row["path"] in seen or row["path"] in sizes:
            rows.setdefault((row["kind"], row["id"], row["season"]), []).append(row)
    paths = {row["path"] for files in rows.values() for row in files}
    whose = _Whose(conn, rows)
    extras, old, unknown = whose.videos(sizes.keys() - paths)
    items: dict[tuple[bool, int, int | None], list[str]] = {}
    for item in conn.execute(
        "SELECT id, media_type, tmdb_id, season_number FROM media_items WHERE tmdb_id IS NOT NULL"
    ):
        film = item["media_type"] == "movie"
        key = (film, item["tmdb_id"], None if film else item["season_number"])
        items.setdefault(key, []).append(item["id"])
    titles = []
    for title, files in rows.items():
        first = files[0]
        listed = items.get((title[0] == "movie", first["tmdb_id"], title[2]), [])
        titles.append(
            _Title(
                title,
                _named(first["name"], title[2]),
                sum(row["size"] or 0 for row in files)
                + sum(sizes[path] for path in extras.get(title, ())),
                frozenset(listed),
                frozenset(row["path"] for row in files),
                (title[0], first["plex_library_id"], first["home"], first["series_type"]),
            )
        )
    # A title's own folder that cannot be opened is told by the title.
    closed = [c for c in closed if not any(path.startswith(c + os.sep) for path in paths)]
    return _Found(
        titles,
        sorted(unknown),
        sorted(old),
        sorted(closed),
        whose.loose(beside, seen),
        seen,
    )


class _Whose:
    """What goes with the titles on the disk, by the rules a move takes it by."""

    def __init__(
        self, conn: sqlite3.Connection, rows: dict[moves.Title, list[sqlite3.Row]]
    ) -> None:
        self._owners = moves.Owners(conn)
        files = {
            (title, row["root"], row["folder"], os.path.dirname(row["path"])): row["path"]
            for title, found in rows.items()
            for row in found
        }
        owned = {
            folder: title
            for (title, root, within, _), path in files.items()
            for folder in moves.own_folders(title[0], root, within, path)
        }
        self._alone = {f: title for f, title in owned.items() if self._owners.alone(title, f)}
        # What lies in a show's folder is told by its seasons while any is there.
        self._shows = {
            folder
            for folder, (kind, show, _) in owned.items()
            if kind == "tv" and self._owners.alone((kind, show, None), folder)
        }

    def videos(
        self, strays: Collection[str]
    ) -> tuple[dict[moves.Title, list[str]], list[str], list[str]]:
        """Of videos that are no title's present file: the extras that go with each title, the
        copies a title has no more, and those mediaman does not know."""
        extras: dict[moves.Title, list[str]] = {}
        old: list[str] = []
        unknown: list[str] = []
        for path in strays:
            if path in self._owners.paths:
                old.append(path)
            elif title := next(
                (self._alone[f] for f in moves.above(path) if f in self._alone), None
            ):
                extras.setdefault(title, []).append(path)
            else:
                unknown.append(path)
        return extras, old, unknown

    def loose(self, beside: dict[str, list[str]], videos: Collection[str]) -> list[str]:
        """The files *beside* the *videos*, by folder, that go with none of them."""
        settled = self._alone.keys() | self._shows
        left = {
            folder: names
            for folder, names in beside.items()
            if folder not in settled and settled.isdisjoint(moves.above(folder))
        }
        if not left:
            return []
        there: dict[str, list[str]] = {}
        for path in videos:
            folder, name = os.path.split(path)
            there.setdefault(folder, []).append(name)
        return [
            os.path.join(folder, name)
            for folder, names in left.items()
            for name in set(names) - moves.owners_of([*names, *there.get(folder, ())]).keys()
        ]


def _sizes_of(disk: places.Disk, paths: Collection[str]) -> dict[str, int] | None:
    """The size of each of *paths* that is on the disk now, or of which it cannot say; None where
    it does not answer."""
    if not paths:
        return {}

    def look(_: str) -> dict[str, int]:
        return {path: size for path in paths if (size := moves._size(path)) is not None}

    # One look for the same files: another is not to be answered with these.
    return _sizes.read("\0".join([disk.path, *sorted(paths)]), look)


def _named(name: str, season: int | None) -> str:
    return name if season is None else f"{name}, Season {season}"


def _name(conn: sqlite3.Connection, title: moves.Title) -> str:
    table = "engine_movies" if title[0] == "movie" else "engine_series"
    row = conn.execute(f"SELECT title FROM {table} WHERE id = ?", (title[1],)).fetchone()  # nosec B608
    return _named(row["title"] if row else "", title[2])


def _left_of(
    conn: sqlite3.Connection, disk: places.Disk, title: moves.Title, left: dict[str, str]
) -> dict[str, list[str]]:
    """How the files *left* of a title, by path with why, are named for each reason: by the film
    or the episode they are, or carry the name of, wherever that is now; any other by its path,
    or not at all while the title is named by a video of its own."""
    kind, title_id, season = title
    if kind == "movie":
        rows = conn.execute(
            "SELECT p.path, NULL, NULL FROM engine_movies m JOIN engine_file_places p"
            " ON p.kind = 'movie' AND p.title_id = m.id AND (p.file_id = m.file_id OR p.file_id IN"
            " (SELECT file_id FROM engine_parted_files WHERE kind = 'movie' AND slot_id = m.id))"
            " WHERE m.id = ?",
            (title_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT p.path, e.season_number, e.episode_number FROM engine_episodes e"
            " JOIN engine_file_places p ON p.kind = 'episode' AND p.title_id = e.series_id"
            " AND (p.file_id = e.file_id OR p.file_id IN"
            " (SELECT file_id FROM engine_parted_files WHERE kind = 'episode' AND slot_id = e.id))"
            " WHERE e.series_id = ? AND (? IS NULL OR e.season_number = ?)",
            (title_id, season, season),
        ).fetchall()
    named = {number: _name(conn, (kind, title_id, number)) for number in {row[1] for row in rows}}
    of: dict[str, dict[str, None]] = {}
    for path, number, episode in rows:
        name = named[number] if episode is None else f"{named[number]}, Episode {episode}"
        of.setdefault(os.path.basename(path), {})[name] = None
    videos = moves.owners_of([*{*of, *map(os.path.basename, left)}])
    itself = any(os.path.basename(path) in of for path in left)
    found: dict[str, dict[str, None]] = {}
    for path, why in left.items():
        folder, name = os.path.split(path)
        video = videos.get(name, name)
        if video in of:
            # What only stayed with its video is told with it.
            why = left.get(os.path.join(folder, video), why) if why == "old_copy" else why
            found.setdefault(why, {}).update(of[video])
        elif not itself:
            found.setdefault(why, {})[_from_library(disk, path)] = None
    return {why: list(names) for why, names in found.items()}


def _let_go(conn: sqlite3.Connection, disk_id: int) -> dict[moves.Title, dict[str, str]]:
    """The files on the disk that their titles have let go of, by path, with what is said of each:
    that it cannot be deleted, or still ``waits`` to be, or to be given back; that its title is
    downloaded again, or no copy was found; and that it is an old copy where nobody wants the
    title any more."""
    found: dict[moves.Title, dict[str, str]] = {}
    for row in conn.execute(
        "SELECT f.path, f.title_id, p.kind, p.slot_id, p.parted_at, p.why,"
        " e.season_number AS season, COALESCE(m.file_id, e.file_id) AS file_id,"
        " COALESCE(mf.added_at, ef.added_at, '') AS arrived FROM engine_parted_files p"
        " JOIN engine_file_places f ON f.kind = p.kind AND f.file_id = p.file_id"
        " JOIN engine_root_folders r ON r.id = f.root_folder_id"
        " LEFT JOIN engine_movies m ON p.kind = 'movie' AND m.id = p.slot_id"
        " LEFT JOIN engine_episodes e ON p.kind = 'episode' AND e.id = p.slot_id"
        " LEFT JOIN engine_movie_files mf ON mf.id = m.file_id"
        " LEFT JOIN engine_episode_files ef ON ef.id = e.file_id"
        " WHERE p.why IN (?, ?) AND r.disk_id = ?",
        (parted.LEFT, parted.UNREAD, disk_id),
    ).fetchall():
        kind = "movie" if row["kind"] == "movie" else "tv"
        codes = found.setdefault((kind, row["title_id"], row["season"]), {})
        if row["file_id"] is not None:
            since = max(row["parted_at"], row["arrived"])
            waits = moves.waits_to_go(row["path"], since)
            codes.setdefault(row["path"], "waits" if waits else "delete_failed")
            continue
        if row["why"] == parted.LEFT:
            codes[row["path"]] = "waits"
            continue
        if not search_state.is_wanted(conn, Unit(cast(Kind, kind), row["title_id"], row["season"])):
            codes[row["path"]] = "old_copy"
            continue
        search = conn.execute(
            "SELECT outcome FROM engine_search_jobs WHERE kind = ? AND title_id = ?"
            " AND (season_number IS ? OR season_number IS NULL) AND finished_at >= ?"
            " ORDER BY id DESC LIMIT 1",
            (kind, row["title_id"], row["season"], row["parted_at"]),
        ).fetchone()
        none = search is not None and search["outcome"] in _NO_COPY
        coming = parted._downloading(conn, row["kind"], row["slot_id"])
        codes[row["path"]] = "unread" if none and not coming else "again"
    return found


def _by_folder(disk: places.Disk, paths: Collection[str], videos: Collection[str]) -> list[str]:
    """The files at *paths*, those of a folder without any of the *videos* by the outermost such
    folder."""
    told: dict[str, None] = {}
    stops = {folder for path in (videos if paths else ()) for folder in moves.above(path)}
    stops |= {os.path.normpath(root.path) for root in disk.roots}
    for path in paths:
        while (folder := os.path.dirname(path)) not in stops:
            path = folder
        told[path] = None
    return sorted(told)


def _failed(conn: sqlite3.Connection, disk_id: int, since: str | None) -> dict[moves.Title, str]:
    """The titles not to be moved from the disk, with why: what failed in this emptying, but for
    what could not be read or found no room, and those Plex would list as another title, whenever
    that was."""
    rows = conn.execute(
        "SELECT kind, title_id, season, error FROM engine_moves WHERE state = 'failed'"
        " AND (error = 'other_item' OR (from_disk = ? AND updated_at >= ?"
        " AND error NOT IN ('unread', 'no_room')))"
        " ORDER BY error = 'other_item', id",
        (disk_id, since or "9999"),
    )
    return {(r["kind"], r["title_id"], r["season"]): r["error"] for r in rows}


def _too_large(conn: sqlite3.Connection, disk_id: int, since: str | None) -> dict[moves.Title, int]:
    """The bytes of the titles there was no room for in this emptying, with all that belongs to
    them: more than is on record."""
    rows = conn.execute(
        "SELECT kind, title_id, season, bytes_total FROM engine_moves WHERE state = 'failed'"
        " AND error = 'no_room' AND from_disk = ? AND updated_at >= ? ORDER BY id",
        (disk_id, since or "9999"),
    )
    return {(r["kind"], r["title_id"], r["season"]): r["bytes_total"] for r in rows}


def _two_copies(conn: sqlite3.Connection) -> set[moves.Title]:
    rows = conn.execute(
        "SELECT DISTINCT 'movie', slot_id, NULL FROM engine_parted_files WHERE kind = 'movie'"
        " UNION SELECT 'tv', e.series_id, e.season_number FROM engine_parted_files p"
        " JOIN engine_episodes e ON e.id = p.slot_id WHERE p.kind = 'episode'"
    ).fetchall()
    return {title for row in rows if claims.two_copies(conn, *(title := tuple(row)))}


def _account(conn: sqlite3.Connection, disk: places.Disk) -> _Account | None:
    """What becomes of all that is on a disk being emptied; None while the disk is away or does
    not answer."""
    away = set(presence.away(conn))
    row = conn.execute(
        "SELECT emptying_at, leave FROM engine_disks WHERE id = ?", (disk.id,)
    ).fetchone()
    if _out(conn, disk, away):
        return None
    found = _found(conn, disk)
    if found is None:
        return None
    failed = _failed(conn, disk.id, row["emptying_at"])
    unread = dict(moves.unread_of(conn, disk.id, row["emptying_at"] or "9999"))
    twice = _two_copies(conn)
    leave = frozenset(json.loads(row["leave"] or "[]"))
    # One that cannot be deleted is moved like the rest, or stays: its leave is in vain.
    leave -= {
        item
        for one in found.titles
        if one.items & leave and not all(parted.may_delete(path) for path in one.paths)
        for item in one.items
    }
    trusted: list[LibraryDisk] = []
    shut = {root.path for root in disk.roots if root.path in away}
    if _may_evict() and any(one.items & leave for one in found.titles):
        trusted, untrusted = _by_trust(conn, disk.id)
        shut |= untrusted
    lost = _for_long(_shut_since, shut, (root.path for root in disk.roots))
    active = conn.execute(
        "SELECT id, kind, title_id, season, from_disk, to_disk, state, files"
        f" FROM engine_moves WHERE state IN {_ACTIVE}"  # nosec B608
    ).fetchall()
    # A move out of such a folder waits for it, and nobody for the move.
    stuck = {
        r["id"]
        for r in active
        if r["from_disk"] == disk.id and _in_any(lost, (f["from"] for f in json.loads(r["files"])))
    }
    moving = {(r["kind"], r["title_id"], r["season"]) for r in active if r["id"] not in stuck}
    # Room that is made for a download is not filled first, or more would be evicted for it. Only
    # for a day: one that never gets its room holds up no emptying for good.
    began = parse_iso_utc(row["emptying_at"])
    after = began is not None and now_utc() - began < _AFTER_DOWNLOADS and _downloads_wait()
    larger = _too_large(conn, disk.id, row["emptying_at"])
    titles = [t._replace(size=max(t.size, larger.get(t.title, 0))) for t in found.titles]
    takes, spare = _rooms(conn, disk.id, titles, after=after)
    # A move that waits to begin is off no disk's free room yet, and the next one may pass it. One
    # there is no room for holds none.
    for r in active:
        if r["from_disk"] != disk.id or r["state"] != "queued" or r["id"] in stuck:
            continue
        of, to = (r["kind"], r["title_id"], r["season"]), r["to_disk"]
        size = sum(one.size for one in titles if of in (one.title, (*one.title[:2], None)))
        if to in spare and size <= spare[to]:
            spare[to] -= size
    still: list[_Title] = []
    held: set[moves.Title] = set()
    all_left: set[moves.Title] = set()
    waits: list[_Title] = []
    why: dict[str, list[str]] = {}
    of_title: Counter[str] = Counter()

    def stays(code: str, one: _Title) -> None:
        why.setdefault(code, []).append(one.name)
        of_title[code] += 1

    for one in titles:
        if one.title in moving or (*one.title[:2], None) in moving:
            held.add(one.title)
        elif one.title in failed:
            stays(failed[one.title], one)
        elif one.paths <= {p for p, of in unread.get(one.title, {}).items() if of == "unread"}:
            all_left.add(one.title)
            of_title["unread"] += not takes[one.title]
        elif one.title in twice:
            stays("two_copies", one)
        elif _in_any(lost, one.paths):
            stays("unread", one)
        elif _in_any(shut, one.paths):
            waits.append(one)
        else:
            still.append(one)

    # The line cannot be told without the folder of a title with leave.
    judged = not any(one.items & leave for one in waits)
    line: list[Candidate] = []
    if judged and any(one.items & leave for one in still):
        line = _line(conn, trusted)
        # A read that came late says nothing of the title, nor of its show's earlier seasons.
        unread_now = {
            (disk.id, c.media_item_id)
            for c in line
            if c.media_item_id in leave and (c.status == "unreadable" or c.reason == "error")
        }
        of_leave = {(disk.id, item) for item in leave}
        judged = unread_now == _for_long(_unread_since, unread_now, of_leave)
        if judged:
            # An earlier season waits with a later one that is only being watched or downloaded.
            busy = {
                c.show_rating_key
                for c in line
                if not c.evictable and c.status not in _NOT_EVICTED and c.show_rating_key
            }
            # One that is kept by now, or of which no copy is found, is moved like the rest.
            leave &= {
                c.media_item_id
                for c in line
                if c.status not in _NOT_EVICTED
                or (c.reason == "later_season_stays" and c.show_rating_key in busy)
            }
        else:
            line = []
    # No eviction makes room for a title that fits on no disk by itself.
    fits = not _unplaced(
        [t for t in still if t.items & leave or any(spare[d] >= t.size for d in takes[t.title])],
        takes,
        spare,
    )
    # Nothing is evicted, or given up, for room that may be back soon.
    settled = not after and not any(
        _out(conn, d, away) for d in places.disks(conn, "in_use") if d.id != disk.id
    )
    pending: list[_Title] = []
    no_room = 0
    for one in still:
        if one.items & leave and not (judged and fits):
            waits.append(one)
        elif any(spare[d] >= one.size for d in takes[one.title]):
            pending.append(one)
        elif not settled:
            waits.append(one)
        else:
            stays("no_room" if takes[one.title] else "no_place", one)
            no_room += one.size

    # Of a title that has moved, side files may be left.
    known = {one.title for one in found.titles} - all_left
    again = {title for title in all_left if takes[title]}
    for title in again:
        unread[title] = {p: "again" if c == "unread" else c for p, c in unread[title].items()}
    let_go = _let_go(conn, disk.id)
    for title, paths in let_go.items():
        unread[title] = unread.get(title, {}) | paths
    of_titles = {path for paths in unread.values() for path in paths}
    there = _sizes_of(disk, of_titles)
    # What lies beside several seasons may have been left by more than one of them.
    told: set[str] = set()
    deleting = False
    for title, paths in unread.items():
        if title in moving:
            continue
        stay = {
            path: code
            for path, code in (let_go.get(title, {}) if title in known else paths).items()
            if path not in told and (there is None or path in there)
        }
        told.update(stay)
        deleting = deleting or "waits" in stay.values()
        stay = {path: code for path, code in stay.items() if code != "waits"}
        for code, names in _left_of(conn, disk, title, stay).items():
            why.setdefault(code, []).extend(names)
    if waiting := _held_downloads(conn, disk.id):
        why["download"] = waiting
    # A title that is to be downloaded again is first to let go of its file here.
    going = bool(pending or waits or held or again or deleting) or _busy(conn, disk.id, stuck)
    if not going:
        # Until then some of these may only be on their way out.
        beside = {f for paths in let_go.values() for path in paths for f in moves.above(path)}
        beside -= {os.path.normpath(root.path) for root in disk.roots}
        # What lies in the folder of a title that has let go of its file is no stranger's.
        others = [p for p in found.loose if os.path.dirname(p) not in beside]
        loose = _sizes_of(disk, [path for path in others if path not in of_titles])
        if loose is None:
            return None
        unknown = [path for path in found.unknown if path not in of_titles]
        for code, strays in (
            ("old_copy", [path for path in found.old if path not in of_titles]),
            ("unknown", [*unknown, *_by_folder(disk, loose, found.seen)]),
            ("folder", found.closed),
        ):
            if strays:
                why.setdefault(code, []).extend(_from_library(disk, path) for path in strays)
    return _Account(
        pending,
        takes,
        spare,
        [c for c in line if c.media_item_id in leave] if settled and not fits else [],
        [c.media_item_id for c in reversed(line) if c.media_item_id in leave],
        going,
        [
            Stays(code, sorted(why[code]), _said(code, len(why[code]), disk.name), of_title[code])
            for code in sorted(why, key=[*_WHY, *why].index)
        ],
        no_room,
        again,
    )


def _in_any(folders: Collection[str], paths: Iterable[str]) -> bool:
    return any(path.startswith(folder + os.sep) for path in paths for folder in folders)


def _for_long[K](
    since: dict[K, tuple[datetime, datetime]], unread: Collection[K], every: Iterable[K]
) -> set[K]:
    """Those *unread* that have been so for long enough, at each look at *every* one of them."""
    now = now_utc()
    for one in every:
        if one not in unread:
            since.pop(one, None)
    long: set[K] = set()
    for one in unread:
        first, last = since.get(one, (now, now))
        if now - last > _LOOKS_WITHIN:
            first = now
        since[one] = (first, now)
        if now - first >= _SHUT_FOR:
            long.add(one)
    return long


def _out(conn: sqlite3.Connection, disk: places.Disk, away: set[str]) -> bool:
    """Whether the disk is out, or may only be waking. One folder of it that is closed, or was
    emptied, does not make it so."""
    row = conn.execute("SELECT away_since FROM engine_disks WHERE id = ?", (disk.id,)).fetchone()
    return row["away_since"] is not None or (
        bool(disk.roots)
        and (
            absence._there(conn, disk, away) is not True
            or any(r.path in away and presence.waking(r.path) for r in disk.roots)
        )
    )


def _from_library(disk: places.Disk, path: str) -> str:
    """The *path* from above the library folder it is in."""
    root = next(r.path for r in disk.roots if path == r.path or path.startswith(r.path + os.sep))
    return os.path.relpath(path, os.path.dirname(root))


def _said(code: str, count: int, disk_name: str) -> str:
    return _WHY.get(code, _COULD_NOT)[count > 1].format(disk=disk_name)


def left(conn: sqlite3.Connection, disk_id: int) -> Left:
    """What stays on a disk that is being emptied and why, and whether the rest has moved."""
    disk = places.disk(conn, disk_id)
    account = _account(conn, disk) if disk and disk.state == "emptying" else None
    if account is None:
        return Left([], False)
    rest_moved = bool(account.stays) and not account.going
    return Left(account.stays, rest_moved, account.no_room_bytes)


def _busy(conn: sqlite3.Connection, disk_id: int, stuck: Collection[int]) -> bool:
    """Whether a move from or to the disk, but for the *stuck* ones, or a download onto it, is not
    over."""
    under_way = conn.execute(
        f"SELECT id FROM engine_moves WHERE (from_disk = ? OR to_disk = ?) AND state IN {_ACTIVE}",  # nosec B608
        (disk_id, disk_id),
    )
    if any(move_id not in stuck for (move_id,) in under_way):
        return True
    return (
        conn.execute(
            "SELECT 1 FROM engine_grabs g JOIN engine_grab_places p ON p.grab_id = g.id"
            " JOIN engine_root_folders r ON r.id = p.root_folder_id"
            " WHERE r.disk_id = ? AND g.state NOT IN ('imported', 'failed', 'cancelled')",
            (disk_id,),
        ).fetchone()
        is not None
    )


def _held_downloads(conn: sqlite3.Connection, disk_id: int) -> list[str]:
    """The titles of the downloads headed for the disk that wait for something to be put right."""
    rows = conn.execute(
        "SELECT DISTINCT COALESCE(m.title, s.title, g.release_title) FROM engine_grabs g"
        " JOIN engine_grab_places p ON p.grab_id = g.id"
        " JOIN engine_root_folders r ON r.id = p.root_folder_id"
        " LEFT JOIN engine_movies m ON g.kind = 'movie' AND m.id = g.title_id"
        " LEFT JOIN engine_series s ON g.kind = 'tv' AND s.id = g.title_id"
        " WHERE r.disk_id = ? AND g.state = 'held'",
        (disk_id,),
    )
    return [name for (name,) in rows]


def _downloads_wait() -> bool:
    """Whether a download waits for its room to be made."""
    try:
        return bool(current.engine().wishes())
    except EngineUnavailable:
        return False


# What the other disks take.


def _rooms(
    conn: sqlite3.Connection, disk_id: int, titles: Sequence[_Title], *, after: bool = False
) -> tuple[dict[moves.Title, list[int]], dict[int, int]]:
    """For each title the other disks that may take it, and what each disk has free beyond its
    keep-free amount; *after* the downloads that wait for their room to be made."""
    rooms = Rooms(conn, upgrade=after)
    keep = read_eviction_config(conn).keep_free_gb * _GB
    spare: dict[int, int] = {}
    of_library: dict[tuple[object, ...], list[int]] = {}
    for one in titles:
        if one.library in of_library:
            continue
        kind, title_id, season = one.title
        of_library[one.library] = []
        for root in placing.shared_roots(conn, Unit(cast(Kind, kind), title_id, season)) or []:
            if root.disk_id is None or root.disk_id == disk_id:
                continue
            if root.disk_id not in spare:
                free = rooms.left_on(root.path)
                spare[root.disk_id] = 0 if free is None else free - keep
            of_library[one.library].append(root.disk_id)
    return {one.title: of_library[one.library] for one in titles}, spare


def _unplaced(
    titles: Sequence[_Title], takes: dict[moves.Title, list[int]], spare: dict[int, int]
) -> list[_Title]:
    """The titles that find no room, each whole on one disk, the largest placed first."""
    return _place(titles, takes, dict(spare))


def _place(
    titles: Sequence[_Title], takes: dict[moves.Title, list[int]], free: dict[int, int]
) -> list[_Title]:
    """``_unplaced``, which takes what it places off *free*."""
    over = []
    for one in sorted(titles, key=lambda t: -t.size):
        fitting = [d for d in takes[one.title] if free[d] >= one.size]
        if fitting:
            free[max(fitting, key=lambda d: free[d])] -= one.size
        else:
            over.append(one)
    return over


def _take_off_others(conn: sqlite3.Connection, disk_id: int, spare: dict[int, int]) -> None:
    """Take off *spare* what the other disks being emptied have still to move."""
    for other in places.disks(conn, "emptying"):
        if _out(conn, other, set(presence.away(conn))) or (found := _found(conn, other)) is None:
            continue
        leave = frozenset(
            json.loads(
                conn.execute("SELECT leave FROM engine_disks WHERE id = ?", (other.id,)).fetchone()[
                    "leave"
                ]
                or "[]"
            )
        )
        # What is being written is off the free room already.
        begun = {
            (r["kind"], r["title_id"], r["season"])
            for r in conn.execute(
                "SELECT kind, title_id, season FROM engine_moves WHERE from_disk = ?"
                " AND state IN ('copying', 'copied', 'switched')",
                (other.id,),
            )
        }
        stays = begun | _failed(conn, other.id, None).keys()
        titles = [t for t in found.titles if t.title not in stays and not t.items & leave]
        takes, free = _rooms(conn, other.id, titles)
        free |= spare
        takes = {title: [d for d in on if d != disk_id] for title, on in takes.items()}
        _place(titles, takes, free)
        spare.update({d: free[d] for d in spare})


def _by_trust(conn: sqlite3.Connection, disk_id: int) -> tuple[list[LibraryDisk], set[str]]:
    """The disk as eviction reads it, and those of its folders it has no reading of to trust."""
    read = [disk for disk in library_disks(conn) if disk.disk_id == disk_id]
    return (
        [disk for disk in read if disk.trusted],
        {folder for disk in read if not disk.trusted for folder in disk.folders},
    )


def _line(conn: sqlite3.Connection, trusted: Sequence[LibraryDisk]) -> list[Candidate]:
    """The disk's line of titles, the next to be evicted first; Plex is not asked."""
    try:
        queue = current.engine().queue()
    except EngineUnavailable:
        queue = None
    return [
        candidate
        for disk in trusted
        for candidate in line_for(conn, disk, playing=playing_now(conn, lambda: ()), queue=queue)
    ]


def _may_evict() -> bool:
    return engine_mode() == "on" and not library_still_in_arr()


def _plan(conn: sqlite3.Connection, disk: places.Disk) -> tuple[Would, list[str]]:
    """What stopping would take, and the titles it would evict, as the library lists them."""
    disk_id = disk.id
    stays = _failed(conn, disk_id, None)
    silent = Refused("silent", f"{disk.name} doesn’t answer just now. Try again later.")
    # A person waits for this answer: a sleeping disk may take its time.
    with patiently():
        found = _found(conn, disk)
        if found is None:
            raise silent
        # What lies in a library folder that is closed stays as it is.
        shut = {root.path for root in disk.roots} & set(presence.away(conn))
        titles = [t for t in found.titles if t.title not in stays and not _in_any(shut, t.paths)]
        takes, spare = _rooms(conn, disk_id, titles)
        _take_off_others(conn, disk_id, spare)
    over = _unplaced(titles, takes, spare)
    evicted: list[_Title] = []
    kept_fit = may_evict = True
    # No eviction makes room on a disk that lets nothing be deleted: what fits moves all the same.
    shut_in = bool(over) and not any(parted.may_delete(p) for t in titles for p in t.paths)
    staying = len(over) if shut_in else 0
    if over and not 0 < staying < len(titles):
        by_item = {item: t for t in titles for item in t.items}
        trusted, untrusted = _by_trust(conn, disk_id) if _may_evict() else ([], set())
        if any(_in_any(untrusted, t.paths) for t in titles):
            raise silent
        line = _line(conn, trusted)
        going = dict.fromkeys(
            one
            for c in line
            if c.evictable
            and (one := by_item.get(c.media_item_id))
            and all(parted.may_delete(path) for path in one.paths)
        )

        def fits_without(count: int) -> bool:
            gone = {t.title for t in list(going)[:count]}
            return not _unplaced([t for t in titles if t.title not in gone], takes, spare)

        may_evict = shut_in or bool(line)
        kept_fit = fits_without(len(going))
        evicted = list(going)[: bisect_left(range(len(going)), True, key=fits_without)]
    ids = sorted(item for t in evicted for item in t.items)
    answer = json.dumps([disk_id, not over, kept_fit, ids, staying])
    seen = hashlib.sha256(answer.encode()).hexdigest()
    short = sum(t.size for t in over)
    return Would(not over, short, len(evicted), kept_fit, seen[:16], may_evict, staying), ids


def would(conn: sqlite3.Connection, disk_id: int) -> Would:
    """Whether what is on the disk fits on the others, and if not, what would be evicted."""
    disk = places.disk(conn, disk_id)
    if disk is None:
        raise Refused("not_in_use", "This disk can’t be emptied now.")
    return _plan(conn, disk)[0]


# What a person presses.


def stop_using(
    conn: sqlite3.Connection,
    disk_id: int,
    *,
    evict: bool = False,
    seen: str | None = None,
) -> None:
    """Begin to empty the disk. Where the other disks have too little room, *evict* and the
    ``seen`` of what ``would`` said give leave to evict those titles, or to leave them there.
    Raises Refused."""
    disk = places.disk(conn, disk_id)
    if disk is None or disk.state != "in_use":
        raise Refused("not_in_use", "This disk can’t be emptied now.")
    if not any(d.id != disk_id for d in places.disks(conn, "in_use")):
        raise Refused("last_disk", "It is the only disk in use.")
    if _out(conn, disk, set(presence.away(conn))):
        raise Refused("away", f"{disk.name} is away. Plug it in first.")
    found, ids = _plan(conn, disk)
    if not found.kept_fit and not found.may_evict:
        raise Refused(
            "no_space", "The other disks have too little room. Add a disk, or make room on them."
        )
    if not found.kept_fit:
        raise Refused(
            "kept_dont_fit",
            f"What has to stay on {disk.name} doesn’t fit on the other disks."
            " Add a disk, or make room on them.",
        )
    if not found.fits and (not evict or seen != found.seen):
        raise Refused("no_room", "The other disks have too little room.")
    with write_transaction(conn):
        done = conn.execute(
            "UPDATE engine_disks SET state = 'emptying', emptying_at = ?, leave = ?"
            " WHERE id = ? AND state = 'in_use'",
            (now_iso(), json.dumps(ids) if ids else None, disk_id),
        )
    if not done.rowcount:
        raise Refused("not_in_use", "This disk can’t be emptied now.")


def keep_using(conn: sqlite3.Connection, disk_id: int) -> None:
    """End an emptying: what has moved stays where it is, and the leave to evict ends."""
    _use(conn, disk_id, "emptying")
    rows = conn.execute(
        f"SELECT id FROM engine_moves WHERE from_disk = ? AND why = 'emptying' AND state IN {_ACTIVE}",  # nosec B608
        (disk_id,),
    ).fetchall()
    for row in rows:
        moves.cancel(conn, row["id"])


def use_again(conn: sqlite3.Connection, disk_id: int) -> None:
    """Take an emptied disk back into use."""
    _use(conn, disk_id, "empty")


def _use(conn: sqlite3.Connection, disk_id: int, was: str) -> None:
    with write_transaction(conn):
        done = conn.execute(
            "UPDATE engine_disks SET state = 'in_use', emptying_at = NULL, leave = NULL"
            " WHERE id = ? AND state = ?",
            (disk_id, was),
        )
        if done.rowcount:
            adding.taken_back(conn, disk_id)
    if not done.rowcount:
        raise Refused("not_now", "This disk can’t be taken back into use now.")


# Each minute.


def carry_on(conn: sqlite3.Connection, secret_key: str, *, now: datetime) -> None:
    """Take each emptying a step further, and tell the admins of a disk that can be unplugged.
    To be called outside a write transaction."""
    with patiently():
        _carry_on(conn, secret_key, now)


def _carry_on(conn: sqlite3.Connection, secret_key: str, now: datetime) -> None:
    for disk in places.disks(conn, "emptying"):
        if not _out(conn, disk, set(presence.away(conn))):
            # Before anything is searched for whose old file here is its only one again.
            parted.rejoin(conn, disk.id)
        account = _account(conn, disk)
        if account is None:
            continue
        if account.again and _get_again(conn, disk.id, account.again):
            continue  # The account says nothing of it yet.
        if account.going:
            _step(conn, disk, account, secret_key)
        elif account.stays:
            _tell(conn, disk, secret_key, now, account.stays)
        elif not _out(conn, disk, set(presence.away(conn))):  # pulled as it was being read
            _call_empty(conn, disk.id)
    for disk in places.disks(conn, "empty"):
        _tell(conn, disk, secret_key, now, [])


def _tell(
    conn: sqlite3.Connection,
    disk: places.Disk,
    secret_key: str,
    now: datetime,
    stays: list[Stays],
) -> None:
    """The mail that the disk can be unplugged, once for one emptying."""
    row = conn.execute("SELECT emptying_at FROM engine_disks WHERE id = ?", (disk.id,)).fetchone()
    mail.send(
        conn,
        secret_key,
        "unplug",
        disk.name,
        once=f"{disk.id}:{row['emptying_at']}",
        stays=[(why.names, why.said) for why in stays],
        now=now,
    )


def _step(conn: sqlite3.Connection, disk: places.Disk, account: _Account, secret_key: str) -> None:
    # One at a time; a move that waits for something of its own lets another by.
    holds = ", ".join("?" * len(moves.HOLDS_ALL))
    if conn.execute(
        f"SELECT 1 FROM engine_moves WHERE state IN {_ACTIVE}"  # nosec B608
        f" AND (error IS NULL OR error IN ({holds}))",
        moves.HOLDS_ALL,
    ).fetchone():
        return
    if not _queue_one(conn, disk.id, account) and account.line:
        _evict_one(conn, disk.id, account.line, secret_key)


def _queue_one(conn: sqlite3.Connection, disk_id: int, account: _Account) -> bool:
    """Queue the move of one title that fits: one leave was not given for, the largest first,
    else the one of the others that would be evicted last, so that those left still can be."""
    spare = account.spare
    order = {item: at for at, item in enumerate(account.given)}
    others = sorted(
        (t for t in account.pending if not t.items & order.keys()), key=lambda t: -t.size
    )
    given = sorted(
        (t for t in account.pending if t.items & order.keys()),
        key=lambda t: min(order[item] for item in t.items & order.keys()),
    )
    for one in (*others, *given):
        fitting = [d for d in account.takes[one.title] if spare[d] >= one.size]
        for target in sorted(fitting, key=lambda d: -spare[d]):
            move_id = moves.queue(conn, one.title, disk_id, target, "emptying")
            if move_id is None:
                continue
            # Stopped while it was being queued.
            state = conn.execute(
                "SELECT state FROM engine_disks WHERE id = ?", (disk_id,)
            ).fetchone()
            if state["state"] != "emptying":
                moves.cancel(conn, move_id)
            return True
    return False


def _evict_one(
    conn: sqlite3.Connection,
    disk_id: int,
    line: list[Candidate],
    secret_key: str,
) -> None:
    """Evict the first of the *line* that can go."""
    silent = False

    def sessions() -> list[PlexSession]:
        nonlocal silent
        try:
            return plex_sessions(conn, secret_key)
        except Exception:
            silent = True
            raise

    for candidate in line:
        if silent:
            return
        if candidate.evictable and evict_named(
            conn,
            [candidate.media_item_id],
            disk_id=disk_id,
            secret_key=secret_key,
            read_sessions=sessions,
        ):
            return


def _get_again(conn: sqlite3.Connection, disk_id: int, titles: Collection[moves.Title]) -> bool:
    """Have each of *titles* that nothing else is done to let go of its files on the disk and
    searched for, as one somebody asks for again; whether any has."""
    done = False
    for one in absence._holds(conn, disk_id):
        title = (one.kind, one.title_id, one.season)
        if title not in titles:
            continue
        now = now_iso()
        movie = one.season is None
        with write_transaction(conn):
            if claims.held(conn, *title):
                continue
            parted.part(conn, "movie" if movie else "episode", one.slots, parted.UNREAD)
            if one.season is not None:
                absence._switch_on(conn, one.title_id, one.season)
            conn.executemany(
                f"UPDATE {'engine_movies' if movie else 'engine_episodes'} SET monitored = 1"  # nosec B608
                " WHERE id = ?",
                [(slot,) for slot in one.slots],
            )
            season = -1 if one.season is None else one.season
            conn.execute(state.RESET_ATTEMPTS_SQL, (one.kind, one.title_id, season, now))
        # Stopped before this, it is still looked for as all that is wanted is.
        unit = Unit(cast(Kind, one.kind), one.title_id, one.season)
        search_state.enqueue(conn, unit, "press", now)
        done = True
    return done


def _call_empty(conn: sqlite3.Connection, disk_id: int) -> None:
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_disks SET state = 'empty', leave = NULL"
            " WHERE id = ? AND state = 'emptying'",
            (disk_id,),
        )
