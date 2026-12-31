"""Each disk's line of titles, in the order they would be evicted, and what that frees.

A title with files on several disks, as a season can have, is in the line of each with what it
has there, and goes whole: only while all of those disks are there. A show's seasons can lie on
different disks: its place goes by all of them. A season with later ones on other disks that are
there goes only together with those, so by its own disk's line alone it stays; ``joined``, which
knows the other lines, tells whether it may go.

A title's place is when it was last touched: its latest watch by anyone, or its arrival when
that is later. A show takes one place, by its latest-touched season, and its seasons leave
last season first, so what stays is always the start of a show. Every title stays in the line
with a status; only a reclaimable or an unchecked one may be evicted.

What downloads, and whether a title could come back at all, is read from the download engine:
a title it does not track is not reclaimable while only titles that can come back are
evicted.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Literal, NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mediaman.domain.engine import current
from mediaman.domain.engine.api import Engine, EngineUnavailable, QueueItem, QueueStatus, TitleKey
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction import aside
from mediaman.domain.eviction.config import EvictionConfig, read_eviction_config
from mediaman.domain.eviction.copies import (
    as_title,
    engine_ask,
    hand_picked_ids,
    is_fresh,
    match_found,
)
from mediaman.domain.eviction.disks import (
    LibraryDisk,
    _library_folders,
    answering_roots,
    disk_of_path,
    library_disks,
    linked_titles,
)
from mediaman.domain.eviction.kept import a_keep_could_reach, kept_under_another_key
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.eviction.removed import removals
from mediaman.domain.eviction.removing import hanging_folders
from mediaman.domain.library.scanner.repository._protection import (
    fetch_kept_show_keys,
    fetch_protected_media_ids,
)
from mediaman.domain.library.scanner.repository.media_items import read_history_unread
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    fetch_ids_without_own_files,
)
from mediaman.domain.media_actions.swap import UNDER_WAY
from mediaman.platform.storage import configured_delete_roots
from mediaman.platform.storage.deletion import ASIDE, paths_deletable
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.evicted import not_evicted
from mediaman.shared.format import normalise_media_type
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_utc, parse_iso_utc

#: The unit of the keep-free amount and the daily limit, as format_bytes shows it.
GB = 1 << 30
KINDS = ("movie", "tv", "anime")
#: Statuses a title may be evicted in, in line order.
EVICTABLE = frozenset({"reclaimable", "unchecked"})
ARRIVED_TODAY_FOR = timedelta(hours=24)


@dataclass(frozen=True)
class Candidate:
    """A title in a disk's line.

    ``status`` is reclaimable, unchecked (no copy check younger than a week while only
    titles that can come back are evicted), kept, playing, downloading, arrived_today,
    unreadable, outside_folders (a path lies under none of the delete folders) or
    not_reclaimable. ``reason`` is the copy check's reason
    (none_found, hand_picked, not_tracked, error) for not_reclaimable, hardlinked
    for a title whose files have other links (removing it frees no space), shared_file for one whose
    every file another item tracks (none would be removed), or later_season_stays for a
    season whose show has a later season that cannot go, or that is on another disk whose line is
    not known; queue_unreadable when what
    downloads could not be read; cannot_delete for a title unreadable because a file in the delete
    folders by name is still refused; dates_unread for a title unreadable only in its watch history
    or added date; else None.
    ``untouched_at`` is the title's own last touch, None when its dates cannot be read.
    """

    media_item_id: str
    title: str
    show_title: str | None
    season_number: int | None
    show_rating_key: str | None
    kind: str
    size_bytes: int
    untouched_at: datetime | None
    status: str
    reason: str | None = None
    paths: tuple[str, ...] = ()
    #: Its latest watch by anyone, None when nobody is known to have watched it.
    watched_at: datetime | None = None
    #: When its show, or itself, was last touched: what the line is ordered by.
    place: datetime | None = None
    #: The later seasons of its show on other disks, which have to go with it, where nothing on
    #: its own disk makes it stay; and its status once they may.
    later: tuple[str, ...] = ()
    with_later: str = ""
    disk_key: str = ""

    @property
    def evictable(self) -> bool:
        return self.status in EVICTABLE


def joined(line: Iterable[Candidate], find: Callable[[str], Candidate | None]) -> list[Candidate]:
    """*line*, each season with later ones on other disks free to go where all of those are, as
    *find* has them in the lines of their disks."""

    def may_go(media_item_id: str) -> bool:
        # What a later one needs to go with it is later than *line*'s season as well.
        there = find(media_item_id)
        return there is not None and (there.evictable or bool(there.later))

    return [
        replace(c, status=c.with_later, reason=None) if c.later and all(map(may_go, c.later)) else c
        for c in line
    ]


@dataclass(frozen=True)
class KindFigures:
    size_bytes: int
    reclaimable_bytes: int


@dataclass(frozen=True)
class DiskFigures:
    """One disk's storage.

    ``reclaimable_bytes`` is what evicting the line's evictable titles would free, and none while ``held_by`` says why it cannot be made: "untrusted", "stopped" (free space did
    not rise after an eviction), "limit" (today's limit has stopped eviction), "downloads_off" (nothing
    is evicted while downloads are switched off), or "not_moved_in" (nor while a library is being
    brought in). With ``would_be`` (eviction off) it is only what would
    be reclaimable, and ``available_bytes`` is the whole free space; otherwise what free space
    plus reclaimable leaves above the keep-free amount. ``by_kind`` has movie, tv, anime and
    other, the space on the disk no tracked title holds, which is never reclaimable.
    ``leaving_bytes`` are deleted files the disk has yet to give back: in none of the others.
    """

    disk: LibraryDisk
    line: tuple[Candidate, ...]
    total_bytes: int
    free_bytes: int
    keep_free_bytes: int
    reclaimable_bytes: int
    available_bytes: int
    stays_bytes: int
    other_bytes: int
    would_be: bool
    held_by: str | None
    by_kind: Mapping[str, KindFigures]
    leaving_bytes: int = 0


@dataclass(frozen=True)
class Storage:
    """Every library disk's figures, and their sums."""

    disks: tuple[DiskFigures, ...]
    total_bytes: int
    free_bytes: int
    keep_free_bytes: int
    reclaimable_bytes: int
    available_bytes: int
    stays_bytes: int
    other_bytes: int
    would_be: bool
    by_kind: Mapping[str, KindFigures]
    leaving_bytes: int = 0


