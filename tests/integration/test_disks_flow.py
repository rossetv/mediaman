"""Whole journeys across several disks, the real parts running together over real files."""

from __future__ import annotations

import json

import pytest

from mediaman.domain.disks import adding, emptying
from tests.helpers.disks import KEEP_FREE, UNIT, World


@pytest.fixture
def world(conn, tmp_path, monkeypatch, fake_http, fake_response):
    made = World(conn, tmp_path, monkeypatch, fake_http, fake_response)
    yield made
    made.close()


def two_shared(world: World, *, films: int = 200, tv: int = 200) -> None:
    """Films were on "passport" and TV on "archive"; both now serve every library."""
    world.mount("passport", films, 500)
    world.mount("archive", tv, 100)
    world.as_it_was(films="passport", tv="archive")
    world.share("passport")
    world.share("archive")


def test_films_use_the_tv_disk_when_the_films_disk_is_full(world):
    two_shared(world)
    world.film("Old Harbour", "passport")
    world.fill("passport")

    world.ask_for_film("Night Ferry")
    world.arrive()

    assert world.disks_with("Night Ferry") == ["archive"]
    assert world.files("Old Harbour") and world.plays("Night Ferry")
    world.days(3)
    world.assert_settled()


def three(world: World) -> None:
    """ "passport" the fastest, then "flash", then "archive", all shared."""
    two_shared(world)
    world.mount("flash", 200, 250)
    world.add("flash")


def test_a_new_film_goes_to_the_fastest_disk_and_then_to_the_next(world):
    three(world)

    world.ask_for_film("Night Ferry")
    world.arrive()
    assert world.disks_with("Night Ferry") == ["passport"]

    world.fill("passport")
    world.ask_for_film("Old Harbour")
    assert world.arrive() == 1

    assert world.disks_with("Old Harbour") == ["flash"]
    world.days(3)
    assert world.plays("Night Ferry") and world.plays("Old Harbour")
    world.assert_settled()


def test_two_downloads_at_once_land_on_two_disks_and_leave_room_on_both(world):
    two_shared(world)
    world.fill("passport", leaving=15)

    world.ask_for_film("Night Ferry")
    world.ask_for_film("Old Harbour")
    assert world.arrive() == 2

    assert sorted(world.disks_with("Night Ferry") + world.disks_with("Old Harbour")) == [
        "archive",
        "passport",
    ]
    for disk in world.disks.values():
        assert disk.size - disk.used() // UNIT >= KEEP_FREE
    world.days(3)
    world.assert_settled()


def test_with_no_room_anywhere_just_enough_goes_and_a_kept_film_stays(world):
    two_shared(world)
    world.film("Long Winter", "passport")
    world.film("Orbit Nine", "archive")
    world.film("Glass Hill", "passport")
    world.keep("Long Winter")
    # Room for the film but not to unpack it: any one of the films makes that up.
    world.fill("passport", leaving=1)
    world.fill("archive", leaving=1)

    world.ask_for_film("Night Ferry")
    world.run(3)
    world.arrive()

    assert world.files("Orbit Nine") == []
    assert world.files("Long Winter") and world.files("Glass Hill")
    assert world.plays("Night Ferry")
    world.days(3)
    world.assert_settled()


def test_a_film_moves_off_a_full_fastest_disk_and_keeps_its_history(world):
    two_shared(world)
    world.film("Old Harbour", "passport")
    item = world.item_of("Old Harbour")
    item.view_count, item.view_offset = 2, 1234
    key, added = item.key, item.added_at

    world.fill("passport")
    world.run(6)

    assert world.files("Old Harbour") == ["archive/films/Old Harbour/Old Harbour.mkv"]
    item = world.item_of("Old Harbour")
    assert (item.key, item.added_at, item.view_count, item.view_offset) == (key, added, 2, 1234)
    assert world.plays("Old Harbour")
    world.days(3)
    world.assert_settled()


def test_a_film_somebody_watches_keeps_its_original_until_they_have_finished(world):
    two_shared(world)
    world.film("Old Harbour", "passport")
    world.plex.watching = {world.item_of("Old Harbour").key}

    world.fill("passport")
    world.run(10)

    assert "passport/films/Old Harbour/Old Harbour.mkv" in world.files("Old Harbour")
    assert world.plays("Old Harbour")
    world.plex.watching = set()
    world.run(6)
    assert world.files("Old Harbour") == ["archive/films/Old Harbour/Old Harbour.mkv"]
    world.days(3)
    world.assert_settled()


