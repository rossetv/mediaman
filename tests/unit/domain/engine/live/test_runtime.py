"""The running engine: shadow builds nothing that can send, import, delete, write a library
folder, ask Plex or mail; on builds all of it; a client that keeps no history stops the start;
and a stop always returns by its deadline, even while the start is still going."""

from __future__ import annotations

import contextlib
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import mediaman
from mediaman.domain.engine import config_store, given_up_mail, state, test_run
from mediaman.domain.engine.api import EngineUnavailable, GrabRefused, TitleKey, UnknownTitle
from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadClientError,
    DownloadJob,
    JobStatus,
)
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.importing import watching, workers
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.library import dubbed, mixed, moves, namesakes, presence, store
from mediaman.domain.engine.live import config, runtime
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.ticker import Ticker
from mediaman.domain.engine.metadata.tmdb import TmdbNotFoundError
from mediaman.domain.engine.search import runner as runner_module
from mediaman.domain.engine.search import space, wishes
from mediaman.domain.engine.search.runner import SearchRunner
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.platform.db import get_db
from mediaman.platform.storage import disk_reads
from tests.helpers.factories import insert_settings

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
ISO = NOW.isoformat()
WAIT = 5.0  # seconds a test waits for a thread before it fails
E01 = "Example.Show.S01E01.720p.HDTV.x264-GRP"
FILM = "Example.Film.2014.1080p.BluRay.x264-GRP"
URL = "http://nzbget.example.invalid"
MOVED = "http://moved.example.invalid"
#: Threads a shadow engine may run: its ticker, its RSS poll and its searches.
_SHADOW_THREADS = (
    "engine-ticker",
    "engine-rss",
    "engine-search",
    "engine-test-leftovers",
    "indexer-search",
    # One look at a disk, which only reads; whether it has ended by the count is a matter of timing.
    "disk-read",
)


def _item(name: str, indexer_id: int, **ids) -> NewznabItem:
    fields = {"tvdbid": None, "imdbid": None, "tmdbid": None} | ids
    return NewznabItem(
        title=name,
        guid=f"guid-{name}",
        link="https://dl.example.invalid/get?apikey=not-a-real-key",
        size=2 * 1024**3,
        pubdate=NOW - timedelta(hours=1),
        indexer_id=indexer_id,
        categories=(2040,),
        grabs=None,
        tvmazeid=None,
        **fields,
    )


class _Indexer:
    """Offers an episode to every search and a film on its feed."""

    def __init__(self) -> None:
        self.id = 0
        self.feeds = 0
        self.searches = 0

    def search(self, kind, **_):
        self.searches += 1
        return [_item(E01, self.id)]

    def rss(self, categories=None, *, limit=100, offset=0):
        self.feeds += 1
        return [_item(FILM, self.id, tmdbid=902)] if offset == 0 else []

    def fetch_nzb(self, url: str) -> bytes:
        return b"<nzb>example</nzb>"


class _Client:
    """A download client that notes every call made to it."""

    def __init__(self, keep_history: int = 7) -> None:
        self.calls: list[str] = []
        self.keep_history = keep_history
        self.reading = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.jobs: list[DownloadJob] = []
        self.down = False

    def queue(self) -> list[DownloadJob]:
        if self.down:
            raise DownloadClientError("no answer")
        return list(self.jobs)

    def keep_history_days(self) -> int:
        self.calls.append("keep_history_days")
        self.reading.set()
        self.release.wait(WAIT)
        return self.keep_history

    def add_nzb(self, content, name, category, priority, tracking_id) -> str:
        self.calls.append("add_nzb")
        self.sent = tracking_id
        return "77"

    def __getattr__(self, name):
        def call(*_a, **_k):
            self.calls.append(name)
            return []

        return call


