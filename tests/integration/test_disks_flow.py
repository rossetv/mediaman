"""Whole journeys across several disks, the real parts running together over real files."""

from __future__ import annotations

import errno
import json
import os
import shutil
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from mediaman.domain.disks import absence, adding, emptying, moves
from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey, TitleStatus
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.importing.transfer import Failed, Failure
from mediaman.domain.engine.library import parted, store
from mediaman.domain.eviction import across, line, preview
from mediaman.domain.eviction import run as eviction
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.library.scanner.repository._protection import is_protected
from mediaman.web.routes.dashboard._data import space_reading
from mediaman.web.routes.dashboard._lists import reclaimable_lines
from mediaman.web.routes.watch import all_titles, title_admin
from tests.helpers.disks import KEEP_FREE, KEY, UNIT, World

HOUR = 3600
DAY = 24 * HOUR


def held_off(world: World) -> None:
    world.monkeypatch.setenv("MEDIAMAN_AUTO_MOVE", "off")


MOVING = pytest.mark.parametrize(
    "moving", [lambda world: None, held_off], ids=["moving", "moving-held-off"]
)


def assert_settled(world: World, moving) -> None:
    world.assert_settled()
    assert moving is not held_off or world.moves() == []


@pytest.fixture
def world(conn, tmp_path, monkeypatch, fake_http, fake_response):
    made = World(conn, tmp_path, monkeypatch, fake_http, fake_response)
    yield made
    made.close()


def two_shared(world: World, *, films: int = 200, tv: int = 200, speed: int = 500) -> None:
    """Films were on "passport" and TV on "archive"; both now serve every library."""
    world.mount("passport", films, speed)
    world.mount("archive", tv, 100)
    world.as_it_was(films="passport", tv="archive")
    world.share("passport")
    world.share("archive")


@MOVING
def test_films_use_the_tv_disk_when_the_films_disk_is_full(world, moving):
    moving(world)
    two_shared(world)
    world.film("Old Harbour", "passport")
    world.fill("passport")

    world.ask_for_film("Night Ferry")
    world.arrive()

    assert world.disks_with("Night Ferry") == ["archive"]
    assert world.files("Old Harbour") and world.plays("Night Ferry")
    world.days(3)
    assert_settled(world, moving)


def three(world: World) -> None:
    """ "passport" the fastest, then "flash", then "archive", all shared."""
    two_shared(world)
    world.mount("flash", 200, 250)
    world.add("flash")


@MOVING
def test_a_new_film_goes_to_the_fastest_disk_and_then_to_the_next(world, moving):
    moving(world)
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
    assert_settled(world, moving)


@MOVING
def test_two_downloads_at_once_land_on_two_disks_and_leave_room_on_both(world, moving):
    moving(world)
    two_shared(world)
    world.fill("passport", leaving=15)

    world.ask_for_film("Night Ferry")
    world.ask_for_film("Old Harbour")

    assert world.headed_for() == ["archive", "passport"]
    assert world.arrive() == 2
    for disk in world.disks.values():
        assert disk.size - disk.used() // UNIT >= KEEP_FREE
    world.days(3)
    assert_settled(world, moving)


@MOVING
def test_with_no_room_anywhere_just_enough_goes_and_a_kept_film_stays(world, moving):
    moving(world)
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


@pytest.mark.parametrize(
    ("leaving", "stay"),
    [(4.9, {"Orbit Nine", "Glass Hill"}), (0.9, {"Glass Hill"})],
    ids=["from-the-start", "once-a-film-went"],
)
def test_a_film_is_downloaded_where_only_a_little_room_is_lacking(world, leaving, stay):
    held_off(world)
    two_shared(world)
    world.film("Orbit Nine", "archive", 4)
    world.film("Glass Hill", "archive", 4)
    world.fill("passport")
    world.fill("archive", leaving=leaving)

    world.ask_for_film("Night Ferry", 5)
    world.run(3)
    world.arrive()

    assert world.plays("Night Ferry")
    assert {name for name in ("Orbit Nine", "Glass Hill") if world.files(name)} == stay
    world.days(3)
    world.assert_settled()


def test_another_copy_of_a_film_comes_where_there_is_no_room_for_it_beside_the_old_one(world):
    held_off(world)
    two_shared(world)
    world.film("Long Winter", "archive", 5)
    world.film("Orbit Nine", "archive", 5)
    # Really written, so that the disk gets something back for it.
    (world.disks["archive"].path / "films/Long Winter/Long Winter.mkv").write_bytes(b"x" * 5 * UNIT)
    # Enough once the old copy is gone, and not with both there.
    world.fill("passport")
    world.fill("archive", leaving=3)

    world.take_another_copy("Long Winter", 5)
    world.run(3)
    world.arrive()

    assert world.grabs() == [("Long.Winter.2019.1080p.WEB-DL.x264-NEW", "imported")]
    assert world.plays("Long Winter")
    world.days(3)
    world.assert_settled()


def both_full(world: World) -> None:
    """Moving held off, and no room on either of the disks filled up to here."""
    for name in world.disks:
        world.fill(name)


def test_a_show_somebody_is_partway_through_outlasts_an_older_film_on_another_disk(world):
    held_off(world)
    two_shared(world)
    world.show("Orbit Seven", "passport", season=1, size=12)
    world.show("Orbit Seven", "passport", season=2, size=12)
    world.film("Glass Hill", "archive", 12)
    world.untouched_for(1.5, "Orbit Seven", season=1)
    world.untouched_for(800, "Orbit Seven", season=2)
    world.untouched_for(300, "Glass Hill")
    both_full(world)

    world.ask_for_film("Night Ferry")
    world.run(3)
    world.arrive()

    assert world.plays("Night Ferry") and world.files("Glass Hill") == []
    assert len(world.files("Orbit Seven")) == 4
    world.days(3)
    world.assert_settled()


def a_show_on_two_disks(world: World) -> None:
    """The first season, the most of it, on "passport" and the second on "archive"."""
    held_off(world)
    two_shared(world)
    world.show("Orbit Seven", "passport", season=1, size=30)
    world.show("Orbit Seven", "archive", season=2, size=4)
    world.untouched_for(501, "Orbit Seven", season=1)
    world.untouched_for(500, "Orbit Seven", season=2)


def test_only_the_last_season_on_the_disk_that_needs_the_room_goes(world):
    held_off(world)
    two_shared(world)
    for season, disk, size in ((1, "passport", 12), (2, "passport", 12), (3, "archive", 4)):
        world.show("Orbit Seven", disk, season=season, size=size)
        world.untouched_for(500, "Orbit Seven", season=season)
    both_full(world)

    world.ask_for_film("Night Ferry")
    world.run(3)
    world.arrive()

    assert world.plays("Night Ferry")
    assert len(world.files("Orbit Seven/Season 1")) == len(world.files("Orbit Seven/Season 3")) == 2
    assert world.files("Orbit Seven/Season 2") == []
    world.days(3)
    world.assert_settled()


def test_a_show_untouched_longest_gives_up_its_season_there_before_a_newer_film(world):
    a_show_on_two_disks(world)
    world.film("Glass Hill", "passport", 12)
    world.untouched_for(2, "Glass Hill")
    both_full(world)
    first = world.media_id("Orbit Seven/Season 1")

    world.ask_for_film("Night Ferry")
    told = everything_that_would_go(world)
    world.run(3)
    world.arrive()

    assert (told.ids, told.count, told.today.count) == ((first,), 1, 1)
    assert world.plays("Night Ferry") and world.files("Glass Hill")
    assert world.disks_with("Orbit Seven") == ["archive"]
    world.days(3)
    world.assert_settled()


def everything_that_would_go(world: World) -> preview.Preview:
    return preview.would_go(
        world.conn, {}, secret_key="x", now=world.now, read_sessions=list, every=True
    )


@pytest.mark.parametrize("when", ["lately", "now"])
def test_a_show_whose_later_season_is_watched_on_another_disk_stays_whole(world, when):
    a_show_on_two_disks(world)
    world.film("Glass Hill", "passport", 12)
    world.untouched_for(300, "Glass Hill")
    if when == "lately":
        world.untouched_for(1.5, "Orbit Seven", season=2)
    else:
        world.plex.watching = {world.item_of("Orbit Seven S02E01").key}
    both_full(world)

    world.ask_for_film("Night Ferry")
    world.run(3)
    world.arrive()

    assert world.plays("Night Ferry") and world.files("Glass Hill") == []
    assert len(world.files("Orbit Seven")) == 4


def test_a_later_season_kept_on_another_disk_holds_only_itself(world):
    a_show_on_two_disks(world)
    world.keep("Orbit Seven/Season 2")
    both_full(world)

    world.ask_for_film("Night Ferry")
    world.run(3)
    world.arrive()

    assert world.plays("Night Ferry") and world.disks_with("Orbit Seven") == ["archive"]


def test_what_can_be_freed_counts_a_season_whose_later_one_is_on_another_disk(world):
    a_show_on_two_disks(world)
    both_full(world)
    film = world.ask_for_film("Night Ferry")
    show = world.conn.execute("SELECT show_rating_key FROM media_items").fetchone()[0]
    cfg = eviction.read_eviction_config(world.conn)

    largest = allowance.room_after_removals(world.conn, film, TitleKey("movie", 0))([film.title_id])
    _, freed = all_titles._line(world.conn)

    assert largest > 15 * UNIT
    assert title_admin._evicts(world.conn, world.root("passport", "movie").path, 15 * UNIT, cfg)
    assert freed[f"show:{show}"] > 30 * UNIT


def reclaimable(world: World) -> dict:
    """What the Reclaimable tab lists: each disk's titles in the order they go, and those that stay."""
    nobody = PlayingNow(frozenset(), frozenset(), True)
    storage = line.available(world.conn, playing=nobody, now=world.now)
    cfg = eviction.read_eviction_config(world.conn)
    return reclaimable_lines(world.conn, storage, cfg, [], 10)


def test_a_season_is_said_to_go_after_a_later_one_on_its_own_disk_only(world):
    a_show_on_two_disks(world)
    world.show("Orbit Seven", "archive", season=3, size=4)
    world.untouched_for(500, "Orbit Seven", season=3)

    listed = reclaimable(world)

    archive, passport = listed["disks"]
    assert [(i["season_number"], i["after_season"]) for i in archive["items"]] == [
        (3, None),
        (2, 3),
    ]
    assert [(i["season_number"], i["after_season"]) for i in passport["items"]] == [(1, None)]
    assert (listed["summary"]["titles"], listed["not_reclaimable"]) == (1, [])


def shut(world: World, name: str) -> Path:
    """The folder of the title's files, in which mediaman may not write."""
    disk, _, path = world.files(name)[0].partition("/")
    folder = (world.disks[disk].path / path).parent
    os.chmod(folder, 0o555)
    return folder


