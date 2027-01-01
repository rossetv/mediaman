"""Which disk a title goes to. The search's filter, a waiting wish and the grab all ask here, so
room is never made on one disk for what then lands on another.

A library with folders on one disk goes to its title's own folder, as ever. One on several goes,
in this order, to the disk that season or film is on, then to the fastest disk with room, then to
the one that titles are to go from.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection
from typing import TYPE_CHECKING, NamedTuple

from mediaman.config import auto_move_enabled
from mediaman.domain.disks import rules
from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import places, presence
from mediaman.domain.engine.search import space
from mediaman.domain.eviction.config import read_eviction_config

if TYPE_CHECKING:
    from mediaman.domain.eviction.across import Lines

_GB = 1024**3


class Chosen(NamedTuple):
    root: places.Root
    #: Titles have to go from that disk before the release fits.
    evicts: bool
    #: What may go from it today is enough.
    covers: bool = True


class _Title(NamedTuple):
    library: str
    #: The kind of its folders, and the title's own, which its download's category goes by.
    kind: str
    of: str
    home: places.Root | None
    #: The library's folders, on every disk; () unless there are two disks or more.
    shared: tuple[str, ...]


class _Spot(NamedTuple):
    speed: int | None
    root: places.Root


def fast_disks(conn: sqlite3.Connection) -> list[places.Disk]:
    """The disks that keep room for new titles also once all are full, as older titles move down
    and the longest untouched ones go; none where titles do not do both by themselves, or the
    speed of a disk is yet to be measured."""
    if not auto_move_enabled() or read_eviction_config(conn).mode != "on":
        return []
    disks = [d for d in places.disks(conn, "in_use") if d.shared and d.roots]
    return rules.fast(disks) if all(d.speed for d in disks) else []


def slots_of(conn: sqlite3.Connection, unit: Unit) -> frozenset[int]:
    """The film, or the episodes of the unit."""
    if unit.kind == "movie":
        return frozenset({unit.title_id})
    rows = conn.execute(
        "SELECT id FROM engine_episodes WHERE series_id = ? AND (? IS NULL OR season_number = ?)",
        (unit.title_id, unit.season, unit.season),
    )
    return frozenset(row[0] for row in rows)


def kind_of(conn: sqlite3.Connection, unit: Unit) -> str:
    """The kind the title is, movie, tv or anime, which need not be that of the library it is in."""
    title = _title(conn, unit)
    return title.of if title else "movie" if unit.kind == "movie" else "tv"


def home(conn: sqlite3.Connection, unit: Unit) -> places.Root | None:
    """The title's own folder."""
    title = _title(conn, unit)
    return None if title is None else title.home


def choose(
    conn: sqlite3.Connection,
    unit: Unit,
    slots: Collection[int],
    size: int,
    *,
    asked: bool,
    rooms: space.Rooms,
) -> Chosen | None:
    """Where a release of *size* for *slots* goes; None where it is to wait, or the title has
    no folder to go to."""
    found = place(conn, unit, slots, size, asked=asked, rooms=rooms)
    return found if found is not None and found.covers else None


def has_room(
    conn: sqlite3.Connection, unit: Unit, slots: Collection[int], size: int, rooms: space.Rooms
) -> bool:
    """Whether a disk a release of *size* for *slots* may go to has room for it as it is."""
    title = _title(conn, unit)
    if title is not None and title.shared:
        there = _there(conn, title, rooms)
        return _with_room(conn, title, unit, slots, size, there=there, rooms=rooms) is not None
    found = place(conn, unit, slots, size, asked=False, rooms=rooms)
    return found is not None and not found.evicts


