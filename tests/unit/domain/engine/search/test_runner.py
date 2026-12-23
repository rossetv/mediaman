"""The fast path: a press is searched on every indexer at once, judged, ranked, kept and
grabbed within the deadline, and the looks that grab nothing answer only while the engine is on."""

from __future__ import annotations

import itertools
import json
import threading
import time
from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import EngineUnavailable, RejectionKind, ReleaseGone, TitleKey
from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.grabber import Grabber, LibraryAway, WaitingFull
from mediaman.domain.engine.grab.nzb_fetch import FETCH_BUDGET_S, HostPacer
from mediaman.domain.engine.importing.run import not_placed_reason
from mediaman.domain.engine.indexers import search as search_module
from mediaman.domain.engine.indexers.newznab import (
    NZB_READ_TIMEOUT_S,
    NZB_TIMEOUT_S,
    NewznabIndexerError,
    NewznabItem,
)
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService, InMemoryStatusStore
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.search import runner as runner_module
from mediaman.domain.engine.search import wishes
from mediaman.domain.engine.search.runner import SearchRunner
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.platform.db import get_db
from tests.helpers.factories import insert_media_item

from ..grab.test_nzb_names import HASHES
from ..grab.test_nzb_names import _nzb as scrambled_nzb

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
ISO = NOW.isoformat()
KEY = "not-a-real-key-4242"
NZB = b"<nzb>example</nzb>"
PACK = "Example.Show.S01.1080p.WEB-DL.x264-GRP"
E01, E02 = "Example.Show.S01E01.720p.HDTV.x264-GRP", "Example.Show.S01E02.720p.HDTV.x264-GRP"


class _Indexer:
    """Answers every search with its items; or hangs until released; or fails."""

    def __init__(self, *names: str, hang: threading.Event | None = None, fails: bool = False):
        self.names = names
        self.hang = hang
        self.fails = fails
        self.id = 0
        self.asked: list[tuple[int | None, int | None, bool]] = []

    def search(self, kind, *, ids=None, season=None, episode=None, query=None, **_):
        self.asked.append((season, episode, bool(ids)))
        if self.hang is not None:
            self.hang.wait(10)
            return []
        if self.fails:
            raise NewznabIndexerError("the indexer is down")
        return [_item(name, self.id) for name in self.names]

    def fetch_nzb(self, url: str) -> bytes:
        return NZB


def _item(name: str, indexer_id: int) -> NewznabItem:
    return NewznabItem(
        title=name,
        guid=f"guid-{indexer_id}-{name}",
        link=f"https://dl.example.invalid/get?apikey={KEY}",
        size=2 * 1024**3,
        pubdate=NOW - timedelta(hours=3),
        indexer_id=indexer_id,
        categories=(),
        grabs=None,
        tvdbid=None,
        imdbid=None,
        tmdbid=None,
        tvmazeid=None,
    )


class _Grabber:
    def __init__(
        self,
        *gone: str,
        unavailable: tuple[str, ...] = (),
        full: tuple[str, ...] = (),
        each=None,
        away: tuple[str, ...] = (),
    ) -> None:
        self.away = set(away)
        self.gone = set(gone)
        self.unavailable = set(unavailable)
        self.full = set(full)
        self.each = each
        self.calls: list = []
        #: Whether each call said a person asked for it.
        self.asked: list[bool] = []

    def grab(self, verdict, ctx, *, origin, replace_existing=False, asked=False, **_):
        self.calls.append((verdict.candidate, origin, replace_existing))
        self.asked.append(asked)
        if self.each is not None:
            self.each()
        if verdict.candidate.name in self.gone:
            raise ReleaseGone("no longer offered")
        if verdict.candidate.name in self.away:
            raise LibraryAway("the library folder is not connected")
        if verdict.candidate.name in self.full:
            raise WaitingFull("too many grabs wait")
        if verdict.candidate.name in self.unavailable:
            raise EngineUnavailable("the indexer timed out")
        return f"ref-{len(self.calls)}"


class _Client:
    def __init__(self) -> None:
        self.adds: list[tuple[str, str, int]] = []
        self.added = threading.Event()

    def add_nzb(self, content, name, category, priority, tracking_id) -> str:
        self.adds.append((name, category, priority))
        self.added.set()
        return "77"

    def queue(self) -> list[DownloadJob]:
        return []

    def history(self) -> list[DownloadJob]:
        return []


class World:
    def __init__(self, conn, monkeypatch) -> None:
        self.conn = conn
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        profile = conn.execute(
            "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
            " max_quality) VALUES ('Example HD', 'tv', 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p')"
        ).lastrowid
        conn.execute(
            "INSERT INTO engine_download_clients (kind, name, url)"
            " VALUES ('nzbget', 'client', 'http://nzbget.example.invalid')"
        )
        conn.commit()
        self.series = store.add_series(
            conn, tmdb_id=901, title="Example Show", now=ISO, tvdb_id=4242, profile_id=profile
        )
        aired = (NOW - timedelta(days=3)).isoformat()
        self.episodes = [
            store.add_episode(conn, self.series, 1, n, air_date_utc=aired) for n in (1, 2)
        ]
        self.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: NOW)
        self.runners: list[SearchRunner] = []

    def slots(self, *indexers: _Indexer, **fields) -> list[IndexerSlot]:
        found = []
        for n, indexer in enumerate(indexers):
            indexer.id = int(
                self.conn.execute(
                    "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
                    " VALUES (?, ?, 'x', ?)",
                    (f"indexer-{n}", f"https://indexer-{n}.example.invalid", ISO),
                ).lastrowid
            )
            found.append(IndexerSlot(id=indexer.id, name=f"Indexer {n}", client=indexer, **fields))
        self.conn.commit()
        return found

    def runner(self, slots, grabber, **timing) -> SearchRunner:
        runner = SearchRunner(slots, self.status, grabber, clock=lambda: NOW, **timing)
        runner.start()
        self.runners.append(runner)
        return runner

    def queue(self, reason: str = "backlog", season: int = 1) -> int:
        return search_state.enqueue(self.conn, Unit("tv", self.series, season), reason, ISO)

    def finished(self, job_id: int) -> bool:
        """Whether the job's thread has written its end, waiting a few seconds for it."""
        for _ in range(100):
            if self.job(job_id)["finished_at"] is not None:
                return True
            time.sleep(0.05)
        return False

    def job(self, job_id: int):
        return self.conn.execute(
            "SELECT * FROM engine_search_jobs WHERE id = ?", (job_id,)
        ).fetchone()


@pytest.fixture
def world(conn, monkeypatch):
    w = World(conn, monkeypatch)
    yield w
    for runner in w.runners:
        runner.stop()


FAST = {"per_indexer_s": 0.2, "deadline_s": 0.4}


def test_a_press_reaches_the_append_while_an_indexer_never_answers(world):
    hang = threading.Event()
    slots = world.slots(_Indexer(hang=hang), _Indexer(PACK))
    client = _Client()
    pacer = HostPacer(clock=lambda: 0.0, sleep=lambda _s: None)
    grabber = Grabber(
        client, {s.id: s for s in slots}, world.status, pacer=pacer, clock=lambda: NOW
    )
    runner = world.runner(slots, grabber, **FAST)
    try:
        started = time.monotonic()
        job = runner.press(Unit("tv", world.series, 1))
        appended = client.added.wait(10)
        took = time.monotonic() - started
        # The job thread still writes its end; let it before the database is closed.
        world.finished(job)
    finally:
        hang.set()

    assert appended
    # The hung indexer would hold it for 10 s: the press waits only its own deadline.
    assert took < 5 * FAST["deadline_s"]
    assert client.adds == [(PACK, "mm-tv", 100)]


def test_a_press_searches_and_grabs_inside_thirty_seconds():
    assert (runner_module.PER_INDEXER_S, runner_module.DEADLINE_S) == (8.0, 10.0)
    # One NZB download, redirects included, ends by its one deadline, plus a read that was
    # already waiting then.
    download = NZB_TIMEOUT_S + NZB_READ_TIMEOUT_S
    # The search, what it asks when the first answers hold nothing to take, then grabs started within their budget, the last trying copies within its
    # fetch budget and the last copy downloading.
    searching = runner_module.DEADLINE_S + runner_module.FURTHER_S
    worst = searching + runner_module.GRAB_BUDGET_S + FETCH_BUDGET_S + download
    assert worst <= 30


def test_a_press_runs_its_own_search_and_not_one_left_waiting_from_before(world):
    store.add_episode(world.conn, world.series, 2, 1, air_date_utc=ISO)
    left = world.queue("press", season=2)
    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(), **FAST)

    job = runner.press(Unit("tv", world.series, 1))

    assert world.finished(job)
    assert world.job(left)["started_at"] is None


def test_a_press_for_an_evicted_movie_is_closed_without_asking_an_indexer(world):
    profile = world.conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES ('Example Film HD', 'movie', 'HDTV-720p', 'Bluray-1080p',"
        " 'Bluray-1080p')"
    ).lastrowid
    world.conn.commit()
    movie = store.add_movie(
        world.conn, tmdb_id=902, title="Example Film", now=ISO, profile_id=profile
    )
    wanted.mark_evicted(world.conn, "movie", movie, None, ISO)
    indexer = _Indexer(PACK)
    runner = world.runner(world.slots(indexer), _Grabber(), **FAST)
    job = search_state.enqueue(world.conn, Unit("movie", movie), "press", ISO)

    assert runner.run_job(job) == search_state.EVICTED
    assert indexer.asked == []


def test_a_call_never_sent_is_neither_counted_nor_blamed_on_its_indexer(world, monkeypatch):
    monkeypatch.setattr(search_module, "_calls", threading.BoundedSemaphore(1))
    hang = threading.Event()
    slow, waiting = _Indexer(hang=hang), _Indexer(PACK)
    runner = world.runner(world.slots(slow, waiting), _Grabber(), per_indexer_s=0.2, deadline_s=0.3)
    world.queue()
    try:
        runner.run_next()
    finally:
        hang.set()

    assert waiting.asked == []
    assert world.status.get(waiting.id).query_count == 0
    assert world.status.get(waiting.id).failure_count == 0
    assert world.status.get(slow.id).failure_count == 1


def test_a_pick_that_cannot_be_fetched_now_gives_way_to_the_next_best(world):
    grabber = _Grabber(unavailable=(PACK,))
    runner = world.runner(world.slots(_Indexer(PACK, E01, E02)), grabber, **FAST)
    world.queue()

    assert runner.run_next() == "grabbed"
    assert [c.name for c, _, _ in grabber.calls] == [PACK, E01, E02]


