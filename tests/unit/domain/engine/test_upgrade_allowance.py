"""When an upgrade nobody asked for is not sent: it would leave its disk too little free space,
too many copies have failed lately, or too little is known to tell. The sweep leaves such
titles be until that changes."""

from __future__ import annotations

import contextlib
import threading
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import current, state
from mediaman.domain.engine.api import DiskUse, GrabRefused, Landing, TitleKey, Way
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.planner import DueSearch
from mediaman.domain.engine.decide.types import Unit, Verdict
from mediaman.domain.engine.decide.whose import Says, Show, Whose
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.grabber import HeldBack
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.live import reads, unwritten
from mediaman.domain.engine.live.reads import unasked_upgrades
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.upgrade import Standing
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.platform.db import get_db
from tests.helpers.fake_engine import FakeEngine
from tests.helpers.status_store import InMemoryStatusStore
from tests.unit.domain.engine.grab.test_grabber import ISO, NOW, World

GB = 1024**3
ON_DISK = Standing(q.HDTV_720P)
KEEP_GB = 50


class Disks(World):
    """The grabber's world on real disks: films and shows share one with eviction on, and a
    second holds more films."""

    def __init__(self, conn, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        super().__init__(conn)
        self.films = store.add_root_folder(conn, "movie", "/media/movies", ISO)
        shows = store.add_root_folder(conn, "tv", "/media/tv", ISO)
        self.more_films = store.add_root_folder(conn, "movie", "/media/more", ISO)
        conn.execute("UPDATE engine_movies SET root_folder_id = ?, path = 'film'", (self.films,))
        conn.execute("UPDATE engine_series SET root_folder_id = ?, path = 'show'", (shows,))
        conn.executemany(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
            [("eviction_mode", "on", ISO), ("keep_free_gb", str(KEEP_GB), ISO)],
        )
        conn.commit()
        self.free = {"/media/movies": 1000 * GB, "/media/more": 1000 * GB}
        self.trusted = True
        monkeypatch.setattr(allowance, "library_disks", self.disks)
        # An engine that measures nothing of its downloads: they count whole.
        self.engine = FakeEngine(now=NOW)
        monkeypatch.setattr(self.engine, "still_to_write", dict)
        monkeypatch.setattr(current, "_published", [self.engine])
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        monkeypatch.setattr(unwritten, "free_on", self.free_on)
        monkeypatch.setattr(unwritten, "_usage", lambda path: (10**15, self.free_on(path)))
        monkeypatch.setattr(
            unwritten, "same_source", lambda path, other: "more" not in path + other
        )

    def free_on(self, folder: str) -> int:
        if not self.trusted:
            raise OSError("no answer")
        return self.free[folder.replace("/media/tv", "/media/movies")]

    def goes(self, monkeypatch, *through: Way) -> None:  # type: ignore[no-untyped-def]
        """Have a new download go through these disks too, beside that of its library."""
        monkeypatch.setattr(self.engine, "way_in", lambda root, kind: (Way(root), *through))

    def disks(self, _conn) -> list[LibraryDisk]:  # type: ignore[no-untyped-def]
        folders = {
            "/media/movies": ("/media/movies", "/media/tv"),
            "/media/more": ("/media/more",),
        }
        return [
            LibraryDisk(key, ("1",), held, 2000 * GB, self.free[key], self.trusted)
            for key, held in folders.items()
        ]

    def add_film(self, n: int, root: int, **fields) -> int:  # type: ignore[no-untyped-def]
        return store.add_movie(
            self.conn,
            tmdb_id=500 + n,
            title=f"Example Film {n}",
            now=ISO,
            root_folder_id=root,
            path=f"film-{n}",
            **fields,
        )

    def film_below_cutoff(self, n: int, root: int) -> Unit:
        profile = self.conn.execute(
            "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
            " max_quality) VALUES (?, 'movie', 'SDTV', 'Bluray-1080p', 'Remux-2160p')",
            (f"Example films {n}",),
        ).lastrowid
        self.conn.commit()
        movie = self.add_film(n, root, profile_id=profile)
        store.add_movie_file(self.conn, movie, "old.mkv", ISO, quality_name="HDTV-720p")
        return Unit("movie", movie)


@pytest.fixture
def world(conn, monkeypatch) -> Disks:  # type: ignore[no-untyped-def]
    return Disks(conn, monkeypatch)


def _sized(release, size_gb: int):  # type: ignore[no-untyped-def]
    return replace(release, item=replace(release.item, size=size_gb * GB))


def _film(world: Disks, n: int, size_gb: int, *, unit: Unit | None = None):  # type: ignore[no-untyped-def]
    movie = world.add_film(n, world.films) if unit is None else unit.title_id
    ctx = replace(
        world.movie_ctx(),
        unit=Unit("movie", movie),
        names=(f"Example Film {n}",),
        wanted=frozenset({movie}),
        standings={movie: ON_DISK},
    )
    release = world.release(ctx, name=f"Example.Film.{n}.2014.1080p.BluRay-GRP")
    return ctx, _sized(release, size_gb)


def _episode(world: Disks, number: int, size_gb: int, *, on_disk: bool = True):  # type: ignore[no-untyped-def]
    episode = world.episodes[number - 1]
    ctx = world.tv(standings={episode: ON_DISK} if on_disk else {})
    release = world.release(ctx, name=f"Example.Show.S01E0{number}.1080p.WEB-DL-GRP")
    return ctx, _sized(release, size_gb)


def _take(world: Disks, grab, *, origin: str = "backlog", **options) -> str:  # type: ignore[no-untyped-def]
    ctx, release = grab
    # Each grab starts inside the indexer's daily limit.
    world.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: NOW)
    options.setdefault("replace_existing", bool(ctx.standings))
    return world.grabber().grab(Verdict(release), ctx, origin=origin, **options)


