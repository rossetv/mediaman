"""Whether someone may be watching a file that an import is about to replace, or a move to take
away."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from mediaman.domain.engine import state
from mediaman.domain.engine.decide.whose import same_words
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.library.activity.sources import PlexSession

logger = logging.getLogger(__name__)

Playing = Callable[[sqlite3.Connection], PlayingNow]

#: After a start nothing is replaced for so long: a restart ends what mediaman itself plays, and
#: a TV or a page takes a moment to go on with it.
COMING_BACK = timedelta(minutes=5)
#: How long an import waits where nobody is seen to watch but someone may: Plex cannot say what
#: plays, or has it paused, or plays what the library does not list yet. Longer than any film runs.
IN_DOUBT = timedelta(hours=6)
# How long what plays is not read again: the files of one download are asked about in a row.
_KEPT = timedelta(seconds=5)

_Seen = Literal["watched", "in doubt", "nobody"]


@dataclass(frozen=True)
class Old:
    """What is to be replaced, or taken away."""

    #: The film's or the show's row.
    title: sqlite3.Row
    #: Every name it is known by.
    names: tuple[str, ...]
    #: The season and number of each episode; empty for a film.
    places: Collection[tuple[int, int]]
    #: Where the files are.
    paths: Collection[str]


class Watching:
    """Each wait is known by an id: that of the grab, unless *since* and *note* say where else it
    is kept since when there is a doubt."""

    def __init__(
        self,
        read: Playing,
        clock: Callable[[], str],
        *,
        since: Callable[[sqlite3.Connection, int], str | None] = state.doubted_since,
        note: Callable[[sqlite3.Connection, int, str | None], None] = state.doubt_since,
    ) -> None:
        self._read = read
        self._clock = clock
        self._since, self._note = since, note
        self._began = self._now()
        self._last: tuple[datetime, PlayingNow] | None = None
        # The waits of which it was said that they are over.
        self._told: set[int] = set()

    def _now(self) -> datetime:
        return datetime.fromisoformat(self._clock())

    def _playing(self, conn: sqlite3.Connection) -> PlayingNow:
        last = self._last
        if last is None or not timedelta(0) <= self._now() - last[0] < _KEPT:
            playing = self._read(conn)
            last = self._last = (self._now(), playing)
        return last[1]

    def is_told(self, conn: sqlite3.Connection) -> bool:
        """Whether Plex says what plays now."""
        return self._playing(conn).readable

    def is_watched(
        self, conn: sqlite3.Connection, wait: int, old: Old, *, at_last: bool
    ) -> bool | None:
        """Whether someone may be watching *old*, which the *wait* is for; None where Plex did not
        say. A doubt counts for ``IN_DOUBT`` from the first time in this wait, kept with it: it
        ends once someone is seen to watch or, asked *at_last*, just before the old
        file goes, nobody does."""
        playing, now = self._playing(conn), self._now()
        seen = _seen(conn, playing, old)
        if seen == "nobody" and (not playing.readable or now - self._began < COMING_BACK):
            seen = "in doubt"
        since = self._since(conn, wait)
        if seen != "in doubt":
            if since is not None and (seen == "watched" or at_last):
                self._note(conn, wait, None)
            return seen == "watched"
        if since is None:
            since = now.isoformat()
            self._note(conn, wait, since)
        if now - datetime.fromisoformat(since) < IN_DOUBT:
            return True if playing.readable else None
        if wait not in self._told:
            self._told.add(wait)
            logger.warning(
                "%s is replaced though someone may be watching it: Plex has it paused, or cannot"
                " say, for %s",
                old.title["title"],
                IN_DOUBT,
            )
        return False


def _seen(conn: sqlite3.Connection, playing: PlayingNow, old: Old) -> _Seen:
    known = dict(_listed(conn, playing, old))
    described = {session.rating_key for session in playing.sessions}
    seen: _Seen = "nobody"
    for key, session in (
        *((key, None) for key in playing.own),
        *((session.rating_key, session) for session in playing.sessions),
    ):
        if key in known:
            # Plex may have it under another title, or none, and the library sync an older path.
            may_be = known[key] or (session is not None and _is_its_file(session.path, old))
        elif session is None:
            may_be = key not in described
        else:
            may_be = _may_be(session, old)
        if may_be and key in known and not (session and session.paused):
            return "watched"
        if may_be:
            seen = "in doubt"
    return seen


def _listed(conn: sqlite3.Connection, playing: PlayingNow, old: Old) -> Iterator[tuple[str, bool]]:
    """Plex's key of each film and episode the library lists of the titles that play, with
    whether it is *old*."""
    marks = ", ".join("?" for _ in playing.media_ids)
    title = dict(old.title)
    ids = [(name, title[name]) for name in ("tmdb_id", "tvdb_id") if title.get(name)]
    for item in conn.execute(
        "SELECT id, media_type, tmdb_id, tvdb_id, season_number, file_path, episode_keys"
        f" FROM media_items WHERE id IN ({marks})",  # nosec B608
        tuple(playing.media_ids),
    ):
        film = item["media_type"] == "movie"
        same = film is not bool(old.places) and any(item[name] == value for name, value in ids)
        if film:
            yield str(item["id"]), same or _is_its_file(item["file_path"], old)
        for one in json.loads(item["episode_keys"] or "[]"):
            at = (item["season_number"], one["number"])
            yield str(one["key"]), _is_its_file(one["path"], old) or (same and at in old.places)


def _may_be(session: PlexSession, old: Old) -> bool:
    """Whether what a session plays, which the library does not list, may be *old*: its file
    tells, else its name, its year and its place."""
    if session.media and session.media != ("episode" if old.places else "movie"):
        return False
    if session.path:
        return _is_its_file(session.path, old)
    if session.name and not same_words([session.name], old.names):
        return False
    if old.places:
        at = (session.season, session.number)
        return None in at or at in old.places
    year = old.title["year"]
    return not (session.year and year) or abs(session.year - year) <= 1


def _is_its_file(path: str | None, old: Old) -> bool:
    """Whether *path* is of a file of *old*, by its name: Plex may see the library under another
    folder."""
    return bool(path) and _file_name(path or "") in map(_file_name, old.paths)


def _file_name(path: str) -> str:
    return unicodedata.normalize("NFC", re.split(r"[\\/]", path)[-1]).casefold()
