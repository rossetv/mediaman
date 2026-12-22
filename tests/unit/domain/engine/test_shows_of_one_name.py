"""Two shows share a name, an older animated one and a newer one with people: whichever way a
release or a file comes to the older one, it is not taken when it is the newer one's, and what is
right is. A file of the newer one that lies in its place is found, and replaced only once the right
one is in."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing.run import Folder, Importer, Result, is_not_placed
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService, InMemoryStatusStore
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.search.context import load_context
from mediaman.domain.engine.search.rss import RssLoop
from mediaman.domain.engine.search.runner import SearchRunner

NOW = datetime(2026, 7, 10, 12, 0, tzinfo=UTC)
ISO = NOW.isoformat()
OLD_S1 = ("The Boy on the Pier", "The Lamp Returns", "The South Mole", "The Keepers of the Rock")
NEW_S1 = ("Finn", "Keepers", "The Rock", "Into the Dark")

#: What the names of the other show's releases of S01E01 or S01E04 prove it by.
YEAR_AFTER = "Harbour.Lights.S01E01.2024.2160p.NF.WEB-DL.DDP5.1.H.265-GRP"
OTHER_TITLE = "Harbour.Lights.S01E04.Into.the.Dark.2160p.NF.WEB-DL.H.265-GRP"
SILENT = "Harbour.Lights.S01E01.2160p.NF.WEB-DL.DV.H.265-GRP"
PACK_WITH_YEAR = "Harbour.Lights.S01.2024.2160p.NF.WEB-DL.H.265-GRP"
SILENT_PACK = "Harbour.Lights.S01.2160p.NF.WEB-DL.H.265-GRP"
RIGHT = "Harbour.Lights.S01E01.The.Boy.on.the.Pier.1080p.WEB-DL.x264-GRP"
RIGHT_4 = "Harbour.Lights.S01E04.The.Keepers.of.the.Rock.1080p.WEB-DL.x264-GRP"
RIGHT_SILENT = "Harbour.Lights.S01E01.1080p.BluRay.x264-GRP"


class _Indexer:
    def __init__(self, *names: str) -> None:
        self.names, self.id = names, 0

    def _items(self) -> list[NewznabItem]:
        return [
            NewznabItem(
                title=name, guid=f"guid-{name}", link="https://dl.example.invalid/get",
                size=2 * 1024**3, pubdate=NOW - timedelta(hours=3), indexer_id=self.id,
                categories=(5040,), grabs=None, tvdbid=None, imdbid=None, tmdbid=None,
                tvmazeid=None,
            )
            for name in self.names
        ]  # fmt: skip

    def search(self, *_args, **_kw):
        return self._items()

    def rss(self, *_args, offset=0, **_kw):
        return self._items()[offset:]


class _Grabber:
    def __init__(self) -> None:
        self.names: list[str] = []

    def grab(self, verdict, _ctx, **_kw):
        self.names.append(verdict.candidate.name)
        return "ref"


class World:
    def __init__(self, conn, monkeypatch, tmp_path) -> None:
        self.conn, self.runners = conn, []
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
        self.root = tmp_path / "tv"
        self.job = self.root / ".mediaman-incoming" / "mm-tv" / "job"
        self.job.mkdir(parents=True)
        (self.root / "Quiet Orchard").mkdir()
        self.profile = conn.execute(
            "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
            " max_quality) VALUES ('Example UHD', 'tv', 'HDTV-720p', 'Bluray-2160p',"
            " 'Bluray-2160p')"
        ).lastrowid
        conn.commit()
        self.root_id = store.add_root_folder(conn, "tv", str(self.root), ISO)
        self.old, self.eps = self.show("Harbour Lights", 901, 2005, 23, OLD_S1, "2005-02-21")
        self.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: NOW)

    def show(self, title, tmdb_id, year, minutes, titles, aired):
        series = store.add_series(
            self.conn, tmdb_id=tmdb_id, title=title, now=ISO, year=year, tvdb_id=tmdb_id + 7000,
            runtime_minutes=minutes, profile_id=self.profile, root_folder_id=self.root_id,
            path=f"{title} [{year}]",
        )  # fmt: skip
        return series, [
            store.add_episode(self.conn, series, 1, n, title=t, air_date_utc=aired)
            for n, t in enumerate(titles, 1)
        ]

    def add_newer(self):
        """The newer show comes into the library, and the two are told to share a name."""
        self.new, self.new_eps = self.show(
            "Harbour Lights (2024)", 902, 2024, 55, NEW_S1, "2024-02-22"
        )
        # Nothing of it is wanted, so what is asked for is the older one's.
        self.conn.execute("UPDATE engine_series SET monitored = 0 WHERE id = ?", (self.new,))
        namesakes.link(self.conn)
        self.conn.commit()

    def file(self, series, episodes, release, *, name="old.mkv", quality="WEBDL-2160p"):
        folder = Path(store.get_title_path(self.conn, "series", series))
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"what is there")
        return store.add_episode_file(
            self.conn, episodes, name, ISO, quality_name=quality, release_title=release
        )

    def slots(self, *names):
        indexer = _Indexer(*names)
        indexer.id = self.conn.execute(
            "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
            " VALUES ('one', 'https://one.example.invalid', 'x', ?)",
            (ISO,),
        ).lastrowid
        self.conn.commit()
        return [IndexerSlot(id=indexer.id, name="One", client=indexer)]

    def runner(self, *names):
        grabber = _Grabber()
        runner = SearchRunner(self.slots(*names), self.status, grabber, clock=lambda: NOW)
        runner.start()
        self.runners.append(runner)
        return runner, grabber

    def search(self, *names, reason="backlog"):
        """What an automatic search of the older show's season takes of *names*."""
        runner, grabber = self.runner(*names)
        search_state.enqueue(self.conn, Unit("tv", self.old, 1), reason, ISO)
        runner.run_next()
        return grabber.names

    def feed(self, *names):
        grabber = _Grabber()
        slots = {s.id: s for s in self.slots(*names)}
        RssLoop(slots, self.status, grabber, connect=lambda: self.conn, clock=lambda: NOW).poll()
        return grabber.names

    def download(self, release, *files, episodes=None, minutes=60, title=None):
        """The import of a finished download of *release*, whose *files* run *minutes*, or each as
        long as a dict of them says."""
        for name in files:
            path = self.job / name
            path.write_bytes(b"new video " * 9)
        grab = state.begin_grab(
            self.conn, tracking_id="trk", kind="tv", title_id=title or self.old,
            release_title=release, origin="backlog", now=ISO, guid=f"guid-{release}",
            episode_ids=episodes or [self.eps[0]],
        )  # fmt: skip
        state.set_grab_state(self.conn, grab, "completed", ISO)
        self.next: list[Unit] = []

        def read(path):
            each = minutes.get(path.name) if isinstance(minutes, dict) else minutes
            # What the library has already runs as the newer show does.
            return 3600.0 if path.name == "old.mkv" else each and each * 60.0

        done = Importer(
            lambda: self.conn, clock=lambda: ISO, read=read, next_release=self.next.append
        ).import_job(
            DownloadJob(
                client_id="1",
                tracking_id="trk",
                name="job",
                status=JobStatus.COMPLETED,
                category="mm-tv",
                total_bytes=0,
                remaining_bytes=0,
                in_history=True,
            ),
            str(self.job),
        )
        return done, state.get_grab(self.conn, grab)

    def look(self, minutes=60):
        return namesakes.look_over(
            self.conn, read=lambda _p: None if minutes is None else minutes * 60.0
        )

    def state_of(self, file_id):
        return store.get_episode_file(self.conn, file_id)["other_show_state"]

    def missing(self):
        lists = planner.wanted_lists(self.conn, NOW)
        return {slot for unit in lists.missing for slot in unit.slots}