@pytest.mark.parametrize("what", ["a film", "a later season", "all of a disk"])
def test_what_mediaman_may_not_delete_holds_up_no_download_while_another_disk_can_give(
    world, unlocked, what
):
    held_off(world)
    two_shared(world)
    if what == "a later season":
        for season in (1, 2):
            world.show("Orbit Nine", "passport", season=season, size=12)
            world.untouched_for(300, "Orbit Nine", season=season)
        shut(world, "Orbit Nine/Season 2")
    else:
        world.film("Orbit Nine", "passport", 12)
        world.untouched_for(300, "Orbit Nine")
        shut(world, "Orbit Nine")
    if what == "all of a disk":
        world.film("Long Winter", "passport", 12)
        world.untouched_for(290, "Long Winter")
        shut(world, "Long Winter")
    world.film("Glass Hill", "archive", 12)
    world.untouched_for(200, "Glass Hill")
    both_full(world)
    stay = [*world.files("Orbit Nine"), *world.files("Long Winter")]
    goes = world.media_id("Glass Hill")
    archive, passport = reclaimable(world)["disks"]
    _, freed = all_titles._line(world.conn)

    world.ask_for_film("Night Ferry")
    told = everything_that_would_go(world)
    world.run(3)
    world.arrive()

    assert ([i["media_item_id"] for i in archive["items"]], passport["items"]) == ([goes], [])
    assert (told.ids, list(freed)) == ((goes,), [f"id:{goes}"])
    assert world.plays("Night Ferry") and world.files("Glass Hill") == []
    assert [*world.files("Orbit Nine"), *world.files("Long Winter")] == stay
    world.days(3)
    world.assert_settled()


@pytest.mark.parametrize("other", ["archive", "garage"], ids=["same-disk", "another-disk"])
def test_a_film_whose_old_copy_cannot_be_deleted_holds_up_no_download(world, unlocked, other):
    two_shared(world)
    world.film("Orbit Nine", "passport", 12)
    world.untouched_for(300, "Orbit Nine")
    lock(world, "passport")
    emptying.stop_using(world.conn, world.disk_id("passport"))
    world.run(12)
    assert world.disks_with("Orbit Nine") == ["archive", "passport"]
    held_off(world)
    if other == "garage":
        world.mount("garage", 200, 100)
        world.add("garage")
    world.film("Glass Hill", other, 12)
    world.untouched_for(200, "Glass Hill")
    both_full(world)

    goes = world.media_id("Glass Hill")
    listed = [i["media_item_id"] for disk in reclaimable(world)["disks"] for i in disk["items"]]

    world.ask_for_film("Night Ferry")
    told = everything_that_would_go(world)
    world.run(3)
    world.arrive()

    assert (listed, told.ids) == ([goes], (goes,))
    assert world.plays("Night Ferry") and world.files("Glass Hill") == []
    assert world.disks_with("Orbit Nine") == ["archive", "passport"]

    world.unplug("passport")
    a_week_without_an_answer(world, "passport")
    world.film("Long Winter", other, 12)
    world.untouched_for(100, "Long Winter")
    both_full(world)
    world.ask_for_film("Old Harbour")
    world.run(3)
    world.arrive()

    assert world.plays("Old Harbour") and "archive" not in world.disks_with("Orbit Nine")


@pytest.mark.parametrize(("first", "second"), [("passport", "archive"), ("archive", "passport")])
def test_where_a_removal_is_refused_and_the_rest_there_is_not_enough_another_disk_gives(
    world, first, second
):
    held_off(world)
    two_shared(world)
    for name, disk, size, days in (
        ("Orbit Nine", first, 12, 300),
        ("Long Winter", first, 4, 290),
        ("Glass Hill", second, 12, 200),
        ("Long Road", second, 12, 100),
    ):
        world.film(name, disk, size)
        world.untouched_for(days, name)
    both_full(world)
    refused, evict = world.media_id("Orbit Nine"), eviction._Pass.evict

    def refusing(self, candidate, *args, **given):
        named = candidate.media_item_id == refused
        return None if named else evict(self, candidate, *args, **given)

    world.monkeypatch.setattr(eviction._Pass, "evict", refusing)

    world.ask_for_film("Night Ferry")
    world.run(3)

    assert world.files("Glass Hill") == [] and world.headed_for() == [second]
    assert world.conn.execute("SELECT * FROM eviction_notices").fetchall() == []
    world.arrive()
    world.run(15)

    assert world.plays("Night Ferry") and world.disks_with("Night Ferry") == [second]
    assert all(world.files(name) for name in ("Orbit Nine", "Long Winter", "Long Road"))
    world.assert_settled()


def test_no_more_goes_than_two_downloads_need_where_a_removal_is_refused_and_space_comes_late(
    world,
):
    held_off(world)
    two_shared(world)
    films = {"Orbit Nine": 300, "Glass Hill": 200, "Long Road": 100, "Long Winter": 90}
    for name, days in films.items():
        world.film(name, "archive" if name == "Orbit Nine" else "passport", 12)
        world.untouched_for(days, name)
    both_full(world)
    refused, evict = world.media_id("Orbit Nine"), eviction._Pass.evict
    snapshot = world.disks["passport"]
    full = snapshot.other

    def evict_late(self, candidate, *args, **given):
        if candidate.media_item_id == refused:
            return None
        freed = evict(self, candidate, *args, **given)
        snapshot.other += 12
        return freed

    world.monkeypatch.setattr(eviction._Pass, "evict", evict_late)

    world.ask_for_film("Night Ferry")
    world.ask_for_film("Old Harbour")
    world.run(3)
    snapshot.other = full
    world.run(12)
    world.arrive()

    assert world.plays("Night Ferry") and world.plays("Old Harbour")
    assert [bool(world.files(name)) for name in films] == [True, False, False, True]


def a_film_on_each_where_space_comes_late(world: World, first: str, second: str) -> None:
    """ "Glass Hill" goes first, from the disk *first*, which does not give its space back at once."""
    held_off(world)
    two_shared(world)
    for name, disk, days in (("Glass Hill", first, 200), ("Long Road", second, 100)):
        world.film(name, disk, 12)
        world.untouched_for(days, name)
    both_full(world)
    evict = eviction._Pass.evict

    def evict_late(self, candidate, detail, disk, **given):
        freed = evict(self, candidate, detail, disk, **given)
        if f"/{first}/" in disk.disk_key:
            world.disks[first].other += 12
        return freed

    world.monkeypatch.setattr(eviction._Pass, "evict", evict_late)


TWO = pytest.mark.parametrize(
    ("first", "second"), [("passport", "archive"), ("archive", "passport")]
)


@TWO
def test_a_film_waits_for_space_that_comes_late_and_costs_no_title_on_another_disk(
    world, first, second
):
    a_film_on_each_where_space_comes_late(world, first, second)

    world.ask_for_film("Night Ferry")
    world.run(6)
    world.disks[first].other -= 12
    world.run(12)
    world.arrive()

    assert world.plays("Night Ferry") and world.disks_with("Night Ferry") == [first]
    assert world.files("Glass Hill") == [] and world.files("Long Road")


@TWO
def test_a_film_gets_its_room_elsewhere_where_the_space_never_comes(world, first, second):
    a_film_on_each_where_space_comes_late(world, first, second)

    world.ask_for_film("Night Ferry")
    world.run(6)
    assert world.files("Glass Hill") == [] and world.files("Long Road")
    world.run(20)
    world.arrive()

    assert world.plays("Night Ferry") and world.disks_with("Night Ferry") == [second]
    [notice] = world.conn.execute("SELECT kind, disk_key FROM eviction_notices").fetchall()
    assert notice["kind"] == "stopped" and f"/{first}/" in notice["disk_key"]


def test_where_only_what_mediaman_may_not_delete_is_left_its_folder_is_named(world, unlocked):
    held_off(world)
    two_shared(world)
    world.film("Orbit Nine", "passport", 12)
    world.untouched_for(300, "Orbit Nine")
    folder = shut(world, "Orbit Nine")
    world.fill("passport")
    world.fill("archive", leaving=-KEEP_FREE)

    world.look_for_film("Night Ferry", user="viewer")
    world.run(3)

    words = (
        f"mediaman can’t write to {folder}, so nothing there can be evicted. Check its permissions."
    )
    assert world.row_of("Night Ferry", admin=True)["room"]["shut"] == words
    assert "Orbit Nine" not in json.dumps(world.row_of("Night Ferry", admin=False))
    assert words in [n.get("say") for n in space_reading(world.conn, KEY).stats["notices"]]
    assert [i["title"] for i in reclaimable(world)["not_reclaimable"]] == ["Orbit Nine"]
    written = world.conn.execute("SELECT detail FROM audit_log WHERE action = 'eviction_waiting'")
    assert [detail for (detail,) in written] == ["for:Night Ferry"]

    os.chmod(folder, 0o755)
    world.run(12)
    world.arrive()

    assert world.plays("Night Ferry") and world.files("Orbit Nine") == []


def test_the_preview_tells_the_limit_that_lets_a_second_film_in_beside_the_first(world):
    held_off(world)
    two_shared(world)
    world.film("Glass Hill", "passport", 12)
    world.film("Long Road", "passport", 12)
    world.untouched_for(300, "Glass Hill")
    world.untouched_for(200, "Long Road")
    world.limit(1)
    both_full(world)
    world.ask_for_film("Night Ferry")
    world.ask_for_film("Old Harbour")

    told = preview.would_go(
        world.conn, {"daily_limit_gb": 14}, secret_key="x", now=world.now, read_sessions=list
    )

    assert told.today.count == 1
    [held] = told.held
    assert 23 < (held.limit_gb or 0) <= 25


def test_a_later_season_on_a_disk_that_is_away_holds_nothing_back(world):
    a_show_on_two_disks(world)
    world.unplug("archive")
    world.wait_out("archive", HOUR)
    world.coming_back("archive")
    world.fill("passport")

    world.ask_for_film("Night Ferry")
    world.run(3)
    world.arrive()

    assert world.plays("Night Ferry")
    world.plug("archive")
    world.days(3)
    assert world.disks_with("Orbit Seven") == ["archive"] and world.plays("Orbit Seven")
    world.assert_settled()


def test_what_the_limit_of_the_day_holds_is_told_and_let_go_by_a_press(world):
    held_off(world)
    two_shared(world)
    world.film("Orbit Nine", "archive", 12)
    world.film("Glass Hill", "passport", 12)
    world.untouched_for(300, "Orbit Nine")
    world.untouched_for(200, "Glass Hill")
    world.limit(10)
    both_full(world)

    world.look_for_film("Night Ferry", user="viewer")
    world.run(2)

    [notice] = world.conn.execute("SELECT * FROM eviction_notices").fetchall()
    assert (notice["kind"], notice["for_title"]) == ("limit", "Night Ferry")
    assert "/archive/" in notice["disk_key"]
    assert "archive" in json.dumps(world.row_of("Night Ferry", admin=True))
    said = json.dumps(world.row_of("Night Ferry", admin=False))
    assert "archive" not in said and "passport" not in said

    eviction.allow_more_today(world.conn, notice["disk_key"], world.now)
    world.run(2)
    world.arrive()

    assert world.files("Orbit Nine") == [] and world.files("Glass Hill")
    assert world.plays("Night Ferry")
    world.days(3)
    world.assert_settled()


