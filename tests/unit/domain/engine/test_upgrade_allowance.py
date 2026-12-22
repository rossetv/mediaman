"""How much is downloaded to replace files nobody asked to have replaced: an amount a day,
never into the free space eviction keeps, and no sweep while the amount is used up."""

from __future__ import annotations

import contextlib
import threading
from dataclasses import replace
from datetime import timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import GrabRefused
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.planner import DueSearch
from mediaman.domain.engine.decide.types import Unit, Verdict
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.library import store
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.upgrade import Standing
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.platform.db import get_db
from tests.unit.domain.engine.grab.test_grabber import ISO, NOW, World

GB = 1024**3
ON_DISK = Standing(q.HDTV_720P)


@pytest.fixture
def world(conn) -> World:  # type: ignore[no-untyped-def]
    return World(conn)


def _sized(release, size_gb: int):  # type: ignore[no-untyped-def]
    return replace(release, item=replace(release.item, size=size_gb * GB))


def _film(world: World, n: int, size_gb: int, *, on_disk: bool = True):  # type: ignore[no-untyped-def]
    movie = store.add_movie(world.conn, tmdb_id=500 + n, title=f"Example Film {n}", now=ISO)
    ctx = replace(
        world.movie_ctx(),
        unit=Unit("movie", movie),
        names=(f"Example Film {n}",),
        wanted=frozenset({movie}),
        standings={movie: ON_DISK} if on_disk else {},
    )
    release = world.release(ctx, name=f"Example.Film.{n}.2014.1080p.BluRay-GRP")
    return ctx, _sized(release, size_gb)


def _episode(world: World, number: int, size_gb: int, *, on_disk: bool = True):  # type: ignore[no-untyped-def]
    episode = world.episodes[number - 1]
    ctx = world.tv(standings={episode: ON_DISK} if on_disk else {})
    release = world.release(ctx, name=f"Example.Show.S01E0{number}.1080p.WEB-DL-GRP")
    return ctx, _sized(release, size_gb)


def _take(world: World, grab, *, origin: str = "backlog", **options) -> str:  # type: ignore[no-untyped-def]
    ctx, release = grab
    options.setdefault("replace_existing", bool(ctx.standings))
    return world.grabber().grab(Verdict(release), ctx, origin=origin, **options)


def test_upgrades_of_films_and_shows_share_one_amount_a_day(world):
    _take(world, _film(world, 1, 60))
    with pytest.raises(GrabRefused):
        _take(world, _episode(world, 1, 41), origin="rss")

    _take(world, _episode(world, 1, 40), origin="rss")

    with pytest.raises(GrabRefused):
        _take(world, _episode(world, 2, 1), origin="retry")


def test_a_failed_or_cancelled_upgrade_gives_its_amount_back(world):
    failed = world.grab_row(_take(world, _film(world, 1, 60)))["id"]
    state.set_grab_state(world.conn, failed, "failed", ISO)
    cancelled = world.grab_row(_take(world, _film(world, 2, 60)))["id"]
    state.set_grab_state(world.conn, cancelled, "cancelled", ISO)

    _take(world, _film(world, 3, 100))


def test_one_upgrade_of_any_size_goes_when_nothing_was_sent_in_a_day(world):
    _take(world, _film(world, 1, 150))
    ctx, release = _film(world, 2, 150)
    with pytest.raises(GrabRefused):
        _take(world, (ctx, _sized(release, 1)))

    world.now = NOW + timedelta(hours=24, minutes=1)

    _take(world, (ctx, release))


def test_what_a_person_asks_for_and_what_is_missing_go_with_the_amount_used_up(world):
    _take(world, _film(world, 1, 100))

    _take(world, _film(world, 2, 30), origin="press")
    _take(world, _film(world, 3, 30), origin="retry", asked=True)
    _take(world, _episode(world, 1, 30, on_disk=False))

    assert world.grabs() == 4


def test_what_a_person_asked_for_uses_none_of_the_amount(world):
    _take(world, _film(world, 1, 80), origin="press")
    _take(world, _film(world, 2, 80), origin="retry", asked=True)

    _take(world, _film(world, 3, 60))
    _take(world, _film(world, 4, 40))


