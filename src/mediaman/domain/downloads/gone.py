"""A title that has just arrived and whose file is gone again is simply not here.

Plex has nothing to list of it, so it would be told as nearly there for ever, and asking for it
again would be answered as done already. So a job that runs behind lets go of it, as a press
for it again would, and every page then says what the engine says: nothing a page reads asks a
disk for this, or writes. What is let go is wanted by nobody until somebody asks for it again.
A disk that is away, silent or bare is no deletion, and nothing that Plex lists is looked at.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from mediaman.domain.downloads.notifications import close_stopped
from mediaman.domain.engine.api import (
    Engine,
    EngineUnavailable,
    EpisodeRef,
    Event,
    EventKind,
    TitleKey,
    TitleState,
    TitleStatus,
)
from mediaman.domain.engine.current import engine as running_engine
from mediaman.domain.library import catalog
from mediaman.shared.time import now_utc
from mediaman.web.repository import watch_library as lib

logger = logging.getLogger(__name__)

# How far back what has landed is looked at.
_LANDED_FOR = timedelta(days=7)
# How long a file must have been gone before it is let go: one that is being moved or replaced,
# or a share that hiccups, is back by the next look. A little under the minute between two
# looks, which are not a minute apart to the millisecond.
_APART_S = 55.0
# A title's whole folder that is missing may only be on a disk that is away, or be being moved
# or renamed by somebody: it must be missing at every look for this long, a little under half
# an hour for the same reason.
_FOLDER_APART_S = 30 * 60 - 5.0
# A title is looked at only within this of a run's start. One look waits some seconds at most,
# so a slow disk holds the eviction pass that follows for some ten seconds, not for every title.
_START_WITHIN_S = 7.0
_FOLDER_WAIT_S = 1.0


@dataclass(frozen=True)
class _Sighting:
    """A file found gone at every look from *since* on, with its title's folder there or not."""

    since: float
    folder: bool


# By title and episode (None for a film). A restart starts anew.
_seen: dict[tuple[TitleKey, EpisodeRef | None], _Sighting] = {}
# When each title was last looked at, so that what a run had no time for comes first next.
_looked: dict[TitleKey, float] = {}


def reset() -> None:
    """Forget what was found gone."""
    _seen.clear()
    _looked.clear()


def _unlisted(
    conn: sqlite3.Connection, landed: Sequence[Event]
) -> dict[TitleKey, frozenset[EpisodeRef]]:
    """Of what *landed*, what Plex does not list: a film with no episodes, a show with those."""
    # Imported here: what these modules read imports this one.
    from mediaman.domain.downloads.titles import _episode_keys
    from mediaman.web.routes.downloads_strip import library_title

    if not landed:
        return {}
    came: dict[TitleKey, set[EpisodeRef]] = {}
    names: dict[TitleKey, str] = {}
    for event in landed:
        came.setdefault(event.key, set()).update(event.episodes)
        names[event.key] = event.title
    libraries = lib.scanned_library_ids(conn)
    index = catalog.library_index(conn, None, libraries, lib.library_movies, lib.library_shows)
    held = {key: library_title(index, key.kind, key.tmdb_id, names[key]) for key in came}
    shows = [ref.partition("-")[2] for key, ref in held.items() if ref and key.kind == "tv"]
    listed = _episode_keys(conn, shows)
    found = {}
    for key, episodes in came.items():
        ref = held[key]
        if key.kind == "movie":
            if not ref:
                found[key] = frozenset[EpisodeRef]()
            continue
        show = (ref or "").partition("-")[2]
        if missing := {e for e in episodes if e.number not in listed.get((show, e.season), {})}:
            found[key] = frozenset(missing)
    return found


def _has_file(state: TitleState) -> bool:
    if state.key.kind == "movie":
        return state.status is TitleStatus.IN_LIBRARY
    return any(season.with_file for season in state.seasons)


def let_go_lost(conn: sqlite3.Connection) -> None:
    """Let go of what landed lately whose file has been found gone twice, a minute apart, on a
    disk that answered both times, or for half an hour where its title's folder is gone with it;
    and close the asks of what is then neither here nor to come, so that no mail says it is
    ready and it can be asked for anew."""
    try:
        engine = running_engine()
    except EngineUnavailable:
        return
    since = now_utc() - _LANDED_FOR
    unlisted = _unlisted(conn, engine.events(kinds={EventKind.IMPORTED}, since=since))
    states = engine.states(unlisted) if unlisted else {}
    # What this run does not find gone, for whatever reason, starts anew.
    before = dict(_seen)
    _seen.clear()
    until = time.monotonic() + _START_WITHIN_S
    for key, episodes in sorted(unlisted.items(), key=lambda found: _looked.get(found[0], 0.0)):
        state = states.get(key)
        # Only of what the engine still holds a file of can one be gone.
        if state is None or not _has_file(state):
            continue
        if time.monotonic() >= until:
            # Not looked at is not found back: it keeps what was seen of it.
            _seen.update({seen: at for seen, at in before.items() if seen[0] == key})
            continue
        _looked[key] = time.monotonic()
        try:
            _look(conn, engine, key, episodes, before)
        except Exception:  # rationale: a fault with one title must leave the others alone
            logger.exception("downloads.gone_look_failed kind=%s tmdb=%s", key.kind, key.tmdb_id)


def _folder_there(engine: Engine, key: TitleKey) -> bool:
    """Whether the title's own folder is there; False too while its disk does not say."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine.library import on_disk

    title = engine.title_for(key.kind, tmdb_id=key.tmdb_id)
    if title is None or not title.folder:
        return False
    answer = on_disk.look_at_all([title.folder], os.path.isdir, _FOLDER_WAIT_S)
    return bool(answer.get(title.folder))


def _look(
    conn: sqlite3.Connection,
    engine: Engine,
    key: TitleKey,
    episodes: frozenset[EpisodeRef],
    before: dict[tuple[TitleKey, EpisodeRef | None], _Sighting],
) -> None:
    """One look at the files of *key*, of *episodes* for a show."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.downloads.titles import forget_built
    from mediaman.domain.engine.live import lost
    from mediaman.domain.media_actions.requests import forget_asked

    gone = lost.gone(conn, key, episodes)
    if not gone:
        return
    folder = _folder_there(engine, key)
    now = time.monotonic()
    ripe = []
    for ref in gone:
        seen = before.get((key, ref))
        # A folder that has gone or come since starts the count anew.
        if seen is None or seen.folder != folder:
            seen = _Sighting(now, folder)
        _seen[key, ref] = seen
        if now - seen.since >= (_APART_S if folder else _FOLDER_APART_S):
            ripe.append(ref)
    if not ripe:
        return
    looked = lost.let_go(conn, key, [e for e in ripe if e])
    if isinstance(looked, lost.Kept) or not looked.gone:
        return
    logger.info("downloads.arrived_file_gone kind=%s tmdb=%s", key.kind, key.tmdb_id)
    for ref in looked.gone:
        _seen.pop((key, ref), None)
    close_stopped(conn, engine, key, None, {e.season for e in looked.gone if e} or None)
    state = engine.states([key]).get(key)
    if state is None or state.status in (TitleStatus.IN_LIBRARY, TitleStatus.NOT_WANTED):
        with conn:
            conn.execute(
                "UPDATE user_download_requests SET done_at = ?"
                " WHERE media_type = ? AND tmdb_id = ? AND done_at IS NULL",
                (now_utc().isoformat(), key.kind, key.tmdb_id),
            )
    forget_asked(key.kind, key.tmdb_id)
    forget_built()
