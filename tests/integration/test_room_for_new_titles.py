"""Full disks, on the fastest of which there is always room for what is new."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.disks import moves
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.importing.transfer import Failed, Failure
from mediaman.domain.eviction import run as eviction
from mediaman.web.routes import _history_view
from mediaman.web.routes.dashboard._data import space_reading
from mediaman.web.routes.watch import all_titles
from tests.helpers.disks import KEEP_FREE, KEY, UNIT, World


@pytest.fixture
def world(conn, tmp_path, monkeypatch, fake_http, fake_response):
    made = World(conn, tmp_path, monkeypatch, fake_http, fake_response)
    yield made
    made.close()


SPEED = {"passport": 500, "flash": 350, "archive": 100}


def home(
    world: World, *, leaving: float = 10, hard: int = 160, **films: list[tuple[int, int]]
) -> None:
    """Disks that have *leaving* beyond what they keep free, the slowest first: on each the films
    of so many "GB", nobody has watched for so many days, named "Film 01" and on in that order.
    The fast ones keep 30 ready each; the *hard* disk is of so many."""
    names = list(films)
    for name in names:
        world.mount(name, hard if name == "archive" else 120, SPEED[name])
    world.as_it_was(films=names[0], tv=names[1])
    for name in names[:2]:
        world.share(name)
    for name in names[2:]:
        world.add(name)
    number = 0
    for disk, held in films.items():
        for size, days in held:
            number += 1
            world.film(f"Film {number:02}", disk, size=size)
            world.untouched_for(days, f"Film {number:02}")
        world.fill(disk, leaving=leaving)
    half_hours(world, 1)


def free(world: World, name: str) -> float:
    """What the disk has beyond what it keeps free, in "GB"."""
    disk = world.disks[name]
    return disk.size - disk.used() / UNIT - KEEP_FREE


def half_hours(world: World, count: int) -> None:
    """Lives through two minutes of each quarter of an hour: what went counts as free by then."""
    for _ in range(count * 2):
        world.now += timedelta(minutes=13)
        world.run(2)


def gone(world: World) -> list[str]:
    """The films that were there, and are on no disk any more."""
    titles = {row[0] for row in world.conn.execute("SELECT title FROM engine_movies")}
    return sorted(name for name in titles | world.plex.guids.keys() if not world.disks_with(name))


def downloaded(world: World, name: str, disk: str, size: int = 10) -> None:
    """mediaman downloaded a film to *disk*, which had the room for it."""
    # Files of one instant count as found, not as come then.
    world.now += timedelta(minutes=1)
    movie = world.film(name, disk, size)
    grab = world.conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
        " state_since, created_at, updated_at)"
        " VALUES (?1, 'movie', ?2, ?1, 'rss', 'imported', ?3, ?3, ?3)",
        (name, movie, world.now.isoformat()),
    ).lastrowid
    world.conn.execute(
        "UPDATE engine_movie_files SET imported_from_grab_id = ? WHERE movie_id = ?", (grab, movie)
    )
    world.untouched_for(0, name)


def put_there(world: World, disk: str, *names: str) -> None:
    """Somebody puts films of 10 on the disk by hand."""
    for name in names:
        world.plex.guids[name] = 9000 + len(world.plex.guids)
        file = world.disks[disk].path / "films" / name / f"{name}.mkv"
        file.parent.mkdir(parents=True)
        with open(file, "wb") as handle:
            handle.write(name.encode())
            handle.truncate(10 * UNIT)


def switch_eviction(world: World, mode: str) -> None:
    world.conn.execute("UPDATE settings SET value = ? WHERE key = 'eviction_mode'", (mode,))
    world.conn.commit()


def test_once_all_is_full_older_films_move_down_and_one_goes_for_each_that_comes(world):
    home(
        world,
        archive=[(20, 100 - n) for n in range(4)],
        flash=[(20, 90 - n) for n in range(2)],
        passport=[(20, 80 - n) for n in range(3)],
    )
    world.keep("Film 01")
    came = 0
    for number in range(4):
        downloaded(world, f"Night Ferry {number}", "passport")
        came += 10
        half_hours(world, 1)
        assert 20 * len(gone(world)) <= 1.25 * came + 20

    assert gone(world) == ["Film 02", "Film 03", "Film 04"]
    assert free(world, "passport") > 29
    world.ask_for_film("Glass Hill")
    world.arrive()
    assert world.disks_with("Glass Hill") == ["passport"]
    world.assert_settled()


def test_nothing_goes_from_a_full_home_while_mediaman_downloads_nothing_there_is_room_for(world):
    home(world, archive=[(20, 100), (20, 90)], passport=[(20, 80), (20, 70)])
    half_hours(world, 2)
    assert gone(world) == [], "as the home is full"
    others = world.disks["passport"].other
    for _ in range(5):
        world.disks["passport"].other += 1.5
        world.now += timedelta(days=4)
        world.run(2)
    assert gone(world) == [], "as another program fills the fastest disk"
    world.disks["passport"].other = others

    switch_eviction(world, "off")
    world.run(2)
    downloaded(world, "Night Ferry", "passport")
    world.run(1)
    switch_eviction(world, "on")
    half_hours(world, 2)
    assert gone(world) == [], "for what came while nothing was to go"


def test_what_a_used_disk_brings_costs_no_film_whenever_it_is_found(world):
    home(world, leaving=3, archive=[(20, 100), (20, 99)], flash=[(20, 90), (20, 80)])
    brought = [f"Long Winter {n}" for n in range(4)]
    world.mount("passport", 120, 500)
    put_there(world, "passport", *brought)
    world.fill("passport", leaving=25)
    world.add("passport")
    later = ["Old Harbour", "Windward"]
    put_there(world, "passport", *later)
    world.listed("movie")
    half_hours(world, 1)
    # The engine never takes in the later ones, which go like any other.
    for number, name in enumerate(later + brought):
        days = 1000 - number
        key = next(k for k, item in world.plex.items.items() if item.identity[0] == name)
        world.plex.items[key].added_at = int((world.now - timedelta(days=days)).timestamp())
        world.untouched_for(days, name)
    half_hours(world, 1)
    assert gone(world) == []

    downloaded(world, "Night Ferry", "passport", size=5)
    half_hours(world, 1)
    assert gone(world) == ["Old Harbour"]


def test_the_longest_untouched_of_all_goes_though_one_on_another_disk_would_make_more_room(world):
    home(world, archive=[(8, 999), (8, 998), (8, 47)], passport=[(20, 100)])
    downloaded(world, "Night Ferry", "passport", size=4)
    half_hours(world, 2)

    assert gone(world) == ["Film 01"]


def test_nothing_goes_while_a_newer_film_fits_on_a_slower_disk(world):
    home(world, leaving=34, hard=1000, archive=[(20, 200)], passport=[(55, 100), (20, 50)])
    world.fill("archive", leaving=50)
    downloaded(world, "Night Ferry", "passport", size=9)
    half_hours(world, 2)

    assert gone(world) == [] and world.disks_with("Film 03") == ["archive"]


def test_small_downloads_cost_no_more_than_they_bring_while_other_programs_fill_the_disks(world):
    home(
        world,
        leaving=30,
        archive=[(20, 100 - n) for n in range(5)],
        passport=[(20, 80 - n) for n in range(4)],
    )
    for day in range(12):
        world.disks["passport"].other += 4
        world.disks["archive"].other += max(min(free(world, "archive"), 20), 0)
        world.now += timedelta(hours=20)
        downloaded(world, f"Night Ferry {day}", "passport", size=2)
        half_hours(world, 1)

    assert 20 * len(gone(world)) <= 1.25 * 24 + 20


def test_a_film_only_todays_limit_holds_back_goes_tomorrow_and_none_in_its_place(world):
    world.limit(20)
    home(world, archive=[(20, 100), (20, 90)], passport=[(20, 80), (20, 70)])
    downloaded(world, "Night Ferry", "passport", size=9)
    downloaded(world, "Glass Hill", "archive", size=9)
    half_hours(world, 2)
    assert gone(world) == ["Film 01"]

    world.now += timedelta(days=1)
    half_hours(world, 1)
    assert gone(world) == ["Film 01", "Film 02"]


def test_a_film_larger_than_the_limit_of_a_day_is_passed_over(world):
    world.limit(15)
    home(world, archive=[(20, 100), (10, 90)], passport=[(20, 80)])
    downloaded(world, "Night Ferry", "passport", size=5)
    half_hours(world, 2)

    assert gone(world) == ["Film 02"]


def test_while_a_slower_disk_gives_no_space_back_no_more_goes_and_newer_films_that_fit_move(
    world, monkeypatch
):
    home(world, leaving=3, archive=[(10, 100), (20, 90)], passport=[(20, 80), (4, 70)])
    world.fill("passport", leaving=12)
    evict = eviction._Pass.evict

    def evicts(self, *args, **given):
        world.disks["archive"].other += 6
        return evict(self, *args, **given)

    monkeypatch.setattr(eviction._Pass, "evict", evicts)
    # Also in the minutes in which the space may still be on its way.
    monkeypatch.setattr(eviction, "_IDLE_SKIPS", timedelta(0))
    downloaded(world, "Night Ferry", "passport", size=12)
    half_hours(world, 2)

    assert gone(world) == ["Film 01"] and world.disks_with("Film 04") == ["archive"]


def test_nothing_goes_while_eviction_has_stopped_on_a_disk_though_no_space_is_awaited_there(world):
    home(world, archive=[(20, 100)], passport=[(20, 80)])
    key = str(world.disks["archive"].path / "films")
    world.conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, updated_at) VALUES (?, 'stopped', ?)",
        (key, world.now.isoformat()),
    )
    world.conn.commit()
    downloaded(world, "Night Ferry", "passport", size=4)
    half_hours(world, 1)
    assert gone(world) == []

    assert eviction.check_again(world.conn, key)
    half_hours(world, 1)
    assert gone(world) == ["Film 01"]


def test_films_that_cannot_move_cost_no_more_than_what_came(world, monkeypatch):
    home(world, archive=[(20, 100 - n) for n in range(5)], passport=[(20, 80), (20, 70)])
    failed = Failed(Failure.VERIFY_FAILED, "not the same", None, "target")
    monkeypatch.setattr(moves, "copy_whole", lambda *args, **given: failed)
    downloaded(world, "Night Ferry", "passport")
    half_hours(world, 2)
    for _ in range(3):
        world.now += timedelta(days=1)
        half_hours(world, 1)

    assert gone(world) == ["Film 01"]


def test_an_admin_is_told_what_is_kept_for_new_films_and_what_went_for_it(world):
    home(world, archive=[(20, 100)], passport=[(20, 80), (20, 70)])
    downloaded(world, "Night Ferry", "passport")
    half_hours(world, 1)

    stats = space_reading(world.conn, KEY).stats
    kept = {d["path"]: d["for_new_bytes"] / UNIT for d in stats["storage"]["disks"]}
    assert kept == {"passport": 30, "archive": 0}
    assert stats["last_evicted"]["for_new"] is True
    went = world.conn.execute("SELECT * FROM audit_log WHERE action = 'evicted'").fetchone()
    summary = _history_view._media_summary(
        "evicted", went["detail"], "20 GB", went["media_item_id"]
    )
    assert summary.startswith("To keep room for new titles")
    assert all_titles.room_for(went["detail"], KEEP_FREE) == "To make room for new titles"

    world.monkeypatch.setenv("MEDIAMAN_AUTO_MOVE", "off")
    stats = space_reading(world.conn, KEY).stats
    assert not any(d["for_new_bytes"] for d in stats["storage"]["disks"])


def for_an_upgrade(world: World, name: str) -> float:
    """What a better copy nobody asked for may take of the disk, in "GB"."""
    left = allowance.spare_rooms(world.conn).left_on(world.root(name, "movie").path)
    return 0 if left is None else left / UNIT


def test_upgrades_go_on_while_a_slower_disk_has_room_and_never_take_what_is_for_new_films(world):
    home(world, archive=[(20, 100)], passport=[(20, 80)])
    assert for_an_upgrade(world, "passport") < 0
    world.disks["archive"].size += 500

    # As much as is free, though the fast disk lacks twenty of what it keeps for new films.
    assert for_an_upgrade(world, "passport") > 9
    assert 480 < for_an_upgrade(world, "archive") < 495
