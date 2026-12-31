"""Stop using a disk: its titles move to the other disks, and then it can be unplugged.

``stop_using`` says first what does not fit and takes the person's leave to evict for it. From then
on ``carry_on``, each minute, queues one move at a time, evicts a title leave was given for only
where nothing more fits, and calls the disk empty once nothing of a title is left on it. Where only
what cannot be moved stays, the admins are told that it can be unplugged all the same.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import NamedTuple, cast

from mediaman.domain.disks import claims, moves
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
from mediaman.domain.mail import disks as mail
from mediaman.platform.db import write_transaction
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.time import now_iso, now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

_GB = 1024**3
# A move that failed is not tried again sooner.
_AGAIN_AFTER = timedelta(days=1)
_ACTIVE = "('queued', 'copying', 'copied', 'switched')"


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


class _Title(NamedTuple):
    """A film, or a season, with files on the disk."""

    title: moves.Title
    name: str
    size: int
    #: What the library lists it as.
    items: frozenset[str]
    #: Its latest watch or its arrival.
    touched: datetime | None


def _on_disk(conn: sqlite3.Connection, disk_id: int) -> list[_Title]:
    rows = conn.execute(
        "SELECT 'movie' AS kind, id, season, name, SUM(size) AS size FROM ("
        " SELECT m.id, NULL AS season, m.title AS name, f.size_bytes AS size"
        " FROM engine_movies m JOIN engine_movie_files f ON f.id = m.file_id"
        " JOIN engine_file_places p ON p.kind = 'movie' AND p.file_id = f.id"
        " JOIN engine_root_folders r ON r.id = p.root_folder_id WHERE r.disk_id = :disk"
        ") GROUP BY id UNION ALL"
        " SELECT 'tv', id, season, name, SUM(size) FROM ("
        " SELECT DISTINCT e.series_id AS id, e.season_number AS season, s.title AS name,"
        " f.id AS file, f.size_bytes AS size FROM engine_episodes e"
        " JOIN engine_series s ON s.id = e.series_id"
        " JOIN engine_episode_files f ON f.id = e.file_id"
        " JOIN engine_file_places p ON p.kind = 'episode' AND p.file_id = f.id"
        " JOIN engine_root_folders r ON r.id = p.root_folder_id WHERE r.disk_id = :disk"
        ") GROUP BY id, season",
        {"disk": disk_id},
    ).fetchall()
    found = []
    for row in rows:
        title = (row["kind"], row["id"], row["season"])
        name = row["name"] if row["season"] is None else f"{row['name']}, Season {row['season']}"
        items = _items(conn, title)
        touched = [
            at
            for item in items
            for raw in (item["added_at"], item["last_watched_at"])
            if raw and (at := parse_iso_utc(raw)) is not None
        ]
        ids = frozenset(item["id"] for item in items)
        size = (row["size"] or 0) + sum(map(_size, moves.extras_on(conn, title, disk_id)))
        found.append(_Title(title, name, size, ids, max(touched, default=None)))
    return found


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


def _unread(conn: sqlite3.Connection, disk_id: int, emptying_at: str | None) -> list[moves.Title]:
    """The titles with a file still on the disk that could not be read in this emptying."""
    found = moves.unread_of(conn, disk_id, emptying_at) if emptying_at else []
    return [title for title, paths in found if any(map(_there, paths))]


def _name(conn: sqlite3.Connection, title: moves.Title) -> str:
    kind, title_id, season = title
    table = "engine_movies" if kind == "movie" else "engine_series"
    row = conn.execute(f"SELECT title FROM {table} WHERE id = ?", (title_id,)).fetchone()  # nosec B608
    name = str(row["title"]) if row else ""
    return name if season is None else f"{name}, Season {season}"


def _items(conn: sqlite3.Connection, title: moves.Title) -> list[sqlite3.Row]:
    kind, title_id, season = title
    table = "engine_movies" if kind == "movie" else "engine_series"
    return conn.execute(
        f"SELECT m.id, m.added_at, m.last_watched_at FROM media_items m"  # nosec B608
        f" JOIN {table} t ON t.tmdb_id = m.tmdb_id WHERE t.id = ?"
        " AND (m.media_type = 'movie') = ? AND (? IS NULL OR m.season_number = ?)",
        (title_id, kind == "movie", season, season),
    ).fetchall()


def _failed(
    conn: sqlite3.Connection, disk_id: int, emptying_at: str | None
) -> dict[moves.Title, str]:
    """The titles not to be moved from the disk again for now, with why: those Plex would list
    as another title, those of which only what could not be read in this emptying is left, and
    what failed lately."""
    lately = (now_utc() - _AGAIN_AFTER).isoformat()
    rows = conn.execute(
        "SELECT kind, title_id, season, error FROM engine_moves WHERE from_disk = ?"
        " AND state = 'failed' AND (error = 'other_item' OR (error = 'unread' AND updated_at >= ?)"
        " OR (error != 'unread' AND updated_at >= ?)) ORDER BY id",
        (disk_id, emptying_at or "9999", lately),
    ).fetchall()
    found = {(r["kind"], r["title_id"], r["season"]): r["error"] for r in rows}
    unread = dict(moves.unread_of(conn, disk_id, emptying_at or "9999"))
    return {
        title: why
        for title, why in found.items()
        if why != "unread" or moves.paths_on(conn, title, disk_id) <= unread[title]
    }


def left(conn: sqlite3.Connection, disk_id: int) -> tuple[list[str], list[str], list[str]]:
    """What stays on the disk, by name: the titles with something that cannot be read, those
    Plex would list as another title and, once nothing else is left to move, the videos that are
    no title of mediaman's, by their path from above the library folder."""
    row = conn.execute("SELECT emptying_at FROM engine_disks WHERE id = ?", (disk_id,)).fetchone()
    emptying_at = row["emptying_at"] if row else None
    failed = _failed(conn, disk_id, emptying_at)
    here = _on_disk(conn, disk_id)
    other = sorted(t.name for t in here if failed.get(t.title) == "other_item")
    unread = sorted(_name(conn, t) for t in _unread(conn, disk_id, emptying_at))
    moving = conn.execute(
        f"SELECT 1 FROM engine_moves WHERE from_disk = ? AND state IN {_ACTIVE}",  # nosec B608
        (disk_id,),
    ).fetchone()
    disk = places.disk(conn, disk_id)
    if emptying_at is None or disk is None or moving or any(t.title not in failed for t in here):
        return unread, other, []
    return unread, other, _unknown(conn, disk, here)


