"""What the settings would evict, told before they are saved: held against what real passes then
take in made-up homes, and never found by changing anything."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable, OldFile, TitleKey
from mediaman.domain.eviction import across, disks, preview, removed, run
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
    #: Whether nobody has looked for a copy of some title.
    unchecked: bool = False
    #: Whether some title's file is not as recorded.
    changed: bool = False
    #: The space of files that went just before, there from the next day on.
    late: int = 0
    day: int = 0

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
        return self.base.get(folder, 500 * GB) + gone + (self.late if self.day else 0)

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
        self.unchecked |= copy is None
        if copy is not None:
            self.conn.execute(
                "INSERT INTO copy_checks (media_item_id, checked_at, found, reason)"
                " VALUES (?, ?, ?, ?)",
                (key, NOW.isoformat(), int(copy), None if copy else "none_found"),
            )
        self.conn.commit()
        return key

    def spend(self, evicted: int, folder: str = "films") -> None:
        """*evicted* bytes of today's limit went already."""
        self.conn.execute(
            "INSERT INTO eviction_days (disk_key, day, evicted_bytes) VALUES (?, '2026-06-01', ?)",
            (self.folder(folder), evicted),
        )
        self.conn.commit()

    def take_back(self, ref: str) -> bool:
        for folder, coming in self.downloads.items():
            self.downloads[folder] = tuple(one for one in coming if one.download_id != ref)
        return True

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
        monkeypatch.setattr(home.engine, "take_back", home.take_back)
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


def passes(home: Home, monkeypatch, *, at_least: int = 1) -> dict[str, int]:
    """Run real passes, day after day and for *at_least* so many days, until none evicts any more;
    what they took, each with the day it went."""
    went: dict[str, int] = {}
    for day in range(20):
        at = NOW + timedelta(days=day)
        home.day = day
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
        went |= dict.fromkeys(home.gone() - before, day)
        if day >= at_least and home.gone() == before:
            return went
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


def over_the_limit(home: Home) -> None:
    """Titles no day's limit can hold."""
    home.base[home.folder("films")] = 0
    for key, days in (("a", 300), ("b", 250), ("c", 200), ("d", 150)):
        home.movie(key, days=days, gb=60)
    save(home, {"keep_free_gb": 200, "daily_limit_gb": 50})


def over_the_limit_and_most_of_it_spent(home: Home) -> None:
    over_the_limit(home)
    home.spend(45 * GB)


def a_day_spent(home: Home) -> None:
    home.base[home.folder("films")] = 5 * GB
    for key, days in (("a", 300), ("b", 250), ("c", 200), ("d", 150), ("e", 100)):
        home.movie(key, days=days, gb=20)
    save(home, {"keep_free_gb": 50, "daily_limit_gb": 40})
    home.spend(40 * GB)


def a_better_copy(home: Home) -> None:
    """A copy of 20 GB downloads, which replaces one as large."""
    films = home.folder("films")
    home.base[films] = 25 * GB
    old = films + os.sep + "old.mkv"
    with open(old, "wb") as file:
        file.truncate(20 * GB)
    for key, days in (("a", 300), ("b", 250)):
        home.movie(key, days=days, gb=50)
    home.downloads[films] = (
        Landing(
            "Monsoon Hotel",
            20 * GB,
            "dl1",
            at_once=20 * GB,
            replaces=(OldFile(old, 20 * GB),),
        ),
    )


def a_better_copy_nobody_asked_for(home: Home) -> None:
    """One that is stopped before a title goes for its room."""
    films = home.folder("films")
    home.base[films] = 25 * GB
    for key, days in (("a", 300), ("b", 250), ("c", 200), ("d", 150)):
        home.movie(key, days=days)
    home.downloads[films] = (
        Landing("Monsoon Hotel", 20 * GB, "dl1", at_once=20 * GB, yields=True),
    )


def held_by_the_limit(home: Home) -> None:
    """A download whose room is one title more than a day lets go."""
    films = home.folder("films")
    home.base[films] = 30 * GB
    for number in range(8):
        home.movie(f"m{number}", days=300 - number)
    home.downloads[films] = (Landing("Monsoon Hotel", 60 * GB, "dl1", at_once=60 * GB),)
    save(home, {"keep_free_gb": 30, "daily_limit_gb": 50})