def test_a_move_cut_off_by_its_target_being_unplugged_leaves_the_film_playing(world):
    two_shared(world)
    world.film("Old Harbour", "passport", size=12)
    world.unplug_at_first_block("archive")

    world.fill("passport")
    world.run(6)

    original = world.disks["passport"].path / "films/Old Harbour/Old Harbour.mkv"
    assert original.stat().st_size == 12 * UNIT
    assert world.plays("Old Harbour")
    world.plug("archive")
    world.days(3)
    assert world.files("Old Harbour") == ["archive/films/Old Harbour/Old Harbour.mkv"]
    assert world.plays("Old Harbour")
    world.assert_settled()


@pytest.mark.parametrize("cut", ["_claim", "_copy", "_plex_has_the_copy", "_delete_originals"])
def test_a_move_stopped_after_a_step_goes_on_and_the_film_plays_meanwhile(world, cut):
    two_shared(world)
    world.film("Old Harbour", "passport")
    world.stop_the_move_after(cut)

    world.fill("passport")
    world.run(2)
    assert world.stopped, f"the move never reached {cut}"
    assert world.plays("Old Harbour")

    world.days(3)
    assert world.files("Old Harbour") == ["archive/films/Old Harbour/Old Harbour.mkv"]
    assert world.plays("Old Harbour")
    world.assert_settled()


def test_an_added_disk_gets_its_folders_plex_and_nzbget_and_takes_the_next_film(world):
    two_shared(world)
    world.mount("garage", 200, 900)

    world.add("garage")

    assert world.row("garage")["shared"] == 1
    assert str(world.disks["garage"].path / "films") in world.plex.sections["1"].folders
    assert str(world.disks["garage"].path / "tv") in world.plex.sections["2"].folders
    world.ask_for_film("Night Ferry")
    world.arrive()
    assert world.disks_with("Night Ferry") == ["garage"]
    world.days(3)
    world.assert_settled()


def test_a_disk_plex_knows_by_another_path_is_added_once_the_path_is_typed(world):
    two_shared(world)
    world.mount("garage", 200, 900)
    # Plex has the disk under another name, and not under mediaman's.
    theirs = world.alias_for_plex("garage")

    adding.begin(world.conn, str(world.disks["garage"].path), "garage")
    world.run(4)
    assert json.loads(world.row("garage")["setup"])["plex"]["code"] == "plex_cannot_find"

    adding.retry(world.conn, world.disk_id("garage"), str(theirs))
    world.until_set_up("garage")

    assert str(theirs / "films") in world.plex.sections["1"].folders


def test_a_disk_taken_out_is_emptied_said_to_be_safe_and_leaves_without_a_question(world):
    two_shared(world)
    world.film("Old Harbour", "archive")
    world.film("Glass Hill", "archive")
    world.show("Orbit Seven", "archive")

    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(12)

    assert world.row("archive")["state"] == "empty"
    assert ("unplug", "archive") in world.letters
    for name in ("Old Harbour", "Glass Hill", "Orbit Seven"):
        assert world.disks_with(name) == ["passport"] and world.plays(name)
    world.unplug("archive")
    world.run(6)

    assert world.conn.execute("SELECT name FROM engine_disks").fetchall()[0]["name"] == "passport"
    assert world.conn.execute("SELECT COUNT(*) FROM engine_disks").fetchone()[0] == 1
    assert [what for what, _ in world.letters] == ["unplug"]
    world.days(3)
    world.assert_settled()


def test_too_little_room_is_said_first_and_a_cancel_changes_nothing(world):
    two_shared(world)
    for name in ("Old Harbour", "Glass Hill", "Orbit Nine", "Long Winter"):
        world.film(name, "archive")
    world.fill("passport", leaving=25)
    before = {name: world.files(name) for name in ("Old Harbour", "Long Winter")}

    found = emptying.would(world.conn, world.disk_id("archive"))

    assert not found.fits and found.evicts == 2 and found.short_bytes > 0
    world.days(3)
    assert world.row("archive")["state"] == "in_use"
    assert {name: world.files(name) for name in before} == before

    found = emptying.would(world.conn, world.disk_id("archive"))
    emptying.stop_using(world.conn, world.disk_id("archive"), evict=True, seen=found.seen)
    world.run(20)

    assert world.row("archive")["state"] == "empty"
    assert world.files("Old Harbour") == [] == world.files("Glass Hill")
    assert world.disks_with("Orbit Nine") == ["passport"] == world.disks_with("Long Winter")
    world.days(3)
    world.assert_settled()
