"""Which disk a title goes to when its library is on several, and that the search, the wish and
the grab all go by it."""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import types
from dataclasses import replace

import pytest

from mediaman.domain import eviction
from mediaman.domain.engine import placing
from mediaman.domain.engine.api import GrabRefused
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
from mediaman.domain.engine.decide.types import Unit, Verdict
from mediaman.domain.engine.grab.grabber import SETTING_UP, LacksRoom, WaitingFull
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.search import space, wishes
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
        across.gives_up = self._gives_up  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "mediaman.domain.eviction.across", across)
        monkeypatch.setattr(eviction, "across", across, raising=False)
        space._free_reads.reset()

    def free_on(self, folder: str) -> int:
        return self.free[folder.split("/")[2]]

    def _gives_up(self, conn, disks, size):  # type: ignore[no-untyped-def]
        self.asked_to_give.append(size)
        return next((d for d in disks if d.name.lower() == self.gives_up), None)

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
        release = self.release(ctx, name=f"Example.Film.{ctx.unit.title_id}.2014.1080p.WEB-DL-GRP")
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


def test_nothing_goes_for_an_upgrade_nobody_asked_for_or_with_eviction_off(disks, conn):
    disks.free = dict.fromkeys(SPEEDS, 8 * GB)
    conn.execute("UPDATE settings SET value = 'off' WHERE key = 'eviction_mode'")
    assert disks.choose(disks.film()) is None
    conn.execute("UPDATE settings SET value = 'on' WHERE key = 'eviction_mode'")
    disks.file_on("flash")

    assert disks.choose(disks.film(), asked=False) is None
    assert disks.asked_to_give == []


def test_a_disk_that_is_away_takes_nothing_and_only_an_asked_title_has_others_go(disks):
    disks.away = {"flash"}

    assert disks.choose(disks.film()) == ("archive", False)
    disks.free = dict.fromkeys(SPEEDS, 55 * GB)
    assert disks.choose(disks.film(), asked=False) is None
    assert disks.choose(disks.film()) == ("archive", True)


def test_the_largest_release_is_what_the_emptiest_disk_there_has_beyond_what_is_kept(disks, conn):
    disks.free.update(flash=60 * GB, archive=300 * GB, passport=900 * GB)
    disks.away = {"passport"}

    assert space.free_bytes_for(conn, disks.film()) == 250 * GB + MIN_FREE_AFTER_BYTES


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