class World:
    def __init__(self, conn, monkeypatch, tmp_path, mode: str) -> None:
        self.conn = conn
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)

        def _no_network(*_a, **_k):
            raise AssertionError("the engine reached the network")

        monkeypatch.setattr(socket, "create_connection", _no_network)
        monkeypatch.setattr(socket.socket, "connect", _no_network)

        profile = self._profile("tv")
        series = store.add_series(
            conn, tmdb_id=901, title="Example Show", now=ISO, tvdb_id=4242, profile_id=profile
        )
        store.add_episode(conn, series, 1, 1, air_date_utc=(NOW - timedelta(days=3)).isoformat())
        store.add_movie(
            conn, tmdb_id=902, title="Example Film", now=ISO, year=2014,
            profile_id=self._profile("movie"),
        )  # fmt: skip
        given_up = store.add_movie(conn, tmdb_id=903, title="Another Film", now=ISO, year=2015)
        conn.execute(
            "INSERT INTO engine_wanted_attempts (kind, title_id, season_number, failures,"
            " gave_up_at) VALUES ('movie', ?, -1, 5, ?)",
            (given_up, ISO),
        )
        self.root = tmp_path / "library"
        self.root.mkdir()
        (self.root / "Existing Film (2010)").mkdir()
        store.add_root_folder(conn, "movie", str(self.root), ISO)
        indexer_id = conn.execute(
            "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
            " VALUES ('indexer', 'https://indexer.example.invalid', 'x', ?)",
            (ISO,),
        ).lastrowid
        self.client_id = conn.execute(
            "INSERT INTO engine_download_clients (kind, name, url) VALUES ('nzbget', 'client', ?)",
            (URL,),
        ).lastrowid
        conn.commit()

        self.indexer = _Indexer()
        self.indexer.id = indexer_id
        self.slots = {indexer_id: IndexerSlot(id=indexer_id, name="Indexer", client=self.indexer)}
        #: What the settings hold by the next reload.
        self.saved = dict(self.slots)
        self.reloads = 0
        self.client = _Client()
        self.mailed: list[int] = []
        self.plex_asked: list[object] = []
        monkeypatch.setattr(runtime, "build_slots", self._build_slots)
        #: The download client that answers at each address.
        self.clients = {URL: self.client}
        monkeypatch.setattr(config, "NzbgetClient", lambda made: self.clients[made.url])
        monkeypatch.setattr(
            runtime, "build_plex_from_db", lambda conn, key: self.plex_asked.append(conn)
        )
        monkeypatch.setattr(
            given_up_mail,
            "_mail_given_up",
            lambda conn, kind, title_id, seasons: self.mailed.append(title_id),
        )
        self.runtime = runtime.Runtime("k" * 64, str(tmp_path), clock=lambda: NOW)

    def _build_slots(self, conn, key, slots=None, **_):
        if slots is None:
            return self.slots
        slots.clear()
        slots.update(self.saved)
        self.reloads += 1
        return slots

    def _profile(self, kind: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
            " max_quality) VALUES (?, ?, 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p')",
            (f"Example {kind}", kind),
        )
        self.conn.commit()
        return int(cur.lastrowid or 0)

    def wait_for(self, check) -> None:
        ends = time.monotonic() + WAIT
        while not check():
            if time.monotonic() > ends:
                raise AssertionError("waited too long")
            time.sleep(0.01)

    def decisions(self) -> set[tuple[str, str]]:
        rows = self.conn.execute("SELECT release_title, origin FROM engine_shadow_decisions")
        return {(r[0], r[1]) for r in rows}


@pytest.fixture
def stopped():
    worlds: list[World] = []
    yield worlds.append
    for world in worlds:
        world.runtime.stop(WAIT)


def test_a_shadow_engine_searches_and_records_but_sends_imports_writes_and_mails_nothing(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "shadow")
    stopped(world)
    before = set(threading.enumerate())

    parts = world.runtime.start()
    world.wait_for(lambda: (E01, "search") in world.decisions())
    assert world.runtime.rss is not None
    world.runtime.rss.poll()

    assert parts is not None and world.runtime.parts is parts
    assert (parts.grabber, parts.watcher, parts.workers, parts.client_for()) == (
        None, None, None, None,
    )  # fmt: skip
    assert (FILM, "rss") in world.decisions()
    assert world.client.calls == []
    assert conn.execute("SELECT COUNT(*) FROM engine_grabs").fetchone()[0] == 0
    assert [p.name for p in world.root.iterdir()] == ["Existing Film (2010)"]
    assert world.plex_asked == [] and world.mailed == []
    started = {t.name for t in set(threading.enumerate()) - before}
    assert started and all(name.startswith(_SHADOW_THREADS) for name in started), started


def test_an_on_engine_sends_marks_its_roots_and_closes_the_given_up_requests(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)

    parts = world.runtime.start()
    world.wait_for(lambda: "add_nzb" in world.client.calls)

    assert parts is not None and parts.grabber is not None and parts.watcher is not None
    assert any(p.name.startswith(".mediaman-") for p in world.root.iterdir())
    assert world.mailed == [
        conn.execute("SELECT id FROM engine_movies WHERE tmdb_id = 903").fetchone()[0]
    ]


def _grabs(conn) -> list[tuple[str, int, str]]:
    rows = conn.execute("SELECT state, client_id, tracking_id FROM engine_grabs ORDER BY id")
    return [tuple(r) for r in rows]


