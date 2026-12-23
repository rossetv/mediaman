"""A copy chosen by hand on a full disk: room is made for it by the usual rules, or it is refused.
Real searches and passes, over real files."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine.api import NoRoom, Reason
from tests.unit.domain.eviction.test_chosen_copies import (  # noqa: F401 - fixture
    FILM,
    _history,
    chosen,
)
from tests.unit.domain.eviction.test_press import home, settings  # noqa: F401 - fixtures
from tests.unit.domain.eviction.test_room_for_downloads import (  # noqa: F401 - fixtures
    search,
    world,
)


def test_a_choice_over_the_homes_rules_has_room_made_and_is_then_fetched(chosen):  # noqa: F811
    chosen.indexer.names["g"] = "Glass.Harbour.2020.1080p.TELESYNC.x264-GRP"
    (listed,) = chosen.engine().offers(FILM).releases
    assert (listed.can_choose, listed.waits_for_room) == (True, True)
    assert Reason.CINEMA_RECORDING in [r.reason for r in listed.rejections]
    chosen.engine().choose(FILM, listed.id)
    assert chosen.world.evicts() == 10
    chosen.look()
    assert chosen.indexer.fetched == ["g"]


@pytest.mark.parametrize("why", ["too little can go", "nothing may be removed"])
def test_no_title_goes_for_a_choice_that_no_room_can_be_made_for(chosen, home, why):  # noqa: F811
    if why == "too little can go":
        chosen.indexer.offered = {"g": 40}
    else:
        settings(home, eviction_mode="off")
    (listed,) = chosen.engine().offers(FILM).releases
    assert (listed.can_choose, listed.waits_for_room) == (False, False)
    with pytest.raises(NoRoom):
        chosen.engine().choose(FILM, listed.id)
    assert chosen.engine().queue() == ()
    assert chosen.world.evicts() == 0


def test_a_choice_that_could_not_be_fetched_gets_a_day_from_then_and_costs_no_more_titles(
    chosen,  # noqa: F811
):
    world = chosen.world  # noqa: F811
    (listed,) = chosen.engine().offers(FILM).releases
    ref = chosen.engine().choose(FILM, listed.id).ref
    waiting = lambda: [q.ref for q in chosen.engine().queue() if q.unfetched]  # noqa: E731
    assert world.evicts() == 10
    chosen.indexer.down = True
    world.now += timedelta(hours=23)
    chosen.look()
    world.set_free(11)  # another took the room
    assert world.evicts() == 0

    world.now += timedelta(hours=20)
    chosen.look()
    assert waiting() == [ref]
    world.now += timedelta(hours=5)
    chosen.look()
    assert waiting() == []
    [line] = [entry for entry in _history(world) if "Glass.Harbour" in entry["detail"]]
    assert "could not be fetched" in line["detail"]