@pytest.fixture
def world(conn, monkeypatch, tmp_path):
    w = World(conn, monkeypatch, tmp_path)
    yield w
    for runner in w.runners:
        runner.stop()


# --- An automatic search ---------------------------------------------------


@pytest.mark.parametrize("name", [YEAR_AFTER, OTHER_TITLE, PACK_WITH_YEAR])
def test_a_search_takes_no_release_that_proves_to_be_the_others(world, name):
    world.add_newer()
    assert world.search(name, RIGHT, RIGHT_4) == [RIGHT, RIGHT_4]


def test_a_release_that_proves_itself_goes_before_a_better_one_that_does_not(world):
    world.add_newer()
    assert world.search(SILENT, RIGHT) == [RIGHT]


def test_a_name_that_tells_nothing_is_still_taken_where_nothing_better_is_offered(world):
    world.add_newer()
    assert world.search(RIGHT_SILENT) == [RIGHT_SILENT]


def test_without_a_show_of_its_name_a_better_release_goes_first_as_ever(world):
    assert world.search(SILENT, RIGHT) == [SILENT]


def test_a_release_with_the_year_an_episode_aired_is_taken(world):
    long, _ = world.show("Some Show", 903, 2019, 45, ("The Return",), "2023-10-01")
    runner, grabber = world.runner("Some.Show.S01E01.2023.1080p.WEB-DL.H.264-GRP")
    search_state.enqueue(world.conn, Unit("tv", long, 1), "backlog", ISO)
    runner.run_next()
    assert len(grabber.names) == 1


