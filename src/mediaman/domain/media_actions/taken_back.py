"""What a person stopped or took back of late. Undo of that is a new ask, so it is let through
once even where asking for titles has since been switched off for them: what was asked before
stays.

Held in memory: after a restart the notes are gone and such an ask is refused.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

#: What of a title: by season, the episodes, None for all of them. The season None stands for the
#: title whole, a film or a show with what is still to come.
Parts = Mapping[int | None, frozenset[int] | None]

WHOLE: Parts = {None: None}

_HOLDS_S = 600.0

_Title = tuple[str, str, int]  # person, kind, TMDB id

_lock = threading.Lock()
# By title and season: when it was noted, and the episodes.
_notes: dict[_Title, dict[int | None, tuple[float, frozenset[int] | None]]] = {}


def parts_of(again: Iterable[Mapping[str, object]]) -> Parts:
    """The parts an ``again`` of Stop or Take back names: nothing for a whole title, else a
    ``season``, with its ``episodes`` or without, or the ``search_seasons``."""
    parts: dict[int | None, frozenset[int] | None] = {}
    for one in again:
        season, episodes, seasons = (
            one.get("season"),
            one.get("episodes"),
            one.get("search_seasons"),
        )
        if isinstance(seasons, list):
            parts.update(dict.fromkeys(seasons))
        elif isinstance(season, int):
            parts[season] = frozenset(episodes) if isinstance(episodes, list) else None
        else:
            return WHOLE
    return parts


def _forget_old(now: float) -> None:
    for title, noted in list(_notes.items()):
        for season, (at, _) in list(noted.items()):
            if now - at > _HOLDS_S:
                del noted[season]
        if not noted:
            del _notes[title]


def _keep(title: _Title, season: int | None, at: float, episodes: frozenset[int] | None) -> None:
    """Note *episodes* of *season* beside what is noted of it already."""
    noted = _notes.setdefault(title, {})
    if season in noted and episodes is not None:
        before = noted[season][1]
        episodes = None if before is None else before | episodes
    noted[season] = (at, episodes)


def note(person: str, kind: str, tmdb_id: int, parts: Parts) -> None:
    """Keep *parts* of the title as stopped by *person* just now."""
    with _lock:
        now = time.monotonic()
        _forget_old(now)
        for season, episodes in parts.items():
            _keep((person, kind, tmdb_id), season, now, episodes)


@dataclass
class Claim:
    """Leave to ask, and the notes it used up: none where asking is on."""

    title: _Title | None = None
    used: dict[int | None, tuple[float, frozenset[int] | None]] = field(default_factory=dict)

    def give_back(self) -> None:
        """The ask did not go through, so it may be made again."""
        with _lock:
            if self.title is not None:
                for season, (at, episodes) in self.used.items():
                    _keep(self.title, season, at, episodes)
                self.used = {}

    def settle[T](self, ask: Callable[[], T], went: Callable[[T], bool]) -> T:
        """Make *ask*, giving the leave back where it raises or *went* says it failed."""
        try:
            answer = ask()
        except BaseException:
            self.give_back()
            raise
        if not went(answer):
            self.give_back()
        return answer


def claim(person: str, kind: str, tmdb_id: int, parts: Parts) -> Claim | None:
    """Use up the notes of *parts*, or None, using none, where any of it was not stopped by
    *person* of late. A season noted whole is used up by an ask for some of it."""
    title = (person, kind, tmdb_id)
    with _lock:
        _forget_old(time.monotonic())
        noted = _notes.get(title, {})
        taken = Claim(title)
        if None in noted and parts:
            taken.used[None] = noted.pop(None)
            return taken
        for season, episodes in parts.items():
            if season not in noted:
                return None
            held = noted[season][1]
            if held is not None and (episodes is None or not episodes <= held):
                return None
        if not parts:
            return None
        for season, episodes in parts.items():
            at, held = noted.pop(season)
            taken.used[season] = (at, held)
            if held is not None and episodes is not None and held - episodes:
                noted[season] = (at, held - episodes)
                taken.used[season] = (at, episodes)
        return taken
