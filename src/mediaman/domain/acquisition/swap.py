"""Swapping the file of a film or an episode that cannot play for another copy, through Radarr
or Sonarr, on one press, without the title ever being left with no file.

Nothing is deleted to make way: the copy is grabbed with the old file in place and downloads.
Before the grab, the library's disk is checked for room for it and a hard link to the old file
is kept in a hidden folder at the library's root, as the service may take the copy in itself as
an upgrade once it is down. One it does not take itself is imported by hand, which takes it even
where the service ranks it below the old file as no upgrade. Either way the service deletes the
old file a moment before it puts the new one in; the link is let go once the title has the new
one, and put back in the old file's place wherever the title ended with none. For a file that
could not play for its Dolby Vision, the title is then marked in the service so that it refuses
releases named Dolby Vision for it, and Plex is asked to scan the folder; the swap is done once
Plex has the new file.

Each title's swap is kept in ``title_swaps`` step by step, so that leaving the page, a restart
and the daily look carry it on. A swap that found no copy, or found one but could not finish,
is looked at again daily under the press already given, one title at a time, until it is done,
the title has had the most replacements, a different copy is in place or the title is gone.
"""

from __future__ import annotations

import hashlib
import logging
import os
import posixpath
import re
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from pathlib import PurePosixPath
from typing import Any, Literal

import requests
from plexapi.exceptions import NotFound

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition._room import available_on
from mediaman.domain.acquisition._transport import ArrError
from mediaman.domain.acquisition.base import ArrClient
from mediaman.domain.acquisition.build import (
    build_plex_from_db,
    build_radarr_from_db,
    build_sonarr_from_db,
)
from mediaman.domain.acquisition.releases import engine_in_place_of, in_place_of
from mediaman.domain.downloads import requested
from mediaman.domain.engine.api import (
    AlreadyImporting,
    Engine,
    EngineError,
    EngineUnavailable,
    EpisodeRef,
    Event,
    EventKind,
    Evicted,
    GrabRefused,
    Kind,
    MediaFile,
    QueueStatus,
    Release,
    ReleaseGone,
    TitleIds,
    TitleKey,
    UnknownDownload,
    UnknownTitle,
)
from mediaman.platform.db import get_db, write_transaction
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.storage import path_within_delete_roots
from mediaman.shared.audit import log_audit
from mediaman.shared.time import now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

Step = Literal[
    "looking", "downloading", "replacing", "done", "waiting", "retry", "limit", "not_in_arr"
]
#: Under way: carried on after a restart.
UNDER_WAY: tuple[Step, ...] = ("looking", "downloading", "replacing")
#: Looked at again every day.
AGAIN: tuple[Step, ...] = ("waiting", "retry")
#: Not over: a press of the same file waits behind it.
_NOT_OVER: tuple[Step, ...] = (*UNDER_WAY, *AGAIN)

#: Completed replacements a title may have.
MOST_REPLACEMENTS = 2
#: Room kept free on the library's disk beyond the new copy's size.
SPACE_MARGIN = 1 << 30
#: The hidden folder at the library's root that holds the safety links.
SAFETY_FOLDER = ".mediaman-swap"
#: The tag that marks a swapped title in Radarr or Sonarr, and the release names it refuses: one
#: term, a regular expression as both services take one, slashes and flag included. A plain term
#: is matched anywhere in the name, so "DV" would refuse every DVD and "Adventure".
NO_DV_TAG = "mediaman-no-dv"
REFUSED_TERMS = (r"/\b(DV|DoVi|Dolby[ ._-]?Vision)\b/i",)
# The plain terms an earlier build put in the profile, taken out again.
_RETIRED_TERMS = ("DV", "DoVi", "Dolby Vision")

# How often a download and an import are looked at, and for how long.
_DOWNLOAD_EVERY_S = 30.0
_DOWNLOAD_FOR = timedelta(days=1)
_IMPORT_EVERY_S = 5.0
_IMPORT_FOR = timedelta(hours=1)
_IMPORT_ENDED = frozenset({"completed", "failed", "aborted", "cancelled", "orphaned"})
# How often Plex is asked whether it has the new file, and how many times: ten minutes.
_PLEX_EVERY_S = 20.0
_PLEX_TRIES = 30
# A grab the queue, or an import the commands, do not list by then is taken as gone.
_LISTED_WITHIN = requested.LISTED_WITHIN

_ARR_FAILURES = (SafeHTTPError, requests.RequestException, ArrError, ValueError)
# Of the service's queue: the download will not come.
_FAILED_STATES = frozenset({"failed", "failedpending", "ignored"})
# Of the service's queue: the download is down and waits to be put in place.
_DOWN_STATES = frozenset({"importpending", "importblocked"})

_sleep = time.sleep

_SAYS: dict[str, str] = {
    "looking": "Looking for a copy that plays.",
    "downloading": "Downloading a copy that plays. The old copy stays until it is in.",
    "replacing": "Putting the new copy in place of the old one.",
    "done": "The new copy is in.",
    "waiting": "No copy that plays was found yet. mediaman looks again every day.",
    "limit": "This title has been replaced twice already, the most mediaman does.",
}
# Why a swap is tried again; ``_retry`` says whether the old copy is still there.
_UNREACHABLE = "mediaman couldn’t reach {service}."
_DOWNLOAD_FAILED = "The download failed."
_NOT_DOWN = "The download didn’t finish."
_NO_ROOM = "There isn’t room on the disk for the new copy."
_NOT_TAKEN = "{service} couldn’t put the new copy in place."
_REFUSED = "{service} wouldn’t download the copy."
_LOST = (
    "{service} couldn’t put the new copy in place, and the old copy couldn’t be put back, so"
    " this title has no file now. mediaman tries again every day."
)
# Where a swap ends with nothing swapped.
_REMOVED = "This title was removed from the library, so mediaman stopped getting another copy."
_CHANGED = "A different copy is in place now, so mediaman left it as it is."


def _service_name(service: str) -> str:
    return "Radarr" if service == "radarr" else "Sonarr"


def _not_its_file(service: str) -> str:
    what = "film" if service == "radarr" else "episode"
    return (
        f"The copy that plays here isn’t {_service_name(service)}’s file for this {what}, so"
        " mediaman can’t replace it. Nothing changed."
    )


def not_in_arr_reason(service: str, *, set_up: bool = True) -> str:
    """Why a title that neither service has cannot be swapped, in a person's words."""
    name = _service_name(service)
    if not set_up:
        return f"{name} isn’t set up, so mediaman can’t get another copy. Nothing changed."
    what = "this film" if service == "radarr" else "this show"
    return f"{name} doesn’t have {what}, so mediaman can’t get another copy. Nothing changed."


@dataclass(frozen=True)
class Swap:
    """A title's swap, as ``title_swaps`` keeps it."""

    rating_key: str
    username: str
    name: str
    media_id: str
    section_id: str | None
    service: Literal["radarr", "sonarr"]
    arr_id: int
    episode_id: int | None
    episode_ids: tuple[int, ...]
    height: int | None
    dolby_vision: bool
    step: Step
    reason: str | None
    done_count: int
    grabbed: tuple[str, ...] = ()
    release: str | None = None
    download_id: str | None = None
    grabbed_at: str | None = None
    old_file_id: int | None = None
    old_path: str | None = None
    safety_link: str | None = None
    command_id: int | None = None
    pressed_at: str = ""
    updated_at: str = ""
    old_size: int | None = None
    sent: Literal["grab", "import", "lost"] | None = None
    mark_pending: bool = False
    sent_at: str | None = None  # when the last import was sent


# A swap with what ``title_swap_marks`` keeps beside it.
_SELECT = (
    "SELECT s.*, m.old_size, m.sent, COALESCE(m.mark_pending, 0) AS mark_pending, m.sent_at"
    " FROM title_swaps s LEFT JOIN title_swap_marks m ON m.rating_key = s.rating_key"
)


def _ids(text: str | None) -> tuple[int, ...]:
    return tuple(int(i) for i in (text or "").split(",") if i.strip().isdecimal())


def _from_row(row: sqlite3.Row) -> Swap:
    return Swap(
        rating_key=row["rating_key"],
        username=row["username"],
        name=row["name"],
        media_id=row["media_id"],
        section_id=row["section_id"],
        service=row["service"],
        arr_id=row["arr_id"],
        episode_id=row["episode_id"],
        episode_ids=_ids(row["episode_ids"]),
        height=row["height"],
        dolby_vision=bool(row["dolby_vision"]),
        step=row["step"],
        reason=row["reason"],
        done_count=row["done_count"],
        grabbed=tuple(m for m in (row["grabbed"] or "").split(",") if m),
        release=row["release"],
        download_id=row["download_id"],
        grabbed_at=row["grabbed_at"],
        old_file_id=row["old_file_id"],
        old_path=row["old_path"],
        safety_link=row["safety_link"],
        command_id=row["command_id"],
        pressed_at=row["pressed_at"],
        updated_at=row["updated_at"],
        old_size=row["old_size"],
        sent=row["sent"],
        mark_pending=bool(row["mark_pending"]),
        sent_at=row["sent_at"],
    )


def load(conn: sqlite3.Connection, rating_key: str) -> Swap | None:
    row = conn.execute(_SELECT + " WHERE s.rating_key = ?", (rating_key,)).fetchone()
    return _from_row(row) if row else None


def _save(conn: sqlite3.Connection, swap: Swap, **changes: Any) -> Swap:
    """*swap* with *changes*, written."""
    after = replace(swap, updated_at=now_utc().isoformat(), **changes)
    with conn:
        conn.execute(
            "UPDATE title_swaps SET episode_ids = ?, step = ?, reason = ?, done_count = ?,"
            " grabbed = ?, release = ?, download_id = ?, grabbed_at = ?, old_file_id = ?,"
            " old_path = ?, safety_link = ?, command_id = ?, updated_at = ?"
            " WHERE rating_key = ?",
            (
                ",".join(str(i) for i in after.episode_ids),
                after.step,
                after.reason,
                after.done_count,
                ",".join(after.grabbed),
                after.release,
                after.download_id,
                after.grabbed_at,
                after.old_file_id,
                after.old_path,
                after.safety_link,
                after.command_id,
                after.updated_at,
                after.rating_key,
            ),
        )
        conn.execute(
            "INSERT INTO title_swap_marks (rating_key, old_size, sent, mark_pending, sent_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT(rating_key) DO UPDATE SET"
            " old_size = excluded.old_size, sent = excluded.sent,"
            " mark_pending = excluded.mark_pending, sent_at = excluded.sent_at",
            (
                after.rating_key,
                after.old_size,
                after.sent,
                int(after.mark_pending),
                after.sent_at,
            ),
        )
    return after