def test_a_year_that_fits_nothing_of_the_show_is_refused_with_no_other_show_known(world):
    assert world.search(YEAR_AFTER) == []


@pytest.mark.parametrize(("tagged", "taken"), [(7901, True), (7902, False)])
def test_an_id_settles_what_the_name_leaves_open(world, tagged, taken, monkeypatch):
    world.add_newer()
    items = _Indexer._items
    monkeypatch.setattr(
        _Indexer, "_items", lambda self: [replace(i, tvdbid=tagged) for i in items(self)]
    )
    assert bool(world.search(SILENT)) is taken


# --- An upgrade, the feed and a person's pick --------------------------------


@pytest.mark.parametrize("name", [YEAR_AFTER, OTHER_TITLE])
def test_no_upgrade_is_the_others(world, name):
    world.add_newer()
    for n, ep in enumerate(world.eps):
        world.file(world.old, [ep], None, name=f"{n}.mkv", quality="WEBDL-1080p")
    assert world.search(name, reason="cutoff") == []


def test_a_good_file_is_not_given_up_for_a_release_nothing_would_tell_apart(world):
    world.add_newer()
    world.file(world.old, [world.eps[0]], None, quality="WEBDL-1080p")
    assert world.search(SILENT, reason="cutoff") == [SILENT]  # its length will tell
    world.conn.execute("UPDATE engine_series SET runtime_minutes = 50")
    world.conn.commit()
    assert world.search(SILENT, reason="cutoff") == []


@pytest.mark.parametrize("name", [YEAR_AFTER, OTHER_TITLE, PACK_WITH_YEAR])
def test_the_feed_brings_nothing_of_the_others(world, name):
    world.add_newer()
    assert world.feed(name) == []


def test_the_feed_still_brings_the_shows_own(world):
    world.add_newer()
    assert world.feed(RIGHT) == [RIGHT]


@pytest.mark.parametrize("name", [YEAR_AFTER, OTHER_TITLE, PACK_WITH_YEAR])
def test_a_person_is_neither_offered_the_others_nor_given_it(world, name):
    world.add_newer()
    runner, _ = world.runner(name, RIGHT)
    key = TitleKey("tv", 901)
    assert [r.name for r in runner.search_releases(key, 1)] == [RIGHT]
    picked = Release(
        key=key, guid=f"guid-{name}", indexer_id=runner._indexers[0].id, indexer="One", name=name,
        quality="WEBDL-2160p", size_bytes=1, age_days=0, episodes=(EpisodeRef(1, 1),),
        languages=(), dolby_vision=False, season_pack=False, rejections=(),
    )  # fmt: skip
    verdict, _ = runner.verdict_for(picked, replace_existing=True)
    assert "Harbour Lights (2024)" in verdict.rejections[0].text


# --- A finished download ----------------------------------------------------


