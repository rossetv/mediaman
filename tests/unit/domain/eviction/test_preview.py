"""What the settings would evict, told before they are saved: held against what real passes then
take in made-up homes, and never found by changing anything."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable, TitleKey
from mediaman.domain.eviction import disks, preview, removed, run
from mediaman.domain.eviction.copies import CopyResult
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.eviction.incoming import Incoming, IncomingReport, Landing
from mediaman.domain.eviction.line import GB
from mediaman.domain.library.scanner import deletions
from mediaman.platform.db import init_db
from tests.helpers.factories import insert_media_item, insert_settings
from tests.helpers.fake_engine import FakeEngine

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


@dataclass
class Home:
    """A household's database, its titles as real files, and disks that gain what goes."""

    root: object
    conn: object
    engine: FakeEngine
    base: dict[str, int] = field(default_factory=dict)
    files: dict[str, int] = field(default_factory=dict)
    paths: dict[str, str] = field(default_factory=dict)
    no_copy: set[str] = field(default_factory=set)
    downloads: dict[str, tuple[Landing, ...]] = field(default_factory=dict)
    away: set[str] = field(default_factory=set)

    def folder(self, name: str) -> str:
        path = self.root / name
        if not path.exists():
            path.mkdir()
            (path / "keep.txt").write_text("x")
        return str(path)

    def free(self, folder: str) -> int:
        gone = sum(
            size
            for path, size in self.files.items()
            if path.startswith(folder + os.sep) and not os.path.exists(path)
        )
        return self.base.get(folder, 500 * GB) + gone

    def library_disks(self, conn) -> list[LibraryDisk]:
        return [
            LibraryDisk(folder, tuple(libs), (folder,), 0, 0, False, "away")
            if folder in self.away
            else LibraryDisk(folder, tuple(libs), (folder,), 4000 * GB, self.free(folder), True)
            for folder, libs in sorted(disks._library_folders(conn).items())
        ]

    def movie(
        self,
        key: str,
        *,
        days: float,
        gb: int = 10,
        library: str = "1",
        folder: str = "films",
        copy: bool | None = True,
    ) -> str:
        """A film untouched for *days*. *copy*: whether a copy was found, None for unchecked."""
        directory = self.folder(folder) + os.sep + key
        os.mkdir(directory)
        path = directory + os.sep + f"{key}.mkv"
        with open(path, "wb") as file:
            file.truncate(gb * GB)
        self.files[path] = gb * GB
        self.paths[key] = path
        insert_media_item(
            self.conn,
            id=key,
            plex_rating_key=key,
            title=key,
            plex_library_id=int(library),
            added_at=(NOW - timedelta(days=days)).isoformat(),
            file_path=path,
            file_size_bytes=gb * GB,
        )
        number = len(self.files)
        self.engine.know_movie(number, key, year=2020)
        self.engine.add_title(TitleKey("movie", number))
        self.conn.execute(
            "UPDATE media_items SET tmdb_id = ?, tracked_files = ? WHERE id = ?",
            (number, json.dumps([{"path": path, "size": gb * GB}]), key),
        )
        if copy is not None:
            self.conn.execute(
                "INSERT INTO copy_checks (media_item_id, checked_at, found, reason)"
                " VALUES (?, ?, ?, ?)",
                (key, NOW.isoformat(), int(copy), None if copy else "none_found"),
            )
        self.conn.commit()
        return key

    def gone(self) -> set[str]:
        return {key for key, path in self.paths.items() if not os.path.exists(path)}


def thresholds(home: Home, **folders: str) -> str:
    """``disk_thresholds`` of each library, as ``lib1="films"``."""
    return json.dumps(
        {name.removeprefix("lib"): {"path": home.folder(f)} for name, f in folders.items()}
    )