def _retry(conn: sqlite3.Connection, swap: Swap, said: str, **changes: Any) -> Swap:
    """Tried again every day, for the reason *said*; the old copy is said to be there only where
    its file is on disk."""
    path = replace(swap, **changes).old_path
    still = " The old copy is still there." if path and os.path.exists(path) else ""
    reason = f"{said}{still} mediaman tries again every day."
    return _save(conn, swap, step="retry", reason=reason, **changes)


def state(swap: Swap) -> dict[str, object]:
    """What a person is told of the swap."""
    return {"step": swap.step, "reason": swap.reason, "tried": True}


# ── The press ──


@dataclass(frozen=True)
class Pressed:
    """What a press asks a copy of."""

    rating_key: str
    username: str
    name: str
    media_id: str
    section_id: str | None
    service: Literal["radarr", "sonarr"]
    arr_id: int
    episode_id: int | None
    height: int | None
    dolby_vision: bool


def _shares(swap: Swap, service: str, arr_id: int, episodes: set[int]) -> bool:
    """Whether *swap* is of the same film, or of a file holding any of *episodes*."""
    if swap.service != service or swap.arr_id != arr_id:
        return False
    mine = set(swap.episode_ids) | ({swap.episode_id} if swap.episode_id else set())
    return service == "radarr" or bool(mine & episodes)


def _others(conn: sqlite3.Connection, swap: Swap) -> list[Swap]:
    """The other swaps of the same film, or of a file holding any of this one's episodes."""
    episodes = set(swap.episode_ids) | ({swap.episode_id} if swap.episode_id else set())
    rows = conn.execute(
        _SELECT + " WHERE s.service = ? AND s.arr_id = ? AND s.rating_key != ?",
        (swap.service, swap.arr_id, swap.rating_key),
    ).fetchall()
    return [s for s in map(_from_row, rows) if _shares(s, swap.service, swap.arr_id, episodes)]


def _order(swap: Swap) -> tuple[str, str]:
    return swap.pressed_at, swap.rating_key


def _ahead(swap: Swap, others: Sequence[Swap]) -> Swap | None:
    """Of *others*, the first pressed before *swap* that is not over: it waits behind that one."""
    before = [o for o in others if o.step in _NOT_OVER and _order(o) < _order(swap)]
    return min(before, key=_order, default=None)


def shown(conn: sqlite3.Connection, swap: Swap) -> Swap:
    """The swap whose state is told for *swap*: the one it waits behind, while there is one."""
    if swap.step not in _NOT_OVER:
        return swap
    return _ahead(swap, _others(conn, swap)) or swap


def told(conn: sqlite3.Connection, swap: Swap) -> dict[str, object]:
    """What a person is told of the swap *swap*, as ``shown`` gives it, before any press: its
    state, and where the file has had the most replacements and none is under way, that it is at the
    limit. A swap that is done stays ``done``, as the one just finished is, with ``spent`` set:
    only the reader knows whether that done is new or the copy that did not play."""
    said = state(swap)
    if swap.step in (*UNDER_WAY, "limit"):
        return said
    if swap.done_count + sum(o.done_count for o in _others(conn, swap)) < MOST_REPLACEMENTS:
        return said
    if swap.step == "done":
        return {**said, "spent": True}
    return {**said, "step": "limit", "reason": _SAYS["limit"]}


def _stop(conn: sqlite3.Connection, swap: Swap, drop: Callable[[Swap], None]) -> Swap | None:
    """Where the swaps sharing the file stop this one now: done where one of them replaced the
    file since this one was pressed, at the limit once the file has had the most replacements,
    and held where it is behind one pressed before it that is not over; None where it goes on.
    A swap stopped done or at the limit has its copy stopped by *drop*."""
    others = _others(conn, swap)
    if any(o.step == "done" and o.updated_at > swap.pressed_at for o in others):
        drop(swap)
        # The file was replaced: the old one is not put back beside it.
        _let_go(swap.safety_link)
        return _save(
            conn,
            swap,
            step="done",
            reason=_SAYS["done"],
            release=None,
            download_id=None,
            command_id=None,
            safety_link=None,
            sent=None,
        )
    if swap.done_count + sum(o.done_count for o in others) >= MOST_REPLACEMENTS:
        drop(swap)
        return _save(
            conn,
            swap,
            step="limit",
            reason=_SAYS["limit"],
            release=None,
            download_id=None,
            command_id=None,
            **_hand_back(conn, swap),
        )
    return swap if _ahead(swap, others) is not None else None


def press(conn: sqlite3.Connection, asked: Pressed) -> tuple[Swap, bool]:
    """Start the swap the press asks for: the swap to tell of then, and whether it was started.
    None is started once the file has had the most replacements, nor while a swap of the film,
    or of a file holding the episode, is not over: the press waits behind that one, whose state
    is told for it. A press on a swap whose copy is down goes on from that download."""
    episodes = {asked.episode_id} if asked.episode_id else set()
    now = now_utc().isoformat()
    with write_transaction(conn):
        rows = conn.execute(
            _SELECT + " WHERE s.service = ? AND s.arr_id = ?",
            (asked.service, asked.arr_id),
        ).fetchall()
        sharing = [
            s for s in map(_from_row, rows) if _shares(s, asked.service, asked.arr_id, episodes)
        ]
        mine = next((s for s in sharing if s.rating_key == asked.rating_key), None)
        others = [s for s in sharing if s is not mine]
        if mine is not None and mine.step in UNDER_WAY:
            return _ahead(mine, others) or mine, False
        ahead = min((s for s in others if s.step in _NOT_OVER), key=_order, default=None)
        done = sum(s.done_count for s in sharing)
        kept = mine is not None and mine.step in AGAIN and mine.download_id is not None
        step: Step = "limit" if done >= MOST_REPLACEMENTS else "downloading" if kept else "looking"
        # The file the swap replaces is known still while its download is kept, or while the
        # swap holds a link to it or took it away.
        held = kept or (mine is not None and (mine.safety_link is not None or mine.sent == "lost"))
        conn.execute(
            "INSERT INTO title_swaps (rating_key, username, name, media_id, section_id, service,"
            " arr_id, episode_id, episode_ids, height, dolby_vision, step, reason, pressed_at,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(rating_key) DO UPDATE SET username = excluded.username,"
            " name = excluded.name, media_id = excluded.media_id,"
            " section_id = excluded.section_id, service = excluded.service,"
            " arr_id = excluded.arr_id, episode_id = excluded.episode_id,"
            " episode_ids = CASE WHEN ? THEN title_swaps.episode_ids"
            " ELSE excluded.episode_ids END, height = excluded.height,"
            " dolby_vision = excluded.dolby_vision, step = excluded.step,"
            " reason = excluded.reason, release = CASE WHEN ? THEN title_swaps.release END,"
            " download_id = CASE WHEN ? THEN title_swaps.download_id END,"
            " grabbed_at = CASE WHEN ? THEN title_swaps.grabbed_at END,"
            " old_file_id = CASE WHEN ? THEN title_swaps.old_file_id END,"
            " old_path = CASE WHEN ? THEN title_swaps.old_path END, command_id = NULL,"
            " pressed_at = excluded.pressed_at, updated_at = excluded.updated_at",
            (
                asked.rating_key,
                asked.username,
                asked.name,
                asked.media_id,
                asked.section_id,
                asked.service,
                asked.arr_id,
                asked.episode_id,
                str(asked.episode_id) if asked.episode_id else "",
                asked.height,
                int(asked.dolby_vision),
                step,
                _SAYS.get(step),
                now,
                now,
                kept,
                kept,
                kept,
                kept,
                held,
                held,
            ),
        )
        conn.execute(
            "INSERT INTO title_swap_marks (rating_key) VALUES (?) ON CONFLICT(rating_key)"
            " DO UPDATE SET old_size = CASE WHEN ? THEN old_size END,"
            " sent = CASE WHEN ? THEN sent END, sent_at = CASE WHEN ? THEN sent_at END",
            (asked.rating_key, held, held, held),
        )
    swap = load(conn, asked.rating_key)
    assert swap is not None  # written just now
    started = step != "limit"
    if started and ahead is not None:
        return ahead, False
    return swap, started


# ── The swap's work, step by step ──


@dataclass(frozen=True)
class _File:
    id: int
    path: str | None
    scene_name: str | None
    episode_ids: tuple[int, ...] = ()  # of an episode file, every episode it holds
    size: int | None = None


def _file_id(found: object) -> int | None:
    return found if isinstance(found, int) and not isinstance(found, bool) and found > 0 else None


def _text(found: object) -> str | None:
    return found if isinstance(found, str) and found else None


def _file(client: ArrClient, swap: Swap) -> _File | None:
    """The service's file of the film or of the episode pressed; None where it has none."""
    if swap.service == "radarr":
        movie: Mapping[str, Any] = client.get_movie_by_id(swap.arr_id)
        file = movie.get("movieFile")
        if not movie.get("hasFile") or not isinstance(file, Mapping):
            return None
        file_id = _file_id(file.get("id"))
        if file_id is None:
            return None
        path, scene = _text(file.get("path")), _text(file.get("sceneName"))
        return _File(file_id, path, scene, size=_file_id(file.get("size")))
    episodes: list[Mapping[str, Any]] = list(client.get_episodes(swap.arr_id))
    episode = next((e for e in episodes if e.get("id") == swap.episode_id), {})
    file_id = _file_id(episode.get("episodeFileId")) if episode.get("hasFile") else None
    if file_id is None:
        return None
    files: list[Mapping[str, Any]] = list(client.get_episode_files(swap.arr_id))
    record = next((f for f in files if f.get("id") == file_id), {})
    held = tuple(
        e["id"]
        for e in episodes
        if e.get("hasFile") and e.get("episodeFileId") == file_id and isinstance(e.get("id"), int)
    )
    path, scene = _text(record.get("path")), _text(record.get("sceneName"))
    return _File(file_id, path, scene, held, _file_id(record.get("size")))


