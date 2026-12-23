"""The releases found for what is wanted that wait for nothing but room.

A search that finds only releases too large for the space free keeps those it would take. While
they are still what is missing, and would be taken were there room, the evictor makes room for
them on the library's disks, and the search is made again once that room is free: nothing is
fetched on room that is yet to be made. All of it is read from the searches
kept, so a restart forgets no wish and claims none twice.
"""

from __future__ import annotations

import json
import posixpath
import sqlite3
from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from typing import NamedTuple, cast

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import DiskUse, Kind, Landing, TitleKey, UnknownDownload
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.library.namesakes import NOT_THERE_SQL, waits_for_another
from mediaman.domain.engine.library.wanted import (
    _EPISODES_FROM,
    _EPISODES_WHERE,
    _MOVIES_FROM,
    _MOVIES_WHERE,
)
from mediaman.domain.engine.search.context import aired_ids
from mediaman.domain.engine.search.space import Rooms, free_bytes_for, has_room, needed
from mediaman.domain.eviction.config import read_eviction_config

#: How long what such a search found is kept, and room is made for it: past the start of the next
#: day, when the daily eviction limit begins again.
KEPT = timedelta(days=1)
#: The blocklist's reason for one a person said is not the title's.
REFUSED = f"{state.MAYBE_OTHER_SHOW}an admin said it isn’t this title"

# That a release was kept out for want of room.
_LACKED_ROOM = 'c.rejection LIKE \'%"reason": "no_space"%\''
# How a search ends that was not made to its end, or could not send what it found.
_CUT_SHORT = (
    "unavailable",
    search_state.DAILY_LIMIT,
    search_state.INTERRUPTED,
    "error",
    "client_busy",
    "library_away",
    "not_fetched",
)
# The last search of each unit, of those that ended for want of room.
_WAITING = (
    "SELECT j.*, c.rank, MAX(c.size_bytes) AS size, c.parsed, c.release_title FROM engine_search_jobs j"
    " JOIN engine_release_candidates c ON c.search_job_id = j.id"
    # Nothing goes for a better copy nobody asked for.
    " WHERE j.outcome IN (?, ?) AND j.reason != 'cutoff' AND c.rank IS NOT NULL AND c.expires_at > ?"
    # Nor for one there was room for: it was not taken for something else.
    f" AND {_LACKED_ROOM}"
    " AND NOT EXISTS (SELECT 1 FROM engine_search_jobs l WHERE l.kind = j.kind"
    "  AND l.title_id = j.title_id AND l.started_at IS NOT NULL AND l.id > j.id"
    # A search of the whole show and one of a season may have found the same release.
    "  AND (l.season_number IS j.season_number"
    "   OR l.season_number IS NULL OR j.season_number IS NULL))"
    " GROUP BY j.id, c.rank ORDER BY j.id, c.rank"
)
_NOT_COMING = "NOT EXISTS (SELECT 1 FROM engine_grab_items i WHERE i.active = 1 AND "


#: Whether the grabber would ask any of the indexers for a release of the title now.
MayFetch = Callable[[Unit, Collection[int]], bool]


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


def waiting(
    conn: sqlite3.Connection, now: datetime, may_fetch: MayFetch | None = None
) -> list[Wish]:
    """Every release that waits for room and would be taken now if there were, the longest waiting
    first."""
    found = []
    for row in conn.execute(
        _WAITING, (search_state.NO_SPACE, search_state.UNSURE_NO_SPACE, now.isoformat())
    ).fetchall():
        title = _missing(conn, row, now)
        if title is None or not row["size"] or not _is_taken(conn, row, now, may_fetch):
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
        if wish.unsure and not _own_files(conn, wish.episode_ids)
    ]


def _is_taken(
    conn: sqlite3.Connection, row: sqlite3.Row, now: datetime, may_fetch: MayFetch | None
) -> bool:
    """Whether the search made again for the release kept as *row* would take it, by what kept it
    from a grab since it was found: nothing goes for one that stays where it is."""
    kind, title_id, pressed = row["kind"], row["title_id"], row["reason"] == "press"
    unit = Unit(kind, title_id, row["season_number"])
    copies = conn.execute(
        "SELECT guid, indexer_id, release_title, published_at FROM engine_release_candidates"
        " WHERE search_job_id = ? AND rank = ?",
        (row["id"], row["rank"]),
    ).fetchall()
    offered = [
        copy["indexer_id"]
        for copy in copies
        if not state.is_blocklisted(
            conn, kind, copy["release_title"], guid=copy["guid"], indexer_id=copy["indexer_id"],
            published_at=copy["published_at"], title_id=title_id,
        )
        and (pressed or not failures.deleted_by_hand(conn, kind, title_id, copy["release_title"]))
    ]  # fmt: skip
    if not offered or (may_fetch is not None and not may_fetch(unit, offered)):
        return False
    held = json.loads(row["parsed"] or "{}").get("episode_ids") or [title_id]
    # The grabber refuses it too: a file of it stays while the other show's disk is away.
    if waits_for_another(conn, kind, title_id, held):
        return False
    theirs = (
        state.asked_items(conn, kind, title_id, unit.season)
        if row["reason"] == "retry"
        else frozenset()
    )
    if state.another_copy_of(conn, kind, title_id, theirs) and state.given_up_items(
        conn, kind, title_id
    ).intersection(held):
        return False
    if kind == "movie" or not _own_files(conn, held):
        return True
    if json.loads(row["parsed"] or "{}").get("doubt"):
        return False  # none that may be another title's takes a file's place, chosen or not
    if theirs:
        return allowance.kept_enough(conn, unit).isdisjoint(held)
    return pressed or not allowance.held_back(
        conn, unit, tuple(held), row["size"], now, only_way=True
    )


