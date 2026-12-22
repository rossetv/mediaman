"""Whether someone may be watching what an import is about to replace."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Collection
from datetime import datetime, timedelta

from mediaman.domain.eviction.playing import PlayingNow

Playing = Callable[[sqlite3.Connection], PlayingNow]

#: After a start nothing is replaced for so long: a restart ends what mediaman itself plays, and
#: a TV or a page takes a moment to go on with it.
COMING_BACK = timedelta(minutes=5)
#: How long nothing is replaced while Plex cannot say what plays: longer than any film runs, but
#: not for ever, as with a Plex that is away for good.
UNREADABLE = timedelta(hours=6)


class Watching:
    def __init__(self, read: Playing, clock: Callable[[], str]) -> None:
        self._read = read
        self._clock = clock
        self._began = self._now()
        self._unread_since: datetime | None = None

    def _now(self) -> datetime:
        return datetime.fromisoformat(self._clock())

    def may_watch(
        self,
        conn: sqlite3.Connection,
        title: sqlite3.Row,
        places: Collection[tuple[int, int]],
        paths: Collection[str],
    ) -> bool:
        """Whether someone watches one of the files at *paths*, or the film of the row *title*,
        or, of a show's, the episodes at *places* (season, number); or whether that cannot be
        told yet."""
        playing, now = self._read(conn), self._now()
        if _plays(conn, playing, title, places, paths):
            return True
        if playing.readable:
            self._unread_since = None
            return now - self._began < COMING_BACK
        if self._unread_since is None:
            self._unread_since = now
        return now - self._unread_since < UNREADABLE


def _plays(
    conn: sqlite3.Connection,
    playing: PlayingNow,
    title: sqlite3.Row,
    places: Collection[tuple[int, int]],
    paths: Collection[str],
) -> bool:
    marks = ", ".join("?" for _ in playing.media_ids)
    known = dict(title)
    ids = [(name, known[name]) for name in ("tmdb_id", "tvdb_id") if known.get(name)]
    for item in conn.execute(
        "SELECT media_type, tmdb_id, tvdb_id, season_number, file_path, episode_keys"
        f" FROM media_items WHERE id IN ({marks})",  # nosec B608
        tuple(playing.media_ids),
    ):
        film = item["media_type"] == "movie"
        same = film is not bool(places) and any(item[name] == value for name, value in ids)
        if film:
            if same or item["file_path"] in paths:
                return True
            continue
        listed = json.loads(item["episode_keys"] or "[]")
        on = [e for e in listed if str(e["key"]) in playing.keys]
        if any(e["path"] in paths for e in on):
            return True
        # One the library sync has not seen yet may be any of the season's.
        numbers = {e["number"] for e in on} or {n for _, n in places}
        if same and any((item["season_number"], n) in places for n in numbers):
            return True
    return False