class _NotInPlex(Exception):
    """Plex no longer has the item."""


def _plays(plex: Any, rating_key: str) -> _File | None:
    """The file *plex* plays for the item, by the path mediaman's own disk has it at, as every
    deletion names a file; None where Plex could not say. Raises ``_NotInPlex`` where Plex no
    longer has the item."""
    try:
        item = plex.server.fetchItem(int(rating_key))
        part = item.media[0].parts[0]
    except NotFound as exc:
        raise _NotInPlex(rating_key) from exc
    except Exception:  # rationale: plexapi raises its own errors and the network's; looked at again
        logger.warning("swap: Plex could not say which file %s plays", rating_key, exc_info=True)
        return None
    path = _text(getattr(part, "file", None))
    return _File(0, path, None, size=_file_id(getattr(part, "size", None))) if path else None


def _plex_file(conn: sqlite3.Connection, secret_key: str, rating_key: str) -> _File | None:
    """The file Plex plays for the item, as ``_plays`` gives it; None where Plex is not set up."""
    plex = build_plex_from_db(conn, secret_key)
    return None if plex is None else _plays(plex, rating_key)


def _same_file(arr: _File, plex: _File) -> bool:
    """Whether the service's file is the one Plex plays: by size where both give one, which a
    path mapping leaves as it is and a second copy of the title has not; else by name."""
    if arr.size is not None and plex.size is not None:
        return arr.size == plex.size
    if not arr.path or not plex.path:
        return False
    return posixpath.basename(arr.path) == posixpath.basename(plex.path)


def _is_old(file: _File, swap: Swap) -> bool:
    """Whether *file* is the one the swap replaces: by its id, or, as the service gives a file
    put back a new id, by its size and its name."""
    if file.id == swap.old_file_id:
        return True
    return (
        swap.old_size is not None
        and file.size == swap.old_size
        and bool(file.path and swap.old_path)
        and posixpath.basename(file.path or "") == posixpath.basename(swap.old_path or "")
    )


def _title_folder(client: ArrClient, swap: Swap) -> str | None:
    """The folder of the film or the series in the service."""
    title: Mapping[str, Any] = (
        client.get_movie_by_id(swap.arr_id)
        if swap.service == "radarr"
        else client.get_series_by_id(swap.arr_id)
    )
    return _text(title.get("path"))


def _mark(guid: str) -> str:
    return hashlib.sha256(guid.encode()).hexdigest()[:16]


def _covers(release: Mapping[str, Any]) -> set[int]:
    """The episodes Sonarr maps the release to; none for a full season's, which holds more than
    the episodes it maps."""
    if release.get("fullSeason") is True:
        return set()
    mapped = release.get("mappedEpisodeInfo")
    return {
        e["id"]
        for e in (mapped if isinstance(mapped, list) else [])
        if isinstance(e, dict) and isinstance(e.get("id"), int)
    }


def _choose(client: ArrClient, swap: Swap, file: _File | None) -> Mapping[str, Any] | None:
    """The release to grab: of the film, or holding just the episodes of the file, none grabbed
    or refused for the title before nor the release of the file there now."""
    if swap.service == "radarr":
        releases = client.find_releases(movieId=swap.arr_id)
    else:
        assert swap.episode_id is not None  # an episode is found in Sonarr by its id
        releases = client.find_releases(episodeId=swap.episode_id)
    wanted = set(swap.episode_ids)
    scene = file.scene_name if file else None
    left = [
        r
        for r in releases
        if not (isinstance(r.get("guid"), str) and _mark(r["guid"]) in swap.grabbed)
        and not (scene and r.get("title") == scene)
        and (swap.service == "radarr" or _covers(r) == wanted)
    ]
    found = in_place_of(left, swap.height, refuse_dolby_vision=swap.dolby_vision)
    return next((r for r in left if found and r.get("guid") == found.guid), None)


def _note_grab(conn: sqlite3.Connection, swap: Swap, guid: str) -> None:
    """Show the copy with the person's downloads, and in History."""
    try:
        row = conn.execute(
            "SELECT tmdb_id FROM media_items WHERE id = ?", (swap.media_id,)
        ).fetchone()
    except sqlite3.Error:  # what it was asked as is only noted: the copy is asked for
        logger.warning("swap: the title's TMDB id could not be read", exc_info=True)
        row = None
    if row and row["tmdb_id"]:
        kind = "movie" if swap.service == "radarr" else "tv"
        requested.record(conn, swap.username, kind, row["tmdb_id"], now_utc())
    without = " without Dolby Vision" if swap.dolby_vision else ""
    with conn:
        log_audit(
            conn,
            swap.media_id,
            "downloaded",
            f"Asked for a copy of '{swap.name}'{without} by {swap.username}"
            f" [rk:{swap.rating_key}] [dv-copy g:{_mark(guid)}]",
            actor=swap.username,
        )


def _look(conn: sqlite3.Connection, client: ArrClient, swap: Swap, secret_key: str) -> Swap:
    """Search for a copy and grab it, with the old file left as it is. The library's disk must
    have room for the copy, and a safety link to the old file is made first, as the service may
    take the copy in itself. The service's file must be the one Plex plays: a press on a copy the
    service does not manage replaces nothing. A title the swap took the file of gets it back
    first; one whose file is gone otherwise, or that Plex no longer has, is left as it is, as is
    one whose file is not the one first seen."""
    service = _service_name(swap.service)
    try:
        file = _file(client, swap)
        if file is None and _may_have_taken(swap):
            return _lost(conn, client, swap)
        plays = None
        # A title the swap took the file of and could not give it back gets a copy.
        if file is not None or swap.sent != "lost":
            try:
                plays = _plex_file(conn, secret_key, swap.rating_key)
            except _NotInPlex:
                return _ended(conn, client, swap, "not_in_arr", _REMOVED)
            if file is None:
                if swap.old_file_id is not None:
                    return _ended(conn, client, swap, "not_in_arr", _REMOVED)
            elif plays is None:
                return _retry(conn, swap, _UNREACHABLE.format(service="Plex"))
            elif swap.old_file_id is not None and not _is_old(file, swap):
                return _ended(conn, client, swap, "done", _CHANGED)
            elif not _same_file(file, plays):
                logger.warning(
                    "swap: %s's file %s is not the one Plex plays for %s, %s",
                    service,
                    file.path,
                    swap.rating_key,
                    plays.path,
                )
                return _save(
                    conn,
                    swap,
                    step="not_in_arr",
                    reason=_not_its_file(swap.service),
                    **_hand_back(conn, swap),
                )
        if file is not None:
            swap = _save(
                conn,
                swap,
                old_file_id=file.id,
                old_path=plays.path if plays else swap.old_path,
                old_size=file.size,
                episode_ids=file.episode_ids or swap.episode_ids,
            )
        # The episodes of the file are known now: a swap of another of them may share it.
        if (stopped := _stop(conn, swap, partial(_drop_download, client))) is not None:
            return stopped
        chosen = _choose(client, swap, file)
        title_folder = _title_folder(client, swap) if chosen is not None else None
        free = (
            _room(conn, secret_key, client, swap, file, title_folder)
            if chosen is not None
            else None
        )
    except SafeHTTPError as exc:
        if exc.status_code == 404:
            return _ended(conn, client, swap, "not_in_arr", not_in_arr_reason(swap.service))
        logger.warning("swap: %s could not be read", service, exc_info=True)
        return _retry(conn, swap, _UNREACHABLE.format(service=service))
    except _ARR_FAILURES:
        logger.warning("swap: %s could not be read", service, exc_info=True)
        return _retry(conn, swap, _UNREACHABLE.format(service=service))
    if chosen is None:
        return _save(conn, swap, step="waiting", reason=_SAYS["waiting"], **_hand_back(conn, swap))
    if free is None or free < (_file_id(chosen.get("size")) or 0) + SPACE_MARGIN:
        return _retry(conn, swap, _NO_ROOM, **_hand_back(conn, swap))
    if file is not None:
        link = _keep_safe(conn, swap, file, title_folder) or swap.safety_link
        swap = _save(conn, swap, safety_link=link, sent=swap.sent or "grab")
    guid = chosen["guid"]
    tried = (*swap.grabbed, _mark(guid))
    try:
        client.grab_release(guid, chosen["indexerId"])
    except _ARR_FAILURES as exc:
        if isinstance(exc, SafeHTTPError) and 0 < exc.status_code < 500:
            logger.warning("swap: %s refused the grab", service, exc_info=True)
            return _retry(
                conn,
                swap,
                _REFUSED.format(service=service),
                grabbed=tried,
                **_hand_back(conn, swap),
            )
        # The service may have had the grab with no answer back in time: followed as grabbed.
        logger.warning("swap: the grab was sent without an answer", exc_info=True)
    _note_grab(conn, swap, guid)
    return _save(
        conn,
        swap,
        step="downloading",
        reason=_SAYS["downloading"],
        grabbed=tried,
        release=_text(chosen.get("title")),
        download_id=None,
        grabbed_at=now_utc().isoformat(),
    )


def _may_have_taken(swap: Swap) -> bool:
    """Whether the swap sent what may have taken the title's file away, not yet found gone."""
    return swap.sent in ("grab", "import") or (swap.sent is None and swap.safety_link is not None)


def _ended(
    conn: sqlite3.Connection, client: ArrClient, swap: Swap, step: Step, reason: str
) -> Swap:
    """The swap over with nothing swapped, and not counted: the title is gone, or a different
    copy is in place. A copy grabbed is taken off the service's queue, so that it does not put
    it in."""
    _drop_download(client, swap)
    return _close(conn, swap, step, reason)