def scan_zone(conn: sqlite3.Connection) -> tzinfo:
    """The time zone the admin set for scans, which mediaman tells its days in; UTC when it is
    unset or unknown."""
    try:
        return ZoneInfo(get_string_setting(conn, "scan_timezone", default="UTC") or "UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return UTC


def eviction_day(now: datetime, zone: tzinfo = UTC) -> str:
    """The ``eviction_days.day`` of *now*: its date in *zone*, whose midnight is the "tomorrow"
    a held download is told to wait for."""
    return now.astimezone(zone).date().isoformat()


def left_today(
    conn: sqlite3.Connection, disk_key: str, cfg: EvictionConfig, now: datetime
) -> int | None:
    """Bytes today's limit still lets go from the disk; None with the limit off."""
    if not cfg.daily_limit_on:
        return None
    row = conn.execute(
        "SELECT evicted_bytes, allowed_bytes FROM eviction_days WHERE disk_key = ? AND day = ?",
        (disk_key, eviction_day(now, scan_zone(conn))),
    ).fetchone()
    evicted, allowed = (row[0], row[1]) if row else (0, 0)
    return max(cfg.daily_limit_gb * GB + allowed - evicted, 0)


def limit_stopped(
    conn: sqlite3.Connection, disk_key: str, cfg: EvictionConfig, now: datetime
) -> bool:
    """Whether today's limit has stopped eviction on the disk: reached, or holding a download."""
    if not cfg.daily_limit_on:
        return False
    if conn.execute(
        "SELECT 1 FROM eviction_notices WHERE disk_key = ? AND kind = 'limit'", (disk_key,)
    ).fetchone():
        return True
    return left_today(conn, disk_key, cfg, now) == 0


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _key(row: sqlite3.Row) -> TitleKey | None:
    """The engine's key of a library row; a season carries its show's ids."""
    tmdb_id = _int(row["tmdb_id"])
    return None if tmdb_id is None else TitleKey(_kind(row), tmdb_id)


def _kind(row: sqlite3.Row) -> Literal["movie", "tv"]:
    return "movie" if row["media_type"] == "movie" else "tv"


def _engine_downloads(
    queue: Sequence[QueueItem],
) -> tuple[set[TitleKey], set[tuple[TitleKey, int]]]:
    """The titles the engine downloads whole, and the (show, season) it downloads part of;
    what it only searches for downloads nothing yet."""
    whole: set[TitleKey] = set()
    seasons: set[tuple[TitleKey, int]] = set()
    for item in queue:
        if item.status is QueueStatus.SEARCHING:
            continue
        if item.key.kind == "movie" or not item.episodes:
            whole.add(item.key)
        seasons.update((item.key, episode.season) for episode in item.episodes)
    return whole, seasons


def _engine_keys(
    engine: Engine, rows: Sequence[sqlite3.Row]
) -> tuple[dict[str, set[TitleKey]], set[str]]:
    """Per row, every key a download of it may run under, and the ids of those the engine
    tracks. A download holds more widely than a title is tracked: in doubt the files stay."""
    keys: dict[str, set[TitleKey]] = {}
    tracked: set[str] = set()
    titles = [as_title(r) for r in rows]
    found = engine.titles_for([engine_ask(t) for t in titles])
    for r, title, named in zip(rows, titles, found, strict=True):
        key, is_it = match_found(engine, title, named)
        keys[r["id"]] = {k for k in (_key(r), key) if k is not None}
        # A season with no number is no season the engine can be asked for.
        if is_it and (r["media_type"] == "movie" or r["season_number"] is not None):
            tracked.add(r["id"])
    return keys, tracked


def _replacing(conn: sqlite3.Connection) -> set[str]:
    """Titles with another copy under way: a swap, or a copy in another language."""
    marks = ",".join("?" * len(UNDER_WAY))
    ids = {
        r[0]
        # rationale: only "?" placeholders are interpolated; every value is bound
        for r in conn.execute(
            f"SELECT media_id FROM title_swaps WHERE step IN ({marks})",  # nosec B608
            UNDER_WAY,
        )
    }
    for r in conn.execute(
        "SELECT rating_key, season_key FROM language_copies WHERE state = 'asked'"
    ):
        ids.update(k for k in (r[0], r[1]) if k)
    return ids


def is_replacing(conn: sqlite3.Connection, media_item_id: str) -> bool:
    """Whether another copy of the title is under way now, as read at the moment."""
    return media_item_id in _replacing(conn)


def _copy_checks(conn: sqlite3.Connection, now: datetime) -> dict[str, str | None]:
    """Each title's copy check: None where a fresh one found a copy, else the reason. A search
    that found none holds past its week, until a fresh one finds a copy."""
    out: dict[str, str | None] = {}
    for r in conn.execute("SELECT media_item_id, checked_at, found, reason FROM copy_checks"):
        checked = parse_iso_utc(r[1])
        if checked is not None and is_fresh(checked, now):
            out[r[0]] = None if r[2] else (r[3] or "none_found")
        elif not r[2] and r[3] == "none_found":
            out[r[0]] = "none_found"
    return out


def _paths(row: sqlite3.Row) -> list[object] | None:
    """The title's folder or file and each file it tracks; None when they cannot be read."""
    paths: list[object] = [row["file_path"]]
    try:
        tracked = json.loads(row["tracked_files"] or "[]")
    except (TypeError, ValueError):
        return None
    if isinstance(tracked, list):
        paths += [t.get("path") if isinstance(t, dict) else t for t in tracked]
    return paths


def _within_roots(rows: Sequence[sqlite3.Row], may: Mapping[str, bool]) -> set[str]:
    """The ids of *rows* whose every path *may* go."""
    paths = {r["id"]: _paths(r) for r in rows}
    return {
        i
        for i, of_title in paths.items()
        if of_title is not None and all(isinstance(p, str) and may.get(p) for p in of_title)
    }


def _under(path: str, folders: Sequence[str]) -> bool:
    """Whether *path*, as spelt, lies in one of *folders*; no disk is asked."""
    path = os.path.normpath(path)
    return any(path.startswith(os.path.join(os.path.normpath(f), "")) for f in folders if f)


def _lost(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row]) -> set[str]:
    """The ids of *rows* whose files are not at the paths Plex gives, nor found anywhere else."""
    # Imported where used: an app that starts with downloads off loads no engine code.
    from mediaman.domain.engine.library import plex_paths

    is_lost = plex_paths.lost(conn)
    return {
        r["id"]
        for r in rows
        if any(
            isinstance(p, str) and is_lost(str(r["plex_library_id"]), p) for p in _paths(r) or ()
        )
    }