def test_a_pack_whose_indexer_fails_the_fetch_gives_way_to_episodes_from_another(world):
    class _Failing(_Indexer):
        def fetch_nzb(self, url: str) -> bytes:
            raise NewznabIndexerError("HTTP 502 from the indexer", 502)

    slots = world.slots(_Failing(PACK), _Indexer(E01, E02))
    client = _Client()
    pacer = HostPacer(clock=lambda: 0.0, sleep=lambda _s: None)
    grabber = Grabber(
        client, {s.id: s for s in slots}, world.status, pacer=pacer, clock=lambda: NOW
    )
    runner = world.runner(slots, grabber, **FAST)
    world.queue()

    assert runner.run_next() == "grabbed"
    assert [name for name, _, _ in client.adds] == [E01, E02]


def test_a_full_waiting_list_stops_the_walk_down_the_picks(world):
    grabber = _Grabber(full=(E01,))
    runner = world.runner(world.slots(_Indexer(E01, E02)), grabber, **FAST)
    world.queue()

    assert runner.run_next() == "client_busy"
    assert [c.name for c, _, _ in grabber.calls] == [E01]


def test_picks_for_one_title_are_not_all_checked_against_the_same_free_space(world, monkeypatch):
    # Room for either episode alone, and not for both.
    room = 3 * 1024**3 + 100 * 1024**2
    monkeypatch.setattr(runner_module, "free_bytes_for", lambda conn, unit: room)
    grabber = _Grabber()
    runner = world.runner(world.slots(_Indexer(E01, E02)), grabber, **FAST)
    world.queue()

    assert runner.run_next() == "grabbed"
    assert [c.name for c, _, _ in grabber.calls] == [E01]


def test_a_started_runner_is_not_started_twice(world):
    runner = world.runner(world.slots(_Indexer(E01)), _Grabber(), **FAST)
    pool = runner._pool
    runner.start()
    assert runner._pool is pool


def test_after_a_burst_of_presses_only_the_pressed_search_threads_are_left(world):
    base = set(threading.enumerate())
    runner = world.runner(world.slots(_Indexer(PACK), _Indexer(E01)), _Grabber(), **FAST)
    assert set(threading.enumerate()) <= base  # no thread before the first search
    series_jobs = [runner.press(Unit("tv", world.series, 1)) for _ in range(6)]
    for job in series_jobs:
        assert world.finished(job)

    for _ in range(100):
        left = set(threading.enumerate()) - base
        if all(t.name.startswith("engine-search") for t in left):
            break
        time.sleep(0.02)
    assert all(t.name.startswith("engine-search") for t in left)
    assert len(left) <= runner_module.JOB_WORKERS


class _QueuingPool:
    """A pool that runs nothing: every submitted job waits, until ``shutdown`` cancels it."""

    def __init__(self, *_args, **_kwargs) -> None:
        self.futures: list[Future] = []

    def submit(self, fn, *args):
        future: Future = Future()
        self.futures.append(future)
        return future

    def shutdown(self, wait=True, *, cancel_futures=False):
        for future in self.futures:
            future.cancel()


def test_presses_cancelled_by_stop_leave_the_search_slots_free_after_the_next_start(
    world, monkeypatch
):
    monkeypatch.setattr(runner_module, "DaemonPool", _QueuingPool)
    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(), **FAST)
    for _ in range(runner_module.JOB_WORKERS):
        runner.press(Unit("tv", world.series, 1))
    first_pool = runner._pool
    assert len(first_pool.futures) == runner_module.JOB_WORKERS

    runner.stop()
    runner.start()
    runner.press(Unit("tv", world.series, 1))

    assert len(runner._pool.futures) == 1


def test_at_most_two_pressed_searches_run_at_once(world, monkeypatch):
    release = threading.Event()
    lock = threading.Lock()
    now_running = [0]
    most = [0]
    done = []

    def run_job(job_id):
        with lock:
            now_running[0] += 1
            most[0] = max(most[0], now_running[0])
        release.wait(10)
        with lock:
            now_running[0] -= 1
            done.append(job_id)

    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(), **FAST)
    monkeypatch.setattr(runner, "run_job", run_job)
    try:
        for _ in range(5):
            runner.press(Unit("tv", world.series, 1))
        for _ in range(100):
            if now_running[0] == 2:
                break
            time.sleep(0.05)
        assert (now_running[0], len(runner._pending)) == (2, 3)
    finally:
        release.set()
    for _ in range(100):
        if len(done) == 5:
            break
        time.sleep(0.05)

    assert (len(done), most[0]) == (5, 2)


def test_a_press_while_an_automatic_search_runs_makes_what_it_takes_the_persons(world, monkeypatch):
    # The press's own search is left waiting: what the running one takes is what is looked at.
    monkeypatch.setattr(runner_module, "JOB_WORKERS", 0)

    def press() -> None:
        if len(grabber.calls) == 1:
            runner.press(Unit("tv", world.series, 1))

    grabber = _Grabber(each=press)
    runner = world.runner(world.slots(_Indexer(E01, E02)), grabber, **FAST)

    world.queue("backlog")
    assert runner.run_next() == "grabbed"

    assert grabber.asked == [False, True]


def test_a_press_starts_no_grab_once_its_grab_budget_is_spent(world, monkeypatch):
    # No worker starts the rest of the press beside what is claimed here.
    monkeypatch.setattr(runner_module, "JOB_WORKERS", 0)
    now = [NOW]

    def spend() -> None:
        now[0] += timedelta(seconds=runner_module.GRAB_BUDGET_S)

    grabber = _Grabber(each=spend)
    runner = SearchRunner(
        world.slots(_Indexer(E01, E02)), world.status, grabber, clock=lambda: now[0], **FAST
    )
    runner.start()
    world.runners.append(runner)

    world.queue("press")
    assert runner.run_next() == "grabbed"
    assert [c.name for c, _, _ in grabber.calls] == [E01]


def test_a_press_out_of_time_searches_for_the_rest_at_once_as_the_persons(world):
    now = [NOW]

    def spend() -> None:
        now[0] += timedelta(seconds=runner_module.GRAB_BUDGET_S)

    grabber = _Grabber(E01, each=spend)
    runner = SearchRunner(
        world.slots(_Indexer(E01, E02)), world.status, grabber, clock=lambda: now[0], **FAST
    )
    runner.start()
    world.runners.append(runner)

    world.queue("press")
    assert runner.run_next() == "out_of_time"
    rest = world.conn.execute("SELECT MAX(id) FROM engine_search_jobs").fetchone()[0]
    assert world.job(rest)["reason"] == "retry"
    # Nobody claims it: it runs by itself.
    assert world.finished(rest)
    assert E02 in [c.name for c, _, _ in grabber.calls]
    # Still the person's: what it grabs is not held to the amount for upgrades.
    assert grabber.asked[-1] is True


def _failed_download(world, track: str, *, asked: bool, at: datetime) -> None:
    grab = state.begin_grab(
        world.conn, tracking_id=track, kind="tv", title_id=world.series, release_title=E01,
        origin="upgrade", now=at.isoformat(), episode_ids=[world.episodes[0]], asked=int(asked),
    )  # fmt: skip
    state.set_grab_state(world.conn, grab, "failed", at.isoformat())


@pytest.mark.parametrize("asked", [True, False])
def test_a_retry_is_a_persons_only_when_the_download_that_failed_was(world, asked):
    grabber = _Grabber()
    runner = world.runner(world.slots(_Indexer(PACK)), grabber, **FAST)
    world.queue()
    runner.run_next()
    # An older download of the season went the other way.
    _failed_download(world, "older", asked=not asked, at=NOW - timedelta(days=4))
    _failed_download(world, "latest", asked=asked, at=NOW)

    runner.retry_next(Unit("tv", world.series, 1), asked=False)

    assert grabber.asked == [False, asked]


@pytest.mark.parametrize("asked", [True, False])
def test_a_retry_left_waiting_over_a_restart_is_still_whose_the_download_was(world, asked):
    _failed_download(world, "latest", asked=asked, at=NOW)
    world.queue("retry")
    grabber = _Grabber()
    runner = world.runner(world.slots(_Indexer(PACK)), grabber, **FAST)

    runner.run_next()

    assert grabber.asked == [asked]


def test_a_search_with_more_queries_than_it_may_send_keeps_the_first(world, monkeypatch):
    monkeypatch.setattr(runner_module, "MAX_QUERIES", 2)
    indexer = _Indexer(PACK)
    runner = world.runner(world.slots(indexer), _Grabber(), **FAST)
    world.queue()

    runner.run_next()

    assert sorted(indexer.asked, key=str) == [(1, 1, True), (1, None, True)]


def test_a_season_whose_only_episode_airs_later_today_cannot_be_downloaded_again(world):
    store.add_episode(
        world.conn, world.series, 2, 1, air_date_utc=(NOW + timedelta(hours=12)).isoformat()
    )
    indexer = _Indexer(PACK)
    runner = world.runner(world.slots(indexer), _Grabber(), **FAST)

    assert runner.can_redownload(TitleKey("tv", 901), 2) is False
    assert indexer.asked == []


def test_an_episode_not_yet_aired_is_neither_asked_for_nor_grabbed(world):
    store.add_episode(
        world.conn, world.series, 1, 3, air_date_utc=(NOW + timedelta(hours=12)).isoformat()
    )
    e03 = "Example.Show.S01E03.720p.HDTV.x264-GRP"
    indexer = _Indexer(E01, E02, e03)
    grabber = _Grabber()
    runner = world.runner(world.slots(indexer), grabber, **FAST)
    world.queue()

    assert runner.run_next() == "grabbed"
    assert [c.name for c, _, _ in grabber.calls] == [E01, E02]
    assert all(episode != 3 for _, episode, _ in indexer.asked)


def test_a_season_pack_is_still_taken_the_day_before_its_last_episode_airs(world):
    store.add_episode(
        world.conn, world.series, 1, 3, air_date_utc=(NOW + timedelta(hours=12)).isoformat()
    )
    grabber = _Grabber()
    runner = world.runner(world.slots(_Indexer(PACK)), grabber, **FAST)
    world.queue()

    assert runner.run_next() == "grabbed"
    assert [c.name for c, _, _ in grabber.calls] == [PACK]