def test_a_client_saved_after_the_start_gets_the_next_grab_without_a_restart(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    conn.execute("DELETE FROM engine_download_clients")
    conn.commit()
    parts = world.runtime.start()
    assert parts is not None and world.runtime.runner is not None

    world.clients[MOVED] = later = _Client()
    saved = config_store.add_client(conn, "k" * 64, kind="nzbget", name="Later", url=MOVED)
    series = conn.execute("SELECT id FROM engine_series").fetchone()[0]
    world.runtime.runner.press(Unit("tv", series, 1))

    world.wait_for(lambda: "add_nzb" in later.calls)
    world.wait_for(lambda: ("queued", saved) in [g[:2] for g in _grabs(conn)])
    assert "add_nzb" not in world.client.calls


def _killed_copy(conn, folder: Path) -> None:
    """Record an import whose copy into *folder* was cut short."""
    film = conn.execute("SELECT id FROM engine_movies WHERE tmdb_id = 902").fetchone()[0]
    grab = state.begin_grab(
        conn, tracking_id="t", kind="movie", title_id=film, movie_id=film, release_title="r",
        origin="press", now=ISO,
    )  # fmt: skip
    conn.execute("UPDATE engine_grabs SET state = 'cancelled' WHERE id = ?", (grab,))
    conn.execute(
        "INSERT INTO engine_import_steps (grab_id, source_path, target_path, step, updated_at)"
        " VALUES (?, '/gone/film.mkv', ?, 'failed', ?)",
        (grab, str(folder / "film.mkv"), "2999-01-01T00:00:00+00:00"),
    )
    conn.commit()


def test_what_a_killed_copy_left_is_gone_before_anything_is_copied(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    part = world.root / "Existing Film (2010)" / ".mediaman-part-abcd1234"
    part.write_bytes(b"x")
    _killed_copy(conn, part.parent)
    there = []
    start = runtime.ImportWorkers.start
    monkeypatch.setattr(
        runtime.ImportWorkers, "start", lambda self: (there.append(part.exists()), start(self))
    )

    assert world.runtime.start() is not None

    assert there == [False]


def test_a_download_on_its_way_is_followed_to_the_clients_new_address(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    parts = world.runtime.start()
    assert parts is not None and parts.watcher is not None
    world.wait_for(lambda: "queued" in [g[0] for g in _grabs(conn)])
    tracking = next(g[2] for g in _grabs(conn) if g[0] == "queued")

    world.client.down = True
    world.clients[MOVED] = moved = _Client()
    moved.jobs = [DownloadJob("77", tracking, E01, JobStatus.DOWNLOADING, "mm-tv", 2, 1, False)]
    config_store.update_client(conn, "k" * 64, world.client_id, url=MOVED)
    parts.watcher.wake()

    world.wait_for(lambda: ("downloading", world.client_id, tracking) in _grabs(conn))


def test_resume_never_touches_a_job_of_the_same_number_on_another_nzbget(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    parts = world.runtime.start()
    assert parts is not None and parts.watcher is not None
    world.wait_for(lambda: "queued" in [g[0] for g in _grabs(conn)])
    tracking = next(g[2] for g in _grabs(conn) if g[0] == "queued")
    world.client.jobs = [DownloadJob("77", tracking, E01, JobStatus.PAUSED, "mm-tv", 2, 1, False)]
    parts.watcher.wake()
    engine = LiveEngine(parts, clock=lambda: datetime.now(UTC))
    world.wait_for(lambda: "paused" in [i.status.value for i in engine.queue()])
    parts.watcher.stop()  # its last read stays the old client's

    world.clients[MOVED] = other = _Client()
    other.jobs = [DownloadJob("77", "not-ours", "x", JobStatus.PAUSED, "mm-tv", 2, 1, False)]
    config_store.update_client(conn, "k" * 64, world.client_id, url=MOVED)

    asked = threading.Event()
    other.queue = lambda: (asked.set(), list(other.jobs))[1]
    engine.resume(tracking)
    assert asked.wait(5)

    # It is listed as paused again, as nothing took it up.
    world.wait_for(lambda: "paused" in [i.status.value for i in engine.queue()])
    assert "resume" not in other.calls


def test_an_indexer_added_in_the_settings_after_the_start_is_searched_without_a_restart(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "shadow")
    stopped(world)
    added = _Indexer()
    added.id = conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('added', 'https://added.example.invalid', 'x', ?)",
        (ISO,),
    ).lastrowid
    conn.commit()
    world.saved[added.id] = IndexerSlot(id=added.id, name="Added", client=added)

    parts = world.runtime.start()
    assert parts is not None

    def searched() -> bool:
        parts.runner.search_releases(TitleKey("tv", 901))
        return added.searches > 0

    world.wait_for(searched)
    assert world.runtime.rss is not None
    world.runtime.rss.poll()
    assert added.feeds > 0


def test_a_client_that_keeps_no_history_is_sent_nothing_until_one_that_does_is_saved(
    conn, monkeypatch, tmp_path, stopped, caplog
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    world.client.keep_history = 0

    parts = world.runtime.start()
    assert parts is not None and world.runtime.rss is not None
    assert "KeepHistory is 0" in caplog.text
    engine = LiveEngine(parts, clock=lambda: NOW)
    episode = engine.search_releases(TitleKey("tv", 901))[0]
    with pytest.raises(EngineUnavailable, match="KeepHistory is 0"):
        engine.grab(episode)
    assert "add_nzb" not in world.client.calls and _grabs(conn) == []

    world.clients[MOVED] = kept = _Client()
    config_store.update_client(conn, "k" * 64, world.client_id, url=MOVED)
    # The engine's own first search may still be under way, and sends the release as soon as it
    # can: then the press is refused, and either way it goes out once.
    refused = ""
    try:
        engine.grab(episode)
    except GrabRefused as exc:
        refused = str(exc)

    assert not refused or "a download already covers it" in refused
    world.wait_for(lambda: "add_nzb" in kept.calls)
    assert kept.calls.count("add_nzb") == 1 and "add_nzb" not in world.client.calls
    assert len(_grabs(conn)) == 1


def test_an_indexer_change_is_taken_up_as_soon_as_the_engine_is_told(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "shadow")
    stopped(world)
    parts = world.runtime.start()
    assert parts is not None
    world.wait_for(lambda: world.reloads)  # the ticker's own first pass is over
    added = _Indexer()
    added.id = conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('added', 'https://added.example.invalid', 'x', ?)",
        (ISO,),
    ).lastrowid
    conn.commit()
    world.saved[added.id] = IndexerSlot(id=added.id, name="Added", client=added)

    LiveEngine(parts).indexers_changed()
    parts.runner.search_releases(TitleKey("tv", 901))

    assert added.searches > 0


def test_a_tmdb_token_saved_after_the_start_is_used_for_the_next_title_added(
    conn, monkeypatch, tmp_path, stopped
):
    asked: list[str] = []

    class _Tmdb:
        def __init__(self, token: str) -> None:
            self.token = token

        def movie(self, tmdb_id: int):
            asked.append(self.token)
            raise TmdbNotFoundError("no such film")

    monkeypatch.setattr(runtime, "TmdbMetadataClient", _Tmdb)
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    # No periodic refresh: it reads the token too, so it could take up a saved one before the
    # title is added, and it asks this stand-in about every title the world tracks.
    monkeypatch.setattr(world.runtime.ticker, "start", lambda: None)
    parts = world.runtime.start()
    assert parts is not None
    engine = LiveEngine(parts, sources=world.runtime.sources, clock=lambda: NOW)

    for token in ("first-made-up-token", "second-made-up-token"):
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
            " VALUES ('tmdb_read_token', ?, 0, ?)",
            (token, ISO),
        )
        conn.commit()
        with pytest.raises(UnknownTitle):
            engine.add_title(TitleKey("movie", 5555))

    assert asked == ["first-made-up-token", "second-made-up-token"]

    conn.execute("DELETE FROM settings WHERE key = 'tmdb_read_token'")
    conn.commit()
    with pytest.raises(EngineUnavailable, match="no TMDB key"):
        engine.add_title(TitleKey("movie", 5555))
    assert len(asked) == 2, "a cleared token is not used again"


def test_a_title_added_while_a_new_tmdb_token_is_taken_up_waits_for_its_client(
    conn, monkeypatch, tmp_path, stopped
):
    making, may_finish = threading.Event(), threading.Event()

    class _Tmdb:
        def __init__(self, token: str) -> None:
            making.set()
            assert may_finish.wait(5)

        def movie(self, tmdb_id: int):
            raise TmdbNotFoundError("no such film")

    monkeypatch.setattr(runtime, "TmdbMetadataClient", _Tmdb)
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    parts = world.runtime.start()
    assert parts is not None
    engine = LiveEngine(parts, sources=world.runtime.sources, clock=lambda: NOW)
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('tmdb_read_token', 'made-up-token', 0, ?)",
        (ISO,),
    )
    conn.commit()
    raised: list[type] = []

    def add() -> None:
        try:
            engine.add_title(TitleKey("movie", 5555))
        except (UnknownTitle, EngineUnavailable) as exc:
            raised.append(type(exc))

    taking_up = threading.Thread(target=parts.reread_tmdb)
    taking_up.start()
    assert making.wait(5)
    adding = threading.Thread(target=add)
    adding.start()
    adding.join(0.2)  # long enough to get through, were it not made to wait
    may_finish.set()
    taking_up.join(5)
    adding.join(5)

    assert raised == [UnknownTitle]


@pytest.mark.parametrize("mode", ["shadow", "on"])
def test_the_start_clears_what_an_engine_test_left_and_only_on_asks_the_client(
    conn, monkeypatch, tmp_path, stopped, mode
):
    world = World(conn, monkeypatch, tmp_path, mode)
    stopped(world)
    left = DownloadJob(
        client_id="5",
        tracking_id="mm-test-old",
        name="old",
        status=JobStatus.FAILED,
        category="mm-test",
        total_bytes=1,
        remaining_bytes=0,
        in_history=True,
    )
    removed: list[DownloadJob] = []
    world.client.history = lambda: [] if removed else [left]
    world.client.remove = removed.append
    folder = tmp_path / "engine-test-old"
    folder.mkdir()

    world.runtime.start()

    world.wait_for(lambda: not folder.exists())
    if mode == "on":
        world.wait_for(lambda: removed == [left])
    else:
        assert removed == []


def test_a_stop_during_the_start_returns_at_once_and_the_start_then_starts_nothing(
    conn, monkeypatch, tmp_path
):
    world = World(conn, monkeypatch, tmp_path, "on")
    world.client.release.clear()
    result: list[object] = []
    starting = threading.Thread(target=lambda: result.append(world.runtime.start()))
    starting.start()
    assert world.client.reading.wait(WAIT)
    before = set(threading.enumerate())

    assert world.runtime.stop(WAIT) is True
    world.client.release.set()
    starting.join(WAIT)

    assert result == [None] and world.runtime.parts is None
    assert set(threading.enumerate()) <= before
    assert world.client.calls == ["keep_history_days"]


def test_a_part_that_will_not_stop_does_not_hold_the_stop_past_its_deadline(
    conn, monkeypatch, tmp_path
):
    world = World(conn, monkeypatch, tmp_path, "shadow")
    stuck = threading.Event()
    monkeypatch.setattr(SearchRunner, "stop", lambda self: stuck.wait(WAIT))
    assert world.runtime.start() is not None

    began = time.monotonic()
    assert world.runtime.stop(0.2) is False

    assert time.monotonic() - began < 2
    stuck.set()


def test_a_part_slow_to_stop_does_not_keep_the_others_from_being_told_to_stop(
    conn, monkeypatch, tmp_path
):
    world = World(conn, monkeypatch, tmp_path, "shadow")
    stuck, told = threading.Event(), threading.Event()
    real_stop = Ticker.stop
    monkeypatch.setattr(Ticker, "stop", lambda self, timeout: stuck.wait(WAIT))
    monkeypatch.setattr(SearchRunner, "stop", lambda self: told.set())
    assert world.runtime.start() is not None

    assert world.runtime.stop(0.5) is False

    assert told.is_set()
    stuck.set()
    assert real_stop(world.runtime.ticker, WAIT)


def test_a_part_that_reports_it_did_not_stop_in_time_is_warned_about(
    conn, monkeypatch, tmp_path, caplog
):
    world = World(conn, monkeypatch, tmp_path, "shadow")
    real_stop = Ticker.stop
    monkeypatch.setattr(Ticker, "stop", lambda self, timeout: False)
    assert world.runtime.start() is not None

    assert world.runtime.stop(WAIT) is False

    assert "did not stop within" in caplog.text
    assert real_stop(world.runtime.ticker, WAIT)


def test_a_migration_from_the_arrs_leaves_no_given_up_season_for_the_first_start_to_mail(conn):
    from mediaman.domain.engine.migrate.adopt_titles import adopt_titles

    class _Report:
        def __getattr__(self, name):
            return lambda *a, **k: None

    show = {
        "id": 11, "title": "Example Show", "year": 2019, "tvdbId": 70001, "tmdbId": 80001,
        "seriesType": "standard", "status": "continuing", "monitored": True,
        "path": "/media/tv/Example Show (2019)", "rootFolderPath": "/media/tv/",
        "seasons": [{"seasonNumber": 1, "monitored": True}],
    }  # fmt: skip
    episode = {
        "id": 101, "seasonNumber": 1, "episodeNumber": 1, "tvdbId": 90001,
        "airDateUtc": "2019-04-06T15:30:00Z", "monitored": True, "episodeFileId": 0,
    }  # fmt: skip
    film = {
        "id": 21, "title": "Example Film", "year": 2018, "tmdbId": 60001, "monitored": True,
        "path": "/media/films/Example Film (2018)",
    }  # fmt: skip
    data = {
        "sonarr_series": [show],
        "sonarr_episodes": {11: [episode]},
        "sonarr_episodefiles": {11: []},
        "radarr_movies": [film],
        "radarr_moviefiles": [],
    }

    store.add_root_folder(conn, "tv", "/media/tv", ISO)
    store.add_root_folder(conn, "movie", "/media/films", ISO)
    profile = conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES ('Example', 'tv', 'HDTV-720p', 'Bluray-1080p', 'Bluray-1080p')"
    ).lastrowid
    conn.commit()

    adopt_titles(
        conn, data, _Report(), ISO, profiles={"sonarr": {None: profile}, "radarr": {None: profile}}
    )

    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_wanted_attempts").fetchone()[0] == 0