def _close(conn: sqlite3.Connection, swap: Swap, step: Step, reason: str) -> Swap:
    """The swap over with nothing swapped, and not counted. The title has a file, or none to put
    back: the link is let go."""
    _let_go(swap.safety_link)
    return _save(
        conn,
        swap,
        step=step,
        reason=reason,
        release=None,
        download_id=None,
        command_id=None,
        safety_link=None,
        sent=None,
    )


def _drop_download(client: ArrClient | None, swap: Swap) -> None:
    """Take the swap's download, if it grabbed one, off the service's queue, and its release with
    it: by its id, else by its release's name, never as the title's one download, which may be
    another's."""
    if client is None or not (swap.download_id or swap.release):
        return
    try:
        queue = client.get_queue()
        entry = (
            _download_of(queue, swap)
            if swap.download_id
            else next((e for e in queue if _ours(e, swap) and e.get("title") == swap.release), None)
        )
        queue_id = entry.get("id") if entry is not None else None
        if isinstance(queue_id, int):
            client.remove_from_queue(queue_id)
    except _ARR_FAILURES:
        logger.warning(
            "swap: the download of %s could not be taken off the queue", swap.name, exc_info=True
        )


def _deleted(conn: sqlite3.Connection, swap: Swap) -> bool:
    """Whether mediaman deleted the title since the press: its old file is not to come back.
    Plex losing the item is no sign of it, as Plex drops an item whose file the service took
    away for a copy it did not put in."""
    row = conn.execute(
        "SELECT 1 FROM audit_log WHERE media_item_id = ? AND action IN ('deleted', 'evicted')"
        " AND created_at >= ? LIMIT 1",
        (swap.media_id, swap.pressed_at),
    ).fetchone()
    return row is not None


def _ours(entry: Mapping[str, Any], swap: Swap) -> bool:
    if swap.service == "radarr":
        return entry.get("movieId") == swap.arr_id
    return entry.get("episodeId") in swap.episode_ids


def _download_of(queue: Sequence[Mapping[str, Any]], swap: Swap) -> Mapping[str, Any] | None:
    mine = [e for e in queue if _ours(e, swap)]
    if swap.download_id:
        return next((e for e in mine if e.get("downloadId") == swap.download_id), None)
    named = [e for e in mine if swap.release and e.get("title") == swap.release]
    return named[0] if named else (mine[0] if len(mine) == 1 else None)


def _tracked(entry: Mapping[str, Any]) -> str:
    return str(entry.get("trackedDownloadState") or "").lower()


def _download(conn: sqlite3.Connection, client: ArrClient, swap: Swap, secret_key: str) -> Swap:
    """Follow the download until it is down, fails, or a day has gone."""
    until = now_utc() + _DOWNLOAD_FOR
    while True:
        if _deleted(conn, swap):
            # Not followed to its end: the service would put it in, bringing the title back.
            return _ended(conn, client, swap, "not_in_arr", _REMOVED)
        try:
            entry = _download_of(client.get_queue(), swap)
            if entry is None:
                file = _file(client, swap)
                if file is not None and not _is_old(file, swap):
                    # The service put it in place itself: it took the copy as an upgrade.
                    return _finish(conn, client, swap, secret_key, file)
                if file is None and _may_have_taken(swap):
                    # It took the old file away for a copy it did not put in.
                    return _lost(conn, client, swap)
        except _ARR_FAILURES:
            logger.warning("swap: the download could not be followed", exc_info=True)
        else:
            if entry is not None:
                download_id = _text(entry.get("downloadId"))
                if download_id and download_id != swap.download_id:
                    swap = _save(conn, swap, download_id=download_id)
                if _tracked(entry) in _FAILED_STATES:
                    return _gone(conn, client, swap, _DOWNLOAD_FAILED)
                if download_id and _is_down(entry):
                    return _save(conn, swap, step="replacing", reason=_SAYS["replacing"])
            elif swap.download_id or _listed_by_now(swap):
                return _gone(conn, client, swap, _DOWNLOAD_FAILED)
        if now_utc() >= until:
            return _retry(conn, swap, _NOT_DOWN)
        _sleep(_DOWNLOAD_EVERY_S)


def _is_down(entry: Mapping[str, Any]) -> bool:
    """Whether the download is down and waits to be put in place, not by the service itself."""
    if _tracked(entry) in _DOWN_STATES:
        return True
    completed = str(entry.get("status") or "").lower() == "completed"
    return completed and _tracked(entry) not in ("importing", "imported")


def _listed_by_now(swap: Swap) -> bool:
    grabbed = parse_iso_utc(swap.grabbed_at) if swap.grabbed_at else None
    return grabbed is None or now_utc() - grabbed > _LISTED_WITHIN


def _gone(conn: sqlite3.Connection, client: ArrClient, swap: Swap, reason: str) -> Swap:
    """A download that will not come: the next look searches again. A title the service took
    the old file of meanwhile gets it back."""
    try:
        file = _file(client, swap)
    except _ARR_FAILURES:
        logger.warning("swap: the title's file could not be read", exc_info=True)
    else:
        if file is None and _may_have_taken(swap):
            return _lost(conn, client, swap, release=None, download_id=None)
    return _retry(conn, swap, reason, release=None, download_id=None, **_hand_back(conn, swap))


def _importable(candidates: Sequence[Mapping[str, Any]], swap: Swap) -> list[dict[str, Any]]:
    """The download's files to import, as the manual import takes them: the film's largest, or
    of a series those holding just the episodes of the file."""
    files: list[dict[str, Any]] = []
    for c in candidates:
        rejections = c.get("rejections")
        named = " ".join(
            str(r.get("reason", "") if isinstance(r, Mapping) else r)
            for r in (rejections if isinstance(rejections, list) else [])
        )
        if not isinstance(c.get("path"), str) or "sample" in named.lower():
            continue
        item: dict[str, Any] = {
            "path": c["path"],
            "folderName": c.get("folderName"),
            "quality": c.get("quality"),
            "languages": c.get("languages") or [],
            "releaseGroup": c.get("releaseGroup"),
            "indexerFlags": c.get("indexerFlags") or 0,
            "downloadId": swap.download_id,
            "size": c.get("size") or 0,
        }
        if swap.service == "radarr":
            files.append(item | {"movieId": swap.arr_id})
            continue
        episodes = c.get("episodes")
        ids = {
            e["id"]
            for e in (episodes if isinstance(episodes, list) else [])
            if isinstance(e, Mapping) and isinstance(e.get("id"), int)
        }
        if ids and ids == set(swap.episode_ids):
            release_type = c.get("releaseType") or "singleEpisode"
            files.append(
                item
                | {"seriesId": swap.arr_id, "episodeIds": sorted(ids), "releaseType": release_type}
            )
    if swap.service == "radarr":
        files = sorted(files, key=lambda f: f["size"], reverse=True)[:1]
    return files


def _free_at(client: ArrClient, folder: str, mine: str | None) -> int | None:
    """Bytes free on the disk of *folder*, as the service sees it, else of *mine*, the same
    folder on mediaman's own disk."""
    free = client.free_space_at(folder)
    if free is not None or not mine:
        return free
    try:
        return shutil.disk_usage(mine).free
    except OSError:
        return None


def _room(
    conn: sqlite3.Connection,
    secret_key: str,
    client: ArrClient,
    swap: Swap,
    file: _File | None,
    title_folder: str | None,
) -> int | None:
    """Bytes available on the library's disk where the copy goes: the old file's folder, else
    the title's. Where that is no library disk, or room is not made on demand, what is free."""
    folder = posixpath.dirname(file.path) if file and file.path else title_folder
    if not folder:
        return None
    mine = os.path.dirname(swap.old_path) if file and swap.old_path else None
    try:
        queue: list[Any] | None = client.get_queue()
    except _ARR_FAILURES:
        queue = None
    room = available_on(conn, secret_key, [p for p in (mine, folder) if p], queue=queue)
    return room if room is not None else _free_at(client, folder, mine)


def _delete_roots(conn: sqlite3.Connection) -> list[str]:
    from mediaman.domain.library.scanner.repository.settings import (
        read_delete_allowed_roots_setting,
    )

    return read_delete_allowed_roots_setting(conn, quiet=True)


def _on_my_disk(path: str, theirs: str, mine: str) -> str | None:
    """*path*, as the service names it, by mediaman's own disk: *theirs* and *mine* name one
    file, the service's way and mediaman's, and the folders their ends share map the rest;
    None where *path* lies outside what they map."""
    their_parts = PurePosixPath(theirs).parent.parts
    my_parts = PurePosixPath(mine).parent.parts
    shared = 0
    # The root itself is never counted, so both sides keep at least it.
    while (
        shared < min(len(their_parts), len(my_parts)) - 1
        and their_parts[-1 - shared] == my_parts[-1 - shared]
    ):
        shared += 1
    their_top = PurePosixPath(*their_parts[: len(their_parts) - shared])
    my_top = PurePosixPath(*my_parts[: len(my_parts) - shared])
    try:
        rest = PurePosixPath(path).relative_to(their_top)
    except ValueError:
        return None
    return None if ".." in rest.parts else str(my_top / rest)


