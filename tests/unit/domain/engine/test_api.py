"""The engine contract, as callers rely on it. Every test runs against each engine the
``world`` fixture builds, through the ``Engine`` methods and a ``Driver`` that plays the
metadata source, the indexers and the download client.

The live world is the engine the app runs, over a real database and library folders, with
the metadata source, the indexers and the download client played in memory and every part
run on the test's thread at the test's clock."""

from __future__ import annotations

import itertools
import os
import re
import sqlite3
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Protocol

import pytest

from mediaman.domain.downloads import titles
from mediaman.domain.engine import config_store, current, failures, read_cache, state
from mediaman.domain.engine.api import (
    CLIENT_PAUSED,
    EVENTS_KEPT,
    INDEXER_DOWN,
    AddOutcome,
    AlreadyImporting,
    Engine,
    EngineUnavailable,
    EpisodeRef,
    EventKind,
    Evicted,
    GrabRefused,
    Overrides,
    QueueStatus,
    RejectionKind,
    Release,
    ReleaseGone,
    TitleKey,
    TitleStatus,
    UnknownDownload,
    UnknownTitle,
)
from mediaman.domain.engine.clients.base import ClientCategory, DownloadJob, JobStatus
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetSettings
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.importing import cleanup
from mediaman.domain.engine.importing.run import ROOT_MARKER, Importer
from mediaman.domain.engine.importing.watcher import Watcher
from mediaman.domain.engine.indexers.newznab import NewznabIndexerError, NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.config import DbStatusStore
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.live.ticker import queue_due
from mediaman.domain.engine.metadata.refresh import RefreshSources, refresh_title
from mediaman.domain.engine.metadata.tmdb import TmdbNotFoundError
from mediaman.domain.engine.metadata.types import EpisodeInfo, MovieInfo, SeasonInfo, SeriesInfo
from mediaman.domain.engine.search.runner import SearchRunner
from mediaman.domain.engine.state import FAILURE_CAP
from mediaman.platform.db import init_db
from mediaman.platform.db.connection import open_thread_connection

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
TODAY = NOW.date()
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)


class Driver(Protocol):
    def know_movie(
        self, tmdb_id: int, name: str, *, year: int, release_date: date | None = None
    ) -> None: ...
    def know_show(
        self,
        tmdb_id: int,
        name: str,
        *,
        tvdb_id: int,
        seasons: Mapping[int, Sequence[date | None]],
        year: int | None = None,
        titles: Mapping[EpisodeRef, str] | None = None,
        anime: bool = False,
    ) -> None: ...
    def add_episodes(self, tmdb_id: int, season: int, dates: Sequence[date | None]) -> None: ...
    def offer(self, release: Release) -> None: ...
    def run_searches(self) -> None: ...
    def progress(self, ref: str, remaining_bytes: int, *, bytes_per_second: int = 0) -> None: ...
    def pause(self, ref: str) -> None: ...
    def pause_client(self) -> None: ...
    def downloaded(self, ref: str) -> None: ...
    def hold(self, ref: str, reason: str) -> None: ...
    def finish(self, ref: str) -> None: ...
    def fail(self, ref: str, reason: str) -> None: ...
    def fail_unplaced(self, ref: str) -> None: ...
    def set_trouble(self, problem: str | None) -> None: ...
    def advance(self, delta: timedelta) -> None: ...
    def disk(self) -> frozenset[str]: ...


def _fake(request) -> tuple[Engine, Driver]:
    fake = FakeEngine(now=NOW)
    return fake, fake


class _Catalog:
    """The metadata source: what TMDB knows."""

    def __init__(self) -> None:
        self.movies: dict[int, MovieInfo] = {}
        self.shows: dict[int, SeriesInfo] = {}

    def movie(self, tmdb_id: int) -> MovieInfo:
        if tmdb_id not in self.movies:
            raise TmdbNotFoundError(f"no movie {tmdb_id}")
        return self.movies[tmdb_id]

    def named(self, _name: str) -> tuple:
        return ()

    def named_films(self, _name: str, _year: int) -> tuple:
        return ()

    def episode_groups(self, _tmdb_id: int) -> tuple[()]:
        return ()

    def series(self, tmdb_id: int) -> SeriesInfo:
        if tmdb_id not in self.shows:
            raise TmdbNotFoundError(f"no series {tmdb_id}")
        return self.shows[tmdb_id]


class _Indexer:
    """Offers every release it was given, in the order given, to every query."""

    def __init__(self, clock) -> None:
        self.offers: list[Release] = []
        self.trouble: str | None = None
        self.clock = clock

    def search(self, kind, **_query) -> list[NewznabItem]:
        if self.trouble is not None:
            raise NewznabIndexerError(self.trouble)
        return [self.item(r) for r in self.offers]

    def item(self, release: Release) -> NewznabItem:
        return NewznabItem(
            title=release.name,
            guid=release.guid,
            link=f"https://indexer.example.invalid/get/{release.guid}",
            size=release.size_bytes,
            pubdate=self.clock() - timedelta(days=release.age_days),
            indexer_id=release.indexer_id,
            categories=(),
            grabs=None,
            tvdbid=None,
            imdbid=None,
            tmdbid=None,
            tvmazeid=None,
        )

    def fetch_nzb(self, url: str) -> bytes:
        if self.trouble is not None:
            raise NewznabIndexerError(self.trouble)
        return b"<nzb/>"


class _Client:
    """The download client: jobs in its queue, then in its history."""

    def __init__(self, downloads: Path, offers: Mapping[str, Release]) -> None:
        self.downloads = downloads
        self.offers = offers
        self.jobs: dict[str, DownloadJob] = {}
        self.ids = itertools.count(1)
        self.paused = False

    def add_nzb(self, content, name, category, priority, tracking_id) -> str:
        size = self.offers[name].size_bytes
        job = DownloadJob(str(next(self.ids)), tracking_id, name, JobStatus.QUEUED, category,
                          size, size, in_history=False)  # fmt: skip
        self.jobs[tracking_id] = job
        return job.client_id

    def change(self, ref: str, **fields) -> DownloadJob:
        self.jobs[ref] = replace(self.jobs[ref], **fields)
        return self.jobs[ref]

    def queue(self) -> list[DownloadJob]:
        return [
            replace(j, client_paused=self.paused) for j in self.jobs.values() if not j.in_history
        ]

    def history(self) -> list[DownloadJob]:
        return [j for j in self.jobs.values() if j.in_history]

    def remove(self, job: DownloadJob) -> None:
        self.jobs.pop(job.tracking_id or "", None)

    def resume(self, job: DownloadJob) -> None:
        self.change(job.tracking_id or "", status=JobStatus.QUEUED)

    def news_server_fails(self, since) -> bool:
        return False

    def categories(self) -> list[ClientCategory]:
        return [ClientCategory(c, str(self.downloads / c)) for c in ("mm-movies", "mm-tv")]

    def inter_dir(self) -> str:
        return ""

    def keep_history_days(self) -> int:
        return 7

    def version(self) -> str:
        return "24.1"

    def downloads_paused(self) -> bool:
        return self.paused


class _QueuedPresses(SearchRunner):
    """A press only queues its search, so searches run when the driver says, as in the fake."""

    def press(self, unit, *, requested_by=None) -> int:
        return search_state.enqueue(self._connect(), unit, "press", self._clock().isoformat())


