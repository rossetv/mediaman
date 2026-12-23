"""The download queue as the engine tells it, in the shape of the pages' download cards.

Each download is a card of its own, by the engine's ref. What is still searched for of a title
is one card, by the title, whose stuck seasons are those searched for. A title nothing of which
is out yet is coming up instead. What was imported in the last week is recent.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import cast

from mediaman.domain.downloads.format import build_episode_summary, build_item
from mediaman.domain.downloads.format._parsing import format_relative_time
from mediaman.domain.downloads.format._types import (
    ABANDON_BUTTON_VISIBLE_AFTER_SECONDS,
    DownloadItem,
)
from mediaman.domain.engine.api import (
    ANOTHERS,
    MAYBE_ANOTHER,
    NO_ROOM,
    UNNAMED_PACKS,
    CalendarEntry,
    Engine,
    EngineError,
    EventKind,
    QueueItem,
    QueueStatus,
    Title,
    TitleKey,
    TitleState,
    TitleStatus,
)
from mediaman.domain.library.catalog import whole_status
from mediaman.shared.format import format_bytes, format_day_month, time_left

#: What every id of a card the engine gives begins with.
ID_PREFIX = "engine:"

#: How far ahead a title wanted and not out yet is looked for, to list it as coming up.
UPCOMING_DAYS = 365

#: How long an imported download is listed as recent.
RECENT = timedelta(days=7)

#: What a download that needs a person says an admin can do about it.
TRY_ANOTHER = "Waits for you to try another copy"
#: The same of one kept only for its video.
_REMOVING_DELETES = "Removing it deletes the video"

#: What is said of a title still looked for whose copy found the disk has no room for.
_NO_ROOM_YET = "No room on the disk for the copy found"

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


def _with_id(item: DownloadItem, key: TitleKey, *queued: QueueItem) -> DownloadItem:
    # The TMDB id is read by tmdb_id_of; "q", what the card is made of, by the list of titles.
    cast(dict[str, object], item)["tmdb_id"] = key.tmdb_id
    cast(dict[str, object], item)["q"] = queued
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
        item["stopped"] = TRY_ANOTHER
    return _with_id(item, q.key, q)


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
    hint = _search_hint(count, last, since, now)
    if any(q.attention == NO_ROOM for q in searches):
        hint = f"{_NO_ROOM_YET} · {hint}"
    elif any(q.attention == ANOTHERS for q in searches):
        hint = f"{ANOTHERS} · {hint}"
    elif any(q.attention == MAYBE_ANOTHER for q in searches):
        hint = f"{MAYBE_ANOTHER} · {hint}"
    elif any(q.attention == UNNAMED_PACKS for q in searches):
        hint = f"{UNNAMED_PACKS} · {hint}"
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
        search_hint=hint,
        abandon_visible=since > 0 and now - since >= ABANDON_BUTTON_VISIBLE_AFTER_SECONDS,
        stuck_seasons=[
            {"number": n, "missing_episodes": missing} for n, missing in sorted(by_season.items())
        ],
        kind=_media_type(key),
    )
    item["looking"] = any(q.looking for q in searches)
    if kept := next((q.kept for q in searches if q.kept), None):
        why = kept.why or "it may be another title’s"
        text = f"mediaman isn’t sure that {kept.file} is this title: {why}"
        if kept.found:
            item["offers"] = text
        else:
            item["asks"] = text
    return _with_id(item, key, *searches)


def _not_out(key: TitleKey, state: TitleState | None) -> bool:
    """Whether nothing of the title is out yet: no file, and of a show no wanted episode aired."""
    if state is None or state.status is TitleStatus.IN_LIBRARY:
        return False
    if key.kind == "movie":
        return True
    return not any(s.with_file or s.missing for s in state.seasons)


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
    cast(dict[str, object], item)["entry"] = entry
    return _with_id(item, entry.key)


def _readiness(key: TitleKey, state: TitleState | None) -> str:
    status = whole_status(state) if state else None
    if key.kind == "movie" or status is TitleStatus.IN_LIBRARY:
        return "ready"
    return "part" if status is TitleStatus.PARTIAL else "unknown"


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


def kept_cards(engine: Engine) -> list[dict[str, object]]:
    """A card for each failed download kept for a video nobody could place."""
    cards = [_download_card(q) for q in engine.kept_downloads()]
    return [{**card, "kept": True, "stopped": _REMOVING_DELETES} for card in cards]


def label_films(conn: sqlite3.Connection, engine: Engine, items: Sequence[DownloadItem]) -> None:
    """Name a film by its year too where another film, listed here or in the library, has
    its title."""
    films = [(item, key) for item in items if (key := key_of(item)) and key.kind == "movie"]
    if not films:
        return
    held: defaultdict[str, set[int]] = defaultdict(set)
    for item, key in films:
        held[item["title"].casefold()].add(key.tmdb_id)
    # rationale: only "?" placeholders are interpolated; every value is bound
    rows = conn.execute(
        "SELECT title, COALESCE(tmdb_id, last_tmdb_id) FROM media_items"  # nosec B608
        " WHERE media_type = 'movie' AND title COLLATE NOCASE IN"
        f" ({','.join('?' * len(films))})",
        [item["title"] for item, _ in films],
    )
    for title, tmdb_id in rows:
        if tmdb_id:
            held[title.casefold()].add(tmdb_id)
    for item, key in films:
        if len(held[item["title"].casefold()]) < 2:
            continue
        try:
            title = engine.title_for("movie", tmdb_id=key.tmdb_id)
        except EngineError:
            return
        if title is not None and title.year:
            item["label"] = f"{item['title']} ({title.year})"
