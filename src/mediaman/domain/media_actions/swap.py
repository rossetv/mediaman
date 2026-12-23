"""Swapping the file of a film or an episode that cannot play for another copy, through the
download engine, on one press, without the title ever being left with no file.

The engine keeps the old file until the new one is in: the copy is grabbed as a replacement and
followed until the engine says it is in. For a file that could not play for its Dolby Vision,
the title is marked so that the engine refuses Dolby Vision for it, and Plex is asked to scan
the folder; the swap is done once Plex has the new file.

A swap's row names the title, its episodes and the file it replaces by the engine's own row ids
(``Engine.ids_of``). It is kept in ``title_swaps`` step by step, so that leaving the page, a
restart and the daily look carry it on. A swap that found no copy, or found one but could not
finish, is looked at again daily under the press already given, one title at a time, until it is
done, the title has had the most replacements, the copies fetched since the press could not be
used as often as mediaman tries, a different copy is in place or the title is gone.
"""

from __future__ import annotations

import hashlib
import logging
import os
import posixpath
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from typing import Any, Literal

from plexapi.exceptions import NotFound

from mediaman.domain.downloads import requested
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    ANOTHER_COPY,
    DELETED_BY_HAND,
    NO_ROOM_CAME,
    STOPPED,
    UNWANTED,
    AlreadyImporting,
    DailyLimitUsed,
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
    PickNotServed,
    QueueItem,
    QueueStatus,
    Release,
    ReleaseGone,
    TitleIds,
    TitleKey,
    TooManyGone,
    UnknownDownload,
    UnknownTitle,
)
from mediaman.domain.eviction.removed import note_removal
from mediaman.domain.library.metadata.build import build_plex_from_db
from mediaman.domain.media_actions.releases import engine_in_place_of
from mediaman.platform.db import get_db, write_transaction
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
#: The hidden folder at a library's root that holds the safety links: a hard link to a file
#: a swap was about to have replaced.
SAFETY_FOLDER = ".mediaman-swap"

# How often a download and an import are looked at, and for how long.
_DOWNLOAD_EVERY_S = 30.0
_DOWNLOAD_FOR = timedelta(days=1)
# How often Plex is asked whether it has the new file, and how many times: ten minutes.
_PLEX_EVERY_S = 20.0
_PLEX_TRIES = 30

_sleep = time.sleep

_SAYS: dict[str, str] = {
    "looking": "Looking for a copy that plays.",
    "downloading": "Downloading a copy that plays. The old copy stays until it is in.",
    "waits": "A copy that plays was found. It’s downloaded once there is room for it on the disk."
    " The old copy stays until it is in.",
    "replacing": "Putting the new copy in place of the old one.",
    "done": "The new copy is in.",
    "waiting": "No copy that plays was found yet. mediaman looks again every day.",
    "limit": "This title has been replaced twice already, the most mediaman does.",
}
# Why a swap is tried again; ``_retry`` says whether the old copy is still there.
_PLEX_UNREACHABLE = "mediaman couldn’t reach Plex."
_DOWNLOAD_FAILED = "The download failed."
_NOT_DOWN = "The download didn’t finish."
_STILL_NO_ROOM = "There’s no room yet for the copy that was found."
# Where a swap ends with nothing swapped.
_REMOVED = "This title was removed from the library, so mediaman stopped getting another copy."
_CHANGED = "A different copy is in place now, so mediaman left it as it is."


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
    # One a person stopped, or that mediaman gave up on, is told as none under way: nothing
    # tries it again by itself, so a press is offered.
    over = swap.step == "not_in_arr"
    gave_up = over and any(said in (swap.reason or "") for said in (_GAVE_UP, _NO_ROOM_CAME))
    stopped = over and (swap.reason or "").startswith(_STOPPED)
    said: dict[str, object] = {
        "step": None if gave_up or stopped else swap.step,
        "reason": swap.reason,
        "tried": True,
    }
    if swap.step == "downloading" and swap.reason == _SAYS["waits"]:
        said["waits"] = True
    # Its reason is then said in place of why the file cannot play.
    return {**said, "gave_up": True} if gave_up else said


def stopped_by_a_person(conn: sqlite3.Connection, download_id: str) -> None:
    """Close the swap whose download a person stopped, where the download is a swap's."""
    row = conn.execute(_SELECT + " WHERE s.download_id = ?", (download_id,)).fetchone()
    if row:
        _close_stopped(conn, _from_row(row))