class LiveWorld:
    """The live engine and the driver of the world around it."""

    def __init__(self, folder: Path, *, presses_at_once: bool = False) -> None:
        """With *presses_at_once* a press runs its search at once on the search pool, as in
        the app, each pool thread on a connection of its own."""
        self.now = NOW
        path = str(folder / "engine.db")
        self.conn = init_db(path)
        own = threading.local()

        def connect() -> sqlite3.Connection:
            if not presses_at_once or threading.current_thread() is threading.main_thread():
                return self.conn
            if not hasattr(own, "conn"):
                # Closed with its thread: a connection is only closed on the thread that made it.
                own.conn = open_thread_connection(path)
            return own.conn

        self.library = folder / "library"
        downloads = folder / "downloads" / cleanup.INCOMING
        self.catalog = _Catalog()
        self.indexer = _Indexer(lambda: self.now)
        self.offers: dict[str, Release] = {}
        self.client = _Client(downloads, self.offers)
        self.imports: dict[str, tuple[DownloadJob, str, Future]] = {}
        self._library_setup()
        status = IndexerStatusService(DbStatusStore(connect), clock=lambda: self.now)
        slots = {1: IndexerSlot(id=1, name="Indexer A", client=self.indexer)}
        grabber = Grabber(
            self.client, slots, status, connect=connect, clock=lambda: self.now,
            pacer=HostPacer(clock=lambda: 0.0, sleep=lambda _s: None),
        )  # fmt: skip
        runner = SearchRunner if presses_at_once else _QueuedPresses
        self.runner = runner(list(slots.values()), status, grabber, connect=connect,
                             clock=lambda: self.now)  # fmt: skip
        self.runner.start()
        self.importer = Importer(connect, clock=lambda: self.now.isoformat(),
                                 read=lambda _path: 3000.0, next_release=self.runner.retry_next)  # fmt: skip
        mapper = PathMapper([])
        self.watcher = Watcher(connect, lambda: self.client, mapper, self._hand_over,
                               next_release=self.runner.retry_next,
                               clock=lambda: self.now.timestamp())  # fmt: skip
        self.sources = RefreshSources(tmdb=self.catalog)  # type: ignore[arg-type]
        parts = RuntimeParts(
            mode="on", connect=connect, runner=self.runner, grabber=grabber,
            watcher=self.watcher, workers=None, client_for=lambda: self.client, mapper=mapper,
            slots=slots,
        )  # fmt: skip
        self.parts = parts
        self.engine = LiveEngine(
            parts, clock=lambda: self.now, sources=self.sources, secret_key="a" * 64
        )

    def _library_setup(self) -> None:
        stamp = NOW.isoformat()
        # The ids below are the ones the two a new database starts with would hold.
        self.conn.execute("DELETE FROM engine_quality_profiles")
        for profile_id, name, kind in (
            (1, "Films", "movie"),
            (2, "Shows", "tv"),
            (7, "Other", "movie"),
        ):
            self.conn.execute(
                "INSERT INTO engine_quality_profiles (id, name, kind, min_quality,"
                " cutoff_quality, max_quality) VALUES (?, ?, ?, 'HDTV-720p', 'WEBDL-1080p',"
                " 'Bluray-1080p')",
                (profile_id, name, kind),
            )
        self.conn.execute(
            "INSERT INTO engine_indexers (id, name, base_url, api_key, added_at)"
            " VALUES (1, 'Indexer A', 'https://indexer.example.invalid', 'x', ?)",
            (stamp,),
        )
        # Only says that a client is set up: of no kind that anything connects to.
        self.conn.execute(
            "INSERT INTO engine_download_clients (kind, name, url)"
            " VALUES ('stand-in', 'client', 'http://client.example.invalid')"
        )
        self.conn.commit()
        config_store.update_indexer(self.conn, "a" * 64, 1, api_key="k")
        for kind, profile_id in (("movie", 1), ("tv", 2)):
            root = self.library / kind
            root.mkdir(parents=True)
            (root / ROOT_MARKER).touch()
            root_id = store.add_root_folder(self.conn, kind, str(root), stamp)
            config_store.set_library_settings(
                self.conn, str(profile_id), kind=kind, profile_id=profile_id,
                root_folder_id=root_id,
            )  # fmt: skip

    def close(self) -> None:
        self.runner.stop()
        self.conn.close()

    def _hand_over(self, job: DownloadJob, local_path: str) -> Future:
        """Takes the import as the import workers do: the grab is being imported from now."""
        future: Future = Future()
        self.imports[job.tracking_id or ""] = (job, local_path, future)
        state.set_grab_state(self.conn, self._grab_id(job.tracking_id or ""), "importing",
                             self.now.isoformat())  # fmt: skip
        return future

    def _grab_id(self, ref: str) -> int:
        row = self.conn.execute(
            "SELECT id FROM engine_grabs WHERE tracking_id = ? ORDER BY id DESC", (ref,)
        ).fetchone()
        return int(row[0])

    def _round(self) -> None:
        self.watcher.poll()

    # --- The driver ---------------------------------------------------------

    def know_movie(self, tmdb_id, name, *, year, release_date=None) -> None:
        self.catalog.movies[tmdb_id] = MovieInfo(
            tmdb_id, name, year=year,
            digital_date=None if release_date is None else release_date.isoformat(),
        )  # fmt: skip

    def know_show(
        self, tmdb_id, name, *, tvdb_id, seasons, year=None, titles=None, anime=False
    ) -> None:
        titles = titles or {}
        self.catalog.shows[tmdb_id] = SeriesInfo(
            tmdb_id, name, tvdb_id=tvdb_id, year=year, anime=anime,
            seasons=tuple(
                SeasonInfo(number, tuple(
                    EpisodeInfo(number, n, title=titles.get(EpisodeRef(number, n)),
                                air_date_utc=None if day is None else day.isoformat(),
                                tmdb_episode_id=tmdb_id * 1000 + number * 100 + n)
                    for n, day in enumerate(days, start=1)
                ))
                for number, days in seasons.items()
            ),
        )  # fmt: skip

    def add_episodes(self, tmdb_id, season, dates) -> None:
        info = self.catalog.shows[tmdb_id]
        seasons = {s.season_number: s for s in info.seasons}
        kept = seasons[season].episodes if season in seasons else ()
        added = tuple(
            EpisodeInfo(season, n, air_date_utc=None if day is None else day.isoformat(),
                        tmdb_episode_id=tmdb_id * 1000 + season * 100 + n)
            for n, day in enumerate(dates, start=len(kept) + 1)
        )  # fmt: skip
        seasons[season] = SeasonInfo(season, kept + added)
        self.catalog.shows[tmdb_id] = replace(info, seasons=tuple(seasons.values()))
        row = self.conn.execute("SELECT id FROM engine_series WHERE tmdb_id = ?", (tmdb_id,))
        for (series_id,) in row.fetchall():
            refresh_title(self.conn, "tv", series_id, self.now, self.sources)

    def offer(self, release: Release) -> None:
        self.indexer.offers.append(release)
        self.offers[release.name] = release

    def run_searches(self) -> None:
        queue_due(self.conn, self.now)
        while self.runner.run_next() is not None:
            pass
        self._round()

    def progress(self, ref, remaining_bytes, *, bytes_per_second=0) -> None:
        """Two reads of the client ten seconds apart, the job *bytes_per_second* further on."""
        before = remaining_bytes + bytes_per_second * 10
        self.client.change(ref, status=JobStatus.DOWNLOADING, remaining_bytes=before)
        self._round()
        self.now += timedelta(seconds=10)
        self.client.change(ref, remaining_bytes=remaining_bytes)
        self._round()

    def pause(self, ref) -> None:
        self.client.change(ref, status=JobStatus.PAUSED)
        self._round()

    def pause_client(self) -> None:
        self.client.paused = True
        self._round()

    def downloaded(self, ref) -> None:
        job = self.client.jobs[ref]
        folder = self.client.downloads / job.category / job.name
        folder.mkdir(parents=True)
        release = self.offers[job.name]
        names = [
            re.sub(r"S\d\d(E\d\d)?", f"S{e.season:02d}E{e.number:02d}", job.name)
            for e in release.episodes
        ]
        for name in names or [job.name]:
            (folder / f"{name}.mkv").write_bytes(b"video" * 10)
        self.client.change(ref, status=JobStatus.COMPLETED, remaining_bytes=0, in_history=True,
                           output_path=str(folder))  # fmt: skip
        self._round()

    def hold(self, ref, reason) -> None:
        failures.hold(self.conn, self._grab_id(ref), reason, now=self.now.isoformat())

    def finish(self, ref) -> None:
        if ref not in self.imports:
            self.downloaded(ref)
        job, local_path, future = self.imports.pop(ref)
        future.set_result(self.importer.import_job(job, local_path))
        self._round()

    def fail(self, ref, reason) -> None:
        self.client.change(ref, status=JobStatus.FAILED, in_history=True, message=reason)
        self._round()

    def fail_unplaced(self, ref) -> None:
        """A disc's image, which nothing can place, is all it holds."""
        job = self.client.jobs[ref]
        folder = self.client.downloads / job.category / job.name
        folder.mkdir(parents=True)
        (folder / "disc.iso").write_bytes(b"video" * 10)
        self.client.change(ref, status=JobStatus.COMPLETED, remaining_bytes=0, in_history=True,
                           output_path=str(folder))  # fmt: skip
        self._round()
        self.finish(ref)

    def set_trouble(self, problem) -> None:
        self.indexer.trouble = problem

    def advance(self, delta) -> None:
        self.now += delta

    def disk(self) -> frozenset[str]:
        return frozenset(
            os.path.join(top, name)
            for top, _dirs, names in os.walk(self.library)
            for name in names
            if not name.startswith(".mediaman-")
        )