class _Split(NamedTuple):
    """A title with files on this disk and on others."""

    here: tuple[str, ...]
    size_here: int
    #: The library folders of the others.
    folders: frozenset[str]


def _rows_on(
    conn: sqlite3.Connection, disk: LibraryDisk
) -> tuple[list[sqlite3.Row], dict[str, _Split], list[tuple[sqlite3.Row, frozenset[str]]]]:
    """The titles with files on *disk*, by id those that have some elsewhere too, and the
    seasons that are on other disks only, each with its library folders."""
    if not disk.library_ids:
        return [], {}, []
    # A folder of a library that is not ticked says nothing of where a file is.
    every = {*_library_folders(conn), *disk.folders} - {""}
    deepest = [
        (f, os.path.join(os.path.normpath(f), "")) for f in sorted(every, key=len, reverse=True)
    ]
    marks = ",".join("?" * len(disk.library_ids))
    # rationale: only "?" placeholders are interpolated; every value is bound
    found = conn.execute(
        "SELECT mi.*, (SELECT MAX(wp.credited_at) FROM watch_progress wp"  # nosec B608
        "  WHERE wp.media_item_id = mi.id) AS credited_at"
        f" FROM media_items mi WHERE CAST(mi.plex_library_id AS TEXT) IN ({marks})"
        f" AND mi.unlisted = 0 AND {not_evicted('mi')}",
        disk.library_ids,
    ).fetchall()
    rows: list[sqlite3.Row] = []
    split: dict[str, _Split] = {}
    elsewhere: list[tuple[sqlite3.Row, frozenset[str]]] = []
    for row in found:
        here: dict[str, int] = {}
        there: dict[str, str] = {}
        for path, size in _tracked(row):
            plain = os.path.normpath(path)
            folder = next((f for f, within in deepest if plain.startswith(within)), None)
            if folder in disk.folders:
                here[path] = size
            elif folder is not None:
                there[path] = folder
        if not (here or (not there and _on_disk(row, disk.folders))):
            if there and row["show_rating_key"]:
                elsewhere.append((row, frozenset(there.values())))
            continue
        rows.append(row)
        if there:
            home = row["file_path"]
            own = (home,) if isinstance(home, str) and _under(home, disk.folders) else ()
            split[row["id"]] = _Split((*own, *here), sum(here.values()), frozenset(there.values()))
    return rows, split, elsewhere