def _one_disk(world: World, monkeypatch, *, free_gb: int, keep_gb: int) -> None:
    """Films and shows on one disk with *free_gb* free, eviction keeping *keep_gb* of it."""
    movies = store.add_root_folder(world.conn, "movie", "/media/movies", ISO)
    shows = store.add_root_folder(world.conn, "tv", "/media/tv", ISO)
    world.conn.execute("UPDATE engine_movies SET root_folder_id = ?, path = title", (movies,))
    world.conn.execute("UPDATE engine_series SET root_folder_id = ?, path = title", (shows,))
    world.conn.executemany(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
        [("eviction_mode", "on", ISO), ("keep_free_gb", str(keep_gb), ISO)],
    )
    world.conn.commit()
    disk = LibraryDisk(
        "/media/movies",
        ("1", "2"),
        ("/media/movies", "/media/tv"),
        1000 * GB,
        free_gb * GB,
        True,
    )
    monkeypatch.setattr(allowance, "library_disks", lambda conn: [disk])


def test_an_upgrade_is_not_sent_into_the_free_space_eviction_keeps(world, monkeypatch):
    film, too_big, fits = _film(world, 1, 31), _film(world, 2, 0), _film(world, 3, 0)
    _one_disk(world, monkeypatch, free_gb=100, keep_gb=50)
    # A person's download of a show is under way to the same disk.
    _take(world, _episode(world, 1, 20, on_disk=False), origin="press")

    with pytest.raises(GrabRefused):
        _take(world, film)

    _take(world, (too_big[0], _sized(too_big[1], 30)))
    with pytest.raises(GrabRefused):
        _take(world, (fits[0], _sized(fits[1], 1)))


def test_two_upgrades_at_the_same_moment_cannot_both_take_the_amount(world, monkeypatch):
    first, second = _film(world, 1, 60), _film(world, 2, 60)
    both_checked = threading.Barrier(2)
    record = state.begin_grab

    def record_once_both_checked(*args, **kwargs):  # type: ignore[no-untyped-def]
        # It breaks when the other cannot check until this one is recorded.
        with contextlib.suppress(threading.BrokenBarrierError):
            both_checked.wait(0.5)
        return record(*args, **kwargs)

    monkeypatch.setattr(state, "begin_grab", record_once_both_checked)
    grabber = world.grabber(connect=get_db)
    refused: list[Exception] = []

    def take(ctx, release):  # type: ignore[no-untyped-def]
        try:
            grabber.grab(Verdict(release), ctx, origin="backlog", replace_existing=True)
        except GrabRefused as exc:
            refused.append(exc)

    threads = [threading.Thread(target=take, args=grab) for grab in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert (world.grabs(), len(refused)) == (1, 1)


def test_the_sweep_asks_nothing_while_the_amount_is_used_up_then_goes_on(world):
    profile = world.conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES ('Example films', 'movie', 'SDTV', 'Bluray-1080p', 'Remux-2160p')"
    ).lastrowid
    world.conn.commit()
    swept = store.add_movie(
        world.conn, tmdb_id=601, title="Example Old Film", now=ISO, profile_id=profile
    )
    store.add_movie_file(world.conn, swept, "old.mkv", ISO, quality_name="HDTV-720p")
    unit = Unit("movie", swept)
    assert DueSearch(unit, "cutoff") in planner.due_searches(world.conn, NOW)
    # Queued before the amount ran out, and not yet started.
    search_state.enqueue(world.conn, unit, "cutoff", ISO)
    _take(world, _film(world, 1, 100))

    assert search_state.claim_next(world.conn, ISO) is None
    assert DueSearch(unit, "cutoff") not in planner.due_searches(world.conn, NOW)

    later = NOW + timedelta(hours=24, minutes=1)
    assert DueSearch(unit, "cutoff") in planner.due_searches(world.conn, later)
    assert search_state.search_progress(world.conn, unit).last_searched_at is None