def one_blocks_the_other_library(home: Home) -> None:
    """Two libraries on one disk; the limit never lets the second's title go, nor any behind."""
    home.base[home.folder("films")] = 5 * GB
    home.movie("huge", days=400, gb=60, library="2")
    for key, days in (("a", 300), ("b", 250), ("c", 200)):
        home.movie(key, days=days)
    home.conn.execute(
        "UPDATE settings SET value = ? WHERE key = 'disk_thresholds'",
        (thresholds(home, lib1="films", lib2="films"),),
    )
    home.conn.commit()
    save(home, {"daily_limit_gb": 50, "plex_libraries": ["1", "2"]})


def one_without_a_copy_blocks(home: Home) -> None:
    home.base[home.folder("films")] = 5 * GB
    home.no_copy.add(home.movie("huge", days=400, gb=60, copy=False))
    for key, days in (("a", 300), ("b", 250), ("c", 200)):
        home.movie(key, days=days)
    save(home, {"daily_limit_gb": 50, "evict_only_recoverable": False})


def space_on_its_way(home: Home) -> None:
    """20 GB went a moment ago, and the disk has yet to give them back."""
    films = home.folder("films")
    home.base[films] = 0
    home.late = 20 * GB
    removed.note_removal(home.conn, films + os.sep + "went.mkv", 20 * GB, at=NOW)
    for key, days in (("a", 300), ("b", 250)):
        home.movie(key, days=days, gb=50)


def another_file(home: Home) -> None:
    """One title's file is not the one on record."""
    plain(home)
    home.changed = True
    with open(home.paths["b"], "r+b") as file:
        file.truncate(3 * GB)


def mostly_unchecked(home: Home) -> None:
    """The first 12 of 80 films are checked, as far ahead as the evictor looks."""
    home.base[home.folder("films")] = 20 * GB
    for number in range(80):
        home.movie(f"m{number:02}", days=300 - number, copy=True if number < 12 else None)


def unchecked_and_over_the_limit(home: Home) -> None:
    """The first in line stops the limit, unless no other copy of it is found."""
    home.base[home.folder("films")] = 20 * GB
    home.no_copy.add(home.movie("huge", days=400, gb=60, copy=None))
    for key, days in (("a", 300), ("b", 250), ("c", 200)):
        home.movie(key, days=days)
    save(home, {"daily_limit_gb": 50})


def folder_cleared(home: Home) -> dict[str, object]:
    kept = json.loads(thresholds(home, lib1="films"))
    return {"disk_thresholds": {**kept, "2": {"path": ""}}}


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
    pytest.param(over_the_limit, values(daily_limit_gb=100), id="a limit that holds larger titles"),
    pytest.param(
        over_the_limit_and_most_of_it_spent,
        values(daily_limit_gb=100),
        id="a limit that holds larger titles from tomorrow",
    ),
    pytest.param(a_better_copy, values(keep_free_gb=30), id="more beside a better copy"),
    pytest.param(
        a_better_copy_nobody_asked_for,
        values(keep_free_gb=30),
        id="more beside a better copy that is stopped",
    ),
    pytest.param(space_on_its_way, values(keep_free_gb=30), id="more with space on its way"),
    pytest.param(held_by_the_limit, values(keep_free_gb=20), id="less, which a download fits"),
    pytest.param(
        one_blocks_the_other_library, values(plex_libraries=["1"]), id="a library unticked"
    ),
    pytest.param(one_blocks_the_other_library, folder_cleared, id="a library's folder cleared"),
    pytest.param(
        one_without_a_copy_blocks,
        values(evict_only_recoverable=True),
        id="only what can be downloaded again",
    ),
]

