"""The RSS poll: new posts are matched to what is wanted, judged and grabbed once, the cursor
stops a post being read twice, a lost stretch of the feed sends its units to a search, and an
indexer is asked for no more than its share of the day."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import ReleaseGone
from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.indexers.newznab import NewznabIndexerError, NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService, InMemoryStatusStore
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.search import rss
from mediaman.domain.engine.search.rss import PAGE_SIZE, RssLoop, clamp_interval

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
ISO = NOW.isoformat()
KEY = "not-a-real-key-4242"
NZB = b"<nzb>example</nzb>"
E01 = "Example.Show.S01E01.1080p.WEB-DL.x264-GRP"
E02 = "Example.Show.S01E02.1080p.WEB-DL.x264-GRP"
FILM = "Example.Film.2014.1080p.BluRay.x264-GRP"


def _item(name, indexer_id, *, guid=None, ago=timedelta(minutes=30), categories=(5040,), **ids):
    fields = {"tvdbid": None, "imdbid": None, "tmdbid": None} | ids
    return NewznabItem(
        title=name,
        guid=guid or f"guid-{indexer_id}-{name}",
        link=f"https://dl.example.invalid/get?apikey={KEY}",
        size=2 * 1024**3,
        pubdate=NOW - ago,
        indexer_id=indexer_id,
        categories=categories,
        grabs=None,
        tvmazeid=None,
        attrs={},
        **fields,
    )


class _Indexer:
    """A feed that answers with its items, or fails."""

    def __init__(self, *items: NewznabItem, fails: bool = False) -> None:
        self.items = list(items)
        self.fails = fails
        self.asked: list[tuple[list[int] | None, int]] = []

    def rss(self, categories=None, *, limit=100):
        self.asked.append((categories, limit))
        if self.fails:
            raise NewznabIndexerError("the indexer is down")
        return list(self.items)

    def fetch_nzb(self, url: str) -> bytes:
        return NZB


class _Client:
    def __init__(self) -> None:
        self.adds: list[tuple[str, str, int]] = []

    def add_nzb(self, content, name, category, priority, tracking_id) -> str:
        self.adds.append((name, category, priority))
        return "77"

    def queue(self) -> list[DownloadJob]:
        return []

    def history(self) -> list[DownloadJob]:
        return []


class World:
    def __init__(self, conn, monkeypatch) -> None:
        self.conn = conn
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        self.tv_profile = self._profile("tv", "HDTV-720p", "WEBDL-1080p", "Bluray-1080p")
        self.movie_profile = self._profile("movie", "HDTV-720p", "WEBDL-1080p", "Bluray-1080p")
        self.series = store.add_series(
            conn, tmdb_id=901, title="Example Show", now=ISO, tvdb_id=4242,
            profile_id=self.tv_profile,
        )  # fmt: skip
        aired = (NOW - timedelta(days=3)).isoformat()
        self.episodes = [
            store.add_episode(conn, self.series, 1, n, air_date_utc=aired) for n in (1, 2)
        ]
        self.movie = store.add_movie(
            conn, tmdb_id=902, title="Example Film", now=ISO, year=2014,
            profile_id=self.movie_profile,
        )  # fmt: skip
        self.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: NOW)
        self.client = _Client()

    def _profile(self, kind, low, cutoff, high) -> int:
        cur = self.conn.execute(
            "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
            " max_quality) VALUES (?, ?, ?, ?, ?)",
            (f"Example {kind}", kind, low, cutoff, high),
        )
        self.conn.commit()
        return int(cur.lastrowid or 0)

    def indexers(self, *feeds: _Indexer, **fields) -> dict[int, IndexerSlot]:
        slots = {}
        for n, feed in enumerate(feeds):
            slot_id = int(
                self.conn.execute(
                    "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
                    " VALUES (?, ?, 'x', ?)",
                    (f"indexer-{n}", f"https://indexer-{n}.example.invalid", ISO),
                ).lastrowid
            )
            feed.id = slot_id
            for i, item in enumerate(feed.items):  # the feed's items are its own
                feed.items[i] = replace(item, indexer_id=slot_id)
            slots[slot_id] = IndexerSlot(id=slot_id, name=f"Indexer {n}", client=feed, **fields)
        self.conn.commit()
        return slots

    def loop(self, slots) -> RssLoop:
        pacer = HostPacer(clock=lambda: 0.0, sleep=lambda _s: None)
        grabber = Grabber(self.client, slots, self.status, pacer=pacer, clock=lambda: NOW)
        return RssLoop(slots, self.status, grabber, connect=lambda: self.conn, clock=lambda: NOW)

    def grabs(self):
        return self.conn.execute("SELECT * FROM engine_grabs ORDER BY id").fetchall()

    def jobs(self):
        return self.conn.execute("SELECT * FROM engine_search_jobs ORDER BY id").fetchall()


@pytest.fixture
def world(conn, monkeypatch):
    return World(conn, monkeypatch)


def test_the_interval_is_kept_between_two_and_sixty_minutes_and_nothing_runs_until_started(world):
    assert (clamp_interval(0.5), clamp_interval(5), clamp_interval(500)) == (2, 5, 60)
    loop = world.loop(world.indexers(_Indexer()))
    assert not loop._thread.is_alive()


def test_a_new_episode_is_grabbed_as_an_rss_grab_ahead_of_the_backlog(world):
    feed = _Indexer(_item(E01, 0))
    loop = world.loop(world.indexers(feed))

    assert loop.poll() == 1

    assert world.client.adds == [(E01, "mm-tv", 50)]
    (grab,) = world.grabs()
    assert (grab["origin"], grab["state"]) == ("rss", "queued")
    categories, limit = feed.asked[0]
    assert {2040, 5040} <= set(categories) and limit == PAGE_SIZE


def test_a_post_tagged_with_the_shows_id_is_taken_whatever_its_name(world):
    feed = _Indexer(_item("Some.Other.Name.S01E01.1080p.WEB-DL.x264-GRP", 0, tvdbid=4242))
    assert world.loop(world.indexers(feed)).poll() == 1


def test_a_post_under_an_alias_is_taken_when_the_name_has_joining_words(world):
    store.add_alias(world.conn, "series", world.series, "Tales of the Orchard", "user")
    feed = _Indexer(_item("Tales.of.the.Orchard.S01E01.1080p.WEB-DL.x264-GRP", 0))
    assert world.loop(world.indexers(feed)).poll() == 1


def test_an_alias_tied_to_another_season_does_not_match(world):
    store.add_alias(world.conn, "series", world.series, "Tales of the Orchard", "user", 2)
    feed = _Indexer(_item("Tales.of.the.Orchard.S01E01.1080p.WEB-DL.x264-GRP", 0))
    assert world.loop(world.indexers(feed)).poll() == 0


def test_a_post_for_two_titles_by_name_is_left_alone(world):
    store.add_series(
        world.conn, tmdb_id=950, title="Example Show", now=ISO, profile_id=world.tv_profile
    )
    other = world.conn.execute("SELECT MAX(id) FROM engine_series").fetchone()[0]
    store.add_episode(world.conn, other, 1, 1, air_date_utc=(NOW - timedelta(days=3)).isoformat())
    assert world.loop(world.indexers(_Indexer(_item(E01, 0)))).poll() == 0


def test_a_movie_is_matched_from_the_movie_categories(world):
    feed = _Indexer(_item(FILM, 0, categories=(2040,)))
    assert world.loop(world.indexers(feed)).poll() == 1
    assert world.client.adds == [(FILM, "mm-movies", 50)]


def test_the_same_post_on_two_indexers_is_grabbed_once(world):
    slots = world.indexers(_Indexer(_item(E01, 0)), _Indexer(_item(E01, 0)))
    assert world.loop(slots).poll() == 1
    assert len(world.grabs()) == 1


def test_a_post_read_before_is_not_taken_again(world):
    slots = world.indexers(_Indexer(_item(E01, 0)))
    loop = world.loop(slots)
    assert loop.poll() == 1
    # The download is cancelled, so only the cursor stands between the post and a second grab.
    state.set_grab_state(world.conn, world.grabs()[0]["id"], "cancelled", ISO)

    assert loop.poll() == 0
    assert len(world.grabs()) == 1


def test_a_post_that_shares_the_cursors_moment_is_still_read_once(world):
    first = _item(E01, 0, guid="a", ago=timedelta(minutes=30))
    slots = world.indexers(_Indexer(first))
    feed = slots[next(iter(slots))].client
    loop = world.loop(slots)
    loop.poll()
    feed.items.append(_item(E02, feed.id, guid="b", ago=timedelta(minutes=30)))

    assert loop.poll() == 1
    assert [g["release_title"] for g in world.grabs()] == [E01, E02]


def test_an_upgrade_is_grabbed_as_one_at_low_priority(world):
    store.add_episode_file(world.conn, world.episodes[0], "e01.mkv", ISO, quality_name="HDTV-720p")
    assert world.loop(world.indexers(_Indexer(_item(E01, 0)))).poll() == 1
    assert world.client.adds == [(E01, "mm-tv", -50)]
    assert world.grabs()[0]["origin"] == "upgrade"


def test_a_release_no_better_than_the_file_is_not_grabbed(world):
    store.add_episode_file(world.conn, world.episodes[0], "e01.mkv", ISO, quality_name="HDTV-720p")
    feed = _Indexer(_item("Example.Show.S01E01.720p.HDTV.x264-GRP", 0))
    assert world.loop(world.indexers(feed)).poll() == 0


def test_an_evicted_season_is_not_grabbed(world):
    wanted.mark_evicted(world.conn, "series", world.series, 1, ISO)
    assert world.loop(world.indexers(_Indexer(_item(E01, 0)))).poll() == 0


def test_a_refused_grab_does_not_stop_the_others(world):
    class _Gone(Grabber):
        def grab(self, verdict, ctx, **kw):
            if verdict.candidate.name == E01:
                raise ReleaseGone("no longer offered")
            return super().grab(verdict, ctx, **kw)

    slots = world.indexers(_Indexer(_item(E01, 0, ago=timedelta(minutes=5)), _item(E02, 0)))
    pacer = HostPacer(clock=lambda: 0.0, sleep=lambda _s: None)
    grabber = _Gone(world.client, slots, world.status, pacer=pacer, clock=lambda: NOW)
    loop = RssLoop(slots, world.status, grabber, connect=lambda: world.conn, clock=lambda: NOW)
    assert loop.poll() == 1
    assert [a[0] for a in world.client.adds] == [E02]


def test_in_shadow_mode_it_decides_and_grabs_nothing(world, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    assert world.loop(world.indexers(_Indexer(_item(E01, 0)))).poll() == 0
    assert world.grabs() == [] and world.client.adds == []


def test_with_the_engine_off_no_feed_is_read(world, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    feed = _Indexer(_item(E01, 0))
    assert world.loop(world.indexers(feed)).poll() == 0
    assert feed.asked == []


def test_a_feed_that_fails_is_counted_against_it_and_the_others_are_still_read(world):
    bad, good = _Indexer(fails=True), _Indexer(_item(E01, 0))
    slots = world.indexers(bad, good)
    assert world.loop(slots).poll() == 1
    assert world.status.get(bad.id).failure_count == 1
    assert world.status.get(good.id).failure_count == 0


def test_an_indexer_is_not_read_past_eighty_percent_of_its_daily_queries(world):
    feed = _Indexer(_item(E01, 0))
    slots = world.indexers(feed, daily_query_limit=10)
    for _ in range(8):
        world.status.record_query(feed.id)
    assert world.loop(slots).poll() == 0
    assert feed.asked == []


def test_an_indexer_just_under_eighty_percent_is_read_once_more(world):
    feed = _Indexer(_item(E01, 0))
    slots = world.indexers(feed, daily_query_limit=10)
    for _ in range(7):
        world.status.record_query(feed.id)
    assert world.loop(slots).poll() == 1


def test_a_release_is_not_grabbed_from_an_indexer_past_eighty_percent_of_its_grabs(world):
    slots = world.indexers(_Indexer(_item(E01, 0)), _Indexer(_item(E01, 0)), daily_grab_limit=10)
    busy = next(iter(slots))
    for _ in range(8):
        world.status.record_grab(busy)
    assert world.loop(slots).poll() == 1
    assert world.grabs()[0]["indexer_id"] != busy


def _filler(indexer_id):
    return [
        _item(
            f"Unrelated.Title.{n}.S01E01.1080p.WEB-DL.x264-GRP",
            indexer_id,
            ago=timedelta(minutes=n),
        )
        for n in range(PAGE_SIZE)
    ]


def _fresh_show(world):
    sid = store.add_series(
        world.conn, tmdb_id=970, title="Fresh Show", now=ISO, profile_id=world.tv_profile
    )
    store.add_episode(world.conn, sid, 1, 1, air_date_utc=(NOW - timedelta(hours=2)).isoformat())
    return sid


def test_a_full_page_that_does_not_reach_the_cursor_queues_what_could_have_been_in_it(world):
    fresh = _fresh_show(world)
    feed = _Indexer(
        _item("Unrelated.Title.S01E01.1080p.WEB-DL.x264-GRP", 0, ago=timedelta(hours=6))
    )
    slots = world.indexers(feed)
    loop = world.loop(slots)
    loop.poll()
    assert world.jobs() == []

    feed.items = _filler(feed.id)
    loop.poll()

    queued = {(j["kind"], j["title_id"], j["season_number"]): j["reason"] for j in world.jobs()}
    assert queued[("tv", fresh, 1)] == "new_episode"
    # A show that aired days before the cursor was left is not what the lost posts were about.
    assert ("tv", world.series, 1) not in queued
    assert ("movie", world.movie, None) in queued


def test_a_page_that_reaches_the_cursor_loses_nothing(world):
    _fresh_show(world)
    feed = _Indexer(
        _item("Unrelated.Title.S01E01.1080p.WEB-DL.x264-GRP", 0, ago=timedelta(hours=6))
    )
    slots = world.indexers(feed)
    loop = world.loop(slots)
    loop.poll()
    feed.items = [*_filler(feed.id)[: PAGE_SIZE - 1], *feed.items]

    loop.poll()
    assert world.jobs() == []


def test_the_cursor_is_kept_per_indexer_in_the_engine_meta(world):
    feed = _Indexer(_item(E01, 0))
    slots = world.indexers(feed)
    world.loop(slots).poll()
    row = world.conn.execute(
        "SELECT value FROM engine_meta WHERE key = ?", (f"rss_cursor:{feed.id}",)
    ).fetchone()
    assert row is not None and rss._load_cursor(world.conn, feed.id).at == NOW - timedelta(
        minutes=30
    )