def _keep_safe(
    conn: sqlite3.Connection, swap: Swap, file: _File | None, title_folder: str | None
) -> str | None:
    """A hard link to the old file in the hidden folder at the library's root, by mediaman's
    own paths and inside the folders it may delete from. None where the title has no file, or,
    with why logged, where none could be made: then only the room checked guards the old file."""
    if file is None:
        return None
    mine = swap.old_path
    if not mine or not file.path or not title_folder:
        logger.warning(
            "swap: no safety link for %s: where its file is on mediaman's disk is not known",
            swap.name,
        )
        return None
    root = _on_my_disk(posixpath.dirname(title_folder.rstrip("/")), file.path, mine)
    if root is None:
        logger.warning(
            "swap: no safety link for %s: the library folder %s does not map to mediaman's disk",
            swap.name,
            title_folder,
        )
        return None
    folder = os.path.join(root, SAFETY_FOLDER)
    link = os.path.join(folder, f"{swap.service}-{file.id}-{os.path.basename(mine)}")
    roots = _delete_roots(conn)
    if not (path_within_delete_roots(mine, roots) and path_within_delete_roots(link, roots)):
        logger.warning(
            "swap: no safety link for %s: %s or %s is outside the folders mediaman may delete"
            " from (MEDIAMAN_DELETE_ROOTS)",
            swap.name,
            mine,
            link,
        )
        return None
    try:
        os.makedirs(folder, exist_ok=True)
        if os.path.lexists(link):
            if os.path.samefile(link, mine):
                return link
            logger.warning("swap: no safety link for %s: %s is another file", swap.name, link)
            return None
        with conn:
            conn.execute(
                "INSERT INTO title_swap_links (link, original, made_at, rating_key)"
                " VALUES (?, ?, ?, ?) ON CONFLICT(link) DO UPDATE SET"
                " original = excluded.original, made_at = excluded.made_at,"
                " rating_key = excluded.rating_key",
                (link, mine, now_utc().isoformat(), swap.rating_key),
            )
        os.link(mine, link)
    except OSError as exc:
        logger.warning("swap: no safety link for %s could be made to %s: %s", swap.name, mine, exc)
        return None
    return link


def _let_go(link: str | None) -> None:
    if not link:
        return
    try:
        os.unlink(link)
    except FileNotFoundError:
        pass
    except OSError:
        logger.warning("swap: the safety link %s could not be removed", link, exc_info=True)


def _put_back(conn: sqlite3.Connection, link: str | None, path: str | None) -> bool:
    """Put the old file back from its safety link, inside the folders mediaman may delete from;
    whether it is there now."""
    if not path:
        return False
    if os.path.exists(path):
        _let_go(link)
        return True
    if not link or not os.path.exists(link):
        return False
    roots = _delete_roots(conn)
    if not (path_within_delete_roots(link, roots) and path_within_delete_roots(path, roots)):
        logger.error(
            "swap: %s is not put back from %s: outside the folders mediaman may delete from",
            path,
            link,
        )
        return False
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.rename(link, path)
    except OSError:
        logger.error("swap: the old file could not be put back from %s", link, exc_info=True)
        return False
    return True


def _hand_back(conn: sqlite3.Connection, swap: Swap) -> dict[str, Any]:
    """Let go of the swap's safety link where the old file is in its place, else put the old file
    back from it: the changes to save, none where it could not be, as the link stays held. A
    swap that took the title's file and could not give it back stays marked so."""
    if swap.safety_link:
        if _deleted(conn, swap):
            _let_go(swap.safety_link)
        elif not _put_back(conn, swap.safety_link, swap.old_path):
            return {}
        return {"safety_link": None, "sent": None}
    return {"sent": "lost" if swap.sent == "lost" else None}


def _lost(conn: sqlite3.Connection, client: ArrClient, swap: Swap, **changes: Any) -> Swap:
    """The title has no file, the old one taken away for a copy that is not in: it is put back
    from its safety link and the service asked to look again. Where it cannot be, the title is
    said to have no file, the link is kept, and the swap goes on to get it a copy. A title
    mediaman deleted meanwhile is left deleted, and the swap ends."""
    if _deleted(conn, swap):
        return _ended(conn, client, swap, "not_in_arr", _REMOVED)
    service = _service_name(swap.service)
    if not _put_back(conn, swap.safety_link, swap.old_path):
        logger.error(
            "swap: %s has no file now: %s took the old one away for a copy it did not put"
            " in, and the old one could not be put back",
            swap.name,
            service,
        )
        return _save(
            conn,
            swap,
            step="retry",
            reason=_LOST.format(service=service),
            command_id=None,
            sent="lost",
            **changes,
        )
    try:
        (client.rescan_movie if swap.service == "radarr" else client.rescan_series)(swap.arr_id)
    except _ARR_FAILURES:
        logger.warning("swap: %s was not asked to look again", service, exc_info=True)
    return _retry(
        conn,
        swap,
        _NOT_TAKEN.format(service=service),
        safety_link=None,
        command_id=None,
        sent=None,
        **changes,
    )


def _import_over(client: ArrClient, swap: Swap) -> bool:
    """Whether the import sent can no longer touch the title's file: its command ended. With no
    command known back, by the service's list of commands: none of the download is under way,
    and one queued since the send is listed as ended, as an earlier one of the download may be
    listed still, or the import was sent long enough ago to be listed by now."""
    if swap.command_id is not None:
        status = str(client.get_command(swap.command_id).get("status") or "").lower()
        return status in _IMPORT_ENDED
    mine = [c for c in client.get_commands() if _imports(c, swap)]
    if any(str(c.get("status") or "").lower() not in _IMPORT_ENDED for c in mine):
        return False
    sent = parse_iso_utc(swap.sent_at)
    if sent is None:
        return True
    queued = (parse_iso_utc(_text(c.get("queued"))) for c in mine)
    return any(q is not None and q >= sent for q in queued) or now_utc() - sent > _LISTED_WITHIN


def _imports(command: Mapping[str, Any], swap: Swap) -> bool:
    """Whether *command* is a manual import that may be of the swap's download: one that names
    no download is taken as one."""
    if command.get("name") != "ManualImport":
        return False
    body = command.get("body")
    files = body.get("files") if isinstance(body, Mapping) else None
    if not isinstance(files, list):
        return True
    return any(isinstance(f, Mapping) and f.get("downloadId") == swap.download_id for f in files)


def _wait_import(client: ArrClient, swap: Swap) -> bool:
    """Wait until the import sent is over, for an hour at most, and no longer once the service
    does not know its command: whether it is over or not known. One still running, or sent with
    no answer back and not yet listed, may yet delete the old file, so the title's file says
    nothing of how it went until then."""
    until = now_utc() + _IMPORT_FOR
    while True:
        try:
            if _import_over(client, swap):
                return True
        except SafeHTTPError as exc:
            if swap.command_id is not None and 0 < exc.status_code < 500:
                logger.warning("swap: the service no longer knows import %s", swap.command_id)
                return True
            logger.warning("swap: the import could not be followed", exc_info=True)
        except _ARR_FAILURES:
            logger.warning("swap: the import could not be followed", exc_info=True)
        if now_utc() >= until:
            logger.warning(
                "swap: the import of %s had not ended after an hour; it is looked at again at the"
                " next look",
                swap.name,
            )
            return False
        _sleep(_IMPORT_EVERY_S)


def _replace(conn: sqlite3.Connection, client: ArrClient, swap: Swap, secret_key: str) -> Swap:
    """Import the downloaded copy in place of the old file, which is kept safe meanwhile."""
    service = _service_name(swap.service)
    if swap.sent == "import" or swap.command_id is not None:
        # Carried on after a restart, or after an import sent with no answer back.
        if not _wait_import(client, swap):
            return swap
        return _settle(conn, client, swap, secret_key)
    try:
        file = _file(client, swap)
        if file is not None and not _is_old(file, swap):
            return _finish(conn, client, swap, secret_key, file)
        if file is None and _may_have_taken(swap):
            return _lost(conn, client, swap)
        assert swap.download_id is not None  # a download is down before it is replaced
        files = _importable(client.manual_import_candidates(download_id=swap.download_id), swap)
        title_folder = _title_folder(client, swap)
    except _ARR_FAILURES:
        logger.warning("swap: %s could not be read", service, exc_info=True)
        return _retry(conn, swap, _UNREACHABLE.format(service=service))
    if not files:
        return _gone(conn, client, swap, _NOT_TAKEN.format(service=service))
    size = sum(int(f.pop("size")) for f in files)
    try:
        free = _room(conn, secret_key, client, swap, file, title_folder)
    except _ARR_FAILURES:
        free = None
    if free is None or free < size + SPACE_MARGIN:
        # The old file is in place: its link is let go, so that a deletion meanwhile frees its
        # room, and made again at the next try.
        if swap.old_path and os.path.exists(swap.old_path):
            _let_go(swap.safety_link)
            return _retry(conn, swap, _NO_ROOM, safety_link=None)
        return _retry(conn, swap, _NO_ROOM)
    if (stopped := _stop(conn, swap, partial(_drop_download, client))) is not None:
        return stopped
    link = _keep_safe(conn, swap, file, title_folder)
    swap = _save(
        conn,
        swap,
        safety_link=link or swap.safety_link,
        sent="import",
        sent_at=now_utc().isoformat(),
    )
    try:
        command = client.run_manual_import(files, import_mode="auto")
    except _ARR_FAILURES as exc:
        if isinstance(exc, SafeHTTPError) and 0 < exc.status_code < 500:
            logger.warning("swap: %s refused the import", service, exc_info=True)
            return _settle(conn, client, swap, secret_key)
        # The service may have had it with no answer back in time: it may yet run.
        logger.warning("swap: the import was sent without an answer", exc_info=True)
        command = {}
    command_id = _file_id(command.get("id"))
    if command_id is not None:
        swap = _save(conn, swap, command_id=command_id)
    if not _wait_import(client, swap):
        return swap  # still replacing, with the old file's link held
    return _settle(conn, client, swap, secret_key)


def _settle(conn: sqlite3.Connection, client: ArrClient, swap: Swap, secret_key: str) -> Swap:
    """Once the import has ended, or its command is not known, by the title's file in the
    service: done where it has the new one; where it has none, the old file is put back from its
    safety link; where it has the old one, the old file is made sure of on disk."""
    service = _service_name(swap.service)
    try:
        file = _file(client, swap)
    except _ARR_FAILURES:
        logger.warning("swap: %s could not be read after the import", service, exc_info=True)
        return swap  # settled at the next look
    if file is not None and not _is_old(file, swap):
        return _finish(conn, client, swap, secret_key, file)
    if file is None and swap.old_file_id is not None:
        return _lost(conn, client, swap)
    return _retry(
        conn, swap, _NOT_TAKEN.format(service=service), command_id=None, **_hand_back(conn, swap)
    )