def _tracked(row: sqlite3.Row) -> list[tuple[str, int]]:
    """Each file the title tracks, with its size; none where they cannot be read."""
    try:
        tracked = json.loads(row["tracked_files"] or "[]")
    except (TypeError, ValueError):
        return []
    return [
        (t["path"], max(_int(t.get("size")) or 0, 0))
        for t in (tracked if isinstance(tracked, list) else ())
        if isinstance(t, dict) and isinstance(t.get("path"), str)
    ]


def _with_one_away(conn: sqlite3.Connection, titles: Mapping[str, frozenset[str]]) -> set[str]:
    """The ids of the *titles*, each with library folders it has files in, with a file on a disk
    that is away, or hangs."""
    if not titles:
        return set()
    from mediaman.domain.engine.library import presence

    away = {os.path.normpath(f) for f in presence.away(conn)} | hanging_folders()
    return {key for key, folders in titles.items() if folders & away}


def paths_on(conn: sqlite3.Connection, disk: LibraryDisk) -> list[str]:
    """Every path ``line_for`` looks at on *disk*, and beside it: not on a disk that is away."""
    rows, split, _ = _rows_on(conn, disk)
    away = _with_one_away(conn, {key: one.folders for key, one in split.items()})
    return [
        path
        for row in rows
        for path in (split[row["id"]].here if row["id"] in away else _files(row))
    ]