def is_asked_for(conn: sqlite3.Connection, unit: Unit) -> bool:
    """Whether somebody's open request is for the unit, whoever searches for it now: the searches
    after a first one that brought nothing are mediaman's own. One for a whole show is for each
    of its seasons."""
    table = "engine_movies" if unit.kind == "movie" else "engine_series"
    found = conn.execute(
        "SELECT 1 FROM user_download_requests r WHERE r.media_type = :kind AND r.done_at IS NULL"
        f" AND r.tmdb_id = (SELECT tmdb_id FROM {table} WHERE id = :title)"  # nosec B608
        " AND (:kind = 'movie' OR r.asked_seasons IS NULL OR EXISTS (SELECT 1"
        "  FROM json_each(r.asked_seasons) s WHERE :season IS NULL OR s.value IN (-1, :season)))"
        " LIMIT 1",
        {"kind": unit.kind, "title": unit.title_id, "season": unit.season},
    )
    return found.fetchone() is not None


def place(
    conn: sqlite3.Connection,
    unit: Unit,
    slots: Collection[int],
    size: int,
    *,
    asked: bool,
    rooms: space.Rooms,
    lines: Lines | None = None,
) -> Chosen | None:
    """``choose``, but where too little may go today for it, the disk it waits for that on. *lines*
    are the disks', read now unless given."""
    title = _title(conn, unit)
    if title is None:
        return None
    if not title.shared:
        home = title.home
        if home is None:
            return None
        return Chosen(home, not space.has_room(rooms.into(home.path, title.of), size))

    there = _there(conn, title, rooms)
    root = _with_room(conn, title, unit, slots, size, there=there, rooms=rooms)
    if root is not None:
        return Chosen(root, False)
    if rooms.upgrade:
        return None  # no title goes for what has to fit the room to spare
    return _after_removals(
        conn, title, unit, slots, size, asked=asked, there=there, rooms=rooms, lines=lines
    )


def _with_room(
    conn: sqlite3.Connection,
    title: _Title,
    unit: Unit,
    slots: Collection[int],
    size: int,
    *,
    there: list[places.Root],
    rooms: space.Rooms,
) -> places.Root | None:
    """The folder of the disk that has room for it as it is, of those *there*."""
    present = _present_disk(conn, unit, slots)
    disks = {r.disk_id: places.disk(conn, r.disk_id) for r in there if r.disk_id is not None}
    spots = [
        _Spot(d.speed if r.disk_id and (d := disks.get(r.disk_id)) else None, r) for r in there
    ]
    for keep in (0,) if rooms.upgrade else _margins(conn):
        room = {r.id: rooms.into(r.path, title.of, keep) for r in there}
        # What a better copy was let through by: the room to spare itself, no margin besides.
        fits = {
            r.id
            for r in there
            if (size <= room[r.id] if rooms.upgrade else space.has_room(room[r.id], size))
        }
        for root in there:
            if root.disk_id == present and present is not None and root.id in fits:
                return root
        for group in rules.by_speed(spots):
            for spot in sorted(group, key=lambda s: room[s.root.id], reverse=True):
                if spot.root.id in fits:
                    return spot.root
    return None


def _after_removals(
    conn: sqlite3.Connection,
    title: _Title,
    unit: Unit,
    slots: Collection[int],
    size: int,
    *,
    asked: bool,
    there: list[places.Root],
    rooms: space.Rooms,
    lines: Lines | None,
) -> Chosen | None:
    """The disk titles are to go from for it, or it is to wait on; None where none may go."""
    if read_eviction_config(conn).mode != "on":
        return None
    # A disk that counts as gone is waited for no longer: its folders are none of the library's.
    own = set(title.shared).intersection(places.folders(conn).get(title.library, ()))
    if not asked and (
        _is_upgrade(conn, unit, slots) or (own & _away(conn) and not is_asked_for(conn, unit))
    ):
        return None
    # Imported here: eviction reads through the engine, which leads back here.
    from mediaman.domain.eviction import across

    of_disk = {r.disk_id: r for r in reversed(there) if r.disk_id}
    disks = [
        d._replace(roots=(of_disk[i],))
        for i in dict.fromkeys(r.disk_id for r in there)
        if i and (d := places.disk(conn, i)) is not None
    ]
    out = across.pick(conn, disks, size, kind=title.of, rooms=rooms, lines=lines)
    if out is None:
        return None
    return next((Chosen(r, True, out.covers) for r in there if r.disk_id == out.disk.id), None)


