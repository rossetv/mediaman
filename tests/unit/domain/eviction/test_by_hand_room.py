"""A copy chosen by hand on a full disk: room is made for it by the usual rules, or it is refused.
Real searches and passes, over real files."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine.api import NoRoom, Reason, TitleKey
from mediaman.domain.engine.library import store
from tests.unit.domain.eviction.test_chosen_copies import (  # noqa: F401 - fixture
    FILM,
    _history,
    _live,
    chosen,
)
from tests.unit.domain.eviction.test_room_for_downloads import (  # noqa: F401 - fixtures
    ISO,
    UNIT,
    _Episodes,
    _Hunt,
    _Sent,
    search,
    world,
    write,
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
def test_no_title_goes_for_a_choice_that_no_room_can_be_made_for(chosen, why):  # noqa: F811
    if why == "too little can go":
        chosen.indexer.offered = {"g": 40}
    else:
        conn = chosen.world.conn
        conn.execute("UPDATE settings SET value = 'off' WHERE key = 'eviction_mode'")
        conn.commit()
    (listed,) = chosen.engine().offers(FILM).releases
    assert (listed.can_choose, listed.waits_for_room) == (False, False)
    with pytest.raises(NoRoom):
        chosen.engine().choose(FILM, listed.id)
    assert chosen.engine().queue() == ()
    assert chosen.world.evicts() == 0


@pytest.mark.parametrize(("units", "room_comes"), [(22, True), (30, False)])
def test_the_file_it_replaces_is_no_room_for_a_choice_to_be_fetched_into(
    chosen,  # noqa: F811
    units,
    room_comes,
):
    """The file there is larger than what is kept free: it goes only once the copy is in."""
    write(chosen.file, 17)
    chosen.world.conn.execute("UPDATE engine_movie_files SET size_bytes = ?", (20 * UNIT,))
    chosen.world.conn.commit()
    chosen.world.set_free(11)
    chosen.indexer.offered = {"g": units}
    (listed,) = chosen.engine().offers(FILM).releases
    assert (listed.can_choose, listed.waits_for_room) == (room_comes, room_comes)
    if not room_comes:
        with pytest.raises(NoRoom):
            chosen.engine().choose(FILM, listed.id)
        return
    chosen.engine().choose(FILM, listed.id)
    chosen.world.evicts()
    chosen.look()
    assert chosen.indexer.fetched == ["g"]


@pytest.mark.parametrize("files", ["one each", "one holds both"])
def test_only_the_files_a_copy_replaces_can_count_as_its_room(
    world,  # noqa: F811
    search,  # noqa: F811
    files,
):
    had = _Episodes({"S01E01": 12 if files == "one each" else 5})
    with _Hunt(world, ["", ""], had, _Sent(world)) as hunt:
        conn = world.conn
        episodes = [e["id"] for e in store.list_episodes(conn, hunt.unit.title_id)]
        for n, held in enumerate([episodes] if files != "one each" else [[e] for e in episodes]):
            store.record_episode_file(conn, tuple(held), f"{n}.mkv", ISO, size_bytes=8 * UNIT)
        world.set_free(1)
        (listed,) = _live(world, hunt).offers(TitleKey("tv", 900), 1).releases
        assert (listed.can_choose, listed.waits_for_room) == (False, False)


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
    assert any("could not be fetched" in line["detail"] for line in _history(world))


def test_a_file_a_season_pack_leaves_is_no_room_for_it(world, search):  # noqa: F811
    with _Hunt(world, ["", ""], _Episodes({"S01": 10}), _Sent(world)) as hunt:
        conn = world.conn
        first, _second = [e["id"] for e in store.list_episodes(conn, hunt.unit.title_id)]
        store.record_episode_file(
            conn, (first,), "1.mkv", ISO, size_bytes=8 * UNIT, quality_name="WEBDL-1080p",
            quality_known=1,
        )  # fmt: skip
        world.set_free(1)
        (listed,) = _live(world, hunt).offers(TitleKey("tv", 900), 1).releases
        assert (listed.can_choose, listed.waits_for_room) == (False, False)
