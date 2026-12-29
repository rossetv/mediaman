"""The poster of each title in Activity, from what mediaman already holds: nobody is asked.

A deleted title has the copy of Plex's poster kept of it, where one was, before any poster found
by its name alone, which may be another film's. A page of events is read with a fixed few queries,
however many events it has.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import NamedTuple

from mediaman.domain.library import catalog
from mediaman.domain.library.pictures import poster_folder, stored_poster
from mediaman.web.repository.activity import identity_of_id
from mediaman.web.repository.watch_library import scanned_library_ids
from mediaman.web.routes.downloads_strip import held_poster, sized_poster
from mediaman.web.routes.poster.fetch import POSTER_WIDTH, POSTER_WIDTHS
from mediaman.web.routes.poster.title_art import title_art

# CSS px of the poster in a row of Activity.
_DRAWN_WIDTH = 32
_SEASON_PART = re.compile(r"\s·\s(?:Season |Specials).*", re.S)


class _Event(NamedTuple):
    key: str  # its Plex rating key, "" without one
    kind: str  # "movie", "tv", or "" where nothing says
    tmdb_id: int | None
    tvdb_id: int | None
    title: str  # casefolded, without the season it names
    said: str  # the same as it is written
    deletion: bool  # it tells that the title was deleted or evicted


class _Title(NamedTuple):
    """A title as the library or a record has it."""

    kind: str
    tmdb_id: int | None
    tvdb_id: int | None
    title: str
    #: The library's rating key of the title; "" in a record.
    key: str = ""
    #: The poster a record holds, at mediaman's own address; "" without one.
    poster: str = ""


class _Index:
    """Titles by their number and by their name, so that no event reads them all."""

    def __init__(self, titles: Iterable[_Title]) -> None:
        self.numbered: defaultdict[tuple[str, str, int], list[_Title]] = defaultdict(list)
        self.named: defaultdict[str, list[_Title]] = defaultdict(list)
        for title in titles:
            self.named[title.title].append(title)
            if title.tmdb_id:
                self.numbered["tmdb", title.kind, title.tmdb_id].append(title)
            if title.tvdb_id and title.kind == "tv":
                self.numbered["tvdb", "tv", title.tvdb_id].append(title)


def add_posters(conn: sqlite3.Connection, items: Sequence[dict[str, object]]) -> None:
    """Give each of *items* a ``poster`` address, "" for one that has no known poster."""
    events = [_event(item) for item in items]
    for item in items:
        item["poster"] = ""
    wanted = [(item, event) for item, event in zip(items, events, strict=True) if event]
    if not wanted:
        return
    keys, library = _library(conn)
    kept = _kept_posters(conn, {e.key for _item, e in wanted if e.deletion and e.key not in keys})
    left = []
    for item, event in wanted:
        if event.key in keys:
            item["poster"] = _own_poster(event.key)
            continue
        held = _matching(library, event)
        # A held film with only the name may be another; a season's name is its show's.
        sure = bool(held) and (held[0].kind == "tv" or bool(_numbered(library, event)))
        if event.key in kept and not sure:
            item["poster"] = kept[event.key]
        elif held:
            item["poster"] = _own_poster(held[0].key)
        else:
            left.append((item, event))
    if not left:
        return
    records = _records(conn, [event for _item, event in left])
    gone = _deleted_keys(conn, [event.key for _item, event in left if event.key])
    told: dict[tuple[str, int], str] = {}
    for item, event in left:
        poster = _told_poster(records, event, told)
        if poster:
            item["poster"] = sized_poster(poster, _DRAWN_WIDTH)
        elif event.key in gone:
            # Plex may still have the poster of a title that is gone.
            item["poster"] = _own_poster(event.key)


def _own_poster(key: str) -> str:
    return sized_poster(title_art(key)["poster_url"], _DRAWN_WIDTH)


def _kept_posters(conn: sqlite3.Connection, keys: set[str]) -> dict[str, str]:
    """The address of the copy of Plex's poster kept under each of *keys* that has one, at a
    width the copy is served at once Plex has it no more."""
    folder = poster_folder(conn) if keys else None
    kept: dict[str, str] = {}
    if folder is None:
        return kept
    for key in keys:
        for width in POSTER_WIDTHS:
            names = [f"{key}:w{width}", f"{key}:original"]
            if width == POSTER_WIDTH:
                names.append(key)
            if any(stored_poster(folder, name).is_file() for name in names):
                kept[key] = f"{title_art(key)['poster_url']}?w={width}"
                break
    return kept


def _event(item: dict[str, object]) -> _Event | None:
    """What *item* says of its title; None for one that is of none."""
    title = _SEASON_PART.sub("", str(item.get("line_title") or ""))
    if item.get("is_security") or title in ("", "Unknown"):
        return None
    kind, tmdb_id, tvdb_id = (item.get(k) for k in ("media_type", "tmdb_id", "tvdb_id"))
    media_id, action = str(item.get("media_item_id") or ""), str(item.get("action") or "")
    named = identity_of_id(media_id, action)
    # Gone from the library, a deleted title is still under the id it was held by.
    deletion = action in ("deleted", "evicted")
    key = item.get("plex_rating_key") or (media_id if deletion else "")
    return _Event(
        str(key),
        _kind(kind) or named.media_type,
        tmdb_id if isinstance(tmdb_id, int) else named.tmdb_id,
        tvdb_id if isinstance(tvdb_id, int) else named.tvdb_id,
        title.casefold(),
        title,
        deletion,
    )


def _kind(media_type: object) -> str:
    if not media_type:
        return ""
    return "movie" if media_type == "movie" else "tv"


def _library(conn: sqlite3.Connection) -> tuple[set[str], _Index]:
    """The rating keys a poster is served for in the scanned libraries, and their titles."""
    rows = conn.execute(
        "SELECT id, plex_rating_key, show_rating_key, media_type, tmdb_id, tvdb_id,"
        " COALESCE(show_title, title) AS title FROM media_items"
        " WHERE plex_library_id IN (SELECT CAST(value AS INTEGER) FROM json_each(?))"
        " ORDER BY unlisted, added_at DESC",
        (json.dumps(scanned_library_ids(conn)),),
    ).fetchall()
    keys: set[str] = set()
    titles = []
    for row in rows:
        keys.update(k for k in (row["id"], row["plex_rating_key"], row["show_rating_key"]) if k)
        kind = _kind(row["media_type"])
        key = row["plex_rating_key"] if kind == "movie" else row["show_rating_key"]
        if key:
            titles.append(
                _Title(kind, row["tmdb_id"], row["tvdb_id"], row["title"].casefold(), key)
            )
    return keys, _Index(titles)


def _records(conn: sqlite3.Connection, events: Sequence[_Event]) -> _Index:
    """What the records of wishes, downloads, picks and deletions know of the titles of
    *events*, those with a poster first."""
    rows = conn.execute(
        "SELECT * FROM ("
        "SELECT media_type, tmdb_id, NULL AS tvdb_id, title, poster_url FROM suggestions"
        " UNION ALL SELECT media_type, tmdb_id, NULL, title, poster_url FROM user_picks"
        " UNION ALL SELECT media_type, tmdb_id, tvdb_id, title, NULL FROM download_notifications"
        " UNION ALL SELECT media_type, tmdb_id, tvdb_id, title, NULL FROM deleted_media"
        " UNION ALL SELECT 'movie', tmdb_id, NULL, title, NULL FROM engine_movies"
        " UNION ALL SELECT 'tv', tmdb_id, tvdb_id, title, NULL FROM engine_series"
        ") WHERE tmdb_id IN (SELECT value FROM json_each(?))"
        " OR tvdb_id IN (SELECT value FROM json_each(?))"
        " OR title COLLATE NOCASE IN (SELECT value FROM json_each(?))",
        (
            json.dumps([e.tmdb_id for e in events if e.tmdb_id]),
            json.dumps([e.tvdb_id for e in events if e.tvdb_id]),
            json.dumps([e.said for e in events]),
        ),
    ).fetchall()
    found = [
        _Title(
            _kind(row["media_type"]),
            row["tmdb_id"],
            row["tvdb_id"],
            row["title"].casefold(),
            poster=catalog.tmdb_image_url(row["poster_url"], "w185") or "",
        )
        for row in rows
    ]
    return _Index(sorted(found, key=lambda title: not title.poster))


def _numbered(index: _Index, event: _Event) -> list[_Title]:
    """Those of the titles that have *event*'s number."""
    if event.tmdb_id and event.kind:
        found = index.numbered.get(("tmdb", event.kind, event.tmdb_id))
        if found:
            return found
    if event.tvdb_id and event.kind != "movie":
        return index.numbered.get(("tvdb", "tv", event.tvdb_id), [])
    return []


