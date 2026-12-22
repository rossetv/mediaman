"""Each disk's line of titles, in the order they would be evicted, and what that frees.

A title's place is when it was last touched: its latest watch by anyone, or its arrival when
that is later. A show takes one place, by its latest-touched season, and its seasons leave
last season first, so what stays is always the start of a show. Every title stays in the line with a status; only a reclaimable or an
unchecked one may be evicted.

With the download engine on, what downloads, and whether a title could come back at all, is
read from the engine: a title it does not track is not reclaimable while only titles that can
come back are evicted.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition.swap import UNDER_WAY
from mediaman.domain.engine.api import Engine, EngineUnavailable, QueueItem, QueueStatus, TitleKey
from mediaman.domain.eviction.config import EvictionConfig, read_eviction_config
from mediaman.domain.eviction.copies import hand_picked_ids, is_fresh, lacks_arr_ids
from mediaman.domain.eviction.disks import LibraryDisk, library_disks, linked_titles
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.library.scanner.arr_dates import read_held
from mediaman.domain.library.scanner.repository._protection import (
    fetch_kept_show_keys,
    fetch_protected_media_ids,
)
from mediaman.domain.library.scanner.repository.media_items import read_history_unread
from mediaman.domain.library.scanner.repository.rekeyed import is_kept_under_another_key
from mediaman.domain.library.scanner.repository.scheduled_actions import fetch_arr_removals
from mediaman.domain.library.scanner.repository.settings import read_delete_allowed_roots_setting
from mediaman.platform.storage.deletion import paths_deletable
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
_QUEUE_FINISHED = frozenset({"imported", "failed", "failedpending", "ignored"})


@dataclass(frozen=True)
class Candidate:
    """A title in a disk's line.

    ``status`` is reclaimable, unchecked (no copy check younger than a week while only
    titles that can come back are evicted), kept, playing, downloading, arrived_today,
    unreadable, outside_folders or not_reclaimable. ``reason`` is the copy check's reason
    (none_found, hand_picked, not_in_arr, not_tracked, error) for not_reclaimable, hardlinked
    for a title whose files have other links (removing it frees no space), or later_season_stays for a
    season whose show has a later season that cannot go; queue_unreadable when what
    downloads could not be read; else None.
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

    @property
    def evictable(self) -> bool:
        return self.status in EVICTABLE


@dataclass(frozen=True)
class KindFigures:
    size_bytes: int
    reclaimable_bytes: int