HOMES = [
    plain,
    doubtful,
    downloading,
    two_disks,
    recoverable_off,
    over_the_limit,
    a_day_spent,
    a_better_copy,
    a_better_copy_nobody_asked_for,
    held_by_the_limit,
    one_blocks_the_other_library,
    one_without_a_copy_blocks,
    space_on_its_way,
    another_file,
    unchecked_and_over_the_limit,
]
EACH_WAY = [
    values(keep_free_gb=5),
    values(keep_free_gb=30),
    values(keep_free_gb=45),
    values(daily_limit_gb=10),
    values(daily_limit_gb=100),
    values(daily_limit_on=False),
    values(evict_only_recoverable=False),
    values(evict_only_recoverable=True),
    values(plex_libraries=["1"]),
    values(plex_libraries=["1", "2"]),
    folder_cleared,
    values(keep_free_gb=30, daily_limit_gb=60),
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

    more = took.keys() - anyway.keys()
    assert more, "the change evicts nothing more, so this home proves nothing"
    # Which titles is an estimate where nobody has looked for a copy of some.
    assert counted if home.unchecked else more <= counted


@pytest.mark.parametrize("build", HOMES, ids=lambda build: build.__name__)
def test_no_title_goes_sooner_than_it_would_have_after_being_told_that_none_would(
    make_home, monkeypatch, build
):
    anyway = passes(make_home(build), monkeypatch)

    for change in EACH_WAY:
        home = make_home(build)
        changes = change(home)
        found = ask(home, changes)
        counted = {t.title for t in found.titles}
        save(home, changes)
        took = passes(home, monkeypatch)

        sooner = {key for key, day in took.items() if day < anyway.get(key, day + 1)}
        assert found.known or home.unchecked or home.changed or not sooner, (
            changes,
            found.reason,
        )
        if found.known and not (home.unchecked and counted):
            assert sooner <= counted, changes


def test_titles_nobody_looked_for_a_copy_of_count_for_their_size(make_home, monkeypatch):
    home = make_home(mostly_unchecked)

    found = ask(home, {"keep_free_gb": 150})

    assert (found.count, found.bytes, found.about) == (13, 130 * GB, True)
    save(home, {"keep_free_gb": 150})
    assert len(passes(home, monkeypatch)) == 13


def test_none_is_not_said_where_a_title_not_yet_checked_may_let_others_go(make_home, monkeypatch):
    home = make_home(unchecked_and_over_the_limit)

    _cannot_tell(ask(home, {"keep_free_gb": 35}))

    save(home, {"keep_free_gb": 35})
    assert passes(home, monkeypatch).keys() == {"a", "b"}


def _three_films(home: Home) -> None:
    home.base[home.folder("films")] = 25 * GB
    for key, days in (("a", 300), ("b", 250), ("c", 200)):
        home.movie(key, days=days)


def copy_checks_that_failed(home: Home) -> None:
    _three_films(home)
    home.conn.execute("UPDATE copy_checks SET found = 0, reason = 'error'")
    home.conn.commit()


def _keep_all(home: Home, action: str, until: datetime | None) -> None:
    _three_films(home)
    for key in home.paths:
        home.conn.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, execute_at)"
            " VALUES (?, ?, ?, ?)",
            (key, action, NOW.isoformat(), until and until.isoformat()),
        )
    home.conn.commit()


def kept_for_four_days(home: Home) -> None:
    _keep_all(home, "snoozed", NOW + timedelta(days=4))


def kept_for_good(home: Home) -> None:
    _keep_all(home, "protected_forever", None)


@pytest.mark.parametrize("build", [copy_checks_that_failed, kept_for_four_days])
def test_none_is_not_said_where_titles_are_held_only_for_a_while(make_home, monkeypatch, build):
    home = make_home(build)

    found = ask(home, {"keep_free_gb": 50})

    save(home, {"keep_free_gb": 50})
    assert passes(home, monkeypatch, at_least=8).keys() == {"a", "b", "c"}
    assert passes(make_home(build), monkeypatch, at_least=8) == {}
    _cannot_tell(found)


def test_none_is_said_where_every_title_is_kept_for_good(make_home, monkeypatch):
    home = make_home(kept_for_good)

    found = ask(home, {"keep_free_gb": 50})

    assert (found.known, found.count) == (True, 0)
    save(home, {"keep_free_gb": 50})
    assert passes(home, monkeypatch, at_least=8) == {}


def test_a_disk_short_of_nothing_is_told_for_sure_whatever_is_not_yet_checked(make_home):
    home = make_home(unchecked_and_over_the_limit)

    found = ask(home, {"daily_limit_gb": 100})

    assert (found.known, found.count, found.about) == (True, 0, False)


def test_a_raised_amount_names_what_goes_and_how_much_of_it_today(make_home):
    home = make_home(plain)
    save(home, {"daily_limit_gb": 20})

    found = ask(home, {"keep_free_gb": 45})

    # 5 free: the saved 20 takes a and b, the proposed 45 also c and d, past today's limit.
    assert titles(found) == ["c", "d"]
    assert (found.count, found.bytes, found.more) == (2, 20 * GB, 0)
    assert (found.today.count, found.about) == (0, False)