@pytest.mark.parametrize(
    ("release", "minutes"),
    [(YEAR_AFTER, None), (YEAR_AFTER, 60), ("Harbour.Lights.S01E01.1080p.WEB-GRP", 60)],
)
def test_a_download_of_the_others_is_refused_blocked_and_followed_by_the_next(
    world, release, minutes
):
    world.add_newer()
    done, grab = world.download(release, "a.mkv", minutes=minutes)
    assert (done.result, grab["state"], done.folder) == (Result.FAILED, "failed", Folder.MAY_GO)
    assert "Harbour Lights (2024)" in grab["last_error"]
    assert world.next == [Unit("tv", world.old, 1)]
    assert store.get_episode(world.conn, world.eps[0])["file_id"] is None

    def blocked(series):
        return state.is_blocklisted(
            world.conn, "tv", release, guid=f"guid-{release}", title_id=series
        )

    # It is the right one for the newer show, which may still take it.
    assert blocked(world.old) and not blocked(world.new)


@pytest.mark.parametrize("minutes", [23, 33])
def test_a_download_no_length_speaks_against_is_imported(world, minutes):
    world.add_newer()
    done, _ = world.download("Harbour.Lights.S01E01.1080p.WEB-GRP", "a.mkv", minutes=minutes)
    assert done.result is Result.IMPORTED


def test_a_long_video_is_imported_when_no_other_show_has_the_name_or_a_known_length(world):
    release = "Harbour.Lights.S01E01.1080p.WEB-GRP"
    assert world.download(release, "a.mkv")[0].result is Result.IMPORTED


def test_a_long_video_is_imported_when_the_episodes_own_length_is_unknown(world):
    world.add_newer()
    world.conn.execute("UPDATE engine_series SET runtime_minutes = NULL WHERE id = ?", (world.old,))
    world.conn.commit()
    done, _ = world.download("Harbour.Lights.S01E01.1080p.WEB-GRP", "a.mkv")
    assert done.result is Result.IMPORTED


def test_an_episode_of_the_older_show_is_not_taken_for_the_newer(world):
    world.add_newer()
    done, grab = world.download(
        "Harbour.Lights.S01E01.1080p.WEB-GRP", "a.mkv", minutes=23, title=world.new,
        episodes=[world.new_eps[0]],
    )  # fmt: skip
    assert done.result is Result.FAILED and "Harbour Lights (2005)" in grab["last_error"]


def test_each_file_of_a_pack_is_looked_at(world):
    world.add_newer()
    files = {
        "Harbour.Lights.S01E01.The.Boy.on.the.Pier.mkv": 23,
        "Harbour.Lights.S01E02.mkv": 47,  # twice as long, in a pack that is this show's
        "Harbour.Lights.S01E04.Into.the.Dark.mkv": 56,
    }
    done, _ = world.download(SILENT_PACK, *files, episodes=world.eps, minutes=files)
    assert done.result is Result.IMPORTED
    has = [store.get_episode(world.conn, e)["file_id"] is not None for e in world.eps]
    assert has == [True, True, False, False]


def test_a_pack_that_names_nothing_is_told_by_the_length_of_its_files(world):
    world.add_newer()
    files = [f"Harbour.Lights.S01E0{n}.mkv" for n in (1, 2, 4)]
    done, _ = world.download(SILENT_PACK, *files, episodes=world.eps, minutes=56)
    assert done.result is Result.FAILED


def test_a_name_and_a_length_that_disagree_are_left_for_a_person(world):
    world.add_newer()
    done, grab = world.download(YEAR_AFTER, "a.mkv", minutes=23)
    assert done.folder is Folder.KEPT and is_not_placed(grab["state"], grab["last_error"])
    assert (world.job / "a.mkv").exists()


# --- Files the library has already --------------------------------------------


