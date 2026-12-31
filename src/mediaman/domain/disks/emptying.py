"""Stop using a disk: its titles move to the other disks, and then it can be unplugged.

``stop_using`` says first what does not fit and takes the person's leave to evict for it. From then
on ``carry_on``, each minute, queues one move at a time and evicts a title leave was given for only
where nothing more fits.

One account, ``_account``, says what becomes of all that is on the disk: it is still to go, or it
stays and why. Once nothing is still to go the admins are told that the disk can be unplugged, and
it is called empty where nothing stays.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from bisect import bisect_left
from collections.abc import Sequence
from datetime import datetime
from typing import NamedTuple, cast

from mediaman.domain.disks import absence, claims, moves
from mediaman.domain.engine import current, placing
from mediaman.domain.engine.api import EngineUnavailable, Kind
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.library import places, presence
from mediaman.domain.engine.search.space import Rooms
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.disks import library_disks
from mediaman.domain.eviction.line import Candidate, line_for
from mediaman.domain.eviction.playing import playing_now, plex_sessions
from mediaman.domain.eviction.run import evict_named
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.mail import disks as mail
from mediaman.platform.db import write_transaction
from mediaman.platform.storage.disk_reads import DiskReads, patiently
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.time import now_iso, parse_iso_utc

logger = logging.getLogger(__name__)

_GB = 1024**3
# A mount that hangs without an error must not stop the minute's job. Nothing is kept: a disk
# is called empty only by what is on it now.
_walks: DiskReads[tuple[set[str], list[str]]] = DiskReads(16, keeps=False)
_ACTIVE = "('queued', 'copying', 'copied', 'switched')"
# What the line says of a title that is not to be evicted, whatever leave was given.
_NOT_EVICTED = ("kept", "not_reclaimable", "unreadable", "outside_folders")
# Why something stays, for one and for several, to follow their names; {disk} is the disk's name.
_WHY = {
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
        "couldn’t be moved: its files on {disk} can’t be deleted.",
        "couldn’t be moved: their files on {disk} can’t be deleted.",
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


class Stays(NamedTuple):
    """What stays on the disk for one reason."""

    #: Titles, or paths from above the library folder: ``unknown``, ``old_copy``, ``folder``.
    code: str
    names: list[str]
    #: The reason, to follow the names.
    said: str


class Left(NamedTuple):
    stays: list[Stays]
    #: All that can go from the disk has, and *stays* is what is left.
    rest_moved: bool


class _Title(NamedTuple):
    """A film, or a season, with files on the disk."""

    title: moves.Title
    name: str
    size: int
    #: What the library lists it as.
    items: frozenset[str]
    #: Its latest watch or its arrival.
    touched: datetime | None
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


class _Account(NamedTuple):
    #: Those that fit on another disk, to be moved.
    pending: list[_Title]
    takes: dict[moves.Title, list[int]]
    spare: dict[int, int]
    #: The disk's line where a title that does not fit may be evicted for it, and which those are.
    line: list[Candidate]
    leave: frozenset[str]
    #: Whether something is still to go from the disk, or on its way to it.
    going: bool
    stays: list[Stays]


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


def _videos(disk: places.Disk) -> tuple[set[str], list[str]] | None:
    """The videos on the disk and what cannot be opened; None where it does not answer."""

    def walk(_: str) -> tuple[set[str], list[str]]:
        seen: set[str] = set()
        closed: list[str] = []

        def note(error: OSError) -> None:
            if not isinstance(error, FileNotFoundError):
                closed.append(error.filename)

        for root in disk.roots:
            seen.update(moves.videos_in(root.path, note))
        return seen, closed

    return _walks.read(disk.path, walk)


def _found(conn: sqlite3.Connection, disk: places.Disk) -> _Found | None:
    """What is on the disk, which is there; None where it does not answer. A title is on it
    only by a file that is."""
    walked = _videos(disk)
    if walked is None:
        return None
    seen, closed = walked
    rows: dict[moves.Title, list[sqlite3.Row]] = {}
    for row in conn.execute(_ON_DISK, {"disk": disk.id}):
        if row["path"] in seen or _there(row["path"]):
            rows.setdefault((row["kind"], row["id"], row["season"]), []).append(row)
    paths = {row["path"] for files in rows.values() for row in files}
    extras, old, unknown = _others(conn, seen - paths, rows)
    items: dict[tuple[bool, int, int | None], list[sqlite3.Row]] = {}
    for item in conn.execute(
        "SELECT id, media_type, tmdb_id, season_number, added_at, last_watched_at FROM media_items"
        " WHERE tmdb_id IS NOT NULL"
    ):
        film = item["media_type"] == "movie"
        key = (film, item["tmdb_id"], None if film else item["season_number"])
        items.setdefault(key, []).append(item)
    titles = []
    for title, files in rows.items():
        first = files[0]
        listed = items.get((title[0] == "movie", first["tmdb_id"], title[2]), [])
        touched = [
            at
            for item in listed
            for raw in (item["added_at"], item["last_watched_at"])
            if raw and (at := parse_iso_utc(raw)) is not None
        ]
        titles.append(
            _Title(
                title,
                _named(first["name"], title[2]),
                sum(row["size"] or 0 for row in files) + sum(map(_size, extras.get(title, ()))),
                frozenset(item["id"] for item in listed),
                max(touched, default=None),
                frozenset(row["path"] for row in files),
                (title[0], first["plex_library_id"], first["home"], first["series_type"]),
            )
        )
    # A title's own folder that cannot be opened is told by the title.
    closed = [c for c in closed if not any(path.startswith(c + os.sep) for path in paths)]
    return _Found(titles, sorted(unknown), sorted(old), sorted(closed))


def _others(
    conn: sqlite3.Connection, strays: set[str], rows: dict[moves.Title, list[sqlite3.Row]]
) -> tuple[dict[moves.Title, list[str]], list[str], list[str]]:
    """The videos that are no title's present file: the extras that go with each title, the
    copies a title has no more, and those mediaman does not know."""
    extras: dict[moves.Title, list[str]] = {}
    old: list[str] = []
    unknown: list[str] = []
    if not strays:
        return extras, old, unknown
    owners = moves.Owners(conn)
    owned = {
        folder: title
        for title, files in rows.items()
        for row in files
        if (folder := moves.own_folder(title[0], row["root"], row["folder"], row["path"]))
    }
    alone = {folder: title for folder, title in owned.items() if owners.alone(title, folder)}
    for path in strays:
        if path in owners.paths:
            old.append(path)
        elif title := next((alone[f] for f in moves.above(path) if f in alone), None):
            extras.setdefault(title, []).append(path)
        else:
            unknown.append(path)
    return extras, old, unknown


def _size(path: str) -> int:
    try:
        return os.lstat(path).st_size
    except OSError:
        return 0


def _there(path: str) -> bool:
    """Whether something is at *path*, or the disk cannot say."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        pass
    return True


