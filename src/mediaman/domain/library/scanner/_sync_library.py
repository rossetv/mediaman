"""What the library sync reads of each library, and how it stores it a page at a time.

Kept out of engine so the orchestrator stays small. Like _scan_library, these are
module-level functions taking the mediaman.domain.library.scanner.engine.ScanEngine.

A library is read whole, a full walk, once a day, when no sync of it has ended well
yet, or when Plex holds another library under its id. Otherwise a run reads only the
titles Plex added, changed or saw watched since the last one that ended well; which
titles Plex lists now comes from a listing of keys, so one Plex no longer lists still
goes at once. Either way titles are read and stored a page at a time, each page
committed before the next is read: what a sync holds does not grow with the library,
and no write lock is held while Plex is waited on.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from plexapi.exceptions import BadRequest

from mediaman.domain.library.metadata._plex_types import PlexWatchEntry
from mediaman.domain.library.scanner import repository
from mediaman.domain.library.scanner._scan_library import begin_write, with_mediaman_play
from mediaman.domain.library.scanner.fetch import (
    _HISTORY_ERRORS,
    PlexItemFetch,
    season_media_type,
)
from mediaman.domain.library.scanner.repository.rekeyed import copies, fetch_title
from mediaman.domain.library.scanner.repository.watch_credit import credited_since
from mediaman.shared.time import now_iso, parse_iso_utc

if TYPE_CHECKING:
    from mediaman.domain.library.scanner.engine import ScanEngine

logger = logging.getLogger(__name__)

# Settings key holding, for each library, from when its next sync reads and when it was
# last walked whole.
MARKS_KEY = "library_sync_marks"
# Settings key holding, for each library, the films or shows whose file was replaced, by key,
# with when: Plex dates no change then, so a run reads them as it does a title Plex changed.
REREAD_KEY = "library_sync_reread"
# How long a replaced file waits before a run reads it, for Plex to have scanned its folder.
REREAD_AFTER = timedelta(minutes=10)
# Daily because Plex does not mark a file replaced by an upgrade as changed.
FULL_WALK_EVERY = timedelta(days=1)
# Plex may list a change a little after the time it gives it, so each run reads back this far.
OVERLAP = timedelta(minutes=5)
MOVIE_PAGE = 100
SHOW_PAGE = 20
# How many shows with a removed season a run asks after: each takes requests of its own.
SHOWS_ASKED = 5
# media_items.unlisted of a title Plex's last trusted listing was found without.
_UNLISTED = 1


@dataclass
class LibraryRead:
    """What a sync knows of one library before it stores any of it."""

    library_id: str
    shows: bool
    #: Whether every title of it is read, not only those changed since the last sync.
    full: bool
    #: Every film, or season, Plex lists in it.
    listed: set[str]
    #: The keys of the films, or of the shows, to read and store, in order.
    to_read: list[str] = field(default_factory=list)
    #: When each title or episode was last watched, by its key.
    views: dict[str, datetime] = field(default_factory=dict)
    #: False when Plex did not give the watch history: then nothing of it is stored.
    history_read: bool = True
    #: The replaced films, or shows, due to be read, with when each was marked; the mark goes
    #: once it is stored, unless it was marked again meanwhile.
    reread: dict[str, str] = field(default_factory=dict)
    #: What mediaman removed that Plex still lists.
    removed: set[str] = field(default_factory=set)
    #: Which page of those the run asked Plex about.
    turn: int = 0


def read_marks(conn: sqlite3.Connection) -> dict[str, dict[str, object]]:
    """Return each library's mark; one that cannot be read is none, and has it walked whole."""
    try:
        stored = json.loads(repository.read_setting(conn, MARKS_KEY) or "{}")
    except ValueError:
        return {}
    if not isinstance(stored, dict):
        return {}
    return {lib_id: mark for lib_id, mark in stored.items() if isinstance(mark, dict)}


def write_marks(conn: sqlite3.Connection, marks: Mapping[str, Mapping[str, object]]) -> None:
    """Store each library's mark. No commit."""
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (MARKS_KEY, json.dumps(marks, sort_keys=True), now_iso()),
    )


def next_mark(
    engine: ScanEngine,
    read: LibraryRead,
    previous: Mapping[str, object] | None,
    failed: Iterable[str],
) -> dict[str, object]:
    """Return the mark of a library whose sync ended well; *failed* are read again next time."""
    started = engine._started_at
    return {
        "since": started,
        "full_at": started if read.full or previous is None else previous.get("full_at"),
        "uuid": engine._library_uuids.get(read.library_id),
        "type": engine._library_types.get(read.library_id),
        "retry": sorted(failed),
        "removed": sorted(read.removed),
        "turn": read.turn,
    }