def _own_files(conn: sqlite3.Connection, episodes: Collection[int]) -> bool:
    """Whether any of *episodes* has a file that is not known to be another show's."""
    marks = ", ".join("?" for _ in episodes)
    row = conn.execute(
        # rationale: only "?" placeholders are interpolated; every value is bound
        "SELECT 1 FROM engine_episodes WHERE file_id IS NOT NULL"  # nosec B608
        f" AND file_id NOT IN ({NOT_THERE_SQL}) AND id IN ({marks}) LIMIT 1",
        (*episodes,),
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
    conn: sqlite3.Connection, now: datetime, may_fetch: MayFetch | None = None
) -> tuple[tuple[Landing, tuple[DiskUse, ...]], ...]:
    """``Engine.wishes``, of the releases the grabber *may_fetch*. One that a disk outside the
    library has no room for is left out, as room made in the library would not get it fetched, and
    so is one that may be another title's."""
    found = [wish for wish in waiting(conn, now, may_fetch) if not wish.unsure]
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


def with_room_now(conn: sqlite3.Connection, unit: Unit, job_id: int) -> frozenset[int]:
    """What the releases bring (episodes, or the film) that the last search of the unit before
    *job_id* found and only room kept out, and that there is room for by now: titles may have gone
    for them. None once a search since could have had them."""
    marks = ", ".join("?" for _ in _CUT_SHORT)
    last = conn.execute(
        # rationale: only "?" placeholders are interpolated; every value is bound
        "SELECT id, outcome FROM engine_search_jobs WHERE kind = ? AND title_id = ?"  # nosec B608
        " AND (season_number IS ? OR season_number IS NULL) AND id < ? AND started_at IS NOT NULL"
        f" AND COALESCE(outcome, '') NOT IN ('', {marks}) ORDER BY id DESC LIMIT 1",
        (unit.kind, unit.title_id, unit.season, job_id, *_CUT_SHORT),
    ).fetchone()
    if last is None or last["outcome"] != search_state.NO_SPACE:
        return frozenset()
    found = conn.execute(
        "SELECT size_bytes, parsed FROM engine_release_candidates c WHERE search_job_id = ?"
        f" AND rank IS NOT NULL AND {_LACKED_ROOM}",
        (last["id"],),
    ).fetchall()
    free = free_bytes_for(conn, unit) if found else None
    return frozenset(
        slot
        for row in found
        if has_room(free, row["size_bytes"] or 0)
        for slot in json.loads(row["parsed"] or "{}").get("episode_ids") or [unit.title_id]
    )


def _end_choices(conn: sqlite3.Connection, now: datetime) -> None:
    """End each choice of a release for what has come another way, or is not wanted any more, and
    look at once for what of it is still missing."""
    for kind, title_id in state.titles_chosen_for(conn):
        for one in state.chosen_releases(conn, kind, title_id):
            unit = Unit(cast(Kind, kind), title_id, one["season"])
            if kind == "movie":
                sql = "SELECT 1 FROM engine_movies WHERE id = ? AND file_id IS NOT NULL"
                came = conn.execute(sql, (title_id,)).fetchone() is not None
            else:
                came = _own_files(conn, one["episodes"])
            wanted = search_state.is_wanted(conn, unit)
            if wanted and not came:
                continue
            state.forget_chosen(conn, kind, title_id, one["copies"])
            if wanted:
                search_state.end_wait(conn, unit, search_state.CHOSEN_OVER)
                search_state.enqueue(conn, unit, "backlog", now.isoformat())


def search_again(conn: sqlite3.Connection, now: datetime) -> int:
    """Queue again, as it was asked for, each search whose release there is room for by now;
    returns how many."""
    _end_choices(conn, now)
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
