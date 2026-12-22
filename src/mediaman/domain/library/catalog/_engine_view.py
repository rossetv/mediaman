"""What the download engine has of each title, as Watch reads it.

Built fresh for each page while the engine is on: the engine answers from memory and its own
database, so nothing is held here past the page.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date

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
from mediaman.shared.title_states import (
    ACTION_DOWNLOADING,
    ACTION_QUEUED,
    ACTION_WAITING_FOR_SPACE,
)

from ._view import DownloadView

_COMING_IN = (
    QueueStatus.DOWNLOADING,
    QueueStatus.QUEUED,
    QueueStatus.PAUSED,
    QueueStatus.IMPORTING,
)


def season_held(season: SeasonState) -> bool:
    """Whether every episode there should be of the season by now is there: of a wanted
    season each aired one, of one not wanted every episode. Not where some were stopped."""
    if season.with_file <= 0 or season.stopped:
        return False
    return season.missing == 0 if season.wanted else season.with_file >= season.episodes


def ready_note(found: TitleState, season_number: int | None) -> str | None:
    """Whether the title, or its season *season_number*, is ready for whoever asked for it: None
    when not; else how many episodes are, "" where there is no count to give. What the ready mail
    and the emailed link's status page go by."""
    seasons = [s for s in found.seasons if season_number is None or s.number == season_number]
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
        there = found.status is TitleStatus.IN_LIBRARY
    else:
        there = bool(seasons) and season_held(seasons[0])
    return "" if there else None


def _how_many(here: int, aired: int) -> str:
    if here >= aired:
        return ""
    return f"{here} of {aired} episodes {'is' if here == 1 else 'are'} ready"


def _key(kind: str, tmdb_id: int) -> TitleKey:
    return TitleKey("movie" if kind == "movie" else "tv", tmdb_id)


@dataclass(frozen=True, slots=True, kw_only=True)
class EngineView(DownloadView):
    """A ``DownloadView`` that answers from the engine."""

    engine: Engine
    _states: dict[TitleKey, TitleState | None] = field(default_factory=dict)
    _queue: list[tuple[QueueItem, ...]] = field(default_factory=list)
    # The kinds ("movie", "tv") a read of the engine failed for: a title missing then may still
    # be tracked.
    _unread: set[str] = field(default_factory=set)
    _space: list[Space] = field(default_factory=list)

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
        return self._queue[0]

    def _items(self, kind: str, tmdb_id: int) -> list[QueueItem]:
        key = _key(kind, tmdb_id)
        return [item for item in self.queue() if item.key == key and not item.kept_only]

    def state(self, kind: str, tmdb_id: int) -> tuple[str | None, int | None]:
        found = self.title_state(kind, tmdb_id)
        if found is None or found.status is TitleStatus.NOT_WANTED:
            return None, None
        status = found.status.value
        if found.status is TitleStatus.NEEDS_ATTENTION:
            held = [
                i for i in self._items(kind, tmdb_id) if i.status is QueueStatus.NEEDS_ATTENTION
            ]
            if held and all(self._waits_for_room(i) for i in held):
                return ACTION_WAITING_FOR_SPACE, None
        if status not in (ACTION_QUEUED, ACTION_DOWNLOADING):
            return status, None
        if status == ACTION_DOWNLOADING and self.waits_its_turn(kind, tmdb_id):
            status = ACTION_QUEUED
        return status, found.progress or 0

    def _waits_for_room(self, item: QueueItem) -> bool:
        """Whether *item* is held for want of room that is on its way: it is then told as
        waiting for space, as the Downloads list tells it."""
        if item.status is not QueueStatus.NEEDS_ATTENTION or item.attention != NO_ROOM:
            return False
        if not self._space:
            self._space.append(Space(get_db(), self.engine))
        return self._space[0].waits(item.key, item.title, item.ref)

    def waits_its_turn(self, kind: str, tmdb_id: int) -> bool:
        items = [i for i in self._items(kind, tmdb_id) if i.status is not QueueStatus.SEARCHING]
        return bool(items) and all(i.status is QueueStatus.QUEUED for i in items)

    def only_looked_for(self, kind: str, tmdb_id: int, season: int | None = None) -> bool:
        """Whether all the queue has of the title, or of its season, is a search for a copy."""
        items = [
            i
            for i in self._items(kind, tmdb_id)
            if season is None or any(e.season == season for e in i.episodes)
        ]
        return bool(items) and all(i.status is QueueStatus.SEARCHING for i in items)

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
        in_queue = self._season_queue(tmdb_id)
        states = {
            s.number: PageSeasonState(
                _season_status(s, in_queue.get(s.number), air_dates.get(s.number)),
                s.wanted and not s.stopped,
            )
            for s in found.seasons
        }
        wanted = frozenset(s.number for s in found.seasons if s.wanted)
        return ShowSeasons(states, wanted)

    def _season_queue(self, tmdb_id: int) -> dict[int, Status]:
        """What the queue brings of each season of the show."""
        found: dict[int, Status] = {}
        for item in self._items("tv", tmdb_id):
            for number in {e.season for e in item.episodes}:
                if item.status is QueueStatus.QUEUED:
                    found.setdefault(number, "queued")
                elif item.status is QueueStatus.NEEDS_ATTENTION and not self._waits_for_room(item):
                    if found.get(number) != "downloading":
                        found[number] = "needs_attention"
                elif item.status is QueueStatus.NEEDS_ATTENTION:
                    if found.get(number) not in ("downloading", "needs_attention"):
                        found[number] = "waiting_for_space"
                elif item.status in _COMING_IN:
                    found[number] = "downloading"
        return found


def _season_status(season: SeasonState, in_queue: Status | None, air_date: str | None) -> Status:
    if season_held(season):
        return "held"
    if in_queue is not None:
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
