"""How often each indexer is asked over a quiet day: the feed polls, the searches for what is
missing or could be better, and nothing more for a restart."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta

from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import ticker
from mediaman.domain.engine.live.config import DbStatusStore
from mediaman.domain.engine.search import rss
from mediaman.domain.engine.search.runner import SearchRunner

START = datetime(2026, 3, 1, tzinfo=UTC)
STEP = timedelta(minutes=5)
INDEXERS = 5
RESTART_HOURS = (3, 7, 11, 15, 19)


class _Indexer:
    """An empty feed and searches that find nothing, counted."""

    def __init__(self, asked: Counter, n: int) -> None:
        self.asked, self.n = asked, n

    def search(self, kind, **_):
        self.asked[self.n] += 1
        return []

    def rss(self, categories=None, *, limit=100, offset=0):
        self.asked[self.n] += 1
        return []


def _library(conn) -> None:
    """Nine films waiting, three of them a month from release, and forty that could be had in
    better quality."""
    profile = conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES ('Example', 'movie', 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p')"
    ).lastrowid
    for n in range(49):
        movie = store.add_movie(
            conn, tmdb_id=700 + n, title=f"Example Film {n}", now=START.isoformat(),
            profile_id=profile,
        )  # fmt: skip
        if n >= 9:
            store.add_movie_file(
                conn, movie, f"film-{n}.mkv", START.isoformat(), quality_name="HDTV-720p"
            )
            continue
        out = START + timedelta(days=30 if n < 3 else -400)
        conn.execute(
            "UPDATE engine_movies SET release_date = ? WHERE id = ?", (out.isoformat(), movie)
        )
        conn.commit()
        for days in range(12, 0, -1):
            when = START - timedelta(days=days) + timedelta(hours=n)
            job = search_state.enqueue(conn, Unit("movie", movie), "backlog", when.isoformat())
            conn.execute(
                "UPDATE engine_search_jobs SET started_at = created_at, finished_at = created_at"
                " WHERE id = ?",
                (job,),
            )
            conn.commit()


def test_a_quiet_day_asks_each_indexer_little(conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    _library(conn)
    asked: Counter = Counter()
    clock = [START]
    slots = {}
    for n in range(INDEXERS):
        slot_id = conn.execute(
            "INSERT INTO engine_indexers (name, base_url, api_key, added_at) VALUES (?, ?, 'x', ?)",
            (f"indexer-{n}", f"https://indexer-{n}.example.invalid", START.isoformat()),
        ).lastrowid
        slots[slot_id] = IndexerSlot(id=slot_id, name=f"Indexer {n}", client=_Indexer(asked, n))
    conn.commit()

    def start():
        status = IndexerStatusService(DbStatusStore(lambda: conn), clock=lambda: clock[0])
        runner = SearchRunner(
            list(slots.values()), status, None, connect=lambda: conn, clock=lambda: clock[0]
        )
        runner.start()
        feeds = rss.RssLoop(slots, status, None, connect=lambda: conn, clock=lambda: clock[0])
        return runner, feeds, clock[0]

    runner, feeds, started = start()
    restarts = {START + timedelta(hours=h) for h in RESTART_HOURS}
    for n in range(timedelta(days=1) // STEP):
        clock[0] = START + n * STEP
        if clock[0] in restarts:
            runner.stop()
            runner, feeds, started = start()
        ticker.queue_due(conn, clock[0])
        ticker.search_tick(conn, runner, clock[0])
        since = clock[0] - started
        if since and since % timedelta(minutes=rss.DEFAULT_INTERVAL_MINUTES) == timedelta(0):
            feeds.poll()
    runner.stop()

    # A feed poll each quarter hour, one look for better quality an hour, and one search a day
    # for each film that is out; those not out yet wait.
    assert sorted(asked) == list(range(INDEXERS))
    assert max(asked.values()) <= 96 + 24 + 6