def _refuse_dolby_vision(client: ArrClient, swap: Swap) -> None:
    """Mark the title so that the service refuses releases named Dolby Vision for it."""
    tag = client.find_or_create_tag(NO_DV_TAG)
    if swap.service == "radarr":
        client.add_movie_tag(swap.arr_id, tag)
        client.refuse_terms_for_movie_tag(tag, REFUSED_TERMS, _RETIRED_TERMS)
    else:
        client.add_series_tag(swap.arr_id, tag)
        client.refuse_terms_for_series_tag(tag, REFUSED_TERMS, _RETIRED_TERMS)


def _scan(conn: sqlite3.Connection, secret_key: str, section_id: str | None, folder: str) -> None:
    """Ask Plex to scan the folder: a library scan, which leaves what anyone watched as it is."""
    if not section_id or not section_id.isdecimal():
        return
    try:
        plex = build_plex_from_db(conn, secret_key)
        if plex is not None:
            plex.server.library.sectionByID(int(section_id)).update(path=folder)
    except Exception:  # rationale: Plex finds the new file at its own next scan all the same
        logger.warning("swap: Plex was not asked to scan %s", folder, exc_info=True)


def _plex_folder(swap: Swap, file: _File) -> str | None:
    """The new file's folder as Plex names it: the old file's, where the service put the new one
    in a folder of that name, as it does; else as the service names it."""
    if not file.path:
        return None
    theirs = posixpath.dirname(file.path)
    old = posixpath.dirname(swap.old_path) if swap.old_path else None
    return old if old and posixpath.basename(old) == posixpath.basename(theirs) else theirs


def _marked(client: ArrClient, swap: Swap) -> bool:
    """Mark the title to refuse Dolby Vision; whether the service took the mark."""
    try:
        _refuse_dolby_vision(client, swap)
    except _ARR_FAILURES:
        logger.warning("swap: the title was not marked to refuse Dolby Vision", exc_info=True)
        return False
    return True


def _wait_for_plex(conn: sqlite3.Connection, secret_key: str, swap: Swap, file: _File) -> None:
    """Wait until Plex plays the new file for the item, for ten minutes at most."""
    plex = build_plex_from_db(conn, secret_key)
    if plex is None:
        return
    for _ in range(_PLEX_TRIES):
        try:
            plays = _plays(plex, swap.rating_key)
        except _NotInPlex:
            plays = None
        if plays is not None and _same_file(file, plays):
            return
        _sleep(_PLEX_EVERY_S)
    logger.warning(
        "swap: Plex did not have the new file of %s after ten minutes; the swap is done all the"
        " same",
        swap.name,
    )


def _finish(
    conn: sqlite3.Connection, client: ArrClient, swap: Swap, secret_key: str, file: _File
) -> Swap:
    """The new file is in: the title is marked where its Dolby Vision could not play, the mark
    left pending for the daily look where the service did not take it, and Plex scans its
    folder; the replacement is counted once Plex has the new file."""
    _let_go(swap.safety_link)
    pending = not _marked(client, swap) if swap.dolby_vision else swap.mark_pending
    folder = _plex_folder(swap, file)
    if folder:
        _scan(conn, secret_key, swap.section_id, folder)
        _wait_for_plex(conn, secret_key, swap, file)
    from mediaman.domain.library import catalog as watch_catalog

    watch_catalog.invalidate()
    return _save(
        conn,
        swap,
        step="done",
        reason=_SAYS["done"],
        done_count=swap.done_count + 1,
        release=None,
        download_id=None,
        old_file_id=file.id,
        old_path=None,
        safety_link=None,
        command_id=None,
        sent=None,
        mark_pending=pending,
    )


def _client(conn: sqlite3.Connection, secret_key: str, service: str) -> ArrClient | None:
    return (build_radarr_from_db if service == "radarr" else build_sonarr_from_db)(conn, secret_key)


def run(conn: sqlite3.Connection, secret_key: str, rating_key: str, *, follow: bool = True) -> None:
    """Carry the title's swap on as far as it goes now: from a look again, or from where it is;
    and mark the title where its mark is pending. Not *follow*: it stops at its download. With
    the download engine on, through it alone; with it off while the rows still hold its ids
    (a rollback before ``--undo-rekey``), not at all."""
    swap = load(conn, rating_key)
    if swap is None:
        return
    over = swap.step in ("done", "limit", "not_in_arr")
    if over and not swap.mark_pending:
        return
    if arr_or_engine.engine_on():
        _run_engine(conn, secret_key, swap, follow=follow)
        return
    if engine_ready(conn):  # rolled back, not yet turned back: its ids are the engine's
        return
    client = _client(conn, secret_key, swap.service)
    if not over and _stop(conn, swap, partial(_drop_download, client)) is not None:
        return
    if client is None:
        if not over:
            _save(
                conn,
                swap,
                step="not_in_arr",
                reason=not_in_arr_reason(swap.service, set_up=False),
                **_hand_back(conn, swap),
            )
        return
    if swap.mark_pending and _marked(client, swap):
        swap = _save(conn, swap, mark_pending=False)
    if over:
        return
    if swap.step in AGAIN:
        # A copy down that could not be put in place is tried again; else another is looked for.
        again: Step = "downloading" if swap.download_id else "looking"
        swap = _save(conn, swap, step=again, reason=_SAYS[again])
    for _ in range(len(UNDER_WAY)):
        if swap.step != "looking" and not follow:
            return
        if swap.step == "looking":
            after = _look(conn, client, swap, secret_key)
        elif swap.step == "downloading":
            after = _download(conn, client, swap, secret_key)
        elif swap.step == "replacing":
            after = _replace(conn, client, swap, secret_key)
        else:
            return
        if after.step == swap.step:
            return  # still under way: carried on at the next look
        swap = after


# ── Through the download engine, when it is on ──
#
# The engine keeps the old file until the new one is in, so there is no room check, safety
# link or import by hand: the copy is grabbed as a replacement and followed until the engine
# says it is in. A swap's row names the title, its episodes and the file it replaces by the
# engine's own row ids (``Engine.ids_of``).

#: Told while the engine is on but the swaps and language copies kept from before it still
#: name titles by Radarr's and Sonarr's ids: they are moved over at a start switched on.
NOT_READY = (
    "This isn’t ready yet: the download engine is still setting up. Nothing changed. Try again"
    " later."
)
_NO_SEARCH = "mediaman couldn’t search for a copy just now."
_STOPPED = "The download was stopped."
_ENDS = (EventKind.IMPORTED, EventKind.FAILED, EventKind.CANCELLED)
_NOT_ALNUM = re.compile(r"[^a-z0-9]+")


def engine_ready(conn: sqlite3.Connection) -> bool:
    """Whether the rows kept from before the engine name titles by its ids. Until a start
    switched on has moved them over they hold Radarr's and Sonarr's, which name other titles
    to the engine."""
    from mediaman.domain.engine.migrate.rekey import REKEYED_KEY

    found = conn.execute("SELECT 1 FROM engine_meta WHERE key = ?", (REKEYED_KEY,)).fetchone()
    return found is not None


def not_tracked_reason(kind: Kind) -> str:
    """Why a title the engine does not have cannot be swapped, in a person's words."""
    what = "film" if kind == "movie" else "show"
    return (
        f"The download engine doesn’t have this {what}, so mediaman can’t get another copy."
        " Nothing changed."
    )


def _not_the_engines_file(kind: Kind) -> str:
    what = "film" if kind == "movie" else "episode"
    return (
        f"The copy that plays here isn’t the download engine’s file for this {what}, so"
        " mediaman can’t replace it. Nothing changed."
    )


def _kind(swap: Swap) -> Kind:
    return "movie" if swap.service == "radarr" else "tv"


def title_key(
    conn: sqlite3.Connection, engine: Engine, media_id: str, kind: Kind
) -> TitleKey | None:
    """The engine's title of the library film or season *media_id*; None where it has none."""
    row = conn.execute(
        "SELECT tmdb_id, tvdb_id, file_path FROM media_items WHERE id = ?", (media_id,)
    ).fetchone()
    if row is None:
        return None
    title = engine.title_for(
        kind,
        tmdb_id=row["tmdb_id"],
        tvdb_id=row["tvdb_id"] if kind == "tv" else None,
        path=row["file_path"] or None,
    )
    return None if title is None else title.key


def _engine_title(
    conn: sqlite3.Connection, engine: Engine, swap: Swap
) -> tuple[TitleKey, TitleIds] | None:
    """The engine's title of the swap, with its row ids. None where the engine has none, or
    where that title is not the one the row names: a row is never acted on through the ids of
    another title."""
    if swap.arr_id <= 0:
        return None
    key = title_key(conn, engine, swap.media_id, _kind(swap))
    if key is None:
        return None
    try:
        ids = engine.ids_of(key)
    except UnknownTitle:
        return None
    return (key, ids) if ids.title == swap.arr_id else None


def _episode(swap: Swap, ids: TitleIds) -> EpisodeRef | None:
    return next((e for e, row_id in ids.episodes.items() if row_id == swap.episode_id), None)


def _release_of(file: MediaFile) -> str:
    """The release the file came from, or its name where that is not known."""
    return file.release_name or posixpath.splitext(posixpath.basename(file.path))[0]


def _same_release(a: str, b: str) -> bool:
    """Whether two names are one release, spelt with other case or separators."""
    return _NOT_ALNUM.sub("", a.lower()) == _NOT_ALNUM.sub("", b.lower())


def _engine_file(
    engine: Engine, key: TitleKey, ids: TitleIds, episode: EpisodeRef | None, plays: _File | None
) -> _File | None:
    """The engine's file of the film or of the episode: of a film with more than one, the one
    Plex plays; None where it has none."""
    files = [
        f
        for f in engine.files_of(key, episode.season if episode else None)
        if f.path in ids.files and (episode is None or episode in f.episodes)
    ]
    file = next((f for f in files if plays and f.path == plays.path), files[0] if files else None)
    if file is None:
        return None
    held = tuple(ids.episodes[e] for e in file.episodes if e in ids.episodes)
    return _File(ids.files[file.path], file.path, _release_of(file), held, file.size_bytes)


