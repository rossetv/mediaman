"""The download queue as the engine tells it, in the shape of the pages' download cards.

Each download is a card of its own, by the engine's ref. What is still searched for of a title
is one card, by the title, whose stuck seasons are those searched for. A title nothing of which
is out yet is coming up instead. What was imported in the last week is recent.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple, cast

from mediaman.domain.downloads.format import build_episode_summary, build_item
from mediaman.domain.downloads.format._parsing import format_relative_time, normalise_for_match
from mediaman.domain.downloads.format._types import (
    ABANDON_BUTTON_VISIBLE_AFTER_SECONDS,
    DownloadItem,
)
from mediaman.domain.engine.api import (
    CalendarEntry,
    Engine,
    EventKind,
    QueueItem,
    QueueStatus,
    Title,
    TitleKey,
    TitleState,
    TitleStatus,
)
from mediaman.shared.format import format_bytes, format_day_month, time_left

#: What every id of a card the engine gives begins with.
ID_PREFIX = "engine:"

#: How far ahead a title wanted and not out yet is looked for, to list it as coming up.
UPCOMING_DAYS = 365

#: How long an imported download is listed as recent.
RECENT = timedelta(days=7)

WAITING = "waiting"
MAKING_ROOM = "making_room"
_SPACE_LABELS = {WAITING: "Waiting for space", MAKING_ROOM: "Making room"}
# A notice of the day's limit holds a download as one without room does.
_SPACE_KIND = {"waiting": WAITING, "limit": WAITING, "making_room": MAKING_ROOM}
# A download on its way, or one the engine holds for want of room and tries again itself.
_ON_ITS_WAY = frozenset({"downloading", "queued", "almost_ready"})
_NO_ROOM = "no_room:"

#: What a download that needs a person says an admin can do about it.
TRY_ANOTHER = "Waits for you to try another copy"

_STATES = {
    QueueStatus.SEARCHING: "searching",
    QueueStatus.QUEUED: "queued",
    QueueStatus.PAUSED: "paused",
    QueueStatus.DOWNLOADING: "downloading",
    QueueStatus.IMPORTING: "almost_ready",
    QueueStatus.NEEDS_ATTENTION: "needs_attention",
}


def ref_of(item: Mapping[str, object]) -> str:
    """The engine's ref of a card's download; of a title still searched for, its search's."""
    return str(item.get("id") or "").removeprefix(ID_PREFIX)


def key_of(item: Mapping[str, object]) -> TitleKey | None:
    """The title a card the engine gave is of; None when it carries no TMDB id."""
    tmdb_id = item.get("tmdb_id")
    if not isinstance(tmdb_id, int) or isinstance(tmdb_id, bool) or tmdb_id <= 0:
        return None
    return TitleKey("movie" if item.get("media_type") == "movie" else "tv", tmdb_id)


def _search_id(key: TitleKey) -> str:
    # The engine's own ref of a film's search; a show's seasons' refs carry it and their number.
    return f"{ID_PREFIX}search-{key.kind}-{key.tmdb_id}"


def _media_type(key: TitleKey) -> str:
    return "movie" if key.kind == "movie" else "series"


def _epoch(at: datetime | None) -> float:
    return at.timestamp() if at else 0.0


def _with_id(item: DownloadItem, key: TitleKey) -> DownloadItem:
    # The TMDB id is read by tmdb_id_of; for_viewer takes it off.
    cast(dict[str, object], item)["tmdb_id"] = key.tmdb_id
    return item