def largest(
    conn: sqlite3.Connection,
    unit: Unit,
    slots: Collection[int],
    *,
    asked: bool,
    rooms: space.Rooms | None = None,
) -> int | None:
    """The size of the largest release that fits some disk it may go to with nothing removed;
    None when the title has no library folder. The same whoever *asked*: what a person asks for
    differs only in what may be removed."""
    title = _title(conn, unit)
    rooms = rooms or space.Rooms(conn)
    if title is None or not title.shared:
        return rooms.for_title(unit)
    keep = _margins(conn)[-1]
    return max((rooms.into(r.path, title.of, keep) for r in _there(conn, title, rooms)), default=0)


def is_shared(conn: sqlite3.Connection, unit: Unit) -> bool:
    """Whether the title is of a library on several disks."""
    title = _title(conn, unit)
    return title is not None and bool(title.shared)


def shared_roots(conn: sqlite3.Connection, unit: Unit) -> list[places.Root] | None:
    """The folders a title of a library on several disks may go to now; None for any other."""
    title = _title(conn, unit)
    return _roots(conn, title)[1] if title and title.shared else None


def away_folder(conn: sqlite3.Connection, unit: Unit) -> str | None:
    """Where a library on several disks has no folder to go to now as disks are away, one of
    those that are."""
    title = _title(conn, unit)
    if title is None or not title.shared or _roots(conn, title)[1]:
        return None
    away = _away(conn)
    return next((path for path in title.shared if path in away), None)


def waits_for_disk(
    conn: sqlite3.Connection, unit: Unit, files_away: Collection[tuple[str, int]]
) -> bool:
    """Whether a search for the unit, of a title with something on a disk that is away, has to
    wait for it: nothing is fetched because a file cannot be reached just now, and a library on
    one disk has nowhere else to go."""
    title = _title(conn, unit)
    if title is None or not title.shared:
        return True
    kind = "movie" if unit.kind == "movie" else "episode"
    gone = any((kind, slot) in files_away for slot in slots_of(conn, unit))
    if gone and (unit.kind == "movie" or not _lacks_episodes(conn, unit)):
        return True
    return not _roots(conn, title)[1]


def _lacks_episodes(conn: sqlite3.Connection, unit: Unit) -> bool:
    found = conn.execute(
        "SELECT 1 FROM engine_episodes WHERE series_id = ? AND (? IS NULL OR season_number = ?)"
        " AND file_id IS NULL AND monitored = 1 LIMIT 1",
        (unit.title_id, unit.season, unit.season),
    )
    return found.fetchone() is not None


def _away(conn: sqlite3.Connection) -> set[str]:
    return set(presence.away(conn))


def _roots(conn: sqlite3.Connection, title: _Title) -> tuple[list[places.Root], list[places.Root]]:
    """The folders on disks that take titles, and those of them that are there."""
    ready = places.roots_for(conn, title.library, title.kind)
    away = _away(conn)
    return ready, [r for r in ready if r.path not in away]


def _there(conn: sqlite3.Connection, title: _Title, rooms: space.Rooms) -> list[places.Root]:
    """The folders on disks that take titles and are there, as *rooms* has read."""
    ready = places.roots_for(conn, title.library, title.kind)
    return [r for r in ready if rooms.is_there(r.path)]


