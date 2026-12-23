"""The releases found for what is wanted that wait for nothing but room.

A search that finds only releases too large for the space free keeps those it would take. While
they are still what is missing, the evictor makes room for them on the library's disks, and the
search is made again once that room is free: nothing is fetched on room that is yet to be made.
All of it is read from the searches kept, so a restart forgets no wish and claims none twice.
"""

from __future__ import annotations

import json
import posixpath
import sqlite3
from datetime import datetime, timedelta
from typing import NamedTuple

from mediaman.domain.engine import state
from mediaman.domain.engine.api import DiskUse, Kind, Landing, TitleKey, UnknownDownload
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.library.wanted import (
    _EPISODES_FROM,
    _EPISODES_WHERE,
    _MOVIES_FROM,
    _MOVIES_WHERE,
)
from mediaman.domain.engine.search.context import aired_ids
from mediaman.domain.engine.search.space import Rooms, has_room, needed
from mediaman.domain.eviction.config import read_eviction_config

#: How long what such a search found is kept, and room is made for it: past the start of the next
#: day, when the daily eviction limit begins again.
KEPT = timedelta(days=1)
#: The blocklist's reason for one a person said is not the title's.
REFUSED = "an admin said it isn’t this title"

# The last search of each unit, of those that ended for want of room.
_WAITING = (
    "SELECT j.*, c.rank, MAX(c.size_bytes) AS size, c.parsed, c.release_title FROM engine_search_jobs j"
    " JOIN engine_release_candidates c ON c.search_job_id = j.id"
    # Nothing goes for a better copy nobody asked for.
    " WHERE j.outcome IN (?, ?) AND j.reason != 'cutoff' AND c.rank IS NOT NULL AND c.expires_at > ?"
    " AND NOT EXISTS (SELECT 1 FROM engine_search_jobs l WHERE l.kind = j.kind"
    "  AND l.title_id = j.title_id AND l.started_at IS NOT NULL AND l.id > j.id"
    # A search of the whole show and one of a season may have found the same release.
    "  AND (l.season_number IS j.season_number"
    "   OR l.season_number IS NULL OR j.season_number IS NULL))"
    " GROUP BY j.id, c.rank ORDER BY j.id, c.rank"
)
_NOT_COMING = "NOT EXISTS (SELECT 1 FROM engine_grab_items i WHERE i.active = 1 AND "


class Wish(NamedTuple):
    unit: Unit
    size: int
    reason: str
    requested_by: int | None
    ref: str
    key: TitleKey
    title: str
    #: The library folder it goes to, the kind of that library, and the title's own folder.
    root: str
    library: str
    folder: str
    #: It may be another title's, so no title goes for it: it waits for room to spare.
    unsure: bool = False
    #: The search that found it, and its place among what that kept.
    job: int = 0
    rank: int = 0
    name: str = ""
    #: Why it may be another title's, as the end of a sentence; may be empty.
    doubt: str = ""
    episode_ids: tuple[int, ...] = ()


def waiting(conn: sqlite3.Connection, now: datetime) -> list[Wish]:
    """Every release that waits for room, the longest waiting first."""
    found = []
    for row in conn.execute(
        _WAITING, (search_state.NO_SPACE, search_state.UNSURE_NO_SPACE, now.isoformat())
    ).fetchall():
        title = _missing(conn, row, now)
        if title is None or not row["size"]:
            continue
        kind: Kind = row["kind"]
        parsed = json.loads(row["parsed"] or "{}")
        found.append(
            Wish(
                Unit(kind, row["title_id"], row["season_number"]),
                row["size"],
                row["reason"],
                row["requested_by"],
                f"wish-{row['id']}-{row['rank']}",
                TitleKey(kind, title["tmdb_id"]),
                title["title"],
                title["root"],
                title["library"],
                posixpath.join(title["root"], title["path"] or ""),
                bool(parsed.get("unsure")),
                row["id"],
                row["rank"],
                row["release_title"],
                parsed.get("doubt") or "",
                tuple(parsed.get("episode_ids") or ()),
            )
        )
    return found