def _download_card(q: QueueItem) -> DownloadItem:
    state = _STATES[q.status]
    progress = q.progress
    episodes: list[dict[str, object]] | None = None
    if q.key.kind == "tv":
        titles = list(q.episode_titles) + [""] * (len(q.episodes) - len(q.episode_titles))
        episodes = [
            {
                "label": f"S{e.season:02d}E{e.number:02d}",
                "title": title,
                "state": state,
                "progress": progress,
                "is_pack_episode": len(q.episodes) > 1,
                "season": e.season,
            }
            for e, title in zip(q.episodes, titles, strict=False)
        ]
    seconds = q.seconds_left
    minutes = None if seconds is None else seconds // 60
    eta = (
        "Post-processing…"
        if state == "almost_ready"
        else ""
        if minutes is None
        else time_left(minutes)
    )
    item = build_item(
        dl_id=ID_PREFIX + q.ref,
        title=q.title,
        media_type=_media_type(q.key),
        poster_url="",
        state=state,
        progress=progress,
        eta=eta,
        minutes_left=minutes,
        size_done=format_bytes(q.size_bytes - max(q.remaining_bytes, 0)),
        size_total=format_bytes(q.size_bytes),
        episodes=episodes,
        episode_summary=build_episode_summary(episodes) if episodes else "",
        has_pack=bool(episodes) and len(q.episodes) > 1,
        added_at=_epoch(q.added_at),
        kind=_media_type(q.key),
        attention=q.attention,
    )
    if state == "needs_attention":
        # What an admin does about it is try another copy.
        item["attention_hint"] = ""
        item["stopped"] = TRY_ANOTHER
    return _with_id(item, q.key)


def _search_hint(searches: int, last: float, since: float, now: float) -> str:
    """ "Searched 12× · last tried 3h ago", or "Added 5m ago · waiting for first search"."""
    if searches > 0 and last > 0:
        times = "once" if searches == 1 else f"{searches}×"
        return f"Searched {times} · last tried {format_relative_time(last, now)}"
    added = format_relative_time(since, now)
    return f"Added {added} · waiting for first search" if added else ""


def _searching_card(key: TitleKey, searches: Sequence[QueueItem], now: float) -> DownloadItem:
    since = min((_epoch(q.searching_since) for q in searches if q.searching_since), default=0.0)
    count = max(q.searches for q in searches)
    last = max(_epoch(q.last_searched_at) for q in searches)
    by_season: dict[int, int] = {}
    for q in searches:
        for e in q.episodes:
            by_season[e.season] = by_season.get(e.season, 0) + 1
    item = build_item(
        dl_id=_search_id(key),
        title=searches[0].title,
        media_type=_media_type(key),
        poster_url="",
        state="searching",
        progress=0,
        eta="",
        size_done="",
        size_total="",
        search_count=count,
        last_search_ts=last,
        searching_since=since,
        search_hint=_search_hint(count, last, since, now),
        abandon_visible=since > 0 and now - since >= ABANDON_BUTTON_VISIBLE_AFTER_SECONDS,
        stuck_seasons=[
            {"number": n, "missing_episodes": missing} for n, missing in sorted(by_season.items())
        ],
        kind=_media_type(key),
    )
    return _with_id(item, key)


def _not_out(key: TitleKey, state: TitleState | None) -> bool:
    """Whether nothing of the title is out yet: no file, and of a show no wanted episode aired."""
    if state is None or state.status is TitleStatus.IN_LIBRARY:
        return False
    if key.kind == "movie":
        return True
    return not any(s.with_file or (s.wanted and s.aired) for s in state.seasons)


def _coming(
    calendar: Iterable[CalendarEntry],
    states: Mapping[TitleKey, TitleState],
    downloading: set[TitleKey],
    today: date,
) -> dict[TitleKey, CalendarEntry]:
    """By title, the soonest entry of each title nothing of which is out yet, nor downloading.
    A film released today is out."""
    first: dict[TitleKey, CalendarEntry] = {}
    for entry in calendar:
        key = entry.key
        if key.kind == "movie" and entry.date <= today:
            continue
        if key not in first and key not in downloading and _not_out(key, states.get(key)):
            first[key] = entry
    return first


def _film_out(title: Title | None, today: date) -> bool:
    """Whether a film can be had by *today*: its release day has come, or, with none known, it
    is of a year gone by (its source knows no day for it)."""
    if title is None:
        return False
    if title.release_date is not None:
        return title.release_date <= today
    return title.year is not None and title.year < today.year