def _fails(world: Disks, ref: str) -> None:
    state.set_grab_state(world.conn, world.grab_row(ref)["id"], "failed", world.now.isoformat())


def test_an_upgrade_is_not_sent_into_the_free_space_eviction_keeps(world):
    film, fits, small = _film(world, 1, 31), _film(world, 2, 30), _film(world, 3, 1)
    world.free["/media/movies"] = 100 * GB
    # A person's download of a show is under way to the same disk.
    _take(world, _episode(world, 1, 20, on_disk=False), origin="press")

    with pytest.raises(GrabRefused):
        _take(world, film)
    _take(world, fits)
    with pytest.raises(GrabRefused):
        _take(world, small)


def test_an_upgrade_is_not_sent_through_another_librarys_kept_space(world, monkeypatch):
    film, unpacked_there = _film(world, 1, 30), _film(world, 2, 30)
    world.goes(monkeypatch, Way("/media/more", passing=True))
    world.free["/media/more"] = (KEEP_GB + 29) * GB
    with pytest.raises(GrabRefused):
        _take(world, film)
    # Its archives and what is unpacked from them lie there at once.
    world.goes(monkeypatch, Way("/media/more", times=2, passing=True))
    world.free["/media/more"] = (KEEP_GB + 59) * GB
    with pytest.raises(GrabRefused):
        _take(world, unpacked_there)

    world.free["/media/more"] = (KEEP_GB + 60) * GB
    _take(world, unpacked_there)


def test_an_upgrade_takes_neither_the_queues_room_nor_what_was_made_for_a_wanted_film(
    world, monkeypatch
):
    film = _film(world, 1, 30)
    _take(world, _episode(world, 1, 20, on_disk=False), origin="press")
    ((ref,),) = world.conn.execute("SELECT tracking_id FROM engine_grabs").fetchall()
    # 15 of the episode are on the disk already, and it leaves none of them.
    uses = {ref: (DiskUse("/media/tv", 5 * GB),)}
    monkeypatch.setattr(world.engine, "still_to_write", lambda: uses)
    wanted = Landing("wish", TitleKey("movie", 9), "Wanted", "/media/movies/Wanted", 40 * GB)
    wishes = [(wanted, (DiskUse("/media/movies", 40 * GB, at_once=40 * GB),))]
    monkeypatch.setattr(world.engine, "wishes", lambda: wishes)

    world.free["/media/movies"] = (KEEP_GB + 74) * GB
    with pytest.raises(GrabRefused):
        _take(world, film)
    world.free["/media/movies"] = (KEEP_GB + 75) * GB
    _take(world, film)


def _right_copy(world, n: int, size_gb: int):
    """The copy fetched for a film whose file is another's, which counts as none."""
    ctx, release = _film(world, n, size_gb)
    movie = ctx.unit.title_id
    store.add_movie_file(world.conn, movie, f"{n}.mkv", ISO, other_show_state="again")
    return replace(ctx, standings={}, mistaken=frozenset({movie})), release