def _unknown(conn: sqlite3.Connection, disk: places.Disk, here: Sequence[_Title]) -> list[str]:
    known = {row[0] for row in conn.execute("SELECT path FROM engine_file_places")}
    for one in here:
        known.update(moves.extras_on(conn, one.title, disk.id))
    for _, paths in moves.unread_of(conn, disk.id, ""):
        known.update(paths)
    return sorted(
        os.path.relpath(path, os.path.dirname(root.path))
        for root in disk.roots
        if not presence.root_away(conn, root)
        for path in moves.videos_in(root.path)
        if path not in known
    )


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


def rest_moved(conn: sqlite3.Connection, disk_id: int, stays: tuple[list[str], ...]) -> bool:
    """Whether all that can be moved from an emptying disk has been, and what is left of it is
    what *stays*, the answer of ``left``, names."""
    row = conn.execute("SELECT emptying_at FROM engine_disks WHERE id = ?", (disk_id,)).fetchone()
    if not any(stays) or row is None or row["emptying_at"] is None or _busy(conn, disk_id):
        return False
    failed = _failed(conn, disk_id, row["emptying_at"])
    return all(failed.get(t.title) in ("unread", "other_item") for t in _on_disk(conn, disk_id))


# What the other disks take.


def _rooms(
    conn: sqlite3.Connection, disk_id: int, titles: Sequence[_Title]
) -> tuple[dict[moves.Title, list[int]], dict[int, int]]:
    """For each title the other disks that may take it, and what each disk has free beyond its
    keep-free amount."""
    rooms = Rooms(conn)
    keep = read_eviction_config(conn).keep_free_gb * _GB
    spare: dict[int, int] = {}
    takes: dict[moves.Title, list[int]] = {}
    for one in titles:
        kind, title_id, season = one.title
        unit = Unit(cast(Kind, kind), title_id, season)
        takes[one.title] = []
        for root in placing.shared_roots(conn, unit) or []:
            if root.disk_id is None or root.disk_id == disk_id:
                continue
            if root.disk_id not in spare:
                free = rooms.left_on(root.path)
                spare[root.disk_id] = 0 if free is None else free - keep
            takes[one.title].append(root.disk_id)
    return takes, spare


