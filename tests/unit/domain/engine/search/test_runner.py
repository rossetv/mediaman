"""The fast path: a press is searched on every indexer at once, judged, ranked, kept and
grabbed within the deadline, and the looks that grab nothing answer only while the engine is on."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import EngineUnavailable, RejectionKind, ReleaseGone, TitleKey
from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.indexers.newznab import NewznabIndexerError, NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService, InMemoryStatusStore
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.search.runner import SearchRunner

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
        attrs={},
    )


class _Grabber:
    def __init__(self, *gone: str) -> None:
        self.gone = set(gone)
        self.calls: list = []

    def grab(self, verdict, ctx, *, origin, replace_existing=False, requested_by=None):
        self.calls.append((verdict.candidate, origin, replace_existing))
        if verdict.candidate.name in self.gone:
            raise ReleaseGone("no longer offered")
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

    def queue(self, reason: str = "backlog") -> int:
        return search_state.enqueue(self.conn, Unit("tv", self.series, 1), reason, ISO)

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
        for _ in range(200):
            if world.job(job)["finished_at"] is not None:
                break
            time.sleep(0.05)
    finally:
        hang.set()

    assert appended
    assert took < 15
    assert client.adds == [(PACK, "mm-tv", 100)]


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


def test_an_upgrade_of_files_already_there_is_grabbed_as_a_replacement(world):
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


def test_a_search_nobody_pressed_for_leaves_a_fifth_of_the_daily_queries_for_presses(world):
    indexer = _Indexer(PACK)
    slots = world.slots(indexer, daily_query_limit=10)
    for _ in range(8):
        world.status.record_query(indexer.id)
    runner = world.runner(slots, _Grabber(), **FAST)

    world.queue("backlog")
    assert runner.run_next() == "unavailable"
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