def _on_disk(row: sqlite3.Row, folders: Sequence[str]) -> bool:
    """Whether the title's folder lies in one of the disk's library folders.

    A library can span disks; a title stored in another of its folders frees nothing here.
    """
    path = row["file_path"]
    if not isinstance(path, str) or not path:
        return False
    return os.path.normpath(path) in map(os.path.normpath, filter(None, folders)) or _under(
        path, folders
    )


def _files(row: sqlite3.Row) -> tuple[str, ...]:
    return tuple(p for p in _paths(row) or () if isinstance(p, str))


@dataclass
class _Title:
    row: sqlite3.Row
    added: datetime | None
    watched: datetime | None
    readable: bool

    @property
    def touched(self) -> datetime | None:
        if not self.readable or self.added is None:
            return None
        return max(self.added, self.watched) if self.watched else self.added


def _title(row: sqlite3.Row, unread: set[tuple[object, object]]) -> _Title:
    added = parse_iso_utc(row["added_at"])
    readable = added is not None and (row["file_path"], row["season_number"]) not in unread
    watched: datetime | None = None
    for raw in (row["last_watched_at"], row["credited_at"]):
        if not raw:
            continue
        at = parse_iso_utc(raw)
        if at is None:
            readable = False
        elif watched is None or at > watched:
            watched = at
    return _Title(row, added, watched, readable)


def _ordered(titles: list[_Title], elsewhere: list[_Title]) -> list[tuple[_Title, datetime | None]]:
    """*titles* in line order, each with its place, None where that could not be read. A show's
    seasons *elsewhere* count for its place."""
    touched_elsewhere: dict[str, list[datetime | None]] = {}
    for o in elsewhere:
        touched_elsewhere.setdefault(o.row["show_rating_key"], []).append(o.touched)
    groups: dict[str, list[_Title]] = {}
    for t in titles:
        key = t.row["show_rating_key"] if t.row["show_rating_key"] else f"id:{t.row['id']}"
        groups.setdefault(key, []).append(t)
    placed = []
    for key, members in groups.items():
        touches = [m.touched for m in members] + touched_elsewhere.get(key, [])
        place = None if None in touches else max(t for t in touches if t is not None)
        members.sort(key=lambda m: -(m.row["season_number"] or 0))
        placed.append(
            (place, members[0].row["show_title"] or members[0].row["title"], key, members)
        )
    far = datetime.max.replace(tzinfo=UTC)
    placed.sort(key=lambda p: (p[0] or far, p[1] or "", p[2]))
    return [(m, place) for place, _, _, members in placed for m in members]