#: A process whose engine threads are all busy for good when it ends: a search pressed, an
#: indexer call of a search, an import and a next-release grab, each stopped the way the
#: runtime stops them.
def test_failures_of_one_season_in_a_round_wait_for_one_pass_not_one_each(tmp_path):
    began, go = threading.Event(), threading.Event()
    passes: list[Unit] = []

    class Judging:
        def retry_next(self, unit, **_kwargs):
            passes.append(unit)
            began.set()
            go.wait(5)

    engine = runtime.Runtime("k" * 64, str(tmp_path))
    engine.runner = Judging()  # type: ignore[assignment]
    unit = Unit("tv", 1, 1)
    engine._retry_soon(unit)
    assert began.wait(5)

    for _ in range(3):
        engine._retry_soon(unit)

    pool = engine._retries
    go.set()
    assert pool is not None
    pool.submit(int).result(5)  # behind everything queued
    engine._stop_retries()
    assert passes == [unit, unit]


_BUSY_AT_EXIT = """
import sys, threading
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing.workers import ImportWorkers
from mediaman.domain.engine.indexers.search import IndexerSlot, SearchRequest, search_many
from mediaman.domain.engine.live.runtime import Runtime
from mediaman.domain.engine.search.runner import SearchRunner
from mediaman.platform.db import init_db

never = threading.Event()
busy = threading.Barrier(5, timeout=10)

def block(*_args, **_kwargs):
    busy.wait()
    never.wait()

class Searches(SearchRunner):
    run_job = retry_next = block

class Stuck:
    search = block

class Imports:
    import_job = block
    def is_look_over(self, _tracking): return False
    def root_for(self, _tracking): return None
    def unfinished(self): return []

conn = init_db(sys.argv[1])
runner = Searches([], None, None, connect=lambda: conn)
runner.start()
runner.press(Unit("movie", 1))
workers = ImportWorkers(Imports())
workers.start()
workers.hand_over(
    DownloadJob("1", "dl-1", "n", JobStatus.COMPLETED, "mm-movies", 1, 0, True), "/nowhere"
)
engine = Runtime("k" * 64, sys.argv[2])
engine.runner = runner
engine._retry_soon(Unit("movie", 2))
asked = threading.Thread(target=search_many, daemon=True, args=(
    [IndexerSlot(id=1, name="stuck", client=Stuck())], [SearchRequest(kind="search", query="x")]
), kwargs={"may_send": lambda _slot: True, "deadline_s": 0.2, "per_indexer_s": 0.2})
asked.start()
busy.wait()
asked.join(10)
runner.stop()
engine._stop_retries()
threading.Thread(target=workers.stop, daemon=True).start()
print("busy", flush=True)
"""


