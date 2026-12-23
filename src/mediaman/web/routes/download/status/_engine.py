"""The list of downloads and the engine's state as the status poll's DownloadItem."""

from __future__ import annotations

import sqlite3
from typing import cast

from mediaman.domain.downloads import titles
from mediaman.domain.downloads.format import build_item
from mediaman.domain.downloads.format._types import DownloadItem
from mediaman.domain.downloads.space import MAKING_ROOM, NO_ROOM_WORDS, WAITING, label
from mediaman.domain.engine.api import (
    NO_ROOM,
    Engine,
    EngineError,
    TitleKey,
    TitleState,
    TitleStatus,
)
from mediaman.domain.library import catalog
from mediaman.shared.format import format_bytes, time_left

# Words for the states the list adds to those the poll's page knows.
_LABELS = {
    "stuck": "Still looking",
    "given_up": "Still looking",
    "coming": "Coming",
}


def engine_status(
    conn: sqlite3.Connection,
    engine: Engine,
    key: TitleKey,
    season_number: int | None,
    *,
    secret_key: str = "",
) -> DownloadItem:
    """How the title, or its season *season_number*, stands, as the list of downloads tells it.
    Of what the list says is there, and of what it does not list, "ready" goes by
    ``catalog.ready_note``, whose words come with it where episodes were stopped; the caller
    checks the library has it too. "stopped" means nothing is bringing the rest. Raises
    ``EngineError`` while the list cannot be built, as how the title stands is not known then."""
    found = titles.built(conn, secret_key)
    if found.outage in ("off", "starting", "engine"):
        raise EngineError("the list of downloads could not be built")
    row_key = f"{key.kind}-{key.tmdb_id}"
    listed = (
        titles.one(conn, found, row_key, None, admin=True)
        if season_number is None
        else titles.season(conn, secret_key, found, row_key, season_number)
    )
    title = engine.title_for(key.kind, tmdb_id=key.tmdb_id)
    name = title.name if title is not None else (listed["title"] if listed else "")
    media_type = "movie" if key.kind == "movie" else "series"
    dl_id = f"{'radarr' if key.kind == 'movie' else 'sonarr'}:{name}" if name else ""
    misfiled = listed is not None and listed.get("told") == titles.MISFILED
    if listed and listed["state"] != "ready" and (misfiled or not listed.get("arriving")):
        if misfiled:
            listed["why"] = ""  # what is to be done in Plex is an admin's
        item = _listed(dl_id, name, media_type, listed)
        if _held_for_room(conn, secret_key, row_key, season_number):
            item["held_for_room"] = True
        return item
    state_of = engine.states([key]).get(key)
    note = None if state_of is None else catalog.ready_note(state_of, season_number)
    if note is not None:
        state, progress = "ready", 100
    elif _is_stopped(state_of, season_number):
        state, progress = "stopped", 0
    else:
        state, progress = "searching", 0
    item = build_item(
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
    if note:
        item["ready_note"] = note
    return _with_list_fields(item, media_type, listed)


def _held_for_room(
    conn: sqlite3.Connection, secret_key: str, row_key: str, season_number: int | None
) -> bool:
    """Whether a download of it is held for want of room."""
    row = titles.find(conn, secret_key, row_key)
    return row is not None and any(
        d.attention == NO_ROOM
        and (season_number is None or any(e.season == season_number for e in d.episodes))
        for d in row.downloads
    )


def _listed(dl_id: str, name: str, media_type: str, listed: titles.Item) -> DownloadItem:
    state: str = listed["state"]
    size = listed.get("size")
    minutes = listed.get("left", listed["minutes"])
    if state == "almost_ready":
        eta = "Post-processing…"
    else:
        eta = "" if minutes is None else time_left(minutes)
    space = ""
    # The page tells a download that waits for room as one being put in its place, with the
    # wait in ``space``. Who holds the link can have no title removed for it.
    if state == "waiting_for_space":
        state, space = "almost_ready", MAKING_ROOM if listed.get("making") else WAITING
    item = build_item(
        dl_id=dl_id,
        title=name,
        media_type=media_type,
        poster_url="",
        state=state,
        progress=listed["percent"] or 0,
        eta=eta,
        minutes_left=minutes,
        size_done=format_bytes(size["done"] or 0) if size else "",
        size_total=format_bytes(size["total"]) if size else "",
        attention=listed.get("why", "") or (NO_ROOM_WORDS if listed.get("stuck") == "room" else ""),
    )
    if state in _LABELS:
        item["state_label"] = _LABELS[state]
    if state in ("searching", "stuck", "given_up") and listed.get("wait") == "finding":
        item["state_label"] = "Finding it…"
    if space:
        item["space"] = space
        item["state_label"] = label(space == MAKING_ROOM)
    return _with_list_fields(item, media_type, listed)


def _with_list_fields(
    item: DownloadItem, media_type: str, listed: titles.Item | None
) -> DownloadItem:
    """*item* with what the list's row says besides: whoever holds the link is told no name, no
    reason and no disk, and no long release name."""
    told = cast("dict[str, object]", item)
    del told["release_label"]
    told["kind"] = "film" if media_type == "movie" else "show"
    told.update(season=None, ready=0, of=0)
    if listed is None:
        return item
    told.update(season=listed["season"], ready=listed["ready"], of=listed["of"])
    if "episodes" in listed:
        told["episodes"] = [
            {"n": e["n"], "name": e["name"], "state": e["state"]} for e in listed["episodes"]
        ]
    if "stuck" in listed and "part" not in listed:
        # "disk" only where the words are of a folder that waits: the holder is told of no disk.
        kept = ("room", "disk") if "asks" in listed else ("room",)
        told["stuck"] = listed["stuck"] if listed["stuck"] in kept else "admin"
    if "asks" in listed:
        told["asks"] = {**listed["asks"], "page": ""}
    for field in ("day", "looking", "sought", "next_look", "arriving", "told", "coming", "wait"):
        if field in listed:
            told[field] = listed[field]
    return item


def _is_stopped(found: TitleState | None, season_number: int | None) -> bool:
    if found is None:
        return False
    if season_number is None:
        given_up = any(s.stopped for s in found.seasons) and not any(
            s.active for s in found.seasons
        )
        return found.status is TitleStatus.NOT_WANTED or given_up
    season = next((s for s in found.seasons if s.number == season_number), None)
    return season is not None and not season.active