def line_for(
    conn: sqlite3.Connection,
    disk: LibraryDisk,
    *,
    playing: PlayingNow,
    queue: Sequence[QueueItem] | None = (),
    cfg: EvictionConfig | None = None,
    now: datetime | None = None,
    may: Mapping[str, bool] | None = None,
    could_reach: set[str] | None = None,
) -> list[Candidate]:
    """Every tracked title on *disk*, in the order they would be evicted, each with its status.

    *queue* is the download engine's queue; None when it could not be read, which holds every
    title as downloading, as does an engine that is not running yet while only titles that can
    come back are evicted. Titles known to play are held as playing; when Plex
    could not be read none more are, since the figures only estimate and the evictor itself
    stops when sessions cannot be read. *may* is whether mediaman may delete each of ``paths_on``,
    read now unless given, as is *could_reach*, ``a_keep_could_reach``.
    """
    cfg = cfg or read_eviction_config(conn)
    now = now or now_utc()
    rows, split, elsewhere = _rows_on(conn, disk)
    if not rows:
        return []
    unread = read_history_unread(conn)
    titles = [_title(r, unread) for r in rows]
    others = [_title(r, unread) for r, _ in elsewhere]
    away = _with_one_away(
        conn,
        {key: one.folders for key, one in split.items()}
        | {r["id"]: folders for r, folders in elsewhere},
    )
    elsewhere_away = away & split.keys()
    # By show, its seasons on other disks. One on a disk that is away holds nothing back.
    on_others: dict[str, list[tuple[int, str]]] = {}
    for r, _ in elsewhere:
        if r["id"] not in away:
            seasons = on_others.setdefault(r["show_rating_key"], [])
            seasons.append((r["season_number"] or 0, r["id"]))
    ids = [r["id"] for r in rows]
    now_text = now.isoformat()
    kept = fetch_protected_media_ids(conn, ids, now_text)
    kept_shows = fetch_kept_show_keys(
        conn, sorted({r["show_rating_key"] for r in rows if r["show_rating_key"]}), now_text
    )
    whole, parts = _engine_downloads(queue or ())
    on = engine_mode() == "on"
    tracked: set[str] | None = None
    keys: Mapping[str, set[TitleKey]] = {r["id"]: {k} for r in rows if (k := _key(r))}
    if on and (cfg.evict_only_recoverable or whole or parts):
        try:
            engine = current.engine()
            keys, found = _engine_keys(engine, rows)
            if cfg.evict_only_recoverable:
                tracked = found
        except EngineUnavailable:
            if cfg.evict_only_recoverable:
                queue = None
    replacing = _replacing(conn)
    if may is None:
        may = paths_deletable(
            (p for r in rows if r["id"] not in elsewhere_away for p in _files(r)), answering_roots()
        )
    within = _within_roots(rows, may)
    lost = _lost(conn, rows)
    roots = configured_delete_roots()
    # An untrusted disk's files are not read: its titles can go nowhere.
    linked = (
        linked_titles(
            disk.disk_key,
            {
                r["id"]: (_files(r), r["file_size_bytes"])
                for r in rows
                if r["id"] not in elsewhere_away
            },
        )
        if disk.trusted
        else {}
    )
    shared = fetch_ids_without_own_files(conn)
    checks = _copy_checks(conn, now)
    hand_picked = hand_picked_ids(conn) if cfg.evict_only_recoverable else set()
    # One its own keep or its show's holds is not asked about.
    kept_elsewhere = kept_under_another_key(
        conn,
        [r["id"] for r in rows if r["id"] not in kept and r["show_rating_key"] not in kept_shows],
        could_reach,
    )

    def not_back(media_id: str) -> str | None:
        """Why the title could not be downloaded again, so far as is known."""
        if media_id in hand_picked:
            return "hand_picked"
        if tracked is not None and media_id not in tracked:
            return "not_tracked"
        return checks.get(media_id)

    def status(t: _Title, place_readable: bool) -> tuple[str, str | None]:
        r = t.row
        show = r["show_rating_key"]
        if r["id"] in kept or show in kept_shows or r["id"] in kept_elsewhere:
            return "kept", None
        if r["id"] in playing.media_ids or (show and show in playing.show_keys):
            return "playing", None
        if queue is None:
            return "downloading", "queue_unreadable"
        if r["id"] in replacing or any(
            key in whole or (key, r["season_number"]) in parts for key in keys.get(r["id"], ())
        ):
            return "downloading", None
        if t.added is not None and now - t.added < ARRIVED_TODAY_FOR:
            return "arrived_today", None
        if r["id"] in elsewhere_away:
            return "unreadable", None
        if r["id"] in lost:
            return "unreadable", None
        if r["id"] not in within:
            of_title = _paths(r)
            if of_title is None or not all(isinstance(p, str) for p in of_title):
                return "unreadable", None
            if not all(_under(p, roots) for p in _files(r)):
                return "outside_folders", None
            # Inside by name: behind a link, on another disk or in a folder that cannot be used.
            return "unreadable", "cannot_delete"
        if disk.trusted and linked[r["id"]] is None:
            return "unreadable", None
        if not place_readable:
            # What else holds it says more than its dates.
            if linked.get(r["id"]):
                return "unreadable", "hardlinked"
            if r["id"] in shared:
                return "unreadable", "shared_file"
            why = not_back(r["id"]) if cfg.evict_only_recoverable else None
            # A check that failed says less than the dates do.
            return "unreadable", why if why and why != "error" else "dates_unread"
        if linked.get(r["id"]):
            return "not_reclaimable", "hardlinked"
        if r["id"] in shared:
            return "not_reclaimable", "shared_file"
        if not cfg.evict_only_recoverable:
            return "reclaimable", None
        if why := not_back(r["id"]):
            return "not_reclaimable", why
        return ("reclaimable", None) if r["id"] in checks else ("unchecked", None)

    line = []
    later: tuple[str, ...]
    # Seasons come last first, so once one must stay every earlier one stays with it.
    stays: set[str] = set()
    for t, place in _ordered(titles, others):
        r = t.row
        state, reason = status(t, place is not None)
        show = r["show_rating_key"]
        later, with_later = (), ""
        if show and state in EVICTABLE:
            number = r["season_number"] or 0
            if show not in stays:
                later = tuple(key for season, key in on_others.get(show, ()) if season > number)
            if later:
                with_later = state
            if later or show in stays:
                state, reason = "not_reclaimable", "later_season_stays"
        elif show and r["id"] not in elsewhere_away:
            stays.add(show)
        line.append(
            Candidate(
                media_item_id=r["id"],
                title=r["title"],
                show_title=r["show_title"],
                season_number=r["season_number"],
                show_rating_key=r["show_rating_key"],
                kind=normalise_media_type(r["media_type"]),
                size_bytes=split[r["id"]].size_here
                if r["id"] in split
                else max(r["file_size_bytes"] or 0, 0),
                untouched_at=t.touched,
                status=state,
                reason=reason,
                paths=split[r["id"]].here if r["id"] in split else _files(r),
                watched_at=t.watched,
                place=place,
                later=later,
                with_later=with_later,
                disk_key=disk.disk_key,
            )
        )
    return line


