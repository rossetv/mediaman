"""A title that has just arrived and whose file is gone again is simply not here.

Plex has nothing to list of it, so it would be told as nearly there for ever, and asking for it
again would be answered as done already. So it is let go of, as a press for it again would do,
and every page then says what the engine says. A disk that is away, silent or bare is no
deletion, and nothing that Plex lists is looked at.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Sequence

from mediaman.domain.downloads.notifications import close_stopped
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EpisodeRef,
    Event,
    TitleKey,
    TitleStatus,
)
from mediaman.domain.library import catalog
from mediaman.shared.time import now_utc
from mediaman.web.repository import watch_library as lib

logger = logging.getLogger(__name__)

# How often the disk of one title is asked, however often the list is built.
_AGAIN_S = 10.0
# A list is built while a page waits: a disk that answers does so far within this.
_WAIT_S = 0.5

_looked: dict[tuple[TitleKey, frozenset[EpisodeRef]], float] = {}


def reset() -> None:
    """Forget what was looked at lately."""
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


def let_go_lost(conn: sqlite3.Connection, engine: Engine, landed: Sequence[Event]) -> None:
    """Let go of what *landed* lately whose file is seen to be gone, and close the asks of what
    is then neither here nor to come, so that no mail says it is ready and it can be asked for
    anew."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine.live import lost
    from mediaman.domain.media_actions.requests import forget_asked

    now = time.monotonic()
    unlisted = _unlisted(conn, landed)
    states = engine.states(unlisted) if unlisted else {}
    for key, episodes in unlisted.items():
        # Only of what the engine still holds a file of can one be gone.
        state = states.get(key)
        if state is None or not (
            state.status is TitleStatus.IN_LIBRARY
            if key.kind == "movie"
            else any(season.with_file for season in state.seasons)
        ):
            continue
        if now - _looked.get((key, episodes), -_AGAIN_S) < _AGAIN_S:
            continue
        _looked[key, episodes] = now
        try:
            gone = lost.gone(conn, key, episodes, seconds=_WAIT_S)
        except EngineError:  # dropped meanwhile: it must not take the whole list with it
            continue
        if not gone:
            continue
        looked = lost.let_go(conn, key, [e for e in gone if e])
        if isinstance(looked, lost.Kept) or not looked.gone:
            continue
        logger.info("downloads.arrived_file_gone kind=%s tmdb=%s", key.kind, key.tmdb_id)
        seasons = {e.season for e in looked.gone if e}
        close_stopped(conn, engine, key, None, seasons or None)
        state = engine.states([key]).get(key)
        if state is None or state.status in (TitleStatus.IN_LIBRARY, TitleStatus.NOT_WANTED):
            with conn:
                conn.execute(
                    "UPDATE user_download_requests SET done_at = ?"
                    " WHERE media_type = ? AND tmdb_id = ? AND done_at IS NULL",
                    (now_utc().isoformat(), key.kind, key.tmdb_id),
                )
        forget_asked(key.kind, key.tmdb_id)
