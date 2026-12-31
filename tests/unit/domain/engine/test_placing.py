"""Which disk a title goes to when its library is on several, and that the search, the wish and
the grab all go by it."""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import types
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from mediaman.domain import eviction
from mediaman.domain.engine import current, placing
from mediaman.domain.engine.api import DiskUse, GrabRefused, Landing, TitleKey
from mediaman.domain.engine.clients.base import ClientCategory
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
from mediaman.domain.engine.decide.types import Unit, Verdict
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.grabber import SETTING_UP, LacksRoom, WaitingFull
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.release.quality import UNKNOWN
from mediaman.domain.engine.release.upgrade import Standing
from mediaman.domain.engine.search import space, wishes
from mediaman.domain.eviction.config import free_enough
from mediaman.platform.db import get_db
from tests.unit.domain.engine.grab.test_grabber import ISO, World

GB = 1024**3
KEEP = 50 * GB
SPEEDS = {"flash": 500, "archive": 110, "passport": 100}


class Disks(World):
    """Films and shows are both on a fast disk and on two slow ones of much the same speed,
    with 50 GB kept free on each."""

    def __init__(self, conn, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        super().__init__(conn)
        self.disk, self.root = {}, {}
        for name, speed in SPEEDS.items():
            self.disk[name] = conn.execute(
                "INSERT INTO engine_disks (name, path, shared, speed, added_at)"
                " VALUES (?, ?, 1, ?, ?)",
                (name.title(), f"/media/{name}", speed, ISO),
            ).lastrowid
            for kind, library in (("movie", "1"), ("tv", "2")):
                self.root[name, kind] = root = store.add_root_folder(
                    conn, kind, f"/media/{name}/{kind}", ISO
                )
                conn.execute(
                    "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = ?,"
                    " category = ? WHERE id = ?",
                    (self.disk[name], library, f"mm-{kind}-{name}", root),
                )
        conn.execute("UPDATE engine_movies SET plex_library_id = '1'")
        conn.execute("UPDATE engine_series SET plex_library_id = '2'")
        conn.executemany(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
            [("eviction_mode", "on", ISO), ("keep_free_gb", "50", ISO)],
        )
        conn.commit()
        self.free = dict.fromkeys(SPEEDS, 500 * GB)
        self.away: set[str] = set()
        self.gives_up: str | None = "archive"
        self.covers = True
        self.asked_to_give: list[int] = []
        look = presence.look

        def seen(folder):  # type: ignore[no-untyped-def]
            if folder.split("/")[2] in self.away:
                return presence.Look(folder, False, False, missing=True)
            return look(folder)

        monkeypatch.setattr(presence, "look", seen)
        monkeypatch.setattr(unwritten, "free_on", self.free_on)
        monkeypatch.setattr(unwritten, "_usage", lambda path: (10**15, self.free_on(path)))
        monkeypatch.setattr(
            unwritten, "same_source", lambda one, two: one.split("/")[2] == two.split("/")[2]
        )
        across = types.ModuleType("across")
        across.pick = self._pick  # type: ignore[attr-defined]
        across.Lines = lambda _conn: types.SimpleNamespace(ways={})  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "mediaman.domain.eviction.across", across)
        monkeypatch.setattr(eviction, "across", across, raising=False)
        space._free_reads.reset()

    def free_on(self, folder: str) -> int:
        return self.free[folder.split("/")[2]]

    def _pick(self, conn, disks, size, **_promised):  # type: ignore[no-untyped-def]
        self.asked_to_give.append(size)
        found = next((d for d in disks if d.name.lower() == self.gives_up), None)
        return found and types.SimpleNamespace(disk=found, covers=self.covers)

    def choose(self, unit: Unit, gb: int = 10, *, asked: bool = True):  # type: ignore[no-untyped-def]
        slots = placing.slots_of(self.conn, unit)
        chosen = placing.choose(
            self.conn, unit, slots, gb * GB, asked=asked, rooms=space.Rooms(self.conn)
        )
        if chosen is None:
            return None
        return chosen.root.path.split("/")[2], chosen.evicts

    def film(self) -> Unit:
        return Unit("movie", self.movie)

    def file_on(self, name: str) -> None:
        """Give the film a file on the disk *name*."""
        store.set_title_path(
            self.conn, "movie", self.movie, self.root[name, "movie"], "Example Film"
        )
        store.add_movie_file(self.conn, self.movie, "film.mkv", ISO)

    def take(self, ctx, gb: int, *, origin: str = "press", connect=None, **options):  # type: ignore[no-untyped-def]
        film = f"Example.Film.{ctx.unit.title_id}.2014.1080p.WEB-DL-GRP"
        release = self.release(
            ctx, name=film if ctx.unit.kind == "movie" else "Example.Show.S01.1080p.WEB-DL-GRP"
        )
        grabber = options.pop("grabber", None) or self.grabber()
        return grabber.grab(
            Verdict(replace(release, item=replace(release.item, size=gb * GB))),
            ctx,
            origin=origin,
            **options,
        )

    def went(self, ref: str) -> str:
        path = self.conn.execute(
            "SELECT p.root FROM engine_grabs g JOIN engine_grab_places p ON p.grab_id = g.id"
            " WHERE g.tracking_id = ?",
            (ref,),
        ).fetchone()[0]
        return path.split("/")[2]


