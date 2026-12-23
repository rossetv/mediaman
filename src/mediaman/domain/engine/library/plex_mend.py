"""Puts right in Plex the match of a film or show whose files are another title's.

Plex is asked by the ids of the title, never by its name, and a change counts only once Plex's own
ids of the item name the title; else the match it had is put back. What a person did in Plex
stands: Plex marks no match as a person's, so it is told by the match having changed since it was
last seen, which no scan or refresh of Plex's does by itself.
"""

from __future__ import annotations

import json
import logging
import posixpath
import sqlite3
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import requests
from plexapi.exceptions import PlexApiException

from mediaman.domain.engine.library import plex_match, plex_paths
from mediaman.platform.db import write_transaction
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.audit import log_audit

if TYPE_CHECKING:
    from mediaman.domain.library.metadata._plex_types import PlexMatched
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)

#: How long after the first, the second and every later try that failed the next one comes.
_WAITS = (timedelta(days=1), timedelta(days=7), timedelta(days=30))
_AT_ONCE = 3
#: Plex has the new match at once, and the ids of it a second or so later.
_LOOKS = 20


@dataclass
class _Note:
    """One wrong match, as it is kept from one run to the next."""

    kind: str
    title_id: int
    item: str
    media_id: str
    library: str
    their_id: int | None
    #: What it is called where it is said to be put right.
    theirs: str
    #: "waits" for the next try; "trying" from just before Plex is told until it is known what
    #: came of it; "done"; "left" for good.
    state: str = "waits"
    tries: int = 0
    due: str = ""
    #: The match Plex had, and the one it is to have: guid, name and year.
    was: list[str] | None = None
    right: list[str] | None = None