def _unplaced(
    titles: Sequence[_Title], takes: dict[moves.Title, list[int]], spare: dict[int, int]
) -> list[_Title]:
    """The titles that find no room, each whole on one disk, the largest placed first."""
    free = dict(spare)
    over = []
    for one in sorted(titles, key=lambda t: -t.size):
        fitting = [d for d in takes[one.title] if free[d] >= one.size]
        if fitting:
            free[max(fitting, key=lambda d: free[d])] -= one.size
        else:
            over.append(one)
    return over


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


def _plan(conn: sqlite3.Connection, disk_id: int) -> tuple[Would, list[str]]:
    """What stopping would take, and the titles it would evict, as the library lists them."""
    stays = {t for t, why in _failed(conn, disk_id, None).items() if why == "other_item"}
    titles = [t for t in _on_disk(conn, disk_id) if t.title not in stays]
    takes, spare = _rooms(conn, disk_id, titles)
    over = _unplaced(titles, takes, spare)
    evicted: list[_Title] = []
    kept_fit = True
    if over:
        by_item = {item: t for t in titles for item in t.items}
        line = _line(conn, disk_id) if _may_evict() else []
        going = dict.fromkeys(
            by_item[c.media_item_id] for c in line if c.evictable and c.media_item_id in by_item
        )
        must = [t for t in titles if t not in going]
        kept_fit = not _unplaced(must, takes, spare)
        rest = list(titles)
        for one in going:
            rest.remove(one)
            evicted.append(one)
            if not _unplaced(rest, takes, spare):
                break
    ids = sorted(item for t in evicted for item in t.items)
    seen = hashlib.sha256(json.dumps([disk_id, not over, kept_fit, ids]).encode()).hexdigest()
    short = sum(t.size for t in over)
    return Would(not over, short, len(evicted), kept_fit, seen[:16]), ids


def would(conn: sqlite3.Connection, disk_id: int) -> Would:
    """Whether what is on the disk fits on the others, and if not, what would be evicted."""
    return _plan(conn, disk_id)[0]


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
    if _away(conn, disk):
        raise Refused("away", f"{disk.name} is away. Plug it in first.")
    found, ids = _plan(conn, disk_id)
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
    for disk in places.disks(conn, "emptying"):
        if not _away(conn, disk):
            _step(conn, disk, secret_key)
            stays = left(conn, disk.id)
            if rest_moved(conn, disk.id, stays):
                _tell(conn, disk, secret_key, now, [name for names in stays for name in names])
    for disk in places.disks(conn, "empty"):
        _tell(conn, disk, secret_key, now, [])


def _tell(
    conn: sqlite3.Connection,
    disk: places.Disk,
    secret_key: str,
    now: datetime,
    stays: list[str],
) -> None:
    """The mail that the disk can be unplugged, once for one emptying."""
    row = conn.execute("SELECT emptying_at FROM engine_disks WHERE id = ?", (disk.id,)).fetchone()
    mail.send(
        conn,
        secret_key,
        "unplug",
        disk.name,
        once=f"{disk.id}:{row['emptying_at']}",
        stays=stays,
        now=now,
    )


def _away(conn: sqlite3.Connection, disk: places.Disk) -> bool:
    row = conn.execute("SELECT away_since FROM engine_disks WHERE id = ?", (disk.id,)).fetchone()
    return row["away_since"] is not None or any(presence.root_away(conn, r) for r in disk.roots)