@pytest.fixture
def disks(conn, monkeypatch) -> Disks:  # type: ignore[no-untyped-def]
    return Disks(conn, monkeypatch)


@pytest.mark.parametrize(
    ("free", "lands"),
    [
        ({}, "flash"),
        # No room left beyond what is kept free; of two much the same, the emptier one.
        ({"flash": 55, "archive": 100, "passport": 200}, "passport"),
    ],
)
def test_a_new_title_goes_to_the_fastest_disk_with_room(disks, free, lands):
    disks.free.update({name: gb * GB for name, gb in free.items()})

    assert disks.choose(disks.film()) == (lands, False)
    assert disks.asked_to_give == []


def test_a_better_copy_stays_with_its_file_while_there_is_room(disks):
    disks.file_on("passport")

    assert disks.choose(disks.film()) == ("passport", False)
    disks.free["passport"] = 55 * GB
    assert disks.choose(disks.film()) == ("flash", False)


def test_titles_go_from_one_disk_only_when_no_disk_has_room(disks):
    disks.free = dict.fromkeys(SPEEDS, 55 * GB)

    assert disks.choose(disks.film()) == ("archive", True)
    assert disks.asked_to_give == [10 * GB]
    disks.gives_up = None
    assert disks.choose(disks.film()) is None


def ask(conn, kind: str, title_id: int, seasons: str = "NULL") -> None:
    """Somebody's open request for the title, of a show for *seasons*."""
    conn.execute(
        "INSERT INTO admin_users (id, username, password_hash, created_at)"
        " VALUES (7, 'ann', 'x', 'x')"
    )
    table = "engine_movies" if kind == "movie" else "engine_series"
    conn.execute(
        "INSERT INTO user_download_requests"
        " (user_id, media_type, tmdb_id, requested_at, asked_seasons)"
        f" SELECT 7, '{kind}', tmdb_id, '{ISO}', {seasons} FROM {table} WHERE id = ?",
        (title_id,),
    )


def test_nothing_goes_for_an_upgrade_nobody_asked_for_or_with_eviction_off(disks, conn):
    disks.free = dict.fromkeys(SPEEDS, 8 * GB)
    conn.execute("UPDATE settings SET value = 'off' WHERE key = 'eviction_mode'")
    assert disks.choose(disks.film()) is None
    conn.execute("UPDATE settings SET value = 'on' WHERE key = 'eviction_mode'")
    disks.file_on("flash")
    ask(conn, "movie", disks.movie)  # the film, which is there, not a better copy of it

    assert disks.choose(disks.film(), asked=False) is None
    assert disks.asked_to_give == []