def _named(name: str, season: int | None) -> str:
    return name if season is None else f"{name}, Season {season}"


def _name(conn: sqlite3.Connection, title: moves.Title) -> str:
    table = "engine_movies" if title[0] == "movie" else "engine_series"
    row = conn.execute(f"SELECT title FROM {table} WHERE id = ?", (title[1],)).fetchone()  # nosec B608
    return _named(row["title"] if row else "", title[2])


def _failed(conn: sqlite3.Connection, disk_id: int, since: str | None) -> dict[moves.Title, str]:
    """The titles not to be moved from the disk, with why: what failed in this emptying, but for
    what could not be read, and those Plex would list as another title, whenever that was."""
    rows = conn.execute(
        "SELECT kind, title_id, season, error FROM engine_moves WHERE state = 'failed'"
        " AND (error = 'other_item' OR (from_disk = ? AND updated_at >= ? AND error != 'unread'))"
        " ORDER BY error = 'other_item', id",
        (disk_id, since or "9999"),
    )
    return {(r["kind"], r["title_id"], r["season"]): r["error"] for r in rows}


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
    moving = {
        (r["kind"], r["title_id"], r["season"])
        for r in conn.execute(
            f"SELECT kind, title_id, season FROM engine_moves WHERE state IN {_ACTIVE}"  # nosec B608
        )
    }
    takes, spare = _rooms(conn, disk.id, found.titles)
    pending: list[_Title] = []
    unfit: list[_Title] = []
    held: set[moves.Title] = set()
    why: dict[str, list[str]] = {}
    for one in found.titles:
        if one.title in moving or (*one.title[:2], None) in moving:
            held.add(one.title)
        elif one.title in failed:
            why.setdefault(failed[one.title], []).append(one.name)
        elif one.paths <= unread.get(one.title, set()):
            why.setdefault("unread", []).append(one.name)
        elif one.title in twice:
            why.setdefault("two_copies", []).append(one.name)
        elif any(spare[d] >= one.size for d in takes[one.title]):
            pending.append(one)
        else:
            unfit.append(one)

    line: list[Candidate] = []
    leave = frozenset(json.loads(row["leave"] or "[]"))
    if any(one.items & leave for one in (*pending, *unfit)):
        line = _line(conn, disk.id) if _may_evict() else []
        # One that is kept by now, or of which no copy is found, is moved like the rest.
        leave &= {c.media_item_id for c in line if c.status not in _NOT_EVICTED}
    # Nothing is evicted, or given up, for room that may be back soon.
    there = not any(_out(conn, d, away) for d in places.disks(conn, "in_use") if d.id != disk.id)
    waits: list[_Title] = []
    for one in unfit:
        if one.items & leave or not there:
            waits.append(one)
        else:
            code = "no_room" if takes[one.title] else "no_place"
            why.setdefault(code, []).append(one.name)

    # Only what lies beside a title may be left: its subtitle, or an extra.
    known = {one.title for one in found.titles}
    for title, paths in unread.items():
        if title not in known and title not in moving and any(map(_there, paths)):
            why.setdefault("unread", []).append(_name(conn, title))
    going = bool(pending or waits or held) or _busy(conn, disk.id)
    if not going:
        # Until then some of these may only be on their way out.
        of_titles = set().union(*unread.values())
        for code, others in (
            ("old_copy", found.old),
            ("unknown", [path for path in found.unknown if path not in of_titles]),
            ("folder", found.closed),
        ):
            if others:
                why[code] = [_from_library(disk, path) for path in others]
    return _Account(
        pending,
        takes,
        spare,
        line if there and any(one.items & leave for one in waits) else [],
        leave,
        going,
        [
            Stays(code, sorted(why[code]), _said(code, len(why[code]), disk.name))
            for code in sorted(why, key=[*_WHY, *why].index)
        ],
    )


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
    return Left(account.stays, bool(account.stays) and not account.going)