def _step(conn: sqlite3.Connection, disk: places.Disk, secret_key: str) -> None:
    # A move that found no room after all is chosen again, perhaps to another disk.
    for row in conn.execute(
        "SELECT id FROM engine_moves WHERE from_disk = ? AND why = 'emptying'"
        " AND error = 'no_room' AND state = 'queued'",
        (disk.id,),
    ).fetchall():
        moves.cancel(conn, row["id"])
    # One at a time; a move that a title or a disk holds up lets another by.
    if conn.execute(
        f"SELECT 1 FROM engine_moves WHERE state IN {_ACTIVE}"  # nosec B608
        " AND COALESCE(error, '') NOT IN ('title_busy', 'disk_away')"
    ).fetchone():
        return
    here = _on_disk(conn, disk.id)
    row = conn.execute(
        "SELECT emptying_at, leave FROM engine_disks WHERE id = ?", (disk.id,)
    ).fetchone()
    failed = _failed(conn, disk.id, row["emptying_at"])
    pending = [
        t
        for t in here
        if t.title not in failed
        and not claims.two_copies(conn, *t.title)
        and not _moving(conn, t.title)
    ]
    leave = frozenset(json.loads(row["leave"] or "[]"))
    line = _line(conn, disk.id) if leave else []
    # One that is kept by now, or of which no copy is found, is moved like the rest.
    leave -= {c.media_item_id for c in line if c.status in ("kept", "not_reclaimable")}
    if _queue_one(conn, disk.id, pending, leave):
        return
    takes, spare = _rooms(conn, disk.id, pending)
    short = any(all(spare[d] < t.size for d in takes[t.title]) for t in pending)
    if short and leave and _all_there(conn):
        _evict_one(conn, disk.id, line, leave, secret_key)
    if not here:
        _finish(conn, disk)


def _moving(conn: sqlite3.Connection, title: moves.Title) -> bool:
    kind, title_id, season = title
    return (
        conn.execute(
            f"SELECT 1 FROM engine_moves WHERE kind = ? AND title_id = ? AND season IS ?"  # nosec B608
            f" AND state IN {_ACTIVE}",
            (kind, title_id, season),
        ).fetchone()
        is not None
    )


def _queue_one(
    conn: sqlite3.Connection, disk_id: int, pending: list[_Title], leave: frozenset[str]
) -> bool:
    """Queue the move of one title that fits: one leave was not given for, the largest first,
    else the latest touched of those it was given for."""
    others = sorted((t for t in pending if not t.items & leave), key=lambda t: -t.size)
    given = sorted(
        (t for t in pending if t.items & leave),
        key=lambda t: t.touched.timestamp() if t.touched else 0,
        reverse=True,
    )
    takes, spare = _rooms(conn, disk_id, pending)
    for one in (*others, *given):
        for target in sorted(takes[one.title], key=lambda d: -spare[d]):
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


def _all_there(conn: sqlite3.Connection) -> bool:
    """Whether no disk in use is away: nothing is evicted for room that may be back soon."""
    return not any(_away(conn, d) for d in places.disks(conn, "in_use"))


def _evict_one(
    conn: sqlite3.Connection,
    disk_id: int,
    line: list[Candidate],
    leave: frozenset[str],
    secret_key: str,
) -> None:
    """Evict the longest untouched of the titles leave was given for."""
    for candidate in line:
        if (
            candidate.media_item_id in leave
            and candidate.evictable
            and evict_named(
                conn,
                [candidate.media_item_id],
                disk_id=disk_id,
                secret_key=secret_key,
                read_sessions=lambda: plex_sessions(conn, secret_key),
            )
        ):
            return


def _finish(conn: sqlite3.Connection, disk: places.Disk) -> None:
    """Call the disk empty, unless something of a title is still on it or on its way to it."""
    if _busy(conn, disk.id):
        return
    emptying_at = conn.execute(
        "SELECT emptying_at FROM engine_disks WHERE id = ?", (disk.id,)
    ).fetchone()["emptying_at"]
    if _unread(conn, disk.id, emptying_at) or any(_has_video(root.path) for root in disk.roots):
        return
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_disks SET state = 'empty', leave = NULL"
            " WHERE id = ? AND state = 'emptying'",
            (disk.id,),
        )


def _has_video(folder: str) -> bool:
    """Whether a video is left anywhere in *folder*, or it cannot all be read."""

    def refuse(error: OSError) -> None:
        raise error

    try:
        return next(moves.videos_in(folder, refuse), None) is not None
    except OSError:
        return True
