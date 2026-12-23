"""Puts right in Plex the match of a film or show whose files are another title's.

Plex is asked by the ids of the title, never by its name, and a change counts only once Plex's own
ids of the item name the title; else the match it had is put back. What a person did in Plex
stands: Plex marks no match as a person's, so it is told by the match having been right once, or
having changed since it was last seen, which no scan or refresh of Plex's does by itself.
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

from plexapi.exceptions import PlexApiException

from mediaman.domain.engine.library import plex_match, plex_paths
from mediaman.platform.db import write_transaction
from mediaman.shared.audit import log_audit

if TYPE_CHECKING:
    from mediaman.domain.library.metadata._plex_types import PlexMatched
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)

#: How long after the first, the second and every later try that failed the next one comes.
_WAITS = (timedelta(days=1), timedelta(days=7), timedelta(days=30))
_AT_ONCE = 3
#: How often one match is put back whose ids did not come, before it is given up.
_PUT_BACKS = 2
#: How long one run may take, with its waits for the ids of a new match: Plex has the match at
#: once, and those a second or so later.
_SECONDS = 60.0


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
    #: came of it; "left" for good, as is one put right or, with nothing else noted, seen right.
    state: str = "waits"
    tries: int = 0
    due: str = ""
    #: The match Plex had: guid, name and year; its ids; and the guid it is to have.
    was: list[str] | None = None
    had: list[str] | None = None
    right: str | None = None
    #: Whether Plex was seen to have that one, and mediaman has not put the old one back since.
    took: bool = False
    #: How often that one was put back; at once ``_PUT_BACKS`` where its ids contradict ours.
    put_back: int = 0
    #: The month a sync last found the item.
    seen: str = ""


def mend(
    conn: sqlite3.Connection,
    connect: Callable[[], PlexClient | None],
    now: datetime,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Put a few wrong matches right. Plex is not connected to where there are none."""
    _remember(conn, now)
    due = _due(conn, now)[:_AT_ONCE]
    if not due or (plex := connect()) is None:
        return
    until = clock() + _SECONDS
    for key, note in due:
        if clock() >= until:
            return
        one, began = _Mend(conn, plex, now, lambda: clock() < until, sleep, key, note), note.state
        try:
            one.run()
        except Exception:  # rationale: one title's trouble must not keep the others from their turn
            logger.warning("A wrong match in Plex could not be seen to", exc_info=True)
            if not plex.is_reachable():
                return
            # One Plex has just been told of is looked at again at the next sync.
            if note.state == began:
                one.wait(began)


def _remember(conn: sqlite3.Connection, now: datetime) -> None:
    """Leave for good each item the last sync found under its title's own ids, and drop the notes
    of those no sync has found for a year."""
    notes = plex_match.notes(conn)
    month, a_year_ago = f"{now:%Y-%m}", f"{now.year - 1}-{now:%m}"
    right = conn.execute(
        "SELECT 'movie', tmdb_id, m.id FROM media_items m JOIN engine_movies USING (tmdb_id)"
        " WHERE media_type = 'movie'"
        " UNION SELECT 'tv', tmdb_id, COALESCE(show_rating_key, m.id) FROM media_items m"
        " JOIN engine_series t USING (tmdb_id) WHERE media_type != 'movie'"
        " UNION SELECT 'tv', t.tmdb_id, COALESCE(show_rating_key, m.id) FROM media_items m"
        " JOIN engine_series t USING (tvdb_id) WHERE media_type != 'movie'"
    )
    new: dict[str, dict[str, Any]] = {}
    for kind, tmdb_id, item in right:
        key = f"{plex_match.NOTE_PREFIX}{kind}:{tmdb_id}:{item}"
        if key not in notes or notes[key]["state"] == "waits":
            new[key] = {"state": "left", "item": item}
    listed = {
        row[0] for row in conn.execute("SELECT COALESCE(show_rating_key, id) FROM media_items")
    }
    for key, note in (notes | new).items():
        if note["item"] in listed and note.get("seen") != month:
            new[key] = {**note, "seen": month}
    gone = [
        (key,) for key, note in (notes | new).items() if (note.get("seen") or month) < a_year_ago
    ]
    if new or gone:
        with write_transaction(conn):
            conn.executemany(
                "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
                [(key, json.dumps(note)) for key, note in new.items()],
            )
            conn.executemany("DELETE FROM engine_meta WHERE key = ?", gone)


