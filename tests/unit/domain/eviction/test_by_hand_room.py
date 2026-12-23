"""A copy chosen by hand on a full disk: room is made for it by the usual rules, or it is refused.
Real searches and passes, over real files."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.api import NoRoom, Reason
from tests.unit.domain.eviction.test_chosen_copies import FILM, chosen  # noqa: F401 - fixture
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