def _figures(
    conn: sqlite3.Connection,
    disk: LibraryDisk,
    line: list[Candidate],
    cfg: EvictionConfig,
    now: datetime,
    leaving: int = 0,
) -> DiskFigures:
    if not disk.trusted:
        held_by: str | None = "untrusted"
    elif cfg.mode != "off" and engine_mode() != "on":
        held_by = "downloads_off"
    elif library_still_in_arr():
        held_by = "not_moved_in"
    elif conn.execute(
        "SELECT 1 FROM eviction_notices WHERE disk_key = ? AND kind = 'stopped'", (disk.disk_key,)
    ).fetchone():
        held_by = "stopped"
    elif limit_stopped(conn, disk.disk_key, cfg, now):
        held_by = "limit"
    else:
        held_by = None
    by_kind = {}
    for kind in KINDS:
        titles = [c for c in line if c.kind == kind]
        size = sum(c.size_bytes for c in titles)
        freed = 0 if held_by else sum(c.size_bytes for c in titles if c.evictable)
        by_kind[kind] = KindFigures(size, freed)
    reclaimable = sum(k.reclaimable_bytes for k in by_kind.values())
    # Deleted already, so neither some title's nor to stay.
    used = max(disk.total_bytes - disk.free_bytes - leaving, 0)
    other = max(used - sum(k.size_bytes for k in by_kind.values()), 0)
    by_kind["other"] = KindFigures(other, 0)
    keep_free = cfg.keep_free_gb * GB
    would_be = cfg.mode != "on"
    available = disk.free_bytes if would_be else max(disk.free_bytes + reclaimable - keep_free, 0)
    return DiskFigures(
        disk=disk,
        line=tuple(line),
        total_bytes=disk.total_bytes,
        free_bytes=disk.free_bytes,
        keep_free_bytes=keep_free,
        reclaimable_bytes=reclaimable,
        available_bytes=available,
        stays_bytes=max(used - reclaimable, 0),
        other_bytes=other,
        would_be=would_be,
        held_by=held_by,
        by_kind=by_kind,
        leaving_bytes=min(leaving, max(disk.total_bytes - disk.free_bytes, 0)),
    )