def _missing(conn: sqlite3.Connection, row: sqlite3.Row, now: datetime) -> sqlite3.Row | None:
    """The title of the release a search kept as *row*, while it would bring something wanted that
    is out and missing, and nothing of it is on its way already."""
    if row["kind"] == "movie":
        film: sqlite3.Row | None = conn.execute(
            "SELECT m.tmdb_id, m.title, m.path, r.path AS root, 'movie' AS library"
            + _MOVIES_FROM
            + " JOIN engine_root_folders r ON r.id = m.root_folder_id"
            + _MOVIES_WHERE
            + f" AND m.id = ? AND m.file_id IS NULL AND {_NOT_COMING} i.movie_id = m.id)",
            (row["title_id"],),
        ).fetchone()
        return film
    held = json.loads(row["parsed"] or "{}").get("episode_ids") or []
    out = aired_ids(conn, Unit("tv", row["title_id"]), now).intersection(held)
    marks, out_marks = (", ".join("?" for _ in ids) for ids in (held, out))
    show: sqlite3.Row | None = conn.execute(
        "SELECT s.tmdb_id, s.title, s.path, r.path AS root,"
        " CASE s.series_type WHEN 'anime' THEN 'anime' ELSE 'tv' END AS library"
        + _EPISODES_FROM
        + " JOIN engine_root_folders r ON r.id = s.root_folder_id"
        + _EPISODES_WHERE
        + f" AND e.id IN ({out_marks}) AND e.file_id IS NULL"
        + f" AND {_NOT_COMING} i.episode_id IN ({marks})) LIMIT 1",
        (*out, *held),
    ).fetchone()
    return show


def in_question(conn: sqlite3.Connection, now: datetime) -> list[Wish]:
    """Of those that wait, the ones only a person's word that they are the title's makes room for. Not
    one that holds an episode with a file: a word on it would not have it take that file's place."""
    if read_eviction_config(conn).mode != "on":
        return []  # nothing goes for any of them
    return [
        wish
        for wish in waiting(conn, now)
        if wish.unsure and not _has_a_file(conn, wish.episode_ids)
    ]


def _has_a_file(conn: sqlite3.Connection, episode_ids: tuple[int, ...]) -> bool:
    marks = ", ".join("?" for _ in episode_ids)
    row = conn.execute(
        f"SELECT 1 FROM engine_episodes WHERE file_id IS NOT NULL AND id IN ({marks}) LIMIT 1",
        episode_ids,
    ).fetchone()
    return row is not None


def answer(conn: sqlite3.Connection, ref: str, now: datetime, *, use: bool) -> Wish:
    """A person says whether the release that waits as *ref* is its title's. With *use* room is made
    for it as for any, and else it is blocklisted. Raises ``UnknownDownload`` where that is no
    longer the question."""
    wish = next((w for w in in_question(conn, now) if w.ref == ref), None)
    if wish is None:
        raise UnknownDownload(f"no release waits as {ref}")
    if use:
        state.choose_release(conn, wish.job, wish.rank, outcome=search_state.NO_SPACE)
    else:
        state.refuse_release(conn, wish.job, wish.rank, now.isoformat(), reason=REFUSED)
    return wish


def claims(
    conn: sqlite3.Connection, now: datetime
) -> tuple[tuple[Landing, tuple[DiskUse, ...]], ...]:
    """``Engine.wishes``. One that a disk outside the library has no room for is left out, as
    room made in the library would not get it fetched, and so is one that may be another title's."""
    found = [wish for wish in waiting(conn, now) if not wish.unsure]
    rooms = Rooms(conn) if found else None
    out = []
    for wish in found:
        assert rooms is not None
        ways = rooms.ways(wish.root, wish.library)
        if not ways or not rooms.fits_apart(ways, wish.size):
            continue
        uses = tuple(
            DiskUse(
                way.folder,
                wish.size,
                at_once=needed(way, wish.size),
                passing=way.passing,
                waits=True,
            )
            for way in ways
            if not way.apart
        )
        out.append((Landing(wish.ref, wish.key, wish.title, wish.folder, wish.size), uses))
    return tuple(out)


def search_again(conn: sqlite3.Connection, now: datetime) -> int:
    """Queue again, as it was asked for, each search whose release there is room for by now;
    returns how many."""
    found = waiting(conn, now)
    rooms = Rooms(conn) if found else None
    ready = {}
    for wish in found:
        assert rooms is not None
        if wish.unit in ready:
            continue
        if wish.unsure:
            there = wish.size <= (allowance.spare_room(conn, wish.unit) or 0)
        else:
            there = has_room(rooms.into(wish.root, wish.library), wish.size)
        if there:
            ready[wish.unit] = wish
    for wish in ready.values():
        search_state.enqueue(
            conn, wish.unit, wish.reason, now.isoformat(), requested_by=wish.requested_by
        )
    return len(ready)