def _live(request) -> tuple[Engine, Driver]:
    monkeypatch = request.getfixturevalue("monkeypatch")
    folder = request.getfixturevalue("tmp_path")
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(folder))
    # The health check asks the client that is set up for its settings, and remembers them.
    monkeypatch.setattr(NzbgetClient, "settings", lambda self: NzbgetSettings(30, (), False))
    request.addfinalizer(read_cache.forget_all)
    live = LiveWorld(folder)
    request.addfinalizer(live.close)
    return live.engine, live


@pytest.fixture(params=[_fake, _live], ids=["fake", "live"])
def world(request):
    engine, driver = request.param(request)
    driver.know_movie(FILM.tmdb_id, "The Glass Orchard", year=2024)
    past = TODAY - timedelta(days=30)
    driver.know_show(
        SHOW.tmdb_id,
        "Harbour Lights",
        tvdb_id=9601,
        seasons={0: [past], 1: [past, past], 2: [past, TODAY + timedelta(days=7)]},
        titles={EpisodeRef(1, 1): "The Lamp Room", EpisodeRef(1, 2): "Low Tide"},
    )
    return engine, driver


def test_a_show_is_an_anime_by_what_the_source_knows_of_it(world):
    engine, driver = world
    driver.know_show(602, "Lantern Tide", tvdb_id=9602, seasons={1: [TODAY]}, anime=True)
    assert engine.add_title(TitleKey("tv", 602)).title.anime
    assert not engine.add_title(SHOW).title.anime


def _film(guid: str = "f1", **changes) -> Release:
    release = Release(
        key=FILM,
        guid=guid,
        indexer_id=1,
        indexer="Indexer A",
        name=f"The.Glass.Orchard.2024.1080p.WEB-DL-{guid}",
        quality="WEBDL-1080p",
        size_bytes=4_000,
        age_days=2,
    )
    return replace(release, **changes)


def _episodes(season: int, *numbers: int) -> tuple[EpisodeRef, ...]:
    return tuple(EpisodeRef(season, n) for n in numbers)


def _held(numbers: Sequence[int]) -> str:
    """The episode part of a release's name: one episode's number, none for a whole season."""
    return f"E{numbers[0]:02d}" if len(numbers) == 1 else ""


def _pack(season: int, numbers: Sequence[int], guid: str) -> Release:
    return Release(
        key=SHOW,
        guid=guid,
        indexer_id=1,
        indexer="Indexer A",
        name=f"Harbour.Lights.S{season:02d}{_held(numbers)}.1080p.WEB-DL-{guid}",
        quality="WEBDL-1080p",
        size_bytes=1_000 * len(numbers),
        age_days=2,
        episodes=_episodes(season, *numbers),
        season_pack=len(numbers) > 1,
    )


def _grabbed(engine: Engine, driver: Driver, release: Release) -> str:
    driver.offer(release)
    return engine.grab(release)


def _film_in_library(engine: Engine, driver: Driver) -> None:
    engine.add_title(FILM)
    driver.finish(_grabbed(engine, driver, _film()))


def _status(engine: Engine, key: TitleKey) -> TitleStatus:
    return engine.states([key])[key].status


def _seasons(engine: Engine) -> dict[int, tuple[bool, bool]]:
    """Each season of the show: (wanted, evicted)."""
    return {s.number: (s.wanted, s.evicted) for s in engine.states([SHOW])[SHOW].seasons}


def _searching(engine: Engine) -> list:
    return [item for item in engine.queue() if item.status is QueueStatus.SEARCHING]


def test_an_added_title_is_wanted_and_searched_for_and_an_untracked_one_has_no_state(world):
    engine, _ = world

    added = engine.add_title(FILM)

    assert added.outcome is AddOutcome.ADDED
    assert added.title.key == FILM and added.title.name == "The Glass Orchard"
    assert engine.states([SHOW]) == {}
    assert engine.states([FILM, SHOW])[FILM].status is TitleStatus.QUEUED
    [item] = engine.queue()
    assert (item.key, item.status, item.searching_since) == (FILM, QueueStatus.SEARCHING, NOW)


def test_adding_a_title_the_metadata_source_does_not_know_is_refused(world):
    engine, _ = world

    with pytest.raises(UnknownTitle):
        engine.add_title(TitleKey("movie", 999))
    with pytest.raises(ValueError):
        engine.add_title(FILM, frozenset({1}))


def test_adding_a_tracked_title_again_wants_the_new_seasons_and_keeps_the_title(world):
    engine, _ = world
    first = engine.add_title(SHOW, frozenset({1}))

    again = engine.add_title(SHOW, frozenset({2}))

    assert again.title == first.title and again.outcome is AddOutcome.WANTED_AGAIN
    seasons = {s.number: s.wanted for s in engine.states([SHOW])[SHOW].seasons}
    assert seasons == {0: False, 1: True, 2: True}
    assert engine.add_title(SHOW, frozenset({1})).outcome is AddOutcome.ALREADY_TRACKED


def test_a_search_grabs_the_best_takeable_release_and_says_so(world):
    engine, driver = world
    driver.offer(_film("best"))
    driver.offer(_film("second"))
    engine.add_title(FILM)

    driver.run_searches()

    [item] = engine.queue()
    assert (item.status, item.release_name) == (QueueStatus.QUEUED, _film("best").name)
    [event] = engine.events()
    assert (event.kind, event.key, event.ref) == (EventKind.GRABBED, FILM, item.ref)
    driver.progress(item.ref, remaining_bytes=1_000)
    state = engine.states([FILM])[FILM]
    assert (state.status, state.progress) == (TitleStatus.DOWNLOADING, 75)
    assert engine.queue()[0].progress == 75


def test_a_finished_download_is_imported_into_the_title_folder(world):
    engine, driver = world
    title = engine.add_title(FILM).title

    driver.finish(_grabbed(engine, driver, _film()))

    [file] = engine.files_of(FILM)
    assert file.path.startswith(title.folder + "/") and file.path in driver.disk()
    assert engine.imported_at() == {file.path: NOW}
    assert _status(engine, FILM) is TitleStatus.IN_LIBRARY
    assert engine.queue() == ()
    assert [e.kind for e in engine.events()] == [EventKind.GRABBED, EventKind.IMPORTED]


def test_a_show_with_one_wanted_season_in_and_one_missing_is_partial_with_its_season_facts(
    world,
):
    engine, driver = world
    engine.add_title(SHOW)

    driver.finish(_grabbed(engine, driver, _pack(1, [1, 2], "s1")))

    state = engine.states([SHOW])[SHOW]
    assert state.status is TitleStatus.PARTIAL
    two = next(s for s in state.seasons if s.number == 2)
    assert (two.episodes, two.aired, two.with_file, two.missing) == (2, 1, 0, 1)
    assert two.next_airing == TODAY + timedelta(days=7)
    assert len(engine.files_of(SHOW, 1)) == 2 and engine.files_of(SHOW, 2) == ()


def test_an_episode_dated_today_counts_as_aired_only_once_that_day_is_over(world):
    engine, driver = world
    engine.add_title(SHOW)
    driver.add_episodes(SHOW.tmdb_id, 3, [TODAY])

    def three():
        return next(s for s in engine.states([SHOW])[SHOW].seasons if s.number == 3)

    assert (three().aired, three().missing, three().next_airing) == (0, 0, TODAY)
    assert engine.search_now(SHOW, frozenset({3})) is False

    driver.advance(timedelta(days=1))

    assert (three().aired, three().missing, three().next_airing) == (1, 1, None)
    assert engine.search_now(SHOW, frozenset({3})) is True


def test_specials_are_not_wanted_until_asked_for(world):
    engine, _ = world

    engine.add_title(SHOW)

    episodes = [e for item in engine.queue() for e in item.episodes]
    assert EpisodeRef(0, 1) not in episodes
    assert EpisodeRef(1, 1) in episodes


def test_a_title_no_longer_wanted_stops_downloading_and_is_not_searched(world):
    engine, driver = world
    engine.add_title(FILM)
    _grabbed(engine, driver, _film())

    engine.set_wanted(FILM, False)

    assert engine.queue() == ()
    assert _status(engine, FILM) is TitleStatus.NOT_WANTED
    assert engine.search_now(FILM) is False


def test_eviction_returns_the_files_and_nothing_but_a_person_wants_them_again(world):
    engine, driver = world
    _film_in_library(engine, driver)
    files = engine.files_of(FILM)

    assert engine.forget_files(FILM) == files

    assert engine.files_of(FILM) == ()
    assert engine.states([FILM])[FILM].evicted
    assert engine.add_title(FILM).outcome is AddOutcome.EVICTED
    assert engine.search_now(FILM) is False
    driver.offer(_film("other"))
    driver.run_searches()
    with pytest.raises(Evicted):
        engine.grab(_film("other"))
    assert engine.queue() == ()
    assert _status(engine, FILM) is TitleStatus.NOT_WANTED