def _since(
    engine: ScanEngine, library_id: str, mark: Mapping[str, object] | None
) -> datetime | None:
    """Return from when a run reads library *library_id*, or None when it walks it whole."""
    started = parse_iso_utc(engine._started_at or "")
    if engine._full_walk or not mark or started is None:
        return None
    if mark.get("uuid") != engine._library_uuids.get(library_id):
        return None
    if mark.get("type") != engine._library_types.get(library_id):
        return None
    since, full_at = (
        parse_iso_utc(value) if isinstance(value, str) else None
        for value in (mark.get("since"), mark.get("full_at"))
    )
    if since is None or full_at is None or since > started:
        return None
    if started - full_at >= FULL_WALK_EVERY:
        return None
    return since - OVERLAP


def _rereads(conn: sqlite3.Connection) -> dict[str, dict[str, str]]:
    """Return, for each library, when each of its replaced titles was marked."""
    try:
        stored = json.loads(repository.read_setting(conn, REREAD_KEY) or "{}")
    except ValueError:
        return {}
    if not isinstance(stored, dict):
        return {}
    return {
        lib_id: {k: at for k, at in keys.items() if isinstance(at, str)}
        for lib_id, keys in stored.items()
        if isinstance(keys, dict)
    }


def _write_rereads(conn: sqlite3.Connection, rereads: Mapping[str, Mapping[str, str]]) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (
            REREAD_KEY,
            json.dumps({k: v for k, v in rereads.items() if v}, sort_keys=True),
            now_iso(),
        ),
    )


def mark_replaced(
    conn: sqlite3.Connection,
    *,
    show: bool,
    tmdb_id: int | None,
    tvdb_id: int | None,
    library_id: str | None,
) -> int:
    """Have the next run read again the title whose file was replaced, which Plex dates no change.

    Finds the title in the library by its ids (in *library_id* only, when given) and marks
    the show, or the film, so a run reads it once Plex has had time to scan. Returns how
    many it marked: none when no title is stored under those ids, since a library not
    stored yet is read whole. No commit; the caller holds the write lock.
    """
    ids = [
        (column, value) for column, value in (("tmdb_id", tmdb_id), ("tvdb_id", tvdb_id)) if value
    ]
    if not ids:
        return 0
    where = " OR ".join(f"{column} = ?" for column, _ in ids)
    sql = (
        "SELECT DISTINCT plex_library_id, COALESCE(show_rating_key, plex_rating_key) AS key "
        f"FROM media_items WHERE ({where}) AND (show_rating_key IS NOT NULL) = ?"
    )
    params: list[object] = [value for _, value in ids]
    params.append(int(show))
    if library_id is not None:
        # The column's INTEGER affinity matches "3" to 3; an id that is no number matches none.
        sql += " AND plex_library_id = ?"
        params.append(library_id)
    found = conn.execute(sql, params).fetchall()
    rereads = _rereads(conn)
    at = now_iso()
    for row in found:
        rereads.setdefault(str(row["plex_library_id"]), {})[row["key"]] = at
    if found:
        _write_rereads(conn, rereads)
    return len(found)


def _due_rereads(engine: ScanEngine, library_id: str) -> dict[str, str]:
    """Return the replaced titles of a library marked long enough ago, with when each was."""
    started = parse_iso_utc(engine._started_at or "")
    if started is None:
        return {}
    marked = _rereads(engine._conn).get(library_id, {})
    return {
        key: at
        for key, at in marked.items()
        if (when := parse_iso_utc(at)) is not None and started - when >= REREAD_AFTER
    }


def _order(key: str) -> tuple[int, str]:
    return (int(key), "") if key.isdecimal() else (0, key)