def _cancel(conn: sqlite3.Connection, engine: Engine, swap: Swap) -> None:
    """Stop the swap's download, if it grabbed one, so that it does not put the copy in."""
    if not swap.download_id:
        return
    conn.commit()
    try:
        engine.cancel(swap.download_id)
    except (UnknownDownload, AlreadyImporting):
        pass  # over already, or too far on to stop
    except EngineError:
        logger.warning("swap: the download of %s could not be stopped", swap.name, exc_info=True)


def _closed(conn: sqlite3.Connection, engine: Engine, swap: Swap, step: Step, reason: str) -> Swap:
    _cancel(conn, engine, swap)
    return _close(conn, swap, step, reason)


def _look_engine(
    conn: sqlite3.Connection,
    engine: Engine,
    swap: Swap,
    key: TitleKey,
    ids: TitleIds,
    secret_key: str,
) -> Swap:
    """Search for a copy and grab it as a replacement, with the old file left as it is. The
    engine's file must be the one Plex plays: a press on a copy the engine does not keep
    replaces nothing. One whose file is gone, or that Plex no longer has, is left as it is, as
    is one whose file is not the one first seen."""
    episode = _episode(swap, ids)
    if key.kind == "tv" and episode is None:
        return _closed(conn, engine, swap, "not_in_arr", not_tracked_reason(key.kind))
    try:
        plays = _plex_file(conn, secret_key, swap.rating_key)
    except _NotInPlex:
        return _closed(conn, engine, swap, "not_in_arr", _REMOVED)
    try:
        file = _engine_file(engine, key, ids, episode, plays)
    except EngineError:
        logger.warning("swap: the download engine could not be read", exc_info=True)
        return _retry(conn, swap, _NO_SEARCH)
    if file is None:
        if swap.old_file_id is not None:
            return _closed(conn, engine, swap, "not_in_arr", _REMOVED)
    elif plays is None:
        return _retry(conn, swap, _UNREACHABLE.format(service="Plex"))
    elif swap.old_file_id is not None and not _is_old(file, swap):
        return _closed(conn, engine, swap, "done", _CHANGED)
    elif not _same_file(file, plays):
        logger.warning(
            "swap: the engine's file %s is not the one Plex plays for %s, %s",
            file.path,
            swap.rating_key,
            plays.path,
        )
        return _save(conn, swap, step="not_in_arr", reason=_not_the_engines_file(key.kind))
    if file is not None:
        swap = _save(
            conn,
            swap,
            old_file_id=file.id,
            old_path=plays.path if plays else swap.old_path,
            old_size=file.size,
            episode_ids=file.episode_ids or swap.episode_ids,
        )
    # The episodes of the file are known now: a swap of another of them may share it.
    if (stopped := _stop(conn, swap, partial(_cancel, conn, engine))) is not None:
        return stopped
    held = set(swap.episode_ids)
    covers = frozenset(e for e, row_id in ids.episodes.items() if row_id in held)
    try:
        found = (
            engine.search_releases(key)
            if episode is None
            else engine.search_releases(key, episode.season, episode.number)
        )
    except EngineError:
        logger.warning("swap: the download engine could not search", exc_info=True)
        return _retry(conn, swap, _NO_SEARCH)
    # Of a show, only a release of just the file's episodes: any other would replace other files.
    # Never the release of the file there now, which would bring the same copy back.
    there = file.scene_name if file else None
    left = [
        r
        for r in found
        if _mark(r.guid) not in swap.grabbed
        and not (there and _same_release(r.name, there))
        and (key.kind == "movie" or (not r.season_pack and frozenset(r.episodes) == covers))
    ]
    chosen = engine_in_place_of(left, swap.height, refuse_dolby_vision=swap.dolby_vision)
    if chosen and swap.dolby_vision:
        # Marked first, so that no pick of the engine's own takes Dolby Vision meanwhile, as one
        # after a failed download would; ``_finish_engine`` marks it again where this failed.
        _mark_engine(conn, engine, key)
    for release in chosen:
        conn.commit()
        try:
            ref = engine.grab(release, replace_existing=True)
        except (GrabRefused, ReleaseGone):
            logger.info("swap: %s was not taken; the next copy is tried", release.name)
            continue
        except Evicted:
            return _close(conn, swap, "not_in_arr", _REMOVED)
        except EngineError:
            logger.warning("swap: the grab could not be sent", exc_info=True)
            return _retry(conn, swap, _NO_SEARCH)
        _note_grab(conn, swap, release.guid)
        return _save(
            conn,
            swap,
            step="downloading",
            reason=_SAYS["downloading"],
            grabbed=(*swap.grabbed, _mark(release.guid)),
            release=release.name,
            download_id=ref,
            grabbed_at=now_utc().isoformat(),
        )
    return _save(conn, swap, step="waiting", reason=_SAYS["waiting"])


def _old_release(engine: Engine, key: TitleKey, ids: TitleIds, swap: Swap) -> str | None:
    """The release of the file the swap replaces; None where it is not the engine's."""
    episode = _episode(swap, ids)
    return next(
        (
            _release_of(f)
            for f in engine.files_of(key, episode.season if episode else None)
            if swap.old_file_id is not None and ids.files.get(f.path) == swap.old_file_id
        ),
        None,
    )


def _engine_retry(
    conn: sqlite3.Connection,
    engine: Engine,
    swap: Swap,
    key: TitleKey,
    ids: TitleIds,
    failed: Event,
) -> Swap | None:
    """The engine's own download in the place of the swap's failed one, followed as the swap's
    where the swap would have taken its release; None where there is none. One it would not
    have taken (the release of the file there, or one its height or Dolby Vision rule passes
    over) is stopped, and the swap looks for its own."""
    try:
        item = next(
            (
                q
                for q in engine.queue()
                if q.key == key
                and q.replaces_existing
                and q.ref != failed.ref
                and frozenset(q.episodes) == frozenset(failed.episodes)
                and (q.added_at is None or q.added_at >= failed.at)
            ),
            None,
        )
        old = None if item is None else _old_release(engine, key, ids, swap)
    except EngineError:
        logger.warning("swap: the engine's retry could not be read", exc_info=True)
        return None
    if item is None:
        return None
    judged = Release(
        key, "", 0, "", item.release_name, item.quality, item.size_bytes, 0, item.episodes
    )
    if not (old and _same_release(item.release_name, old)) and engine_in_place_of(
        [judged], swap.height, refuse_dolby_vision=swap.dolby_vision
    ):
        return _save(
            conn,
            swap,
            release=item.release_name,
            download_id=item.ref,
            grabbed_at=now_utc().isoformat(),
        )
    logger.info("swap: the engine's retry %s is not one to take; it is stopped", item.release_name)
    _cancel(conn, engine, replace(swap, download_id=item.ref))
    return _save(
        conn, swap, step="looking", reason=_SAYS["looking"], release=None, download_id=None
    )


def _follow_engine(
    conn: sqlite3.Connection,
    engine: Engine,
    swap: Swap,
    key: TitleKey,
    ids: TitleIds,
    secret_key: str,
) -> Swap:
    """Follow the download until the engine has put the copy in, it fails or is stopped, or a
    day has gone. A failure the engine fetches another release for goes on with that one."""
    if not swap.download_id:
        return _save(conn, swap, step="looking", reason=_SAYS["looking"])
    grabbed = parse_iso_utc(swap.grabbed_at) if swap.grabbed_at else None
    since = grabbed - timedelta(minutes=1) if grabbed else None
    after = 0
    until = now_utc() + _DOWNLOAD_FOR
    while True:
        if _deleted(conn, swap):
            # Not followed to its end: the engine would put it in, bringing the title back.
            return _closed(conn, engine, swap, "not_in_arr", _REMOVED)
        try:
            # The queue first: a download that leaves it meanwhile has its end in the events.
            item = next((q for q in engine.queue() if q.ref == swap.download_id), None)
            found = engine.events(after, kinds=_ENDS, since=since)
        except EngineError:
            logger.warning("swap: the download could not be followed", exc_info=True)
        else:
            end = next((e for e in found if e.ref == swap.download_id), None)
            # Read on from there; past an end, only once it is dealt with, as a retry taken on
            # may have ended in the same read.
            after = end.seq if end is not None else (found[-1].seq if found else after)
            if end is not None and end.kind is EventKind.IMPORTED:
                return _finish_engine(conn, engine, swap, key, secret_key)
            if end is not None and end.kind is EventKind.FAILED and end.retrying:
                taken = _engine_retry(conn, engine, swap, key, ids, end)
                if taken is not None and taken.step == "looking":
                    return taken
                if taken is not None:
                    swap = taken
                    continue
            if end is not None or item is None:
                said = _STOPPED if end is not None and end.kind is EventKind.CANCELLED else None
                return _retry(conn, swap, said or _DOWNLOAD_FAILED, release=None, download_id=None)
            if item.status is QueueStatus.IMPORTING and swap.step != "replacing":
                swap = _save(conn, swap, step="replacing", reason=_SAYS["replacing"])
        if now_utc() >= until:
            return _retry(conn, swap, _NOT_DOWN)
        _sleep(_DOWNLOAD_EVERY_S)


def _mark_engine(conn: sqlite3.Connection, engine: Engine, key: TitleKey) -> bool:
    """Have the engine refuse Dolby Vision for the title; whether it took it."""
    try:
        title = engine.title_for(key.kind, tmdb_id=key.tmdb_id)
        if title is None:
            return False
        if title.overrides.dolby_vision_allowed is not False:
            conn.commit()
            engine.set_overrides(key, replace(title.overrides, dolby_vision_allowed=False))
    except EngineError:
        logger.warning("swap: the title was not marked to refuse Dolby Vision", exc_info=True)
        return False
    return True