def test_with_eviction_off_a_disk_fills_past_what_it_keeps_free_only_when_all_do(disks, conn):
    conn.execute("UPDATE settings SET value = 'off' WHERE key = 'eviction_mode'")
    disks.free = {"flash": 55 * GB, "archive": 100 * GB, "passport": 55 * GB}
    assert disks.choose(disks.film()) == ("archive", False)

    disks.free = dict.fromkeys(SPEEDS, 55 * GB)
    assert disks.choose(disks.film()) == ("flash", False)


@pytest.mark.parametrize(
    ("seasons", "asked_for"),
    [("NULL", {1, 2}), ("'[-1]'", {1, 2}), ("'[2]'", {2}), ("'[]'", set())],
)
def test_a_season_is_asked_for_by_an_open_request_that_covers_it(disks, conn, seasons, asked_for):
    ask(conn, "tv", disks.series, seasons)
    units = {season: Unit("tv", disks.series, season) for season in (1, 2)}

    assert {s for s, u in units.items() if placing.is_asked_for(conn, u)} == asked_for
    conn.execute("UPDATE user_download_requests SET done_at = ?", (ISO,))
    assert not any(placing.is_asked_for(conn, unit) for unit in units.values())


def test_a_disk_that_is_away_takes_nothing_and_only_an_asked_title_has_others_go(disks):
    disks.away = {"flash"}

    assert disks.choose(disks.film()) == ("archive", False)
    disks.free = dict.fromkeys(SPEEDS, 55 * GB)
    assert disks.choose(disks.film(), asked=False) is None
    assert disks.choose(disks.film()) == ("archive", True)


def test_the_largest_release_is_what_the_emptiest_disk_there_has_beyond_what_is_kept(disks, conn):
    disks.free.update(flash=60 * GB, archive=300 * GB, passport=900 * GB)
    disks.away = {"passport"}

    most = space.free_bytes_for(conn, disks.film()) - MIN_FREE_AFTER_BYTES

    assert most == 300 * GB - free_enough(KEEP)


def test_a_move_under_way_takes_its_room_on_the_disk_it_goes_to(disks, conn):
    disks.free.update(archive=100 * GB, passport=100 * GB, flash=0)
    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, bytes_total,"
        " bytes_done, asked_at) VALUES ('movie', 99, ?, ?, 'room', 'copying', ?, ?, ?)",
        (disks.disk["flash"], disks.disk["archive"], 60 * GB, 10 * GB, ISO),
    )

    assert disks.choose(disks.film()) == ("passport", False)


def test_a_library_on_one_disk_goes_to_its_titles_own_folder_as_before(disks, conn):
    conn.execute("UPDATE engine_disks SET shared = 0")
    conn.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, root_folder_id)"
        " VALUES ('1', 'movie', ?)",
        (disks.root["passport", "movie"],),
    )
    disks.file_on("passport")

    assert disks.choose(disks.film()) == ("passport", False)
    disks.free["passport"] = 5 * GB
    assert disks.choose(disks.film()) == ("passport", True)