def _busy(conn: sqlite3.Connection, disk_id: int) -> bool:
    """Whether a move from or to the disk, or a download onto it, is not over."""
    return (
        conn.execute(
            f"SELECT 1 FROM engine_moves WHERE (from_disk = ? OR to_disk = ?) AND state IN {_ACTIVE}"  # nosec B608
            " UNION ALL SELECT 1 FROM engine_grabs g JOIN engine_grab_places p ON p.grab_id = g.id"
            " JOIN engine_root_folders r ON r.id = p.root_folder_id"
            " WHERE r.disk_id = ? AND g.state NOT IN ('imported', 'failed', 'cancelled')",
            (disk_id, disk_id, disk_id),
        ).fetchone()
        is not None
    )


# What the other disks take.


def _rooms(
    conn: sqlite3.Connection, disk_id: int, titles: Sequence[_Title]
) -> tuple[dict[moves.Title, list[int]], dict[int, int]]:
    """For each title the other disks that may take it, and what each disk has free beyond its
    keep-free amount."""
    rooms = Rooms(conn)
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


def _line(conn: sqlite3.Connection, disk_id: int) -> list[Candidate]:
    """The disk's line of titles, the next to be evicted first; Plex is not asked."""
    try:
        queue = current.engine().queue()
    except EngineUnavailable:
        queue = None
    return [
        candidate
        for disk in library_disks(conn)
        if disk.disk_id == disk_id and disk.trusted
        for candidate in line_for(conn, disk, playing=playing_now(conn, lambda: ()), queue=queue)
    ]