def mend(
    conn: sqlite3.Connection,
    connect: Callable[[], PlexClient | None],
    now: datetime,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Put a few wrong matches right. Plex is not connected to where there are none."""
    due = _due(conn, now)[:_AT_ONCE]
    if not due:
        return
    try:
        if (plex := connect()) is None:
            return
        for key, note in due:
            one = _Mend(conn, plex, now, sleep, key, note)
            try:
                one.run()
            except PlexApiException:
                logger.warning("Plex refused what was asked of a wrong match", exc_info=True)
                if note.state != "trying":
                    one.wait()
    except (requests.RequestException, SafeHTTPError):
        logger.warning("Plex did not answer about a wrong match; asked again at the next sync")


def _due(conn: sqlite3.Connection, now: datetime) -> list[tuple[str, _Note]]:
    """Those Plex was told of and nobody saw the end of, then those to try, the untried first."""
    notes = {key: _Note(**kept) for key, kept in plex_match.notes(conn).items()}
    due = {key: note for key, note in notes.items() if note.state == "trying"}
    fresh: dict[str, _Note] = {}
    for found in plex_match.mismatches(conn):
        note = notes.get(found.note)
        if note is None:
            if found.is_mended:
                fresh[found.note] = _Note(
                    kind=found.kind,
                    title_id=found.title_id,
                    item=found.item,
                    media_id=found.media_id,
                    library=found.library,
                    their_id=found.their_id,
                    theirs="another title of the same name"
                    if found.theirs == found.ours
                    else found.theirs,
                )
        elif note.state == "done" or (note.state == "waits" and note.due <= now.isoformat()):
            due[found.note] = note
    return [
        *((key, note) for key, note in due.items() if note.state == "trying"),
        *fresh.items(),
        *((key, note) for key, note in due.items() if note.state != "trying"),
    ]


class _Mend:
    def __init__(
        self,
        conn: sqlite3.Connection,
        plex: PlexClient,
        now: datetime,
        sleep: Callable[[float], None],
        key: str,
        note: _Note,
    ) -> None:
        self._conn, self._plex, self._now, self._sleep = conn, plex, now, sleep
        self._key, self._note = key, note
        table = "engine_movies" if note.kind == "movie" else "engine_series"
        self._title = conn.execute(
            f"SELECT * FROM {table} WHERE id = ?", (note.title_id,)
        ).fetchone()

    def run(self) -> None:
        note, live = self._note, self._plex.read_match(self._note.item)
        if live is None or self._title is None:
            self._forget()
        elif note.state == "trying":
            self._settle(live)
        elif self._is_ours(live):
            self._store(live)
        elif self._is_a_persons(live):
            self._keep("left")
        else:
            note.was = [live.guid, live.title, str(live.year or "")]
            note.right = self._candidate(live) if self._holds_only_ours(live) else None
            if note.right is None:
                self.wait()
                return
            self._count_try()
            self._keep("trying")
            self._plex.set_match(note.item, *note.right)
            self._settle(self._plex.read_match(note.item))

    def wait(self) -> None:
        self._count_try()
        self._keep("waits")

    def _is_ours(self, live: PlexMatched) -> bool:
        schemes = ("tmdb",) if self._note.kind == "movie" else ("tmdb", "tvdb")
        return any(
            f"{scheme}://{self._title[f'{scheme}_id']}" in live.ids
            for scheme in schemes
            if self._title[f"{scheme}_id"]
        )

    def _is_a_persons(self, live: PlexMatched) -> bool:
        """Whether a person had a hand in it: the match has changed since it was put right, first
        looked at or last synced, or its title was typed in Plex."""
        note = self._note
        if note.state == "done" or live.title_typed:
            return True
        if note.was is not None:
            return live.guid != note.was[0]
        return note.their_id is not None and f"tmdb://{note.their_id}" not in live.ids

    def _holds_only_ours(self, live: PlexMatched) -> bool:
        mapped = plex_paths.stored_mapper(self._conn)
        listed = {posixpath.normpath(mapped(self._note.library, path)) for path in live.files}
        ours = plex_match.files_of(
            self._conn, self._note.kind, "t.id = ?", self._note.title_id, proven=True
        )
        return bool(listed) and all(ours.get(path) for path in listed)

    def _candidate(self, live: PlexMatched) -> list[str] | None:
        """The one match Plex has for an id of the title, or that two of its ids share. None where
        the library has an item of that match: Plex would merge the two, which cannot be undone
        and forgets what was watched of a show."""
        title, kind = self._title, "movie" if self._note.kind == "movie" else "show"
        terms = [f"tmdb-{title['tmdb_id']}"]
        if kind == "show" and title["tvdb_id"]:
            terms.append(f"tvdb-{title['tvdb_id']}")
        if title["imdb_id"]:
            terms.append(title["imdb_id"])
        shared: dict[str, tuple[str, str]] = {}
        for term in terms:
            found = {
                guid: named
                for guid, named in self._plex.match_candidates(self._note.item, term).items()
                if guid.startswith(f"plex://{kind}/")
            }
            if len(found) > 1 and shared:
                found = {guid: found[guid] for guid in found.keys() & shared.keys()}
            if len(found) == 1:
                [(guid, named)] = found.items()
                if guid == live.guid or self._plex.has_match(self._note.library, guid):
                    return None
                return [guid, *named]
            shared = found or shared
        return None

    def _settle(self, live: PlexMatched | None) -> None:
        """See what came of the match Plex was told of; put the old one back if it is not ours."""
        note = self._note
        assert note.was is not None
        assert note.right is not None
        for _ in range(_LOOKS):
            if live is None or live.guid != note.right[0] or self._is_ours(live):
                break
            self._sleep(1)
            live = self._plex.read_match(note.item)
        if live is not None and live.guid == note.right[0]:
            if self._is_ours(live):
                self._done(live)
                return
            self._plex.set_match(note.item, *note.was)
            live = self._plex.read_match(note.item)
        if live is None:
            self._forget()
        elif live.guid == note.was[0]:
            self._keep("waits")
        elif live.guid != note.right[0]:
            self._keep("left")

    def _done(self, live: PlexMatched) -> None:
        note = self._note
        what = "film" if note.kind == "movie" else "show"
        how = "under" if note.theirs.startswith("another title") else "as"
        with write_transaction(self._conn):
            self._store(live)
            self._keep("done")
            log_audit(
                self._conn,
                note.media_id,
                "plex_match_mended",
                f"Plex had this {what} {how} {note.theirs}. Put right.",
            )

    def _store(self, live: PlexMatched) -> None:
        """Have the pages say so now, not after the next sync."""
        ids = dict(i.split("://", 1) for i in live.ids if "://" in i)
        with write_transaction(self._conn):
            self._conn.execute(
                "UPDATE media_items SET title = ?, year = ?, tmdb_id = ?, tvdb_id = ?,"
                " show_title = CASE WHEN show_title IS NULL THEN NULL ELSE ? END"
                " WHERE COALESCE(show_rating_key, id) = ?",
                (
                    live.title,
                    live.year,
                    ids.get("tmdb"),
                    ids.get("tvdb") if self._note.kind == "tv" else None,
                    live.title,
                    self._note.item,
                ),
            )

    def _count_try(self) -> None:
        note = self._note
        note.due = (self._now + _WAITS[min(note.tries, len(_WAITS) - 1)]).isoformat()
        note.tries += 1

    def _keep(self, state: str) -> None:
        self._note.state = state
        kept: dict[str, Any] = asdict(self._note)
        with write_transaction(self._conn):
            self._conn.execute(
                "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
                (self._key, json.dumps(kept)),
            )

    def _forget(self) -> None:
        with write_transaction(self._conn):
            self._conn.execute("DELETE FROM engine_meta WHERE key = ?", (self._key,))