def test_a_process_whose_engine_threads_are_busy_still_ends_when_it_is_done(tmp_path):
    src = str(Path(mediaman.__file__).resolve().parents[1])
    began = time.monotonic()
    ended = subprocess.run(
        [sys.executable, "-c", _BUSY_AT_EXIT, str(tmp_path / "m.db"), str(tmp_path)],
        env={**os.environ, "PYTHONPATH": src},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert (ended.returncode, ended.stdout.strip()) == (0, "busy"), ended.stderr[-2000:]
    assert time.monotonic() - began < 15


def _switched_on_at(conn):
    row = conn.execute("SELECT value FROM engine_meta WHERE key = 'switched_on_at'").fetchone()
    return row[0] if row else None


def test_an_on_engine_with_no_download_client_still_notes_when_it_was_switched_on(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    conn.execute("DELETE FROM engine_download_clients")
    conn.commit()

    world.runtime.start()

    assert _switched_on_at(conn) == NOW.isoformat()


def test_an_on_engine_searches_again_what_room_was_made_for_and_notes_whose_upgrades_wait(
    conn, monkeypatch, tmp_path, stopped
):
    done = []
    monkeypatch.setattr(wishes, "search_again", lambda conn, now, fetch: done.append("searched"))
    monkeypatch.setattr(allowance, "note_waiting", lambda conn: done.append("noted"))
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)

    assert world.runtime.start() is not None

    world.wait_for(lambda: set(done) == {"searched", "noted"})


def test_a_shadow_engine_does_not_note_a_switch_on(conn, monkeypatch, tmp_path, stopped):
    world = World(conn, monkeypatch, tmp_path, "shadow")
    stopped(world)

    world.runtime.start()

    assert _switched_on_at(conn) is None


def _rekeyed(conn) -> bool:
    row = conn.execute("SELECT 1 FROM engine_meta WHERE key = 'arr_rekeyed_at'").fetchone()
    return row is not None


def test_an_on_engine_moves_the_rows_kept_by_arr_ids_at_its_start(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)

    world.runtime.start()

    assert _rekeyed(conn)


def test_a_shadow_engine_leaves_the_rows_kept_by_arr_ids_alone(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "shadow")
    stopped(world)

    world.runtime.start()

    assert not _rekeyed(conn)


def _asked_copy(conn) -> None:
    """A copy in another language still followed through the arr: the rows cannot move yet."""
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('admin', 'x', ?)",
        (ISO,),
    )
    conn.execute(
        "INSERT INTO language_copies (username, rating_key, scope, language, service, arr_id,"
        " episode_id, release_languages, quality, asked_at, state)"
        " VALUES ('admin', 'rk-1', 'movie', 'fr', 'radarr', 4, NULL, '[]', 'WEBDL-1080p', ?,"
        " 'asked')",
        (ISO,),
    )
    insert_settings(conn, radarr_url="http://radarr", radarr_api_key="k")


