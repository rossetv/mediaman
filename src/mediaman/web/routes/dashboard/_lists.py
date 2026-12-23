"""The panel's lists: the line on each disk, the heaviest titles of a kind, and what was evicted."""

from __future__ import annotations

import sqlite3
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mediaman.domain.eviction.config import EvictionConfig
from mediaman.domain.eviction.disks import library_disks
from mediaman.domain.eviction.line import Candidate, DiskFigures, Storage
from mediaman.shared.deleted_media import (
    DeletedMedia,
    redownload_tokens,
    was_redownloaded_after,
)
from mediaman.shared.format import format_bytes, normalise_media_type
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_utc, parse_iso_utc
from mediaman.web.repository.dashboard import (
    EvictedRow,
    NoticeRow,
    TitleFacts,
    fetch_evicted,
    fetch_pruned_places,
    fetch_redownload_audit_rows,
    fetch_title_facts,
)
from mediaman.web.repository.library_query import title_ref
from mediaman.web.routes.dashboard._data import (
    disk_states,
    eviction_reason,
    kept_free,
    title_name,
    titles_of,
)

#: How far back the Evicted tab goes.
EVICTED_DAYS = 7
# The tab is a glance, not an archive: the day's busiest week stays under this.
_EVICTED_MAX = 300
_NOT_RECLAIMABLE_MAX = 100


def _poster(rating_key: str | None) -> str:
    # Drawn at most 44 CSS px wide, in the panel's lists.
    return f"/api/poster/{rating_key}?w=100" if rating_key else ""


def _ref(c: Candidate) -> str | None:
    if c.kind == "movie":
        return title_ref("movie", c.media_item_id)
    return title_ref("show", c.show_rating_key)


def _row(
    c: Candidate, facts: TitleFacts | None, *, after_season: int | None = None
) -> dict[str, Any]:
    """A title of a line, with what the panel says of it."""
    return {
        "media_item_id": c.media_item_id,
        "ref": _ref(c),
        "title": title_name(c.title, c.season_number, c.show_title),
        "show_title": c.show_title,
        "show_rating_key": c.show_rating_key,
        "season_number": c.season_number,
        "kind": c.kind,
        "size_bytes": c.size_bytes,
        "size": format_bytes(c.size_bytes),
        "poster_url": _poster(facts.plex_rating_key if facts else None),
        "added_at": facts.added_at if facts else None,
        "last_watched_at": facts.last_watched_at if facts else None,
        "untouched_at": c.untouched_at.isoformat() if c.untouched_at else None,
        "after_season": after_season,
        "status": c.status,
        "reason": c.reason,
        "copy_found_at": facts.copy_found_at if facts else None,
    }


def _copy_check(cfg: EvictionConfig, evictable: list[Candidate]) -> str:
    """Whether a copy of each title to go was looked for: all, some, none, or not_required."""
    if not cfg.evict_only_recoverable:
        return "not_required"
    checked = sum(c.status == "reclaimable" for c in evictable)
    return "all" if checked == len(evictable) else "none" if not checked else "some"


def _disk_line(
    d: DiskFigures, state: str, evictable: list[Candidate], shown: int, facts: dict[str, TitleFacts]
) -> dict[str, Any]:
    """One disk's line: the first *shown* titles in order, and how many more titles follow."""
    after: dict[str, int | None] = {}
    rows = []
    for c in evictable:
        key = c.show_rating_key
        rows.append((c, after.get(key) if key else None))
        if key:
            after[key] = c.season_number
    titles = {c.show_rating_key or c.media_item_id for c in evictable}
    on_show = {c.show_rating_key or c.media_item_id for c, _ in rows[:shown]}
    return {
        "key": d.disk.disk_key,
        "path": d.disk.name,
        "state": state,
        "free_bytes": d.free_bytes,
        "reclaimable_bytes": d.reclaimable_bytes,
        "evictable_bytes": sum(c.size_bytes for c in evictable),
        "titles": len(titles),
        "more": len(titles - on_show),
        "items": [
            {**_row(c, facts.get(c.media_item_id), after_season=a), "next": i == 0}
            for i, (c, a) in enumerate(rows[:shown])
        ],
    }