def _matching(index: _Index, event: _Event) -> list[_Title]:
    """Those of the titles that are *event*'s: by its number, else by its exact title where one
    title alone has it."""
    if found := _numbered(index, event):
        return found
    named = [
        t
        for t in index.named.get(event.title, ())
        if (not event.kind or t.kind == event.kind)
        and not (event.tmdb_id and t.tmdb_id and t.tmdb_id != event.tmdb_id)
        and not (event.tvdb_id and t.tvdb_id and t.tvdb_id != event.tvdb_id)
    ]
    one = len({(t.kind, t.tmdb_id or t.tvdb_id or t.key) for t in named}) == 1
    return named if one else []


def _told_poster(records: _Index, event: _Event, told: dict[tuple[str, int], str]) -> str:
    """The poster TMDB told of the event's title before, else one a record holds."""
    found = _matching(records, event)
    numbers = [(event.kind, event.tmdb_id)] if event.kind and event.tmdb_id else []
    numbers += [(t.kind, t.tmdb_id) for t in found if t.tmdb_id]
    for kind, tmdb_id in dict.fromkeys(numbers):
        if tmdb_id is None:
            continue
        if (kind, tmdb_id) not in told:
            told[kind, tmdb_id] = held_poster(kind, tmdb_id)
        if told[kind, tmdb_id]:
            return told[kind, tmdb_id]
    return next((t.poster for t in found if t.poster), "")


def _deleted_keys(conn: sqlite3.Connection, keys: list[str]) -> set[str]:
    """Those of *keys* a poster is served for because the title was deleted."""
    rows = conn.execute(
        "SELECT DISTINCT media_item_id FROM audit_log WHERE action IN ('deleted', 'evicted')"
        " AND media_item_id IN (SELECT value FROM json_each(?))",
        (json.dumps(keys),),
    )
    return {row[0] for row in rows}