def not_out_yet(engine: Engine, queue: Iterable[QueueItem], today: date) -> set[TitleKey]:
    """The titles of *queue* not looked for in vain: those listed as coming up (wanted,
    nothing of them out yet, and none downloading), and the films searched for that are not
    out, whose release day is unknown or beyond what coming up lists."""
    queue = list(queue)
    calendar = engine.calendar(today, today + timedelta(days=UPCOMING_DAYS))
    downloading = {q.key for q in queue if q.status is not QueueStatus.SEARCHING}
    found = set(_coming(calendar, engine.states({c.key for c in calendar}), downloading, today))
    films = {
        q.key
        for q in queue
        if q.status is QueueStatus.SEARCHING and q.key.kind == "movie" and q.key not in found
    }
    return found | {
        key for key in films if not _film_out(engine.title_for("movie", tmdb_id=key.tmdb_id), today)
    }


def _upcoming_card(entry: CalendarEntry) -> DownloadItem:
    day = format_day_month(datetime(entry.date.year, entry.date.month, entry.date.day, tzinfo=UTC))
    word = "Releases" if entry.key.kind == "movie" else "Premieres"
    item = build_item(
        dl_id=_search_id(entry.key),
        title=entry.title,
        media_type=_media_type(entry.key),
        poster_url="",
        state="upcoming",
        progress=0,
        eta="",
        size_done="",
        size_total="",
        release_label=f"{word} {day}",
        kind=_media_type(entry.key),
    )
    return _with_id(item, entry.key)


def _readiness(key: TitleKey, state: TitleState | None) -> str:
    if key.kind == "movie" or (state and state.status is TitleStatus.IN_LIBRARY):
        return "ready"
    return "part" if state and state.status is TitleStatus.PARTIAL else "unknown"


def _recent(
    engine: Engine, now: datetime, active: Iterable[TitleKey]
) -> tuple[list[tuple[TitleKey, dict[str, object]]], set[TitleKey]]:
    """Each title imported in the last week and not in the queue now, newest first, at its
    last import; with the keys of them."""
    since, busy = now - RECENT, set(active)
    newest: dict[TitleKey, dict[str, object]] = {}
    for event in reversed(engine.events(kinds={EventKind.IMPORTED}, since=since)):
        if event.key in busy:
            continue
        newest.setdefault(
            event.key,
            {
                "id": ID_PREFIX + event.ref,
                "title": event.title,
                "media_type": _media_type(event.key),
                "poster_url": "",
                "completed_at": event.at.isoformat(),
                "tmdb_id": event.key.tmdb_id,
            },
        )
    return list(newest.items()), set(newest)


def engine_queue(
    engine: Engine, now: datetime
) -> tuple[list[DownloadItem], list[DownloadItem], list[dict[str, object]], int]:
    """The queue's items, those coming up, the recent downloads, and how fast all of it
    downloads in bytes a second, as the engine has them."""
    queue = engine.queue()
    searching: dict[TitleKey, list[QueueItem]] = {}
    downloads: list[QueueItem] = []
    for q in queue:
        if q.status is QueueStatus.SEARCHING:
            searching.setdefault(q.key, []).append(q)
        else:
            downloads.append(q)
    today = now.date()
    calendar = engine.calendar(today, today + timedelta(days=UPCOMING_DAYS))
    recent, recent_keys = _recent(engine, now, (q.key for q in queue))
    states = engine.states({q.key for q in queue} | {c.key for c in calendar} | recent_keys)

    coming = _coming(calendar, states, {q.key for q in downloads}, today)
    upcoming = {key: _upcoming_card(entry) for key, entry in coming.items()}

    stamp = now.timestamp()
    items = [_download_card(q) for q in downloads]
    items += [_searching_card(k, s, stamp) for k, s in searching.items() if k not in upcoming]
    recent_items = [{**item, "readiness": _readiness(k, states.get(k))} for k, item in recent]
    rate = sum(q.bytes_per_second for q in downloads)
    return items, list(upcoming.values()), recent_items, rate