def test_an_on_engine_that_cannot_move_the_arr_rows_yet_still_starts(
    conn, monkeypatch, tmp_path, stopped
):
    _asked_copy(conn)
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)

    parts = world.runtime.start()

    assert parts is not None and not _rekeyed(conn)


def test_an_on_engine_whose_move_of_the_arr_rows_fails_still_starts(
    conn, monkeypatch, tmp_path, stopped
):
    from mediaman.domain.engine.migrate import rekey

    def broken(conn, *, now):
        raise RuntimeError("disk I/O error")

    monkeypatch.setattr(rekey, "rekey", broken)
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)

    assert world.runtime.start() is not None


class _IdlePool:
    """A search pool that notes what it is given and runs none of it."""

    def __init__(self, *_args) -> None:
        self.given: list[object] = []

    def submit(self, fn, *args):
        self.given.append(args)
        raise RuntimeError("this pool takes nothing")

    def shutdown(self, **_kwargs) -> None:
        pass


def test_a_download_that_failed_by_itself_waits_for_the_ticker_to_search_again(
    conn, monkeypatch, tmp_path
):
    pool = _IdlePool()
    monkeypatch.setattr(runner_module, "DaemonPool", lambda *_args: pool)
    engine = runtime.Runtime("k" * 64, str(tmp_path))
    engine.runner = SearchRunner([], None, None, connect=lambda: conn)
    engine.runner.start()

    engine._retry(Unit("movie", 1))

    assert search_state.waiting_units(conn) == {Unit("movie", 1)}
    assert pool.given == []