def test_releases_with_no_guid_are_left_out_and_do_not_hide_each_other(world):
    class _NoGuid(_Indexer):
        def search(self, kind, **kwargs):
            return [
                replace(i, guid="") if i.title != E02 else i for i in super().search(kind, **kwargs)
            ]

    grabber = _Grabber()
    runner = world.runner(world.slots(_NoGuid(PACK, E01, E02)), grabber, **FAST)
    job = world.queue()

    runner.run_next()

    kept = world.conn.execute(
        "SELECT release_title FROM engine_release_candidates WHERE search_job_id = ?", (job,)
    ).fetchall()
    assert [r[0] for r in kept] == [E02]
    assert [c.name for c, _, _ in grabber.calls] == [E02]


def test_a_release_too_big_for_the_free_space_on_its_disk_is_not_taken(world, monkeypatch):
    root = store.add_root_folder(world.conn, "tv", "/media/tv", ISO)
    store.set_title_path(world.conn, "series", world.series, root, "Example Show")
    monkeypatch.setattr(unwritten, "library_disks", lambda conn: {"/media/tv": "/media/tv"})
    monkeypatch.setattr(unwritten, "free_on", lambda path: 1024**3)
    grabber = _Grabber()
    runner = world.runner(world.slots(_Indexer(PACK)), grabber, **FAST)
    world.queue()

    assert runner.run_next() == "no_space"
    assert grabber.calls == []


def test_one_search_asks_the_season_and_each_episode_and_counts_a_hung_indexer_once(world):
    hang = threading.Event()
    slow, fast = _Indexer(hang=hang), _Indexer(PACK, E01, E02)
    grabber = _Grabber()
    runner = world.runner(world.slots(slow, fast), grabber, **FAST)
    job = world.queue()
    try:
        outcome = runner.run_next()
    finally:
        hang.set()

    assert outcome == "grabbed"
    assert sorted(fast.asked, key=str) == [(1, 1, True), (1, 2, True), (1, None, True)]
    assert world.status.get(slow.id).failure_count == 1
    assert world.status.get(fast.id).failure_count == 0
    assert [(c.name, origin, replace) for c, origin, replace in grabber.calls] == [
        (PACK, "backlog", False)
    ]
    assert world.job(job)["finished_at"] is not None


def test_a_pack_that_is_gone_gives_way_to_the_single_episodes(world):
    grabber = _Grabber(PACK)
    runner = world.runner(world.slots(_Indexer(PACK, E01, E02)), grabber, **FAST)
    world.queue()

    assert runner.run_next() == "grabbed"
    assert [c.name for c, _, _ in grabber.calls] == [PACK, E01, E02]


def test_the_same_post_on_two_indexers_reaches_the_grabber_once_with_the_other_as_fallback(world):
    grabber = _Grabber()
    first, second = _Indexer(PACK), _Indexer(PACK)
    runner = world.runner(world.slots(first, second), grabber, **FAST)
    world.queue()

    runner.run_next()

    [(candidate, _, _)] = grabber.calls
    assert [f.indexer_id for f in candidate.fallbacks] == [second.id]


def test_an_upgrade_of_files_already_there_is_grabbed_as_a_replacement(world, tmp_path):
    # The sweep leaves a title be whose disk it cannot read.
    root = store.add_root_folder(world.conn, "tv", str(tmp_path), ISO)
    world.conn.execute("UPDATE engine_series SET root_folder_id = ?, path = 'show'", (root,))
    world.conn.commit()
    for n, episode in enumerate(world.episodes):
        store.add_episode_file(world.conn, episode, f"e{n}.mkv", ISO, quality_name="HDTV-720p")
    grabber = _Grabber()
    runner = world.runner(world.slots(_Indexer(PACK)), grabber, **FAST)
    world.queue("cutoff")

    runner.run_next()

    assert [(c.name, replace) for c, _, replace in grabber.calls] == [(PACK, True)]


def test_every_release_seen_is_kept_for_six_hours_with_its_rejections_and_without_the_link(world):
    low = "Example.Show.S01E01.480p.HDTV.x264-GRP"
    runner = world.runner(world.slots(_Indexer(PACK, low)), _Grabber(), **FAST)
    job = world.queue()

    runner.run_next()

    rows = {
        r["release_title"]: r
        for r in world.conn.execute(
            "SELECT * FROM engine_release_candidates WHERE search_job_id = ?", (job,)
        )
    }
    assert rows[PACK]["rank"] == 0 and rows[PACK]["rejection"] is None
    assert [r["kind"] for r in json.loads(rows[low]["rejection"])] == [RejectionKind.PROFILE]
    assert {r["expires_at"] for r in rows.values()} == {(NOW + timedelta(hours=6)).isoformat()}
    assert not any(KEY in str(tuple(r)) for r in rows.values())


def test_in_shadow_mode_the_search_decides_and_grabs_nothing(world, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    grabber = _Grabber()
    runner = world.runner(world.slots(_Indexer(PACK)), grabber, **FAST)
    world.queue()

    assert runner.run_next() == "shadow"
    assert grabber.calls == []


def test_in_shadow_mode_the_pick_is_kept_once_however_often_it_is_decided(world, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    old = (NOW - timedelta(days=31)).isoformat()
    world.conn.execute(
        "INSERT INTO engine_shadow_decisions (kind, title_id, title, release_title, guid,"
        " indexer_id, quality, size_bytes, reason, origin, first_decided_at, decided_at)"
        " VALUES ('movie', 9, 'Old', 'Old.Film', 'g', 1, 'DVD', 1, 'r', 'rss', ?, ?)",
        (old, old),
    )
    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(), **FAST)
    for _ in range(2):
        world.queue()
        assert runner.run_next() == "shadow"

    rows = world.conn.execute("SELECT * FROM engine_shadow_decisions").fetchall()
    assert len(rows) == 1
    (row,) = rows
    assert (row["release_title"], row["tvdb_id"], row["season_number"]) == (PACK, 4242, 1)
    assert json.loads(row["episodes"])[0] == [1, 1]
    assert (row["quality"], row["release_group"], row["origin"]) == ("WEBDL-1080p", "GRP", "search")
    assert row["reason"]


def test_a_search_nobody_pressed_for_leaves_a_fifth_of_the_daily_queries_for_presses(world):
    indexer = _Indexer(PACK)
    slots = world.slots(indexer, daily_query_limit=10)
    for _ in range(8):
        world.status.record_query(indexer.id)
    runner = world.runner(slots, _Grabber(), **FAST)

    world.queue("backlog")
    assert runner.run_next() is None
    assert indexer.asked == []
    world.queue("press")
    assert runner.run_next() == "grabbed"


def test_a_search_that_finds_nothing_is_not_counted_as_a_failure(world):
    runner = world.runner(world.slots(_Indexer()), _Grabber(), **FAST)
    job = world.queue()

    assert runner.run_next() == "none_found"
    assert world.job(job)["outcome"] == "none_found"
    assert world.conn.execute("SELECT COUNT(*) FROM engine_wanted_attempts").fetchone()[0] == 0


def test_a_search_that_breaks_still_ends_its_job(world):
    world.conn.execute(
        "UPDATE engine_series SET profile_overrides = '{\"no_such_field\": 1}' WHERE id = ?",
        (world.series,),
    )
    world.conn.commit()
    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(), **FAST)
    job = world.queue()

    assert runner.run_next() == "error"
    assert world.job(job)["finished_at"] is not None


def test_releases_are_listed_takeable_first_without_other_titles_and_with_their_rejections(world):
    low = "Example.Show.S01E01.480p.HDTV.x264-GRP"
    blocked = "Example.Show.S01E01.1080p.BluRay.x264-GRP"
    other = "Other.Show.S01E01.1080p.WEB-DL.x264-GRP"
    indexer = _Indexer(low, other, blocked, PACK)
    runner = world.runner(world.slots(indexer), _Grabber(), **FAST)
    state.add_blocklist(
        world.conn, "tv", world.series, blocked, ISO, guid=_item(blocked, indexer.id).guid
    )

    listed = runner.search_releases(TitleKey("tv", 901), 1)

    assert [r.name for r in listed] == [PACK, blocked, low]
    assert listed[0].indexer == "Indexer 0"
    assert [(e.season, e.number) for e in listed[0].episodes] == [(1, 1), (1, 2)]
    assert [[r.kind for r in x.rejections] for x in listed] == [
        [],
        [RejectionKind.BLOCKLISTED],
        [RejectionKind.PROFILE],
    ]


def test_a_release_picked_by_hand_is_taken_for_an_anime_that_still_waits_for_xem(world):
    world.conn.execute(
        "UPDATE engine_series SET series_type = 'anime' WHERE id = ?", (world.series,)
    )
    world.conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, '1')", (f"xem_awaited:{world.series}",)
    )
    world.conn.commit()
    aired = (NOW - timedelta(days=3)).isoformat()
    episode = store.add_episode(world.conn, world.series, 2, 1, air_date_utc=aired)
    indexer = _Indexer("Example.Show.S02E01.720p.HDTV.x264-GRP")
    runner = world.runner(world.slots(indexer), _Grabber(), **FAST)

    [listed] = runner.search_releases(TitleKey("tv", 901), 2)
    assert listed.rejections == ()
    verdict, _ = runner.verdict_for(listed)
    assert (verdict.rejections, verdict.candidate.episode_ids) == ((), (episode,))


def test_looking_raises_unavailable_while_the_engine_is_off(world, monkeypatch):
    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(), **FAST)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    with pytest.raises(EngineUnavailable):
        runner.search_releases(TitleKey("tv", 901))
    with pytest.raises(EngineUnavailable):
        runner.can_redownload(TitleKey("tv", 901), 1)


def test_an_evicted_season_can_be_downloaded_again_when_a_release_is_offered(world):
    wanted.mark_evicted(world.conn, "series", world.series, 1, ISO)
    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(), **FAST)

    assert runner.can_redownload(TitleKey("tv", 901), 1) is True


def test_a_season_can_be_downloaded_again_however_full_its_disk_is(world, monkeypatch):
    monkeypatch.setattr(runner_module, "free_bytes_for", lambda conn, unit: 0)
    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(), **FAST)

    assert runner.can_redownload(TitleKey("tv", 901), 1) is True


def test_whether_it_can_be_downloaded_again_is_unknown_when_no_indexer_answers(world):
    runner = world.runner(world.slots(_Indexer(fails=True)), _Grabber(), **FAST)

    with pytest.raises(EngineUnavailable):
        runner.can_redownload(TitleKey("tv", 901), 1)


def test_a_release_is_listed_as_takeable_while_a_download_covers_the_same_episodes(world):
    state.begin_grab(
        world.conn, tracking_id="track-1", kind="tv", title_id=world.series,
        release_title=E01, origin="press", now=ISO, episode_ids=world.episodes,
    )  # fmt: skip
    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(), **FAST)

    [listed] = runner.search_releases(TitleKey("tv", 901), 1)

    assert listed.rejections == ()