def _close_stopped(conn: sqlite3.Connection, swap: Swap, said: str | None = None) -> Swap:
    """The swap over for the reason *said*, by default that a person stopped its download: the
    file they have stays, and no other copy is looked for."""
    changes = _hand_back(conn, swap)
    path = replace(swap, **changes).old_path
    still = " The old copy is still there." if path and os.path.exists(path) else ""
    return _save(
        conn,
        swap,
        step="not_in_arr",
        reason=f"{said or _STOPPED}{still}",
        release=None,
        download_id=None,
        command_id=None,
        **changes,
    )


def _out_of_tries(conn: sqlite3.Connection, swap: Swap) -> bool:
    """Whether as many copies fetched since the press could not be used as mediaman tries. The
    engine counts from the latest grab a person pressed, which each daily look is."""
    # Imported here: the engine's modules are loaded only when a swap needs them.
    from mediaman.domain.engine.grab.allowance import FAILED_COPIES
    from mediaman.domain.engine.state import parts_since

    pressed = {swap.episode_id, *swap.episode_ids} - {None}
    items = [swap.arr_id] if _kind(swap) == "movie" else [i for i in pressed if i is not None]
    return parts_since(conn, _kind(swap), swap.arr_id, items, swap.pressed_at) >= FAILED_COPIES


def _why_unused(conn: sqlite3.Connection, download_id: str) -> str:
    """What is said of a copy refused for being shorter than the library's file; else empty."""
    from mediaman.domain.engine.importing.select import SHORTER_THAN_LIBRARY

    row = conn.execute(
        "SELECT last_error FROM engine_grabs WHERE tracking_id = ?", (download_id,)
    ).fetchone()
    why = str(row["last_error"] if row else "").partition(": ")[2]
    return f"The copy that came wasn’t used: {why}." if SHORTER_THAN_LIBRARY in why else ""


def _give_up(conn: sqlite3.Connection, swap: Swap) -> Swap:
    """The swap over until it is pressed again, as the copies that came could not be used."""
    why = _why_unused(conn, swap.download_id) if swap.download_id else ""
    return _close_stopped(conn, swap, f"{why} {_GAVE_UP}".lstrip())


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
        return _close(conn, swap, "done", _SAYS["done"])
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


def lift_stop(engine: Engine, key: TitleKey, episode: EpisodeRef | None) -> None:
    """Another copy is a new ask: the film, or the episodes of *episode*'s file, is wanted
    again and nothing a Stop refused of it stays refused. Searches nothing: the swap does."""
    try:
        if episode is None:
            found = engine.states([key]).get(key)
            # What was deleted to free space is not brought back by this.
            if found is None or not found.evicted:
                engine.set_wanted(key, True, search=False)
            return
        held = next(
            (f.episodes for f in engine.files_of(key, episode.season) if episode in f.episodes),
            (episode,),
        )
        engine.set_episodes_wanted(key, frozenset(held), True, search=False)
    except (EngineError, ValueError):
        # The swap goes on, and says what it cannot do.
        logger.warning("swap: %s could not be wanted again", key, exc_info=True)


#: What whoever is no admin is told of a title ``copies_stopped`` is true of.
COPIES_STOPPED = "New copies of this were stopped, so only an admin can get another one."


def copies_stopped(conn: sqlite3.Connection, kind: Kind, title: int, episodes: set[int]) -> bool:
    """Whether a person stopped another copy of the film's file, or of the file of any of these
    episodes, by the engine's row ids."""
    # Imported here: the engine's modules are loaded only when a swap needs them.
    from mediaman.domain.engine.library import wanted

    return wanted.copies_stopped(conn, kind, title, episodes)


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


class _NotInPlex(Exception):
    """Plex no longer has the item."""


def _plays(plex: Any, rating_key: str) -> _File | None:
    """The file *plex* plays for the item, by Plex's own path; None where Plex could not say.
    Raises ``_NotInPlex`` where Plex no longer has the item."""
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