def _title(conn: sqlite3.Connection, unit: Unit) -> _Title | None:
    table = "engine_movies" if unit.kind == "movie" else "engine_series"
    anime = "0" if unit.kind == "movie" else "t.series_type = 'anime'"
    row = conn.execute(
        f"SELECT t.plex_library_id AS library, t.root_folder_id AS home, {anime} AS anime,"  # nosec B608
        " r.path, r.kind, r.plex_library_id AS of_root, r.category, r.plex_path, r.disk_id"
        f" FROM {table} t LEFT JOIN engine_root_folders r ON r.id = t.root_folder_id"
        " WHERE t.id = ?",
        (unit.title_id,),
    ).fetchone()
    if row is None:
        return None
    home = None
    if row["path"] is not None:
        home = places.Root(
            row["home"],
            row["path"],
            row["kind"],
            row["of_root"],
            row["category"],
            row["plex_path"],
            row["disk_id"],
        )
    of = "movie" if unit.kind == "movie" else "anime" if row["anime"] else "tv"
    kind = home.kind if home else of
    library = row["library"] or row["of_root"] or _library_of(conn, row["home"])
    if library is None:
        return _Title("", kind, of, home, ())
    folders = conn.execute(
        "SELECT r.path, COALESCE(r.disk_id, -r.id) AS disk FROM engine_root_folders r"
        " LEFT JOIN engine_disks d ON d.id = r.disk_id WHERE r.kind = :kind AND (r.id IS"
        " (SELECT root_folder_id FROM engine_library_settings WHERE plex_library_id = :library)"
        " OR (r.plex_library_id = :library AND d.shared = 1)) ORDER BY r.id",
        {"library": str(library), "kind": kind},
    ).fetchall()
    several = len({f["disk"] for f in folders}) > 1
    return _Title(
        str(library), kind, of, home, tuple(f["path"] for f in folders) if several else ()
    )


def _library_of(conn: sqlite3.Connection, root_id: int | None) -> str | None:
    row = conn.execute(
        "SELECT plex_library_id FROM engine_library_settings WHERE root_folder_id = ?"
        " ORDER BY kind = 'anime'",
        (root_id,),
    ).fetchone()
    return None if row is None else row[0]


def _margins(conn: sqlite3.Connection) -> tuple[int, ...]:
    """What a disk keeps free beyond the margin every release leaves, as is asked of each first
    and, where none has that, last: with eviction off nothing has to stay free."""
    cfg = read_eviction_config(conn)
    keep = max(cfg.keep_free_gb * _GB - MIN_FREE_AFTER_BYTES, 0)
    return (keep,) if cfg.mode == "on" else (keep, 0)


def _present_disk(conn: sqlite3.Connection, unit: Unit, slots: Collection[int]) -> int | None:
    """The disk the film's file is on, or most of the files of the slots' seasons are."""
    if unit.kind == "movie":
        sql = (
            "SELECT r.disk_id FROM engine_movies t JOIN engine_file_places p"
            " ON p.kind = 'movie' AND p.file_id = t.file_id"
            " JOIN engine_root_folders r ON r.id = p.root_folder_id WHERE t.id = ?"
        )
        values: tuple[int, ...] = (unit.title_id,)
    else:
        marks = ", ".join("?" * len(slots))
        sql = (
            "SELECT r.disk_id FROM engine_episodes e JOIN engine_file_places p"  # nosec B608
            " ON p.kind = 'episode' AND p.file_id = e.file_id"
            " JOIN engine_root_folders r ON r.id = p.root_folder_id WHERE e.series_id = ?"
            " AND e.season_number IN (SELECT season_number FROM engine_episodes"
            f" WHERE id IN ({marks})) GROUP BY r.disk_id"
            " ORDER BY COUNT(DISTINCT p.file_id) DESC, r.disk_id"
        )
        values = (unit.title_id, *slots)
    row = conn.execute(sql, values).fetchone()
    return None if row is None else row[0]


def _is_upgrade(conn: sqlite3.Connection, unit: Unit, slots: Collection[int]) -> bool:
    """Whether every one of the slots has a file already."""
    table = "engine_movies" if unit.kind == "movie" else "engine_episodes"
    marks = ", ".join("?" * len(slots))
    found = conn.execute(
        f"SELECT 1 FROM {table} WHERE id IN ({marks}) AND file_id IS NULL LIMIT 1",  # nosec B608
        tuple(slots),
    )
    return bool(slots) and found.fetchone() is None
