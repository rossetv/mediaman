"""Whatever becomes of a release a person said is their show's, these hold: the choice does not end
while the release is still offered, and does once it is not; no title goes for it from when searches
could see that it was not there until it is seen again; and room is claimed for no episode twice,
though another release of it was said yes to as well. Played through many made-up histories."""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from datetime import datetime

from mediaman.domain.engine import state
from mediaman.domain.engine.indexers.newznab import (
    NewznabError,
    NewznabPage,
    NewznabRateLimitedError,
)
from mediaman.domain.engine.indexers.search import IndexerSlot
from tests.unit.domain.eviction.test_room_for_downloads import (  # noqa: F401 - fixtures
    ISO,
    _Episodes,
    _Hunt,
    _Sent,
    search,
    world,
)

NAME = "Quiet Engines"
#: How an indexer may answer, and how often. "empty" is a passing fault: none follows another.
ANSWERS = {"honest": 60, "long": 8, "empty": 8, "hollow": 6, "silent": 10, "rests": 4}
SERVICE = {"on": 85, "off": 7, "capped": 8}


@dataclass
class _Shop:
    """An indexer that has posts of the release, each offered or not, found by the show's id or
    only by its name; and maybe one of another release, of the first episode ("r" and its id)."""

    id: int
    by_name: bool
    release: str
    offered: dict[str, bool] = field(default_factory=dict)
    #: The posts it gave in the last search.
    gave: set[str] = field(default_factory=set)
    answer: str = "honest"
    service: str = "on"
    #: It is left alone for a while, as it failed or asked for that.
    rested: bool = False

    def search(self, kind, *, ids=None, offset=0, **_):
        if self.answer == "silent":
            raise NewznabError("no answer")
        if self.answer == "rests":
            raise NewznabRateLimitedError("slow down", 500)
        found = NewznabPage()
        if self.answer in ("empty", "hollow"):
            found.hollow = self.answer == "hollow"
            return found
        [post] = _Episodes({self.release: 12}).search(kind)
        if offset == 0 and self.by_name is (ids is None):
            for guid in (guid for guid, there in self.offered.items() if there):
                self.gave.add(guid)
                its = replace(post, guid=guid, indexer_id=self.id)
                other = f"{NAME.replace(' ', '.')}.S01E01.720p.WEB-DL.H.264-OTH"
                found.append(replace(its, title=other) if guid.startswith("r") else its)
        if self.answer == "long":
            found += [
                replace(
                    post, title=f"Other.Show.{offset + n}.S01E01", guid=f"{self.id}-{offset + n}"
                )
                for n in range(100 - len(found))
            ]
            found.next_offset = offset + 100
        return found

    @property
    def tells(self) -> bool:
        """Whether it answers, and with all that it has."""
        return (self.shows and self.answer != "long") or self.answers == "empty"

    @property
    def shows(self) -> bool:
        """Whether it gives a post it has, and so tells of one it has not."""
        return self.answers in ("honest", "long")

    @property
    def answers(self) -> str:
        return self.answer if self.service == "on" and not self.rested else ""

    def moves_on(self, dice: random.Random) -> None:
        def one_of(odds: dict[str, int]) -> str:
            return dice.choices(list(odds), list(odds.values()))[0]

        faulty = self.answer == "empty"
        self.answer = "honest" if faulty else one_of(ANSWERS)
        self.service = "on" if faulty else one_of(SERVICE)
        for guid, there in self.offered.items():
            if dice.random() < (0.1 if there else 0.15):
                self.offered[guid] = not there

    def slot(self) -> IndexerSlot:
        on, limit = self.service != "off", 0 if self.service == "capped" else None
        return IndexerSlot(self.id, str(self.id), self, enabled=on, daily_query_limit=limit)


@dataclass
class _Choice:
    """A release a person said yes to, and what the searches since could tell of it."""

    posts: set[str]
    last_seen: datetime
    #: The searches in a row that could see that it is not there, and the posts they could.
    misses: int = 0
    absent: set[str] = field(default_factory=set)


def _upgraded(conn, title: int) -> None:
    """The choices of the title are as the version before kept them."""
    kept = [
        {part: one[part] for part in ("season", "episodes", "copies")}
        for one in state.chosen_releases(conn, "tv", title)
    ]
    state._set_chosen(conn, "tv", title, kept)
    conn.commit()