def _still_removed(
    engine: ScanEngine,
    library_id: str,
    listed: Mapping[str, str],
    changed: Collection[str],
    turn: int | None,
) -> set[str]:
    """Of what mediaman removed among *listed*, each key with that of the film or show to read it
    by: what no file is back of.

    Plex may list the removed for ever, and dates no change where a file is replaced. So a run asks
    after those it dates one of, by *changed*, and after one page of the rest, by *turn*; after all
    of them where *turn* is None. What it was not asked, or did not say, is still gone."""
    gone = engine.removed_keys(library_id, listed)
    shows = engine._library_types[library_id] == "show"
    read = engine._plex.read_shows if shows else engine._plex.read_movies
    size = SHOWS_ASKED if shows else MOVIE_PAGE
    keys = sorted({listed[key] for key in gone}, key=_order)
    pages = [keys[at : at + size] for at in range(0, len(keys), size)]
    if turn is not None and pages:
        dated = [key for key in keys if key in changed][:size]
        rest = [key for key in pages[turn % len(pages)] if key not in dated]
        pages = [page for page in (dated, rest) if page]
    for page in pages:
        try:
            items = list(read(library_id, page))
        except (*_HISTORY_ERRORS, ValueError):
            logger.warning(
                "Plex did not say what files it has of titles removed from library %s",
                library_id,
                exc_info=True,
            )
            break
        gone -= {item["plex_rating_key"] for item in items if engine.has_file(library_id, item)}
    return gone


def read_library(
    engine: ScanEngine, library_id: str, mark: Mapping[str, object] | None
) -> LibraryRead:
    """Find what Plex lists in a library, and which of its titles to read. No DB writes.

    Plex's reads raise as the fetch does; a watch history Plex does not give is noted
    on what is returned instead.
    """
    plex, conn = engine._plex, engine._conn
    shows = engine._library_types[library_id] == "show"
    since = _since(engine, library_id, mark)
    reread = _due_rereads(engine, library_id)
    retry = _keys_of(mark, "retry") | reread.keys()
    stored = {
        row["id"]: row
        for row in conn.execute(
            "SELECT id, unlisted, episode_keys FROM media_items WHERE plex_library_id = ?",
            (int(library_id),),
        )
    }
    # Plex lists for a while what mediaman removed: it counts as gone, stored or not.
    removed = _keys_of(mark, "removed")
    before = mark.get("turn") if mark else None
    turn = before + 1 if isinstance(before, int) else 0
    changed: set[str] = set()
    if since is not None:
        try:
            changed = plex.changed_keys(library_id, shows=shows, since=since)
        except BadRequest:
            logger.warning(
                "Plex refused the filter on changes for library %s — read whole", library_id
            )
            since = None

    show_of: dict[str, str] = {}
    if shows:
        seasons = list(plex.list_seasons(library_id))
        show_of = {season.key: season.show_key for season in seasons}
        removed = _still_removed(
            engine, library_id, show_of, changed, None if since is None else turn
        )
        listed = show_of.keys() - removed
        new = listed - stored.keys()
        if since is not None:
            changed |= {
                season.show_key
                for season in seasons
                if season.key in new
                or (season.updated_at is not None and season.updated_at >= since)
            }
            # Plex dates no change when an episode goes, nor lists a season's episode count.
            episodes: dict[str, set[str]] = {}
            for key, season_key in plex.list_episode_keys(library_id):
                if season_key in listed:
                    episodes.setdefault(season_key, set()).add(key)
            changed |= {
                show_of[key]
                for key in listed - new
                if episodes.get(key, set()) != _stored_episode_keys(stored[key]["episode_keys"])
            }
        everything = list(dict.fromkeys(s.show_key for s in seasons if s.show_key))
    else:
        known: set[str] | None = None
        if since is not None:
            # Plex lists every film stored as listed, and those changed or held to retry,
            # if it lists as many; a held film not stored yet makes a gone one show.
            known = {k for k, row in stored.items() if row["unlisted"] != _UNLISTED} | changed
            known |= retry | removed
            if plex.count_movies(library_id) != len(known):
                known = None
        listed = known if known is not None else set(plex.list_movie_keys(library_id))
        removed = _still_removed(
            engine,
            library_id,
            {key: key for key in listed},
            changed,
            None if since is None else turn,
        )
        listed -= removed
        new = listed - stored.keys()
        changed |= new
        everything = sorted(listed, key=_order)

    read = LibraryRead(
        library_id=library_id,
        shows=shows,
        full=since is None,
        listed=listed,
        reread=reread,
        removed=removed,
        turn=turn,
    )
    try:
        # A title not stored yet may have been watched before *since*.
        views, show_of_episode = plex.latest_views(
            library_id, since=None if since is None or new else since
        )
    except (*_HISTORY_ERRORS, ValueError):
        logger.warning(
            "Library sync could not read the watch history of library %s — none of it is "
            "stored this run, and none of it is removed for that",
            library_id,
            exc_info=True,
        )
        read.history_read = False
        return read
    for key, at in engine._fetcher._part_watched(library_id).items():
        views[key] = max(at, views.get(key, at))
    read.views = views
    if since is None:
        read.to_read = everything
        return read

    watched = {key for key, at in views.items() if at >= since}
    watched |= credited_since(conn, since.isoformat())
    watched |= retry
    if shows:
        changed |= {show_of.get(key) or show_of_episode.get(key) or key for key in watched}
    else:
        changed |= watched
    read.to_read = [key for key in everything if key in changed]
    return read