@pytest.fixture
def make_home(tmp_path, monkeypatch):
    """Build a home, and make it the one the code at hand reads."""
    homes: list[Home] = []

    def make(build) -> Home:
        root = tmp_path / f"home{len(homes)}"
        root.mkdir()
        home = Home(root, init_db(str(root / "mediaman.db")), FakeEngine(now=NOW))
        insert_settings(
            home.conn,
            plex_libraries='["1"]',
            keep_free_gb="20",
            eviction_mode="on",
            evict_only_recoverable="true",
            daily_limit_gb="250",
            daily_limit_on="true",
        )
        home.conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES ('disk_thresholds', ?, '')",
            (thresholds(home, lib1="films"),),
        )
        home.conn.commit()
        build(home)
        homes.append(home)
        enter(home)
        return home

    def enter(home: Home) -> None:
        folders = [str(p) for p in home.root.iterdir() if p.is_dir()]
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", ":".join(folders))
        monkeypatch.setattr(current, "_published", [home.engine])
        monkeypatch.setattr(run, "library_disks", home.library_disks)
        monkeypatch.setattr(preview, "library_disks", home.library_disks)
        monkeypatch.setattr(run, "_free_now", home.free)
        monkeypatch.setattr(
            run,
            "check_now",
            lambda conn, media_id: CopyResult(media_id not in home.no_copy, None),
        )

        def foresee(by_root, on, *_):
            return IncomingReport(
                {
                    disk.disk_key: Incoming(home.downloads[disk.disk_key])
                    for disk in on
                    if disk.disk_key in home.downloads
                },
                (),
            )

        monkeypatch.setattr(run, "foresee_engine", foresee)
        monkeypatch.setattr(preview, "foresee_engine", foresee)

    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(run, "check_ahead", lambda *a, **k: False)
    monkeypatch.setattr(preview, "_NAMED", 1000)
    make.enter = enter
    yield make
    for home in homes:
        home.conn.close()


def save(home: Home, changes: dict[str, object]) -> None:
    for key, value in changes.items():
        stored = json.dumps(value) if isinstance(value, list | dict | bool) else str(value)
        home.conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, '')"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, stored),
        )
    home.conn.commit()


def ask(home: Home, changes: dict[str, object] | None = None, **kwargs) -> preview.Preview:
    kwargs.setdefault("read_sessions", lambda: [])
    return preview.would_go(home.conn, changes or {}, secret_key="secret", now=NOW, **kwargs)


def passes(home: Home, monkeypatch) -> set[str]:
    """Run real passes, day after day, until none evicts any more; what they took."""
    for day in range(12):
        at = NOW + timedelta(days=day)
        monkeypatch.setattr(run, "_last_in_full", None)
        monkeypatch.setattr(removed, "now_utc", lambda at=at: at)
        before = home.gone()
        assert run.run_eviction(
            home.conn,
            "secret",
            now=at,
            read_sessions=lambda: [],
            read_libraries=lambda: {"1": "movie", "2": "movie"},
        )
        if day and home.gone() == before:
            return home.gone()
    raise AssertionError("the passes never came to rest")


def titles(found: preview.Preview) -> list[str]:
    assert found.known, found.reason
    return [t.title for t in found.titles]


# --- the made-up homes -----------------------------------------------------------


def plain(home: Home) -> None:
    home.base[home.folder("films")] = 5 * GB
    for key, days in (("a", 300), ("b", 250), ("c", 200), ("d", 150), ("e", 100), ("new", 0.1)):
        home.movie(key, days=days)


def doubtful(home: Home) -> None:
    home.base[home.folder("films")] = 5 * GB
    home.movie("lost", days=400, copy=None)
    home.no_copy.add("lost")
    home.movie("unasked", days=300, copy=None)
    home.movie("gone-for-good", days=250, copy=False)
    home.no_copy.add("gone-for-good")
    for key, days in (("c", 200), ("d", 150), ("e", 100), ("f", 90)):
        home.movie(key, days=days)