def test_where_nothing_may_go_from_any_disk_the_wait_is_told(world):
    held_off(world)
    two_shared(world)
    world.film("Orbit Nine", "archive")
    world.film("Glass Hill", "passport")
    world.keep("Orbit Nine")
    world.keep("Glass Hill")
    both_full(world)

    world.ask_for_film("Night Ferry")
    world.run(3)

    [notice] = world.conn.execute("SELECT kind, for_title FROM eviction_notices").fetchall()
    assert tuple(notice) == ("waiting", "Night Ferry")
    assert world.files("Orbit Nine") and world.files("Glass Hill")


def test_a_look_reads_each_disk_as_often_for_ten_downloads_that_wait_as_for_one(world, monkeypatch):
    held_off(world)
    two_shared(world)
    world.film("Orbit Nine", "archive")
    world.film("Glass Hill", "passport")
    world.limit(1)
    both_full(world)
    read: list[str] = []

    def line_for(conn, disk, **given):
        read.append(disk.disk_key)
        return line.line_for(conn, disk, **given)

    monkeypatch.setattr(across, "line_for", line_for)

    world.ask_for_film("Night Ferry 0")
    world.run(1)
    read.clear()
    world.run(1)
    for_one = len(read)
    for number in range(1, 10):
        world.ask_for_film(f"Night Ferry {number}")
    world.run(1)
    read.clear()
    world.run(1)

    assert 0 < len(read) == for_one


def test_the_preview_reads_each_disk_as_often_for_three_that_wait_as_for_one(world, monkeypatch):
    held_off(world)
    two_shared(world)
    world.film("Orbit Nine", "archive")
    world.film("Glass Hill", "passport")
    world.limit(1)
    both_full(world)
    read: list[str] = []

    def line_for(conn, disk, **given):
        read.append(disk.disk_key)
        return line.line_for(conn, disk, **given)

    monkeypatch.setattr(across, "line_for", line_for)

    def reads() -> int:
        read.clear()
        preview.would_go(
            world.conn, {"daily_limit_gb": 20}, secret_key="x", now=world.now, read_sessions=list
        )
        return len(read)

    world.ask_for_film("Night Ferry 0")
    for_one = reads()
    for number in range(1, 3):
        world.ask_for_film(f"Night Ferry {number}")

    assert 0 < reads() == for_one


def a_third_out_and_the_others_full(world: World) -> None:
    held_off(world)
    three(world)
    world.film("Orbit Nine", "archive", 12)
    world.film("Glass Hill", "passport", 12)
    world.untouched_for(300, "Orbit Nine")
    world.untouched_for(200, "Glass Hill")
    world.unplug("flash")
    world.fill("passport")
    world.fill("archive")


def test_a_film_asked_for_before_any_copy_was_there_makes_room_while_a_disk_is_away(world):
    a_third_out_and_the_others_full(world)
    world.wait_out("flash", HOUR)

    world.look_for_film("Long Winter")
    world.run(3)
    # Nobody asked for it, and the disk may bring room with it.
    assert world.files("Orbit Nine") and world.files("Glass Hill")

    world.look_for_film("Night Ferry", user="viewer")
    world.run(3)
    world.arrive()

    assert world.plays("Night Ferry") and world.files("Orbit Nine") == []
    assert world.files("Glass Hill") and world.files("Long Winter") == []


def test_a_download_of_a_film_asked_for_is_made_room_for_again_while_a_disk_is_away(world):
    a_third_out_and_the_others_full(world)
    world.wait_out("flash", HOUR)
    world.film("Long Road", "archive", 12)
    world.untouched_for(100, "Long Road")
    world.fill("archive")
    world.look_for_film("Night Ferry", user="viewer")
    world.run(3)
    assert world.headed_for() == ["archive"] and world.files("Long Road")
    # The room made is no longer taken for space that is only late.
    world.run(15)

    world.fill("archive")
    world.run(3)
    world.arrive()

    assert world.plays("Night Ferry") and world.files("Long Road") == []
    assert world.files("Glass Hill")


def test_what_mediaman_looks_for_makes_room_again_once_a_disk_counts_as_gone(world):
    a_third_out_and_the_others_full(world)
    a_week_without_an_answer(world, "flash")
    assert world.row("flash")["state"] == "gone"

    world.look_for_film("Night Ferry")
    world.run(3)
    world.arrive()

    assert world.plays("Night Ferry") and world.files("Orbit Nine") == []
    assert world.files("Glass Hill")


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


def test_a_month_of_new_films_leaves_the_newest_on_the_fastest_disk_and_so_on_down(world):
    world.mount("garage", 120, 100)
    world.mount("archive", 400, 60)
    world.as_it_was(films="garage", tv="archive")
    world.share("garage")
    world.share("archive")
    world.mount("flash", 120, 250)
    world.add("flash")
    world.mount("passport", 120, 500)
    world.add("passport")

    # Beside the 30 each of the first three keeps ready, it has room for two.
    films = [f"Film {letter}" for letter in "ABCDEFGH"]
    for film in films:
        world.film(film, "passport", size=30)
        world.run(5)
        world.now += timedelta(days=4)

    disks = ("archive",) * 2 + ("garage",) * 2 + ("flash",) * 2 + ("passport",) * 2
    assert [world.disks_with(film) for film in films] == [[disk] for disk in disks]
    assert all(world.plays(film) for film in films)
    moved = len(world.moves())
    world.days(2)
    assert len(world.moves()) == moved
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
    world.days(3)
    world.assert_settled()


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


def test_subtitles_and_artwork_come_along_from_a_disk_that_is_emptied(world):
    two_shared(world)
    world.film("Old Harbour", "archive")
    world.show("Orbit Seven", "archive")
    beside = {
        "films/Old Harbour": ["Old Harbour.English.srt", "Subs/English.srt", "poster.jpg"],
        "tv/Orbit Seven": ["poster.jpg", "Season 1/season01-poster.jpg"],
    }
    paths = [f"{folder}/{name}" for folder, names in beside.items() for name in names]
    for path in paths:
        file = world.disks["archive"].path / path
        file.parent.mkdir(exist_ok=True)
        file.write_text(path)

    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(14)

    assert world.row("archive")["state"] == "empty"
    for path in paths:
        assert (world.disks["passport"].path / path).read_text() == path
    for folder in beside:
        assert not (world.disks["archive"].path / folder).exists()
    world.days(3)
    world.assert_settled()


def lock(world: World, name: str) -> None:
    """No folder in the disk's libraries lets anything be written or deleted, as on one that
    fails and turned read-only."""
    _set_mode(world.disks[name].path, 0o555)


def _set_mode(top: Path, mode: int) -> None:
    for folder, _, _ in os.walk(top):
        if folder != str(top):
            os.chmod(folder, mode)


@pytest.fixture
def unlocked(world):
    """What a test locked can be cleared away after it."""
    yield
    for disk in world.disks.values():
        _set_mode(disk.path, 0o755)
        _set_mode(disk.shelf, 0o755)


def unreadable(world: World, *names: str) -> None:
    """The files with one of *names* in their path cannot be read any more."""
    real = moves.copy_whole

    def copy_whole(source, target, **kwargs):
        if any(name in source for name in names):
            return Failed(Failure.IO_ERROR, "Input/output error", errno.EIO, "source")
        return real(source, target, **kwargs)

    world.monkeypatch.setattr(moves, "copy_whole", copy_whole)


def left_on(world: World, name: str) -> dict[str, list[str]]:
    found = emptying.left(world.conn, world.disk_id(name))
    assert found.rest_moved == bool(found.stays)
    return {why.code: why.names for why in found.stays}


def test_the_titles_of_a_disk_that_lets_nothing_be_deleted_move_all_the_same(world, unlocked):
    two_shared(world)
    world.film("Old Harbour", "archive")
    world.show("Orbit Seven", "archive")
    world.keep("Old Harbour")
    item = world.item_of("Old Harbour")
    item.view_count, item.view_offset = 2, 1234
    (world.disks["archive"].path / "films/Old Harbour/poster.jpg").write_bytes(b"x")
    lock(world, "archive")

    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(12)

    episodes = [f"Orbit Seven, Season 1, Episode {n}" for n in (1, 2)]
    assert left_on(world, "archive") == {"delete_failed": ["Old Harbour", *episodes]}
    assert world.letters == [("unplug", "archive")]
    world.unplug("archive")
    a_week_without_an_answer(world, "archive")
    world.days(3)

    for name in ("Old Harbour", "Orbit Seven"):
        assert "passport" in world.disks_with(name) and world.plays(name)
    assert (world.disks["passport"].path / "films/Old Harbour/poster.jpg").exists()
    assert world.item_of("Old Harbour") is item
    assert (item.view_count, item.view_offset) == (2, 1234)
    assert is_protected(world.conn, world.media_id("Old Harbour"))
    assert world.grabs() == []
    world.assert_settled()


@pytest.mark.parametrize("used_on", [False, True], ids=["emptied", "used on"])
def test_old_files_go_once_their_disk_lets_them_be_deleted(world, unlocked, used_on):
    two_shared(world)
    world.film("Old Harbour", "archive")
    world.show("Orbit Seven", "archive")
    beside = world.disks["archive"].path / "films/Old Harbour"
    (beside / "Subs").mkdir()
    for name in ("poster.jpg", "Subs/English.srt"):
        (beside / name).write_bytes(b"x")
    lock(world, "archive")
    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(12)
    if used_on:
        emptying.keep_using(world.conn, world.disk_id("archive"))
    asked_plex = Mock(wraps=parted._in_plex)
    world.monkeypatch.setattr(parted, "_in_plex", asked_plex)
    world.days(2)
    assert world.disks_with("Old Harbour") == ["archive", "passport"]
    asked_plex.assert_not_called()

    _set_mode(world.disks["archive"].path, 0o755)
    world.days(2)

    assert world.row("archive")["state"] == ("in_use" if used_on else "empty")
    for name in ("Old Harbour", "Orbit Seven"):
        assert world.disks_with(name) == ["passport"] and world.plays(name)
    assert not beside.exists()
    there = world.disks["passport"].path / "films/Old Harbour"
    assert (there / "poster.jpg").exists() and (there / "Subs/English.srt").exists()
    world.assert_settled()


def test_an_old_side_file_that_is_no_longer_what_was_copied_stays(world, unlocked):
    two_shared(world)
    world.film("Old Harbour", "archive")
    beside = world.disks["archive"].path / "films/Old Harbour"
    (beside / "poster.jpg").write_bytes(b"old")
    (beside / "notes.txt").write_bytes(b"old")
    lock(world, "archive")
    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(4)

    (beside / "poster.jpg").write_bytes(b"new and longer")
    (world.disks["passport"].path / "films/Old Harbour/notes.txt").unlink()
    _set_mode(world.disks["archive"].path, 0o755)
    world.run(6)

    assert sorted(f.name for f in beside.iterdir()) == ["notes.txt", "poster.jpg"]
    assert list(left_on(world, "archive")) == ["old_copy"]