def _may_evict() -> bool:
    return engine_mode() == "on" and not library_still_in_arr()


def _plan(conn: sqlite3.Connection, disk: places.Disk) -> tuple[Would, list[str]]:
    """What stopping would take, and the titles it would evict, as the library lists them."""
    disk_id = disk.id
    stays = _failed(conn, disk_id, None)
    # A person waits for this answer: a sleeping disk may take its time.
    with patiently():
        found = _found(conn, disk)
        if found is None:
            raise Refused("silent", f"{disk.name} doesn’t answer just now. Try again later.")
        titles = [t for t in found.titles if t.title not in stays]
        takes, spare = _rooms(conn, disk_id, titles)
        _take_off_others(conn, disk_id, spare)
    over = _unplaced(titles, takes, spare)
    evicted: list[_Title] = []
    kept_fit = may_evict = True
    if over:
        by_item = {item: t for t in titles for item in t.items}
        line = _line(conn, disk_id) if _may_evict() else []
        going = dict.fromkeys(
            by_item[c.media_item_id] for c in line if c.evictable and c.media_item_id in by_item
        )

        def fits_without(count: int) -> bool:
            gone = {t.title for t in list(going)[:count]}
            return not _unplaced([t for t in titles if t.title not in gone], takes, spare)

        may_evict = bool(line)
        kept_fit = fits_without(len(going))
        evicted = list(going)[: bisect_left(range(len(going)), True, key=fits_without)]
    ids = sorted(item for t in evicted for item in t.items)
    seen = hashlib.sha256(json.dumps([disk_id, not over, kept_fit, ids]).encode()).hexdigest()
    short = sum(t.size for t in over)
    return Would(not over, short, len(evicted), kept_fit, seen[:16], may_evict), ids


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
    ``seen`` of what ``would`` said give leave to evict those titles. Raises Refused."""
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
        # A move that found no room after all is chosen again, perhaps to another disk.
        for row in conn.execute(
            "SELECT id FROM engine_moves WHERE from_disk = ? AND why = 'emptying'"
            " AND error = 'no_room' AND state = 'queued'",
            (disk.id,),
        ).fetchall():
            moves.cancel(conn, row["id"])
        account = _account(conn, disk)
        if account is None:
            continue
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
        _evict_one(conn, disk.id, account.line, account.leave, secret_key)


def _queue_one(conn: sqlite3.Connection, disk_id: int, account: _Account) -> bool:
    """Queue the move of one title that fits: one leave was not given for, the largest first,
    else the latest touched of those it was given for."""
    leave, spare = account.leave, account.spare
    others = sorted((t for t in account.pending if not t.items & leave), key=lambda t: -t.size)
    given = sorted(
        (t for t in account.pending if t.items & leave),
        key=lambda t: t.touched.timestamp() if t.touched else 0,
        reverse=True,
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
        # With its subtitles it is larger than what is on record.
        if moves.why_not(conn, one.title, disk_id, fitting[0]) == moves.NO_ROOM:
            moves.refuse(conn, one.title, disk_id, fitting[0], "no_room")
    return False


def _evict_one(
    conn: sqlite3.Connection,
    disk_id: int,
    line: list[Candidate],
    leave: frozenset[str],
    secret_key: str,
) -> None:
    """Evict the longest untouched of the titles leave was given for."""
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
        if (
            candidate.media_item_id in leave
            and candidate.evictable
            and evict_named(
                conn,
                [candidate.media_item_id],
                disk_id=disk_id,
                secret_key=secret_key,
                read_sessions=sessions,
            )
        ):
            return


def _call_empty(conn: sqlite3.Connection, disk_id: int) -> None:
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_disks SET state = 'empty', leave = NULL"
            " WHERE id = ? AND state = 'emptying'",
            (disk_id,),
        )
