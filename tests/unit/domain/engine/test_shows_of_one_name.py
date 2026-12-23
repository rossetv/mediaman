"""Two shows share a name, an older animated one and a newer one with people: whichever way a
release or a file comes to the older one, it is not taken when it is the newer one's, and what is
right is. A file of the newer one that lies in its place is found, and replaced only once the right
one is in."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mediaman.domain.engine import current, failures, state
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.decide.whose import Show, Told
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.importing.run import Folder, Importer, Result, is_not_placed
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService, InMemoryStatusStore
from mediaman.domain.engine.library import namesakes, store, wanted
from mediaman.domain.engine.search.context import load_context
from mediaman.domain.engine.search.rss import RssLoop
from mediaman.domain.engine.search.runner import SearchRunner
from tests.helpers.factories import insert_media_item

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
#: How a file of the older show's S01E01 is named once it is filed.
FILED = "Harbour Lights - S01E01 - The Boy on the Pier WEBDL-2160p"
RIGHT_SILENT = "Harbour.Lights.S01E01.1080p.BluRay.x264-GRP"


class _Indexer:
    def __init__(self, *names: str) -> None:
        self.names, self.id = names, 0
        #: What its items say instead: an id they are tagged with, or their categories.
        self.tags: dict = {}

    def _items(self) -> list[NewznabItem]:
        items = [
            NewznabItem(
                title=name, guid=f"guid-{name}", link="https://dl.example.invalid/get",
                size=2 * 1024**3, pubdate=NOW - timedelta(hours=3), indexer_id=self.id,
                categories=(5040,), grabs=None, tvdbid=None, imdbid=None, tmdbid=None,
                tvmazeid=None,
            )
            for name in self.names
        ]  # fmt: skip
        return [replace(item, **self.tags) for item in items]

    def search(self, *_args, **_kw):
        return self._items()

    def rss(self, *_args, offset=0, **_kw):
        return self._items()[offset:]


class _Grabber:
    def __init__(self) -> None:
        self.names: list[str] = []
        self.episodes: list[tuple[int, ...]] = []
        self.picked: list[bool] = []

    def grab(self, verdict, _ctx, *, picked=False, **_kw):
        self.names.append(verdict.candidate.name)
        self.episodes.append(verdict.candidate.episode_ids)
        self.picked.append(picked)
        return "ref"


class World:
    def __init__(self, conn, monkeypatch, tmp_path) -> None:
        self.conn, self.runners = conn, []
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
        # An upgrade is taken only while an engine says which disks its download goes through.
        monkeypatch.setattr(current, "engine", lambda: FakeEngine(now=NOW))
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
        #: What is asked for.
        self.unit = Unit("tv", self.old, 1)
        self.tags: dict = {}
        self.job_names: list[str] = []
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
        indexer.tags = self.tags
        indexer.id = self.conn.execute(
            "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
            " VALUES ('one', 'https://one.example.invalid', 'x', ?)",
            (ISO,),
        ).lastrowid
        # Searches wait until a download client is set up.
        self.conn.execute(
            "INSERT INTO engine_download_clients (kind, name, url)"
            " VALUES ('stand-in', 'client', 'http://client.example.invalid')"
        )
        self.conn.commit()
        return [IndexerSlot(id=indexer.id, name="One", client=indexer)]

    def runner(self, *names):
        grabber = _Grabber()
        runner = SearchRunner(self.slots(*names), self.status, grabber, clock=lambda: NOW)
        runner.start()
        self.runners.append(runner)
        return runner, grabber

    def search(self, *names, reason="backlog"):
        """What an automatic search for the older show's season takes of *names*."""
        runner, grabber = self.runner(*names)
        search_state.enqueue(self.conn, self.unit, reason, ISO)
        runner.run_next()
        return grabber.names

    def feed(self, *names):
        grabber = _Grabber()
        slots = {s.id: s for s in self.slots(*names)}
        RssLoop(slots, self.status, grabber, connect=lambda: self.conn, clock=lambda: NOW).poll()
        return grabber.names

    def lengths(self, older, newer):
        for series, minutes in ((self.old, older), (self.new, newer)):
            self.conn.execute(
                "UPDATE engine_series SET runtime_minutes = ? WHERE id = ?", (minutes, series)
            )
        self.conn.commit()

    def folder(self, series):
        return Path(store.get_title_path(self.conn, "series", series))

    def download(
        self, release, *files, episodes=None, minutes=60, title=None, there=60, tracking="trk",
        origin="backlog", asked=False, picked=False, **parts,
    ):  # fmt: skip
        """The import of a finished download of *release*, whose *files* run *minutes*, or each as
        long as a dict of them says; what the library has runs *there*."""
        for name in files:
            path = self.job / name
            path.write_bytes(f"new video|{tracking}|{name}|".encode().ljust(90, b"x"))
        film = self.unit.kind == "movie"
        grab = state.begin_grab(
            self.conn, tracking_id=tracking, kind=self.unit.kind,
            title_id=title or self.unit.title_id, release_title=release, origin=origin, now=ISO,
            guid=f"guid-{release}", episode_ids=() if film else episodes or [self.eps[0]],
            movie_id=self.unit.title_id if film else None, asked=int(asked or picked),
            **({"picked": 1} if picked else {}),
        )  # fmt: skip
        state.set_grab_state(self.conn, grab, "completed", ISO)
        self.next: list[Unit] = []

        def read(path):
            # Told by what it holds, as it is read where it was placed too.
            what, *whose = path.read_bytes().decode().split("|")
            if what != "new video" or whose[0] != tracking:
                return there and there * 60.0
            each = minutes.get(whose[1]) if isinstance(minutes, dict) else minutes
            return each and each * 60.0

        importer = Importer(
            lambda: self.conn, clock=lambda: ISO, read=read, next_release=self.next.append, **parts
        )
        job = DownloadJob(
            client_id="1",
            tracking_id=tracking,
            name="job",
            status=JobStatus.COMPLETED,
            category="mm-tv",
            total_bytes=0,
            remaining_bytes=0,
            in_history=True,
        )
        #: Hands the same download over again.
        self.again = lambda: importer.import_job(job, str(self.job))
        done = self.again()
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


def test_an_episode_that_proves_itself_goes_before_a_season_that_does_not(world):
    world.add_newer()
    runner, grabber = world.runner(SILENT_PACK, RIGHT)
    search_state.enqueue(world.conn, world.unit, "backlog", ISO)
    runner.run_next()
    # The season is for the others alone, which nothing surer brings.
    assert dict(zip(grabber.names, grabber.episodes, strict=True)) == {
        RIGHT: (world.eps[0],),
        SILENT_PACK: tuple(world.eps[1:]),
    }


@pytest.mark.parametrize(("quality", "taken"), [("1080p", "episode"), ("2160p", "season")])
def test_an_episode_by_the_shows_name_goes_before_a_season_as_good_known_by_its_id_alone(
    world, quality, taken
):
    world.tags = {"tvdbid": 7901}
    season = f"BBC.Harbour.Lights.S01.{quality}.WEB-DL.x264-GRP"
    assert world.search(season, RIGHT) == [RIGHT if taken == "episode" else season]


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


def test_a_year_that_fits_no_show_known_by_the_name_goes_last_and_is_never_refused(world):
    disc = "Harbour.Lights.S01E01.2016.1080p.BluRay.x264-GRP"
    plain = "Harbour.Lights.S01E01.720p.HDTV.x264-GRP"
    assert world.search(disc) == [disc]
    assert world.search("Harbour.Lights.S01.2016.1080p.BluRay.x264-GRP") != []
    assert world.search(disc, plain) == [plain]
    world.add_newer()
    assert world.search(disc, SILENT, RIGHT) == [RIGHT]
    assert world.search(disc) == [disc]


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