def test_a_person_redownloading_an_evicted_season_wants_and_searches_it_again(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    driver.finish(_grabbed(engine, driver, _pack(1, [1, 2], "s1")))
    engine.forget_files(SHOW, 1)

    engine.set_wanted(SHOW, True, frozenset({1}))
    driver.run_searches()

    one = next(s for s in engine.states([SHOW])[SHOW].seasons if s.number == 1)
    assert one.wanted and not one.evicted
    [item] = engine.queue()
    assert (item.status, item.episodes) == (QueueStatus.QUEUED, _episodes(1, 1, 2))


def test_an_eviction_cancels_the_downloads_of_what_it_evicts(world):
    engine, driver = world
    engine.add_title(SHOW)
    _grabbed(engine, driver, _pack(1, [1, 2], "s1"))
    keep = _grabbed(engine, driver, _pack(2, [1], "s2"))

    engine.forget_files(SHOW, 1)

    assert [item.ref for item in engine.queue() if item.status is not QueueStatus.SEARCHING] == [
        keep
    ]


def test_an_eviction_during_an_import_stops_it_before_the_file_lands(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    ref = _grabbed(engine, driver, _pack(1, [1, 2], "s1"))
    driver.downloaded(ref)

    engine.forget_files(SHOW, 1)
    driver.finish(ref)

    assert engine.files_of(SHOW) == ()
    assert driver.disk() == frozenset()
    assert EventKind.IMPORTED not in [e.kind for e in engine.events()]
    last = engine.events()[-1]
    assert (last.kind, last.ref) == (EventKind.CANCELLED, ref)


def test_a_replacement_keeps_the_old_file_until_the_new_one_is_in_place(world):
    engine, driver = world
    _film_in_library(engine, driver)
    [old] = engine.files_of(FILM)

    driver.offer(_film("broken"))
    broken = engine.grab(_film("broken"), replace_existing=True)
    driver.fail(broken, "unpack failed")
    assert engine.files_of(FILM) == (old,) and old.path in driver.disk()
    assert [e.kind for e in engine.events() if e.ref == broken][-1] is EventKind.FAILED

    driver.offer(_film("good"))
    ref = engine.grab(_film("good"), replace_existing=True)
    driver.downloaded(ref)
    assert engine.queue()[0].replaces_existing
    assert engine.files_of(FILM) == (old,) and old.path in driver.disk()
    driver.advance(timedelta(hours=1))
    driver.finish(ref)

    [new] = engine.files_of(FILM)
    assert new.imported_at > old.imported_at
    assert driver.disk() == {new.path}
    last = engine.events()[-1]
    assert (last.kind, last.ref, last.replaced) == (EventKind.IMPORTED, ref, True)


def test_a_grab_without_replace_fills_only_what_has_no_file(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    driver.finish(_grabbed(engine, driver, _pack(1, [1], "e1")))
    [kept] = engine.files_of(SHOW, 1)

    driver.finish(_grabbed(engine, driver, _pack(1, [1, 2], "s1")))

    files = engine.files_of(SHOW, 1)
    assert kept in files and len(files) == 2
    assert engine.events()[-1].episodes == _episodes(1, 2)


def test_a_person_may_grab_a_release_for_a_season_not_wanted(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))

    ref = _grabbed(engine, driver, _pack(2, [1], "s2"))

    assert [i.episodes for i in engine.queue() if i.ref == ref] == [_episodes(2, 1)]


def test_a_grab_is_refused_when_unknown_already_running_or_nothing_needs_it(world):
    engine, driver = world
    _film_in_library(engine, driver)

    with pytest.raises(ReleaseGone):
        engine.grab(_film("never-offered"))
    driver.offer(_film("again"))
    with pytest.raises(GrabRefused):
        engine.grab(_film("again"))
    engine.grab(_film("again"), replace_existing=True)
    with pytest.raises(GrabRefused):
        engine.grab(_film("again"), replace_existing=True)


def test_a_failed_release_is_blocklisted_and_the_next_one_fetched_at_once(world):
    engine, driver = world
    driver.offer(_film("bad"))
    driver.offer(_film("next"))
    engine.add_title(FILM)
    driver.run_searches()

    driver.fail(engine.queue()[0].ref, "par repair failed")

    failed, grabbed = engine.events()[-2:]
    assert (failed.kind, failed.retrying, failed.reason) == (
        EventKind.FAILED,
        True,
        "par repair failed",
    )
    assert (grabbed.kind, grabbed.release_name) == (EventKind.GRABBED, _film("next").name)
    rejected = {r.guid: [x.kind for x in r.rejections] for r in engine.search_releases(FILM)}
    assert rejected == {"bad": [RejectionKind.BLOCKLISTED], "next": []}


def test_the_engine_gives_up_after_the_failure_cap(world):
    engine, driver = world
    for n in range(FAILURE_CAP):
        driver.offer(_film(f"take{n}"))
    engine.add_title(FILM)
    driver.run_searches()

    for _ in range(FAILURE_CAP):
        driver.fail(engine.queue()[0].ref, "bad")

    kinds = [e.kind for e in engine.events()]
    assert kinds.count(EventKind.GAVE_UP) == 1 and kinds[-1] is EventKind.GAVE_UP
    assert engine.queue()[0].status is QueueStatus.SEARCHING


def test_title_overrides_reject_refused_terms_and_dolby_vision_everywhere(world):
    engine, driver = world
    driver.offer(_film("dv", dolby_vision=True, name="The.Glass.Orchard.2024.1080p.WEB-DL.DV-dv"))
    driver.offer(_film("cam", name="The.Glass.Orchard.2024.HD.CAM-x"))
    driver.offer(_film("plain"))
    engine.add_title(FILM)

    overrides = Overrides(
        quality_profile_id=7, refused_terms=("hd cam",), dolby_vision_allowed=False
    )
    engine.set_overrides(FILM, overrides)
    driver.run_searches()

    assert engine.title_for("movie", tmdb_id=FILM.tmdb_id).overrides == overrides
    rejected = {r.guid: bool(r.rejections) for r in engine.search_releases(FILM)}
    assert rejected == {"dv": True, "cam": True, "plain": False}
    assert engine.queue()[0].release_name == _film("plain").name
    with pytest.raises(GrabRefused):
        engine.grab(_film("dv"), replace_existing=True)


def test_events_after_a_seq_are_the_newer_ones_in_order(world):
    engine, driver = world
    _film_in_library(engine, driver)
    first, second = engine.events()

    assert second.seq > first.seq
    assert engine.events(after=first.seq) == (second,)
    assert engine.events(after=second.seq) == ()


def test_events_can_be_asked_for_by_kind_and_from_a_time(world):
    engine, driver = world
    _film_in_library(engine, driver)
    grabbed, imported = engine.events()
    driver.advance(timedelta(days=1))
    driver.offer(_film("newer"))
    engine.grab(_film("newer"), replace_existing=True)
    newer = engine.events()[-1]

    assert engine.events(kinds={EventKind.IMPORTED}) == (imported,)
    assert engine.events(since=NOW + timedelta(days=1)) == (newer,)
    assert engine.events(kinds={EventKind.GRABBED}, since=NOW) == (grabbed, newer)
    assert engine.events(newer.seq, kinds={EventKind.GRABBED}) == ()


def test_the_calendar_lists_wanted_episodes_in_range_and_not_evicted_ones(world):
    engine, _ = world
    engine.add_title(SHOW)
    week = (TODAY, TODAY + timedelta(days=7))

    [entry] = engine.calendar(*week)
    assert (entry.key, entry.date, entry.episode) == (SHOW, week[1], EpisodeRef(2, 2))

    engine.forget_files(SHOW, 2)
    assert engine.calendar(*week) == ()


def test_a_films_title_carries_its_release_day_and_a_shows_none(world):
    engine, driver = world
    released = TitleKey("movie", 502)
    driver.know_movie(released.tmdb_id, "The Copper Sea", year=2026, release_date=TODAY)
    engine.add_title(released)
    engine.add_title(SHOW)

    film = engine.title_for("movie", tmdb_id=released.tmdb_id)
    show = engine.title_for("tv", tmdb_id=SHOW.tmdb_id)
    assert film is not None and film.release_date == TODAY
    assert show is not None and show.release_date is None


def test_the_calendar_lists_wanted_titles_whether_or_not_they_have_their_files(world):
    engine, driver = world
    released = TitleKey("movie", 502)
    driver.know_movie(released.tmdb_id, "The Copper Sea", year=2026, release_date=TODAY)
    engine.add_title(released)
    driver.finish(
        _grabbed(
            engine,
            driver,
            replace(_film("c1"), key=released, name="The.Copper.Sea.2026.1080p.WEB-DL-c1"),
        )
    )
    engine.add_title(SHOW)
    driver.finish(_grabbed(engine, driver, _pack(1, [1, 2], "s1")))
    aired = TODAY - timedelta(days=30)

    listed = {(e.key, e.episode) for e in engine.calendar(aired, TODAY)}

    assert engine.files_of(released) and engine.files_of(SHOW, 1)
    assert {(released, None), (SHOW, EpisodeRef(1, 1)), (SHOW, EpisodeRef(1, 2))} <= listed


def test_a_download_counts_against_its_root_until_imported(world):
    engine, driver = world
    title = engine.add_title(FILM).title
    ref = _grabbed(engine, driver, _film())

    [(root, landings)] = engine.landing_by_disk().items()
    assert title.folder.startswith(root + "/")
    assert [(x.ref, x.folder, x.bytes) for x in landings] == [(ref, title.folder, 4_000)]

    driver.finish(ref)
    assert engine.landing_by_disk() == {}


def test_a_library_item_is_matched_by_its_folder_first_then_by_id(world):
    engine, _ = world
    show = engine.add_title(SHOW).title
    film = engine.add_title(FILM).title

    assert engine.title_for("tv", path=show.folder + "/Season 01/x.mkv") == show
    assert engine.title_for("movie", tmdb_id=999, path=film.folder) == film
    assert engine.title_for("tv", tvdb_id=9601) == show
    assert engine.title_for("tv", tvdb_id=1) is None
    assert engine.title_for("movie", path="/elsewhere/x.mkv") is None


def test_with_no_indexer_answering_the_engine_cannot_tell_and_says_so(world):
    engine, driver = world
    engine.add_title(FILM)
    driver.offer(_film())
    assert engine.can_redownload(FILM) is True

    driver.set_trouble("No indexer answered")

    with pytest.raises(EngineUnavailable):
        engine.can_redownload(FILM)
    with pytest.raises(EngineUnavailable):
        engine.search_releases(FILM)
    with pytest.raises(EngineUnavailable):
        engine.grab(_film())
    before, after = INDEXER_DOWN.format(name="Indexer A", why="\0").split("\0")
    # The live engine also names what setup still lacks.
    [problem] = [p for p in engine.health().problems if p.startswith(before)]
    assert problem.startswith(before) and problem.endswith(after)
    assert "No indexer answered" in problem


def test_a_retry_in_the_live_engine_waits_for_nothing_from_the_download_client(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    live = LiveWorld(tmp_path)
    try:
        live.know_movie(FILM.tmdb_id, "The Glass Orchard", year=2024)
        live.engine.add_title(FILM)
        ref = _grabbed(live.engine, live, _film("first"))
        live.offer(_film("second"))

        live.engine.retry(ref)

        assert ref in live.client.jobs
        live.run_searches()
        assert ref not in live.client.jobs
        [item] = live.engine.queue()
        assert item.release_name == _film("second").name
    finally:
        live.close()


def test_a_press_in_the_live_engine_searches_at_once_on_the_search_pool(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    live = LiveWorld(tmp_path, presses_at_once=True)
    try:
        live.know_movie(FILM.tmdb_id, "The Glass Orchard", year=2024)
        live.know_show(SHOW.tmdb_id, "Harbour Lights", tvdb_id=9601,
                       seasons={1: [TODAY - timedelta(days=30)]})  # fmt: skip
        live.offer(_film())

        live.engine.add_title(FILM)
        live.engine.add_title(SHOW)
        _until(lambda: _downloading(live) == {FILM} and not _pressed_waiting(live))
        live.offer(_pack(1, [1], "p1"))
        assert live.engine.search_now(SHOW) is True
        _until(lambda: _downloading(live) == {FILM, SHOW})
    finally:
        live.close()


def test_a_shadow_engine_reads_what_the_engine_holds_and_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    live = LiveWorld(tmp_path)
    aired = TODAY - timedelta(days=30)
    try:
        live.know_movie(FILM.tmdb_id, "The Glass Orchard", year=2024, release_date=aired)
        live.know_show(SHOW.tmdb_id, "Harbour Lights", tvdb_id=9601,
                       seasons={1: [aired, aired], 2: [aired]})  # fmt: skip
        on = live.engine
        on.add_title(FILM)
        live.finish(_grabbed(on, live, _film()))
        on.add_title(SHOW)
        _grabbed(on, live, _pack(1, [1, 2], "s1"))
        live.offer(_pack(2, [1], "s2"))
        grabs = live.conn.execute("SELECT COUNT(*) FROM engine_grabs").fetchone()[0]
        jobs = dict(live.client.jobs)
        monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
        shadow = LiveEngine(
            replace(live.parts, mode="shadow", grabber=None, watcher=None),
            clock=lambda: live.now,
            sources=live.sources,
            secret_key="a" * 64,
        )

        assert shadow.states([FILM, SHOW]).keys() == {FILM, SHOW}
        assert shadow.title_for("tv", tvdb_id=9601) == on.title_for("tv", tvdb_id=9601)
        assert {i.ref for i in shadow.queue()} == {i.ref for i in on.queue()}
        assert shadow.events() == on.events()
        assert shadow.calendar(aired, TODAY) == on.calendar(aired, TODAY) != ()
        assert shadow.landing_by_disk() == on.landing_by_disk()
        assert shadow.files_of(FILM) == on.files_of(FILM) != ()
        assert shadow.imported_at() == on.imported_at()
        # Downloading is set up, so that the health says nothing is lacking.
        config_store.add_client(
            live.conn, "a" * 64, kind="nzbget", name="N", url="http://nzbget.test", password="p"
        )
        config_store.add_indexer(
            live.conn, "a" * 64, name="A", base_url="http://indexer.test", api_key="k", now="now"
        )
        live.conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES ('tmdb_read_token', 't', 0, 'now')"
        )
        live.conn.commit()
        categories = tuple(
            ClientCategory(name, str(live.library / "tv")) for name in ("mm-movies", "mm-tv")
        )
        monkeypatch.setattr(NzbgetClient, "pauses", lambda self: (False, False))
        monkeypatch.setattr(
            NzbgetClient, "settings", lambda self: NzbgetSettings(30, categories, False)
        )
        assert shadow.health().problems == ()
        assert [r.guid for r in shadow.search_releases(SHOW, 2)] == ["s2"]
        assert shadow.can_redownload(SHOW, 2) is True

        assert live.client.jobs == jobs
        assert live.conn.execute("SELECT COUNT(*) FROM engine_grabs").fetchone()[0] == grabs
    finally:
        live.close()


def _downloading(live: LiveWorld) -> set[TitleKey]:
    return {i.key for i in live.engine.queue() if i.status is not QueueStatus.SEARCHING}


def _pressed_waiting(live: LiveWorld) -> bool:
    row = live.conn.execute("SELECT 1 FROM engine_search_jobs WHERE finished_at IS NULL")
    return row.fetchone() is not None


def _until(done) -> None:
    """Waits up to five seconds for *done*, which the search pool's threads make true."""
    deadline = time.monotonic() + 5
    while not done():
        assert time.monotonic() < deadline, "the pressed search did not run"
        time.sleep(0.01)


def test_can_redownload_needs_a_takeable_release_and_ignores_eviction(world):
    engine, driver = world
    engine.add_title(SHOW)
    driver.offer(_pack(1, [1, 2], "s1"))
    engine.forget_files(SHOW, 1)

    assert engine.can_redownload(SHOW, 1) is True
    assert engine.can_redownload(SHOW, 2) is False
    engine.set_overrides(SHOW, Overrides(refused_terms=("web dl",)))
    assert engine.can_redownload(SHOW, 1) is False


def test_a_held_download_needs_attention_with_the_reason(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())

    driver.hold(ref, "The library disk is full")

    [item] = engine.queue()
    assert (item.status, item.attention) == (
        QueueStatus.NEEDS_ATTENTION,
        "The library disk is full",
    )
    assert _status(engine, FILM) is TitleStatus.NEEDS_ATTENTION


def _kept_beside_the_next(engine: Engine, driver: Driver) -> tuple[str, str]:
    """The film's first download, kept for a video nobody could place, and the next one."""
    engine.add_title(FILM)
    driver.offer(_film())
    driver.offer(_film("next"))
    driver.run_searches()
    [first] = engine.queue()
    kept = first.ref
    driver.fail_unplaced(kept)
    [following] = engine.queue()
    return kept, following.ref


def test_a_kept_download_is_listed_apart_and_says_nothing_of_how_its_title_stands(world):
    engine, driver = world
    kept, following = _kept_beside_the_next(engine, driver)

    [item] = engine.kept_downloads()
    assert (item.ref, item.key) == (kept, FILM) and "couldn’t place the video" in item.attention
    assert _status(engine, FILM) is TitleStatus.DOWNLOADING
    assert [x.ref for of in engine.landing_by_disk().values() for x in of] == [following]

    driver.finish(following)

    assert engine.queue() == () and engine.landing_by_disk() == {}
    assert _status(engine, FILM) is TitleStatus.IN_LIBRARY
    assert [i.ref for i in engine.kept_downloads()] == [kept]


def test_removing_a_kept_download_drops_it_with_its_folder_and_nothing_else(world):
    engine, driver = world
    kept, following = _kept_beside_the_next(engine, driver)
    driver.finish(following)
    before = (engine.events(), engine.blocklist(FILM), engine.files_of(FILM))
    # It is no download any more: neither a search nor a stop may come of it.
    for call in (engine.retry, engine.cancel):
        with pytest.raises(UnknownDownload):
            call(kept)

    engine.remove_kept(kept)

    assert engine.kept_downloads() == () and engine.queue() == ()
    assert (engine.events(), engine.blocklist(FILM), engine.files_of(FILM)) == before
    if isinstance(driver, LiveWorld):
        driver.advance(timedelta(minutes=1))
        driver.watcher.poll()
        assert not list(driver.client.downloads.rglob("*.iso"))
        assert not driver.conn.execute(
            "SELECT 1 FROM engine_search_jobs WHERE finished_at IS NULL"
        ).fetchone()
    with pytest.raises(UnknownDownload):
        engine.remove_kept(kept)


@pytest.mark.parametrize("world", [_live], indirect=True, ids=["live"])
def test_a_download_left_over_by_a_second_copy_is_removed_from_downloads_alone(world, monkeypatch):
    engine, driver = world
    engine.add_title(SHOW)
    driver.offer(_pack(1, [1], "a"))
    driver.offer(_pack(1, [1], "b"))
    driver.run_searches()
    [first] = [q.ref for q in engine.queue() if q.status is not QueueStatus.SEARCHING]
    driver.fail_unplaced(first)
    assert len(failures.held_problems(driver.conn)) == 1
    [second] = [q.ref for q in engine.queue() if q.status is not QueueStatus.SEARCHING]

    driver.finish(second)

    # Nothing waits for a fix, and an admin still finds what is left, calmly, to remove it.
    assert failures.held_problems(driver.conn) == ()
    monkeypatch.setattr(current, "_published", [engine])
    body = titles.answer(driver.conn, "a" * 64, "admin", admin=True)
    [left] = [item for item in body["items"] if item["state"] == "kept"]
    assert (left["group"], left["can"], "stuck" in left) == ("back", ["remove"], False)

    library = driver.disk()
    beside = driver.client.downloads / "somebody-elses"
    beside.mkdir()
    (beside / "video.mkv").write_bytes(b"video")
    engine.remove_kept(first)
    driver.advance(timedelta(minutes=1))
    driver.watcher.poll()
    assert not list(driver.client.downloads.rglob("*.iso"))
    assert driver.disk() == library != frozenset()
    assert (beside / "video.mkv").exists()


_ONE = frozenset({EpisodeRef(1, 1)})


def _switch_off(engine: Engine, _driver: Driver) -> None:
    engine.set_episodes_wanted(SHOW, _ONE, False)


def _leave_a_copy_asked_for(engine: Engine, driver: Driver, *, first=None, **grab) -> None:
    """A person asks for another copy of an episode that is here and unwanted, as adopting a
    library that follows nothing leaves it, and that copy holds nothing that can be placed."""
    engine.add_title(SHOW)
    driver.finish(_grabbed(engine, driver, _pack(1, [1], "a")))
    rows = driver.conn.execute("SELECT id FROM engine_episodes WHERE file_id IS NOT NULL")
    store.set_episodes_monitored(driver.conn, [row[0] for row in rows], False)
    if first:
        first(engine, driver)
    better = _pack(1, [1], "b")
    driver.offer(better)
    driver.fail_unplaced(engine.grab(better, replace_existing=True, **grab))


@pytest.mark.parametrize("world", [_live], indirect=True, ids=["live"])
@pytest.mark.parametrize(
    "asked",
    [{"pressed": True}, {"picked": True, "first": _switch_off}],
    ids=["another-copy", "picked-after-a-switch-off"],
)
def test_a_copy_a_person_asked_for_waits_for_a_fix_though_the_episode_is_unwanted(world, asked):
    engine, driver = world

    _leave_a_copy_asked_for(engine, driver, **asked)

    assert len(failures.held_problems(driver.conn)) == 1


def _get_the_next(engine: Engine, driver: Driver) -> str:
    release = _pack(1, [1], "c")
    driver.offer(release)
    return engine.grab(release, replace_existing=True, pressed=True)


@pytest.mark.parametrize("world", [_live], indirect=True, ids=["live"])
@pytest.mark.parametrize(
    "then",
    [
        _switch_off,
        lambda engine, driver: engine.retry(_get_the_next(engine, driver), fetch_next=False),
        lambda engine, driver: driver.finish(_get_the_next(engine, driver)),
        lambda engine, _driver: engine.forget_files(SHOW),
    ],
    ids=["switched-off", "next-copy-stopped", "next-copy-imported", "removed"],
)
def test_a_copy_a_person_asked_for_stops_waiting_once_the_ask_is_over(world, then):
    engine, driver = world
    _leave_a_copy_asked_for(engine, driver, pressed=True)

    then(engine, driver)

    assert failures.held_problems(driver.conn) == ()


def test_evicting_a_title_drops_its_kept_download_too(world):
    engine, driver = world
    _, following = _kept_beside_the_next(engine, driver)
    driver.finish(following)
    events = engine.events()

    engine.forget_files(FILM)

    assert engine.kept_downloads() == () and engine.events() == events


def test_a_download_a_person_must_see_to_is_not_a_kept_one(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())
    driver.hold(ref, "The library disk is full")

    assert engine.kept_downloads() == ()
    with pytest.raises(UnknownDownload):
        engine.remove_kept(ref)


def test_a_search_that_finds_nothing_is_counted_on_the_searching_item(world):
    engine, driver = world
    engine.add_title(FILM)

    driver.run_searches()

    [item] = engine.queue()
    assert (item.searches, item.last_searched_at) == (1, NOW)
    assert engine.search_now(FILM) is True


def test_a_rejection_only_about_the_file_there_is_taken_by_a_replacement_alone(world):
    engine, driver = world
    _film_in_library(engine, driver)
    driver.offer(_film("other"))

    [_, other] = engine.search_releases(FILM)

    assert [r.kind for r in other.rejections] == [RejectionKind.EXISTING_FILE]
    assert not other.takeable() and other.takeable(replace_existing=True)
    assert engine.can_redownload(FILM) is True
    with pytest.raises(GrabRefused):
        engine.grab(other)
    engine.grab(other, replace_existing=True)


def test_a_replacement_still_refuses_a_release_rejected_for_more_than_the_file_there(world):
    engine, driver = world
    _film_in_library(engine, driver)
    driver.offer(_film("broken"))
    driver.fail(engine.grab(_film("broken"), replace_existing=True), "unpack failed")

    broken = next(r for r in engine.search_releases(FILM) if r.guid == "broken")

    assert {r.kind for r in broken.rejections} == {
        RejectionKind.BLOCKLISTED,
        RejectionKind.EXISTING_FILE,
    }
    with pytest.raises(GrabRefused):
        engine.grab(broken, replace_existing=True)


def test_a_cancelled_download_ends_and_what_it_was_for_is_searched_for_again(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())

    engine.cancel(ref)

    [item] = engine.queue()
    assert item.status is QueueStatus.SEARCHING
    assert engine.events()[-1].kind is EventKind.CANCELLED and engine.events()[-1].ref == ref
    with pytest.raises(UnknownDownload):
        engine.cancel(ref)
    with pytest.raises(UnknownDownload):
        engine.cancel(item.ref)


def test_a_download_being_imported_shows_all_of_it_fetched(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())

    driver.downloaded(ref)

    [item] = engine.queue()
    assert (item.status, item.progress) == (QueueStatus.IMPORTING, 100)
    assert engine.states([FILM])[FILM].progress == 100


def test_a_download_being_imported_cannot_be_cancelled_or_retried(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())
    driver.downloaded(ref)

    with pytest.raises(AlreadyImporting):
        engine.cancel(ref)
    with pytest.raises(AlreadyImporting):
        engine.retry(ref)


def test_a_retried_replacement_blocklists_its_release_and_fetches_the_next_in_its_place(world):
    engine, driver = world
    _film_in_library(engine, driver)
    driver.offer(_film("first"))
    driver.offer(_film("second"))
    ref = engine.grab(_film("first"), replace_existing=True)

    new = engine.retry(ref)
    # The live engine answers at once and fetches the next one in a search it queues.
    driver.run_searches()

    [item] = engine.queue()
    assert (item.release_name, item.replaces_existing) == (_film("second").name, True)
    assert item.ref != ref and new in (None, item.ref)
    first = next(r for r in engine.search_releases(FILM) if r.guid == "first")
    assert RejectionKind.BLOCKLISTED in {r.kind for r in first.rejections}
    assert [e.kind for e in engine.events() if e.ref == ref][-1] is EventKind.CANCELLED


def test_a_retry_with_nothing_else_offered_leaves_it_searching_and_is_not_a_failure(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())

    assert engine.retry(ref) is None

    [item] = engine.queue()
    assert item.status is QueueStatus.SEARCHING
    assert EventKind.FAILED not in [e.kind for e in engine.events()]


def test_a_paused_download_is_listed_paused_until_resumed(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())
    driver.pause(ref)
    assert engine.queue()[0].status is QueueStatus.PAUSED

    assert engine.resume(ref) is True

    assert engine.queue()[0].status is not QueueStatus.PAUSED
    assert engine.resume(ref) is False
    with pytest.raises(UnknownDownload):
        engine.resume("dl-none")


def test_a_paused_download_client_is_named_by_health_and_resume_does_not_claim_success(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())
    driver.progress(ref, 3_000, bytes_per_second=100)

    driver.pause_client()

    assert engine.queue()[0].status is QueueStatus.DOWNLOADING
    assert CLIENT_PAUSED in engine.health().problems
    with pytest.raises(EngineUnavailable):
        engine.resume(ref)


def test_a_paused_download_client_is_named_by_health_with_nothing_downloading(world):
    engine, driver = world
    assert CLIENT_PAUSED not in engine.health().problems
    driver.advance(timedelta(minutes=1))

    driver.pause_client()

    assert CLIENT_PAUSED in engine.health().problems


def test_a_queued_download_carries_what_the_downloads_page_shows(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    ref = _grabbed(engine, driver, _pack(1, [1, 2], "s1"))
    driver.advance(timedelta(minutes=5))

    driver.progress(ref, remaining_bytes=1_500, bytes_per_second=100)

    [item] = engine.queue()
    assert (item.episode_titles, item.added_at) == (("The Lamp Room", "Low Tide"), NOW)
    assert (item.bytes_per_second, item.seconds_left) == (100, 15)


def test_each_season_is_searched_for_since_it_was_asked_for(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    driver.run_searches()
    driver.advance(timedelta(days=3))

    engine.add_title(SHOW, frozenset({2}))

    by_season = {i.episodes[0].season: i for i in _searching(engine)}
    assert (by_season[1].searching_since, by_season[1].searches) == (NOW, 1)
    assert (by_season[2].searching_since, by_season[2].searches) == (NOW + timedelta(days=3), 0)


def test_a_season_no_longer_wanted_and_asked_for_again_is_searched_for_from_then(world):
    engine, driver = world
    engine.add_title(FILM)
    engine.set_wanted(FILM, False)
    driver.advance(timedelta(days=3))

    engine.add_title(FILM)

    [item] = _searching(engine)
    assert item.searching_since == NOW + timedelta(days=3)


def test_a_show_added_whole_wants_the_seasons_added_later(world):
    engine, driver = world
    engine.add_title(SHOW)

    driver.add_episodes(SHOW.tmdb_id, 3, [TODAY])

    assert _seasons(engine)[3] == (True, False)


def test_a_wholly_evicted_show_wants_nothing_added_later_until_a_person_wants_it_all(world):
    engine, driver = world
    engine.add_title(SHOW)
    engine.forget_files(SHOW)
    engine.set_wanted(SHOW, True, frozenset({1}))

    driver.add_episodes(SHOW.tmdb_id, 3, [TODAY])
    driver.add_episodes(SHOW.tmdb_id, 2, [TODAY])

    assert _seasons(engine)[3] == (False, True)
    assert engine.add_title(SHOW).outcome is AddOutcome.EVICTED
    assert _seasons(engine)[3] == (False, True)
    assert {e.season for i in _searching(engine) for e in i.episodes} == {1}
    driver.offer(_pack(3, [1], "s3"))
    with pytest.raises(Evicted):
        engine.grab(_pack(3, [1], "s3"))

    engine.set_wanted(SHOW, True)
    assert _seasons(engine)[3] == (True, False)


def test_specials_added_after_a_whole_show_eviction_stay_evicted(world):
    engine, driver = world
    plain = TitleKey("tv", 602)
    driver.know_show(plain.tmdb_id, "Quiet Meridian", tvdb_id=9602, seasons={1: [TODAY]})
    engine.add_title(plain)
    engine.forget_files(plain)

    driver.add_episodes(plain.tmdb_id, 0, [TODAY])

    assert engine.add_title(plain, frozenset({0})).outcome is AddOutcome.EVICTED
    special = replace(_pack(0, [1], "sp"), key=plain, name="Quiet.Meridian.S00E01.1080p.WEB-DL")
    driver.offer(special)
    with pytest.raises(Evicted):
        engine.grab(special)


def test_an_add_says_whether_it_is_what_has_later_seasons_wanted(world):
    engine, _ = world
    assert engine.add_title(SHOW, frozenset({1})).began_following is False
    assert engine.add_title(SHOW, frozenset({1}), follow=True).began_following is True
    assert engine.add_title(SHOW, frozenset({1}), follow=True).began_following is False
    engine.unfollow(SHOW)
    assert engine.add_title(SHOW).began_following is True
    assert engine.add_title(FILM).began_following is False


def test_adding_an_evicted_season_with_a_new_one_wants_the_new_one_and_says_evicted(world):
    engine, _ = world
    engine.add_title(SHOW, frozenset({1}))
    engine.forget_files(SHOW, 1)

    added = engine.add_title(SHOW, frozenset({1, 2}))

    assert added.outcome is AddOutcome.EVICTED
    assert (_seasons(engine)[1], _seasons(engine)[2]) == ((False, True), (True, False))


def test_events_older_than_the_kept_window_are_dropped_and_seq_keeps_rising(world):
    engine, driver = world
    _film_in_library(engine, driver)
    last_seq = engine.events()[-1].seq
    driver.advance(EVENTS_KEPT + timedelta(days=1))
    assert engine.events() == ()

    driver.offer(_film("newer"))
    engine.grab(_film("newer"), replace_existing=True)

    [event] = engine.events()
    assert event.kind is EventKind.GRABBED and event.seq > last_seq


def _kinds_of(engine: Engine, ref: str) -> list[EventKind]:
    return [e.kind for e in engine.events() if e.ref == ref]


def test_a_title_no_longer_wanted_ends_its_active_download_with_one_cancelled_event(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())

    engine.set_wanted(FILM, False)

    assert _kinds_of(engine, ref) == [EventKind.GRABBED, EventKind.CANCELLED]


def test_an_eviction_ends_its_active_download_with_one_cancelled_event(world):
    engine, driver = world
    _film_in_library(engine, driver)
    ref = engine.grab(_offered(driver, _film("up")), replace_existing=True)

    engine.forget_files(FILM)

    assert _kinds_of(engine, ref) == [EventKind.GRABBED, EventKind.CANCELLED]


def _offered(driver: Driver, release: Release) -> Release:
    driver.offer(release)
    return release


def test_failed_replacements_do_not_count_toward_the_failure_cap(world):
    engine, driver = world
    _film_in_library(engine, driver)

    for n in range(FAILURE_CAP):
        ref = engine.grab(_offered(driver, _film(f"swap{n}")), replace_existing=True)
        driver.fail(ref, "unpack failed")

    assert EventKind.GAVE_UP not in [e.kind for e in engine.events()]


def test_a_failure_past_the_cap_grabs_nothing_in_its_place(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    other = _grabbed(engine, driver, _pack(1, [2], "e2"))
    for n in range(FAILURE_CAP):
        driver.fail(_grabbed(engine, driver, _pack(1, [1], f"eone{n}")), "bad")
    driver.offer(_pack(1, [2], "spare"))

    driver.fail(other, "bad")

    assert all(item.status is QueueStatus.SEARCHING for item in engine.queue())


def test_a_failure_for_another_season_grabs_nothing_for_one_that_gave_up(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1, 2}))
    other = _grabbed(engine, driver, _pack(2, [1], "s2"))
    for n in range(FAILURE_CAP):
        driver.fail(_grabbed(engine, driver, _pack(1, [1, 2], f"sone{n}")), "bad")
    driver.offer(_pack(1, [1, 2], "spare"))

    driver.fail(other, "bad")

    assert all(item.status is QueueStatus.SEARCHING for item in engine.queue())


def _wanted_episodes(engine: Engine, season: int | None = None) -> list[EpisodeRef]:
    return [e.episode for e in engine.episodes(SHOW, season) if e.wanted]


def test_episodes_list_each_one_with_its_title_air_date_file_and_quality(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    driver.finish(_grabbed(engine, driver, _pack(1, [1], "e1")))

    first, second = engine.episodes(SHOW, 1)

    assert (first.episode, first.title, first.air_date) == (
        EpisodeRef(1, 1),
        "The Lamp Room",
        TODAY - timedelta(days=30),
    )
    assert (first.wanted, first.evicted, first.has_file, first.quality) == (
        True, False, True, "WEBDL-1080p",
    )  # fmt: skip
    assert (second.episode, second.has_file, second.quality) == (EpisodeRef(1, 2), False, "")
    assert [e.episode.season for e in engine.episodes(SHOW)] == [0, 1, 1, 2, 2]
    assert _wanted_episodes(engine, 2) == []


def test_episodes_refuse_a_movie_and_a_season_the_show_lacks(world):
    engine, _ = world
    engine.add_title(FILM)
    engine.add_title(SHOW)

    with pytest.raises(ValueError):
        engine.episodes(FILM)
    with pytest.raises(ValueError):
        engine.episodes(SHOW, 9)
    with pytest.raises(ValueError):
        engine.set_episodes_wanted(FILM, frozenset({EpisodeRef(1, 1)}), True)
    with pytest.raises(ValueError):
        engine.set_episodes_wanted(SHOW, frozenset({EpisodeRef(1, 9)}), True)


def test_wanting_one_episode_of_a_season_not_wanted_searches_for_it_alone(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({2}))

    engine.set_episodes_wanted(SHOW, frozenset({EpisodeRef(1, 2)}), True)

    assert _wanted_episodes(engine, 1) == [EpisodeRef(1, 2)]
    searched = [e for item in _searching(engine) for e in item.episodes]
    assert EpisodeRef(1, 2) in searched and EpisodeRef(1, 1) not in searched
    driver.offer(_pack(1, [2], "e2"))
    driver.run_searches()
    assert [i.episodes for i in engine.queue() if i.status is QueueStatus.QUEUED] == [
        _episodes(1, 2)
    ]


def test_an_episode_no_longer_wanted_is_not_searched_and_its_season_stays_wanted(world):
    engine, _ = world
    engine.add_title(SHOW, frozenset({1}))

    engine.set_episodes_wanted(SHOW, frozenset({EpisodeRef(1, 1)}), False)

    assert _wanted_episodes(engine, 1) == [EpisodeRef(1, 2)]
    assert [item.episodes for item in _searching(engine)] == [_episodes(1, 2)]
    season = next(s for s in engine.states([SHOW])[SHOW].seasons if s.number == 1)
    assert (season.wanted, season.missing) == (True, 1)


def test_unwanting_an_episode_cancels_only_downloads_left_with_nothing_wanted(world):
    engine, driver = world
    engine.add_title(SHOW)
    pack = _grabbed(engine, driver, _pack(1, [1, 2], "s1"))
    single = _grabbed(engine, driver, _pack(2, [1], "s2e1"))

    engine.set_episodes_wanted(SHOW, frozenset({EpisodeRef(1, 1), EpisodeRef(2, 1)}), False)

    assert [i.ref for i in engine.queue() if i.status is not QueueStatus.SEARCHING] == [pack]
    assert [e.kind for e in engine.events() if e.ref == single][-1] is EventKind.CANCELLED


def test_wanting_an_episode_of_an_evicted_season_raises_and_changes_nothing(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    driver.finish(_grabbed(engine, driver, _pack(1, [1, 2], "s1")))
    engine.forget_files(SHOW, 1)
    before = engine.episodes(SHOW)

    with pytest.raises(Evicted):
        engine.set_episodes_wanted(SHOW, frozenset({EpisodeRef(1, 1)}), True)

    assert engine.episodes(SHOW) == before
    assert _seasons(engine)[1] == (False, True)


def test_wanting_a_whole_season_again_wants_an_episode_set_unwanted_before(world):
    engine, _ = world
    engine.add_title(SHOW, frozenset({1}))
    engine.set_episodes_wanted(SHOW, frozenset({EpisodeRef(1, 1)}), False)

    engine.set_wanted(SHOW, True, frozenset({1}))

    assert _wanted_episodes(engine, 1) == [EpisodeRef(1, 1), EpisodeRef(1, 2)]


def test_a_failed_release_is_listed_and_unblocking_it_lets_it_be_taken_again(world):
    engine, driver = world
    driver.offer(_film("bad"))
    engine.add_title(FILM)
    driver.run_searches()
    driver.fail(engine.queue()[0].ref, "par repair failed")

    [blocked] = engine.blocklist(FILM)

    assert (blocked.key, blocked.release_name, blocked.indexer, blocked.reason) == (
        FILM, _film("bad").name, "Indexer A", "par repair failed",
    )  # fmt: skip
    assert engine.unblock(FILM, frozenset({blocked.id + 1000})) == 0
    assert engine.unblock(FILM, frozenset({blocked.id})) == 1
    assert engine.blocklist(FILM) == ()
    assert [r.rejections for r in engine.search_releases(FILM)] == [()]


def test_unblocking_a_title_leaves_the_blocklist_of_another_alone(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    driver.offer(_film("bad"))
    engine.add_title(FILM)
    driver.offer(_pack(1, [1, 2], "badpack"))
    driver.run_searches()
    for item in [i for i in engine.queue() if i.status is QueueStatus.QUEUED]:
        driver.fail(item.ref, "broken")

    assert engine.unblock(FILM) == 1

    assert [b.release_name for b in engine.blocklist(SHOW)] == [_pack(1, [1, 2], "badpack").name]


def test_ids_of_names_the_title_its_episodes_and_its_files(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    driver.finish(_grabbed(engine, driver, _pack(1, [1, 2], "s1")))
    engine.add_title(FILM)

    ids = engine.ids_of(SHOW)

    assert set(ids.episodes) == {e.episode for e in engine.episodes(SHOW)}
    assert set(ids.files) == {f.path for f in engine.files_of(SHOW)}
    assert len(set(ids.episodes.values())) == len(ids.episodes)
    assert engine.ids_of(SHOW) == ids
    assert engine.ids_of(FILM).episodes == {}
    with pytest.raises(UnknownTitle):
        engine.ids_of(TitleKey("movie", 999))


def test_the_blocklist_lists_the_newest_refusal_first(world):
    engine, driver = world
    driver.offer(_film("first"))
    driver.offer(_film("second"))
    engine.add_title(FILM)
    driver.run_searches()
    driver.fail(engine.queue()[0].ref, "broken")
    driver.advance(timedelta(minutes=5))

    driver.fail(engine.queue()[0].ref, "broken")

    assert [b.release_name for b in engine.blocklist(FILM)] == [
        _film("second").name,
        _film("first").name,
    ]


@pytest.mark.parametrize(
    ("season", "filed", "stopped", "active", "status"),
    [
        (1, False, (1, 2), False, TitleStatus.NOT_WANTED),
        (1, True, (2,), False, TitleStatus.IN_LIBRARY),
        # Its second episode is still to air, so it stays active.
        (2, False, (1,), True, TitleStatus.QUEUED),
    ],
)
def test_a_season_stopped_with_nothing_more_to_come_stays_wanted_and_is_not_active(
    world, season, filed, stopped, active, status
):
    engine, driver = world
    engine.add_title(SHOW, frozenset({season}))
    if filed:
        driver.finish(_grabbed(engine, driver, _pack(season, [1], "e1")))

    engine.set_episodes_wanted(SHOW, frozenset(_episodes(season, *stopped)), False)

    state = engine.states([SHOW])[SHOW]
    found = next(s for s in state.seasons if s.number == season)
    assert (found.wanted, found.active, found.missing, state.status) == (True, active, 0, status)