def test_a_wrong_file_counts_as_none_and_goes_only_once_the_right_one_is_in(world):
    world.add_newer()
    world.file(world.new, [world.new_eps[0]], None)
    wrong = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    kept = Path(store.get_title_path(world.conn, "series", world.old)) / "old.mkv"
    assert world.eps[0] not in world.missing()

    assert world.look() == 1
    assert world.eps[0] in world.missing()
    assert kept.exists()
    assert YEAR_AFTER not in world.search(YEAR_AFTER, RIGHT)

    # A try that fails leaves it.
    world.download(SILENT, "a.mkv")
    assert kept.exists() and store.get_episode(world.conn, world.eps[0])["file_id"] == wrong
    world.conn.execute("UPDATE engine_grabs SET tracking_id = 'before'")
    world.conn.commit()

    done, _ = world.download(RIGHT, "b.mkv", minutes=23)
    assert done.result is Result.IMPORTED
    assert not kept.exists()
    assert world.eps[0] not in world.missing()
    assert store.get_episode_file(world.conn, wrong) is None


def test_a_worse_copy_is_an_upgrade_over_a_file_of_another_show(world):
    world.add_newer()
    world.file(world.new, [world.new_eps[3]], None)
    world.file(world.old, [world.eps[3]], OTHER_TITLE)
    world.look()
    ctx = load_context(world.conn, Unit("tv", world.old, 1), NOW)
    assert world.eps[3] not in ctx.standings
    assert world.search(RIGHT_4) == [RIGHT_4]


def test_where_the_other_show_lacks_the_episode_a_person_decides(world):
    world.add_newer()
    wrong = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    world.look()
    assert world.state_of(wrong) == namesakes.LACKS
    assert world.eps[0] not in world.missing()

    namesakes.settle(world.conn, wrong, replace=True)
    world.look()
    assert world.eps[0] in world.missing()


def test_a_file_a_person_keeps_is_never_asked_about_again(world):
    world.add_newer()
    wrong = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    world.look()
    namesakes.settle(world.conn, wrong, replace=False)
    world.look()
    assert world.state_of(wrong) == namesakes.KEPT
    assert namesakes.files_of_others(world.conn) == []


def test_a_file_whose_length_is_this_shows_is_left_for_a_person(world):
    world.add_newer()
    world.file(world.new, [world.new_eps[0]], None)
    doubted = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    world.look(minutes=23)
    assert world.state_of(doubted) == namesakes.LENGTH
    assert world.eps[0] not in world.missing()


def test_a_file_that_comes_in_later_is_found_at_the_next_look(world):
    world.add_newer()
    assert world.look() == 0
    world.file(world.new, [world.new_eps[0]], None)
    world.file(world.old, [world.eps[0]], YEAR_AFTER)
    assert world.look() == 1


@pytest.mark.parametrize(
    "release", [RIGHT, RIGHT_SILENT, None, "Harbour.Lights.S01E01.2005.1080p.WEB-DL-GRP", "x9f3"]
)
def test_a_file_nothing_proves_wrong_is_left_alone_and_unread(world, release):
    world.add_newer()
    world.file(world.old, [world.eps[0]], release)

    def read(_path):
        raise AssertionError("no file is opened")

    assert namesakes.look_over(world.conn, read=read) == 0
    assert world.eps[0] not in world.missing()


def test_a_file_whose_disk_is_away_waits_for_a_later_look(world):
    world.add_newer()
    world.file(world.old, [world.eps[0]], YEAR_AFTER)
    path = Path(store.get_title_path(world.conn, "series", world.old)) / "old.mkv"
    path.rename(path.with_suffix(".away"))
    assert world.look() == 0
    path.with_suffix(".away").rename(path)
    assert world.look() == 1


# --- What it costs ------------------------------------------------------------


def test_a_library_of_a_thousand_shows_costs_a_search_nothing_and_a_look_a_few_reads(world):
    world.add_newer()
    asked: list[str] = []

    def cost(work):
        asked.clear()
        world.conn.set_trace_callback(asked.append)
        work()
        world.conn.set_trace_callback(None)
        return len(asked)

    def search():
        load_context(world.conn, Unit("tv", world.old, 1), NOW)

    few = cost(search), cost(world.look)
    for n in range(1000):
        store.add_series(world.conn, tmdb_id=5000 + n, title=f"Show number {n}", now=ISO)
    world.look()
    assert (cost(search), cost(world.look)) == few
    assert not any(sql.startswith(("UPDATE", "INSERT")) for sql in asked)
