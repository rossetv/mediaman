"""Whether the episode Plex would play after one is really the one that follows it.

Plex passes over what it does not have, so the engine's list of the show's episodes says what
lies between. Where the engine and Plex may number the show differently, nothing is said.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import timedelta
from enum import Enum
from typing import Final

from mediaman.domain.engine import current as current_engine
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EpisodeRef,
    QueueStatus,
    Title,
    TitleKey,
)
from mediaman.domain.engine.gate import engine_mode
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

_COMING = (QueueStatus.QUEUED, QueueStatus.DOWNLOADING, QueueStatus.IMPORTING)
#: How long Plex may take to list a file the library has been given.
_PLEX_LISTS_WITHIN = timedelta(days=1)


class NotKnown(Enum):
    """Whether an episode is missing cannot be told now, and may be later."""

    NOT_KNOWN = "not known"


NOT_KNOWN: Final = NotKnown.NOT_KNOWN


def show_title(conn: sqlite3.Connection, engine: Engine, show_key: str) -> Title | None:
    """The engine's title of the show Plex knows as *show_key*; None where it tracks none."""
    row = conn.execute(
        "SELECT tmdb_id, tvdb_id, file_path FROM media_items WHERE show_rating_key = ?"
        " ORDER BY season_number LIMIT 1",
        (show_key,),
    ).fetchone()
    if row is None:
        return None
    return engine.title_for(
        "tv", tmdb_id=row["tmdb_id"], tvdb_id=row["tvdb_id"], path=row["file_path"] or None
    )


def still_fetched(conn: sqlite3.Connection, show_key: str) -> set[int]:
    """The numbers of the seasons of the show Plex knows as *show_key* that more is still fetched
    of, which deleting one ends; none where the engine cannot say."""
    if engine_mode() != "on":
        return set()
    try:
        engine = current_engine.engine()
        title = show_title(conn, engine, show_key)
        state = engine.states([title.key]).get(title.key) if title else None
    except (EngineError, sqlite3.Error) as exc:
        logger.info("following: not known what is still fetched: %s", type(exc).__name__)
        return set()
    # One with no episode listed yet has them all to come; one stopped by hand is not fetched.
    return {
        s.number
        for s in (state.seasons if state else ())
        if s.wanted and (not s.episodes or s.episodes > s.with_file + s.stopped or s.sought > 0)
    }


def missing_after(
    conn: sqlite3.Connection,
    show_key: str,
    season: int | None,
    episode: int | None,
    following: tuple[int | None, int] | None,
) -> str | NotKnown | None:
    """What to say of the first aired episode after *season* and *episode* that Plex does not
    have; None where *following*, the season and number of what Plex plays next (None: nothing),
    passes over none, or that cannot be told; ``NOT_KNOWN`` where the engine or the database
    cannot say just now."""
    if not season or episode is None:
        return None
    here = EpisodeRef(season, episode)
    after = None
    if following is not None:
        if following[0] is None:
            return None
        after = EpisodeRef(following[0], following[1])
    if engine_mode() != "on":
        return None
    try:
        engine = current_engine.engine()
        title = show_title(conn, engine, show_key)
        if title is None:
            return None
        found = _first_missing(engine, title.key, here, after)
    except (EngineError, LookupError, sqlite3.Error) as exc:
        logger.info("following: not known what follows: %s", type(exc).__name__)
        return NOT_KNOWN
    if found is None:
        return None
    ref, coming = found
    name = f"Episode {ref.number}"
    if ref.season != season:
        name = f"Season {ref.season}, episode {ref.number}"
    return f"{name} is on its way." if coming else f"{name} isn’t here."


def _first_missing(
    engine: Engine, key: TitleKey, here: EpisodeRef, after: EpisodeRef | None
) -> tuple[EpisodeRef, bool] | None:
    """The first episode between *here* and *after* that has aired and Plex does not have, and
    whether it is on its way."""
    listed = {e.episode: e for e in engine.episodes(key) if e.episode.season > 0}
    # Both of Plex's must be files of these numbers here too: a show numbered otherwise there
    # would seem to have gaps it has not.
    if any(ref not in listed or not listed[ref].has_file for ref in (here, after) if ref):
        return None
    coming = {
        ref
        for item in engine.queue()
        if item.key == key and item.status in _COMING
        for ref in item.episodes
    }
    today = now_utc().date()
    for ref in sorted(listed):
        if ref <= here or (after is not None and ref >= after):
            continue
        found = listed[ref]
        if found.has_file:
            files = [f for f in engine.files_of(key, ref.season) if ref in f.episodes]
            # One file for two episodes, which Plex may list as one of them.
            if any(here in f.episodes or after in f.episodes for f in files):
                continue
            # One Plex has had time to list, and does not, is not coming.
            since = now_utc() - _PLEX_LISTS_WITHIN
            return ref, ref in coming or any(f.imported_at > since for f in files)
        if ref in coming:
            return ref, True
        if found.air_date is not None and found.air_date < today:
            return ref, False
    return None
