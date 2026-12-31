"""What the download engine has of each title, as Watch reads it.

Built fresh for each page while the engine is on: the engine answers from memory and its own
database, so nothing is held here past the page.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING

from mediaman.domain.downloads import requested
from mediaman.domain.downloads.space import Space
from mediaman.domain.engine.api import (
    NO_ROOM,
    Engine,
    EngineError,
    QueueItem,
    QueueStatus,
    SeasonState,
    Title,
    TitleKey,
    TitleState,
    TitleStatus,
)
from mediaman.domain.library.seasons import SeasonState as PageSeasonState
from mediaman.domain.library.seasons import ShowSeasons, Status, is_still_to_air
from mediaman.platform.db import get_db
from mediaman.shared.settings_reader import plex_is_configured
from mediaman.shared.title_states import (
    ACTION_DOWNLOADING,
    ACTION_QUEUED,
    most_telling,
    unplayed_words,
)

from ._view import DownloadView

if TYPE_CHECKING:
    from mediaman.domain.downloads.card_words import Says


def season_held(season: SeasonState) -> bool:
    """Whether every episode there should be of the season by now is there: of a wanted
    season each aired one, of one not wanted every episode. Not where some were stopped."""
    if season.with_file <= 0 or season.stopped:
        return False
    return season.missing == 0 if season.wanted else season.with_file >= season.episodes


def ready_note(found: TitleState, season_number: int | None) -> str | None:
    """Whether the title, or its season *season_number*, is ready for whoever asked for it: None
    when not; else what to say with it: how many episodes are ready, and how many are still
    missing; "" where there is nothing to add. What the ready mail and the emailed link's status
    page go by."""
    return _there(found, season_number)


def _asked_of(found: TitleState, season_number: int | None) -> list[SeasonState]:
    """The seasons an ask is of: the one named, else every one but Specials, which are no part of
    a show asked for whole."""
    if season_number is None:
        return [s for s in found.seasons if s.number]
    return [s for s in found.seasons if s.number == season_number]


def whole_status(found: TitleState, asked: Iterable[int] | None = None) -> TitleStatus:
    """*found*'s status for an ask of the *asked* seasons, None for the title whole: a show is
    not partly here for lacking only Specials, unless they are what was asked for."""
    if found.status is not TitleStatus.PARTIAL or 0 in (asked or ()):
        return found.status
    counted = [s for s in _asked_of(found, None) if s.wanted]
    # With no other season wanted, the Specials are what was asked for.
    if not counted or any(s.missing for s in counted):
        return found.status
    return TitleStatus.IN_LIBRARY


def _there(found: TitleState, season_number: int | None) -> str | None:
    seasons = _asked_of(found, season_number)
    if season_number is not None and seasons and not (seasons[0].wanted or seasons[0].evicted):
        # Switched off, as giving up on it does: what is here is all that is coming.
        season = seasons[0]
        return _how_many(season.with_file, season.aired) if season.with_file else None
    stopped = sum(s.stopped for s in seasons)
    # Of a whole show, a season switched off is not counted: it may never have been asked for.
    aired = sum(s.aired for s in seasons if s.wanted)
    if 0 < stopped < aired and not any(s.missing for s in seasons):
        return _how_many(aired - stopped, aired)
    if season_number is None:
        # The status counts wanted Specials too, so one missing must not hold the show back.
        due = [s for s in seasons if s.wanted and s.aired]
        done = bool(due) and all(map(season_held, due))
        there = done or found.status is TitleStatus.IN_LIBRARY
    else:
        there = bool(seasons) and season_held(seasons[0])
    return "" if there else None


def _how_many(here: int, aired: int) -> str:
    if here >= aired:
        return ""
    return f"{here} of {aired} episodes {'is' if here == 1 else 'are'} ready"


#: How long a title's own page waits for a disk, and all the looks of a page of cards take.
_PAGE_SECONDS, _CARD_SECONDS = 2.0, 1.0


def _files_there(files: list[str]) -> set[str]:
    """Those of *files* that are there. Raises OSError where the disk cannot say."""
    there = set()
    for path in files:
        try:
            if stat.S_ISREG(os.stat(path).st_mode):
                there.add(path)
        except (FileNotFoundError, NotADirectoryError):
            pass
    return there


def why_unplayed(
    conn: sqlite3.Connection,
    kind: str,
    tmdb_id: int,
    files: list[str],
    *,
    seconds: float = _PAGE_SECONDS,
) -> dict[str, str]:
    """Why Plex plays none of *files*, one or more of the title's (``movie`` or ``tv``), by path:
    ``unset`` (no Plex), ``away`` (its disk), ``lost`` (the file), ``unlisted`` (not listed yet)
    or ``unknown``: the disk gave no answer in *seconds*; with none left it is not asked."""
    if not plex_is_configured(conn):
        return dict.fromkeys(files, "unset")
    # Imported where used: an app that starts with downloads off loads no engine code.
    from mediaman.domain.engine.library import on_disk, presence

    table = "engine_movies" if kind == "movie" else "engine_series"
    # rationale: the table name is one of the two constants above; the id is a parameter
    row = conn.execute(
        f"SELECT r.path FROM {table} t JOIN engine_root_folders r"  # nosec B608
        " ON r.id = t.root_folder_id WHERE t.tmdb_id = ?",
        (tmdb_id,),
    ).fetchone()
    home = None if row is None else row["path"]
    roots = [r["path"] for r in conn.execute("SELECT path FROM engine_root_folders")]
    # By the library folder each file is in, which need not be the title's own.
    held: dict[str | None, list[str]] = {}
    for path in files:
        above = (r for r in roots if path.startswith(r.rstrip("/") + "/"))
        held.setdefault(max(above, key=len, default=home), []).append(path)
    asked = {os.path.dirname(paths[0]): (root, paths) for root, paths in held.items()}

    def read(folder: str) -> tuple[set[str], presence.Look | None]:
        # The library folder is looked at in the same read, so that both take one wait.
        root, paths = asked[folder]
        there = _files_there(paths)
        if root is None or len(there) == len(paths):
            return there, None
        return there, presence.look(root)

    got = on_disk.look_at_all(list(asked), read, seconds=seconds) if seconds > 0 else {}
    why: dict[str, str] = {}
    for folder, (root, paths) in asked.items():
        answer = got.get(folder)
        if answer is None:
            why |= dict.fromkeys(paths, "unknown")
            continue
        seen, library = answer
        unseen = "lost"
        if root is not None and library is not None and presence.is_away(conn, root, library):
            unseen = "away"
        why |= {path: "unlisted" if path in seen else unseen for path in paths}
    return why


def why_title_unplayed(
    conn: sqlite3.Connection,
    kind: str,
    tmdb_id: int,
    files: list[str],
    *,
    seconds: float = _PAGE_SECONDS,
) -> str:
    """``why_unplayed`` of the title as a whole: ``unlisted`` where any file of it is seen."""
    found = set(why_unplayed(conn, kind, tmdb_id, files, seconds=seconds).values())
    return next(why for why in ("unlisted", "away", "unknown", "lost", "unset") if why in found)


def _key(kind: str, tmdb_id: int) -> TitleKey:
    return TitleKey("movie" if kind == "movie" else "tv", tmdb_id)


@dataclass(frozen=True, slots=True, kw_only=True)
class EngineView(DownloadView):
    """A ``DownloadView`` that answers from the engine."""

    engine: Engine
    _states: dict[TitleKey, TitleState | None] = field(default_factory=dict)
    _queue: list[tuple[QueueItem, ...]] = field(default_factory=list)
    _by_title: dict[TitleKey, list[QueueItem]] = field(default_factory=dict)
    # The kinds ("movie", "tv") a read of the engine failed for: a title missing then may still
    # be tracked.
    _unread: set[str] = field(default_factory=set)
    _space: list[Space] = field(default_factory=list)
    _said: list[dict[str, Says]] = field(default_factory=list)
    _wrong: list[set[tuple[str, int]]] = field(default_factory=list)
    # The time each look at a disk for a card took: a page's cards share ``_CARD_SECONDS``.
    _looked: list[float] = field(default_factory=list)
    # The titles nothing of which can be played as their disk is away, read once.
    _away: list[set[tuple[str, int]]] = field(default_factory=list)

    def answers_for(self, kind: str) -> bool:
        """Whether the engine answered for titles of *kind*. Before anything was read, it is
        asked once, so that an engine already down is not taken for one with nothing to say."""
        if not (self._states or self._queue or self._unread):
            self.queue()
        return _key(kind, 0).kind not in self._unread

    def prime(self, keys: Iterable[tuple[str, int]]) -> None:
        """Read the state of every title of *keys* ((kind, TMDB id)) in one ask."""
        wanted = {_key(kind, tmdb_id) for kind, tmdb_id in keys} - self._states.keys()
        if not wanted:
            return
        try:
            found = self.engine.states(wanted)
        except (EngineError, sqlite3.Error):
            self._unread.update(key.kind for key in wanted)
            found = {}
        for key in wanted:
            self._states[key] = found.get(key)

    def title_state(self, kind: str, tmdb_id: int) -> TitleState | None:
        """The engine's state of the title; None for one it does not track."""
        key = _key(kind, tmdb_id)
        if key not in self._states:
            self.prime([(key.kind, tmdb_id)])
        return self._states[key]

    def queue(self) -> tuple[QueueItem, ...]:
        """The engine's queue, read once for this view."""
        if not self._queue:
            try:
                self._queue.append(self.engine.queue())
            except (EngineError, sqlite3.Error):
                self._unread.update(("movie", "tv"))
                self._queue.append(())
            for item in self._queue[0]:
                self._by_title.setdefault(item.key, []).append(item)
        return self._queue[0]

    def _items(self, kind: str, tmdb_id: int) -> list[QueueItem]:
        self.queue()
        return self._by_title.get(_key(kind, tmdb_id), [])

    def state(self, kind: str, tmdb_id: int) -> tuple[str | None, int | None]:
        found = self.title_state(kind, tmdb_id)
        if found is None or found.status is TitleStatus.NOT_WANTED:
            return None, None
        whole = whole_status(found)
        if whole is not found.status:
            # Only here does it turn on them whether an open request names the Specials.
            asked = requested.seasons_asked_for(get_db(), tmdb_id, frozenset(), None)
            whole = whole_status(found, asked)
        status: str = whole.value
        if found.status in (TitleStatus.DOWNLOADING, TitleStatus.NEEDS_ATTENTION):
            # The engine's word says only that there are downloads: they say how they stand.
            live = [
                self._told(i)
                for i in self._items(kind, tmdb_id)
                if i.status is not QueueStatus.SEARCHING
            ]
            if live:
                status = most_telling(live)
        if status not in (ACTION_QUEUED, ACTION_DOWNLOADING):
            return status, None
        return status, found.progress or 0

    def says(self, kind: str, tmdb_id: int, *, listed: bool = False) -> Says | None:
        found = self.title_state(kind, tmdb_id)
        if found is None:
            return None
        if not self._said:
            # Imported here: what that module reads imports this one.
            from mediaman.domain.downloads import card_words

            self._said.append(card_words.of_titles(get_db()))
        key = _key(kind, tmdb_id)
        said = self._said[0].get(f"{key.kind}-{key.tmdb_id}")
        # Plex lists it all the same, and pressing Play there leads nowhere.
        if listed and (said is None or said.get("arriving")) and self._is_away(key):
            return {
                "text": unplayed_words("away", key.kind),
                "icon": "i-circle-exclamation",
                "arriving": False,
            }
        if found.status not in (TitleStatus.IN_LIBRARY, TitleStatus.PARTIAL):
            return said
        # ``arriving`` keeps both off the card of a title the library lists.
        wrong = self._taken_for_another(key)
        if wrong or said is None:
            # A card Plex can play says nothing of this, and no disk is looked at for it.
            if listed:
                return None
            why = "misfiled" if wrong else self._why_unplayed(key)
            return {
                "text": unplayed_words(why, key.kind) if why else "Can’t play yet",
                "icon": "i-circle-exclamation",
                "arriving": True,
            }
        return said

    def _is_away(self, key: TitleKey) -> bool:
        if not self._away:
            # Imported where used: an app that starts with downloads off loads no engine code.
            from mediaman.domain.engine.live import lost

            self._away.append(lost.away_titles(get_db()))
        return (key.kind, key.tmdb_id) in self._away[0]

    def _why_unplayed(self, key: TitleKey) -> str | None:
        """``why_title_unplayed`` of the title's files; None where the engine names none."""
        try:
            files = [f.path for f in self.engine.files_of(key)]
        except (EngineError, sqlite3.Error):
            return None
        if not files:
            return None
        began = time.monotonic()
        left = _CARD_SECONDS - sum(self._looked)
        why = why_title_unplayed(get_db(), key.kind, key.tmdb_id, files, seconds=left)
        self._looked.append(time.monotonic() - began)
        return why

    def _taken_for_another(self, key: TitleKey) -> bool:
        """Whether Plex lists a file of the title as another's."""
        if not self._wrong:
            # Imported where used: an app that starts with downloads off loads no engine code.
            from mediaman.domain.engine.library import plex_match

            found = plex_match.mismatches(get_db())
            self._wrong.append({(m.kind, m.tmdb_id) for m in found})
        return (key.kind, key.tmdb_id) in self._wrong[0]

    def _waits_for_room(self, item: QueueItem) -> bool:
        """Whether *item* is held for want of room that is on its way: it is then told as
        waiting for space, as the Downloads list tells it."""
        if item.status is not QueueStatus.NEEDS_ATTENTION or item.attention != NO_ROOM:
            return False
        if not self._space:
            self._space.append(Space(get_db(), self.engine))
        return self._space[0].waits(item.key, item.ref)

    def waits_its_turn(self, kind: str, tmdb_id: int) -> bool:
        items = [i for i in self._items(kind, tmdb_id) if i.status is not QueueStatus.SEARCHING]
        return bool(items) and all(i.status is QueueStatus.QUEUED for i in items)

    def brought(self, kind: str, tmdb_id: int, season: int | None = None) -> Status | None:
        """What the queue brings of the title, or of its season, by the most telling of its
        items; ``asked`` where a copy is only looked for, None where nothing is on its way."""
        items = [
            i
            for i in self._items(kind, tmdb_id)
            if season is None or any(e.season == season for e in i.episodes)
        ]
        found = [self._told(item) for item in items]
        return most_telling(found) if found else None

    def looks_now(self, kind: str, tmdb_id: int, season: int | None = None) -> bool:
        """Whether a search of the title, or of its season, runs now or a person has just asked
        for one. One that only waits its turn does not look."""
        return any(
            i.looking
            for i in self._items(kind, tmdb_id)
            if season is None or any(e.season == season for e in i.episodes)
        )

    def _told(self, item: QueueItem) -> Status:
        if item.status is QueueStatus.SEARCHING:
            return "asked"
        # The pages this feeds have no word for paused.
        if item.status in (QueueStatus.QUEUED, QueueStatus.PAUSED):
            return "queued"
        if item.status is QueueStatus.NEEDS_ATTENTION:
            return "waiting_for_space" if self._waits_for_room(item) else "needs_attention"
        return "downloading"

    def queue_progress(self, kind: str, tmdb_id: int) -> int | None:
        found = self.title_state(kind, tmdb_id)
        return found.progress if found is not None else None

    def show_tracked(self, tmdb_id: int) -> bool:
        return self.title_state("tv", tmdb_id) is not None

    def year(self, tmdb_id: int) -> int | None:
        try:
            title = self.engine.title_for("movie", tmdb_id=tmdb_id)
        except (EngineError, sqlite3.Error):
            return None
        return title.year if title is not None else None

    def tracked_show(self, tmdb_id: int) -> Title | None:
        try:
            return self.engine.title_for("tv", tmdb_id=tmdb_id)
        except (EngineError, sqlite3.Error):
            return None

    def tvdb_id(self, tmdb_id: int) -> int | None:
        title = self.tracked_show(tmdb_id)
        return title.tvdb_id if title is not None else None

    def tmdb_id_for_tvdb(self, tvdb_id: int) -> int | None:
        try:
            title = self.engine.title_for("tv", tvdb_id=tvdb_id)
        except (EngineError, sqlite3.Error):
            self._unread.add("tv")
            return None
        return title.key.tmdb_id if title is not None else None

    def seasons_with_files(self, tmdb_id: int) -> set[int]:
        found = self.title_state("tv", tmdb_id)
        return {s.number for s in found.seasons if s.with_file} if found else set()

    def show_seasons(
        self, tmdb_id: int | None, tvdb_id: int | None, air_dates: Mapping[int, str | None]
    ) -> ShowSeasons | None:
        found = self.title_state("tv", tmdb_id) if tmdb_id else None
        if found is None and tvdb_id:
            tmdb_id = self.tmdb_id_for_tvdb(tvdb_id)
            found = self.title_state("tv", tmdb_id) if tmdb_id else None
        if found is None or tmdb_id is None:
            return None
        states = {
            s.number: PageSeasonState(
                _season_status(s, self.brought("tv", tmdb_id, s.number), air_dates.get(s.number)),
                s.wanted and not s.stopped,
            )
            for s in found.seasons
        }
        wanted = frozenset(s.number for s in found.seasons if s.wanted)
        return ShowSeasons(states, wanted)


def _season_status(season: SeasonState, in_queue: Status | None, air_date: str | None) -> Status:
    if season_held(season):
        return "held"
    if in_queue is not None and in_queue != "asked":
        return in_queue
    if season.with_file:
        return "partly_held"
    if season.aired == 0 and (season.next_airing is not None or is_still_to_air(air_date)):
        return "not_out"
    return "asked" if season.wanted and not season.stopped else "not_asked"


def still_to_air(seasons: Iterable[SeasonState], number: int | None) -> tuple[bool, date | None]:
    """Whether nothing wanted of a show, or of its season *number*, has aired yet, and when the
    first of it does (None when nothing says)."""
    judged = [s for s in seasons if s.number > 0 and s.active and number in (None, s.number)]
    if not judged or any(s.missing or s.with_file for s in judged):
        return False, None
    dates = [s.next_airing for s in judged if s.next_airing is not None]
    return bool(dates), min(dates) if dates else None