def _plex_file(conn: sqlite3.Connection, secret_key: str, swap: Swap) -> _File | None:
    """The file Plex plays for the item, as ``_plays`` gives it but by the path mediaman's own
    disk has it at, as every deletion names a file; None too where Plex is not set up."""
    plex = build_plex_from_db(conn, secret_key)
    plays = None if plex is None else _plays(plex, swap.rating_key)
    if plays is None or not plays.path:
        return plays
    from mediaman.domain.engine.library import plex_paths

    mapper = plex_paths.found_mapper(conn, swap.section_id or "")
    return replace(plays, path=plex_paths.placed(mapper, plays.path))


def _same_file(kept: _File, plex: _File) -> bool:
    """Whether the engine's file is the one Plex plays: by size where both give one, which a
    path mapping leaves as it is and a second copy of the title has not; else by name."""
    if kept.size is not None and plex.size is not None:
        return kept.size == plex.size
    if not kept.path or not plex.path:
        return False
    return posixpath.basename(kept.path) == posixpath.basename(plex.path)


def _is_old(file: _File, swap: Swap) -> bool:
    """Whether *file* is the one the swap replaces: by its id, or, as a file found again has a
    new id, by its size and its name."""
    if file.id == swap.old_file_id:
        return True
    return (
        swap.old_size is not None
        and file.size == swap.old_size
        and bool(file.path and swap.old_path)
        and posixpath.basename(file.path or "") == posixpath.basename(swap.old_path or "")
    )


def _mark(guid: str) -> str:
    return hashlib.sha256(guid.encode()).hexdigest()[:16]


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
        # A copy of a file asks for no season of a show.
        requested.record(
            conn, swap.username, kind, row["tmdb_id"], now_utc(), asked_for=frozenset()
        )
    without = " without Dolby Vision" if swap.dolby_vision else ""
    by = f" by {swap.username}" if swap.username else ""  # none once the account is deleted
    with conn:
        log_audit(
            conn,
            swap.media_id,
            "downloaded",
            f"Asked for a copy of '{swap.name}'{without}{by}"
            f" [rk:{swap.rating_key}] [dv-copy g:{_mark(guid)}]",
            actor=swap.username or None,
        )


def _close(
    conn: sqlite3.Connection,
    swap: Swap,
    step: Step,
    reason: str,
    *,
    replaced: bool | None = None,
) -> Swap:
    """The swap over with nothing swapped, and not counted; the link is settled as ``_release``
    does, with *replaced* where another copy was looked for in its place."""
    return _save(
        conn,
        swap,
        step=step,
        reason=reason,
        release=None,
        download_id=None,
        command_id=None,
        **_release(conn, swap, replaced=replaced),
    )


def _release(conn: sqlite3.Connection, swap: Swap, *, replaced: bool | None) -> dict[str, Any]:
    """What a swap that is over saves of its link: let go where *replaced* says all the old file
    holds is in place; else as ``_hand_back``, so the link is never let go while the old file's
    name is empty and mediaman did not delete the title. Where *replaced* is False, what is in
    place lacks some of it: the link stays held if another file has the old file's name."""
    if replaced or not swap.safety_link:
        _let_go(conn, swap.safety_link)
        return {"safety_link": None, "sent": None}
    if replaced is False and _another_file_at(swap.old_path, swap.safety_link):
        return {}
    return _hand_back(conn, swap)


def _another_file_at(path: str | None, link: str) -> bool:
    try:
        return bool(path) and not os.path.samefile(path or "", link)
    except OSError:
        return False


def _there(path: str | None) -> bool:
    return bool(path) and os.path.exists(path or "")


def _deleted(conn: sqlite3.Connection, swap: Swap) -> bool:
    """Whether mediaman deleted the title since the press: its old file is not to come back.
    Plex losing the item is no sign of it, as Plex drops an item whose file has gone for any
    reason."""
    row = conn.execute(
        "SELECT 1 FROM audit_log WHERE media_item_id = ? AND action IN ('deleted', 'evicted')"
        " AND created_at >= ? LIMIT 1",
        (swap.media_id, swap.pressed_at),
    ).fetchone()
    return row is not None


def _delete_roots(conn: sqlite3.Connection) -> list[str]:
    from mediaman.domain.library.scanner.repository.settings import (
        read_delete_allowed_roots_setting,
    )

    return read_delete_allowed_roots_setting(conn, quiet=True)