def test_a_season_with_nothing_aired_cannot_be_downloaded_again_and_no_indexer_is_asked(world):
    store.add_episode(
        world.conn, world.series, 2, 1, air_date_utc=(NOW + timedelta(days=30)).isoformat()
    )
    indexer = _Indexer(PACK)
    runner = world.runner(world.slots(indexer), _Grabber(), **FAST)

    assert runner.can_redownload(TitleKey("tv", 901), 2) is False
    assert indexer.asked == []


def test_a_failed_download_is_replaced_from_what_the_search_found_without_asking_again(world):
    other = "Example.Show.S01.720p.HDTV.x264-OTHER"
    indexer = _Indexer(PACK, other)
    grabber = _Grabber()
    runner = world.runner(world.slots(indexer), grabber, **FAST)
    world.queue()
    assert runner.run_next() == "grabbed"
    asked = len(indexer.asked)
    state.add_blocklist(
        world.conn, "tv", world.series, PACK, ISO, guid=_item(PACK, indexer.id).guid
    )

    assert runner.retry_next(Unit("tv", world.series, 1)) == "grabbed"

    assert [(c.name, origin) for c, origin, _ in grabber.calls] == [
        (PACK, "backlog"),
        (other, "retry"),
    ]
    assert len(indexer.asked) == asked
    assert search_state.waiting_units(world.conn) == set()


def test_a_retry_does_not_take_a_pack_that_also_covers_a_season_that_gave_up(world, monkeypatch):
    # The scene numbers this season-2 episode into season 1, so the season 1 pack holds it.
    store.add_episode(
        world.conn, world.series, 2, 1, scene_season=1, scene_episode=3,
        air_date_utc=(NOW - timedelta(days=3)).isoformat(),
    )  # fmt: skip
    grabber = _Grabber()
    runner = world.runner(world.slots(_Indexer(PACK)), grabber, **FAST)
    unit = Unit("tv", world.series, 1)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    world.queue()
    assert runner.run_next() == "shadow"
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    for _ in range(state.FAILURE_CAP):
        state.record_failure(world.conn, "tv", world.series, ISO, season_number=2)

    assert runner.retry_next(unit, asked=False) == "none_taken"

    assert grabber.calls == []
    assert search_state.waiting_units(world.conn) == {unit}


def test_with_nothing_kept_from_a_search_a_failed_download_queues_a_retry_search(world):
    grabber = _Grabber()
    runner = world.runner(world.slots(_Indexer(PACK)), grabber, **FAST)
    unit = Unit("tv", world.series, 1)

    runner.retry_next(unit, asked=False)

    assert grabber.calls == []
    assert search_state.waiting_units(world.conn) == {unit}


def _another_show(world) -> int:
    profile = world.conn.execute("SELECT profile_id FROM engine_series").fetchone()[0]
    series = store.add_series(
        world.conn, tmdb_id=902, title="Other Show", now=ISO, tvdb_id=4343, profile_id=profile
    )
    store.add_episode(world.conn, series, 1, 1, air_date_utc=(NOW - timedelta(days=3)).isoformat())
    return series


def test_past_the_most_releases_kept_the_oldest_title_retries_by_searching_again(
    world, monkeypatch
):
    other_show = _another_show(world)
    indexer = _Indexer(PACK, "Example.Show.S01.720p.HDTV.x264-OTHER")
    grabber = _Grabber()
    runner = world.runner(world.slots(indexer), grabber, **FAST)
    monkeypatch.setattr(runner_module, "KEPT_HITS", 2)
    world.queue()
    assert runner.run_next() == "grabbed"
    search_state.enqueue(world.conn, Unit("tv", other_show, 1), "backlog", ISO)
    runner.run_next()
    state.add_blocklist(
        world.conn, "tv", world.series, PACK, ISO, guid=_item(PACK, indexer.id).guid
    )
    unit = Unit("tv", world.series, 1)

    assert runner.retry_next(unit, asked=False) == "none_kept"

    assert len(grabber.calls) == 1
    assert search_state.waiting_units(world.conn) == {unit}


def test_releases_kept_six_hours_are_let_go_when_another_title_is_searched(world):
    other_show = _another_show(world)
    clock = [NOW]
    runner = SearchRunner(
        world.slots(_Indexer(PACK)), world.status, _Grabber(), clock=lambda: clock[0], **FAST
    )
    runner.start()
    world.runners.append(runner)
    world.queue()
    runner.run_next()
    clock[0] = NOW + timedelta(hours=6)
    search_state.enqueue(world.conn, Unit("tv", other_show, 1), "backlog", clock[0].isoformat())

    runner.run_next()

    assert list(runner._kept) == [("tv", other_show)]


def _clocked(world, grabber, *names: str):
    """A started runner on a clock that the returned list steps, and its indexer's slots."""
    clock = [NOW]
    indexer = _Indexer(*names)
    runner = SearchRunner(
        world.slots(indexer, daily_query_limit=100),
        world.status,
        grabber,
        clock=lambda: clock[0],
        **FAST,
    )
    runner.start()
    world.runners.append(runner)
    return runner, indexer, clock


def _retry_job(world):
    (job,) = world.conn.execute("SELECT * FROM engine_search_jobs WHERE reason = 'retry'")
    return job


def test_a_failed_press_with_nothing_kept_is_searched_again_at_once_and_once(world):
    grabber = _Grabber()
    runner, _, clock = _clocked(world, grabber, PACK)
    unit = Unit("tv", world.series, 1)
    assert world.finished(runner.press(unit))
    clock[0] = NOW + timedelta(hours=6)
    _failed_download(world, "pressed", asked=True, at=clock[0])

    assert runner.retry_next(unit, asked=False) == "none_kept"

    assert world.finished(_retry_job(world)["id"])
    assert runner.run_next() is None
    assert [origin for _, origin, _ in grabber.calls] == ["press", "retry"]


def test_a_search_a_person_waits_for_may_use_what_is_left_for_presses(world):
    grabber = _Grabber()
    runner, indexer, _ = _clocked(world, grabber, PACK)
    for _ in range(80):
        world.status.record_query(indexer.id)

    runner.retry_next(Unit("tv", world.series, 1))

    assert world.finished(_retry_job(world)["id"])
    assert len(grabber.calls) == 1


def test_a_download_nobody_pressed_for_that_fails_waits_for_the_tick(world):
    grabber = _Grabber()
    runner, _, clock = _clocked(world, grabber, PACK)
    world.queue()
    assert runner.run_next() == "grabbed"
    clock[0] = NOW + timedelta(hours=6)

    runner.retry_next(Unit("tv", world.series, 1), asked=False)

    assert _retry_job(world)["started_at"] is None
    assert runner._running == 0 and not runner._pending


def test_another_copy_of_a_file_already_there_is_still_a_replacement_when_searched_again(world):
    for n, episode in enumerate(world.episodes):
        store.add_episode_file(world.conn, episode, f"e{n}.mkv", ISO, quality_name="WEBDL-1080p")
    grabber = _Grabber()
    runner, _, _ = _clocked(world, grabber, PACK)

    runner.retry_next(Unit("tv", world.series, 1), frozenset(world.episodes))

    assert world.finished(_retry_job(world)["id"])
    assert [(c.name, replacing) for c, _, replacing in grabber.calls] == [(PACK, True)]


def test_results_kept_six_hours_are_let_go_by_a_tick_with_nothing_to_search(world):
    runner, _, clock = _clocked(world, _Grabber(), PACK)
    world.queue()
    runner.run_next()
    clock[0] = NOW + timedelta(hours=6)

    assert runner.run_next() is None

    assert not runner._kept


def _another_copy(world, runner, kept: bool, grabber) -> list[tuple[str, bool]]:
    """Ask for another copy of episode 2's failed download, from kept results or by a queued
    search, and return what was grabbed for it as (name, replacing)."""
    if kept:
        world.queue()
        runner.run_next()
    before = len(grabber.calls)
    runner.retry_next(Unit("tv", world.series, 1), frozenset({world.episodes[1]}))
    # Whatever was queued has run to its end before what was grabbed is read.
    queued = world.conn.execute("SELECT id FROM engine_search_jobs WHERE reason = 'retry'")
    jobs = [job for (job,) in queued]
    assert kept or jobs
    assert all(world.finished(job) for job in jobs)
    return [(c.name, replacing) for c, _, replacing in grabber.calls[before:]]


def _season_files(world, *qualities: str) -> None:
    for n, (episode, quality) in enumerate(zip(world.episodes, qualities, strict=True)):
        store.add_episode_file(world.conn, episode, f"e{n}.mkv", ISO, quality_name=quality)


@pytest.mark.parametrize("kept", [True, False], ids=["kept results", "queued search"])
def test_another_copy_never_replaces_a_file_with_a_worse_one(world, kept):
    _season_files(world, "Bluray-1080p", "WEBDL-720p")
    grabber = _Grabber()
    runner, _, _ = _clocked(world, grabber, E01, E02, "Example.Show.S01.720p.HDTV.x264-GRP")

    assert _another_copy(world, runner, kept, grabber) == []


@pytest.mark.parametrize("kept", [True, False], ids=["kept results", "queued search"])
def test_another_copy_replaces_only_the_episode_whose_download_failed(world, kept):
    _season_files(world, "WEBDL-720p", "WEBDL-720p")
    grabber = _Grabber()
    runner, _, _ = _clocked(
        world,
        grabber,
        "Example.Show.S01E01.720p.WEB-DL.x264-GRP",
        "Example.Show.S01E02.720p.WEB-DL.x264-GRP",
    )

    assert _another_copy(world, runner, kept, grabber) == [
        ("Example.Show.S01E02.720p.WEB-DL.x264-GRP", True)
    ]


@pytest.mark.parametrize("kept", [True, False], ids=["kept results", "queued search"])
@pytest.mark.parametrize(
    ("offered", "file"),
    [
        ("Example.Show.S01E02.720p.WEB-DL.x264-GRP", {"revision_version": 2}),
        ("Example.Show.S01E02.FRENCH.720p.WEB-DL.x264-GRP", {"languages": '["English"]'}),
    ],
    ids=["older revision", "less wanted language"],
)
def test_another_copy_of_the_same_quality_is_never_a_step_down(world, kept, offered, file):
    world.conn.execute("UPDATE engine_quality_profiles SET preferred_language = 'English'")
    world.conn.commit()
    store.add_episode_file(
        world.conn, world.episodes[1], "e.mkv", ISO, quality_name="WEBDL-720p", **file
    )
    grabber = _Grabber()
    runner, _, _ = _clocked(world, grabber, offered)

    assert _another_copy(world, runner, kept, grabber) == []