def test_two_downloads_at_once_do_not_count_on_the_same_room(disks, conn, monkeypatch):
    other = store.add_movie(conn, tmdb_id=13, title="Other Film", now=ISO, plex_library_id="1")
    conn.commit()
    disks.free["flash"] = 80 * GB
    both = threading.Barrier(2, timeout=0.3)
    choose = placing.choose

    def together(*args, **kwargs):  # type: ignore[no-untyped-def]
        chosen = choose(*args, **kwargs)
        with contextlib.suppress(threading.BrokenBarrierError):
            both.wait()
        return chosen

    monkeypatch.setattr(placing, "choose", together)
    grabber = disks.grabber(connect=get_db)
    first = disks.movie_ctx()
    second = replace(first, unit=Unit("movie", other), wanted=frozenset({other}))
    refs: list[str] = []
    threads = [
        threading.Thread(target=lambda c=ctx: refs.append(disks.take(c, 20, grabber=grabber)))
        for ctx in (first, second)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert sorted(disks.went(ref) for ref in refs) == ["archive", "flash"]


def test_a_new_title_takes_the_disk_it_is_grabbed_for_as_home_with_its_category(disks, conn):
    store.set_title_path(conn, "movie", disks.movie, disks.root["passport", "movie"], "Mine (2014)")

    ref = disks.take(disks.movie_ctx(), 10)

    assert disks.went(ref) == "flash"
    title = store.get_movie(conn, disks.movie)
    assert (title["root_folder_id"], title["path"]) == (disks.root["flash", "movie"], "Mine (2014)")
    assert disks.client.adds[0][2] == "mm-movie-flash"


def test_a_grab_with_no_room_on_any_disk_records_nothing(disks):
    disks.free = dict.fromkeys(SPEEDS, 55 * GB)

    with pytest.raises(LacksRoom):
        disks.take(disks.movie_ctx(), 10)

    assert disks.grabs() == 0


def test_nothing_is_downloaded_while_nzbget_waits_to_be_told_of_a_disk(disks, conn):
    step = {"nzbget": {"state": "todo", "since": disks.now.isoformat()}}
    conn.execute("UPDATE engine_disks SET setup = ? WHERE name = 'Flash'", (json.dumps(step),))
    conn.commit()

    with pytest.raises(WaitingFull, match=SETTING_UP):
        disks.take(disks.movie_ctx(), 10)

    assert disks.grabs() == 0


def test_a_title_being_moved_is_not_downloaded(disks, conn):
    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, asked_at)"
        " VALUES ('movie', ?, 1, 2, 'room', 'copying', ?)",
        (disks.movie, ISO),
    )
    conn.commit()

    with pytest.raises(GrabRefused, match="moved"):
        disks.take(disks.movie_ctx(), 10)


def test_a_file_on_a_disk_that_is_away_is_not_replaced_from_another(disks, conn):
    disks.file_on("passport")
    disks.away = {"passport"}

    with pytest.raises(GrabRefused):
        disks.take(disks.movie_ctx(), 10, replace_existing=True)

    assert disks.grabs() == 0


def test_a_search_waits_for_a_disk_only_where_nothing_else_can_be_done(disks, conn):
    sid = disks.series
    store.set_title_path(conn, "series", sid, disks.root["passport", "tv"], "Show")
    store.set_title_path(conn, "movie", disks.movie, disks.root["passport", "movie"], "Film")
    conn.commit()
    show = search_state.enqueue(conn, Unit("tv", sid, 1), "backlog", ISO)
    film = search_state.enqueue(conn, disks.film(), "backlog", ISO)
    disks.away = {"passport"}

    assert search_state.held_for_library(conn) == []
    disks.file_on("passport")
    assert search_state.held_for_library(conn) == [film]
    disks.away = set(SPEEDS)
    assert sorted(search_state.held_for_library(conn)) == sorted([show, film])


def test_room_is_made_on_the_disk_a_waiting_release_would_be_grabbed_to(disks, conn, monkeypatch):
    disks.free = dict.fromkeys(SPEEDS, 55 * GB)
    store.set_title_path(conn, "movie", disks.movie, disks.root["flash", "movie"], "Film")
    wish = wishes.Wish(
        disks.film(), 10 * GB, "press", None, "wish-1", None, "Example Film",  # type: ignore[arg-type]
        "/media/flash/movie", "movie", "/media/flash/movie/Film",
    )  # fmt: skip
    monkeypatch.setattr(wishes, "waiting", lambda *_args: [wish])

    [(landing, uses)] = wishes.claims(conn, disks.now)

    assert landing.folder == "/media/archive/movie/Film"
    assert [u.folder for u in uses] == ["/media/archive/movie"]