def downloading(home: Home) -> None:
    films = home.folder("films")
    home.base[films] = 5 * GB
    for key, days in (("a", 300), ("b", 250), ("c", 200), ("d", 150), ("e", 100), ("f", 90)):
        home.movie(key, days=days)
    home.downloads[films] = (Landing("Monsoon Hotel", 30 * GB, "dl1", at_once=30 * GB),)
    save(home, {"keep_free_gb": 10, "daily_limit_gb": 20})


def two_disks(home: Home) -> None:
    """A second library on a disk of its own, its folder set and not yet ticked."""
    home.base[home.folder("films")] = 15 * GB
    home.base[home.folder("more")] = 0
    for key, days in (("a", 300), ("b", 250), ("c", 200)):
        home.movie(key, days=days)
    for key, days in (("x", 320), ("y", 220), ("z", 120)):
        home.movie(key, days=days, library="2", folder="more")
    home.conn.execute(
        "UPDATE settings SET value = ? WHERE key = 'disk_thresholds'",
        (thresholds(home, lib1="films", lib2="more"),),
    )
    home.conn.commit()


def two_disks_one_folder(home: Home) -> None:
    """The same, ticked, with no folder for the second library."""
    two_disks(home)
    save(home, {"plex_libraries": ["1", "2"]})
    home.conn.execute(
        "UPDATE settings SET value = ? WHERE key = 'disk_thresholds'",
        (thresholds(home, lib1="films"),),
    )
    home.conn.commit()


def pointed_elsewhere(home: Home) -> None:
    """The library's folder points at an empty one."""
    plain(home)
    home.base[home.folder("empty")] = 5 * GB
    home.conn.execute(
        "UPDATE settings SET value = ? WHERE key = 'disk_thresholds'",
        (thresholds(home, lib1="empty"),),
    )
    home.conn.commit()


def off(home: Home) -> None:
    plain(home)
    save(home, {"eviction_mode": "off"})


def recoverable_off(home: Home) -> None:
    doubtful(home)
    save(home, {"keep_free_gb": 45})


def folders_of(**folders: str):
    def build(home: Home) -> dict[str, object]:
        return {"disk_thresholds": json.loads(thresholds(home, **folders))}

    return build


def values(**changes: object):
    return lambda home: dict(changes)


CHANGES = [
    pytest.param(plain, values(keep_free_gb=45), id="more to keep free"),
    pytest.param(plain, values(keep_free_gb=65), id="what arrived today too"),
    pytest.param(doubtful, values(keep_free_gb=45), id="titles with no copy"),
    pytest.param(downloading, values(daily_limit_gb=100), id="a higher limit"),
    pytest.param(downloading, values(daily_limit_on=False), id="no limit"),
    pytest.param(downloading, values(keep_free_gb=30), id="more beside a download"),
    pytest.param(off, values(eviction_mode="on"), id="eviction switched on"),
    pytest.param(recoverable_off, values(evict_only_recoverable=False), id="any title may go"),
    pytest.param(two_disks, values(plex_libraries=["1", "2"]), id="a library ticked"),
    pytest.param(
        two_disks_one_folder, folders_of(lib1="films", lib2="more"), id="a library's folder set"
    ),
    pytest.param(pointed_elsewhere, folders_of(lib1="films"), id="a library's folder changed"),
]


@pytest.mark.parametrize(("build", "change"), CHANGES)
def test_the_passes_after_a_save_take_nothing_the_preview_left_out(
    make_home, monkeypatch, build, change
):
    home = make_home(build)
    changes = change(home)
    found = ask(home, changes)
    assert found.known, found.reason
    counted = {t.title for t in found.titles}
    save(home, changes)
    took = passes(home, monkeypatch)

    other = make_home(build)
    anyway = passes(other, monkeypatch)

    assert took - anyway, "the change evicts nothing more, so this home proves nothing"
    assert took - anyway <= counted


