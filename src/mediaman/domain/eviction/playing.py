"""What is being played right now, on any player, for the evictor to leave alone."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from mediaman.domain.library.activity.sources import PlexActivity, PlexSession
from mediaman.domain.library.metadata.plex_stream import StreamManager, get_stream_manager
from mediaman.domain.tv.players import Players, get_players
from mediaman.platform.http import allowed_outbound_hosts
from mediaman.shared.settings_reader import get_string_setting

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PlayingNow:
    #: media_items ids (a movie, or the season an episode is in) that something plays.
    media_ids: frozenset[str]
    #: show_rating_key of every show with an episode playing: all its seasons are in use.
    show_keys: frozenset[str]
    #: False when Plex's sessions could not be read, so what plays there is not known.
    readable: bool
    #: The rating keys mediaman's own players play, and each session of Plex's.
    own: frozenset[str] = field(default=frozenset(), compare=False)
    sessions: tuple[PlexSession, ...] = field(default=(), compare=False)


def plex_sessions(conn: sqlite3.Connection, secret_key: str) -> list[PlexSession]:
    """What plays on Plex now; raises when Plex cannot say."""
    plex = PlexActivity(
        get_string_setting(conn, "plex_url"),
        get_string_setting(conn, "plex_token", secret_key=secret_key),
        allowed_hosts=allowed_outbound_hosts(conn),
    )
    return plex.sessions()


def _own_streams() -> StreamManager | None:
    try:
        return get_stream_manager()
    except RuntimeError:
        return None


def own_playing_keys(
    *, streams: StreamManager | None = None, players: Players | None = None
) -> set[str]:
    """The rating keys mediaman's web player and its TVs play now; *streams* and *players* are
    the process's own unless given."""
    streams = streams or _own_streams()
    keys = set((players or get_players()).playing_keys())
    if streams is not None:
        keys |= streams.playing_keys()
    return keys


def own_plays(
    *, streams: StreamManager | None = None, players: Players | None = None
) -> set[tuple[str, str]]:
    """Each user and rating key mediaman's web player and its TVs play now; *streams* and
    *players* are the process's own unless given."""
    streams = streams or _own_streams()
    items = set((players or get_players()).playing_items())
    if streams is not None:
        items |= streams.playing_items()
    return items


def playing_now(
    conn: sqlite3.Connection,
    read_sessions: Callable[[], Sequence[PlexSession]],
    *,
    streams: StreamManager | None = None,
    players: Players | None = None,
) -> PlayingNow:
    """What plays on mediaman's web player, on its TVs and, by *read_sessions*, on any Plex client.

    *streams* and *players* are the process's own unless given.
    """
    keys = own_playing_keys(streams=streams, players=players)
    own = frozenset(keys)
    sessions: tuple[PlexSession, ...] = ()
    show_keys: set[str] = set()
    readable = True
    try:
        sessions = tuple(read_sessions())
        for session in sessions:
            keys.update(k for k in (session.rating_key, session.season_key) if k)
            if session.show_key:
                show_keys.add(session.show_key)
    except Exception:
        logger.warning("Plex sessions could not be read; nothing is safe to evict", exc_info=True)
        readable = False

    media_ids: set[str] = set()
    if keys:
        marks = ",".join("?" * len(keys))
        rows = conn.execute(
            f"SELECT id, show_rating_key FROM media_items WHERE id IN ({marks})"  # nosec B608
            " OR EXISTS (SELECT 1 FROM json_each(media_items.episode_keys) e"
            f" WHERE CAST(json_extract(e.value, '$.key') AS TEXT) IN ({marks}))",
            (*keys, *keys),
        )
        for row in rows:
            media_ids.add(row["id"])
            if row["show_rating_key"]:
                show_keys.add(row["show_rating_key"])
    return PlayingNow(frozenset(media_ids), frozenset(show_keys), readable, own, sessions)