def _let_go(conn: sqlite3.Connection, link: str | None) -> None:
    if not link:
        return
    try:
        found = os.lstat(link)
        # The file's last name: its space is waited for, as that of any library file that goes.
        if found.st_nlink == 1:
            note_removal(conn, link, found.st_size)
        os.unlink(link)
    except FileNotFoundError:
        pass
    except OSError:
        logger.warning("swap: the safety link %s could not be removed", link, exc_info=True)


def _named(name: str, kind: Kind) -> set[tuple[str, int]] | set[tuple[int, int]] | None:
    """What a file's name says it holds: a film's title and year, or a file's episodes; None
    where it does not say."""
    from mediaman.domain.engine.release.parsed import parse_release

    parsed = parse_release(name, kind)
    if parsed.unparsed:
        return None
    if parsed.movie:
        return {(parsed.movie.normalised_title, parsed.movie.year)}
    series = parsed.series
    return {(s, e) for s in series.seasons for e in series.episodes} if series else None


def _newer_copy(path: str, kind: Kind, since: str) -> str | None:
    """A video beside the empty name *path* that is the same film, or holds every episode of it,
    and was imported after *since*: another copy that came in its place under another name. None
    where that cannot be told, as of a file the engine does not track."""
    from mediaman.domain.engine.importing.select import VIDEO_EXTENSIONS

    old = _named(os.path.basename(path), kind)
    began = parse_iso_utc(since)
    if not old or not began:
        return None
    try:
        with os.scandir(os.path.dirname(path)) as entries:
            videos = [
                e
                for e in entries
                if e.is_file(follow_symlinks=False)
                and os.path.splitext(e.name)[1].lower() in VIDEO_EXTENSIONS
                and not _NOT_THE_TITLE.search(e.name)
            ]
    except OSError:
        return None
    copies = [e.path for e in videos if old <= (_named(e.name, kind) or set())]
    if not copies:
        return None
    try:
        imported = current.engine().imported_at()
    except (EngineError, sqlite3.Error):
        return None
    return next((c for c in copies if (at := imported.get(c)) is not None and at > began), None)


def _put_back(
    conn: sqlite3.Connection, link: str | None, path: str | None, kind: Kind, since: str
) -> bool:
    """Put the old file back from its safety link, inside the folders mediaman may delete from
    and never beside a copy of it that is newer than *since*; whether it is there now."""
    if not path:
        return False
    if os.path.exists(path):
        _let_go(conn, link)
        return True
    if not link or not os.path.exists(link):
        return False
    if newer := _newer_copy(path, kind, since):
        logger.warning("swap: %s is not put back from %s: %s is there", path, link, newer)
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
            _let_go(conn, swap.safety_link)
        elif not _put_back(conn, swap.safety_link, swap.old_path, _kind(swap), swap.pressed_at):
            return {}
        return {"safety_link": None, "sent": None}
    return {"sent": "lost" if swap.sent == "lost" else None}


def _scan(conn: sqlite3.Connection, secret_key: str, section_id: str | None, folder: str) -> None:
    """Ask Plex to scan the folder: a library scan, which leaves what anyone watched as it is."""
    if not section_id or not section_id.isdecimal():
        return
    try:
        plex = build_plex_from_db(conn, secret_key)
        if plex is not None:
            from mediaman.domain.engine.library import plex_paths

            theirs = plex_paths.ToPlex(lambda: conn).map(folder)
            plex.server.library.sectionByID(int(section_id)).update(path=theirs)
    except Exception:  # rationale: Plex finds the new file at its own next scan all the same
        logger.warning("swap: Plex was not asked to scan %s", folder, exc_info=True)


def _plex_folder(swap: Swap, file: _File) -> str | None:
    """The new file's folder as Plex names it: the old file's, where the engine put the new one
    in a folder of that name, as it does; else as the engine names it."""
    if not file.path:
        return None
    theirs = posixpath.dirname(file.path)
    old = posixpath.dirname(swap.old_path) if swap.old_path else None
    return old if old and posixpath.basename(old) == posixpath.basename(theirs) else theirs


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