def reclaimable_lines(
    conn: sqlite3.Connection,
    st: Storage,
    cfg: EvictionConfig,
    notices: list[NoticeRow],
    shown: int,
) -> dict[str, Any]:
    """The Reclaimable tab: the line on each disk in the order it would be evicted, and the
    titles the check skipped."""
    states = disk_states(st, notices)
    # A disk that is making room comes first.
    disks = sorted(
        st.disks, key=lambda d: (states[d.disk.disk_key] != "making_room", d.disk.disk_key)
    )
    evictable = {d.disk.disk_key: [c for c in d.line if c.evictable] for d in disks}
    skipped = [c for d in disks for c in d.line if c.status == "not_reclaimable"]
    skipped = skipped[:_NOT_RECLAIMABLE_MAX]
    facts = fetch_title_facts(
        conn,
        [c.media_item_id for line in evictable.values() for c in line[:shown]]
        + [c.media_item_id for c in skipped],
    )
    lines = [
        _disk_line(d, states[d.disk.disk_key], evictable[d.disk.disk_key], shown, facts)
        for d in disks
    ]
    every = [c for line in evictable.values() for c in line]
    # What the meter counts: a held, untrusted or stopped disk, or one at its limit, counts none.
    by_key = {line["key"]: line for line in lines}
    counted = [(d, by_key[d.disk.disk_key]) for d in disks if d.reclaimable_bytes]
    reclaimable = sum(d.reclaimable_bytes for d, _ in counted)
    return {
        "mode": cfg.mode,
        "would_be": st.would_be,
        "copy_check": _copy_check(cfg, every),
        "summary": {
            "titles": sum(line["titles"] for _, line in counted),
            "bytes": reclaimable,
            "size": format_bytes(reclaimable),
        },
        "disks": lines,
        "not_reclaimable": [_row(c, facts.get(c.media_item_id)) for c in skipped],
        "not_reclaimable_total": sum(c.status == "not_reclaimable" for d in disks for c in d.line),
    }


def heaviest(
    conn: sqlite3.Connection,
    st: Storage,
    kind: str,
    limit: int,
    part: str | None = None,
    also: Collection[str] = (),
) -> dict[str, Any]:
    """The titles of *kind* that take most room, each tagged kept, reclaimable, arrived_today
    or not_reclaimable; a show is one title with all its seasons. *part* "room" keeps only the
    titles with some of them reclaimable, "stays" only those with some of them staying. A
    title holding an id of *also* is listed however little room it takes."""
    held = {d.disk.disk_key for d in st.disks if d.held_by}
    disk_of = {c.media_item_id: d.disk.disk_key for d in st.disks for c in d.line}

    def room(members: list[Candidate]) -> int:
        return sum(
            c.size_bytes for c in members if c.evictable and disk_of[c.media_item_id] not in held
        )

    of_kind = [t for t in titles_of(st) if t.kind == kind]
    if part == "room":
        of_kind = [t for t in of_kind if room(t.members) > 0]
    elif part == "stays":
        of_kind = [t for t in of_kind if room(t.members) < sum(c.size_bytes for c in t.members)]
    of_kind.sort(key=lambda t: (-sum(c.size_bytes for c in t.members), t.key))
    shown = of_kind[:limit] + [
        t for t in of_kind[limit:] if any(c.media_item_id in also for c in t.members)
    ]
    facts = fetch_title_facts(conn, [c.media_item_id for t in shown for c in t.members])
    items = []
    for t in shown:
        first = t.members[0]
        show = first.season_number is not None
        size = sum(c.size_bytes for c in t.members)
        mine = [facts[c.media_item_id] for c in t.members if c.media_item_id in facts]
        rating_key = first.show_rating_key if show else (mine[0].plex_rating_key if mine else None)
        items.append(
            {
                "media_item_id": first.media_item_id,
                "media_ids": [c.media_item_id for c in t.members],
                "show_rating_key": first.show_rating_key,
                "ref": _ref(first),
                "title": (first.show_title or first.title) if show else first.title,
                "kind": kind,
                "seasons": len(t.members) if show else None,
                "size_bytes": size,
                "size": format_bytes(size),
                "reclaimable_bytes": room(t.members),
                "tag": t.tag,
                # Reclaimable, but eviction is stopped on its disk, so it will not go.
                "held": t.tag == "reclaimable"
                and any(disk_of[c.media_item_id] in held for c in t.members if c.evictable),
                "why": _why(t.members) if t.tag == "not_reclaimable" else None,
                "poster_url": _poster(rating_key),
                "last_watched_at": _newest([f.last_watched_at for f in mine]),
                "added_at": _newest([f.added_at for f in mine]),
            }
        )
    return {"kind": kind, "titles": len(of_kind), "items": items}


def _why(members: list[Candidate]) -> str | None:
    """Why none of a title can go: the copy check's reason, else what holds it. Unread dates are
    said only where no season has another cause; a later season staying is none."""
    if any(c.reason == "dates_unread" for c in members):
        others = [c for c in members if c.reason not in ("dates_unread", "later_season_stays")]
        if not others:
            return "dates_unread"
        members = others
    for c in members:
        if c.reason:
            return c.reason
    return members[0].status