def test_the_right_copy_of_another_films_file_is_sent_only_into_room_no_title_goes_for(world):
    film, picked = _right_copy(world, 1, 30), _right_copy(world, 2, 30)
    world.free["/media/movies"] = (KEEP_GB + 29) * GB
    for only_way in (False, True):
        with pytest.raises(GrabRefused):
            _take(world, film, only_way=only_way)
    world.free["/media/movies"] += GB
    ref = _take(world, film)

    # Sent, it makes way for what is wanted, and is never what a title goes for.
    assert [r for _, r in reads.unasked_upgrades(world.conn)] == [ref]
    world.free["/media/movies"] = 60 * GB
    with pytest.raises(HeldBack):
        _take(world, picked, asked=True)
    ref = _take(world, picked, picked=True)
    assert ref not in [r for _, r in reads.unasked_upgrades(world.conn)]


def test_only_a_persons_own_pick_is_sent_where_a_title_would_go_for_what_may_be_anothers(world):
    ctx, release = _episode(world, 1, 30, on_disk=False)
    other = Show("Example Show", 2019, tmdb_id=77)
    doubted = ctx, replace(release, whose=Whose(Says.NOTHING, among=(other,)))
    world.free["/media/movies"] = (KEEP_GB + 29) * GB
    for origin in ("backlog", "press"):
        with pytest.raises(GrabRefused):
            _take(world, doubted, origin=origin)
    ref = _take(world, doubted, origin="press", picked=True)
    assert reads.unasked_upgrades(world.conn) == []

    state.cancel_grab(world.conn, world.grab_row(ref)["id"], ISO, error="stopped")
    world.free["/media/movies"] += GB
    ref = _take(world, doubted, origin="press")
    # Under way, it still makes way for what is surely wanted.
    assert [r for _, r in reads.unasked_upgrades(world.conn)] == [ref]


@pytest.mark.parametrize(("free_gb", "after"), [(59, "cancelled"), (60, "queued")])
def test_a_wanted_download_takes_the_room_of_an_upgrade_not_begun_before_it_is_sent(
    world, monkeypatch, free_gb, after
):
    upgrade, wanted = _film(world, 1, 30), _episode(world, 1, 30, on_disk=False)
    store.add_movie_file(world.conn, upgrade[0].unit.title_id, "old.mkv", ISO)
    world.free["/media/movies"] = (KEEP_GB + free_gb) * GB
    ref = _take(world, upgrade)
    assert world.grab_row(ref)["state"] == "queued"
    waits = (DiskUse("/media/movies", 30 * GB, waits=True),)
    monkeypatch.setattr(world.engine, "still_to_write", lambda: {ref: waits})
    seen = []
    add = world.client.add_nzb

    def add_nzb(*args):
        seen.append(world.grab_row(ref)["state"])
        return add(*args)

    monkeypatch.setattr(world.client, "add_nzb", add_nzb)
    _take(world, wanted)

    assert seen == [after]


def test_an_admin_can_be_told_which_libraries_upgrades_wait_for_room(world):
    world.free["/media/movies"] = KEEP_GB * GB
    assert allowance.upgrades_waiting(world.conn) == []
    allowance.note_waiting(world.conn)
    assert allowance.upgrades_waiting(world.conn) == ["/media/movies", "/media/tv"]

    world.free["/media/movies"] += GB
    allowance.note_waiting(world.conn)
    assert allowance.upgrades_waiting(world.conn) == []


def test_what_a_person_asks_for_and_what_is_missing_go_to_a_full_disk(world):
    films = [_film(world, n, 30) for n in range(1, 4)]
    world.free["/media/movies"] = 10 * GB

    _take(world, films[0], origin="press")
    _take(world, films[1], origin="retry", asked=True)
    _take(world, _episode(world, 1, 30, on_disk=False))
    with pytest.raises(GrabRefused):
        _take(world, films[2])

    assert world.grabs() == 3


def _another_shows(world: Disks, *numbers: int, how: str = "again") -> None:
    """The show's episodes *numbers* each have a file that is another show's."""
    for number in numbers:
        file = store.record_episode_file(
            world.conn, (world.episodes[number - 1],), f"{number}.mkv", ISO
        )
        world.conn.execute(
            "UPDATE engine_episode_files SET other_show_state = ? WHERE id = ?", (how, file)
        )
    world.conn.commit()


