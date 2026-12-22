"""The download engine's queue and state as the status poll's DownloadItem."""

from __future__ import annotations

import sqlite3

from mediaman.domain.downloads.format import build_item
from mediaman.domain.downloads.format._types import DownloadItem
from mediaman.domain.downloads.space import Space
from mediaman.domain.engine.api import (
    NO_ROOM,
    Engine,
    QueueItem,
    QueueStatus,
    TitleKey,
    TitleState,
    TitleStatus,
)
from mediaman.domain.library import catalog
from mediaman.shared.format import format_bytes, minutes_left, time_left

# What the poll calls each status, best first: what is still coming in says more than what is stuck.
_STATES = (
    (QueueStatus.DOWNLOADING, "downloading"),
    (QueueStatus.IMPORTING, "almost_ready"),
    (QueueStatus.QUEUED, "queued"),
    (QueueStatus.PAUSED, "paused"),
    (QueueStatus.NEEDS_ATTENTION, "needs_attention"),
)


def engine_status(
    conn: sqlite3.Connection, engine: Engine, key: TitleKey, season_number: int | None
) -> DownloadItem:
    """How the download of the title, or of its season *season_number*, stands, and whether it
    waits for room, as the Downloads list tells it. "ready" means the engine holds all of it;
    the caller checks the library has it too. "stopped" means nothing is bringing the rest."""
    items = [
        item
        for item in engine.queue()
        if item.key == key
        and item.status is not QueueStatus.SEARCHING
        and (season_number is None or any(e.season == season_number for e in item.episodes))
    ]
    title = engine.title_for(key.kind, tmdb_id=key.tmdb_id)
    name = title.name if title is not None else (items[0].title if items else "")
    media_type = "movie" if key.kind == "movie" else "series"
    dl_id = f"{'radarr' if key.kind == 'movie' else 'sonarr'}:{name}" if name else ""
    if items:
        status = _downloading(dl_id, name, media_type, items)
        Space(conn, engine).mark(status, key, [item.ref for item in items])
        return status
    found = engine.states([key]).get(key)
    if _is_there(found, season_number):
        state, progress = "ready", 100
    elif _is_stopped(found, season_number):
        state, progress = "stopped", 0
    else:
        state, progress = "searching", 0
    return build_item(
        dl_id=dl_id,
        title=name,
        media_type=media_type,
        poster_url="",
        state=state,
        progress=progress,
        eta="",
        size_done="",
        size_total="",
    )


def _is_there(found: TitleState | None, season_number: int | None) -> bool:
    if found is None:
        return False
    if season_number is None:
        return found.status is TitleStatus.IN_LIBRARY
    season = next((s for s in found.seasons if s.number == season_number), None)
    return season is not None and catalog.season_held(season)


def _is_stopped(found: TitleState | None, season_number: int | None) -> bool:
    if found is None:
        return False
    if season_number is None:
        return found.status is TitleStatus.NOT_WANTED
    season = next((s for s in found.seasons if s.number == season_number), None)
    # Nothing more is coming: not active, or only what was stopped is left.
    return season is not None and (not season.active or bool(season.stopped and not season.missing))


def _downloading(dl_id: str, name: str, media_type: str, items: list[QueueItem]) -> DownloadItem:
    statuses = {item.status for item in items}
    state = next(word for status, word in _STATES if status in statuses)
    size = sum(item.size_bytes for item in items)
    left = sum(min(max(item.remaining_bytes, 0), item.size_bytes) for item in items)
    seconds = [s for item in items if (s := item.seconds_left) is not None]
    minutes = minutes_left(max(seconds)) if seconds and state == "downloading" else None
    if state == "almost_ready":
        eta = "Post-processing…"
    else:
        eta = time_left(minutes) if minutes is not None else ""
    return build_item(
        dl_id=dl_id,
        title=name,
        media_type=media_type,
        poster_url="",
        state=state,
        progress=(size - left) * 100 // size if size > 0 else 0,
        eta=eta,
        minutes_left=minutes,
        size_done=format_bytes(size - left),
        size_total=format_bytes(size),
        release_label=items[0].release_name,
        # Held for want of room only where nothing else is wrong with any of them.
        attention=next(
            (i.attention for i in items if i.attention and i.attention != NO_ROOM),
            next((i.attention for i in items if i.attention), ""),
        ),
    )