def _due(conn: sqlite3.Connection, now: datetime) -> list[tuple[str, _Note]]:
    """Those Plex was told of and nobody saw the end of, then those to try, the untried first."""
    notes = plex_match.notes(conn)
    due = {key: _Note(**kept) for key, kept in notes.items() if kept["state"] == "trying"}
    for found in plex_match.mismatches(conn):
        kept = notes.get(found.note)
        if kept is None:
            if found.is_mended:
                due[found.note] = _Note(
                    kind=found.kind,
                    title_id=found.title_id,
                    item=found.item,
                    media_id=found.media_id,
                    library=found.library,
                    their_id=found.their_id,
                    theirs="another title of the same name"
                    if found.theirs == found.ours
                    else found.theirs,
                    seen=f"{now:%Y-%m}",
                )
        elif kept["state"] != "left":
            due[found.note] = _Note(**kept)
    ordered = sorted(due.items(), key=lambda one: (one[1].state != "trying", one[0] in notes))
    return [(key, note) for key, note in ordered if note.due <= now.isoformat()]


class _Mend:
    def __init__(
        self,
        conn: sqlite3.Connection,
        plex: PlexClient,
        now: datetime,
        has_time: Callable[[], bool],
        sleep: Callable[[float], None],
        key: str,
        note: _Note,
    ) -> None:
        self._conn, self._plex, self._now, self._sleep = conn, plex, now, sleep
        self._has_time, self._key, self._note = has_time, key, note
        table = "engine_movies" if note.kind == "movie" else "engine_series"
        self._title = conn.execute(
            f"SELECT * FROM {table} WHERE id = ?", (note.title_id,)
        ).fetchone()
        ids = dict(self._title or {})
        #: The title's own ids as Plex writes them, by source.
        self._ids = {s: f"{s}://{i}" for s in ("tmdb", "tvdb", "imdb") if (i := ids.get(f"{s}_id"))}

    def run(self) -> None:
        note, live = self._note, self._plex.read_match(self._note.item)
        if live is None or self._title is None:
            self._forget()
        elif note.state == "trying":
            self._settle(live)
        elif self._is_ours(live):
            self._store(live)
            self._keep("left")
        elif not live.ids:
            self.wait()
        elif self._is_a_persons(live):
            self._keep("left")
        else:
            right = self._candidate(live) if self._holds_only_ours(live) else None
            # A person's change of a moment ago shows by the ids that come after it.
            self._sleep(2)
            again = self._plex.read_match(note.item)
            if again is None:
                return
            if again.guid != live.guid:
                self._keep("left")
                return
            if not again.ids:
                return
            if again.ids != live.ids:
                self._keep("left")
                return
            note.was = [live.guid, live.title, str(live.year or "")]
            # Nothing slow from this look for a merge to the write: Plex may match another any time.
            if right is None or self._is_anothers(right[0]) or self._is_anothers(live.guid):
                self.wait()
            elif again == live:
                if note.right != right[0]:
                    note.right, note.put_back = right[0], 0
                note.had, note.due = sorted(live.ids), ""
                # Noted before the write: its answer may be lost.
                note.took = True
                self._keep("trying")
                try:
                    self._plex.set_match(note.item, *right)
                except PlexApiException as error:
                    if str(error).startswith("(4"):
                        note.took = False
                        self._keep("trying")
                    raise
                self._settle(self._plex.read_match(note.item), just_told=True)

    def wait(self, state: str = "waits") -> None:
        note = self._note
        note.due = (self._now + _WAITS[min(note.tries, len(_WAITS) - 1)]).isoformat()
        note.tries += 1
        self._keep(state)

    def _is_ours(self, live: PlexMatched) -> bool:
        return any(self._ids.get(source) in live.ids for source in ("tmdb", "tvdb"))

    def _confirms(self, live: PlexMatched) -> bool | None:
        """Whether the ids of a new match name the title, with none that says otherwise; None
        while they are those of the old one, or no TMDB id is among them."""
        known = {i.split("://", 1)[0] for i in live.ids}
        if sorted(live.ids) == self._note.had or "tmdb" not in known:
            return None
        return all(own in live.ids for source, own in self._ids.items() if source in known)

    def _is_a_persons(self, live: PlexMatched) -> bool:
        """Whether a person had a hand in it: the match has changed since it was first looked at or
        last synced, or its title was typed in Plex."""
        note = self._note
        if live.title_typed:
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
        """The one match Plex has for an id of the title, or that two of its ids share; a TVDB id
        only narrows down what the TMDB id led to. None where that is the one it has."""
        title, kind = self._title, "movie" if self._note.kind == "movie" else "show"
        terms = [f"tmdb-{title['tmdb_id']}"]
        if kind == "show" and title["tvdb_id"]:
            terms.append(f"tvdb-{title['tvdb_id']}")
        if title["imdb_id"]:
            terms.append(title["imdb_id"])
        shared: dict[str, tuple[str, str]] = {}
        for term in terms:
            if term.startswith("tvdb-") and not shared:
                continue
            found = {
                guid: named
                for guid, named in self._plex.match_candidates(self._note.item, term).items()
                if guid.startswith(f"plex://{kind}/")
            }
            if shared:
                found = {guid: found[guid] for guid in found.keys() & shared.keys()}
            if len(found) == 1:
                [(guid, named)] = found.items()
                if guid == live.guid:
                    return None
                return [guid, *named]
            shared = found or shared
        return None

    def _is_anothers(self, guid: str) -> bool:
        """Plex merges two items of one match, which cannot be undone and forgets what was watched
        of a show; so neither the new match nor the one to put back may be another's."""
        return self._plex.has_match(self._note.library, guid, but=self._note.item)

    def _settle(self, live: PlexMatched | None, *, just_told: bool = False) -> None:
        """See what came of the match Plex was told of; put the old one back if it is not ours."""
        note = self._note
        assert note.was is not None
        while live is not None and live.guid == note.right:
            if not note.took:
                note.took = True
                self._keep("trying")
            confirmed = self._confirms(live)
            if confirmed:
                self._done(live)
                return
            if confirmed is None and self._has_time():
                self._sleep(1)
                live = self._plex.read_match(note.item)
                continue
            if confirmed is None and just_told:
                return  # the next run judges it by the ids it has by then
            if self._is_anothers(note.was[0]):
                logger.warning("Plex item %s stays: another item has its old match", note.item)
                self._keep("left")
                return
            note.put_back = _PUT_BACKS if confirmed is False else note.put_back + 1
            note.took = False
            self._keep("trying")
            self._plex.set_match(note.item, *note.was)
            live = self._plex.read_match(note.item)
            break
        if live is None:
            self._forget()
        elif live.guid == note.was[0] and (note.took or note.put_back >= _PUT_BACKS):
            logger.warning("Plex item %s has its old match back; not tried again", note.item)
            self._keep("left")
        elif live.guid == note.was[0]:
            self.wait()
        elif live.guid == note.right:
            self.wait("trying")
        else:
            self._keep("left")

    def _done(self, live: PlexMatched) -> None:
        note = self._note
        what = "film" if note.kind == "movie" else "show"
        how = "under" if note.theirs.startswith("another title") else "as"
        with write_transaction(self._conn):
            self._store(live)
            self._keep("left")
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
                "UPDATE media_items SET title = :title, year = :year, tmdb_id = :tmdb,"
                " tvdb_id = :tvdb, last_tmdb_id = :tmdb, last_tvdb_id = :tvdb,"
                " show_title = CASE WHEN show_title IS NULL THEN NULL ELSE :title END"
                " WHERE COALESCE(show_rating_key, id) = :item",
                {
                    "title": live.title,
                    "year": live.year,
                    "tmdb": ids.get("tmdb"),
                    "tvdb": ids.get("tvdb") if self._note.kind == "tv" else None,
                    "item": self._note.item,
                },
            )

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