@pytest.mark.parametrize("kept", [True, False], ids=["kept results", "queued search"])
def test_another_copy_with_a_better_picture_never_gives_up_the_wanted_language(world, kept):
    world.conn.execute("UPDATE engine_quality_profiles SET preferred_language = 'en'")
    world.conn.commit()
    store.add_episode_file(
        world.conn, world.episodes[1], "e.mkv", ISO, quality_name="WEBDL-720p",
        languages='["en"]',
    )  # fmt: skip
    grabber = _Grabber()
    french = "Example.Show.S01E02.FRENCH.1080p.WEB-DL.x264-GRP"
    english = "Example.Show.S01E02.ENGLISH.720p.WEB-DL.x264-GRP"
    runner, _, _ = _clocked(world, grabber, french, english)

    assert _another_copy(world, runner, kept, grabber) == [(english, True)]


@pytest.mark.parametrize(
    ("post", "year", "taken"),
    [
        ("Other.Show.S01E01.1080p.WEB-DL.x264-GRP", 2005, False),
        ("Other.Show.2005.S01E01.1080p.WEB-DL.x264-GRP", 2005, False),
        # The year tells the two apart, as it does in the feed.
        ("Other.Show.2019.S01E01.1080p.WEB-DL.x264-GRP", 2005, True),
        ("Other.Show.2019.S01E01.1080p.WEB-DL.x264-GRP", 2019, False),
        ("Example.Show.S01E01.1080p.WEB-DL.x264-GRP", 2005, True),
    ],
)
def test_a_post_under_a_name_two_shows_have_is_taken_only_where_its_year_tells(
    world, post, year, taken
):
    world.conn.execute("UPDATE engine_series SET year = 2019")
    world.conn.commit()
    store.add_alias(world.conn, "series", world.series, "Other Show", "tmdb")
    # Nothing of it is wanted, so the feed does not look for it.
    store.add_series(world.conn, tmdb_id=950, title="Other Show", now=ISO, year=year)
    grabber = _Grabber()
    world.queue()

    world.runner(world.slots(_Indexer(post)), grabber, **FAST).run_next()

    assert [c.name for c, *_ in grabber.calls] == ([post] if taken else [])


def test_the_show_whose_own_name_another_has_as_an_alias_still_takes_its_posts(world):
    other = store.add_series(world.conn, tmdb_id=950, title="Other Show", now=ISO)
    store.add_alias(world.conn, "series", other, "Example Show", "tmdb")
    grabber = _Grabber()
    world.queue()

    world.runner(world.slots(_Indexer(PACK)), grabber, **FAST).run_next()

    assert [c.name for c, *_ in grabber.calls] == [PACK]


class _BySeason(_Indexer):
    """Answers a season's query with that season's first episode, after ``delay`` or once
    every call by an id has reached ``gate``."""

    def __init__(self, delay: float = 0.0, gate: threading.Barrier | None = None) -> None:
        super().__init__()
        self.delay = delay
        self.gate = gate

    def search(self, kind, *, ids=None, season=None, **_):
        self.asked.append((season, None, True))
        if self.gate is not None and ids:
            self.gate.wait()
        else:
            time.sleep(self.delay)
        return [_item(f"Example.Show.S{season:02d}E01.720p.HDTV.x264-GRP{self.id}", self.id)]


def _seasons(world, count: int) -> None:
    aired = (NOW - timedelta(days=3)).isoformat()
    for season in range(2, count + 1):
        store.add_episode(world.conn, world.series, season, 1, air_date_utc=aired)


def test_a_search_sends_every_query_to_every_indexer_at_once(world):
    _seasons(world, 12)
    gate = threading.Barrier(12 * 5, timeout=3)
    indexers = [_BySeason(gate=gate) for _ in range(5)]
    runner = world.runner(world.slots(*indexers), _Grabber(), per_indexer_s=4.0, deadline_s=5.0)

    listed = runner.search_releases(TitleKey("tv", 901))

    assert len(listed) == 12 * 5