def _newest(stamps: list[str | None]) -> str | None:
    best, best_at = None, None
    for stamp in stamps:
        at = parse_iso_utc(stamp)
        if at is not None and (best_at is None or at > best_at):
            best, best_at = stamp, at
    return best


def _zone(conn: sqlite3.Connection) -> ZoneInfo:
    try:
        return ZoneInfo(get_string_setting(conn, "scan_timezone", default="UTC") or "UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo("UTC")


def _redownloaded_index(conn: sqlite3.Connection) -> dict[str, str]:
    """When each title, by its lower-cased title or its stored id, was last downloaded again."""
    latest: dict[str, str] = {}
    for row in fetch_redownload_audit_rows(conn):
        key = row.media_item_id.lower()
        if key and row.created_at > latest.get(key, ""):
            latest[key] = row.created_at
    return latest


def _redownload_payload(stored: DeletedMedia, title: str) -> dict[str, object] | None:
    """What Download again posts, or None when the stored row lacks the id."""
    if stored.media_type == "movie":
        return {"title": title, "tmdb_id": stored.tmdb_id} if stored.tmdb_id else None
    if stored.tvdb_id and stored.season_number is not None:
        return {"title": title, "tvdb_id": stored.tvdb_id, "season_number": stored.season_number}
    return None


def evicted_list(
    conn: sqlite3.Connection,
    secret_key: str,
    cfg: EvictionConfig,
    username: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The Evicted tab: the last 7 days, in groups by day and by what the room was for.

    A title downloaded again since leaves the list. A title an admin deleted is not in it.
    """
    from mediaman.web.routes.dashboard._poster_fanout import _fill_tmdb_posters

    now = now or now_utc()
    since = (now - timedelta(days=EVICTED_DAYS)).isoformat()
    rows = fetch_evicted(conn, since)
    back = _redownloaded_index(conn)
    places = fetch_pruned_places(conn, [r.media_item_id for r in rows], username)

    items: list[tuple[EvictedRow, dict[str, Any]]] = []
    needing_poster: list[tuple[int, str]] = []
    for r in rows:
        title = title_name(r.title, r.season_number)
        stored = DeletedMedia(
            r.audit_id, r.media_type, r.tmdb_id, r.tvdb_id, r.season_number, r.title
        )
        if was_redownloaded_after(
            r.created_at, [r.title.lower(), *redownload_tokens(stored)], back
        ):
            continue
        place = places.get(r.media_item_id)
        item = {
            "id": r.audit_id,
            "media_item_id": r.media_item_id,
            "title": title,
            "kind": normalise_media_type(r.media_type),
            "season_number": r.season_number,
            "size_bytes": r.space_bytes,
            "size": format_bytes(r.space_bytes),
            "at": r.created_at,
            "poster_url": _poster(r.plex_rating_key),
            "last_watched_at": place.last_watched_at if place else None,
            "minutes_in": place.minutes_in if place else None,
            "redownload": _redownload_payload(stored, r.title),
        }
        if not item["poster_url"]:
            needing_poster.append((len(items), r.title))
        items.append((r, item))
        if len(items) >= _EVICTED_MAX:
            break
    if needing_poster:
        _fill_tmdb_posters(conn, [i for _, i in items], needing_poster, secret_key)

    zone = _zone(conn)
    kept = kept_free(conn, [r.audit_id for r, _ in items])
    disks = (
        library_disks(conn)
        if any((r.detail or "").startswith("keep_free:") for r, _ in items)
        else []
    )
    groups: dict[tuple[str, str | None], dict[str, Any]] = {}
    for r, item in items:
        at = parse_iso_utc(r.created_at)
        day = at.astimezone(zone).date().isoformat() if at else ""
        key = (day, r.detail)
        group = groups.get(key)
        if group is None:
            group = groups[key] = {
                "day": day,
                "at": r.created_at,
                **eviction_reason(r.detail, disks),
                "size_bytes": 0,
                "keep_free_bytes": None,
                "items": [],
            }
        if group["keep_free_bytes"] is None:
            group["keep_free_bytes"] = kept.get(r.audit_id)
        group["items"].append(item)
        group["size_bytes"] += r.space_bytes
    for group in groups.values():
        group["size"] = format_bytes(group["size_bytes"])
        group["count"] = len(group["items"])
    total = sum(r.space_bytes for r, _ in items)
    return {
        "mode": cfg.mode,
        "days": EVICTED_DAYS,
        "keep_free_gb": cfg.keep_free_gb,
        "titles": len(items),
        "size_bytes": total,
        "size": format_bytes(total),
        "groups": list(groups.values()),
    }