@pytest.mark.parametrize("owed", [True, False])
def test_what_a_test_left_in_nzbget_is_tried_again_only_while_it_is_still_there(
    conn, monkeypatch, tmp_path, stopped, owed
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    assert world.runtime.start() is not None
    cleared = []
    monkeypatch.setattr(test_run, "cleanup_due", lambda: owed)
    monkeypatch.setattr(test_run, "retry_cleanup", lambda *args: cleared.append(args[1]))

    job, _due = world.runtime.ticker._due["test-leftovers"]
    job.fn()

    assert cleared == ([world.client] if owed else [])


@pytest.mark.parametrize(
    ("series_type", "language", "read"),
    [("anime", None, True), ("standard", "ja", True), ("standard", "en", False)],
)
def test_the_anime_list_is_read_for_an_anime_and_for_a_show_that_may_be_one(
    conn, monkeypatch, tmp_path, stopped, series_type, language, read
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    conn.execute("DELETE FROM engine_series")
    store.add_series(
        conn, tmdb_id=71, title="Lantern Tide", now=ISO, series_type=series_type,
        original_language=language,
    )  # fmt: skip
    conn.commit()
    monkeypatch.setattr(world.runtime.ticker, "start", lambda: None)
    assert world.runtime.start() is not None
    asked = []
    monkeypatch.setattr(world.runtime.sources.anime, "refresh", lambda: asked.append(1))

    job, _due = world.runtime.ticker._due["anime-list"]
    job.fn()

    assert bool(asked) is read


def test_the_anime_list_is_read_before_the_shows_it_may_number(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    monkeypatch.setattr(world.runtime.ticker, "start", lambda: None)
    assert world.runtime.start() is not None
    jobs = list(world.runtime.ticker._due)
    assert jobs.index("anime-list") < jobs.index("refresh")


@pytest.mark.parametrize(
    ("asked_by", "age_s", "forward"),
    [
        ("grab", 90, 1),
        ("request", 90, 1),
        (None, 90, 0),
        ("request", 20, 0),
        ("request", 600, 0),
    ],
    ids=["a-press", "a-request", "nobody", "plex-has-not-had-its-minute", "long-ago"],
)
def test_the_library_sync_is_brought_forward_for_an_import_somebody_asked_for(
    conn, monkeypatch, asked_by, age_s, forward
):
    brought: list[int] = []
    monkeypatch.setattr(runtime, "bring_library_sync_forward", lambda: brought.append(1))
    movie = store.add_movie(conn, tmdb_id=501, title="Example Film", now=ISO)
    grab = state.begin_grab(
        conn, tracking_id="ref-1", kind="movie", title_id=movie, release_title=FILM,
        origin="backlog", now=ISO, movie_id=movie, asked=int(asked_by == "grab"),
    )  # fmt: skip
    for step in ("downloading", "completed", "importing", "imported"):
        state.set_grab_state(conn, grab, step, (NOW - timedelta(seconds=age_s)).isoformat())
    if asked_by == "request":
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, role, created_at)"
            " VALUES ('mia', 'x', 'viewer', ?)",
            (ISO,),
        )
        conn.execute(
            "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at)"
            " SELECT id, 'movie', 501, ? FROM admin_users",
            (ISO,),
        )
        conn.commit()

    runtime.show_what_was_asked_for(conn, NOW)

    assert len(brought) == forward


def test_the_files_the_library_holds_are_looked_over_as_the_engine_starts(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "shadow")
    stopped(world)
    root = store.add_root_folder(conn, "tv", str(tmp_path / "shows"), NOW.isoformat())
    old, new = (
        store.add_series(
            conn, tmdb_id=tmdb_id, title=title, now=NOW.isoformat(), year=year,
            root_folder_id=root, path=title,
        )
        for tmdb_id, title, year in (
            (71, "Harbour Lights", 2005), (72, "Harbour Lights (2024)", 2024),
        )
    )  # fmt: skip
    episode = store.add_episode(conn, old, 1, 1, air_date_utc="2005-02-21")
    store.add_episode(conn, new, 1, 1, air_date_utc="2024-02-22")
    wrong = store.add_episode_file(
        conn, [episode], "a.mkv", NOW.isoformat(),
        release_title="Harbour.Lights.S01E01.2024.2160p.WEB-DL-GRP",
    )  # fmt: skip
    # How long it runs is known, as no real video lies here.
    conn.execute("UPDATE engine_episode_files SET length_seconds = 3300")
    conn.commit()
    (tmp_path / "shows" / "Harbour Lights").mkdir(parents=True)
    (tmp_path / "shows" / "Harbour Lights" / "a.mkv").write_bytes(b"video")

    assert world.runtime.start() is not None
    world.wait_for(lambda: store.get_episode_file(conn, wrong)["other_show_state"] == "unsure")


def test_an_on_engine_goes_on_with_a_move_between_two_shows(conn, monkeypatch, tmp_path, stopped):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    nobody = PlayingNow(frozenset(), frozenset(), readable=True)
    monkeypatch.setattr(runtime, "playing_now", lambda _conn, _sessions: nobody)
    monkeypatch.setattr(watching, "COMING_BACK", timedelta(0))
    root = store.add_root_folder(conn, "tv", str(tmp_path / "shows"), ISO)
    episodes = []
    for tmdb_id, year in ((71, 2005), (72, 2024)):
        series = store.add_series(
            conn, tmdb_id=tmdb_id, title="Harbour Lights", now=ISO, year=year,
            runtime_minutes=year - 1980, root_folder_id=root, path=f"Harbour Lights ({year})",
        )  # fmt: skip
        episodes.append(store.add_episode(conn, series, 1, 1, title="Dawn"))
    folder = tmp_path / "shows" / "Harbour Lights (2005)"
    folder.mkdir(parents=True)
    (folder / "a.mkv").write_bytes(b"video")
    file = store.add_episode_file(conn, [episodes[0]], "a.mkv", ISO)
    namesakes.look_over(conn, read=lambda _path: 44 * 60.0)
    [line] = moves.questions(conn)
    moves.begin(conn, mixed.look(conn, line), ISO)

    assert world.runtime.start() is not None
    world.wait_for(lambda: store.get_episode(conn, episodes[1])["file_id"] == file)


@contextlib.contextmanager
def _hangs(monkeypatch, folder: Path):
    """While in it, whoever reads *folder* waits."""
    answers = threading.Event()

    def hung(real):
        def call(path, *args, **kwargs):
            if isinstance(path, str | os.PathLike) and str(path).startswith(str(folder)):
                answers.wait()
            return real(path, *args, **kwargs)

        return call

    for name in ("open", "scandir", "stat", "lstat", "statvfs"):
        monkeypatch.setattr(os, name, hung(getattr(os, name)))
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.2)
    monkeypatch.setattr(runtime, "SWEEP_WAIT_S", 0.05)
    try:
        yield
    finally:
        answers.set()
        for reads in (presence._looks, workers._disk_reads, space._free_reads):
            reads.reset()


def _hung_library(world: World, folder: Path) -> int:
    """A library on a disk of its own, with a film in it that is one of the engine's."""
    (folder / "Film").mkdir(parents=True)
    root = store.add_root_folder(world.conn, "movie", str(folder), ISO)
    return store.add_movie(
        world.conn, tmdb_id=950, title="Film", now=ISO, year=2015, root_folder_id=root, path="Film"
    )