_leaving_reads: DiskReads[tuple[str, dict[str, int]] | None] = DiskReads(16, keeps=False)


def leaving(
    conn: sqlite3.Connection, disks: Sequence[LibraryDisk], now: datetime
) -> dict[str, int]:
    """By disk, the bytes of the deleted files a slow disk has yet to give back."""
    # No folder is looked in unless a removal from one was noted lately, as each is before it goes.
    if not any(f"/{ASIDE}/" in one.path and one.is_recent(now) for one in removals(conn)):
        return {}

    def look(folder: str) -> tuple[str, dict[str, int]] | None:
        on = disk_of_path(folder, list(disks))
        # A disk that did not answer is not asked again, and has no figures to take anything from.
        if not on or not on.trusted:
            return None
        return on.disk_key, aside.waiting(folder) or {}

    files: dict[str, dict[str, int]] = {}
    for found in _leaving_reads.read_all(aside.folders(conn), look).values():
        if found:
            files.setdefault(found[0], {}).update(found[1])
    return {key: sum(sizes.values()) for key, sizes in files.items()}


def reclaimable_by_disk(
    conn: sqlite3.Connection,
    disks: Sequence[LibraryDisk],
    *,
    playing: PlayingNow,
    queue: Sequence[QueueItem] | None = (),
    cfg: EvictionConfig | None = None,
    now: datetime | None = None,
) -> list[DiskFigures]:
    """Each disk's figures and line, as line_for orders it, the lines of *disks* joined."""
    cfg = cfg or read_eviction_config(conn)
    now = now or now_utc()
    could_reach = a_keep_could_reach(conn)
    on_the_way = leaving(conn, disks, now)
    lines = [
        line_for(
            conn,
            disk,
            playing=playing,
            queue=queue,
            cfg=cfg,
            now=now,
            could_reach=could_reach,
        )
        for disk in disks
    ]
    on_trusted = {
        c.media_item_id: c
        for disk, line in zip(disks, lines, strict=True)
        if disk.trusted
        for c in line
    }
    return [
        _figures(
            conn,
            disk,
            joined(line, on_trusted.get),
            cfg,
            now,
            on_the_way.get(disk.disk_key, 0),
        )
        for disk, line in zip(disks, lines, strict=True)
    ]


def available(
    conn: sqlite3.Connection,
    *,
    playing: PlayingNow,
    queue: Sequence[QueueItem] | None = (),
    disks: Sequence[LibraryDisk] | None = None,
    cfg: EvictionConfig | None = None,
    now: datetime | None = None,
) -> Storage:
    """Available space across the library disks (read now unless given), with each disk's figures."""
    cfg = cfg or read_eviction_config(conn)
    figures = reclaimable_by_disk(
        conn,
        library_disks(conn) if disks is None else disks,
        playing=playing,
        queue=queue,
        cfg=cfg,
        now=now,
    )
    by_kind = {
        kind: KindFigures(
            sum(d.by_kind[kind].size_bytes for d in figures),
            sum(d.by_kind[kind].reclaimable_bytes for d in figures),
        )
        for kind in (*KINDS, "other")
    }
    return Storage(
        disks=tuple(figures),
        total_bytes=sum(d.total_bytes for d in figures),
        free_bytes=sum(d.free_bytes for d in figures),
        keep_free_bytes=sum(d.keep_free_bytes for d in figures),
        reclaimable_bytes=sum(d.reclaimable_bytes for d in figures),
        available_bytes=sum(d.available_bytes for d in figures),
        stays_bytes=sum(d.stays_bytes for d in figures),
        other_bytes=sum(d.other_bytes for d in figures),
        would_be=cfg.mode != "on",
        by_kind=by_kind,
        leaving_bytes=sum(d.leaving_bytes for d in figures),
    )
