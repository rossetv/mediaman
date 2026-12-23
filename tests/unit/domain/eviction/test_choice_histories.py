"""Whatever becomes of a release a person said is their show's, two things hold: the choice does not
end while the release is still offered, and no title goes for it from when a search could see it was
not there until it is seen again. Played through many made-up histories."""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from datetime import timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.indexers.newznab import (
    NewznabError,
    NewznabPage,
    NewznabRateLimitedError,
)
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.search import wishes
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
    only by its name."""

    id: int
    by_name: bool
    offered: dict[str, bool] = field(default_factory=dict)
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
        [post] = _Episodes({"S01E01": 12}).search(kind)
        if offset == 0 and self.by_name is (ids is None):
            found += [
                replace(post, guid=guid, indexer_id=self.id)
                for guid, there in self.offered.items()
                if there
            ]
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
        on = self.service == "on" and not self.rested
        return on and self.answer in ("honest", "long", "empty")

    @property
    def shows(self) -> bool:
        return self.tells and self.answer != "empty"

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


def _upgraded(conn, title: int) -> None:
    """The choices of the title are as the version before kept them."""
    kept = [
        {part: one[part] for part in ("season", "episodes", "copies")}
        for one in state.chosen_releases(conn, "tv", title)
    ]
    state._set_chosen(conn, "tv", title, kept)
    conn.commit()


@pytest.mark.parametrize("seed", range(12))
def test_no_choice_ends_too_soon_and_none_claims_room_for_too_long(world, search, seed):  # noqa: F811
    dice, conn = random.Random(seed), world.conn
    shops = [_Shop(1, dice.random() < 0.4), _Shop(2, dice.random() < 0.4)]
    for shop in shops[: dice.choice((1, 2, 2))]:
        shop.offered = {f"{shop.id}{n}": True for n in range(dice.choice((1, 1, 2)))}
    conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('two', 'https://two.example.invalid', 'x', ?)",
        (ISO,),
    )
    with _Hunt(world, [""], _Episodes({}), _Sent(world)) as hunt:
        world.may_fetch = lambda unit, indexers: True
        conn.execute("UPDATE engine_series SET tvdb_id = 4242")
        store.add_series(conn, tmdb_id=901, title=NAME, year=2024, now=ISO)
        namesakes.link(conn)
        conn.commit()
        title, told = hunt.unit.title_id, []
        missing, absent = False, set()
        for _ in range(45):
            world.now += timedelta(hours=dice.choice((3, 9, 24, 24, 24 * 7)))
            for shop in shops:
                shop.moves_on(dice)
            if dice.random() < 0.2:
                hunt.restart()
            hunt.runner.set_indexers([shop.slot() for shop in shops])
            for shop in shops:
                shop.rested = hunt.runner._status.is_blocked(shop.id)
                if shop.service == "capped":  # it has been asked today
                    hunt.runner._status.begin_query(shop.id)
            # No room for it, and all that is to stay free: what goes now goes for it alone.
            world.set_free(10)
            stood = state.chosen_releases(conn, "tv", title)
            ended = hunt.search()
            told.append((ended, [(s.answer, s.service, dict(s.offered)) for s in shops]))

            if stood:
                posts = {guid for _, guid in stood[0]["copies"]}
                if "wish" in stood[0]:  # what the version before kept tells no other post of it
                    posts |= {g for s in shops if s.shows and not s.by_name for g in s.offered}
                theirs = [s for s in shops if posts & s.offered.keys()]
                offer = [(s, g) for s in theirs for g in posts & s.offered.keys() if s.offered[g]]
                seen = any(s.shows for s, _ in offer)
                # Those a search saw to be gone, whatever became of them since.
                absent |= {g for s in shops if s.shows for g in s.offered if not s.offered[g]}
                absent -= {g for s, g in offer if s.shows}
                if seen:
                    missing, last_seen = False, world.now
                elif all(s.tells for s in theirs):
                    missing = True
                if not state.titles_chosen_for(conn):
                    assert ended not in ("chosen_over", "grabbed"), told
                    # One that is back since, and is answered by a passing fault, looks gone yet.
                    assert all(s.answer == "empty" and g in absent for s, g in offer), told
                    missing = False
                elif missing:
                    assert world.engine.wishes() == () and world.evicts() == 0, told
                elif world.now - last_seen >= timedelta(days=21):
                    assert world.engine.wishes() == (), told
                elif seen:
                    assert len(world.engine.wishes()) == 1, told
                continue
            if dice.random() < 0.3:  # found before the upgrade, and answered since
                conn.execute(
                    "UPDATE engine_release_candidates SET parsed = json_remove(parsed, '$.ways')"
                )
                conn.commit()
            for asked in wishes.in_question(conn, world.now):
                wishes.answer(conn, asked.ref, world.now, use=True)
                missing, absent, last_seen = False, set(), world.now
                if dice.random() < 0.2:
                    _upgraded(conn, title)