def test_a_title_has_its_old_file_back_when_the_disk_of_its_new_copy_dies(world, unlocked):
    three(world)
    names = ("Old Harbour", "Glass Hill", "Orbit Seven")
    world.film("Old Harbour", "archive")
    world.film("Glass Hill", "archive")
    world.show("Orbit Seven", "archive")
    world.keep("Old Harbour")
    lock(world, "archive")
    world.fill("flash")
    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(12)
    assert [world.disks_with(name) for name in names] == [["archive", "passport"]] * 3

    world.disks["flash"].other = 0
    world.unplug("passport")
    a_week_without_an_answer(world, "passport")
    world.days(2)

    assert world.row("passport")["state"] == "gone" and world.downloads.sent == []
    assert [world.disks_with(name) for name in names] == [["archive", "flash", "passport"]] * 3
    assert all(world.in_library(name) and world.plays(name) for name in names)
    assert is_protected(world.conn, world.media_id("Old Harbour"))
    assert list(left_on(world, "archive")) == ["delete_failed"]


def test_what_cannot_be_read_is_downloaded_again_once_and_its_old_file_goes(world):
    two_shared(world)
    world.film("Old Harbour", "archive")
    world.film("Glass Hill", "archive")
    world.show("Orbit Seven", "archive")
    world.keep("Old Harbour")
    item = world.item_of("Old Harbour")
    item.view_count, item.view_offset = 2, 1234
    # Better than the one that can be had, and worth nothing.
    world.conn.execute("UPDATE engine_movie_files SET quality_name = 'Bluray-1080p'")
    world.conn.commit()
    unreadable(world, "Old Harbour", "Seven S01E02")

    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(12)

    assert left_on(world, "archive") == {
        "again": ["Old Harbour", "Orbit Seven, Season 1, Episode 2"]
    }
    assert world.letters == [("unplug", "archive")]
    assert world.disks_with("Glass Hill") == ["passport"]
    assert world.files("Old Harbour") == ["archive/films/Old Harbour/Old Harbour.mkv"]
    assert world.headed_for() == ["passport", "passport"]

    world.plex.watching = {item.key}
    assert world.arrive() == 2
    # Nothing keeps it here but that the new copy is watched.
    assert "archive" in world.disks_with("Old Harbour") and world.disks_with("Orbit Seven")
    assert left_on(world, "archive") == {}
    world.plex.watching = set()
    world.days(3)

    assert world.row("archive")["state"] == "empty"
    for name in ("Old Harbour", "Orbit Seven"):
        assert world.disks_with(name) == ["passport"] and world.plays(name)
    assert world.item_of("Old Harbour") is item
    assert (item.view_count, item.view_offset) == (2, 1234)
    assert is_protected(world.conn, world.media_id("Old Harbour"))
    assert len(world.downloads.sent) == 2
    world.assert_settled()


def test_a_film_that_cannot_be_read_or_deleted_is_got_again_and_its_old_file_named(world, unlocked):
    two_shared(world)
    world.film("Old Harbour", "archive")
    unreadable(world, "Old Harbour")
    lock(world, "archive")
    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(6)
    assert left_on(world, "archive") == {"again": ["Old Harbour"]}

    assert world.arrive() == 1
    world.days(3)

    assert left_on(world, "archive") == {"delete_failed": ["Old Harbour"]}
    assert len(world.downloads.sent) == 1
    emptying.keep_using(world.conn, world.disk_id("archive"))
    world.days(2)
    assert world.disks_with("Old Harbour") == ["archive", "passport"]
    assert len(world.downloads.sent) == 1 and world.plays("Old Harbour")


def followed(world: World) -> list[tuple]:
    """Whether each film, show, season and episode is searched for while it has no file."""
    return [
        tuple(row)
        for table in ("engine_movies", "engine_series", "engine_seasons", "engine_episodes")
        for row in world.conn.execute(f"SELECT rowid, monitored FROM {table} ORDER BY rowid")
    ]


@pytest.mark.parametrize("wanted", [1, 0], ids=["followed", "not followed"])
def test_what_cannot_be_read_and_has_no_copy_is_named_and_stays_where_it_is(world, wanted):
    two_shared(world)
    film = world.film("Old Harbour", "archive")
    world.show("Orbit Seven", "archive")
    for table in ("engine_movies", "engine_series", "engine_seasons", "engine_episodes"):
        world.conn.execute(f"UPDATE {table} SET monitored = ?", (wanted,))
    world.conn.commit()
    as_it_was = followed(world)
    world.indexer.posts.clear()
    unreadable(world, "Old Harbour", "Seven S01E02")
    before = world.files("Old Harbour")

    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(8)
    named = {"unread": ["Old Harbour", "Orbit Seven, Season 1, Episode 2"]}
    assert left_on(world, "archive") == named
    world.days(2)
    assert world.files("Old Harbour") == before
    # Asked for once, and then looked for as anything else that is not to be had.
    presses = "SELECT COUNT(*) FROM engine_search_jobs WHERE reason = 'press'"
    assert world.conn.execute(presses).fetchone()[0] == 2

    emptying.keep_using(world.conn, world.disk_id("archive"))
    world.run(2)

    assert world.files("Old Harbour") == before and world.plays("Old Harbour")
    [place] = world.conn.execute(
        "SELECT p.path FROM engine_file_places p JOIN engine_movies m ON m.file_id = p.file_id"
        " WHERE m.id = ? AND p.kind = 'movie'", (film,)
    ).fetchall()  # fmt: skip
    assert place["path"].endswith(before[0])
    assert followed(world) == as_it_was


def test_a_copy_found_later_of_a_film_that_cannot_be_read_has_room_made_for_it(world):
    two_shared(world)
    world.film("Long Winter", "passport", size=20)
    world.untouched_for(900, "Long Winter")
    world.film("Old Harbour", "archive")
    posts = dict(world.indexer.posts)
    world.indexer.posts.clear()
    unreadable(world, "Old Harbour")
    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(8)

    world.fill("passport")
    world.indexer.posts.update(posts)
    world.days(1)

    assert world.files("Long Winter") == []
    assert world.disks_with("Old Harbour") == ["passport"] and world.plays("Old Harbour")


def test_a_disk_that_dies_while_it_is_emptied_leaves_what_has_moved_in_place(world, unlocked):
    two_shared(world)
    world.film("Old Harbour", "archive", size=12)
    world.film("Glass Hill", "archive", size=4)
    lock(world, "archive")
    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(2)
    assert [m["state"] for m in world.moves()][:1] == ["done"]
    assert world.disks_with("Glass Hill") == ["archive"]

    world.unplug("archive")
    a_week_without_an_answer(world, "archive")
    world.days(3)

    assert world.row("archive")["state"] == "gone"
    assert world.plays("Old Harbour") and not world.in_library("Glass Hill")
    assert "passport" in world.disks_with("Old Harbour")
    world.assert_settled()


@pytest.mark.parametrize("begun", [True, False], ids=["while emptied", "before"])
def test_a_disk_that_lets_nothing_be_deleted_is_emptied_of_what_fits(world, unlocked, begun):
    two_shared(world)
    films = ("Old Harbour", "Glass Hill", "Orbit Nine", "Long Winter")
    for name in films:
        world.film(name, "archive")
    world.fill("passport", leaving=25)
    if not begun:
        lock(world, "archive")
    found = emptying.would(world.conn, world.disk_id("archive"))
    assert (found.evicts, found.stays) == ((2, 0) if begun else (0, 2))

    emptying.stop_using(world.conn, world.disk_id("archive"), evict=True, seen=found.seen)
    lock(world, "archive")
    world.run(12)

    moved = [name for name in films if "passport" in world.disks_with(name)]
    assert len(moved) == 2
    assert left_on(world, "archive") == {
        "delete_failed": sorted(moved),
        "no_room": sorted(set(films) - set(moved)),
    }
    assert all(world.plays(name) for name in films)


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


def seasons(world: World, name: str, disk: str, sizes: tuple[int, ...]) -> None:
    """A show on *disk* with a season of one episode for each of *sizes*."""
    world._tmdb += 1
    root = world.root(disk, "tv")
    series = world._series(name, root.id)
    for number, size in enumerate(sizes, 1):
        file = Path(root.path) / name / f"Season {number}" / f"{name} S{number:02}E01.mkv"
        file.parent.mkdir(parents=True)
        with open(file, "wb") as handle:
            handle.write(f"{name} {number}".encode())
            handle.truncate(size * UNIT)
        if number > 1:
            store.add_season(world.conn, series, number)
        episode = store.add_episode(
            world.conn, series, number, 1, air_date_utc="2020-01-01T00:00:00+00:00"
        )
        store.add_episode_file(
            world.conn,
            episode,
            f"Season {number}/{file.name}",
            world.now.isoformat(),
            size_bytes=size * UNIT,
            quality_name="WEBDL-1080p",
            root_folder_id=root.id,
            folder=name,
        )
    world.listed("show")


def test_seasons_with_leave_go_in_their_order_and_the_disk_is_emptied(world):
    two_shared(world)
    seasons(world, "Orbit Seven", "archive", (10, 10, 4))
    # Room for the first season and the last, and leave for the last two.
    world.fill("passport", leaving=15)
    archive = world.disk_id("archive")
    found = emptying.would(world.conn, archive)
    assert (found.fits, found.evicts) == (False, 2)

    emptying.stop_using(world.conn, archive, evict=True, seen=found.seen)
    world.run(20)

    assert world.files("Orbit Seven") == ["passport/tv/Orbit Seven/Season 1/Orbit Seven S01E01.mkv"]
    assert world.row("archive")["state"] == "empty"


def _once(monkeypatch, where, name: str, late) -> None:
    """The next call of *name* answers *late*, as when a disk takes too long."""
    real, came = getattr(where, name), []

    def answer(*args, **kwargs):
        if came:
            return real(*args, **kwargs)
        came.append(True)
        return late

    monkeypatch.setattr(where, name, answer)


@pytest.mark.parametrize(
    ("late", "second"), [("the folders to delete in", 12), ("the disk of a move", 10)]
)
def test_a_read_that_comes_late_changes_nothing_of_which_season_goes_where(
    world, monkeypatch, late, second
):
    two_shared(world)
    seasons(world, "Orbit Seven", "archive", (10, second, 4))
    # Room for the first season and the last, and leave for the last two.
    world.fill("passport", leaving=15)
    archive = world.disk_id("archive")
    found = emptying.would(world.conn, archive)
    assert (found.fits, found.evicts) == (False, 2)

    emptying.stop_using(world.conn, archive, evict=True, seen=found.seen)
    if late == "the disk of a move":
        _once(monkeypatch, moves, "_disk_is", "away")
    else:
        _once(monkeypatch, line, "answering_roots", [])
    world.run(20)

    assert world.files("Orbit Seven") == ["passport/tv/Orbit Seven/Season 1/Orbit Seven S01E01.mkv"]
    assert world.row("archive")["state"] == "empty"