def _finish_engine(
    conn: sqlite3.Connection, engine: Engine, swap: Swap, key: TitleKey, secret_key: str
) -> Swap:
    """The new file is in: the title is marked where its Dolby Vision could not play, the mark
    left pending for the daily look where the engine did not take it, and Plex scans its
    folder; the replacement is counted once Plex has the new file."""
    pending = not _mark_engine(conn, engine, key) if swap.dolby_vision else swap.mark_pending
    file = None
    try:
        ids = engine.ids_of(key)
        file = _engine_file(engine, key, ids, _episode(swap, ids), None)
    except EngineError:
        logger.warning("swap: the new file could not be read", exc_info=True)
    folder = _plex_folder(swap, file) if file else None
    if file and folder:
        _scan(conn, secret_key, swap.section_id, folder)
        _wait_for_plex(conn, secret_key, swap, file)
    from mediaman.domain.library import catalog as watch_catalog

    watch_catalog.invalidate()
    return _save(
        conn,
        swap,
        step="done",
        reason=_SAYS["done"],
        done_count=swap.done_count + 1,
        release=None,
        download_id=None,
        old_file_id=file.id if file else None,
        old_path=None,
        safety_link=None,
        command_id=None,
        sent=None,
        mark_pending=pending,
    )


def _run_engine(conn: sqlite3.Connection, secret_key: str, swap: Swap, *, follow: bool) -> None:
    """``run`` through the engine. Left as it is while the engine is starting, and while the
    rows kept from before it are not yet moved over to its ids."""
    try:
        engine = arr_or_engine.engine_or_none()
    except EngineUnavailable:
        return
    if engine is None or not engine_ready(conn):
        return
    over = swap.step in ("done", "limit", "not_in_arr")
    if not over and _stop(conn, swap, partial(_cancel, conn, engine)) is not None:
        return
    try:
        found = _engine_title(conn, engine, swap)
    except EngineError:
        logger.warning("swap: the download engine could not be read", exc_info=True)
        return
    if found is None:
        if not over:
            _close(conn, swap, "not_in_arr", not_tracked_reason(_kind(swap)))
        return
    key, ids = found
    if swap.mark_pending and _mark_engine(conn, engine, key):
        swap = _save(conn, swap, mark_pending=False)
    if over:
        return
    if swap.step in AGAIN:
        # A copy coming is followed again; else another is looked for.
        again: Step = "downloading" if swap.download_id else "looking"
        swap = _save(conn, swap, step=again, reason=_SAYS[again])
    # Twice round: a retry of the engine's that is stopped sends the swap back to looking.
    for _ in range(2 * len(UNDER_WAY)):
        if swap.step != "looking" and not follow:
            return
        if swap.step == "looking":
            after = _look_engine(conn, engine, swap, key, ids, secret_key)
        elif swap.step in ("downloading", "replacing"):
            after = _follow_engine(conn, engine, swap, key, ids, secret_key)
        else:
            return
        if after.step == swap.step:
            return  # still under way: carried on at the next look
        swap = after


# ── In the background ──

_running: set[str] = set()
_running_lock = threading.Lock()


def _claim(rating_key: str) -> bool:
    """Whether the title's swap was free to carry on, now taken."""
    with _running_lock:
        if rating_key in _running:
            return False
        _running.add(rating_key)
        return True


def start(secret_key: str, rating_key: str) -> None:
    """Carry the title's swap on in the background, unless it is carried on already."""
    if _claim(rating_key):
        _follow(secret_key, rating_key)


def _follow(secret_key: str, rating_key: str) -> None:
    """Carry on, in a thread of its own, the swap the caller claimed."""
    threading.Thread(
        target=_work, args=(secret_key, rating_key), name="title-swap", daemon=True
    ).start()


def _work(secret_key: str, rating_key: str) -> None:
    _carry_on(get_db(), secret_key, rating_key)


def _carry_on(conn: sqlite3.Connection, secret_key: str, rating_key: str) -> None:
    """Run the swap the caller claimed, and free it."""
    try:
        run(conn, secret_key, rating_key)
    except Exception:  # rationale: background job runner; the daily look carries the swap on
        logger.exception("swap: the swap of %s failed", rating_key)
    finally:
        with _running_lock:
            _running.discard(rating_key)


def _safety_folders(roots: list[str]) -> list[str]:
    """The safety folders in each of *roots* and in the folders just below it, where a library's
    root is."""
    found: list[str] = []
    for root in roots:
        try:
            with os.scandir(root) as entries:
                below = [e.path for e in entries if e.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        for folder in (root, *below):
            here = os.path.join(folder, SAFETY_FOLDER)
            if os.path.isdir(here) and not os.path.islink(here):
                found.append(here)
    return found


def _let_go_of_spare_links(conn: sqlite3.Connection, running: set[str]) -> None:
    """Settle the safety links no swap holds, as a restart between making one and noting it
    leaves, or a removal that failed: one whose library file is gone is put back in its place
    where the swap that made it still wants the old file, one that is that file still is
    removed, and any other, or one whose library file is not known, is left, and logged, for a
    person to look at. A hard link may be the last library copy of a file a seeding folder
    shares, so its other names say nothing. The links to the file of a swap in *running* are
    left, as it may be making one it has not noted as held yet."""
    roots = _delete_roots(conn)
    held = {
        os.path.realpath(row["safety_link"])
        for row in conn.execute(
            "SELECT safety_link FROM title_swaps WHERE safety_link IS NOT NULL"
        ).fetchall()
    }
    # Read before the swaps' files: a swap notes its file before it notes a link to it.
    made = conn.execute("SELECT link, original, rating_key FROM title_swap_links").fetchall()
    making = {
        row["old_path"]
        for row in conn.execute(
            "SELECT rating_key, old_path FROM title_swaps WHERE old_path IS NOT NULL"
        ).fetchall()
        if row["rating_key"] in running
    }
    held |= {os.path.realpath(row["link"]) for row in made if row["original"] in making}
    made = [row for row in made if row["original"] not in making]
    known = {os.path.realpath(row["link"]): row for row in made}
    for folder in _safety_folders(roots):
        try:
            with os.scandir(folder) as entries:
                spare = [
                    e.path
                    for e in entries
                    if e.is_file(follow_symlinks=False) and os.path.realpath(e.path) not in held
                ]
            for link in spare:
                _settle_spare(conn, link, known.get(os.path.realpath(link)), roots)
        except OSError:
            logger.warning("swap: the safety folder %s could not be read", folder, exc_info=True)
    gone = [(row["link"],) for row in made if not os.path.lexists(row["link"])]
    with conn:
        conn.executemany("DELETE FROM title_swap_links WHERE link = ?", gone)


def _settle_spare(
    conn: sqlite3.Connection, link: str, made: sqlite3.Row | None, roots: list[str]
) -> None:
    if made is None:
        logger.warning(
            "swap: %s is held by no swap and the library file it keeps is not known; it is left"
            " for a person to look at",
            link,
        )
        return
    original = made["original"]
    if not os.path.lexists(original):
        _settle_spare_of_gone(conn, link, original, load(conn, made["rating_key"]), roots)
    elif os.path.samefile(link, original):
        if path_within_delete_roots(link, roots):
            _let_go(link)
    else:
        logger.warning(
            "swap: %s is held by no swap and is not the file at %s now; it is left for a person"
            " to look at",
            link,
            original,
        )


def _settle_spare_of_gone(
    conn: sqlite3.Connection, link: str, original: str, owner: Swap | None, roots: list[str]
) -> None:
    """A spare link whose library file is gone: put back where its swap is not over and mediaman
    did not delete the title since the press; removed where the swap replaced the file or
    mediaman deleted the title, as the old file is not to come back; else left, and logged."""
    if owner is None:
        logger.warning(
            "swap: %s is held by no swap and no swap is known to have made it; %s is not put"
            " back from it, and it is left for a person to look at",
            link,
            original,
        )
        return
    deleted = _deleted(conn, owner)
    if owner.step in _NOT_OVER and not deleted:
        if _put_back(conn, link, original):
            logger.warning("swap: %s was put back from %s, which no swap held", original, link)
    elif owner.step == "done" or deleted:
        if path_within_delete_roots(link, roots):
            _let_go(link)
    else:
        logger.warning(
            "swap: %s is held by no swap and the swap that made it is over; %s is not put back"
            " from it, and it is left for a person to look at",
            link,
            original,
        )


def look_again(conn: sqlite3.Connection, secret_key: str) -> None:
    """The daily look: carry on, searching one title at a time, each swap that found no copy or
    could not finish, under the press already given, each one under way that nothing carries on
    since a restart, and each done one whose title is still to be marked. A swap with a copy
    coming is handed to a follower of its own, so that no download holds the look up. The
    safety links no swap holds are settled first, but for those of a swap that runs, which may
    be making one; none starts meanwhile. With the download engine on, nothing is done while it
    is starting, nor while the rows kept from before it are not yet moved over to its ids."""
    if arr_or_engine.engine_on():
        try:
            arr_or_engine.engine_or_none()
        except EngineUnavailable:
            return
        if not engine_ready(conn):
            logger.info("swap: the daily look waits until the swaps are moved over to the engine")
            return
    elif engine_ready(conn):
        logger.warning(
            "swap: the daily look waits: the swaps still name titles by the engine's ids;"
            " run mediaman-migrate-arr --undo-rekey --apply"
        )
        return
    with _running_lock:
        _let_go_of_spare_links(conn, set(_running))
    rows = conn.execute(
        "SELECT s.rating_key FROM title_swaps s"
        " LEFT JOIN title_swap_marks m ON m.rating_key = s.rating_key"
        " WHERE s.step IN (?, ?, ?, ?, ?) OR m.mark_pending = 1",
        (*AGAIN, *UNDER_WAY),
    ).fetchall()
    for row in rows:
        key = row["rating_key"]
        if not _claim(key):
            continue
        try:
            run(conn, secret_key, key, follow=False)
            swap = load(conn, key)
        except Exception:  # rationale: one title's failure leaves the others to look at
            logger.exception("swap: the swap of %s failed", key)
            swap = None
        if swap is not None and swap.step in ("downloading", "replacing"):
            _follow(secret_key, key)  # still claimed: its follower frees it
        else:
            with _running_lock:
                _running.discard(key)