#: Told while the swaps and language copies kept from before the engine still name titles by
#: Radarr's and Sonarr's ids: they are moved over at a start switched on.
NOT_READY = (
    "This isn’t ready yet: the download engine is still setting up. Nothing changed. Try again"
    " later."
)
_NO_SEARCH = "mediaman couldn’t search for a copy just now."
_DISK_AWAY = "The disk this title is on isn’t connected. Ask again once it’s back."
_DISK_WAKING = "The disk this title is on isn’t answering yet. Try again in a minute."
_LIMIT_USED = "Every indexer has used up its daily limit."
_COPIES_GONE = "Several copies were tried and couldn’t be fetched."
_STOPPED = "The download was stopped."
#: Said to a viewer of a copy an indexer did not hand over: the engine's words name it.
NOT_HANDED_OVER = "The indexer didn’t hand over that copy."
# Said of a grab while NZBGet's news server gives nothing: a viewer may read it.
_HELD_UP = "An admin has to look at the downloads first."
# Of ``allowance.FAILED_COPIES`` copies.
_GAVE_UP = "mediaman got three copies it couldn’t use, so it stopped looking."
_NO_ROOM_CAME = (
    "In a week there was no room for the copy that was found, so mediaman stopped waiting."
)
_ENDS = (EventKind.IMPORTED, EventKind.FAILED, EventKind.CANCELLED)
_NOT_ALNUM = re.compile(r"[^a-z0-9]+")
# A sample or an extra is named for its title and is no copy of it.
_NOT_THE_TITLE = re.compile(
    r"(?:^|[-.])(?:sample|trailer|other|behindthescenes|deleted|featurette|interview|scene|short)"
    r"\.[^.]+$",
    re.IGNORECASE,
)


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


def _replaced(engine: Engine, key: TitleKey, ids: TitleIds, swap: Swap) -> bool:
    """Whether the engine's files on disk hold every episode the show's old file does: those the
    swap knows it by, and those its name says, as a press anew knows only the one pressed."""
    held = {e for f in engine.files_of(key) if _there(f.path) for e in f.episodes}
    lost = {*swap.episode_ids, *([swap.episode_id] if swap.episode_id else [])}
    lost -= {ids.episodes.get(e) for e in held}
    named = _named(posixpath.basename(swap.old_path or ""), "tv") or set()
    return not lost and named <= {(e.season, e.number) for e in held}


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
        plays = _plex_file(conn, secret_key, swap)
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
        return _retry(conn, swap, _PLEX_UNREACHABLE)
    elif swap.old_file_id is not None and not _is_old(file, swap):
        _cancel(conn, engine, swap)
        try:
            replaced = _there(file.path) if episode is None else _replaced(engine, key, ids, swap)
        except EngineError:
            logger.warning("swap: the download engine could not be read", exc_info=True)
            return _retry(conn, swap, _NO_SEARCH)
        return _close(conn, swap, "done", _CHANGED, replaced=replaced)
    elif not _same_file(file, plays):
        logger.warning(
            "swap: the engine's file %s is not the one Plex plays for %s, %s",
            file.path,
            swap.rating_key,
            plays.path,
        )
        return _save(conn, swap, step="not_in_arr", reason=_not_the_engines_file(key.kind))
    if file is not None:
        if file.scene_name:
            from mediaman.domain.engine.state import refuse_file

            now = now_utc().isoformat()
            refuse_file(conn, key.kind, ids.title, file.scene_name, now)
        swap = _save(
            conn,
            swap,
            old_file_id=file.id,
            old_path=plays.path if plays else swap.old_path,
            old_size=file.size,
            episode_ids=file.episode_ids or swap.episode_ids,
        )
    if copies_stopped(conn, key.kind, ids.title, set(swap.episode_ids)):
        # Its press wanted the file replaced, so a person stopped that since.
        _cancel(conn, engine, swap)
        return _close_stopped(conn, swap)
    # The episodes of the file are known now: a swap of another of them may share it.
    if (stopped := _stop(conn, swap, partial(_cancel, conn, engine))) is not None:
        return stopped
    if _out_of_tries(conn, swap):
        return _give_up(conn, swap)
    held = set(swap.episode_ids)
    covers = frozenset(e for e, row_id in ids.episodes.items() if row_id in held)
    try:
        found = (
            engine.search_releases(key)
            if episode is None
            else engine.search_releases(key, episode.season, episode.number)
        )
    except EngineError as exc:
        logger.warning("swap: the download engine could not search", exc_info=True)
        return _retry(conn, swap, _LIMIT_USED if isinstance(exc, DailyLimitUsed) else _NO_SEARCH)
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
    # A person pressed for a copy, so a resting indexer is asked for it all the same. They never
    # saw which, so it is no pick of theirs.
    pressed = True
    for release in chosen:
        conn.commit()
        try:
            ref = engine.grab(release, replace_existing=True, pressed=pressed, waits=True)
        except (GrabRefused, ReleaseGone) as exc:
            logger.info("swap: %s was not taken; the next copy is tried", release.name)
            # Once an indexer says a copy is gone, the ones after it keep to the usual limits.
            pressed = pressed and isinstance(exc, GrabRefused)
            continue
        except Evicted:
            return _close(conn, swap, "not_in_arr", _REMOVED)
        except EngineError as exc:
            logger.warning("swap: the grab could not be sent", exc_info=True)
            return _retry(conn, swap, _why_not_grabbed(exc))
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