def _keys_of(mark: Mapping[str, object] | None, name: str) -> set[str]:
    keys = mark.get(name) if mark else None
    return {key for key in keys if isinstance(key, str)} if isinstance(keys, list) else set()


def _stored_episode_keys(stored: str | None) -> set[str]:
    try:
        episodes = json.loads(stored or "[]")
    except ValueError:
        return set()
    if not isinstance(episodes, list):
        return set()
    return {str(e.get("key")) for e in episodes if isinstance(e, dict) and e.get("key")}


def _watches(item: Mapping[str, object], views: Mapping[str, datetime]) -> list[PlexWatchEntry]:
    """Return the last watch of *item*: its own, or that of any of its episodes."""
    keys = [item["plex_rating_key"]]
    episodes = item.get("episodes")
    if isinstance(episodes, list):
        keys += [episode.get("key") for episode in episodes if isinstance(episode, Mapping)]
    at = max((views[key] for key in keys if isinstance(key, str) and key in views), default=None)
    return [{"viewed_at": at}] if at is not None else []


def store_library(engine: ScanEngine, read: LibraryRead, summary: dict[str, int]) -> set[str]:
    """Read and store the titles of *read*, a page at a time, each page committed.

    Returns the keys to read again next run: of each film, or show, that Plex did
    not give when asked, or one of whose titles failed to store. Plex's reads raise
    as the fetch does.
    """
    if not read.history_read:
        return set()
    plex, conn = engine._plex, engine._conn
    size = SHOW_PAGE if read.shows else MOVIE_PAGE
    library_title = engine._library_titles.get(read.library_id, "")
    failed: set[str] = set()
    for start in range(0, len(read.to_read), size):
        page = read.to_read[start : start + size]
        items = (
            [
                engine.placed(read.library_id, item)
                for item in plex.read_shows(read.library_id, page)
            ]
            if read.shows
            else [
                engine.placed(read.library_id, item)
                for item in plex.read_movies(read.library_id, page)
            ]
        )
        fetches = [
            PlexItemFetch(
                item=item,
                library_id=read.library_id,
                media_type=season_media_type(item, library_title) if read.shows else "movie",
                watch_history=_watches(item, read.views),
            )
            for item in items
        ]
        keys = [f.item["plex_rating_key"] for f in fetches]
        given = {str(f.item.get("show_rating_key")) for f in fetches} if read.shows else set(keys)
        failed.update(key for key in page if key not in given)
        read.listed.update(keys)
        engine._listed_keys.update(keys)
        credited = repository.last_credited_by_media_item(conn, keys)
        begin_write(conn)
        if read.shows:
            # Before any season is stored: one may show its show to be a kept one under a new key.
            repository.carry_show_keeps(conn, items, engine._listed_keys)
        stored = []
        for f in fetches:
            key = f.item["plex_rating_key"]
            if engine._upsert_item_isolated(with_mediaman_play(f, credited)):
                summary["synced"] += 1
                stored.append(key)
            else:
                summary["errors"] += 1
                failed.add(str(f.item.get("show_rating_key") or key) if read.shows else key)
        if not read.full:
            _carry_watches_to_copies(conn, stored)
        conn.commit()
    if read.reread:
        begin_write(conn)
        rereads = _rereads(conn)
        marked = rereads.get(read.library_id, {})
        for key, at in read.reread.items():
            if marked.get(key) == at:
                del marked[key]
        _write_rereads(conn, rereads)
        conn.commit()
    return failed


def _carry_watches_to_copies(conn: sqlite3.Connection, media_ids: Iterable[str]) -> None:
    """Give each copy of the titles of *media_ids*, in their library, their last watch.

    A full walk does it as it stores each copy; a run that reads only what changed
    reads no copy that did not.
    """
    for media_id in media_ids:
        title = fetch_title(conn, media_id)
        if title is None:
            continue
        for other in copies(conn, title, every_library_read=False):
            repository.carry_last_watched(conn, other["id"], every_library_read=False)