def test_a_raised_amount_names_what_goes_and_how_much_of_it_today(make_home):
    home = make_home(plain)
    save(home, {"daily_limit_gb": 20})

    found = ask(home, {"keep_free_gb": 45})

    # 5 free: the saved 20 takes a and b, the proposed 45 also c and d, past today's limit.
    assert titles(found) == ["c", "d"]
    assert (found.count, found.bytes, found.more) == (2, 20 * GB, 0)
    assert (found.today.count, found.at_most) == (0, False)


def test_more_than_three_titles_are_counted_and_the_first_three_named(make_home, monkeypatch):
    monkeypatch.setattr(preview, "_NAMED", 3)
    home = make_home(plain)

    found = ask(home, {"keep_free_gb": 65})

    assert titles(found) == ["c", "d", "e"]
    assert (found.count, found.more, found.bytes) == (4, 1, 40 * GB)


@pytest.mark.parametrize("change", [{"daily_limit_on": False}, {"daily_limit_gb": 1000}])
def test_a_limit_that_only_brings_forward_what_goes_is_still_told(make_home, change):
    home = make_home(plain)
    save(home, {"daily_limit_gb": 10, "keep_free_gb": 35})

    found = ask(home, change)

    assert titles(found) == ["b", "c"]
    assert found.today.count == 2


@pytest.mark.parametrize(
    "change", [{}, {"keep_free_gb": 10}, {"daily_limit_gb": 10}, {"eviction_mode": "off"}]
)
def test_a_change_that_evicts_no_more_names_nothing(make_home, change):
    home = make_home(doubtful)

    found = ask(home, change)

    assert (found.known, found.count, found.titles) == (True, 0, ())


def test_a_title_that_may_stay_is_named_and_the_next_one_too(make_home):
    home = make_home(doubtful)

    found = ask(home, {"keep_free_gb": 35})

    assert found.at_most
    assert "d" in titles(found)


def test_a_title_whose_file_is_not_as_recorded_covers_nothing(make_home):
    home = make_home(plain)
    with open(home.paths["c"], "r+b") as file:
        file.truncate(3 * GB)

    found = ask(home, {"keep_free_gb": 35})

    assert titles(found) == ["c", "d"]
    assert found.at_most


def test_with_downloads_switched_off_nothing_would_go(make_home, monkeypatch):
    home = make_home(plain)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    found = ask(home, {"keep_free_gb": 45})

    assert (found.known, found.count) == (True, 0)


@pytest.mark.parametrize(("limit", "needs"), [(20, 40), (39, 40)])
def test_a_download_the_limit_holds_says_which_limit_lets_it_start(make_home, limit, needs):
    home = make_home(downloading)

    found = ask(home, {"daily_limit_gb": limit})

    # 5 free, 10 to keep and 30 to come: four titles.
    assert [(h.title, h.limit_gb) for h in found.held] == [("Monsoon Hotel", needs)]
    assert ask(home, {"daily_limit_gb": needs}).held == ()


def test_what_went_today_and_what_was_allowed_count_towards_the_limit(make_home):
    home = make_home(downloading)
    home.conn.execute(
        "INSERT INTO eviction_days (disk_key, day, evicted_bytes, allowed_bytes)"
        " VALUES (?, '2026-06-01', ?, ?)",
        (home.folder("films"), 30 * GB, 20 * GB),
    )
    home.conn.commit()

    found = ask(home)

    assert [h.limit_gb for h in found.held] == [50]


def test_a_download_past_the_largest_limit_is_held_until_the_limit_is_off(make_home):
    home = make_home(downloading)
    for key in ("big", "bigger"):
        home.movie(key, days=500, gb=6000)
    home.downloads[home.folder("films")] = (
        Landing("Monsoon Hotel", 11000 * GB, "dl1", at_once=11000 * GB),
    )

    assert [h.limit_gb for h in ask(home).held] == [None]


# --- it changes nothing ----------------------------------------------------------