def _emptied_with_leave(world: World) -> None:
    """A show is to leave "archive": room for its first season and the last, leave for the last two."""
    two_shared(world)
    seasons(world, "Orbit Seven", "archive", (10, 12, 4))
    world.fill("passport", leaving=15)
    found = emptying.would(world.conn, world.disk_id("archive"))
    assert (found.fits, found.evicts) == (False, 2)
    emptying.stop_using(world.conn, world.disk_id("archive"), evict=True, seen=found.seen)


def test_two_late_reads_with_the_disk_away_between_them_are_no_hour(world, monkeypatch):
    _emptied_with_leave(world)

    def late(minutes: int) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(line, "answering_roots", list)
            world.run(minutes)

    # Nothing moves meanwhile, or the first season would be gone before the disk is.
    world.monkeypatch.setenv("MEDIAMAN_AUTO_MOVE", "off")
    with monkeypatch.context() as patch:
        patch.setattr(emptying, "_step", lambda *_: None)
        late(1)
    world.unplug("archive")
    world.run(2)
    world.now += timedelta(hours=2)
    world.run(2)
    world.plug("archive")
    late(3)
    world.run(20)

    assert world.files("Orbit Seven") == ["passport/tv/Orbit Seven/Season 1/Orbit Seven S01E01.mkv"]
    assert world.row("archive")["state"] == "empty"


def test_a_later_season_being_watched_sends_no_earlier_one_with_leave_elsewhere(world, monkeypatch):
    _emptied_with_leave(world)
    (last,) = world.conn.execute("SELECT id FROM media_items WHERE season_number = 3").fetchone()
    with monkeypatch.context() as patch:
        watched = PlayingNow(frozenset({last}), frozenset(), True)
        patch.setattr(emptying, "playing_now", lambda *_: watched)
        world.run(6)
        assert sorted(f.split("/")[3] for f in world.files("Orbit Seven")) == [
            "Season 1",
            "Season 2",
            "Season 3",
        ]
    world.run(20)

    assert world.files("Orbit Seven") == ["passport/tv/Orbit Seven/Season 1/Orbit Seven S01E01.mkv"]
    assert world.row("archive")["state"] == "empty"


def test_a_move_there_is_no_room_for_keeps_no_other_title_from_moving(world):
    two_shared(world)
    large = world.film("Long Winter", "archive", 40)
    world.film("Orbit Nine", "archive", 10)
    archive = world.disk_id("archive")
    assert moves.queue(
        world.conn, ("movie", large, None), archive, world.disk_id("passport"), "asked"
    )
    emptying.stop_using(world.conn, archive)

    world.fill("passport", leaving=15)
    world.run(10)

    assert world.disks_with("Orbit Nine") == ["passport"]
    assert world.disks_with("Long Winter") == ["archive"]


def test_a_season_with_leave_that_cannot_be_read_for_an_hour_is_moved_like_the_rest(
    world, monkeypatch
):
    two_shared(world)
    seasons(world, "Orbit Seven", "archive", (10, 10, 4))
    world.fill("passport", leaving=15)
    archive = world.disk_id("archive")
    found = emptying.would(world.conn, archive)
    emptying.stop_using(world.conn, archive, evict=True, seen=found.seen)
    monkeypatch.setattr(line, "answering_roots", list)
    world.run(20)
    last = "tv/Orbit Seven/Season 3/Orbit Seven S03E01.mkv"
    assert f"archive/{last}" in world.files("Orbit Seven")

    world.run(50)

    assert f"passport/{last}" in world.files("Orbit Seven")


def test_a_season_with_leave_can_still_go_where_the_room_runs_out_half_way(world):
    two_shared(world)
    seasons(world, "Orbit Seven", "archive", (10, 10, 10))
    world.fill("passport")
    archive = world.disk_id("archive")
    emptying.stop_using(
        world.conn, archive, evict=True, seen=emptying.would(world.conn, archive).seen
    )
    world.fill("passport", leaving=40)
    world.run(2)
    assert [m["state"] for m in world.moves()][:1] == ["done"]
    world.fill("passport")

    world.run(20)

    assert world.disks_with("Orbit Seven") == ["passport"]
    assert world.row("archive")["state"] == "empty"


def test_a_move_leaves_the_room_that_is_made_for_a_download_to_it(world):
    two_shared(world)
    world.film("Orbit Nine", "archive")
    world.film("Long Winter", "archive")
    world.days(1)
    world.film("Old Harbour", "passport")
    world.film("Glass Hill", "passport")
    world.fill("passport")
    # A download takes its size twice, so one of the films has to go.
    world.fill("archive", leaving=10)

    world.ask_for_film("Night Ferry")
    world.run(4)
    assert world.arrive() == 1

    assert world.plays("Night Ferry")
    films = ("Orbit Nine", "Long Winter", "Old Harbour", "Glass Hill")
    gone = [name for name in films if not world.files(name)]
    assert gone == ["Orbit Nine"]


def test_an_emptying_lets_a_download_go_first_but_waits_a_day_at_most(world):
    two_shared(world)
    world.film("Old Harbour", "archive", size=4)
    world.film("Long Winter", "passport")
    world.fill("passport", leaving=5)
    # The one film that could go for it is being watched all the while.
    world.plex.watching = {world.item_of("Long Winter").key}
    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.ask_for_film("Night Ferry")

    world.run(5)
    assert world.disks_with("Old Harbour") == ["archive"]
    assert world.letters == []
    world.days(2)

    assert world.disks_with("Old Harbour") == ["passport"]
    assert world.row("archive")["state"] == "empty"


def test_a_disk_unplugged_for_days_is_asked_about_and_nothing_is_done_to_its_films(world):
    two_shared(world)
    films = [world.film(name, "archive") for name in ("Old Harbour", "Glass Hill")]
    before = world.files("Old Harbour") + world.files("Glass Hill")

    world.unplug("archive")
    world.run(3)
    assert all(world.unplayable(film) for film in films)
    assert world.letters == []
    world.wait_out("archive", HOUR)
    assert world.letters == [("asked", "archive")]
    world.coming_back("archive")
    world.wait_out("archive", 9 * DAY)
    world.days(3)

    assert world.row("archive")["state"] == "in_use"
    assert world.downloads.sent == [] and world.moves() == []
    world.plug("archive")
    world.run(3)
    assert not any(world.unplayable(film) for film in films)
    assert world.files("Old Harbour") + world.files("Glass Hill") == before
    assert world.plays("Old Harbour") and world.plays("Glass Hill")
    world.days(3)
    world.assert_settled()


def test_a_film_got_again_arrives_elsewhere_and_one_copy_is_left_after_a_day(world):
    two_shared(world)
    film = world.film("Old Harbour", "archive")
    world.unplug("archive")
    world.wait_out("archive", HOUR)

    world.get_again("movie", film, "Old Harbour")
    assert world.arrive() == 1
    assert world.disks_with("Old Harbour") == ["archive", "passport"]
    assert world.plays("Old Harbour") and not world.unplayable(film)

    world.plug("archive")
    world.run(10)
    # Both are there until the disk has been back for a day.
    assert world.disks_with("Old Harbour") == ["archive", "passport"]
    world.days(3)
    assert world.disks_with("Old Harbour") == ["passport"]
    assert world.plays("Old Harbour")
    world.assert_settled()


def a_week_without_an_answer(world: World, name: str) -> None:
    """The disk is asked about after its first hour, and then a week is counted."""
    world.wait_out(name, HOUR)
    world.wait_out(name, 7 * DAY)


def a_dead_disk(world: World) -> tuple[list[int], list[int]]:
    """Nine films on "archive", two of them kept, and the disk away for a week with no answer."""
    two_shared(world)
    films = [world.film(f"Film {n}", "archive", size=5) for n in "ABCDEFGHI"]
    world.keep("Film A")
    world.keep("Film B")
    world.unplug("archive")
    a_week_without_an_answer(world, "archive")
    return films[:2], films[2:]


def test_a_week_without_an_answer_gets_the_kept_films_again_and_lets_the_others_go(world):
    kept, others = a_dead_disk(world)
    assert world.row("archive")["state"] == "gone"
    assert ("gone", "archive") in world.letters

    world.days(1)

    for name in ("Film A", "Film B"):
        assert world.disks_with(name) == ["archive", "passport"] and world.plays(name)
    assert all(world.evicted(film) for film in others)
    assert not any(world.in_library(f"Film {n}") for n in "CDEFGHI")
    assert len(world.downloads.sent) == 2
    world.ask_again("Film C")
    world.run(2)
    world.arrive()
    assert "passport" in world.disks_with("Film C") and world.plays("Film C")
    world.days(3)
    world.assert_settled()


@pytest.mark.parametrize("refusing", [0, 2], ids=["at-once", "after-plex-refuses-twice"])
def test_a_disk_that_counted_as_gone_brings_its_titles_back(world, refusing):
    kept, others = a_dead_disk(world)
    world.days(1)

    world.plex.refuses_folders = bool(refusing)
    world.plug("archive")
    world.run(refusing)
    world.plex.refuses_folders = False
    world.run(10)

    assert world.row("archive")["state"] == "in_use"
    assert not any(world.evicted(film) or world.unplayable(film) for film in kept + others)
    for name in (f"Film {n}" for n in "ABCDEFGHI"):
        assert world.plays(name) and world.in_library(name), name
    world.days(3)
    # The kept films had been got again: one copy of each is left.
    assert all(len(world.files(f"Film {n}")) == 1 for n in "ABCDEFGHI")
    world.assert_settled()


def test_a_disk_long_dead_is_asked_about_and_has_its_week_once_another_can_take_its_films(world):
    world.mount("archive", 200, 100)
    world.mount("passport", 200, 500)
    world.as_it_was(films="archive", tv="passport")
    film = world.film("Old Harbour", "archive")
    world.unplug("archive")
    world.wait_out("archive", 8 * DAY)
    assert world.letters == []

    world.mount("garage", 200, 900)
    world.add("garage")
    world.run(2)

    assert world.letters == [("asked", "archive")]
    assert world.row("archive")["state"] == "in_use" and not world.evicted(film)
    world.wait_out("archive", 7 * DAY - HOUR)
    assert world.row("archive")["state"] == "in_use" and not world.evicted(film)
    world.wait_out("archive", 7 * DAY)
    assert world.row("archive")["state"] == "gone" and world.evicted(film)
    assert world.letters == [("asked", "archive"), ("gone", "archive")]
    world.days(3)
    world.assert_settled()