@pytest.mark.parametrize("there", ["a recent import", "an open import", "a finished download"])
def test_other_downloads_are_sent_and_followed_while_a_librarys_disk_hangs(
    conn, monkeypatch, tmp_path, stopped, there
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    hung = tmp_path / "hung"
    film = _hung_library(world, hung)
    if there == "a finished download":
        grab = state.begin_grab(
            conn, tracking_id="h", kind="movie", title_id=film, movie_id=film,
            release_title="Film.2015", origin="press", now=ISO,
        )  # fmt: skip
        state.set_grab_state(conn, grab, "queued", ISO)
        category = f"{hung}/.mediaman-incoming/mm-movies"
        done = DownloadJob("9", "h", "Film.2015", JobStatus.COMPLETED, "mm-movies", 10, 0, True,
                           output_path=f"{category}/Film.2015")  # fmt: skip
        world.client.history = lambda: [done]
        world.client.categories = lambda: [ClientCategory("mm-movies", category)]
    else:
        _killed_copy(conn, hung / "Film")
        if there == "an open import":
            conn.execute("UPDATE engine_import_steps SET step = 'transferring'")
            conn.execute("UPDATE engine_grabs SET state = 'importing', title_id = ?", (film,))
            conn.commit()
    parts = []
    start = threading.Thread(target=lambda: parts.append(world.runtime.start()), daemon=True)

    with _hangs(monkeypatch, hung):
        start.start()
        start.join(WAIT)
        assert parts and parts[0] is not None
        world.wait_for(lambda: "add_nzb" in world.client.calls)
        world.client.jobs = [
            DownloadJob("77", world.client.sent, E01, JobStatus.DOWNLOADING, "mm-tv", 10, 5, False)
        ]
        sent = "SELECT state FROM engine_grabs WHERE tracking_id = ?"

        def followed() -> bool:
            parts[0].watcher.wake()
            return conn.execute(sent, (world.client.sent,)).fetchone()[0] == "downloading"

        world.wait_for(followed)


def test_searches_the_feed_and_the_sweep_go_on_while_a_librarys_disk_hangs(
    conn, monkeypatch, tmp_path, stopped
):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    hung = tmp_path / "hung"
    _hung_library(world, hung)
    film = conn.execute("SELECT id FROM engine_movies WHERE tmdb_id = 902").fetchone()[0]
    conn.execute(
        "UPDATE engine_movies SET root_folder_id = (SELECT id FROM engine_root_folders"
        " WHERE path = ?) WHERE id = ?",
        (str(hung), film),
    )
    conn.commit()
    assert world.runtime.start() is not None
    assert world.runtime.rss is not None and world.runtime.runner is not None
    search_state.enqueue(conn, Unit("movie", film), "cutoff", ISO)
    asks = {
        "feed": world.runtime.rss.poll,
        "search": lambda: world.runtime.runner.search_releases(TitleKey("movie", 902)),
        "sweep": lambda: search_state.claim_next(get_db(), ISO),
    }

    with _hangs(monkeypatch, hung):
        threads = {n: threading.Thread(target=ask, daemon=True) for n, ask in asks.items()}
        for thread in threads.values():
            thread.start()
        for thread in threads.values():
            thread.join(WAIT)
        assert [name for name, thread in threads.items() if thread.is_alive()] == []


def test_a_sweep_that_ends_late_leaves_the_copies_begun_since(conn, monkeypatch, tmp_path, stopped):
    world = World(conn, monkeypatch, tmp_path, "on")
    stopped(world)
    folder = world.root / "Existing Film (2010)"
    old = folder / ".mediaman-part-abcd1234"
    old.write_bytes(b"x")
    os.utime(old, (time.time() - 60,) * 2)
    _killed_copy(conn, folder)
    answers, real = threading.Event(), runtime.cleanup.sweep_temp
    swept = threading.Event()

    def slow(*args):
        # The watcher tidies on a thread of its own meanwhile: only the start's sweep is held
        # back and waited for.
        if threading.current_thread().name != "engine-copy-sweep":
            return real(*args)
        answers.wait(WAIT)
        gone = real(*args)
        swept.set()
        return gone

    monkeypatch.setattr(runtime.cleanup, "sweep_temp", slow)
    monkeypatch.setattr(runtime, "SWEEP_WAIT_S", 0.05)

    assert world.runtime.start() is not None
    new = folder / ".mediaman-part-efgh5678"
    new.write_bytes(b"x")
    answers.set()
    assert swept.wait(WAIT)

    assert (old.exists(), new.exists()) == (False, True)


def test_files_are_judged_again_soon_after_something_that_judges_them_changed(
    conn, monkeypatch, tmp_path
):
    looks = []
    monkeypatch.setattr(namesakes, "look_over", lambda conn, **_k: looks.append("whose"))
    monkeypatch.setattr(dubbed, "look_over", lambda conn: looks.append("language"))
    monkeypatch.setattr(Ticker, "start", lambda self: None)
    world = World(conn, monkeypatch, tmp_path, "on")
    world.runtime.start()
    job = world.runtime.ticker._due["judge-again"][0]

    job.fn()
    assert not looks

    namesakes.judge_soon(conn)
    conn.commit()
    job.fn()
    world.runtime._looking_over.join(WAIT)
    assert looks == ["whose", "language"]
