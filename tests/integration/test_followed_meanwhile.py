"""What somebody follows, or stops following, while a file of the title is away or got again."""

from __future__ import annotations

import errno

import pytest

from mediaman.domain.disks import absence, emptying, moves
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.importing.transfer import Failed, Failure
from mediaman.domain.engine.library import store
from tests.helpers.disks import World


@pytest.fixture
def world(conn, tmp_path, monkeypatch, fake_http, fake_response):
    made = World(conn, tmp_path, monkeypatch, fake_http, fake_response)
    made.mount("passport", 200, 500)
    made.mount("archive", 200, 100)
    made.as_it_was(films="passport", tv="archive")
    made.share("passport")
    made.share("archive")
    yield made
    made.close()


def a_show(world: World, *, show: int = 1, first: int = 1, third: int = 0) -> TitleKey:
    """Its first season is on "archive"; of the second and the third, not followed or as told,
    there is nothing and no copy to be had."""
    series = world.show("Orbit Seven", "archive")
    for season in (2, 3):
        store.add_season(world.conn, series, season)
        for number in (1, 2):
            store.add_episode(
                world.conn, series, season, number, air_date_utc="2020-01-01T00:00:00+00:00"
            )
    for season, wanted in ((1, first), (2, 0), (3, third)):
        world.conn.execute(
            "UPDATE engine_seasons SET monitored = ? WHERE season_number = ?", (wanted, season)
        )
    world.conn.execute("UPDATE engine_series SET monitored = ?", (show,))
    world.conn.commit()
    return TitleKey("tv", world.conn.execute("SELECT tmdb_id FROM engine_series").fetchone()[0])


def got_again(world: World) -> None:
    """The second episode cannot be read as its disk is emptied, and is on its way anew."""
    real = moves.copy_whole

    def copy_whole(source, target, **kwargs):
        if "Seven S01E02" in source:
            return Failed(Failure.IO_ERROR, "Input/output error", errno.EIO, "source")
        return real(source, target, **kwargs)

    world.monkeypatch.setattr(moves, "copy_whole", copy_whole)
    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(12)
    assert world.headed_for() == ["passport"]


def gone(world: World) -> None:
    """The disk counts as gone, and no copy of the kept season is to be had."""
    world.keep("Orbit Seven/Season 1")
    world.indexer.posts.clear()
    world.unplug("archive")
    world.run(3)
    absence.count_as_gone(world.conn, world.disk_id("archive"), by="person")
    world.days(1)


def back(world: World, lost) -> None:
    if lost is got_again:
        assert world.arrive() == 1
    else:
        world.plug("archive")
    world.days(3)
    missing = world.conn.execute(
        "SELECT 1 FROM engine_episodes WHERE season_number = 1 AND file_id IS NULL"
    )
    assert missing.fetchone() is None and world.plays("Orbit Seven")


def followed(key: TitleKey) -> dict[int, int]:
    """How many missing episodes of each season that is followed are looked for."""
    seasons = current.engine().states([key])[key].seasons
    return {s.number: s.missing for s in seasons if s.wanted}


LOST = pytest.mark.parametrize("lost", [got_again, gone])
ASKS = {
    "requested": lambda engine, key: engine.add_title(key, frozenset({2})),
    "switched-on": lambda engine, key: engine.set_wanted(key, True, frozenset({2})),
    "one-episode": lambda engine, key: engine.set_episodes_wanted(
        key, frozenset({EpisodeRef(2, 1)}), True
    ),
}


@LOST
@pytest.mark.parametrize("ask", ASKS)
def test_a_season_asked_for_meanwhile_is_still_looked_for(world, lost, ask):
    key = a_show(world)
    lost(world)

    ASKS[ask](current.engine(), key)
    back(world, lost)

    assert followed(key) == {1: 0, 2: 1 if ask == "one-episode" else 2}


@LOST
def test_only_what_was_asked_for_of_a_show_nobody_followed_is_looked_for(world, lost):
    key = a_show(world, show=0, third=1)
    lost(world)

    current.engine().set_wanted(key, True, frozenset({2}))
    back(world, lost)

    assert followed(key) == {2: 2}


@LOST
def test_a_show_switched_off_meanwhile_stays_off(world, lost):
    key = a_show(world, third=1)
    lost(world)

    current.engine().set_wanted(key, False)
    if lost is got_again:  # what was on its way is stopped with it
        emptying.keep_using(world.conn, world.disk_id("archive"))
    else:
        world.plug("archive")
    world.days(3)

    assert followed(key) == {} and world.plays("Orbit Seven")


def test_an_episode_somebody_stopped_meanwhile_stays_stopped(world):
    key = a_show(world)
    gone(world)

    current.engine().set_episodes_wanted(key, frozenset({EpisodeRef(1, 2)}), False)
    back(world, gone)

    rows = world.conn.execute(
        "SELECT episode_number, monitored FROM engine_episodes WHERE season_number = 1"
    )
    assert dict(map(tuple, rows)) == {1: 1, 2: 0}


@LOST
def test_a_season_nobody_followed_is_not_followed_after_all(world, lost):
    key = a_show(world, first=0, third=1)
    lost(world)
    assert 1 in followed(key)

    back(world, lost)

    assert followed(key) == {3: 2}


@pytest.mark.parametrize("before", [True, False], ids=["switched-off", "asked-for"])
def test_a_film_is_followed_as_somebody_chose_while_its_disk_was_gone(world, before):
    film = world.film("Old Harbour", "archive")
    world.keep("Old Harbour")
    world.conn.execute("UPDATE engine_movies SET monitored = ?", (before,))
    world.indexer.posts.clear()
    world.unplug("archive")
    world.run(3)
    absence.count_as_gone(world.conn, world.disk_id("archive"), by="person")
    world.days(1)
    tmdb = world.conn.execute("SELECT tmdb_id FROM engine_movies WHERE id = ?", (film,))

    current.engine().set_wanted(TitleKey("movie", tmdb.fetchone()[0]), not before)
    world.plug("archive")
    world.days(3)

    [after] = world.conn.execute("SELECT monitored, file_id FROM engine_movies").fetchall()
    assert after["monitored"] == (not before) and after["file_id"] is not None