def test_a_week_with_mediaman_off_does_not_make_a_disk_gone(world):
    two_shared(world)
    world.film("Old Harbour", "archive")
    world.unplug("archive")
    # The count has begun when mediaman is stopped.
    world.run(2)

    world.now += timedelta(days=8)
    world.run(5)

    row = world.row("archive")
    assert row["state"] == "in_use" and 0 < row["away_seconds"] < 600
    assert world.letters == [] and world.downloads.sent == []
    world.plug("archive")
    world.days(3)
    world.assert_settled()


def test_with_one_disk_nothing_is_moved_asked_or_changed_in_plex(world):
    world.mount("passport", 200, 500)
    world.as_it_was(films="passport", tv="passport")
    world.film("Old Harbour", "passport")
    world.show("Orbit Seven", "passport")

    world.ask_for_film("Night Ferry")
    assert world.arrive() == 1
    world.fill("passport")
    world.days(3)

    assert world.moves() == [] and world.letters == []
    assert world.plex.asked("PUT", "/") == [] and world.plex.auto_empty
    assert world.plays("Night Ferry")
    world.assert_settled()


def one_disk(world: World) -> int:
    """One disk with a kept film, another film and a show; the show's id."""
    world.mount("media", 200, 100)
    world.as_it_was(films="media", tv="media")
    world.film("Old Harbour", "media")
    world.film("Glass Hill", "media")
    show = world.show("Lantern Street", "media", episodes=3)
    world.keep("Old Harbour")
    world.run(2)
    return show


def plex_has(world: World, library: str, folder: Path) -> None:
    """A person has Plex keep the library in *folder* alone, and Plex reads it."""
    world.client().set_folders(library, [str(folder)])
    world.plex.scan(library)
    world.plex.empty_trash(library)


def all_there(world: World) -> None:
    for name in ("Old Harbour", "Glass Hill", "Lantern Street"):
        assert world.plays(name), name
    world.assert_settled()
    assert not world.downloads.sent
    kept = world.conn.execute(
        "SELECT m.file_path FROM scheduled_actions s JOIN media_items m ON m.id = s.media_item_id"
        " WHERE s.action = 'protected_forever'"
    ).fetchall()
    assert [Path(r["file_path"]).name for r in kept] == ["Old Harbour.mkv"]


def test_a_renamed_library_folder_is_followed_to_where_plex_has_it(world):
    one_disk(world)
    disk = world.disks["media"].path
    (disk / "films").rename(disk / "movies")
    world.run(3)
    assert not world.downloads.sent

    plex_has(world, "1", disk / "movies")
    world.days(1)

    all_there(world)
    assert world.root("media", "movie").path == str(disk / "movies")
    assert world.row("media")["away_since"] is None


def test_a_drive_mounted_at_another_path_is_the_same_disk_there(world):
    one_disk(world)
    old = world.disk_id("media")
    was = world.disks["media"]
    world.mount("drive", 200, 100)
    world.disks["drive"].path.rmdir()
    was.path.rename(world.disks["drive"].path)
    was.path.mkdir()  # the mount point it leaves

    plex_has(world, "1", world.disks["drive"].path / "films")
    world.run(3)
    plex_has(world, "2", world.disks["drive"].path / "tv")
    world.days(1)

    all_there(world)
    disks = world.conn.execute("SELECT id, path, state FROM engine_disks").fetchall()
    assert [tuple(d) for d in disks] == [(old, str(world.disks["drive"].path), "in_use")]


@pytest.mark.parametrize("mount_point", [False, True])
def test_an_unplugged_disk_is_not_taken_for_a_moved_folder(world, mount_point):
    one_disk(world)
    disk = world.disks["media"]
    # Plex has the library in another folder besides, with a copy of a film.
    world.mount("shoebox", 200, 100)
    other = world.disks["shoebox"].path / "films"
    shutil.copytree(disk.path / "films" / "Glass Hill", other / "Glass Hill")
    world.client().set_folders("1", [str(disk.path / "films"), str(other)])
    world.unplug("media")
    if mount_point:
        (disk.path / "films").mkdir(parents=True)

    world.days(1)
    adding.library_added(world.conn, "1")
    world.run(2)

    assert world.root("media", "movie").path == str(disk.path / "films")
    if mount_point:
        (disk.path / "films").rmdir()
        disk.path.rmdir()
    world.plug("media")
    world.run(3)
    for name in ("Old Harbour", "Glass Hill", "Lantern Street"):
        assert world.plays(name), name
    assert not world.downloads.sent


def test_a_moved_folder_with_its_files_sorted_anew_is_taken_once_the_library_is_ticked(world):
    one_disk(world)
    disk = world.disks["media"].path
    (disk / "movies" / "drama").mkdir(parents=True)
    for name in ("Old Harbour", "Glass Hill"):
        (disk / "films" / name).rename(disk / "movies" / "drama" / name)
    plex_has(world, "1", disk / "movies")
    world.run(3)
    assert world.root("media", "movie").path == str(disk / "films")

    adding.library_added(world.conn, "1")
    world.run(3)

    assert world.root("media", "movie").path == str(disk / "movies")
    assert world.plays("Old Harbour") and world.plays("Glass Hill")
    assert not world.downloads.sent


def test_a_film_matched_by_hand_is_joined_to_its_copy_and_keeps_its_place(world):
    two_shared(world)
    world.film("Old Harbour", "passport")
    item = world.item_of("Old Harbour")
    item.by_hand, item.view_offset = True, 1234
    key = item.key

    world.fill("passport")
    world.run(8)

    assert world.files("Old Harbour") == ["archive/films/Old Harbour/Old Harbour.mkv"]
    item = world.item_of("Old Harbour")
    assert (item.key, item.view_offset) == (key, 1234)
    world.days(3)
    world.assert_settled()


def test_where_joining_fails_the_original_stays_and_is_not_moved_again(world):
    two_shared(world)
    world.film("Old Harbour", "passport")
    world.item_of("Old Harbour").by_hand = True
    world.plex.joins = False

    world.fill("passport")
    world.days(3)

    assert world.files("Old Harbour") == ["passport/films/Old Harbour/Old Harbour.mkv"]
    assert world.plays("Old Harbour")
    assert [(m["state"], m["error"]) for m in world.moves()] == [("failed", "other_item")]
    world.assert_settled()


def test_plex_emptying_turned_on_again_does_not_cost_the_next_moved_film_its_history(world):
    two_shared(world)
    world.film("Old Harbour", "passport")
    world.film("Glass Hill", "passport")
    later = world.item_of("Glass Hill")
    later.view_count = 3
    key = later.key
    world.plex.watching = {key}
    world.fill("passport")
    world.run(8)
    assert world.disks_with("Old Harbour") == ["archive"]
    # Its copy is made; the original waits for whoever is watching.
    assert "passport" in world.disks_with("Glass Hill")

    world.plex.auto_empty = True
    world.plex.watching = set()
    world.run(8)

    assert world.files("Glass Hill") == ["archive/films/Glass Hill/Glass Hill.mkv"]
    item = world.item_of("Glass Hill")
    assert (item.key, item.view_count) == (key, 3)
    world.days(3)
    world.assert_settled()


def test_mediaman_move_title_moves_one_film_while_moving_is_held_off(world, capsys):
    world.monkeypatch.setenv("MEDIAMAN_AUTO_MOVE", "off")
    two_shared(world)
    world.film("Old Harbour", "passport")
    world.film("Glass Hill", "passport")
    world.fill("passport")
    world.days(1)
    assert world.moves() == []

    world.move_title_by_hand("Old Harbour", "archive")

    assert "Done." in capsys.readouterr().out
    assert world.files("Old Harbour") == ["archive/films/Old Harbour/Old Harbour.mkv"]
    assert world.disks_with("Glass Hill") == ["passport"]
    world.days(3)
    world.assert_settled()


def test_a_delete_folder_on_a_broken_disk_does_not_stop_evicting_on_another(world):
    two_shared(world)
    world.mount("flash", 200, 250)
    world.add("flash")
    world.film("Orbit Nine", "archive")
    world.film("Glass Hill", "passport")
    world.film("Long Winter", "flash")
    for name in ("passport", "archive", "flash"):
        world.fill(name, leaving=1)
    world.break_delete_folder("flash")

    world.ask_for_film("Night Ferry")
    world.run(3)
    world.arrive()

    assert world.files("Orbit Nine") == []
    assert world.plays("Night Ferry")
    world.days(3)
    world.assert_settled()


def test_a_season_got_again_leaves_one_copy_once_its_disk_is_back(world):
    two_shared(world)
    show = world.show("Orbit Seven", "archive")
    world.unplug("archive")
    world.wait_out("archive", HOUR)

    world.get_again("tv", show, "Orbit Seven", season=1, episodes=(1, 2))
    assert world.arrive() == 1
    assert "passport" in world.disks_with("Orbit Seven")

    world.plug("archive")
    world.days(3)

    assert len(world.files("Orbit Seven")) == 2, world.files("Orbit Seven")
    assert world.disks_with("Orbit Seven") == ["passport"]
    world.assert_settled()


@pytest.mark.parametrize("back", [True, False], ids=["comes-back", "counts-as-gone"])
def test_a_download_headed_for_a_disk_that_goes_away_arrives_somewhere_in_the_end(world, back):
    two_shared(world)
    world.fill("passport")
    unit = world.ask_for_film("Night Ferry")
    assert world.headed_for() == ["archive"]

    world.unplug("archive")
    world.days(1)
    assert world.files("Night Ferry") == []
    world.fill("passport", leaving=60)
    if back:
        world.plug("archive")
    else:
        a_week_without_an_answer(world, "archive")
    world.days(2)

    assert world.plays("Night Ferry"), world.grabs()
    assert world.disks_with("Night Ferry") == (["archive"] if back else ["passport"])
    # One that came back was waited for, not downloaded again.
    assert len(world.downloads.sent) == (1 if back else 2)
    assert not world.unplayable(unit.title_id)
    world.assert_settled()


def test_a_disk_unplugged_while_it_is_emptied_is_emptied_once_it_is_back(world):
    two_shared(world)
    for name in ("Old Harbour", "Glass Hill", "Orbit Nine"):
        world.film(name, "archive")
    world.show("Orbit Seven", "archive")

    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(1)
    world.unplug("archive")
    world.days(2)
    assert world.row("archive")["state"] == "emptying"
    for name in ("Old Harbour", "Glass Hill", "Orbit Nine", "Orbit Seven"):
        assert world.files(name), name
    world.plug("archive")
    world.days(3)

    assert world.row("archive")["state"] == "empty"
    for name in ("Old Harbour", "Glass Hill", "Orbit Nine", "Orbit Seven"):
        assert world.disks_with(name) == ["passport"] and world.plays(name), name
    world.assert_settled()


def test_a_disk_kept_in_use_after_all_stays_as_far_as_the_emptying_got(world):
    two_shared(world)
    for name in ("Old Harbour", "Glass Hill", "Orbit Nine"):
        world.film(name, "archive")
    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(1)

    emptying.keep_using(world.conn, world.disk_id("archive"))
    world.days(3)

    assert world.row("archive")["state"] == "in_use"
    for name in ("Old Harbour", "Glass Hill", "Orbit Nine"):
        assert len(world.files(name)) == 1 and world.plays(name), name
    world.assert_settled()