def client_on(disks, monkeypatch, *, category_disk=None, wishes_for=()):  # type: ignore[no-untyped-def]
    """The real engine, its client unpacking and finishing each category on one disk: that of the
    disk's own folder, and for a kind's category the disk *category_disk* names."""
    category_disk = category_disk or {}
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    kinds = {"movie": "mm-movies", "tv": "mm-tv", "anime": "mm-anime"}
    categories = [
        ClientCategory(f"mm-{kind}-{name}", f"/media/{name}/downloads/{kind}")
        for name in SPEEDS
        for kind in ("movie", "tv")
    ] + [
        ClientCategory(name, f"/media/{category_disk.get(kind, 'flash')}/downloads/{kind}")
        for kind, name in kinds.items()
    ]
    parts = RuntimeParts(
        connect=lambda: disks.conn, runner=None, grabber=None, watcher=None,  # type: ignore[arg-type]
        client_for=lambda: None, mapper=PathMapper([]), slots={}, categories=kinds,
    )  # fmt: skip
    engine = LiveEngine(parts, clock=lambda: disks.now)
    folders = unwritten.ClientFolders(categories, "", {})
    monkeypatch.setattr(engine, "_folders", lambda: folders)
    monkeypatch.setattr(engine, "still_to_write", dict)
    monkeypatch.setattr(engine, "temp_room", lambda: None)
    monkeypatch.setattr(engine, "wishes", lambda: wishes_for)
    monkeypatch.setattr(unwritten, "_in_sight", lambda _folder: True)
    monkeypatch.setattr(unwritten, "_nearest", lambda folder: folder)
    monkeypatch.setattr(
        unwritten, "same_mount", lambda one, two: one.split("/")[2] == two.split("/")[2]
    )
    monkeypatch.setattr(current, "_published", [engine])


def held_against_each_other(disks, ctx, gb: int = 10):  # type: ignore[no-untyped-def]
    """Where a release of *gb* goes, or None, once the search's filter, ``choose`` and the grab
    are seen to say the same."""
    unit = ctx.unit
    found = disks.choose(unit, gb)
    fits = found is not None and not found[1]
    assert space.has_room(space.free_bytes_for(disks.conn, unit), gb * GB) == fits
    if not fits:
        with pytest.raises(LacksRoom):
            disks.take(ctx, gb)
        return None
    assert disks.went(disks.take(ctx, gb)) == found[0]
    return found[0]


def test_a_full_first_disk_leaves_the_others_to_download_to(disks, monkeypatch):
    client_on(disks, monkeypatch)
    disks.free.update(flash=0, archive=500 * GB, passport=400 * GB)

    assert held_against_each_other(disks, disks.movie_ctx()) == "archive"


@pytest.mark.parametrize("free", [61, 100, 115])
def test_room_to_keep_free_is_asked_once_where_the_client_unpacks_on_the_disk(
    disks, monkeypatch, free
):
    client_on(disks, monkeypatch)
    disks.free = dict.fromkeys(SPEEDS, free * GB)

    assert held_against_each_other(disks, disks.movie_ctx()) == "flash"


def test_less_than_what_stays_free_and_the_release_is_no_room_to_anyone(disks, monkeypatch):
    client_on(disks, monkeypatch)
    disks.free = dict.fromkeys(SPEEDS, 59 * GB)

    assert held_against_each_other(disks, disks.movie_ctx()) is None


@pytest.mark.parametrize(("anime_disk", "lands"), [("flash", None), ("archive", "flash")])
def test_an_anime_show_in_a_tv_library_goes_by_the_category_it_is_downloaded_in(
    disks, conn, monkeypatch, anime_disk, lands
):
    """Its folders are those of the TV library, its downloads those of anime."""
    client_on(disks, monkeypatch, category_disk={"anime": anime_disk, "tv": "passport"})
    conn.execute("UPDATE engine_root_folders SET category = NULL")
    conn.execute("UPDATE engine_series SET series_type = 'anime'")
    store.set_title_path(conn, "series", disks.series, disks.root["passport", "tv"], "Show")
    other = store.add_root_folder(conn, "anime", "/media/flash/anime", ISO)
    conn.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, root_folder_id)"
        " VALUES ('3', 'anime', ?)",
        (other,),
    )
    conn.commit()
    # Anime's category is on a full disk in the one case, TV's in both.
    disks.free.update(passport=0, **({"flash": 0} if lands is None else {}))

    assert held_against_each_other(disks, disks.tv(series_type="anime")) == lands


