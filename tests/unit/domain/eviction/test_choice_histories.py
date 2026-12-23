"""Whatever becomes of a release a person said is their show's, these hold: the choice does not end
while the release is still offered, and does once it is not; no title goes for it from when searches
could see that it was not there until it is seen again; and room is claimed for no episode twice,
though another release of it was said yes to as well. Played through many made-up histories."""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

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


@pytest.mark.parametrize("seed", range(12))
def test_a_choice_lasts_as_long_as_its_release_and_claims_no_more_room_than_it_may(
    world,  # noqa: F811
    search,  # noqa: F811
    seed,
):
    dice, conn = random.Random(seed), world.conn
    episodes = dice.choice((1, 1, 6))
    release = "S01" if episodes > 1 else "S01E01"
    shops = [_Shop(n, dice.random() < 0.4, release) for n in (1, 2)]
    for shop in shops[: dice.choice((1, 2, 2))]:
        shop.offered = {f"{shop.id}{n}": True for n in range(dice.choice((1, 1, 2)))}
    if dice.random() < 0.5:
        shops[1].offered["r2"] = False
    conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('two', 'https://two.example.invalid', 'x', ?)",
        (ISO,),
    )
    with _Hunt(world, [""] * episodes, _Episodes({}), _Sent(world)) as hunt:
        world.may_fetch = lambda unit, indexers: True
        conn.execute("UPDATE engine_series SET tvdb_id = 4242")
        store.add_series(conn, tmdb_id=901, title=NAME, year=2024, now=ISO)
        namesakes.link(conn)
        conn.commit()
        title, told, stands = hunt.unit.title_id, [], []

        def searches() -> str | None:
            if dice.random() < 0.2:
                hunt.restart()
            hunt.runner.set_indexers([shop.slot() for shop in shops])
            for shop in shops:
                shop.gave.clear()
                shop.rested = hunt.runner._status.is_blocked(shop.id)
                if shop.service == "capped":  # it has been asked today
                    hunt.runner._status.begin_query(shop.id)
            # No room for any, and all that is to stay free: what goes now goes for them alone.
            world.set_free(10)
            ended = hunt.search()
            told.append((ended, [(s.answer, s.service, s.rested, dict(s.offered)) for s in shops]))
            return ended

        def kept() -> list[set[str]]:
            return [
                {g for _, g in one["copies"]} for one in state.chosen_releases(conn, "tv", title)
            ]

        def holds() -> None:
            """What the last search did to each choice is what it may."""
            now, gave = kept(), set().union(*(shop.gave for shop in shops))
            claimed = [wish for wish in wishes.waiting(conn, world.now) if not wish.unsure]
            slots = [slot for wish in claimed for slot in wish.slots]
            assert len(slots) == len(set(slots)), f"room is claimed twice: {told}"
            for one in list(stands):
                after = next((posts for posts in now if posts & one.posts), None)
                one.posts |= after or set()
                theirs = [s for s in shops if one.posts & s.offered.keys()]
                offer = {(s.id, g) for s in theirs for g in one.posts if s.offered.get(g)}
                for shop in theirs:
                    if shop.shows:
                        one.absent |= {g for g, there in shop.offered.items() if not there}
                one.absent -= gave
                if one.posts & gave:
                    one.misses, one.last_seen = 0, world.now
                    assert after is not None and claimed, told
                elif after is None:
                    stands.remove(one)
                    # One that is back since, and is answered by a passing fault, looks gone yet.
                    faults = {s.id for s in shops if s.answer == "empty"}
                    assert all(at in faults and g in one.absent for at, g in offer), told
                elif all(s.tells for s in theirs):
                    one.misses += 1
            if all(
                one.misses > 1 or world.now - one.last_seen >= timedelta(days=21) for one in stands
            ):
                assert claimed == [] and world.evicts() == 0, told

        for _ in range(40):
            world.now += timedelta(hours=dice.choice((3, 9, 24, 24, 24 * 7)))
            for shop in shops:
                shop.moves_on(dice)
            assert searches() not in ("chosen_over", "grabbed"), told
            holds()
            if not stands and dice.random() < 0.3:  # found before the upgrade, and answered since
                conn.execute(
                    "UPDATE engine_release_candidates SET parsed = json_remove(parsed, '$.ways')"
                )
                conn.commit()
            for asked in wishes.in_question(conn, world.now):
                if stands and dice.random() < 0.5:
                    continue
                wishes.answer(conn, asked.ref, world.now, use=True)
                now = kept()
                stands = [one for one in stands if any(posts & one.posts for posts in now)]
                stands.append(_Choice(now[-1], world.now))
                if dice.random() < 0.2:
                    _upgraded(conn, title)

        # Nothing of them is offered any more, and every indexer answers.
        for shop in shops:
            shop.answer, shop.service = "honest", "on"
            shop.offered = dict.fromkeys(shop.offered, False)
        for _ in range(45):
            world.now += timedelta(days=1)
            searches()
            holds()
        assert kept() == [], told