class _OnlyTellsItsFile:
    """The writable connection: anything but asking which file it is fails the test."""

    def __init__(self, conn) -> None:
        self.conn = conn

    def execute(self, sql, *args):
        assert sql == "PRAGMA database_list", f"the writable connection was used: {sql}"
        return self.conn.execute(sql, *args)

    def __getattr__(self, name):
        raise AssertionError(f"the writable connection was used: {name}")


def _fail(*args, **kwargs):
    raise AssertionError("the preview touched what only a pass may")


def _bytes(home: Home) -> list[bytes]:
    return [p.read_bytes() for p in sorted(home.root.glob("mediaman.db*")) if p.suffix != ".db-shm"]


def test_asking_deletes_searches_and_writes_nothing(make_home, monkeypatch):
    home = make_home(downloading)
    monkeypatch.setattr(deletions.DeletionExecutor, "__init__", _fail)
    monkeypatch.setattr(run, "check_now", _fail)
    for name in ("search_releases", "offers", "search_now", "take_back", "grab", "cancel"):
        monkeypatch.setattr(home.engine, name, _fail)
    home.conn.commit()
    before = _bytes(home)
    real = home.conn
    home.conn = _OnlyTellsItsFile(real)

    found = ask(home, {"keep_free_gb": 45, "daily_limit_on": False})
    home.conn = real

    assert found.count > 0
    assert _bytes(home) == before
    assert home.gone() == set()


@pytest.mark.parametrize(
    "writes",
    [
        ["UPDATE settings SET value = '1' WHERE key = 'keep_free_gb'"],
        ["DELETE FROM media_items"],
        ["PRAGMA query_only=OFF", "DELETE FROM main.media_items"],
    ],
    ids=["the settings it lays over", "a title", "a title with writing switched back on"],
)
def test_a_write_is_refused_and_the_answer_is_that_it_cannot_tell(make_home, monkeypatch, writes):
    # Switched off as saved, so only the connection with the proposed settings reads a line.
    home = make_home(off)

    def line_that_writes(conn, *args, **kwargs):
        for write in writes:
            conn.execute(write)
        return []

    monkeypatch.setattr(preview, "line_for", line_that_writes)

    found = ask(home, {"eviction_mode": "on", "keep_free_gb": 45})

    _cannot_tell(found)
    assert home.conn.execute("SELECT COUNT(*) FROM media_items").fetchone()[0] == 6


# --- it cannot tell --------------------------------------------------------------


def _cannot_tell(found: preview.Preview) -> None:
    assert (found.known, found.count, found.titles) == (False, 0, ())
    assert found.reason


def test_a_disk_with_titles_that_cannot_be_read_leaves_it_unable_to_tell(make_home):
    home = make_home(plain)
    home.away.add(home.folder("films"))

    _cannot_tell(ask(home, {"keep_free_gb": 45}))


def test_sessions_plex_does_not_give_leave_it_unable_to_tell(make_home):
    home = make_home(plain)

    def silent():
        raise OSError("Plex did not answer")

    _cannot_tell(ask(home, {"keep_free_gb": 45}, read_sessions=silent))


def test_an_engine_that_cannot_be_read_leaves_it_unable_to_tell(make_home, monkeypatch):
    home = make_home(plain)

    def down():
        raise EngineUnavailable("starting")

    monkeypatch.setattr(home.engine, "queue", down)

    _cannot_tell(ask(home, {"keep_free_gb": 45}))


def test_an_answer_that_takes_too_long_is_not_given(make_home, monkeypatch):
    home = make_home(plain)
    monkeypatch.setattr(preview, "WITHIN_S", -1.0)

    _cannot_tell(ask(home, {"keep_free_gb": 45}))


def test_a_library_newly_counted_with_no_titles_on_record_cannot_be_told(make_home):
    home = make_home(two_disks)
    home.conn.execute("DELETE FROM media_items WHERE plex_library_id = 2")
    home.conn.commit()

    _cannot_tell(ask(home, {"plex_libraries": ["1", "2"]}))