def test_asked_for_every_title_one_that_goes_anyway_is_named_too(make_home):
    home = make_home(plain)
    save(home, {"daily_limit_gb": 20})

    found = ask(home, {"keep_free_gb": 45}, every=True)

    # Those that go because of the amount are named first.
    assert titles(found) == ["c", "d", "a", "b"]
    assert (found.sooner, found.sooner_bytes) == (("c", "d"), 20 * GB)
    assert (found.count, found.bytes) == (4, 40 * GB)
    assert found.today == preview.Tally(2, 20 * GB)


def test_asked_for_every_title_less_to_keep_free_names_what_still_has_to_go(make_home):
    home = make_home(plain)
    save(home, {"keep_free_gb": 45})

    assert titles(ask(home, {"keep_free_gb": 20})) == []
    found = ask(home, {"keep_free_gb": 20}, every=True)
    assert (titles(found), found.sooner) == (["a", "b"], ())


@pytest.mark.parametrize("every", [False, True])
def test_a_disk_eviction_has_stopped_on_is_named_and_a_save_is_still_asked_about(make_home, every):
    home = make_home(plain)
    save(home, {"daily_limit_gb": 20})
    assert ask(home, {"keep_free_gb": 45}, every=every).stopped == ()
    run._set_notice(home.conn, home.folder("films"), "stopped", "no_rise")

    found = ask(home, {"keep_free_gb": 45}, every=every)

    assert found.stopped == (home.folder("films"),)
    assert {"c", "d"} <= set(found.ids) and found.sooner == ("c", "d")
    assert found.today == preview.Tally()


def test_beside_a_disk_eviction_has_stopped_on_another_still_has_titles_going_today(make_home):
    home = make_home(two_disks)
    run._set_notice(home.conn, home.folder("more"), "stopped", "no_rise")

    found = ask(home, {"plex_libraries": ["1", "2"], "keep_free_gb": 30}, every=True)

    assert found.stopped == (home.folder("more"),)
    # a and b go from the disk that works, 15 GB free; x, y and z wait on the other.
    assert sorted(found.ids) == ["a", "b", "x", "y", "z"]
    assert found.today == preview.Tally(2, 20 * GB)


@pytest.mark.parametrize(("build", "change"), CHANGES)
def test_asked_for_every_title_the_preview_leaves_out_none_that_goes(
    make_home, monkeypatch, build, change
):
    home = make_home(build)
    changes = change(home)
    found = ask(home, changes, every=True)
    assert found.known, found.reason
    # What it says goes because of the change is what a save of it is asked about.
    assert set(found.sooner) == set(ask(home, changes).ids) <= set(found.ids)
    save(home, changes)
    took = passes(home, monkeypatch)

    # Which titles is an estimate where nobody has looked for a copy of some.
    assert found.count if home.unchecked else took.keys() == set(found.ids)


def test_more_than_three_titles_are_counted_and_the_first_three_named(make_home, monkeypatch):
    monkeypatch.setattr(preview, "_NAMED", 3)
    home = make_home(plain)

    found = ask(home, {"keep_free_gb": 65})

    assert titles(found) == ["c", "d", "e"]
    assert (found.count, found.more, found.bytes) == (4, 1, 40 * GB)
    assert len(set(found.ids)) == 4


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


def test_one_sure_to_go_anyway_is_not_named_and_one_that_may_stay_is(make_home):
    home = make_home(doubtful)
    home.conn.execute(
        "INSERT INTO copy_checks (media_item_id, checked_at, found) VALUES ('lost', ?, 1)",
        (NOW.isoformat(),),
    )
    home.conn.commit()

    found = ask(home, {"keep_free_gb": 35})

    # 5 free: the saved 20 takes lost and unasked, and nobody has looked for a copy of that one.
    assert titles(found) == ["unasked", "c"]
    assert found.about


def test_a_title_whose_file_is_not_as_recorded_covers_nothing(make_home):
    home = make_home(plain)
    with open(home.paths["c"], "r+b") as file:
        file.truncate(3 * GB)

    found = ask(home, {"keep_free_gb": 35})

    assert titles(found) == ["c", "d"]
    assert found.about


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

    monkeypatch.setattr(across, "line_for", line_that_writes)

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