def _why_not_grabbed(exc: EngineError) -> str:
    """What a person is told of a grab that could not be made."""
    # Imported where used: with downloads off no engine code is loaded.
    from mediaman.domain.engine import news_server
    from mediaman.domain.engine.grab.grabber import LibraryAsks, LibraryAway, LibraryWaking
    from mediaman.domain.engine.library import asking

    if isinstance(exc, LibraryWaking):
        return _DISK_WAKING
    if isinstance(exc, LibraryAsks):
        # Kept with the swap, so whoever opens the title reads it.
        return asking.viewer_words(exc.asks.folder)
    if isinstance(exc, LibraryAway):
        return _DISK_AWAY
    if isinstance(exc, TooManyGone):
        return _COPIES_GONE
    if isinstance(exc, PickNotServed):
        return NOT_HANDED_OVER
    return _HELD_UP if str(exc) == news_server.PROBLEM else _NO_SEARCH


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


def _retry_of(engine: Engine, key: TitleKey, failed: Event) -> QueueItem | None:
    """The engine's own download in the place of the failed one; None where there is none."""
    return next(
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
        item = _retry_of(engine, key, failed)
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
    item: QueueItem | None = None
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
            if end is not None and end.reason == ANOTHER_COPY:
                # Whether that one is in, or came to nothing, is for the next look to say.
                return _save(
                    conn, swap, step="looking", reason=_SAYS["looking"], release=None,
                    download_id=None,
                )  # fmt: skip
            if end is not None and end.reason == NO_ROOM_CAME:
                return _close_stopped(conn, swap, _NO_ROOM_CAME)
            if end is not None and end.kind is EventKind.FAILED and _out_of_tries(conn, swap):
                _cancel_retry(conn, engine, swap, key, end)
                return _give_up(conn, swap)
            if end is not None and end.kind is EventKind.FAILED and end.retrying:
                taken = _engine_retry(conn, engine, swap, key, ids, end)
                if taken is not None and taken.step == "looking":
                    return taken
                if taken is not None:
                    swap = taken
                    continue
            if (
                end is not None
                and end.kind is EventKind.CANCELLED
                and end.reason in (UNWANTED, STOPPED, DELETED_BY_HAND)
            ):
                return _close_stopped(conn, swap)
            if end is not None or item is None:
                cancelled = end is not None and end.kind is EventKind.CANCELLED
                said = _STOPPED if cancelled else _why_unused(conn, swap.download_id or "")
                return _retry(conn, swap, said or _DOWNLOAD_FAILED, release=None, download_id=None)
            if item.status is QueueStatus.IMPORTING and swap.step != "replacing":
                swap = _save(conn, swap, step="replacing", reason=_SAYS["replacing"])
            says = _SAYS["waits" if item.unfetched else "downloading"]
            if swap.step == "downloading" and swap.reason != says:
                swap = _save(conn, swap, reason=says)
        if now_utc() >= until:
            waits = item is not None and item.unfetched
            return _retry(conn, swap, _STILL_NO_ROOM if waits else _NOT_DOWN)
        _sleep(_DOWNLOAD_EVERY_S)


def _cancel_retry(
    conn: sqlite3.Connection, engine: Engine, swap: Swap, key: TitleKey, failed: Event
) -> None:
    """Stop what the engine fetches in the place of the swap's failed download."""
    if not failed.retrying:
        return
    try:
        item = _retry_of(engine, key, failed)
    except EngineError:
        logger.warning("swap: the engine's retry could not be read", exc_info=True)
        return
    if item is not None:
        _cancel(conn, engine, replace(swap, download_id=item.ref))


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
    file, replaced = None, False
    try:
        ids = engine.ids_of(key)
        file = _engine_file(engine, key, ids, _episode(swap, ids), None)
    except EngineError:
        logger.warning("swap: the new file could not be read", exc_info=True)
    folder = _plex_folder(swap, file) if file else None
    if file and folder:
        _scan(conn, secret_key, swap.section_id, folder)
        _wait_for_plex(conn, secret_key, swap, file)
    if file:
        try:
            tv = swap.service == "sonarr"
            replaced = _replaced(engine, key, ids, swap) if tv else _there(file.path)
        except EngineError:
            logger.warning("swap: the new file could not be read", exc_info=True)
    link = _release(conn, swap, replaced=replaced)
    return _save(
        conn,
        swap,
        step="done",
        reason=_SAYS["done"],
        done_count=swap.done_count + 1,
        release=None,
        download_id=None,
        old_file_id=file.id if file else None,
        # Kept with a link still held, to say where the old file goes.
        old_path=None if link else swap.old_path,
        command_id=None,
        mark_pending=pending,
        **link,
    )


def run(conn: sqlite3.Connection, secret_key: str, rating_key: str, *, follow: bool = True) -> None:
    """Carry the title's swap on as ``_carry`` does, and have Plex scan the folder of an old
    file it put back."""
    before = load(conn, rating_key)
    gone = before is not None and before.safety_link and not _there(before.old_path)
    _carry(conn, secret_key, rating_key, follow=follow)
    if gone and before is not None and before.old_path and _there(before.old_path):
        _scan(conn, secret_key, before.section_id, os.path.dirname(before.old_path))


def _carry(conn: sqlite3.Connection, secret_key: str, rating_key: str, *, follow: bool) -> None:
    """Carry the title's swap on as far as it goes now: from a look again, or from where it is;
    and mark the title where its mark is pending. Not *follow*: it stops at its download. Left
    as it is while downloads are off or the engine is starting, and while the rows kept from
    before it are not yet moved over to its ids."""
    swap = load(conn, rating_key)
    if swap is None:
        return
    over = swap.step in ("done", "limit", "not_in_arr")
    if over and not swap.mark_pending:
        return
    try:
        engine = current.engine()
    except EngineUnavailable:
        return
    if not engine_ready(conn):
        return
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


def give_back_held(conn: sqlite3.Connection) -> list[tuple[str | None, str]]:
    """For the re-key once no app will finish them: settle the link of each swap that holds one,
    as ``_hand_back`` does. Returns the library section and folder of each file put back."""
    back = []
    for row in conn.execute(_SELECT + " WHERE s.safety_link IS NOT NULL").fetchall():
        held = _from_row(row)
        gone = not _there(held.old_path)
        if changes := _hand_back(conn, held):
            _save(conn, held, **changes)
        if gone and held.old_path and _there(held.old_path):
            back.append((held.section_id, os.path.dirname(held.old_path)))
    return back


def scan_folders(
    conn: sqlite3.Connection, secret_key: str, folders: Sequence[tuple[str | None, str]]
) -> None:
    """Ask Plex to scan each folder, given with its library section."""
    for section_id, folder in folders:
        _scan(conn, secret_key, section_id, folder)


HeldWhy = Literal["newer", "waiting", "failed"]


def held_apart(conn: sqlite3.Connection) -> list[tuple[str, str, HeldWhy]]:
    """The name and safety link of each swap whose old file is only in the safety folder, its
    library name empty, and why it is there: a newer copy took its place; no one has tried to
    put it back, as its swap is unfinished; or putting it back failed."""
    held = []
    tried_all = engine_ready(conn)
    for row in conn.execute(_SELECT + " WHERE s.safety_link IS NOT NULL ORDER BY s.name"):
        swap = _from_row(row)
        if not swap.safety_link or not _there(swap.safety_link) or _there(swap.old_path):
            continue
        why: HeldWhy = "failed" if tried_all or swap.step not in _NOT_OVER else "waiting"
        if swap.old_path and _newer_copy(swap.old_path, _kind(swap), swap.pressed_at):
            why = "newer"
        held.append((swap.name, swap.safety_link, why))
    return held


def _let_go_of_spare_links(
    conn: sqlite3.Connection, running: set[str]
) -> list[tuple[str | None, str]]:
    """Settle the safety links no swap holds, as a restart between making one and noting it
    leaves, or a removal that failed: one whose library file is gone is put back in its place
    where the swap that made it still wants the old file, one that is that file still is
    removed, and any other, or one whose library file is not known, is left, and logged, for a
    person to look at. A hard link may be the last library copy of a file a seeding folder
    shares, so its other names say nothing. The links to the file of a swap in *running* are
    left, as it may be making one it has not noted as held yet. Returns the library section and
    folder of each file put back."""
    back = []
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
                if found := _settle_spare(conn, link, known.get(os.path.realpath(link)), roots):
                    back.append(found)
        except OSError:
            logger.warning("swap: the safety folder %s could not be read", folder, exc_info=True)
    gone = [(row["link"],) for row in made if not os.path.lexists(row["link"])]
    with conn:
        conn.executemany("DELETE FROM title_swap_links WHERE link = ?", gone)
    return back


def _settle_spare(
    conn: sqlite3.Connection, link: str, made: sqlite3.Row | None, roots: list[str]
) -> tuple[str | None, str] | None:
    """Settle one link no swap holds; the library section and folder where it was put back."""
    if made is None:
        logger.warning(
            "swap: %s is held by no swap and the library file it keeps is not known; it is left"
            " for a person to look at",
            link,
        )
        return None
    original = made["original"]
    if not os.path.lexists(original):
        return _settle_spare_of_gone(conn, link, original, load(conn, made["rating_key"]), roots)
    if os.path.samefile(link, original):
        if path_within_delete_roots(link, roots):
            _let_go(conn, link)
    else:
        logger.warning(
            "swap: %s is held by no swap and is not the file at %s now; it is left for a person"
            " to look at",
            link,
            original,
        )
    return None


def _settle_spare_of_gone(
    conn: sqlite3.Connection, link: str, original: str, owner: Swap | None, roots: list[str]
) -> tuple[str | None, str] | None:
    """A spare link whose library file is gone: removed where the swap replaced the file or
    mediaman deleted the title since the press, as the old file is not to come back; else put
    back, where the swap that made it is known."""
    if owner is None:
        logger.warning(
            "swap: %s is held by no swap and no swap is known to have made it; %s is not put"
            " back from it, and it is left for a person to look at",
            link,
            original,
        )
        return None
    if _deleted(conn, owner) or (
        owner.step == "done" and _replaced_now(conn, replace(owner, old_path=original))
    ):
        if path_within_delete_roots(link, roots):
            _let_go(conn, link)
    elif _put_back(conn, link, original, _kind(owner), owner.pressed_at):
        logger.warning("swap: %s was put back from %s, which no swap held", original, link)
        return owner.section_id, os.path.dirname(original)
    return None


def _replaced_now(conn: sqlite3.Connection, swap: Swap) -> bool:
    """Whether all the old file of a swap that is done holds is in place now."""
    if _kind(swap) == "movie":
        return True
    try:
        engine = current.engine()
        found = _engine_title(conn, engine, swap)
        return found is not None and _replaced(engine, *found, swap)
    except EngineError:
        logger.warning("swap: the download engine could not be read", exc_info=True)
        return False


def look_again(conn: sqlite3.Connection, secret_key: str) -> None:
    """The daily look: carry on, searching one title at a time, each swap that found no copy or
    could not finish, under the press already given, each one under way that nothing carries on
    since a restart, and each done one whose title is still to be marked. A swap with a copy
    coming is handed to a follower of its own, so that no download holds the look up. The
    safety links no swap holds are settled first, but for those of a swap that runs, which may
    be making one; none starts meanwhile. Nothing is done while downloads are off or the engine
    is starting, nor while the rows kept from before it are not yet moved over to its ids."""
    try:
        current.engine()
    except EngineUnavailable:
        return
    if not engine_ready(conn):
        logger.info("swap: the daily look waits until the swaps are moved over to the engine")
        return
    with _running_lock:
        back = _let_go_of_spare_links(conn, set(_running))
    scan_folders(conn, secret_key, back)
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