@pytest.mark.parametrize("only_way", [False, True])
def test_the_right_copy_of_another_shows_file_is_not_sent_into_the_kept_space(world, only_way):
    _another_shows(world, 1)
    episode = _episode(world, 1, 30, on_disk=False)
    world.free["/media/movies"] = (KEEP_GB + 29) * GB
    with pytest.raises(HeldBack) as held:
        _take(world, episode, only_way=only_way)
    assert held.value.for_room

    world.free["/media/movies"] = (KEEP_GB + 30) * GB
    _take(world, episode, only_way=only_way)


def test_the_right_copy_goes_to_a_full_disk_where_picked_or_the_only_way_to_a_missing_episode(
    world,
):
    world.free["/media/movies"] = 40 * GB
    _another_shows(world, 1)
    with pytest.raises(HeldBack):
        _take(world, _episode(world, 1, 30, on_disk=False), origin="retry", asked=True)
    _take(world, _episode(world, 1, 30, on_disk=False), origin="press", picked=True)
    _fails(world, world.conn.execute("SELECT tracking_id FROM engine_grabs").fetchone()[0])

    ctx = world.tv()
    pack = ctx, _sized(world.release(ctx, name="Example.Show.S01.1080p.WEB-DL-GRP"), 30)
    with pytest.raises(HeldBack):
        _take(world, pack)
    _take(world, pack, only_way=True)
    assert world.grabs() == 2


@pytest.mark.parametrize("why", ["dubbed", "lacks"])
def test_no_title_goes_for_the_right_copy_of_a_file_a_person_has_replaced(world, why):
    _another_shows(world, 1, how="asked")
    world.conn.execute("UPDATE engine_episode_files SET other_show_why = ?", (why,))
    world.conn.commit()
    episode = _episode(world, 1, 30, on_disk=False)
    world.free["/media/movies"] = (KEEP_GB + 29) * GB
    with pytest.raises(HeldBack) as held:
        _take(world, episode)
    assert held.value.for_room

    # Nor once it is on its way, whatever fills the disk meanwhile.
    world.free["/media/movies"] = (KEEP_GB + 30) * GB
    ref = _take(world, episode)
    assert ref in [held for _, held in unasked_upgrades(world.conn)]


def test_an_upgrade_waits_while_its_size_or_the_free_space_is_not_known(world):
    film = _film(world, 1, 1)
    with pytest.raises(GrabRefused):
        _take(world, (film[0], _sized(film[1], 0)))
    world.trusted = False
    with pytest.raises(GrabRefused):
        _take(world, film)
    # With eviction off the disk is still read, and still does not answer.
    world.conn.execute("DELETE FROM settings WHERE key = 'eviction_mode'")
    world.conn.commit()
    with pytest.raises(GrabRefused):
        _take(world, film)

    assert world.grabs() == 0


def test_two_upgrades_at_the_same_moment_cannot_both_take_the_room(world, monkeypatch):
    first, second = _film(world, 1, 60), _film(world, 2, 60)
    world.free["/media/movies"] = (KEEP_GB + 100) * GB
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


def test_a_press_does_not_wait_for_a_disk_that_hangs_an_upgrade(world, monkeypatch):
    upgrade, pressed = _film(world, 1, 1), _film(world, 2, 1)
    reading, answers = threading.Event(), threading.Event()

    def hangs(folder):  # type: ignore[no-untyped-def]
        reading.set()
        answers.wait(10)
        return world.free_on(folder)

    monkeypatch.setattr(unwritten, "free_on", hangs)
    grabber = world.grabber(connect=get_db)

    def take(grab, origin):  # type: ignore[no-untyped-def]
        grabber.grab(Verdict(grab[1]), grab[0], origin=origin, replace_existing=True)

    slow = threading.Thread(target=take, args=(upgrade, "backlog"))
    press = threading.Thread(target=take, args=(pressed, "press"))
    slow.start()
    try:
        assert reading.wait(5)
        press.start()
        press.join(5)
        assert not press.is_alive()
    finally:
        answers.set()
        slow.join(10)
        if press.ident is not None:
            press.join(10)


def test_after_three_failed_copies_an_upgrade_waits_a_few_days(world):
    unit = world.film_below_cutoff(1, world.films)
    film = _film(world, 1, 1, unit=unit)
    for _ in range(3):
        _fails(world, _take(world, film))

    with pytest.raises(GrabRefused):
        _take(world, film)
    assert DueSearch(unit, "cutoff") not in planner.due_searches(world.conn, NOW)
    # A person may still have one.
    _fails(world, _take(world, film, origin="press"))

    world.now = NOW + timedelta(days=3, minutes=1)
    assert DueSearch(unit, "cutoff") in planner.due_searches(world.conn, world.now)
    _take(world, film)