def test_an_upgrade_is_placed_by_the_room_to_spare_that_let_it_through(disks, monkeypatch):
    disks.file_on("flash")
    waiting = (
        Landing(
            "wish-1", TitleKey("movie", 99), "Other Film", "/media/flash/movie/Other", 465 * GB
        ),
        (DiskUse("/media/flash/movie", 0, at_once=465 * GB),),
    )
    client_on(disks, monkeypatch, wishes_for=(waiting,))
    ctx = replace(disks.movie_ctx(), standings={disks.movie: Standing(UNKNOWN)})

    ref = disks.take(ctx, 10, origin="rss", replace_existing=True)

    assert disks.went(ref) == "archive"


def test_an_upgrade_that_fits_no_disk_to_spare_is_held_back(disks, monkeypatch):
    disks.file_on("flash")
    client_on(disks, monkeypatch)
    disks.free = dict.fromkeys(SPEEDS, 55 * GB)

    assert allowance.short_of_room(disks.conn, disks.film(), 10 * GB) == allowance.NO_SPARE_ROOM


def test_a_film_that_no_room_comes_for_today_waits_and_takes_none_from_the_next(
    disks, conn, monkeypatch
):
    disks.free = dict.fromkeys(SPEEDS, 55 * GB)
    disks.covers = False
    store.set_title_path(conn, "movie", disks.movie, disks.root["flash", "movie"], "Film")
    waits = [
        wishes.Wish(
            disks.film(), 10 * GB, "press", None, name, None, "Example Film",  # type: ignore[arg-type]
            "/media/flash/movie", "movie", "/media/flash/movie/Film",
        )
        for name in ("wish-1", "wish-2")
    ]  # fmt: skip
    monkeypatch.setattr(wishes, "waiting", lambda *_args: waits)
    kept: list[str] = []
    monkeypatch.setattr(space.Rooms, "reserve", lambda _self, root, _size: kept.append(root))

    folders = [landing.folder for landing, _ in wishes.claims(conn, disks.now)]

    assert folders == ["/media/archive/movie/Film"] * 2 and kept == []
    assert disks.choose(disks.film()) is None


def test_two_films_that_wait_are_not_promised_the_same_room(disks, conn, monkeypatch):
    disks.free = dict.fromkeys(SPEEDS, 55 * GB)
    other = store.add_movie(conn, tmdb_id=13, title="Other Film", now=ISO, plex_library_id="1")
    conn.commit()
    promised: list[int | None] = []

    pick = disks._pick

    def seen(conn, found, size, *, rooms, **given):  # type: ignore[no-untyped-def]
        promised.append(rooms.left_on("/media/archive/movie"))
        return pick(conn, found, size, **given)

    monkeypatch.setattr(sys.modules["mediaman.domain.eviction.across"], "pick", seen)
    waits = [
        wishes.Wish(
            Unit("movie", title),
            10 * GB,
            "press",
            None,
            f"wish-{title}",
            None,
            "Film",  # type: ignore[arg-type]
            "/media/flash/movie",
            "movie",
            "/media/flash/movie/Film",
        )
        for title in (disks.movie, other)
    ]
    for title in (disks.movie, other):
        store.set_title_path(conn, "movie", title, disks.root["flash", "movie"], f"Film {title}")
    monkeypatch.setattr(wishes, "waiting", lambda *_args: waits)

    wishes.claims(conn, datetime(2026, 1, 1, tzinfo=UTC))

    assert promised == [55 * GB, 45 * GB]


def test_the_files_of_a_disk_that_is_away_are_read_once_for_all_the_searches_that_wait(
    disks, conn, monkeypatch
):
    other = store.add_movie(conn, tmdb_id=13, title="Other Film", now=ISO, plex_library_id="1")
    for title in (disks.movie, other):
        store.set_title_path(conn, "movie", title, disks.root["passport", "movie"], f"F{title}")
        search_state.enqueue(conn, Unit("movie", title), "backlog", ISO)
    conn.commit()
    disks.away = {"passport"}
    reads = []
    files_away = presence.files_away
    monkeypatch.setattr(presence, "files_away", lambda c: reads.append(1) or files_away(c))

    search_state.held_for_library(conn)

    assert len(reads) == 1