def test_a_dead_disk_with_a_show_on_it_and_back_again(world):
    two_shared(world)
    world.show("Orbit Seven", "archive")
    world.unplug("archive")
    a_week_without_an_answer(world, "archive")
    world.days(2)
    assert world.row("archive")["state"] == "gone"

    world.plug("archive")
    world.days(3)

    assert world.row("archive")["state"] == "in_use"
    assert len(world.files("Orbit Seven")) == 2 and world.plays("Orbit Seven")
    world.assert_settled()


def next_episode(world: World, series: int) -> None:
    """The third episode of the season airs, and there is a release of it."""
    listed = [
        {"season_number": 1, "episode_number": n, "tmdb_episode_id": 100 + n,
         "air_date_utc": world.now.isoformat()}
        for n in (1, 2, 3)
    ]  # fmt: skip
    store.refresh_episodes(world.conn, series, listed, world.now.isoformat())
    one_episode(world, 3)


def one_episode(world: World, number: int) -> None:
    release = f"Orbit.Seven.S01E{number:02}.1080p.WEB-DL.x264-GRP"
    world.release_files[release] = [(f"{release}.mkv", 5 * UNIT)]
    world.downloads.sizes[release] = world.indexer.posts[release] = 5 * UNIT


@pytest.mark.parametrize("off", [None, "engine_seasons", "engine_series"])
@pytest.mark.parametrize("partly", [False, True], ids=["whole", "partly-elsewhere"])
def test_a_kept_season_comes_again_from_a_gone_disk_followed_or_not(world, partly, off):
    two_shared(world)
    series = world.show("Orbit Seven", "archive")
    world.keep("Orbit Seven/Season 1")
    if partly:
        first = "Orbit Seven/Season 1/Orbit Seven S01E01.mkv"
        there = Path(world.root("passport", "tv").path) / first
        there.parent.mkdir(parents=True)
        (Path(world.root("archive", "tv").path) / first).rename(there)
        world.conn.execute(
            "UPDATE engine_episode_files SET root_folder_id = ? WHERE relative_path LIKE '%E01.mkv'",
            (world.root("passport", "tv").id,),
        )
        world.conn.commit()
        world.listed("show")
        one_episode(world, 2)
    if off:
        world.conn.execute(f"UPDATE {off} SET monitored = 0")
        world.conn.commit()
    world.unplug("archive")
    world.run(3)

    absence.count_as_gone(world.conn, world.disk_id("archive"), by="person")
    world.days(2)

    there = [f for f in world.files("Orbit Seven") if f.startswith("passport/")]
    assert len(there) == 2 and world.plays("Orbit Seven")
    tmdb = world.conn.execute("SELECT tmdb_id FROM engine_series").fetchone()[0]
    key = TitleKey("tv", tmdb)
    state = current.engine().states([key])[key]
    assert state.status is TitleStatus.IN_LIBRARY
    assert [(n.wanted, n.with_file, n.missing) for n in state.seasons] == [(True, 2, 0)]
    if off != "engine_seasons":
        next_episode(world, series)
        world.days(2)
        new = [f for f in world.files("Orbit Seven") if "S01E03" in f]
        assert len(new) == (off is None)


@pytest.mark.parametrize("got", [True, False], ids=["got-again", "no-copy"])
@pytest.mark.parametrize("off", ["engine_seasons", "engine_series"])
def test_a_kept_season_is_followed_as_it_was_once_its_gone_disk_is_back(world, off, got):
    two_shared(world)
    for season in (1, 2):
        world.show("Orbit Seven", "archive", season=season)
        world.keep(f"Orbit Seven/Season {season}")
    world.conn.execute(f"UPDATE {off} SET monitored = 0")
    world.conn.commit()
    if not got:
        world.indexer.posts.clear()
    as_it_was = followed(world)
    world.unplug("archive")
    world.run(3)
    absence.count_as_gone(world.conn, world.disk_id("archive"), by="person")
    world.days(1)
    assert len(world.downloads.sent) == (2 if got else 0) and followed(world) != as_it_was

    world.plug("archive")
    world.days(2)

    assert followed(world) == as_it_was and world.plays("Orbit Seven")


ELSEWHERE = pytest.mark.parametrize(
    "elsewhere", [True, False], ids=["shows-on-another-disk-too", "no-show-left-elsewhere"]
)


def taken_off_and_added_again(world: World, *, elsewhere: bool) -> None:
    """ "archive" dies with two films, one of them kept, and a show; an admin gives it up, takes
    it off the list, and later plugs it in and adds it once more. *elsewhere*: the TV library has
    a show on another disk too."""
    two_shared(world)
    world.film("Old Harbour", "archive")
    world.film("Glass Hill", "archive")
    world.keep("Glass Hill")
    world.show("Orbit Seven", "archive")
    if elsewhere:
        world.show("Long Winter", "passport")
    world.unplug("archive")
    world.run(3)
    absence.count_as_gone(world.conn, world.disk_id("archive"), by="person")
    world.days(1)
    assert world.plays("Glass Hill") and "passport" in world.disks_with("Glass Hill")

    absence.take_off(world.conn, world.client(), world.disk_id("archive"))
    world.days(1)
    assert world.conn.execute("SELECT COUNT(*) FROM engine_disks").fetchone()[0] == 1
    world.plug("archive")
    world.add("archive")
    world.days(3)


@ELSEWHERE
def test_a_disk_taken_off_the_list_and_added_again_lists_its_titles(world, elsewhere):
    taken_off_and_added_again(world, elsewhere=elsewhere)

    for name in ("Old Harbour", "Glass Hill", "Orbit Seven"):
        assert world.plays(name) and world.in_library(name), name


def test_a_disk_added_again_leaves_mediaman_knowing_one_copy_of_each_title(world):
    taken_off_and_added_again(world, elsewhere=True)

    world.assert_settled()


@pytest.mark.parametrize("episodes", [2, 1], ids=["whole", "one-episode-left"])
def test_a_season_that_comes_back_is_followed_only_where_it_is_whole(world, episodes):
    two_shared(world)
    series = world.show("Orbit Seven", "archive")
    world.show("Long Winter", "passport")
    world.unplug("archive")
    world.run(3)
    absence.count_as_gone(world.conn, world.disk_id("archive"), by="person")
    world.days(1)
    absence.take_off(world.conn, world.client(), world.disk_id("archive"))
    if episodes == 1:
        season = world.disks["archive"].shelf / "tv" / "Orbit Seven" / "Season 1"
        (season / "Orbit Seven S01E02.mkv").unlink()

    world.plug("archive")
    world.add("archive")
    world.days(3)

    assert world.plays("Orbit Seven") and world.in_library("Orbit Seven")
    assert len(world.files("Orbit Seven")) == episodes
    assert world.downloads.sent == []
    season = world.conn.execute(
        "SELECT monitored, evicted_at FROM engine_seasons WHERE series_id = ?", (series,)
    ).fetchone()
    assert tuple(season) == (int(episodes == 2), None)
    world.assert_settled()


@pytest.mark.parametrize("elsewhere", [False, True], ids=["only-there", "on-another-disk-too"])
@pytest.mark.parametrize("names", [("cd1", "cd2"), ("2160p", "1080p")], ids=["parts", "versions"])
def test_a_film_of_two_files_on_an_added_disk_keeps_both(world, names, elsewhere):
    two_shared(world)
    name = "Old Harbour"
    if elsewhere:
        world.film(name, "passport")
    world.plex.guids.setdefault(name, 99)
    films = world.mount("garage", 200, 50).path / "films"
    (films / name).mkdir(parents=True)
    (films / ".mediaman-root").write_text("0123456789abcdef")
    world.conn.execute("INSERT INTO engine_meta VALUES ('library_word:0123456789abcdef', '')")
    world.conn.commit()
    for part in names:
        (films / name / f"{name} - {part}.mkv").write_bytes(part.encode() * UNIT)

    world.add("garage")
    world.days(4)

    there = [f for f in world.files(name) if f.startswith("garage/")]
    assert there == sorted(f"garage/films/{name}/{name} - {part}.mkv" for part in names)
    assert world.plays(name) and world.in_library(name)
    assert ("passport" in world.disks_with(name)) == elsewhere


def test_a_disk_plex_never_finds_is_given_up_and_left_as_it_was(world):
    two_shared(world)
    garage = world.mount("garage", 200, 900).path
    film = garage / "films" / "Old Harbour" / "Old Harbour.mkv"
    film.parent.mkdir(parents=True)
    film.write_bytes(b"mine")
    theirs = world.alias_for_plex("garage")
    adding.begin(world.conn, str(garage), "garage")
    world.run(4)
    assert json.loads(world.row("garage")["setup"])["plex"]["code"] == "plex_cannot_find"
    before = {key: list(section.folders) for key, section in world.plex.sections.items()}

    adding.give_up(world.conn, adding._plex(world.conn), world.disk_id("garage"))
    world.run(2)

    assert world.row("garage") is None
    assert {key: list(section.folders) for key, section in world.plex.sections.items()} == before
    assert str(theirs / "films") not in before["1"]
    assert film.read_bytes() == b"mine"
    assert not list(garage.rglob(".mediaman*"))
    assert [c.path for c in adding.candidates(world.conn)] == [str(garage)]


def offered(world: World) -> list[str]:
    return [Path(c.path).name for c in adding.candidates(world.conn)]


def test_a_new_disk_in_the_place_of_a_gone_one_is_added_and_the_old_one_leaves_the_list(world):
    two_shared(world)
    world.film("Old Harbour", "archive")
    world.film("Glass Hill", "archive")
    world.keep("Glass Hill")
    world.unplug("archive")
    place = world.disks["archive"].path
    place.mkdir()
    world.run(3)
    assert offered(world) == []  # what an unplugged disk leaves behind
    place.rmdir()
    absence.count_as_gone(world.conn, world.disk_id("archive"), by="person")
    world.days(1)
    old = world.disk_id("archive")
    assert offered(world) == []

    world.mount("archive", 200, 300)
    assert [(c.name, c.why_not) for c in adding.candidates(world.conn)] == [("archive", None)]
    world.add("archive")
    world.days(3)

    assert world.disk_id("archive") != old
    assert world.conn.execute("SELECT COUNT(*) FROM engine_disks").fetchone()[0] == 2
    assert world.plays("Glass Hill") and not world.in_library("Old Harbour")
    for section, folder in (("1", "films"), ("2", "tv")):
        assert world.plex.sections[section].folders.count(str(place / folder)) == 1
    world.fill("passport")
    world.ask_for_film("Night Ferry")
    world.arrive()
    assert world.disks_with("Night Ferry") == ["archive"] and world.plays("Night Ferry")
    world.assert_settled()