def test_copies_a_person_asked_for_or_that_failed_before_an_import_do_not_count(world):
    film, show = _film(world, 1, 1), _episode(world, 1, 1)
    for _ in range(3):
        _fails(world, _take(world, film, origin="press"))
    _take(world, film)

    for _ in range(2):
        _fails(world, _take(world, show))
    state.reset_attempts(world.conn, "tv", world.series, ISO, season_number=1)
    world.now = NOW + timedelta(minutes=1)
    _fails(world, _take(world, show))

    _take(world, show)


def test_the_sweep_leaves_a_full_disks_titles_be_and_carries_on_elsewhere(world):
    full = world.film_below_cutoff(1, world.films)
    roomy = world.film_below_cutoff(2, world.more_films)
    # Queued before the disk filled, and not yet started.
    search_state.enqueue(world.conn, full, "cutoff", ISO)
    world.free["/media/movies"] = KEEP_GB * GB

    assert search_state.claim_next(world.conn, ISO) is None
    due = planner.due_searches(world.conn, NOW)
    assert [d for d in due if d.reason == "cutoff"] == [DueSearch(roomy, "cutoff")]

    world.free["/media/movies"] = (KEEP_GB + 1) * GB
    assert DueSearch(full, "cutoff") in planner.due_searches(world.conn, NOW)
    assert search_state.search_progress(world.conn, full).last_searched_at is None


def test_an_upgrade_is_not_stopped_nor_said_to_want_room_as_its_librarys_disk_is_away(
    world, monkeypatch
):
    upgrade = _film(world, 1, 30)
    store.add_movie_file(world.conn, upgrade[0].unit.title_id, "old.mkv", ISO)
    ref = _take(world, upgrade)
    waits = (DiskUse("/media/movies", 30 * GB, waits=True),)
    monkeypatch.setattr(world.engine, "still_to_write", lambda: {ref: waits})
    # What is found now is the bare mount point, on a small disk.
    world.free["/media/movies"] = GB
    bare = presence.Look("/media", False, False, missing=True)
    monkeypatch.setattr(presence, "look", lambda folder: bare)
    presence._looks.reset()

    allowance.make_way(world.conn, NOW)
    allowance.note_waiting(world.conn)

    assert world.grab_row(ref)["state"] == "queued"
    assert allowance.upgrades_waiting(world.conn) == []


@pytest.mark.parametrize(
    ("times", "shared", "largest"),
    [
        # Written twice beside what is kept: half of 1010, not half of what is left of it after that.
        (2, False, 504),
        # Once all is done the old file is gone; among several disks that is not counted on.
        (1, False, 949),
        (1, True, 909),
    ],
)
def test_room_after_removals_is_what_making_the_room_would_allow(
    conn, monkeypatch, times, shared, largest
):
    disk = SimpleNamespace(trusted=True, pooled=False, disk_key="media", path="/disks/Media")
    rooms = SimpleNamespace(
        ways=lambda *_a: (Way("/disks/Media", times=times),),
        free_in=lambda _path: 10,
        most_apart=lambda _ways: None,
    )
    line = [SimpleNamespace(evictable=True, later=(), media_item_id="other", size_bytes=1000)]
    film = store.add_movie(conn, tmdb_id=1, title="Example Film", now=ISO)
    store.add_movie_file(conn, film, "old.mkv", ISO, size_bytes=40)
    monkeypatch.setattr(allowance, "GB", 1)
    monkeypatch.setattr(allowance, "MIN_FREE_AFTER_BYTES", 1)
    monkeypatch.setattr(allowance, "library_disks", lambda _conn: [disk])
    monkeypatch.setattr(allowance, "_by_path", lambda *_a: disk)
    monkeypatch.setattr(current, "engine", lambda: SimpleNamespace(queue=list))
    monkeypatch.setattr("mediaman.domain.eviction.across.line_for", lambda *_a, **_k: line)

    most = allowance._after_removals(
        conn,
        Unit("movie", 1),
        TitleKey("movie", 1),
        SimpleNamespace(keep_free_gb=100),
        rooms,
        "/disks/Media",
        "movie",
        shared=shared,
    )

    assert most([film]) == largest