class _Notice(NamedTuple):
    disk: str
    kind: str
    need: int | None
    title: str
    detail: str | None
    since: str | None
    reclaimable: int | None


def _listed(disk: str, raw: str | None, reclaimable: int | None) -> list[_Notice]:
    """The other downloads a disk's notice lists as waiting, each as a notice of its own."""
    try:
        held = json.loads(raw) if raw else []
    except ValueError:
        return []
    if not isinstance(held, list):
        return []
    return [
        _Notice(disk, h["kind"], h.get("need"), h["title"], None, None, reclaimable)
        for h in held
        if isinstance(h, dict) and h.get("kind") in _SPACE_KIND and isinstance(h.get("title"), str)
    ]


def _notices(conn: sqlite3.Connection) -> list[_Notice]:
    rows = conn.execute(
        "SELECT disk_key, kind, need_bytes, for_title, detail, updated_at, reclaimable_bytes, held"
        " FROM eviction_notices WHERE kind IN ('waiting', 'limit', 'making_room') ORDER BY disk_key"
    ).fetchall()
    notices: list[_Notice] = []
    for row in rows:
        if row[3]:
            notices.append(_Notice(*row[:7]))
        notices += _listed(row[0], row[7], row[6])
    return notices


def _space_hint(conn: sqlite3.Connection, notice: _Notice) -> str:
    """What an admin is told of the notice: how much room, and on which disk."""
    from mediaman.domain.eviction.disks import disk_name, library_disks

    disk = disk_name(notice.disk, library_disks(conn))
    need = format_bytes(notice.need).replace(".0 ", " ") if notice.need else ""
    if notice.kind == MAKING_ROOM:
        (gone,) = conn.execute(
            "SELECT COUNT(*) FROM audit_log"
            " WHERE action = 'evicted' AND detail = ? AND created_at >= ?",
            (notice.detail, notice.since or ""),
        ).fetchone()
        if gone:
            line = f"Evicted {gone} title{'s' if gone != 1 else ''} from {disk}"
            return f"{line}, {need} to go" if need else line
        line = f"Evicting older titles from {disk}"
        return f"{line}, {need}" if need else line
    needs = f"Needs {need or 'room'}"
    if notice.kind == "limit":
        return f"{needs} on {disk}. Today’s limit there is reached."
    if notice.reclaimable:
        there = format_bytes(notice.reclaimable).replace(".0 ", " ")
        return f"{needs} on {disk}; {there} there is reclaimable."
    return f"{needs} on {disk}. Nothing there is reclaimable."


def mark_space(conn: sqlite3.Connection, items: Iterable[DownloadItem]) -> None:
    """Tell each of *items* that waits for room on its disk, or has room made for it, so: it is
    shown as importing, with ``space`` saying which, never as a fault. That is one the evictor's
    notices name, or one held for want of room, which the engine imports once there is some.
    ``attention_hint`` says how much room on which disk, for an admin alone. A notice names its
    title, a show's by the show's name."""
    notices = _notices(conn)
    for item in items:
        held = item["state"] == "needs_attention" and item["attention"].startswith(_NO_ROOM)
        if not held and item["state"] not in _ON_ITS_WAY:
            continue
        name = normalise_for_match(item["title"])
        notice = next((n for n in notices if normalise_for_match(n.title) == name), None)
        if notice is None and not held:
            continue
        kind = _SPACE_KIND[notice.kind] if notice else WAITING
        item["state"] = "almost_ready"
        item["state_label"] = _SPACE_LABELS[kind]
        item["space"] = kind
        item["attention"] = ""
        item["attention_hint"] = _space_hint(conn, notice) if notice else ""
        item["stopped"] = ""