@pytest.mark.parametrize(
    ("older", "newer", "taken"),
    [(23, 55, True), (45, 60, False), (42, 60, False), (30, 22, False), (23, 46, False)],
)
def test_a_good_file_is_put_at_risk_only_where_the_length_of_the_others_would_show(
    world, older, newer, taken
):
    world.add_newer()
    world.lengths(older, newer)
    world.file(world.old, [world.eps[0]], RIGHT, quality="WEBDL-1080p")
    assert world.search(SILENT, reason="cutoff") == ([SILENT] if taken else [])


def test_a_good_file_is_not_put_at_risk_while_any_show_of_its_name_runs_alike(world):
    world.add_newer()
    world.show("Harbour Lights (2015)", 905, 2015, 24, ("One", "Two"), "2015-01-01")
    namesakes.link(world.conn)
    world.conn.commit()
    world.file(world.old, [world.eps[0]], RIGHT, quality="WEBDL-1080p")
    assert world.search(SILENT, reason="cutoff") == []


@pytest.mark.parametrize(("older", "newer"), [(45, 60), (42, 60), (30, 22), (24, 24)])
def test_a_download_nothing_tells_apart_never_takes_a_good_files_place(world, older, newer):
    world.add_newer()
    world.lengths(older, newer)
    world.file(world.old, [world.eps[0]], RIGHT, quality="WEBDL-1080p")
    done, _ = world.download(SILENT, "a.mkv", minutes=newer, there=older, origin="upgrade")
    assert done.result is Result.FAILED and done.folder is Folder.KEPT
    assert (world.folder(world.old) / "old.mkv").exists()


@pytest.mark.parametrize("name", [YEAR_AFTER, OTHER_TITLE, PACK_WITH_YEAR])
def test_the_feed_brings_nothing_of_the_others(world, name):
    world.add_newer()
    assert world.feed(name) == []


def test_the_feed_brings_none_in_doubt_while_one_a_person_chose_waits(world):
    world.tags = {"tvdbid": 7901}
    by_id_alone = f"BBC.{RIGHT_SILENT}"
    assert world.feed(by_id_alone) == [by_id_alone]
    chosen = {"season": 1, "episodes": world.eps[:1], "copies": [(1, "another")]}
    state._set_chosen(world.conn, "tv", world.old, [chosen])
    world.conn.commit()
    assert world.feed(by_id_alone) == [] and world.feed(RIGHT) == [RIGHT]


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


# --- A name that is the show's by an alias alone ------------------------------


@pytest.fixture
def aliased(world):
    """The newer show is Pier Lights, as the older one is known too."""
    world.add_newer()
    world.conn.execute("UPDATE engine_series SET title = 'Pier Lights' WHERE id = ?", (world.new,))
    store.add_alias(world.conn, "series", world.old, "Pier Lights", "tmdb")
    namesakes.link(world.conn)
    world.conn.commit()
    return world


PIER = "Pier.Lights.S01E04.Into.the.Dark.2160p.NF.WEB-DL.H.265-GRP"


def test_an_alias_that_is_another_shows_title_brings_nothing_of_that_show(aliased):
    aliased.file(aliased.old, [aliased.eps[3]], RIGHT_4, quality="WEBDL-1080p")
    assert aliased.search(PIER, reason="cutoff") == [] == aliased.feed(PIER)
    runner, _ = aliased.runner(PIER)
    assert runner.search_releases(TitleKey("tv", 901), 1) == ()

    done, _ = aliased.download(PIER, "a.mkv", episodes=[aliased.eps[3]], origin="upgrade")
    assert done.result is Result.FAILED
    assert (aliased.folder(aliased.old) / "old.mkv").exists()


def test_an_alias_that_tells_nothing_puts_no_good_file_at_risk(aliased):
    aliased.lengths(45, 45)
    aliased.file(aliased.old, [aliased.eps[0]], RIGHT, quality="WEBDL-1080p")
    silent = "Pier.Lights.S01E01.2160p.NF.WEB-DL.H.265-GRP"
    assert aliased.search(silent, reason="cutoff") == []
    assert aliased.search(SILENT, reason="cutoff") == [SILENT]  # only this show has that name


def test_a_file_named_by_the_shows_own_title_is_not_taken_for_that_of_a_show_with_its_alias(
    aliased,
):
    aliased.file(aliased.new, [aliased.new_eps[0]], None)
    file = aliased.file(aliased.old, [aliased.eps[0]], SILENT)
    aliased.look(minutes=55)
    assert aliased.state_of(file) is None


# --- An id that the name contradicts ------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "Harbour.Nights.S01E01.1080p.WEB-DL.H.264-GRP",
        "Harbour.Lights.2.S01E01.1080p.WEB-DL.H.264-GRP",
        "Harbour.Lights.1987.S01E01.1080p.WEB-DL.H.264-GRP",
        "Harbour.Lights.Nights.S01E01.1080p.WEB-DL.H.264-GRP",
    ],
)
def test_the_shows_id_does_not_make_another_shows_release_its_own(world, name):
    world.tags = {"tvdbid": 7901}
    assert world.search(name) == [] == world.feed(name)
    assert world.runner(name)[0].search_releases(TitleKey("tv", 901), 1) == ()


@pytest.mark.parametrize(
    ("name", "replaces"),
    [
        ("Hafenlichter.S01E01.GERMAN.DL.1080p.WEB-DL.H.264-GRP", False),
        ("Harbour.Lights.US.S01E01.1080p.WEB-DL.H.264-GRP", True),
        ("Harbor.Lights.S01E01.1080p.WEB-DL.H.264-GRP", False),
        ("Lights.S01E01.1080p.WEB-DL.H.264-GRP", False),
        ("Harbours.Light.S01E01.1080p.WEB-DL.H.264-GRP", False),
        ("BBC.Harbour.Lights.S01E01.1080p.WEB-DL.H.264-GRP", False),
    ],
)
def test_an_id_stands_in_for_a_name_nobody_knows_but_puts_no_file_at_risk(world, name, replaces):
    world.tags = {"tvdbid": 7901}
    assert world.search(name) == [name]
    world.file(world.old, [world.eps[0]], RIGHT, quality="WEBDL-720p")
    assert world.search(name, reason="cutoff") == ([name] if replaces else [])


@pytest.mark.parametrize("known", ["by its title", "by an alias"])
def test_a_name_that_is_anothers_in_the_library_is_not_a_spin_offs_whatever_its_id_tag(
    world, known
):
    if known == "by an alias":
        store.add_alias(world.conn, "series", world.old, "The Pier", "tmdb")
        world.conn.commit()
    title = "The Pier Junior" if known == "by an alias" else "Harbour Lights Junior"
    junior, _ = world.show(title, 903, 2020, 23, ("One",), "2020-02-21")
    world.conn.commit()
    world.unit, world.tags = Unit("tv", junior, 1), {"tvdbid": 7903}
    name = f"{title.removesuffix(' Junior').replace(' ', '.')}.S01E01.1080p.WEB-DL.H.264-GRP"
    assert world.search(name) == [] == world.feed(name)
    assert world.runner(name)[0].search_releases(TitleKey("tv", 903), 1) == ()