@dataclass(frozen=True)
class DiskFigures:
    """One disk's storage.

    ``reclaimable_bytes`` is what evicting the line's evictable titles would free, and none while ``held_by`` says why it cannot be made: "untrusted", "stopped" (free space did
    not rise after an eviction), or "limit" (today's limit has stopped eviction). With ``would_be`` (eviction off) it is only what would
    be reclaimable, and ``available_bytes`` is the whole free space; otherwise what free space
    plus reclaimable leaves above the keep-free amount. ``by_kind`` has movie, tv, anime and
    other, the space on the disk no tracked title holds, which is never reclaimable.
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
    row = conn.execute(
        "SELECT evicted_bytes, allowed_bytes FROM eviction_days WHERE disk_key = ? AND day = ?",
        (disk_key, eviction_day(now, scan_zone(conn))),
    ).fetchone()
    return row is not None and row[0] >= cfg.daily_limit_gb * GB + row[1]


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _downloads(
    queue: Sequence[Mapping[str, Any]],
) -> tuple[set[int], set[int], set[tuple[int, int]]]:
    """Radarr movie ids, Sonarr series ids with no season given, and Sonarr (series, season)."""
    movies: set[int] = set()
    series: set[int] = set()
    seasons: set[tuple[int, int]] = set()
    for row in queue:
        state = str(row.get("trackedDownloadState") or "").lower()
        if state in _QUEUE_FINISHED:
            continue
        movie, show = _int(row.get("movieId")), _int(row.get("seriesId"))
        episode = row.get("episode")
        season = _int(episode.get("seasonNumber")) if isinstance(episode, Mapping) else None
        if season is None:
            season = _int(row.get("seasonNumber"))
        if movie is not None:
            movies.add(movie)
        elif show is not None:
            if season is None:
                series.add(show)
            else:
                seasons.add((show, season))
    return movies, series, seasons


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


def _engine_keys(engine: Engine, rows: Sequence[sqlite3.Row]) -> dict[str, TitleKey | None]:
    """The engine's key of each of *rows*: from its TMDB id, else the title the engine finds
    by its other id or its folder; None when the engine holds no title for it."""
    keys = {r["id"]: _key(r) for r in rows}
    for r in rows:
        if keys[r["id"]] is None:
            found = engine.title_for(_kind(r), tvdb_id=_int(r["tvdb_id"]), path=r["file_path"])
            keys[r["id"]] = None if found is None else found.key
    return keys


def _engine_tracked(
    engine: Engine, rows: Sequence[sqlite3.Row], keys: Mapping[str, TitleKey | None]
) -> set[str]:
    """The ids of *rows* whose title the engine tracks."""
    with_tmdb = {r["id"] for r in rows if _key(r) is not None}
    states = engine.states({key for i in with_tmdb if (key := keys[i]) is not None})
    return {
        r["id"]
        for r in rows
        if (key := keys[r["id"]]) is not None and (r["id"] not in with_tmdb or key in states)
    }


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


def _within_roots(rows: Sequence[sqlite3.Row], roots: list[str]) -> set[str]:
    """The ids of *rows* whose every path lies where mediaman may delete."""
    paths = {r["id"]: _paths(r) for r in rows}
    may = paths_deletable(
        (p for of_title in paths.values() for p in of_title or () if isinstance(p, str)), roots
    )
    return {
        i
        for i, of_title in paths.items()
        if of_title is not None and all(isinstance(p, str) and may[p] for p in of_title)
    }


def _on_disk(row: sqlite3.Row, folders: Sequence[str]) -> bool:
    """Whether the title's folder lies in one of the disk's library folders.

    A library can span disks; a title stored in another of its folders frees nothing here.
    """
    path = row["file_path"]
    if not isinstance(path, str) or not path:
        return False
    path = os.path.normpath(path)
    return any(
        path == os.path.normpath(f) or path.startswith(os.path.join(os.path.normpath(f), ""))
        for f in folders
        if f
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


def _title(row: sqlite3.Row, held: set[str], unread: set[tuple[object, object]]) -> _Title:
    added = parse_iso_utc(row["added_at"])
    readable = (
        added is not None
        and row["id"] not in held
        and (row["file_path"], row["season_number"]) not in unread
    )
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


def _ordered(titles: list[_Title]) -> list[tuple[_Title, bool]]:
    """*titles* in line order, each with whether its place could be read."""
    groups: dict[str, list[_Title]] = {}
    for t in titles:
        key = t.row["show_rating_key"] if t.row["show_rating_key"] else f"id:{t.row['id']}"
        groups.setdefault(key, []).append(t)
    placed = []
    for key, members in groups.items():
        touches = [m.touched for m in members]
        place = None if None in touches else max(t for t in touches if t is not None)
        members.sort(key=lambda m: -(m.row["season_number"] or 0))
        placed.append(
            (place, members[0].row["show_title"] or members[0].row["title"], key, members)
        )
    far = datetime.max.replace(tzinfo=UTC)
    placed.sort(key=lambda p: (p[0] or far, p[1] or "", p[2]))
    return [(m, place is not None) for place, _, _, members in placed for m in members]


def line_for(
    conn: sqlite3.Connection,
    disk: LibraryDisk,
    *,
    playing: PlayingNow,
    queue: Sequence[Mapping[str, Any]] | Sequence[QueueItem] | None = (),
    cfg: EvictionConfig | None = None,
    now: datetime | None = None,
) -> list[Candidate]:
    """Every tracked title on *disk*, in the order they would be evicted, each with its status.

    *queue* is Radarr's and Sonarr's queue rows, or with the download engine on its queue;
    None when it could not be read, which holds every title as downloading, as does an engine
    that is not running yet while only titles that can come back are evicted. Titles known to play are held as playing; when Plex
    could not be read none more are, since the figures only estimate and the evictor itself
    stops when sessions cannot be read.
    """
    cfg = cfg or read_eviction_config(conn)
    now = now or now_utc()
    if not disk.library_ids:
        return []
    marks = ",".join("?" * len(disk.library_ids))
    # rationale: only "?" placeholders are interpolated; every value is bound
    rows = conn.execute(
        "SELECT mi.*, (SELECT MAX(wp.credited_at) FROM watch_progress wp"  # nosec B608
        "  WHERE wp.media_item_id = mi.id) AS credited_at"
        f" FROM media_items mi WHERE CAST(mi.plex_library_id AS TEXT) IN ({marks})"
        f" AND mi.unlisted = 0 AND {not_evicted('mi')}",
        disk.library_ids,
    ).fetchall()
    # A delete Radarr/Sonarr accepted waits to be booked when its files go; deleting again would
    # book the title twice.
    taken = {d.media_item_id for d in fetch_arr_removals(conn)}
    rows = [r for r in rows if r["id"] not in taken and _on_disk(r, disk.folders)]
    if not rows:
        return []
    held: set[str] = set().union(*read_held(conn).values())
    unread = read_history_unread(conn)
    titles = [_title(r, held, unread) for r in rows]
    ids = [r["id"] for r in rows]
    now_text = now.isoformat()
    kept = fetch_protected_media_ids(conn, ids, now_text)
    kept_shows = fetch_kept_show_keys(
        conn, sorted({r["show_rating_key"] for r in rows if r["show_rating_key"]}), now_text
    )
    engine_items = [q for q in queue or () if isinstance(q, QueueItem)]
    movies, series, seasons = _downloads([q for q in queue or () if not isinstance(q, QueueItem)])
    whole, parts = _engine_downloads(engine_items)
    on = arr_or_engine.engine_on()
    tracked: set[str] | None = None
    keys: Mapping[str, TitleKey | None] = {r["id"]: _key(r) for r in rows}
    if on and (cfg.evict_only_recoverable or whole or parts):
        try:
            engine = arr_or_engine.engine_or_none()
            if engine is not None:
                keys = _engine_keys(engine, rows)
                if cfg.evict_only_recoverable:
                    tracked = _engine_tracked(engine, rows, keys)
        except EngineUnavailable:
            if cfg.evict_only_recoverable:
                queue = None
    replacing = _replacing(conn)
    within = _within_roots(rows, read_delete_allowed_roots_setting(conn, quiet=True))
    # An untrusted disk's files are not read: its titles can go nowhere.
    linked = (
        linked_titles(
            disk.disk_key,
            {r["id"]: (_files(r), (r["last_scanned_at"], r["file_size_bytes"])) for r in rows},
        )
        if disk.trusted
        else {}
    )
    checks = _copy_checks(conn, now)
    hand_picked = hand_picked_ids(conn) if cfg.evict_only_recoverable else set()

    def status(t: _Title, place_readable: bool) -> tuple[str, str | None]:
        r = t.row
        show = r["show_rating_key"]
        if r["id"] in kept or show in kept_shows or is_kept_under_another_key(conn, r["id"]):
            return "kept", None
        if r["id"] in playing.media_ids or (show and show in playing.show_keys):
            return "playing", None
        if queue is None:
            return "downloading", "queue_unreadable"
        key = keys.get(r["id"])
        if (
            r["id"] in replacing
            or (key is not None and (key in whole or (key, r["season_number"]) in parts))
            or (r["media_type"] == "movie" and r["radarr_id"] in movies)
            or (
                r["media_type"] != "movie"
                and (r["sonarr_id"] in series or (r["sonarr_id"], r["season_number"]) in seasons)
            )
        ):
            return "downloading", None
        if t.added is not None and now - t.added < ARRIVED_TODAY_FOR:
            return "arrived_today", None
        if not place_readable:
            return "unreadable", None
        if r["id"] not in within:
            return "outside_folders", None
        if disk.trusted and linked[r["id"]] is None:
            return "unreadable", None
        if linked.get(r["id"]):
            return "not_reclaimable", "hardlinked"
        if not cfg.evict_only_recoverable:
            return "reclaimable", None
        if r["id"] in hand_picked:
            return "not_reclaimable", "hand_picked"
        if on:
            if tracked is not None and r["id"] not in tracked:
                return "not_reclaimable", "not_tracked"
        elif lacks_arr_ids(
            r["media_type"] == "movie", r["radarr_id"], r["sonarr_id"], r["season_number"]
        ):
            return "not_reclaimable", "not_in_arr"
        if r["id"] not in checks:
            return "unchecked", None
        reason = checks[r["id"]]
        return ("reclaimable", None) if reason is None else ("not_reclaimable", reason)

    line = []
    # Seasons come last first, so once one must stay every earlier one stays with it.
    stays: set[str] = set()
    for t, place_readable in _ordered(titles):
        r = t.row
        state, reason = status(t, place_readable)
        show = r["show_rating_key"]
        if show and state in EVICTABLE and show in stays:
            state, reason = "not_reclaimable", "later_season_stays"
        elif show and state not in EVICTABLE:
            stays.add(show)
        line.append(
            Candidate(
                media_item_id=r["id"],
                title=r["title"],
                show_title=r["show_title"],
                season_number=r["season_number"],
                show_rating_key=r["show_rating_key"],
                kind=normalise_media_type(r["media_type"]),
                size_bytes=max(r["file_size_bytes"] or 0, 0),
                untouched_at=t.touched,
                status=state,
                reason=reason,
                paths=_files(r),
            )
        )
    return line


def _figures(
    conn: sqlite3.Connection,
    disk: LibraryDisk,
    line: list[Candidate],
    cfg: EvictionConfig,
    now: datetime,
) -> DiskFigures:
    if not disk.trusted:
        held_by: str | None = "untrusted"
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
    used = max(disk.total_bytes - disk.free_bytes, 0)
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
    )


def reclaimable_by_disk(
    conn: sqlite3.Connection,
    disks: Sequence[LibraryDisk],
    *,
    playing: PlayingNow,
    queue: Sequence[Mapping[str, Any]] | Sequence[QueueItem] | None = (),
    cfg: EvictionConfig | None = None,
    now: datetime | None = None,
) -> list[DiskFigures]:
    """Each disk's figures and line, as line_for orders it."""
    cfg = cfg or read_eviction_config(conn)
    now = now or now_utc()
    return [
        _figures(
            conn,
            disk,
            line_for(conn, disk, playing=playing, queue=queue, cfg=cfg, now=now),
            cfg,
            now,
        )
        for disk in disks
    ]


def available(
    conn: sqlite3.Connection,
    *,
    playing: PlayingNow,
    queue: Sequence[Mapping[str, Any]] | Sequence[QueueItem] | None = (),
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
    )