@pytest.mark.parametrize("failing", [False, True], ids=["well", "failing"])
def test_a_gone_disk_that_is_back_or_only_fails_is_not_offered_as_a_new_one(
    world, monkeypatch, failing
):
    two_shared(world)
    world.film("Old Harbour", "archive")
    world.unplug("archive")
    world.run(3)
    absence.count_as_gone(world.conn, world.disk_id("archive"), by="person")
    world.plug("archive")
    archive = str(world.disks["archive"].path)
    if failing:
        scan, opened = os.scandir, os.open

        def broken(real):
            def call(path=".", *args, **kwargs):
                if str(path).startswith(f"{archive}/"):
                    raise OSError(errno.EIO, "Input/output error", path)
                return real(path, *args, **kwargs)

            return call

        monkeypatch.setattr(os, "scandir", broken(scan))
        monkeypatch.setattr(os, "open", broken(opened))

    assert offered(world) == []
    with pytest.raises(adding.Refused):
        adding.begin(world.conn, archive, "new")
    if not failing:
        world.run(3)
        assert world.row("archive")["state"] == "in_use" and world.plays("Old Harbour")


def swapped(world: World, *, gone: bool, word: str | None, speed: int = 500) -> Path:
    """ "archive", with two films of which one is kept, is unplugged and is away, or counts as
    *gone*, and the kept film was got again. Then a used disk is mounted in its place, with a film
    of its own, another cut of the kept one, and in its films folder a marker with *word*. At a *speed*
    below 300 "passport" keeps no room for new titles once both are full."""
    two_shared(world, speed=speed)
    film = world.film("Old Harbour", "archive")
    world.film("Glass Hill", "archive")
    world.keep("Old Harbour")
    world.unplug("archive")
    world.run(3)
    if gone:
        absence.count_as_gone(world.conn, world.disk_id("archive"), by="person")
    else:
        world.get_again("movie", film, "Old Harbour")
        world.arrive()
    world.days(1)
    assert "passport" in world.disks_with("Old Harbour")
    return a_used_disk(world, word)


def a_used_disk(world: World, word: str | None) -> Path:
    """The films folder of a disk mounted as "archive" that something else filled: it has a film,
    another cut of "Old Harbour" where that was, and a marker with *word*, if any."""
    films = world.mount("archive", 60, 300).path / "films"
    for name, size in (("Old Harbour", 14), ("Long Winter", 20)):
        world.plex.guids.setdefault(name, 900 + size)
        (films / name).mkdir(parents=True)
        with open(films / name / f"{name}.mkv", "wb") as handle:
            handle.write(b"theirs")
            handle.truncate(size * UNIT)
    if word:
        (films / ".mediaman-root").write_text(word)
    return films


def on_disk(folder: Path) -> dict[str, bytes]:
    return {str(f.relative_to(folder)): f.read_bytes() for f in folder.rglob("*") if f.is_file()}


ANOTHER = pytest.mark.parametrize("word", [None, "0123456789abcdef"], ids=["unmarked", "marked"])
GONE = pytest.mark.parametrize("gone", [False, True], ids=["away", "gone"])


@ANOTHER
@GONE
def test_a_used_disk_in_the_place_of_another_is_left_alone_until_it_is_added(world, gone, word):
    films = swapped(world, gone=gone, word=word, speed=250)
    theirs = on_disk(films.parent)
    world.fill("passport")
    world.fill("archive")

    world.ask_for_film("Night Ferry")
    world.days(5)

    assert on_disk(films.parent) == theirs
    old = world.row("archive")
    assert old["state"] == ("gone" if gone else "in_use") and old["away_since"]
    assert old["plex_sees"] == 0
    assert offered(world) == (["archive"] if gone else [])
    assert world.disks_with("Night Ferry") == []

    if not gone:
        world.wait_out("archive", 7 * DAY)
    assert world.row("archive")["state"] == "gone" and offered(world) == ["archive"]
    world.disks["archive"].other = 0
    world.add("archive")
    world.days(3)

    assert world.disk_id("archive") != old["id"]
    assert theirs.items() <= on_disk(films.parent).items()
    assert world.plays("Long Winter") and world.plays("Old Harbour")
    assert "passport" in world.disks_with("Old Harbour")


def test_one_word_that_is_known_is_enough_to_offer_another_disk(world):
    tv = swapped(world, gone=True, word="0123456789abcdef").with_name("tv")
    tv.mkdir()
    (tv / ".mediaman-root").write_text("0123456789abcdef")
    world.conn.execute("UPDATE engine_meta SET value = '1' WHERE key = ?", (f"library_seen:{tv}",))
    world.conn.commit()

    assert offered(world) == ["archive"]


@ANOTHER
def test_a_disk_swapped_for_a_used_one_while_mediaman_is_off_is_missed(world, word):
    two_shared(world)
    world.film("Old Harbour", "archive")
    world.film("Glass Hill", "archive")
    world.keep("Old Harbour")
    world.unplug("archive")
    films = a_used_disk(world, word)
    theirs = on_disk(films.parent)
    world.fill("passport")
    world.fill("archive")

    world.ask_for_film("Night Ferry")
    world.run(3)
    world.wait_out("archive", HOUR)
    world.days(3)

    assert on_disk(films.parent) == theirs
    assert world.row("archive")["away_since"] and offered(world) == []
    assert ("asked", "archive") in world.letters
    absence.count_as_gone(world.conn, world.disk_id("archive"), by="person")
    assert offered(world) == ["archive"]


@pytest.mark.parametrize("how", ["markers deleted", "backup", "backup, away", "backup, gone"])
def test_a_disk_that_lost_its_markers_is_told_by_its_files(world, how):
    """The backup has everything but the hidden files."""
    two_shared(world)
    world.film("Old Harbour", "archive")
    world.show("Orbit Seven", "archive")
    if how == "markers deleted":
        for marker in world.disks["archive"].path.rglob(".mediaman-root"):
            marker.unlink()
    else:
        world.unplug("archive")
        if how != "backup":
            world.run(3)
        if how == "backup, gone":
            absence.count_as_gone(world.conn, world.disk_id("archive"), by="person")
        disk = world.disks["archive"]
        shutil.copytree(disk.shelf, disk.path, ignore=shutil.ignore_patterns(".*"))

    world.run(3)

    row = world.row("archive")
    assert (row["state"], row["away_since"]) == ("in_use", None)
    assert len(list(world.disks["archive"].path.rglob(".mediaman-root"))) == 2
    assert world.plays("Old Harbour") and world.plays("Orbit Seven")


@pytest.mark.parametrize("given_up", [False, True], ids=["at-once", "given-up-once"])
def test_a_disk_of_another_mediaman_that_is_added_keeps_every_film(world, given_up):
    two_shared(world)
    world.film("Old Harbour", "passport")
    garage = world.mount("garage", 200, 50).path
    film = garage / "films" / "Old Harbour" / "Old Harbour.mkv"
    film.parent.mkdir(parents=True)
    film.write_bytes(b"theirs" * UNIT)
    (garage / "films" / ".mediaman-root").write_text("0123456789abcdef")
    if given_up:
        with world.monkeypatch.context() as patch:
            patch.setattr(adding, "add_for", lambda *_args: "busy")
            adding.begin(world.conn, str(garage), "garage")
            world.run(4)
        adding.give_up(world.conn, adding._plex(world.conn), world.disk_id("garage"))
        world.run(2)

    world.add("garage")
    world.days(4)

    assert world.disks_with("Old Harbour") == ["garage", "passport"]


@GONE
def test_the_old_disk_is_back_by_itself_after_another_was_in_its_place(world, gone):
    films = swapped(world, gone=gone, word="0123456789abcdef")
    world.run(5)
    assert world.row("archive")["away_since"]

    films.parent.rename(world.tmp / "used")
    world.run(2)
    world.plug("archive")
    world.run(3)

    row = world.row("archive")
    assert (row["state"], row["away_since"]) == ("in_use", None)
    assert world.plays("Glass Hill") and world.in_library("Glass Hill")


def given_up_half_way(world: World) -> Path:
    """ "garage", whose films folder is in Plex and was mediaman's before, is told to Plex and then
    given up while NZBGet is waited for."""
    two_shared(world)
    garage = world.mount("garage", 200, 900).path
    (garage / "films" / "Old Harbour").mkdir(parents=True)
    (garage / "films" / "Old Harbour" / "Old Harbour.mkv").write_bytes(b"mine")
    (garage / "films" / ".mediaman-root").write_text("0123456789abcdef")
    (garage / "films" / ".mediaman-incoming" / "mm-movies").mkdir(parents=True)
    world.plex.sections["1"].folders.append(str(garage / "films"))
    world.monkeypatch.setattr(adding, "add_for", lambda *_args: "busy")
    adding.begin(world.conn, str(garage), "garage")
    world.run(4)
    assert json.loads(world.row("garage")["setup"])["plex"]["state"] == "done"
    assert str(garage / "tv") in world.plex.sections["2"].folders
    return garage


@pytest.mark.parametrize("noted", [True, False], ids=["noted", "begun-before-it-was-noted"])
def test_giving_a_disk_up_leaves_what_was_there_before_in_plex_and_on_the_disk(world, noted):
    garage = given_up_half_way(world)
    if not noted:
        setup = json.loads(world.row("garage")["setup"])
        del setup["plex"]["listed"], setup["folders"]["ours"]
        setup["folders"]["was_ours"] = True
        world.conn.execute(
            "UPDATE engine_disks SET setup = ? WHERE name = 'garage'", (json.dumps(setup),)
        )
        world.conn.commit()

    adding.give_up(world.conn, adding._plex(world.conn), world.disk_id("garage"))
    world.run(2)

    assert world.row("garage") is None
    assert str(garage / "films") in world.plex.sections["1"].folders
    assert str(garage / "tv") not in world.plex.sections["2"].folders
    assert (garage / "films" / ".mediaman-root").read_text() == "0123456789abcdef"
    assert (garage / "films" / ".mediaman-incoming" / "mm-movies").is_dir()
    assert (garage / "tv").exists() is not noted


def test_a_download_bound_for_a_disk_that_is_pulled_out_says_so_and_goes_on(world):
    two_shared(world)
    world.look_for_film("Night Ferry", user="viewer")
    [disk] = world.headed_for()
    world.unplug(disk)
    world.wait_out(disk, HOUR)

    for admin in (True, False):
        row = world.row_of("Night Ferry", admin=admin)
        assert (row["state"], row["stuck"], row["wait"]) == ("needs_attention", "disk", "hold")
        assert "stop" in row["can"] or not admin
    assert "disk isn’t connected" in world.row_of("Night Ferry", admin=True)["why"]
    assert "why" not in world.row_of("Night Ferry", admin=False)

    world.plug(disk)
    world.run(5)
    assert world.row_of("Night Ferry", admin=True)["state"] == "queued"
    assert world.arrive() == 1
    assert world.plays("Night Ferry")