@pytest.mark.parametrize("title", ["Harbour Lights (2020)", "Harbour Lights (US)"])
def test_a_show_told_from_another_by_a_year_or_a_country_keeps_its_own_releases(world, title):
    later, _ = world.show(title, 903, 2020, 23, ("One",), "2020-02-21")
    namesakes.link(world.conn)
    world.conn.commit()
    world.unit, world.tags = Unit("tv", later, 1), {"tvdbid": 7903}
    name = "Harbour.Lights.S01E01.1080p.WEB-DL.H.264-GRP"
    assert world.search(name) == [name]


def test_a_show_with_letters_for_a_name_may_be_posted_without_their_dots(world):
    tide, _ = world.show("Maker's Agents of T.I.D.E.", 903, 2020, 23, ("One",), "2020-02-21")
    world.conn.commit()
    world.unit, world.tags = Unit("tv", tide, 1), {"tvdbid": 7903}
    name = "Agents.of.TIDE.S01E01.1080p.WEB-DL.H.264-GRP"
    assert world.search(name) == [name]


# --- A finished download ----------------------------------------------------


@pytest.mark.parametrize(
    ("release", "minutes"),
    [(YEAR_AFTER, 60), ("Harbour.Lights.S01E01.1080p.WEB-GRP", 60)],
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


SCRAMBLED = ("a8f3k2.mkv", "b7d1m4.mkv", "c5e2n6.mkv", "d1p9q3.mkv")


def _is_held_for_its_names(world, done, grab):
    assert (grab["state"], grab["last_error"]) == ("held", failures.UNNAMED)
    assert done.folder is Folder.KEPT and all((world.job / name).exists() for name in SCRAMBLED)
    assert world.conn.execute("SELECT COUNT(*) FROM engine_wanted_attempts").fetchone()[0] == 0


@pytest.mark.parametrize(("ours", "theirs", "wanted"), [(45, 22, 2), (60, 20, 3)])
def test_the_length_of_a_video_that_may_be_any_of_several_episodes_says_nothing(
    world, ours, theirs, wanted
):
    world.add_newer()
    world.lengths(ours, theirs)
    done, grab = world.download(SILENT_PACK, *SCRAMBLED, episodes=world.eps[:wanted], minutes=ours)
    _is_held_for_its_names(world, done, grab)


def test_the_length_of_the_one_episode_wanted_says_nothing_of_a_seasons_unnamed_videos(world):
    world.add_newer()
    world.lengths(45, 45)
    world.conn.execute(
        "UPDATE engine_episodes SET runtime_minutes = 90 WHERE id = ?", (world.eps[0],)
    )
    world.conn.commit()
    done, grab = world.download(SILENT_PACK, *SCRAMBLED, minutes=45)
    _is_held_for_its_names(world, done, grab)


@pytest.mark.parametrize(("ours", "theirs"), [(24, 24), (45, 55)])
def test_a_shows_own_episodes_beside_those_wanted_are_kept(world, ours, theirs):
    world.add_newer()
    world.lengths(ours, theirs)
    files = [f"Harbour.Lights.S01E0{n}.mkv" for n in (1, 2, 3, 4)]
    done, _ = world.download(SILENT_PACK, *files, episodes=world.eps[:2], minutes=ours)
    assert done.result is Result.IMPORTED and done.folder is Folder.KEPT
    assert [(world.job / name).exists() for name in files] == [False, False, True, True]


def test_an_episode_not_wanted_that_runs_as_the_shows_does_vouches_for_no_other(world):
    world.add_newer()
    files = {f"Harbour.Lights.S01E0{n}.mkv": length for n, length in ((1, 56), (2, 56), (3, 23))}
    done, grab = world.download(SILENT_PACK, *files, episodes=world.eps[:2], minutes=files)
    assert (done.folder, grab["state"]) == (Folder.KEPT, "held")
    assert all((world.job / name).exists() for name in files)


def test_the_others_episodes_beside_those_wanted_go_with_the_folder(world):
    world.add_newer()
    files = [f"Harbour.Lights.S01E0{n}.mkv" for n in (1, 2, 3, 4)]
    done, _ = world.download(SILENT_PACK, *files, episodes=[world.eps[0]], minutes=56)
    assert (done.result, done.folder) == (Result.FAILED, Folder.MAY_GO)


def test_a_video_of_twice_the_length_waits_for_a_person_and_nothing_is_blocked_or_deleted(world):
    world.add_newer()
    done, grab = world.download("Harbour.Lights.S01E01.1080p.WEB-GRP", "a.mkv", minutes=46)
    assert (done.result, grab["state"]) == (Result.HELD, "held")
    assert "two episodes" in grab["last_error"]
    assert (world.job / "a.mkv").exists()
    assert state.blocklist_of(world.conn, "tv", world.old) == []


def test_a_file_named_for_two_episodes_is_imported_as_both(world):
    world.add_newer()
    release = "Harbour.Lights.S01E01E02.1080p.WEB-GRP"
    done, _ = world.download(release, f"{release}.mkv", episodes=world.eps[:2], minutes=46)
    assert done.result is Result.IMPORTED


@pytest.mark.parametrize("minutes", [23, None])
def test_a_name_the_length_does_not_bear_out_is_left_for_a_person(world, minutes):
    world.add_newer()
    done, grab = world.download(YEAR_AFTER, "a.mkv", minutes=minutes)
    assert done.folder is Folder.KEPT and is_not_placed(grab["state"], grab["last_error"])
    assert (world.job / "a.mkv").exists()


def test_a_copy_overtaken_by_a_better_file_is_left_for_a_person_and_not_deleted(world):
    world.add_newer()
    world.file(world.old, [world.eps[0]], None)
    done, grab = world.download("Harbour.Lights.S01E01.720p.WEB-GRP", "a.mkv", minutes=23, there=23)
    assert done.folder is Folder.KEPT and is_not_placed(grab["state"], grab["last_error"])
    assert (world.job / "a.mkv").exists() and (world.folder(world.old) / "old.mkv").exists()


# --- Files the library has already --------------------------------------------


def test_a_wrong_file_goes_only_once_a_person_says_so_and_the_right_one_is_in(world):
    world.add_newer()
    world.file(world.new, [world.new_eps[0]], None)
    wrong = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    there = world.folder(world.old) / "old.mkv"

    assert world.look() == 1
    # The other show has its own, and still nothing is looked for, nor replaced by what comes.
    assert world.state_of(wrong) == namesakes.HAS_OWN
    assert world.eps[0] not in world.missing()
    assert world.search(RIGHT) == []
    assert world.download(RIGHT, "a.mkv", minutes=23, tracking="early")[0].result is Result.STOPPED
    assert there.exists()

    [line] = namesakes.lines(world.conn)
    assert line.asks
    namesakes.settle(world.conn, wrong, replace=True, shown=line.shown)
    assert world.eps[0] in world.missing()
    assert YEAR_AFTER not in world.search(YEAR_AFTER, RIGHT)

    # A try that fails leaves it.
    world.download(SILENT, "a.mkv", tracking="first")
    assert there.exists() and store.get_episode(world.conn, world.eps[0])["file_id"] == wrong

    done, _ = world.download(RIGHT, "b.mkv", minutes=23)
    assert done.result is Result.IMPORTED
    assert not there.exists()
    assert world.eps[0] not in world.missing()
    assert store.get_episode_file(world.conn, wrong) is None
    assert (world.folder(world.new) / "old.mkv").exists()


def test_a_file_put_in_the_place_of_one_a_person_had_replaced_is_not_deleted(world):
    world.add_newer()
    wrong = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    world.look()
    namesakes.settle(world.conn, wrong, replace=True)
    there = world.folder(world.old) / "old.mkv"
    there.write_bytes(b"the right one, put there by hand")
    world.conn.execute("UPDATE engine_episode_files SET size_bytes = 13")
    world.conn.commit()
    assert world.download(RIGHT, "b.mkv", minutes=23)[0].result is Result.IMPORTED
    assert there.read_bytes() == b"the right one, put there by hand"


@pytest.mark.parametrize(
    ("release", "name", "how"),
    [
        (SILENT, "old.mkv", namesakes.HAS_OWN),
        # The title it was filed with is this show's, whatever it is: that leaves a doubt.
        (None, f"{FILED}.mkv", namesakes.RUNS),
        (None, f"{YEAR_AFTER}.mkv", namesakes.HAS_OWN),
        # Read in from its files, which are named by the show they were filed under.
        (FILED, f"{FILED}.mkv", namesakes.RUNS),
        # Its release has the year of this show, and its length disagrees.
        ("Harbour.Lights.2005.S01E01.1080p.WEB-DL.x264-GRP", "old.mkv", namesakes.RUNS),
    ],
)
def test_a_file_whose_name_does_not_give_it_away_is_found_by_its_length(world, release, name, how):
    world.add_newer()
    world.file(world.new, [world.new_eps[0]], None)
    file = world.file(world.old, [world.eps[0]], release, name=name)
    # Another runs as the guide says of this show, so the guide is not what is wrong.
    world.file(world.old, [world.eps[1]], None, name="right.mkv")

    def read(path):
        return (23 if path.name == "right.mkv" else 60) * 60.0

    assert namesakes.look_over(world.conn, read=read) == 1
    assert world.state_of(file) == how


def test_the_right_copy_a_person_picks_replaces_a_wrong_file_nobody_has_found_yet(world):
    world.add_newer()
    world.file(world.old, [world.eps[0]], SILENT)
    done, _ = world.download(RIGHT, "a.mkv", minutes=23, origin="upgrade", picked=True)
    assert done.result is Result.IMPORTED


def test_each_file_is_read_once_and_one_that_cannot_be_read_keeps_no_other_waiting(world):
    world.add_newer()
    many = [
        store.add_episode(world.conn, world.old, 1, n, air_date_utc="2005-03-01")
        for n in range(5, 5 + namesakes.READS_PER_LOOK + 5)
    ]
    for n, ep in enumerate(many):
        store.add_episode(world.conn, world.new, 1, n + 5, air_date_utc="2024-02-22")
        world.file(
            world.old, [ep], f"Harbour.Lights.S01E{n + 5:02d}.1080p.WEB-GRP", name=f"{n}.mkv"
        )
    opened: list[str] = []

    def read(path):
        opened.append(path.name)
        # The first few never can be.
        return None if int(path.stem) < 5 else 23 * 60.0

    def look():
        opened.clear()
        namesakes.look_over(world.conn, read=read)
        return len(opened)

    assert look() == namesakes.READS_PER_LOOK
    # The rest first, then those that could not be read again; the others are known by now.
    assert look() == 10
    assert opened[:5] == [f"{n}.mkv" for n in range(namesakes.READS_PER_LOOK, len(many))]
    assert look() == 5
    assert world.missing() >= set(world.eps) and namesakes.marked(world.conn) == {}


def test_a_look_told_to_stop_ends_between_two_files(world):
    world.add_newer()
    for n, ep in enumerate(world.eps[:3]):
        world.file(world.old, [ep], f"Harbour.Lights.S01E0{n + 1}.1080p.WEB-GRP", name=f"{n}.mkv")
    opened: list[str] = []

    def read(path):
        opened.append(path.name)
        return 1380.0

    namesakes.look_over(world.conn, read=read, should_stop=lambda: bool(opened))
    assert len(opened) == 1


@pytest.mark.parametrize(
    ("older", "newer", "runs", "how"),
    [
        (23, 55, 23, namesakes.LENGTH),
        (45, 45, 45, namesakes.UNSURE),
        (None, 55, 23, namesakes.UNSURE),
        (23, 55, None, None),  # it could not be read: a later look does
    ],
)
def test_a_right_file_with_the_other_shows_year_is_never_replaced_by_itself(
    world, older, newer, runs, how
):
    """A disc of the older show that came out in the newer one's year."""
    world.add_newer()
    world.lengths(older, newer)
    world.file(world.new, [world.new_eps[0]], None)
    disc = "Harbour.Lights.S01E01.2024.1080p.BluRay.x264-GRP"
    file = world.file(world.old, [world.eps[0]], disc, quality="WEBDL-1080p")
    for _ in range(2):
        world.look(minutes=runs)
        assert world.state_of(file) == how
    assert world.eps[0] not in world.missing()
    assert world.search("Harbour.Lights.S01E01.1080p.BluRay.x264-GRP", reason="cutoff") == (
        [] if how else ["Harbour.Lights.S01E01.1080p.BluRay.x264-GRP"]
    )


@pytest.mark.parametrize(
    ("place", "ours", "theirs", "release"),
    [
        (1, "The Lamp Returns (1)", "The Lamp Returns", "The.Lamp.Returns"),
        (1, "Renamed", "The Boy on the Pier", "The.Boy.on.the.Pier"),  # this show's S01E01
        (1, "Shared Title", "Shared Title", "Shared.Title"),
    ],
)
def test_a_title_this_show_has_too_marks_no_file(world, place, ours, theirs, release):
    world.add_newer()
    world.lengths(24, 24)
    for episode, title in ((world.eps[place], ours), (world.new_eps[place], theirs)):
        world.conn.execute("UPDATE engine_episodes SET title = ? WHERE id = ?", (title, episode))
    world.conn.commit()
    file = world.file(world.old, [world.eps[place]], f"Harbour.Lights.S01E02.{release}.1080p-GRP")
    world.look(minutes=24)
    assert world.state_of(file) is None


def test_a_file_of_twice_the_length_is_a_persons_to_judge(world):
    world.add_newer()
    file = world.file(world.old, [world.eps[0]], RIGHT_SILENT)
    world.look(minutes=46)
    assert world.state_of(file) == namesakes.DOUBLE
    assert world.eps[0] not in world.missing()


@pytest.mark.parametrize("how", ["one folder", "a linked folder", "a linked file"])
def test_a_file_both_shows_have_is_never_deleted(world, how):
    world.add_newer()
    file = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    theirs = world.folder(world.new)
    name = "old.mkv"
    if how == "one folder":
        world.conn.execute(
            "UPDATE engine_series SET path = (SELECT path FROM engine_series WHERE id = ?)"
            " WHERE id = ?",
            (world.old, world.new),
        )
    elif how == "a linked folder":
        theirs.symlink_to(world.folder(world.old))
    else:
        theirs.mkdir()
        name = "new.mkv"
        (theirs / name).symlink_to(world.folder(world.old) / "old.mkv")
    world.conn.commit()
    store.add_episode_file(
        world.conn, [world.new_eps[0]], name, ISO, release_title=YEAR_AFTER, size_bytes=7
    )
    world.look()
    # It is no copy of the newer show's own.
    assert world.state_of(file) == namesakes.LACKS
    namesakes.settle(world.conn, file, replace=True)
    done, _ = world.download(RIGHT, "b.mkv", minutes=23)
    assert done.result is Result.IMPORTED
    assert (world.folder(world.new) / name).exists()


def test_a_file_a_person_keeps_while_the_right_one_downloads_stays(world):
    world.add_newer()
    world.lengths(24, 24)
    world.file(world.new, [world.new_eps[0]], None)
    file = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    world.look(minutes=24)
    namesakes.settle(world.conn, file, replace=True)
    assert world.eps[0] in world.missing()
    namesakes.settle(world.conn, file, replace=False)
    done, _ = world.download(RIGHT, "b.mkv", minutes=24, there=24)
    assert done.result is Result.STOPPED
    assert (world.folder(world.old) / "old.mkv").exists()
    assert store.get_episode(world.conn, world.eps[0])["file_id"] == file


@pytest.mark.parametrize("stop", ["the download", "the episode", "the season"])
def test_keeping_a_file_after_its_replacement_was_stopped_wants_the_episode_as_before(world, stop):
    world.add_newer()
    world.lengths(24, 24)
    world.file(world.new, [world.new_eps[0]], None)
    file = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    world.look(minutes=24)
    namesakes.settle(world.conn, file, replace=True)
    if stop == "the download":
        grab = state.begin_grab(
            world.conn, tracking_id="trk", kind="tv", title_id=world.old, release_title=RIGHT,
            origin="upgrade", now=ISO, episode_ids=[world.eps[0]],
        )  # fmt: skip
        wanted.stop_upgrades(world.conn, grab)
    elif stop == "the episode":
        wanted.set_episodes_wanted(world.conn, world.old, [(1, 1)], False)
    else:
        wanted.unmonitor(world.conn, "series", world.old, [1], ISO)
    assert not store.get_episode(world.conn, world.eps[0])["monitored"]

    namesakes.settle(world.conn, file, replace=False)

    assert store.get_episode(world.conn, world.eps[0])["monitored"]
    assert not store.get_episode_file(world.conn, file)["upgrades_stopped"]
    [season] = store.get_seasons(world.conn, world.old)
    assert season["monitored"]
    # Nothing else of a season that was switched off is wanted for that.
    others = {store.get_episode(world.conn, e)["monitored"] for e in world.eps[1:]}
    assert others == {0 if stop == "the season" else 1}


def test_what_a_stop_was_to_bring_back_goes_with_the_file_that_was_replaced(world):
    world.add_newer()
    file = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    world.look()
    namesakes.settle(world.conn, file, replace=True)
    wanted.unmonitor(world.conn, "series", world.old, [1], ISO)
    kept = "SELECT COUNT(*) FROM engine_meta WHERE key LIKE 'before_stop:%'"
    assert world.conn.execute(kept).fetchone()[0] == 1
    assert world.download(RIGHT, "b.mkv", minutes=23)[0].result is Result.IMPORTED
    assert store.get_episode_file(world.conn, file) is None
    assert world.conn.execute(kept).fetchone()[0] == 0


@pytest.mark.parametrize("theirs", [True, False], ids=["the other show", "this show"])
def test_a_wrong_file_plex_lists_for_another_title_is_not_deleted_for_the_right_one(world, theirs):
    world.add_newer()
    world.file(world.new, [world.new_eps[0]], None)
    file = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    world.look()
    namesakes.settle(world.conn, file, replace=True)
    old = world.folder(world.old) / "old.mkv"
    insert_media_item(world.conn, id="s1", media_type="tv_season", file_path=str(old))
    world.conn.execute(
        "UPDATE media_items SET tmdb_id = (SELECT tmdb_id FROM engine_series WHERE id = ?)",
        (world.new if theirs else world.old,),
    )
    world.conn.commit()

    done, _ = world.download(RIGHT, "b.mkv", minutes=23)

    assert done.result is Result.IMPORTED
    assert old.exists() is theirs


@pytest.mark.parametrize("gone", ["from disk", "from the show"])
def test_the_last_copy_the_other_show_has_is_kept(world, gone):
    world.add_newer()
    own = world.file(world.new, [world.new_eps[0]], None)
    file = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    world.look()
    assert world.state_of(file) == namesakes.HAS_OWN
    if gone == "from disk":
        (world.folder(world.new) / "old.mkv").unlink()
    else:
        world.conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE file_id = ?", (own,))
        world.conn.commit()
    done, _ = world.download(RIGHT, "b.mkv", minutes=23)
    assert done.result is Result.STOPPED
    assert (world.folder(world.old) / "old.mkv").exists()
    world.look()
    assert world.state_of(file) == namesakes.LACKS


def test_what_changes_between_the_import_and_the_delete_is_seen(world, monkeypatch):
    world.add_newer()
    world.file(world.new, [world.new_eps[0]], None)
    file = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    world.look()
    namesakes.settle(world.conn, file, replace=True)
    record = store.record_episode_file

    def record_then_keep(*args, **kw):
        new = record(*args, **kw)
        namesakes.settle(world.conn, file, replace=False)
        return new

    monkeypatch.setattr(store, "record_episode_file", record_then_keep)
    assert world.download(RIGHT, "b.mkv", minutes=23)[0].result is Result.IMPORTED
    assert (world.folder(world.old) / "old.mkv").exists()


@pytest.mark.parametrize("same_name", [False, True])
def test_the_subtitles_of_another_show_go_with_its_file(world, same_name):
    world.add_newer()
    world.file(world.new, [world.new_eps[0]], None)
    name = "Harbour Lights - S01E01 - The Boy on the Pier WEBDL-1080p"
    folder = world.folder(world.old) / "Season 1"
    stem = name if same_name else "old"
    folder.mkdir(parents=True)
    file = world.file(world.old, [world.eps[0]], YEAR_AFTER, name=f"Season 1/{stem}.mkv")
    (folder / f"{stem}.en.srt").write_text("what the newer show says")
    world.look()
    namesakes.settle(world.conn, file, replace=True)
    assert world.download(RIGHT, "b.mkv", minutes=23)[0].result is Result.IMPORTED
    assert [p.name for p in folder.iterdir()] == [f"{name}.mkv"]


def test_an_import_planned_before_the_shows_were_known_is_judged_again(world):
    release = "Harbour.Lights.S01E01.1080p.WEB-GRP"

    def stops(*_args, **_kw):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        world.download(release, "a.mkv", move=stops)
    world.add_newer()
    world.conn.commit()
    grab = world.conn.execute("SELECT id FROM engine_grabs").fetchone()[0]
    world.conn.execute("UPDATE engine_import_steps SET step = 'planned'")
    world.conn.commit()
    done = Importer(lambda: world.conn, clock=lambda: ISO, read=lambda _p: 3600.0).resume(grab)
    assert done.result is Result.HELD
    assert store.get_episode(world.conn, world.eps[0])["file_id"] is None
    assert (world.job / "a.mkv").exists()


def test_an_import_cut_short_as_its_file_was_recorded_goes_on(world, monkeypatch):
    world.add_newer()
    advance = state.advance_import_step

    def stops(conn, step_id, step, *args, **kw):
        if step == "recorded":
            raise KeyboardInterrupt
        return advance(conn, step_id, step, *args, **kw)

    with monkeypatch.context() as cut:
        cut.setattr(state, "advance_import_step", stops)
        with pytest.raises(KeyboardInterrupt):
            world.download(RIGHT, "a.mkv", minutes=23)
    grab = world.conn.execute("SELECT id FROM engine_grabs").fetchone()[0]
    done = Importer(lambda: world.conn, clock=lambda: ISO, read=lambda _p: 1380.0).resume(grab)
    assert done.result is Result.IMPORTED
    file = store.get_episode_file(
        world.conn, store.get_episode(world.conn, world.eps[0])["file_id"]
    )
    assert (world.folder(world.old) / file["relative_path"]).exists()


UNLISTED = "Harbour.Lights.S03E01.2160p.NF.WEB-DL.DV.H.265-GRP"


@pytest.fixture
def third_season(world):
    """The older show's S03E01, listed at 23 minutes and there as a good file; the newer show has
    no third season that anybody lists."""
    world.add_newer()
    episode = store.add_episode(world.conn, world.old, 3, 1, title="Low Tide")
    world.file(world.old, [episode], RIGHT_SILENT.replace("S01", "S03"), quality="WEBDL-1080p")
    return episode


@pytest.mark.parametrize(
    ("there", "minutes", "goes"),
    [
        (24, 60, False),  # the newer show's, though nobody lists it yet
        (24, 25, True),
        (24, 28, False),  # nothing says which is right
        (30, 24, True),  # a recording with its adverts
        (14, 23, True),  # one cut short
        (18, 23, False),  # it may be whole, the source counting adverts in
        (None, 24, True),
        (None, 60, False),  # its length could not be read, so the one listed speaks
    ],
)
def test_a_good_file_gives_way_only_to_one_that_runs_like_it(
    world, third_season, there, minutes, goes
):
    kept = world.folder(world.old) / "old.mkv"
    done, _ = world.download(
        UNLISTED, "a.mkv", episodes=[third_season], minutes=minutes, there=there, origin="upgrade"
    )
    assert done.result is (Result.IMPORTED if goes else Result.FAILED)
    assert kept.exists() is not goes


@pytest.mark.parametrize(
    ("theirs", "goes"),
    [
        (100, True),  # listed with its adverts
        (60, True),  # the other show's fits no better
        (45, False),
    ],
)
def test_a_copy_without_the_adverts_listed_replaces_a_file_that_cannot_be_read(world, theirs, goes):
    world.add_newer()
    world.lengths(60, theirs)
    world.file(world.old, [world.eps[0]], RIGHT, quality="WEBDL-1080p")
    release = RIGHT.replace("1080p", "2160p")
    done, _ = world.download(release, "a.mkv", minutes=42, there=None, origin="upgrade")
    assert done.result is (Result.IMPORTED if goes else Result.FAILED)


def test_a_copy_refused_for_its_length_is_kept_told_of_and_not_fetched_again(world, third_season):
    done, grab = world.download(
        UNLISTED, "a.mkv", episodes=[third_season], minutes=60, there=24, origin="upgrade"
    )
    assert done.folder is Folder.KEPT and (world.job / "a.mkv").exists()
    # Held where an admin sees the downloads mediaman could not place, with why.
    assert is_not_placed(grab["state"], grab["last_error"])
    assert "it runs 60 minutes, and the file there 24" in grab["last_error"]
    blocked = [
        state.is_blocklisted(world.conn, "tv", UNLISTED, guid=f"guid-{UNLISTED}", title_id=series)
        for series in (world.old, world.new)
    ]
    assert blocked == [True, False]


def test_a_copy_a_person_picked_may_run_as_it_likes(world, third_season):
    done, _ = world.download(
        UNLISTED, "a.mkv", episodes=[third_season], minutes=60, there=24, origin="upgrade",
        picked=True,
    )  # fmt: skip
    assert done.result is Result.IMPORTED


@pytest.mark.parametrize("release", [YEAR_AFTER, SILENT])
def test_no_file_goes_by_itself_for_a_show_the_library_lacks(world, release):
    newer = Show("Harbour Lights", 2024, 55, {(1, 1): Told("Finn", "2024-02-22", 60)}, tmdb_id=902)
    namesakes.learn(world.conn, world.old, [namesakes.as_kept(newer, ended=False)], ISO)
    world.conn.commit()
    file = world.file(world.old, [world.eps[0]], release)
    world.look()
    assert world.state_of(file) == namesakes.OUTSIDE
    assert world.eps[0] not in world.missing()


def test_an_admin_is_told_of_the_files_in_doubt_a_show_at_a_time(world):
    world.add_newer()
    for n in range(3):
        name = f"Harbour.Lights.S01E0{n + 1}.2024.1080p.WEB-GRP"
        world.file(world.old, [world.eps[n]], name, name=f"{n}.mkv")
    world.look()
    told = namesakes.problems(world.conn)
    assert len(told) == 1 and told[0].startswith("Files of Harbour Lights (2005) may")
    assert told[0].endswith(". Say what to do in Settings, under Quality & Files.")


def test_two_shows_of_one_title_get_a_folder_each_and_no_folder_is_renamed(world):
    def bare(tmdb_id, year):
        series = store.add_series(
            world.conn, tmdb_id=tmdb_id, title="Quiet Bay", now=ISO, year=year,
            profile_id=world.profile, root_folder_id=world.root_id,
        )  # fmt: skip
        episode = store.add_episode(world.conn, series, 1, 1, title="Dawn", air_date_utc=f"{year}")
        release = f"Quiet.Bay.{year}.S01E01.1080p.WEB-DL-GRP"
        done, _ = world.download(
            release, "a.mkv", episodes=[episode], title=series, tracking=release
        )
        assert done.result is Result.IMPORTED
        return series

    first, second = bare(911, 2005), bare(912, 2024)
    assert [world.folder(s).name for s in (first, second)] == [
        "Quiet Bay (2005) {tmdb-911}",
        "Quiet Bay (2024) {tmdb-912}",
    ]


def test_a_worse_copy_is_an_upgrade_over_a_file_of_another_show(world):
    world.add_newer()
    world.file(world.new, [world.new_eps[3]], None)
    file = world.file(world.old, [world.eps[3]], OTHER_TITLE)
    world.look()
    namesakes.settle(world.conn, file, replace=True)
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


def test_an_episode_fetched_in_doubt_is_marked_and_left_until_a_person_says(world):
    world.add_newer()
    # Both shows run alike, but for the first episode of the newer one.
    world.lengths(45, 45)
    assert world.download(RIGHT_SILENT, "a.mkv", minutes=45)[0].result is Result.IMPORTED
    file = store.get_episode(world.conn, world.eps[0])["file_id"]
    assert world.state_of(file) == namesakes.TAKEN
    [row] = namesakes.files_of_others(world.conn)
    assert row["other_show"] == "Harbour Lights (2024)"
    # No look takes the mark off, and not even a sure copy replaces it unasked.
    world.look(minutes=45)
    assert world.state_of(file) == namesakes.TAKEN
    sure = RIGHT.replace("WEB-DL", "BluRay")
    assert world.search(sure, reason="cutoff") == []

    namesakes.settle(world.conn, file, replace=True)
    assert world.search(sure) == [sure]
    done, _ = world.download(sure, "b.mkv", minutes=45, there=45, tracking="2")
    assert done.result is Result.IMPORTED
    assert store.get_episode_file(world.conn, file) is None
    assert namesakes.marked(world.conn) == {}


def _doubted(world, *numbers):
    """Those episodes of the older show, fetched with nothing to show whose they are."""
    for n in numbers:
        name = f"Harbour.Lights.S01E0{n}.1080p.WEB-DL.H.264-GRP"
        done, _ = world.download(
            name, f"{name}.mkv", minutes=45, episodes=[world.eps[n - 1]], tracking=name
        )
        assert done.result is Result.IMPORTED


def test_the_files_of_a_show_in_doubt_over_one_other_are_one_question(world):
    world.add_newer()
    world.lengths(45, 45)
    _doubted(world, 1, 2, 3)
    [line] = namesakes.lines(world.conn)
    assert (line.asks, len(line.rows), line.other) == (True, 3, "Harbour Lights (2024)")

    namesakes.settle(world.conn, line.file_id, replace=False, shown=line.shown)
    # All that are kept are files like any other.
    world.look(minutes=45)
    assert namesakes.lines(world.conn) == [] and namesakes.marked(world.conn) == {}
    better = RIGHT.replace("1080p", "2160p")
    assert world.search(better, reason="cutoff") == [better]
    # A person who kept those said nothing of a later one.
    _doubted(world, 4)
    [line] = namesakes.lines(world.conn)
    assert line.asks and len(line.rows) == 1


def _library_file(world, n, release):
    return world.file(
        world.old, [world.eps[n - 1]], release, name=f"{n}.mkv", quality="WEBDL-1080p"
    )


def test_what_is_known_of_each_file_of_a_show_makes_it_one_question_all_the_same(world):
    world.add_newer()
    world.lengths(45, 45)
    _doubted(world, 1, 2)
    plain = _library_file(world, 4, OTHER_TITLE)
    world.look(minutes=45)
    [line] = namesakes.lines(world.conn)
    assert len(line.files) == 3 and plain in line.files

    namesakes.settle(world.conn, line.file_id, replace=False, shown=line.shown)
    assert namesakes.lines(world.conn) == []
    # A later file that the other show's year speaks against is asked about all the same.
    later = _library_file(world, 3, "Harbour.Lights.S01E03.2024.1080p.WEB-GRP")
    world.look(minutes=45)
    assert [x.files for x in namesakes.lines(world.conn)] == [[later]]


def test_a_later_file_as_long_as_the_other_shows_is_asked_about_after_a_keep(world):
    world.add_newer()
    world.lengths(45, 45)
    _doubted(world, 1)
    [line] = namesakes.lines(world.conn)
    namesakes.settle(world.conn, line.file_id, replace=False, shown=line.shown)
    # The other show is listed longer now, and a file of this one runs so.
    world.lengths(23, 55)
    file = _library_file(world, 2, "Harbour.Lights.S01E02.1080p.WEB-GRP")
    world.look(minutes=55)
    assert world.state_of(file) == namesakes.LACKS


def test_a_whole_line_is_replaced_but_not_more_than_the_person_was_shown(world):
    world.add_newer()
    world.lengths(45, 45)
    _doubted(world, 1, 2)
    [line] = namesakes.lines(world.conn)
    # As many episodes as were shown, and one of them another.
    world.conn.execute(
        "UPDATE engine_episode_files SET other_show_state = NULL WHERE id = ?", (line.files[1],)
    )
    world.conn.commit()
    _doubted(world, 3)
    for replace_them in (True, False):
        with pytest.raises(namesakes.Changed):
            namesakes.settle(world.conn, line.file_id, replace=replace_them, shown=line.shown)
    [now] = namesakes.lines(world.conn)
    assert now.asks and len(now.rows) == len(line.rows) and now.files != line.files

    namesakes.settle(world.conn, now.file_id, replace=True, shown=now.shown)
    [line] = namesakes.lines(world.conn)
    assert not line.asks and line.files == now.files
    assert world.missing() >= {world.eps[0], world.eps[2]}


def _marked_file(world, n, how):
    file = _library_file(world, n, None)
    world.conn.execute(
        "UPDATE engine_episode_files SET other_show = ?, other_show_state = ? WHERE id = ?",
        ("Harbour Lights (2024)", how, file),
    )
    world.conn.commit()
    return file


def _line_of(world, file):
    return next((x for x in namesakes.lines(world.conn) if file in x.files), None)


def _answer(world, file, *, replace):
    line = _line_of(world, file)
    namesakes.settle(world.conn, line.file_id, replace=replace, shown=line.shown)


@pytest.mark.parametrize("replace", [False, True], ids=["keep", "replace"])
@pytest.mark.parametrize("replaced", [1, 2], ids=["replacing", "again"])
@pytest.mark.parametrize("known", [namesakes.HAS_OWN, *namesakes.IN_DOUBT])
def test_an_answer_goes_by_what_is_known_of_a_file_whatever_is_done_about_it(
    world, known, replaced, replace
):
    world.add_newer()
    alike = known in (namesakes.TAKEN, namesakes.DOUBLE)
    file = _marked_file(world, 1, known)
    unlike = _marked_file(world, 2, namesakes.UNSURE if alike else namesakes.TAKEN)
    for _ in range(replaced):
        for each in (file, unlike):
            if _line_of(world, each).asks or replaced > 1:
                _answer(world, each, replace=True)
    before = world.state_of(unlike)
    line = _line_of(world, file)
    # Never one line with a file of which something else is known.
    assert line.files == [file] and not line.asks
    assert (line.against is None) == alike

    _answer(world, file, replace=replace)

    assert world.state_of(unlike) == before
    if replace:
        assert world.state_of(file) in namesakes.NOT_THERE
        assert _line_of(world, file).against == line.against
    else:
        # Keeping what is being replaced takes that back: it is asked about as before.
        assert world.state_of(file) == known
        assert _line_of(world, file).asks


def test_an_answer_is_not_taken_for_a_file_of_which_more_is_known_than_was_shown(world):
    world.add_newer()
    file = _marked_file(world, 1, namesakes.UNSURE)
    [shown] = namesakes.lines(world.conn)
    world.conn.execute("UPDATE engine_episode_files SET other_show_state = 'lacks'")
    world.conn.commit()

    with pytest.raises(namesakes.Changed):
        namesakes.settle(world.conn, file, replace=False, shown=shown.shown)
    assert world.state_of(file) == namesakes.LACKS


def test_a_file_whose_episodes_title_comes_later_and_proves_it_is_asked_about_no_more(world):
    world.add_newer()
    world.lengths(45, 45)
    world.conn.execute("UPDATE engine_episodes SET title = NULL WHERE id = ?", (world.eps[0],))
    world.conn.commit()
    done, _ = world.download(RIGHT, "a.mkv", minutes=45)
    assert done.result is Result.IMPORTED
    _doubted(world, 2)
    named, silent = (store.get_episode(world.conn, e)["file_id"] for e in world.eps[:2])
    world.look(minutes=45)
    assert world.state_of(named) == namesakes.TAKEN

    world.conn.execute(
        "UPDATE engine_episodes SET title = ? WHERE id = ?", (OLD_S1[0], world.eps[0])
    )
    world.conn.commit()
    world.look(minutes=45)
    assert [world.state_of(f) for f in (named, silent)] == [None, namesakes.TAKEN]


def test_downloads_in_doubt_of_one_episode_push_out_none_of_another(world):
    world.add_newer()
    world.lengths(45, 45)
    for n in (1, 2):
        world.file(world.old, [world.eps[n - 1]], None, name=f"{n}.mkv", quality="WEBDL-1080p")
    for n in (1, 1, 1, 1, 2):
        name = f"Harbour.Lights.S01E0{n}.2160p.WEB-DL.H.265-GRP{len(world.job_names)}"
        world.job_names.append(name)
        done, _ = world.download(
            name, f"{name}.mkv", minutes=45, there=45, episodes=[world.eps[n - 1]],
            origin="upgrade", tracking=name,
        )  # fmt: skip
        assert done.folder is Folder.KEPT
    waiting = [g["release_title"] for g in state.kept_in_doubt(world.conn, "tv", world.old)]
    assert waiting == world.job_names[:0:-1]


@pytest.mark.parametrize(
    "release", [RIGHT, RIGHT_SILENT, None, "Harbour.Lights.S01E01.2005.1080p.WEB-DL-GRP", "x9f3"]
)
def test_a_file_nothing_speaks_against_is_left_alone(world, release):
    world.add_newer()
    file = world.file(world.old, [world.eps[0]], release)
    assert world.look(minutes=23) == 0
    assert world.state_of(file) is None and world.eps[0] not in world.missing()


def test_a_file_whose_disk_is_away_waits_for_a_later_look(world):
    world.add_newer()
    world.file(world.old, [world.eps[0]], YEAR_AFTER)
    path = Path(store.get_title_path(world.conn, "series", world.old)) / "old.mkv"
    path.rename(path.with_suffix(".away"))
    assert world.look() == 0
    path.with_suffix(".away").rename(path)
    assert world.look() == 1


def test_while_the_disk_of_the_other_show_is_away_its_files_are_neither_read_nor_judged(world):
    world.add_newer()
    away = world.root.with_name("away")
    away.mkdir()
    (away / "Quiet Orchard").mkdir()
    other = store.add_root_folder(world.conn, "tv", str(away), ISO)
    store.set_title_path(world.conn, "series", world.new, other, "Harbour Lights (2024)")
    world.conn.commit()
    world.file(world.new, [world.new_eps[0]], None)
    wrong = world.file(world.old, [world.eps[0]], YEAR_AFTER)
    world.look()
    assert world.state_of(wrong) == namesakes.HAS_OWN

    away.rename(away.with_name("elsewhere"))
    world.look()
    assert world.state_of(wrong) == namesakes.HAS_OWN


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


# --- A name two titles of the library share -------------------------------------


def _with_a_shared_alias(world):
    """This show is known by "The Pier" too, which another only adds its country to."""
    store.add_alias(world.conn, "series", world.old, "The Pier", "tmdb")
    world.new, world.new_eps = world.show("The Pier (US)", 903, 2020, 23, NEW_S1, "2020-02-21")
    world.conn.execute("UPDATE engine_series SET monitored = 0 WHERE id = ?", (world.new,))
    namesakes.link(world.conn)
    world.conn.commit()


@pytest.mark.parametrize(("title", "ours"), [("The.Boy.on.the.Pier.", True), ("", False)])
def test_under_a_shared_name_only_what_the_episode_proves_is_taken_and_is_then_filed(
    world, title, ours
):
    _with_a_shared_alias(world)
    name = f"The.Pier.S01E01.{title}1080p.WEB-DL.H.264-GRP"
    assert world.search(name) == ([name] if ours else [])
    if ours:
        done, _ = world.download(name, "a.mkv", minutes=23)
        file = store.get_episode(world.conn, world.eps[0])["file_id"]
        assert done.result is Result.IMPORTED and world.state_of(file) is None


US = "Harbour.Lights.US.S01E01.1080p.WEB-DL.H.264-GRP"


def test_a_name_with_the_others_country_is_the_others_though_this_show_has_it_as_an_alias(world):
    store.add_alias(world.conn, "series", world.old, "Harbour Lights US", "tmdb")
    world.new, world.new_eps = world.show(
        "Harbour Lights (US)", 903, 2024, 23, NEW_S1, "2024-02-21"
    )
    namesakes.link(world.conn)
    world.conn.commit()
    assert world.search(US) == []

    # The id tag says that it is this one's, but not so surely that a good file goes for it.
    world.tags = {"tvdbid": 7901}
    world.file(world.old, [world.eps[0]], None, quality="WEBDL-720p")
    assert world.search(US, reason="cutoff") == []
    done, _ = world.download(US, "a.mkv", minutes=23, episodes=[world.eps[1]])
    file = store.get_episode(world.conn, world.eps[1])["file_id"]
    assert done.result is Result.IMPORTED and world.state_of(file) == namesakes.TAKEN

    # Of the other show itself, whose very name it is, nothing is in doubt.
    world.conn.execute("DELETE FROM engine_title_aliases")
    world.conn.commit()
    namesakes.link(world.conn)
    world.conn.commit()
    unit = Unit("tv", world.new, 1)
    item = _Indexer(US)._items()[0]
    ctx = load_context(world.conn, unit, NOW)
    assert build_candidate(item, ctx).whose.among == ()


def test_a_show_named_with_its_bare_year_is_of_the_same_name(world):
    world.new, world.new_eps = world.show(
        "Harbour Lights 2024", 902, 2024, 23, NEW_S1, "2024-02-22"
    )
    world.conn.commit()
    namesakes.link(world.conn)
    world.file(world.old, [world.eps[0]], None, quality="WEBDL-720p")
    # Nothing tells it from the other's, and it would take the place of a good file.
    assert world.search(RIGHT_SILENT, reason="cutoff") == []
    assert world.search(RIGHT, reason="cutoff") == [RIGHT]


# --- An anime's later season -----------------------------------------------------


def _anime(world, title="Kaze Harbour", tmdb_id=905, year=2015, long=()):
    """A show of two seasons of twenty-four, whose episodes at *long* run twice as long."""
    series, _ = world.show(title, tmdb_id, year, 24, (), "")
    episodes = [
        store.add_episode(
            world.conn, series, 1 + n // 24, 1 + n % 24, absolute_number=n + 1,
            air_date_utc="2016-01-01",
            runtime_minutes=48 if (1 + n // 24, 1 + n % 24) in long else 24,
        )
        for n in range(48)
    ]  # fmt: skip
    world.conn.execute("UPDATE engine_series SET series_type = 'anime' WHERE id = ?", (series,))
    world.conn.commit()
    return series, episodes


SECOND = "[GRP] Kaze Harbour II - 05 [1080p][WEB-DL]"


@pytest.mark.parametrize("a_title", [False, True])
def test_a_sequels_numeral_after_the_shows_name_is_its_season_unless_it_is_a_title(world, a_title):
    series, episodes = _anime(world)
    if a_title:
        world.show("Kaze Harbour II", 906, 2019, 24, ("One",), "2019-01-01")
    world.unit, world.tags = Unit("tv", series, 2), {"tvdbid": 7905}
    world.conn.commit()
    assert world.search(SECOND) == ([] if a_title else [SECOND])
    if a_title:
        return
    done, _ = world.download(SECOND, f"{SECOND}.mkv", minutes=24, episodes=[episodes[28]])
    file = store.get_episode(world.conn, episodes[28])["file_id"]
    # Taken by the one and doubted by the other, it would be asked about for nothing.
    assert done.result is Result.IMPORTED and world.state_of(file) is None
    better = SECOND.replace("1080p", "2160p")
    assert world.search(better, reason="cutoff") == [better]


@pytest.mark.parametrize(
    ("title", "release", "at", "long"),
    [
        # Its number may count within the part, so it says no episode of either show.
        ("Kaze Harbour", "[GRP] Kaze Harbour S2 Part 2 - 05 [1080p]", (2, 17), (2, 17)),
        # The words are the show's name, and the other's second season has nothing to do with it.
        ("Kaze 2nd Season", "[GRP] Kaze 2nd Season - 05 [1080p]", (1, 5), (2, 5)),
    ],
)
def test_a_season_a_name_leaves_open_marks_no_file(world, title, release, at, long):
    series, episodes = _anime(world, title)
    _anime(world, f"{title} (2024)", 907, 2024, long=(long,))
    namesakes.link(world.conn)
    world.conn.commit()
    file = world.file(series, [episodes[(at[0] - 1) * 24 + at[1] - 1]], release)
    world.look(minutes=48)
    assert world.state_of(file) is None