def test_the_most_queries_a_search_may_send_are_all_answered_by_its_deadline(world, monkeypatch):
    _seasons(world, runner_module.MAX_QUERIES)
    calls, at_once = runner_module.MAX_QUERIES * 5, search_module.MAX_CALLS
    # The search reads a clock that moves only once every call that can be out has been sent,
    # so the deadline is judged on how the calls are paced, not on how fast this machine is.
    now = [0.0]

    def answered() -> None:
        now[0] += 10.0

    waves = [
        threading.Barrier(min(at_once, calls - first), action=answered, timeout=5)
        for first in range(0, calls, at_once)
    ]
    arrivals = itertools.count()
    gate = SimpleNamespace(wait=lambda: waves[next(arrivals) // at_once].wait())
    monkeypatch.setattr(search_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    # Every place free, whatever calls other tests have left hanging.
    monkeypatch.setattr(search_module, "_calls", threading.BoundedSemaphore(at_once))
    indexers = [_BySeason(gate=gate) for _ in range(5)]
    slots = world.slots(*indexers)
    # An answer takes 10 s of that clock: the deadline is six of them.
    runner = world.runner(slots, _Grabber(), per_indexer_s=50.0, deadline_s=60.0)

    listed = runner.search_releases(TitleKey("tv", 901))

    assert len(listed) == calls
    assert all(world.status.get(i.id).failure_count == 0 for i in indexers)


def test_a_search_after_the_indexers_are_swapped_asks_only_the_new_ones(world):
    old, new = _Indexer(PACK), _Indexer(PACK)
    slots = world.slots(old, new)
    runner = world.runner(slots[:1], _Grabber(), **FAST)

    runner.set_indexers(slots[1:])
    listed = runner.search_releases(TitleKey("tv", 901), 1)

    assert old.asked == [] and new.asked
    assert [r.indexer for r in listed] == ["Indexer 1"]


def test_asking_for_another_copy_returns_before_the_kept_release_is_fetched(world):
    other = "Example.Show.S01.720p.HDTV.x264-OTHER"
    indexer = _Indexer(PACK, other)
    fetching = threading.Event()
    grabber = _Grabber()
    runner = world.runner(world.slots(indexer), grabber, **FAST)
    world.queue()
    assert runner.run_next() == "grabbed"
    asked = len(indexer.asked)
    state.add_blocklist(
        world.conn, "tv", world.series, PACK, ISO, guid=_item(PACK, indexer.id).guid
    )
    grabber.each = lambda: fetching.wait(5)

    runner.retry_later(Unit("tv", world.series, 1))

    job = _retry_job(world)
    assert job["finished_at"] is None
    fetching.set()
    assert world.finished(job["id"])
    assert world.job(job["id"])["outcome"] == "grabbed"
    assert grabber.calls[-1][0].name == other
    assert len(indexer.asked) == asked


def test_another_copy_with_none_kept_to_take_asks_the_indexers_and_says_so(world):
    indexer = _Indexer(PACK)
    grabber = _Grabber()
    runner = world.runner(world.slots(indexer), grabber, **FAST)
    world.queue()
    assert runner.run_next() == "grabbed"
    asked = len(indexer.asked)
    state.add_blocklist(
        world.conn, "tv", world.series, PACK, ISO, guid=_item(PACK, indexer.id).guid
    )

    runner.retry_later(Unit("tv", world.series, 1))

    job = _retry_job(world)["id"]
    assert world.finished(job)
    assert world.job(job)["outcome"] == "none_taken"
    assert len(indexer.asked) > asked
    assert len(grabber.calls) == 1


BROKEN = "Example.Show.2015.S01E01.1080p.WEB-DL.H.264.AAC-GRP"
SAME = "S01E01.1080p.WEB-DL.H.264.AAC-GRP"
UNPLAYABLE = "the download holds no readable video"


@pytest.mark.parametrize(
    ("blocked", "reason", "offered", "taken"),
    [
        # The same upload under another name; the same size of the next episode is its own.
        (BROKEN, UNPLAYABLE, (SAME, "S01E02.1080p.WEB-DL.H.264.AAC-GRP"), [1]),
        # Another group's, though it ranks below the same upload.
        (BROKEN, UNPLAYABLE, (SAME, "S01E01.720p.HDTV.x264-OTHER"), [1]),
        # The group's own fix of it.
        (BROKEN, UNPLAYABLE, ("S01E01.REPACK.1080p.WEB-DL.H.264.AAC-GRP",), [0]),
        # Articles gone or taken down says nothing against the content: a repost may work.
        (BROKEN, "par FAILURE", (SAME,), [0]),
        # The group's other releases of the episode.
        (
            "Example.Show.S01E01.1080p.WEB-DL.DV.H265-GRP",
            UNPLAYABLE,
            ("S01E01.1080p.WEB-DL.HDR.H265-GRP",),
            [0],
        ),
        (BROKEN, UNPLAYABLE, ("S01E01.1080p.AMZN.WEB-DL.H.264.AAC-GRP",), [0]),
    ],
    ids=["another-episode", "another-group", "repack", "missing-articles", "hdr", "source"],
)
def test_only_the_same_upload_of_unplayable_content_is_not_taken_again(
    world, blocked, reason, offered, taken
):
    names = [f"Example.Show.{name}" for name in offered]
    indexer = _Indexer(*names)
    grabber = _Grabber()
    runner = world.runner(world.slots(indexer), grabber, **FAST)
    state.add_blocklist(
        world.conn, "tv", world.series, blocked, ISO, guid="gone", size_bytes=2 * 1024**3,
        reason=reason,
    )  # fmt: skip
    world.queue()

    runner.run_next()

    assert [c.name for c, _, _ in grabber.calls] == [names[i] for i in taken]


def test_judging_reads_the_blocked_names_once_however_many_releases_it_judges(world):
    indexer = _Indexer(*(f"Example.Show.S01E01.1080p.WEB-DL.x264-G{n}" for n in range(20)))
    runner = world.runner(world.slots(indexer), _Grabber(), **FAST)
    for n in range(10):
        state.add_blocklist(
            world.conn, "tv", world.series, f"{BROKEN}{n}", ISO, guid=f"gone-{n}",
            size_bytes=2 * 1024**3, reason=UNPLAYABLE,
        )  # fmt: skip
    world.queue()
    statements: list[str] = []
    # The runner's own connection on this thread.
    get_db().set_trace_callback(statements.append)

    runner.run_next()

    get_db().set_trace_callback(None)
    read = [s for s in statements if s.startswith("SELECT release_title") and "blocklist" in s]
    assert len(read) == 1


BETTER_E01 = "Example.Show.S01E01.1080p.WEB-DL.x264-GRP"


class _DeadLink(_Indexer):
    """Lists *dead* like the rest, and has no NZB for it."""

    def __init__(self, *names: str, dead: str | None, sizes: dict[str, int]) -> None:
        super().__init__(*names)
        self.dead = dead
        #: The size in GB of the releases that are not the usual 2.
        self.sizes = sizes

    def search(self, kind, **kwargs):
        found = super().search(kind, **kwargs)
        return [
            replace(
                i,
                link=f"{i.link}&name={i.title}",
                size=self.sizes.get(i.title, 2) * 1024**3,
            )
            for i in found
        ]

    def fetch_nzb(self, url: str) -> bytes:
        if url.endswith(f"&name={self.dead}"):
            raise NewznabIndexerError("gone", 410)
        return NZB


def _with_e01_on_disk(
    world, monkeypatch, *offers: str, free_gb: int = 1, dead: str | None = None, sizes=None
):
    """A runner that sends real grabs: E01 on file, E02 missing, on a disk with 500 GB free of
    which eviction keeps all but *free_gb* less 20."""
    store.add_episode_file(world.conn, world.episodes[0], "e01.mkv", ISO, quality_name="HDTV-720p")
    root = store.add_root_folder(world.conn, "tv", "/media/tv", ISO)
    world.conn.execute("UPDATE engine_series SET root_folder_id = ?, path = 'show'", (root,))
    world.conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('eviction_mode', 'on', ?),"
        " ('keep_free_gb', ?, ?)",
        (ISO, str(520 - free_gb), ISO),
    )
    world.conn.commit()
    disk = LibraryDisk("/media/tv", ("1",), ("/media/tv",), 1000 * 1024**3, 500 * 1024**3, True)
    monkeypatch.setattr(allowance, "library_disks", lambda conn: [disk])
    monkeypatch.setattr(unwritten, "library_disks", lambda conn: {"/media/tv": "/media/tv"})
    monkeypatch.setattr(unwritten, "free_on", lambda path: 500 * 1024**3)
    slots = world.slots(_DeadLink(*offers, dead=dead, sizes=sizes or {}))
    client = _Client()
    pacer = HostPacer(clock=lambda: 0.0, sleep=lambda _s: None)
    grabber = Grabber(
        client, {s.id: s for s in slots}, world.status, pacer=pacer, clock=lambda: NOW
    )
    return world.runner(slots, grabber, **FAST), client


def _sent(client: _Client) -> dict[str, int]:
    """Each release sent, with its priority in the client."""
    return {name: priority for name, _, priority in client.adds}


@pytest.mark.parametrize(("free_gb", "sent"), [(1, {E02: 100}), (500, {BETTER_E01: -50, E02: 100})])
def test_a_press_for_a_missing_episode_asks_for_no_upgrade_of_the_others(
    world, monkeypatch, free_gb, sent
):
    runner, client = _with_e01_on_disk(world, monkeypatch, BETTER_E01, E02, free_gb=free_gb)
    world.queue("press")

    runner.run_next()

    assert _sent(client) == sent


def test_fetching_again_a_failed_episode_a_person_asked_for_asks_for_no_upgrade(world, monkeypatch):
    runner, client = _with_e01_on_disk(world, monkeypatch, BETTER_E01, E02)
    failed = state.begin_grab(
        world.conn, tracking_id="pressed", kind="tv", title_id=world.series, release_title=E02,
        origin="press", now=ISO, episode_ids=[world.episodes[1]], asked=1,
    )  # fmt: skip
    state.set_grab_state(world.conn, failed, "failed", ISO)
    world.queue("retry")

    runner.run_next()

    assert list(_sent(client)) == [E02]


@pytest.mark.parametrize("kept", [False, True], ids=["bad", "kept as only a part"])
def test_the_next_try_at_a_better_copy_a_person_asked_for_is_still_theirs(world, monkeypatch, kept):
    runner, client = _with_e01_on_disk(world, monkeypatch, BETTER_E01)
    failed = state.begin_grab(
        world.conn, tracking_id="pressed", kind="tv", title_id=world.series, release_title=E01,
        origin="upgrade", now=ISO, episode_ids=[world.episodes[0]], asked=1,
    )  # fmt: skip
    state.set_grab_state(world.conn, failed, "failed", ISO)
    if kept:
        state.hold_failed_grab(world.conn, failed, ISO, error=not_placed_reason(1))
    world.queue("retry")

    runner.run_next()

    assert list(_sent(client)) == [BETTER_E01]


HALF = "the download holds nothing to import"


def _ends_as_a_part(world, runner, *, held: bool = True) -> bool:
    """The last grab turns out to be only a part, and the next release is asked for; False where
    none is on its way."""
    grab = world.conn.execute("SELECT * FROM engine_grabs ORDER BY id DESC LIMIT 1").fetchone()
    if grab["state"] != "queued":
        return False
    failures.release_failed(
        world.conn, grab["id"], HALF, now=ISO,
        next_release=lambda unit: runner.retry_next(unit, asked=False),
    )  # fmt: skip
    if held:
        assert state.hold_failed_grab(world.conn, grab["id"], ISO, error=not_placed_reason(1))
    waiting = "SELECT id FROM engine_search_jobs ORDER BY id DESC LIMIT 1"
    if (job := world.conn.execute(waiting).fetchone()) is not None:
        assert world.finished(job[0])
    return True


@pytest.mark.parametrize("held", [True, False], ids=["held", "not held yet"])
def test_another_copy_stops_after_three_are_kept_as_parts_until_a_person_asks_again(
    world, monkeypatch, held
):
    offers = [f"Example.Show.S01E01.1080p.WEB-DL.x264-GRP{n}" for n in range(9)]
    runner, client = _with_e01_on_disk(world, monkeypatch, *offers)
    unit, e01 = Unit("tv", world.series, 1), world.episodes[0]
    refused = state.begin_grab(
        world.conn, tracking_id="refused", kind="tv", title_id=world.series, release_title=E01,
        origin="upgrade", now=ISO, episode_ids=[e01],
    )  # fmt: skip
    state.cancel_grab(world.conn, refused, ISO, error=state.TRIED_ANOTHER)

    runner.retry_next(unit, frozenset({e01}))
    assert world.finished(
        world.conn.execute("SELECT MAX(id) FROM engine_search_jobs").fetchone()[0]
    )
    while len(client.adds) < len(offers) and _ends_as_a_part(world, runner, held=held):
        pass

    assert len(client.adds) == 3
    # What the list's row of a finished try for a better copy is told from.
    assert [r["tmdb_id"] for r in state.replacements_asked_again(world.conn, ISO)] == [901]
    assert search_state.other_copy(world.conn, "tv", 901) == "none_taken"

    # A release a person picks starts it again.
    pick = next(
        found for found in runner.search_releases(TitleKey("tv", 901), 1, 1)
        if found.name not in _sent(client)
    )  # fmt: skip
    verdict, ctx = runner.verdict_for(pick, replace_existing=True)
    runner._grabber.grab(verdict, ctx, origin="press", replace_existing=True)
    while len(client.adds) < len(offers) and _ends_as_a_part(world, runner, held=held):
        pass
    assert len(client.adds) == 6


@pytest.mark.parametrize(
    ("offer", "sent"),
    [
        ("Example.Show.S01E02.1080p.WEB-DL.x264-GRP{}", state.FAILURE_CAP),
        # Each would also take the place of the first episode's file.
        ("Example.Show.S01.1080p.WEB-DL.x264-GRP{}", 3),
    ],
    ids=["episode", "pack"],
)
def test_a_missing_episode_a_person_asked_for_is_not_fetched_in_parts_without_end(
    world, monkeypatch, offer, sent
):
    offers = [offer.format(n) for n in range(12)]
    runner, client = _with_e01_on_disk(world, monkeypatch, *offers)

    assert world.finished(runner.press(Unit("tv", world.series, 1)))
    while len(client.adds) < len(offers) and _ends_as_a_part(world, runner):
        pass

    assert len(client.adds) == sent


def test_another_copy_cut_off_by_a_restart_is_still_the_persons(world, monkeypatch):
    runner, client = _with_e01_on_disk(world, monkeypatch, BETTER_E01)
    refused = state.begin_grab(
        world.conn, tracking_id="refused", kind="tv", title_id=world.series, release_title=E01,
        origin="upgrade", now=ISO, episode_ids=[world.episodes[0]],
    )  # fmt: skip
    state.cancel_grab(world.conn, refused, ISO, error=state.TRIED_ANOTHER)
    world.queue("retry")

    runner.run_next()

    assert list(_sent(client)) == [BETTER_E01]


@pytest.mark.parametrize(
    ("offers", "failed_copies", "sent"),
    [
        ((PACK, E02), 0, [E02]),
        # Nothing else brings the missing episode, so the full disk does not hold the pack.
        ((PACK,), 0, [PACK]),
        ((PACK,), 3, []),
    ],
)
def test_a_pack_that_also_replaces_is_held_like_any_upgrade_while_the_episode_comes_alone(
    world, monkeypatch, offers, failed_copies, sent
):
    runner, client = _with_e01_on_disk(world, monkeypatch, *offers)
    for n in range(failed_copies):
        grab = state.begin_grab(
            world.conn, tracking_id=f"copy-{n}", kind="tv", title_id=world.series,
            release_title=PACK, origin="upgrade", now=ISO, episode_ids=world.episodes,
            client_job_id=str(n),
        )  # fmt: skip
        state.set_grab_state(world.conn, grab, "failed", ISO)
    world.queue()

    runner.run_next()

    assert list(_sent(client)) == sent


@pytest.mark.parametrize(("offers", "sent"), [((PACK, E02), [E02]), ((PACK,), [PACK])])
def test_a_press_for_a_missing_episode_takes_a_pack_with_others_only_for_want_of_it_alone(
    world, monkeypatch, offers, sent
):
    runner, client = _with_e01_on_disk(world, monkeypatch, *offers)
    world.queue("press")

    runner.run_next()

    assert list(_sent(client)) == sent


@pytest.mark.parametrize(
    ("offers", "waits"),
    [((PACK, BETTER_E01, E02), [2]), ((PACK, BETTER_E01), [80]), ((BETTER_E01,), [])],
)
def test_room_is_waited_for_by_what_brings_something_missing_alone(
    world, monkeypatch, offers, waits
):
    runner, client = _with_e01_on_disk(world, monkeypatch, *offers, sizes={PACK: 80})
    monkeypatch.setattr(unwritten, "free_on", lambda path: 1024**3)
    world.queue("press")

    assert runner.run_next() == "no_space"

    found = wishes.waiting(world.conn, NOW)
    assert [w.size // 1024**3 for w in found] == waits and client.adds == []
    assert {w.reason for w in found} <= {"press"}
    assert wishes.waiting(world.conn, NOW + wishes.KEPT) == []
    # Fetched otherwise since: nothing waits any more.
    store.add_episode_file(world.conn, world.episodes[1], "e02.mkv", ISO)
    assert wishes.waiting(world.conn, NOW) == []


def test_a_pack_that_replaces_is_taken_when_the_missing_episode_alone_has_no_nzb(
    world, monkeypatch
):
    runner, client = _with_e01_on_disk(world, monkeypatch, PACK, E02, dead=E02)
    world.queue()

    assert runner.run_next() == "grabbed"

    assert list(_sent(client)) == [PACK]


def test_fetching_again_a_failed_pack_a_person_asked_for_upgrades_nothing_on_file(
    world, monkeypatch
):
    runner, client = _with_e01_on_disk(world, monkeypatch, BETTER_E01, E02)
    failed = state.begin_grab(
        world.conn, tracking_id="pressed", kind="tv", title_id=world.series, release_title=PACK,
        origin="upgrade", now=ISO, episode_ids=world.episodes, asked=1,
    )  # fmt: skip
    state.set_grab_state(world.conn, failed, "failed", ISO)
    world.queue("retry")

    runner.run_next()

    assert list(_sent(client)) == [E02]


@pytest.mark.parametrize("restarted", [False, True])
def test_the_rest_of_a_press_cut_short_takes_no_old_failed_swap_for_asked(
    world, monkeypatch, restarted
):
    # No worker starts the rest of the press beside what is claimed here.
    monkeypatch.setattr(runner_module, "JOB_WORKERS", 0)
    store.add_episode_file(world.conn, world.episodes[0], "e01.mkv", ISO, quality_name="HDTV-720p")
    swap = state.begin_grab(
        world.conn, tracking_id="swap", kind="tv", title_id=world.series, release_title=E01,
        origin="upgrade", now=ISO, episode_ids=[world.episodes[0]], asked=1,
    )  # fmt: skip
    state.set_grab_state(world.conn, swap, "failed", ISO)
    now = [NOW]

    def spend() -> None:
        now[0] += timedelta(seconds=runner_module.GRAB_BUDGET_S)

    grabber = _Grabber(each=spend)
    slots = world.slots(_Indexer(BETTER_E01, E02))
    runner = SearchRunner(slots, world.status, grabber, clock=lambda: now[0], **FAST)
    runner.start()
    world.runners.append(runner)

    world.queue("press")
    runner.run_next()
    pressed = len(grabber.calls)
    if restarted:
        # The press sent something, as the stand-in does not record.
        state.begin_grab(
            world.conn, tracking_id="sent", kind="tv", title_id=world.series, release_title=E02,
            origin="press", now=(NOW + timedelta(seconds=1)).isoformat(),
            episode_ids=[world.episodes[1]],
        )  # fmt: skip
        runner = SearchRunner(slots, world.status, grabber, clock=lambda: now[0], **FAST)
        runner.start()
        world.runners.append(runner)

    runner.run_next()

    later = zip(grabber.calls[pressed:], grabber.asked[pressed:], strict=True)
    assert [asked for (c, _, _), asked in later if c.name == BETTER_E01] == [False]


@pytest.mark.parametrize(
    ("offers", "free_gb", "dead", "sent"),
    [
        # An upgrade sent first would shut out the one release with the missing episode.
        ((PACK, BETTER_E01), 40, None, [PACK]),
        ((PACK, BETTER_E01, E02), 40, None, [E02, BETTER_E01]),
        # The pack cannot be had after all: the upgrade that waited for it is held as before.
        ((PACK, BETTER_E01), 1, PACK, []),
    ],
)
def test_an_upgrade_waits_for_a_held_pack_that_may_be_the_only_way(
    world, monkeypatch, offers, free_gb, dead, sent
):
    runner, client = _with_e01_on_disk(
        world, monkeypatch, *offers, free_gb=free_gb, dead=dead, sizes={PACK: 80, BETTER_E01: 7}
    )
    world.queue()

    runner.run_next()

    assert sorted(_sent(client)) == sorted(sent)


def test_a_copy_check_leaves_the_last_fifth_of_the_daily_queries_for_presses(world):
    indexer = _Indexer(PACK)
    slots = world.slots(indexer, daily_query_limit=10)
    for _ in range(8):
        world.status.record_query(indexer.id)
    runner = world.runner(slots, _Grabber(), **FAST)

    with pytest.raises(EngineUnavailable):
        runner.can_redownload(TitleKey("tv", 901), 1)
    assert indexer.asked == []
    assert runner.search_releases(TitleKey("tv", 901), 1)


@pytest.mark.parametrize(
    ("origin", "stored", "asked"),
    # another copy a person asked for is stored as an upgrade
    [("press", 0, True), ("upgrade", 1, True), ("backlog", 0, False)],
)
def test_a_copy_check_may_use_the_whole_limit_while_a_person_waits_for_a_download(
    world, origin, stored, asked
):
    indexer = _Indexer(PACK)
    slots = world.slots(indexer, daily_query_limit=10)
    for _ in range(8):
        world.status.record_query(indexer.id)
    state.begin_grab(
        world.conn, tracking_id="track-1", kind="tv", title_id=world.series,
        release_title=E01, origin=origin, now=ISO, episode_ids=world.episodes[:1], asked=stored,
    )  # fmt: skip
    runner = world.runner(slots, _Grabber(), **FAST)

    if asked:
        assert runner.can_redownload(TitleKey("tv", 901), 1) is True
    else:
        with pytest.raises(EngineUnavailable):
            runner.can_redownload(TitleKey("tv", 901), 1)
        assert indexer.asked == []


def test_a_used_up_daily_limit_is_said_to_whoever_pressed(world):
    indexer = _Indexer(PACK)
    slots = world.slots(indexer, daily_query_limit=10)
    runner = world.runner(slots, _Grabber(), **FAST)
    for _ in range(10):
        world.status.record_query(indexer.id)

    job = world.queue("press")
    assert runner.run_next() == "daily_limit"
    assert world.job(job)["outcome"] == "daily_limit"
    with pytest.raises(EngineUnavailable, match="daily limit"):
        runner.search_releases(TitleKey("tv", 901), 1)
    assert indexer.asked == []


@pytest.mark.parametrize("reason", ["backlog", "press"])
def test_a_search_for_a_library_whose_disk_is_away_waits_and_runs_once_it_is_back(
    world, tmp_path, reason
):
    library = tmp_path / "tv"
    (library / ".mediaman-incoming").mkdir(parents=True)
    root = store.add_root_folder(world.conn, "tv", str(library), ISO)
    store.set_title_path(world.conn, "series", world.series, root, "Example Show")
    insert_media_item(world.conn, id="t", file_path=f"{library}/Example Show/s01e03.mkv")
    indexer, grabber = _Indexer(PACK), _Grabber()
    runner = world.runner(world.slots(indexer), grabber, **FAST)
    job = world.queue(reason)

    assert (runner.run_job(job), runner.run_next()) == (None, None)
    assert indexer.asked == [] and world.job(job)["finished_at"] is None

    (library / "Example Show").mkdir()
    assert runner.run_next() == "grabbed"


def test_a_try_for_another_copy_whose_librarys_disk_went_says_so_and_not_that_nzbget_is_busy(world):
    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(away=(PACK,)), **FAST)
    world.queue("retry")

    assert runner.run_next() == "library_away"


@pytest.mark.parametrize(
    "missing",
    [
        ("engine_indexers",),
        ("engine_download_clients",),
        ("engine_indexers", "engine_download_clients"),
    ],
)
def test_a_search_waits_unused_until_there_is_an_indexer_and_a_download_client(world, missing):
    indexer = _Indexer(PACK)
    slots = world.slots(indexer)
    for table in missing:
        world.conn.execute(f"UPDATE {table} SET enabled = 0")
    world.conn.commit()
    before = set(threading.enumerate())

    job = world.runner(slots, _Grabber(), **FAST).press(Unit("tv", world.series, 1))

    assert set(threading.enumerate()) <= before  # nothing was started at once
    restarted = world.runner(slots, _Grabber(), **FAST)
    assert restarted.run_next() is None
    assert world.job(job)["started_at"] is None
    assert indexer.asked == []

    for table in missing:
        world.conn.execute(f"UPDATE {table} SET enabled = 1")
    world.conn.commit()
    assert restarted.run_next() == "grabbed"


def test_a_trial_run_searches_with_no_download_client(world, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    world.conn.execute("DELETE FROM engine_download_clients")
    world.conn.commit()
    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(), **FAST)
    world.queue()

    assert runner.run_next() == "shadow"


@pytest.mark.parametrize(
    ("posted", "asked"),
    [
        (2014, ["Example Film 2014"]),
        (2015, ["Example Film 2014", "Example Film"]),
    ],
    ids=["under its own year", "a year off"],
)
def test_a_film_is_asked_for_without_its_year_only_when_the_year_found_nothing(
    world, posted, asked
):
    name = f"Example.Film.{posted}.1080p.BluRay.x264-GRP"

    class _YearWords(_Indexer):
        def search(self, kind, *, query=None, **kwargs):
            self.asked.append(query)
            found = query.rsplit(" ", 1)[-1] == str(posted) or query == "Example Film"
            return [_item(name, self.id)] if found else []

    profile = world.conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES ('Example Film HD', 'movie', 'HDTV-720p', 'Bluray-1080p',"
        " 'Bluray-1080p')"
    ).lastrowid
    movie = store.add_movie(
        world.conn,
        tmdb_id=902,
        title="Example Film",
        now=ISO,
        year=2014,
        profile_id=profile,
    )
    world.conn.execute("UPDATE engine_movies SET release_years = '2014,2015'")
    world.conn.commit()
    indexer, grabber = _YearWords(), _Grabber()
    runner = world.runner(world.slots(indexer), grabber, **FAST)

    runner.run_job(search_state.enqueue(world.conn, Unit("movie", movie), "backlog", ISO))

    assert indexer.asked == asked
    assert [c.name for c, *_ in grabber.calls] == [name]


class _Words(_Indexer):
    """Answers a text query with the releases listed for its words; has no NZB for those in
    *dead*, and fails a query in *down*."""

    def __init__(self, listing: dict[str, tuple[str, ...]], *, dead=(), down=()) -> None:
        super().__init__()
        self.listing, self.dead, self.down = listing, dead, down

    def search(self, kind, *, query=None, **_):
        self.asked.append(query)
        if query in self.down:
            raise NewznabIndexerError("the indexer is down")
        found = [_item(name, self.id) for name in self.listing.get(query, ())]
        return [replace(i, link=f"{i.link}&name={i.title}") for i in found]

    def fetch_nzb(self, url: str) -> bytes:
        if url.rsplit("name=", 1)[1] in self.dead:
            raise NewznabIndexerError("gone", 404)
        return NZB


def _film(world, tmdb_id: int, title: str, released: str | None = None) -> Unit:
    profile = world.conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES (?, 'movie', 'HDTV-720p', 'Bluray-1080p', 'Bluray-1080p')",
        (f"Profile of {title}",),
    ).lastrowid
    movie = store.add_movie(
        world.conn, tmdb_id=tmdb_id, title=title, now=ISO, year=2014, profile_id=profile
    )
    world.conn.execute("UPDATE engine_movies SET release_years = ? WHERE id = ?", (released, movie))
    world.conn.commit()
    return Unit("movie", movie)


def test_a_films_dead_releases_leave_the_next_to_that_press_and_the_indexer_to_others(world):
    dead = tuple(f"Example.Film.2014.1080p.BluRay.x264-{group}" for group in ("AAA", "BBB", "CCC"))
    alive, others = "Example.Film.2014.1080p.WEB-DL.x264-DDD", "Other.Film.2014.1080p.WEB-DL-GRP"
    indexer = _Words({"Example Film 2014": (*dead, alive), "Other Film 2014": (others,)}, dead=dead)
    slots = world.slots(indexer)
    client = _Client()
    pacer = HostPacer(clock=lambda: 0.0, sleep=lambda _s: None)
    grabber = Grabber(
        client, {s.id: s for s in slots}, world.status, pacer=pacer, clock=lambda: NOW
    )
    runner = world.runner(slots, grabber, **FAST)
    film, other = _film(world, 902, "Example Film"), _film(world, 903, "Other Film")

    for unit in (film, other):
        runner.run_job(search_state.enqueue(world.conn, unit, "press", ISO))

    assert [name for name, *_ in client.adds] == [alive, others]


def test_the_release_list_finds_a_film_posted_a_year_off_as_a_search_does(world):
    name = "Example.Film.2015.1080p.BluRay.x264-GRP"
    runner = world.runner(world.slots(_Words({"Example Film": (name,)})), _Grabber(), **FAST)
    _film(world, 902, "Example Film", released="2014,2015")

    listed = runner.search_releases(TitleKey("movie", 902))

    assert [r.name for r in listed] == [name]


def test_a_film_whose_second_ask_fails_is_not_said_to_have_nothing(world):
    indexer = _Words({}, down=("Example Film",))
    runner = world.runner(world.slots(indexer), _Grabber(), **FAST)
    film = _film(world, 902, "Example Film", released="2014,2015")

    job = search_state.enqueue(world.conn, film, "backlog", ISO)

    assert runner.run_job(job) == "unavailable"


BATCH = "[GRP] Example Show (01-02) [Batch][WEB-DL 1080p]"
CAM = "Example.Show.S01E01.HDCAM.x264-GRP"


def _offering_scrambled(world, *offers):
    """A search of *offers*, whose every NZB lists videos under scrambled names."""

    class _Scrambled(_Indexer):
        def fetch_nzb(self, url: str) -> bytes:
            return scrambled_nzb(*(f"{name}.mkv" for name in HASHES))

    world.conn.execute("UPDATE engine_series SET series_type = 'anime'")
    world.conn.execute("UPDATE engine_episodes SET absolute_number = episode_number")
    world.conn.commit()
    slots = world.slots(_Scrambled(*offers))
    pacer = HostPacer(clock=lambda: 0.0, sleep=lambda _s: None)
    grabber = Grabber(
        _Client(), {s.id: s for s in slots}, world.status, pacer=pacer, clock=lambda: NOW
    )
    runner = world.runner(slots, grabber, **FAST)

    def search() -> str:
        world.queue()
        return runner.run_next()

    return search


@pytest.mark.parametrize(
    ("offers", "ends"),
    [
        ([PACK], search_state.UNNAMED_PACKS),
        ([BATCH], search_state.UNNAMED_PACKS),  # names no season
        ([PACK, CAM], "none_taken"),
        ([PACK, "Another.Show.S01E01.1080p.WEB-DL.x264-GRP"], search_state.UNNAMED_PACKS),
    ],
    ids=["pack", "batch", "another release too", "another show's too"],
)
def test_a_search_says_when_all_it_found_are_packs_whose_videos_say_no_episode(world, offers, ends):
    search = _offering_scrambled(world, *offers)
    # The second search finds them on the blocklist.
    assert (search(), search()) == ("grab_failed" if ends == "none_taken" else ends, ends)


def test_a_search_leaves_a_pack_held_for_its_videos_names_to_be_told_of_by_itself(world):
    search = _offering_scrambled(world, PACK)
    assert search() == search_state.UNNAMED_PACKS
    world.conn.execute("UPDATE engine_grabs SET state = 'held'")
    world.conn.commit()
    assert search() == "none_taken"


@pytest.mark.parametrize("held", [False, True], ids=["not sent", "held for the first"])
def test_the_second_show_of_a_name_is_told_too_that_only_such_packs_were_found(world, held):
    search = _offering_scrambled(world, PACK)
    assert search() == search_state.UNNAMED_PACKS
    if held:
        world.conn.execute("UPDATE engine_grabs SET state = 'held'")
    world.series = store.add_series(
        world.conn, tmdb_id=902, title="Example Show", now=ISO, tvdb_id=4343,
        profile_id=world.conn.execute("SELECT profile_id FROM engine_series").fetchone()[0],
    )  # fmt: skip
    aired = (NOW - timedelta(days=3)).isoformat()
    store.add_episode(world.conn, world.series, 1, 1, air_date_utc=aired)
    world.conn.commit()
    assert search() == search_state.UNNAMED_PACKS


def test_a_pack_blocked_as_the_same_post_under_another_guid_is_told_of(world):
    search = _offering_scrambled(world, PACK)
    search()
    world.conn.execute("UPDATE engine_blocklist SET guid = 'another'")
    world.conn.commit()
    assert search() == search_state.UNNAMED_PACKS


def test_a_pack_not_sent_is_told_of_beside_one_kept_out_as_enough_are_held(world):
    packs = [PACK.replace("GRP", f"GRP{n}") for n in range(4)]
    search = _offering_scrambled(world, *packs)
    search()
    for name in packs[:2]:
        world.conn.execute(
            "UPDATE engine_grabs SET state = 'held' WHERE release_title = ?", (name,)
        )
    world.conn.execute(
        "INSERT INTO engine_grab_items (grab_id, episode_id, active)"
        " SELECT id, ?, 0 FROM engine_grabs WHERE state = 'held'",
        (world.episodes[0],),
    )
    world.conn.execute("DELETE FROM engine_blocklist WHERE release_title = ?", (packs[3],))
    world.conn.commit()
    assert search() == search_state.UNNAMED_PACKS


def test_a_post_that_cannot_be_judged_does_not_cost_the_search_the_others(world):
    class _OneBad(_Indexer):
        def search(self, *args, **kwargs):
            bad, good = super().search(*args, **kwargs)
            unconvertible = datetime.max.replace(tzinfo=timezone(-timedelta(hours=14)))
            return [replace(bad, pubdate=unconvertible), good]

    runner = world.runner(world.slots(_OneBad(E01, E02)), _Grabber())

    listed = runner.search_releases(TitleKey("tv", 901), 1)

    assert [r.name for r in listed] == [E02]


def _grabbing(world, indexer, before_send) -> tuple[SearchRunner, _Client]:
    """A runner with the real grabber, where *before_send* happens between a search's decision
    and its download being sent."""

    class _Late(Grabber):
        def grab(self, *args, **kwargs):
            before_send()
            return super().grab(*args, **kwargs)

    slots, client = world.slots(indexer), _Client()
    pacer = HostPacer(clock=lambda: 0.0, sleep=lambda _s: None)
    grabber = _Late(client, {s.id: s for s in slots}, world.status, pacer=pacer, clock=lambda: NOW)
    return world.runner(slots, grabber, **FAST), client


@pytest.mark.parametrize("reason", ["press", "backlog"])
def test_a_file_recorded_once_a_search_has_decided_is_not_replaced(world, reason):
    def record():
        if world.conn.execute("SELECT 1 FROM engine_episode_files").fetchone() is None:
            store.add_episode_file(world.conn, world.episodes[0], "own.mkv", ISO)

    runner, client = _grabbing(world, _Indexer(PACK, E01, E02), record)
    runner.run_job(world.queue(reason))

    assert [name for name, *_ in client.adds] == [E02]


def test_an_episode_no_longer_wanted_once_a_search_has_decided_is_not_sent(world):
    def unwant():
        store.set_episodes_monitored(world.conn, [world.episodes[0]], False)

    runner, client = _grabbing(world, _Indexer(E01, E02), unwant)
    runner.run_job(world.queue())

    assert [name for name, *_ in client.adds] == [E02]


def test_another_copy_a_person_wants_is_sent_in_the_place_of_the_file_there(world):
    for n, episode in enumerate(world.episodes):
        store.add_episode_file(world.conn, episode, f"e{n}.mkv", ISO, quality_name="WEBDL-1080p")
    runner, client = _grabbing(world, _Indexer(PACK), lambda: None)
    runner.search_releases(TitleKey("tv", 901), 1)

    assert runner.retry_next(Unit("tv", world.series, 1), frozenset(world.episodes)) == "grabbed"
    assert [name for name, *_ in client.adds] == [PACK]


def test_a_search_for_another_copy_a_person_asked_for_is_waited_for_until_it_has_run(
    world, monkeypatch
):
    runner = world.runner(world.slots(_Indexer(PACK)), _Grabber(), **FAST)
    # Held before it runs: once it does, nobody waits for it any longer.
    release, run = threading.Event(), runner._run
    monkeypatch.setattr(runner, "_run", lambda *args: release.wait(10) and run(*args))

    runner.retry_later(Unit("tv", world.series, 1))
    (job,) = runner.waited_for()

    assert world.job(job)["reason"] == "retry"
    release.set()
