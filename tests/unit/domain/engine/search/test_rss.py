"""The RSS poll: new posts are matched to what is wanted, judged and grabbed once, the cursor
stops a post being read twice, a lost stretch of the feed sends its units to a search, and an
indexer is asked for no more than its share of the day."""

from __future__ import annotations

import itertools
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import ReleaseGone
from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab.grabber import Grabber, WaitingFull
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.indexers.newznab import (
    NewznabClient,
    NewznabConfig,
    NewznabIndexerError,
    NewznabItem,
)
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.search import rss, space
from mediaman.domain.engine.search.rss import PAGE_SIZE, RssLoop, clamp_interval
from mediaman.domain.engine.search.runner import take_query
from tests.helpers.grabbers import grabber_for
from tests.helpers.status_store import InMemoryStatusStore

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
        **fields,
    )


class _Indexer:
    """A feed that answers with its items, or fails."""

    def __init__(self, *items: NewznabItem, fails: bool = False, most: int | None = None) -> None:
        self.items = list(items)
        self.fails = fails
        #: The most posts it gives a page, whatever it is asked for.
        self.most = most
        self.asked: list[tuple[list[int] | None, int, int]] = []

    def rss(self, categories=None, *, limit=100, offset=0):
        self.asked.append((categories, limit, offset))
        if self.fails:
            raise NewznabIndexerError("the indexer is down")
        return self.items[offset : offset + min(limit, self.most or limit)]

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

    def loop(self, slots, *, clock=lambda: NOW, grabber_class=Grabber) -> RssLoop:
        pacer = HostPacer(clock=lambda: 0.0, sleep=lambda _s: None)
        grabber = grabber_for(
            self.client, slots, self.status,
            grabber_class=grabber_class, pacer=pacer, clock=clock,
        )  # fmt: skip
        return RssLoop(slots, self.status, grabber, connect=lambda: self.conn, clock=clock)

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
    assert loop._thread is None


def test_the_loop_can_be_started_again_after_it_is_stopped(world):
    loop = world.loop(world.indexers(_Indexer()))
    for _ in range(2):
        loop.start()
        assert loop._thread.is_alive()
        loop.stop(timeout=5)
        assert not loop._thread.is_alive()


def test_a_new_episode_is_grabbed_as_an_rss_grab_ahead_of_the_backlog(world):
    feed = _Indexer(_item(E01, 0))
    loop = world.loop(world.indexers(feed))

    assert loop.poll() == 1

    assert world.client.adds == [(E01, "mm-tv", 50)]
    (grab,) = world.grabs()
    assert (grab["origin"], grab["state"]) == ("rss", "queued")
    categories, limit, _ = feed.asked[0]
    assert {2040, 5040} <= set(categories) and limit == PAGE_SIZE


def test_no_feed_is_read_until_setup_is_finished(world):
    feed = _Indexer(_item(E01, 0))
    loop = world.loop(world.indexers(feed))
    world.conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('amy', 'unused', 'admin', '2026')"
    )
    world.conn.commit()

    assert loop.poll() == 0 and feed.asked == []


def test_a_post_tagged_with_the_shows_id_is_taken_whatever_its_name(world):
    feed = _Indexer(_item("Some.Other.Name.S01E01.1080p.WEB-DL.x264-GRP", 0, tvdbid=4242))
    assert world.loop(world.indexers(feed)).poll() == 1


def test_a_post_named_by_the_day_an_episode_aired_is_taken_for_that_episode(world):
    world.conn.execute(
        "UPDATE engine_episodes SET air_date_utc = '2026-02-28', aired_on = '2026-02-28' WHERE id = ?",
        (world.episodes[1],),
    )
    world.conn.commit()
    dated = "Example.Show.2026.02.28.Some.Guest.1080p.WEB-DL.x264-GRP"
    feed = _Indexer(_item(dated, 0), _item(dated.replace("28", "21"), 0))

    assert world.loop(world.indexers(feed)).poll() == 1

    assert world.client.adds == [(dated, "mm-tv", 50)]
    [held] = world.conn.execute("SELECT episode_id FROM engine_grab_items").fetchall()
    assert held["episode_id"] == world.episodes[1]


def test_a_post_under_an_alias_is_taken_when_the_name_has_joining_words(world):
    store.add_alias(world.conn, "series", world.series, "Tales of the Orchard", "user")
    feed = _Indexer(_item("Tales.of.the.Orchard.S01E01.1080p.WEB-DL.x264-GRP", 0))
    assert world.loop(world.indexers(feed)).poll() == 1


def test_a_post_under_an_alias_that_is_the_name_of_a_show_nobody_wants_now_is_left_alone(world):
    store.add_alias(world.conn, "series", world.series, "Other Show", "tmdb")
    store.add_series(world.conn, tmdb_id=950, title="Other Show", now=ISO)
    feed = _Indexer(_item("Other.Show.S01E01.1080p.WEB-DL.x264-GRP", 0))
    assert world.loop(world.indexers(feed)).poll() == 0


def test_the_names_of_the_library_are_read_once_for_a_feed_however_many_titles_it_has(world):
    posts = []
    aired = (NOW - timedelta(days=3)).isoformat()
    for n in range(4):
        series = store.add_series(
            world.conn, tmdb_id=960 + n, title=f"Show {n}", now=ISO, profile_id=world.tv_profile
        )
        store.add_episode(world.conn, series, 1, 1, air_date_utc=aired)
        store.add_alias(world.conn, "series", series, f"Former {n}", "tmdb")
        posts.append(_item(f"Former.{n}.S01E01.1080p.WEB-DL.x264-GRP", 0))
    # Another title is known by the first one's.
    store.add_series(world.conn, tmdb_id=970, title="Former 0", now=ISO)
    loop = world.loop(world.indexers(_Indexer(*posts)))
    reads: list[str] = []
    world.conn.set_trace_callback(reads.append)

    assert loop.poll() == 3

    world.conn.set_trace_callback(None)
    assert len([r for r in reads if "UNION ALL SELECT t.id" in r]) == 1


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


def test_a_cursor_that_cannot_be_read_counts_as_no_cursor(world):
    key = rss._cursor_key(7)
    for bad in ('{"at": "2024-01-01T00:00:00+00:00", "posts": ["a"]}', "[1]", "not json"):
        world.conn.execute(
            "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", (key, bad)
        )
        assert rss._load_cursor(world.conn, 7) is None


def test_a_post_that_shares_the_cursors_moment_is_still_read_once(world):
    first = _item(E01, 0, guid="a", ago=timedelta(minutes=30))
    slots = world.indexers(_Indexer(first))
    feed = slots[next(iter(slots))].client
    loop = world.loop(slots)
    loop.poll()
    feed.items.append(_item(E02, feed.id, guid="b", ago=timedelta(minutes=30)))

    assert loop.poll() == 1
    assert [g["release_title"] for g in world.grabs()] == [E01, E02]


def _on_a_readable_disk(world, tmp_path) -> None:
    """An upgrade waits while the free space of its disk cannot be read."""
    root = store.add_root_folder(world.conn, "tv", str(tmp_path), ISO)
    world.conn.execute("UPDATE engine_series SET root_folder_id = ?, path = 'show'", (root,))
    world.conn.commit()


def test_an_upgrade_is_grabbed_as_one_at_low_priority(world, tmp_path):
    _on_a_readable_disk(world, tmp_path)
    store.add_episode_file(world.conn, world.episodes[0], "e01.mkv", ISO, quality_name="HDTV-720p")
    assert world.loop(world.indexers(_Indexer(_item(E01, 0)))).poll() == 1
    assert world.client.adds == [(E01, "mm-tv", -50)]
    assert world.grabs()[0]["origin"] == "upgrade"


def test_a_release_no_better_than_the_file_is_not_grabbed(world):
    store.add_episode_file(world.conn, world.episodes[0], "e01.mkv", ISO, quality_name="HDTV-720p")
    feed = _Indexer(_item("Example.Show.S01E01.720p.HDTV.x264-GRP", 0))
    assert world.loop(world.indexers(feed)).poll() == 0


def test_a_file_recorded_once_the_feed_was_judged_is_not_replaced(world):
    class _Late(Grabber):
        def grab(self, verdict, ctx, **kw):
            store.add_episode_file(world.conn, world.episodes[0], "own.mkv", ISO)
            return super().grab(verdict, ctx, **kw)

    loop = world.loop(world.indexers(_Indexer(_item(E01, 0))), grabber_class=_Late)

    assert loop.poll() == 0
    assert world.client.adds == []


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
    grabber = grabber_for(
        world.client, slots, world.status,
        grabber_class=_Gone, pacer=pacer, clock=lambda: NOW,
    )  # fmt: skip
    loop = RssLoop(slots, world.status, grabber, connect=lambda: world.conn, clock=lambda: NOW)
    assert loop.poll() == 1
    assert [a[0] for a in world.client.adds] == [E02]


def test_an_indexer_removed_by_a_settings_reload_during_a_poll_does_not_break_it(world):
    slots = world.indexers(_Indexer(_item(E01, 0)), _Indexer())
    first, second = slots

    class _ReloadedMidWalk(IndexerSlot):
        def __getattribute__(self, name):
            if name == "rss_enabled":
                slots.pop(second, None)
            return super().__getattribute__(name)

    slots[first] = _ReloadedMidWalk(**vars(slots[first]))
    assert world.loop(slots).poll() == 1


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


def _spend(world, slot, count, *, fed=0):
    """*count* queries of the day that nobody pressed for, the first *fed* of them feed reads."""
    for n in range(count):
        assert take_query(world.conn, world.status, slot, pressed=False, feed=n < fed)


def test_an_indexer_is_not_read_past_half_of_its_daily_queries(world):
    feed = _Indexer(_item(E01, 0))
    slots = world.indexers(feed, daily_query_limit=10)
    _spend(world, slots[feed.id], 5, fed=2)
    assert world.loop(slots).poll() == 0
    assert feed.asked == []


def test_an_indexer_just_under_half_is_read_once_more(world):
    feed = _Indexer(_item(E01, 0))
    slots = world.indexers(feed, daily_query_limit=10)
    _spend(world, slots[feed.id], 4, fed=1)
    assert world.loop(slots).poll() == 1


def test_a_release_is_not_grabbed_from_an_indexer_past_half_of_its_grabs_by_itself(world):
    slots = world.indexers(_Indexer(_item(E01, 0)), _Indexer(_item(E01, 0)), daily_grab_limit=10)
    busy = next(iter(slots))
    for n in range(5):
        grab = state.begin_grab(
            world.conn, tracking_id=f"track-{n}", kind="movie", title_id=world.movie,
            release_title=f"{FILM}-{n}", origin="rss", now=ISO, movie_id=world.movie,
            indexer_id=busy,
        )  # fmt: skip
        state.set_grab_state(world.conn, grab, "failed", ISO)
        world.conn.commit()
    assert world.loop(slots).poll() == 1
    assert world.grabs()[-1]["indexer_id"] != busy


def _filler(indexer_id, count=PAGE_SIZE, *, at=NOW):
    return [
        _item(
            f"Unrelated.Title.{n}.S01E01.1080p.WEB-DL.x264-GRP",
            indexer_id,
            guid=f"filler-{indexer_id}-{at.isoformat()}-{n}",
            ago=NOW - at + timedelta(seconds=n),
        )
        for n in range(count)
    ]


def _old_post():
    return _item("Unrelated.Title.S01E01.1080p.WEB-DL.x264-GRP", 0, ago=timedelta(hours=6))


@pytest.fixture
def small_pages(monkeypatch):
    monkeypatch.setattr(rss, "PAGE_SIZE", 5)
    monkeypatch.setattr(rss, "MAX_PAGES", 2)


def _fresh_show(world):
    sid = store.add_series(
        world.conn, tmdb_id=970, title="Fresh Show", now=ISO, profile_id=world.tv_profile
    )
    store.add_episode(world.conn, sid, 1, 1, air_date_utc=(NOW - timedelta(hours=2)).isoformat())
    return sid


def test_a_feed_read_to_the_page_cap_short_of_the_cursor_queues_what_could_have_been_in_it(
    world, small_pages
):
    fresh = _fresh_show(world)
    feed = _Indexer(_old_post())
    slots = world.indexers(feed)
    loop = world.loop(slots)
    loop.poll()
    assert world.jobs() == []

    feed.items = _filler(feed.id, rss.PAGE_SIZE * rss.MAX_PAGES + 1)
    loop.poll()

    assert [offset for *_, offset in feed.asked[1:]] == [0, rss.PAGE_SIZE]
    queued = {(j["kind"], j["title_id"], j["season_number"]): j["reason"] for j in world.jobs()}
    assert queued[("tv", fresh, 1)] == "new_episode"
    # A show that aired days before the cursor was left is not what the lost posts were about.
    assert ("tv", world.series, 1) not in queued
    assert ("movie", world.movie, None) in queued


def test_posts_past_the_first_page_are_read_back_to_the_cursor(world, small_pages):
    feed = _Indexer(_old_post())
    slots = world.indexers(feed)
    loop = world.loop(slots)
    loop.poll()
    feed.items = [
        *_filler(feed.id, rss.PAGE_SIZE),
        _item(E01, feed.id, ago=timedelta(hours=3)),
        *feed.items,
    ]

    assert loop.poll() == 1

    assert [a[0] for a in world.client.adds] == [E01]
    assert world.jobs() == []


def test_a_feed_that_gives_fewer_posts_a_page_than_asked_is_still_read_back_to_the_cursor(
    world, small_pages
):
    feed = _Indexer(_old_post(), most=3)
    slots = world.indexers(feed)
    loop = world.loop(slots)
    loop.poll()
    feed.items = [*_filler(feed.id, 3), _item(E01, feed.id, ago=timedelta(hours=3)), *feed.items]

    assert loop.poll() == 1

    assert world.jobs() == []


def test_the_first_read_of_a_feed_takes_one_page(world, small_pages):
    feed = _Indexer(*_filler(0, rss.PAGE_SIZE * 2))
    world.loop(world.indexers(feed)).poll()
    assert len(feed.asked) == 1
    assert world.jobs() == []


def test_each_page_counts_against_the_daily_share_and_stopping_short_is_a_gap(world, small_pages):
    clock = [NOW]
    world.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: clock[0])
    feed = _Indexer(_old_post())
    slots = world.indexers(feed, daily_query_limit=100)
    loop = world.loop(slots, clock=lambda: clock[0])
    loop.poll()
    clock[0] = NOW + timedelta(hours=5)
    # All but one of the feed's quarter.
    _spend(world, slots[feed.id], 23, fed=23)
    feed.items = _filler(feed.id, rss.PAGE_SIZE * 2)

    loop.poll()

    assert len(feed.asked) == 2
    assert ("movie", world.movie) in {(j["kind"], j["title_id"]) for j in world.jobs()}


def test_a_gap_does_not_search_again_what_was_searched_within_its_backoff(world, small_pages):
    clock = [NOW]
    feed = _Indexer(_old_post())
    slots = world.indexers(feed)
    loop = world.loop(slots, clock=lambda: clock[0])
    loop.poll()

    def gap_poll(after):
        clock[0] = NOW + after
        feed.items = _filler(feed.id, rss.PAGE_SIZE * rss.MAX_PAGES + 1, at=clock[0])
        loop.poll()
        return [j for j in world.jobs() if j["kind"] == "movie"]

    (job,) = gap_poll(timedelta(0))
    world.conn.execute(
        "UPDATE engine_search_jobs SET started_at = ?, finished_at = ? WHERE id = ?",
        (ISO, ISO, job["id"]),
    )
    world.conn.commit()

    # One search that found nothing holds the next back for a quarter of an hour.
    assert len(gap_poll(timedelta(minutes=14))) == 1
    assert len(gap_poll(timedelta(minutes=16))) == 2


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


def _limited_loop(world, feed, limit):
    clock = [NOW]
    world.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: clock[0])
    loop = world.loop(world.indexers(feed, daily_query_limit=limit), clock=lambda: clock[0])
    return loop, clock


def test_after_a_day_away_a_limited_feed_is_read_on_until_it_meets_what_it_knew(
    world, small_pages, monkeypatch
):
    monkeypatch.setattr(rss, "MAX_PAGES", 10)
    feed = _Indexer(_old_post())
    loop, clock = _limited_loop(world, feed, 100)
    loop.poll()
    clock[0] = NOW + timedelta(days=1)
    missed = [_item(E01, feed.id, ago=timedelta(hours=3))]
    feed.items = [*_filler(feed.id, rss.PAGE_SIZE * 4, at=clock[0]), *missed, *feed.items]

    assert loop.poll() == 1
    assert world.jobs() == []


@pytest.mark.parametrize("hour", [12.5, 23])
def test_after_a_day_away_a_limited_feed_reads_an_eighth_of_its_part_at_any_hour(
    world, small_pages, monkeypatch, hour
):
    monkeypatch.setattr(rss, "MAX_PAGES", 10)
    feed = _Indexer(_old_post())
    loop, clock = _limited_loop(world, feed, 100)
    loop.poll()
    # From 12:00, half an hour or so into the next day and late in it.
    clock[0] = NOW + timedelta(hours=hour)
    feed.items = _filler(feed.id, rss.PAGE_SIZE * 20, at=clock[0])
    feed.asked.clear()

    loop.poll()

    # A quarter of a hundred is the feed's: an eighth of that is three pages, and late in the
    # day the even spread has room for more.
    assert len(feed.asked) == (3 if hour < 13 else 10)


class _RealClient(NewznabClient):
    """The real client, which orders each page by date, over a made-up HTTP answer."""

    def __init__(self, *listed, ignores_offset=False) -> None:
        super().__init__(NewznabConfig("https://x.example.invalid", "key", "x", 1))
        #: Titles and dates (None for none), as the indexer lists them.
        self.listed = list(listed)
        #: What ``World.indexers`` stamps with the indexer's id.
        self.items: list[NewznabItem] = []
        self.ignores_offset = ignores_offset
        self.asked: list[int] = []

    def _get_answer(self, params, timeout, **_):
        offset, limit = int(params["offset"]), int(params["limit"])
        self.asked.append(offset)
        start = 0 if self.ignores_offset else offset
        items = "".join(
            f"<item><title>{title}</title><guid>{title}</guid>"
            f"<link>https://x.example.invalid/get</link>"
            + (f"<pubDate>{format_datetime(when)}</pubDate>" if when else "")
            + '<enclosure url="https://x.example.invalid/get" length="2147483648"'
            ' type="application/x-nzb"/></item>'
            for title, when in self.listed[start : start + limit]
        )
        return f"<rss><channel>{items}</channel></rss>".encode()

    def fetch_nzb(self, url: str) -> bytes:
        return NZB


def _read_again(world, *listed, then, **how):
    """A first read of *listed*, then one of *then* a quarter of an hour later; the grabs of that
    one and the pages it asked for."""
    client = _RealClient(*listed, **how)
    clock = [NOW]
    loop = world.loop(world.indexers(client), clock=lambda: clock[0])
    loop.poll()
    client.listed, client.asked = list(then), []
    clock[0] = NOW + timedelta(minutes=15)
    return loop.poll(), len(client.asked)


def _ago(name, **ago):
    return name, NOW - timedelta(**ago)


def test_an_old_post_among_new_ones_does_not_end_the_reading(world, small_pages, monkeypatch):
    monkeypatch.setattr(rss, "MAX_PAGES", 3)
    known = _ago("Unrelated.Known", hours=6)
    new = [_ago(f"Unrelated.New.{n}", minutes=n) for n in range(4)]
    then = [_ago("Unrelated.Old.Upload", days=30), *new, _ago(E01, minutes=10), known]

    grabs, _ = _read_again(world, known, then=then)

    assert grabs == 1


@pytest.mark.parametrize(
    "then",
    [
        [("Unrelated.Undated", None), _ago("Unrelated.Known", hours=6)],
        [("Unrelated.Undated", None)],
    ],
    ids=["beside what is known", "alone"],
)
def test_a_post_without_a_date_never_makes_the_reading_go_on(world, small_pages, then):
    known = _ago("Unrelated.Known", hours=6)
    _, pages = _read_again(world, known, then=then, ignores_offset=True)

    assert pages == 1


def test_an_indexer_that_gives_the_same_page_again_is_not_asked_on(world, small_pages, monkeypatch):
    monkeypatch.setattr(rss, "MAX_PAGES", 10)
    new = [_ago(f"Unrelated.New.{n}", minutes=n) for n in range(rss.PAGE_SIZE)]
    _, pages = _read_again(world, _ago("Unrelated.Known", hours=6), then=new, ignores_offset=True)

    assert pages == 2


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


@pytest.mark.parametrize("breaks", ["matching", "loading", "judging", "grabbing"])
def test_a_post_that_fails_unexpectedly_leaves_the_others_grabbed_and_the_cursor_saved(
    world, monkeypatch, breaks
):
    def boom(name):
        if name == FILM:
            raise RuntimeError("unexpected")

    real_parse, real_build, real_load = rss.parse_release, rss.build_candidate, rss.load_context
    if breaks == "matching":
        monkeypatch.setattr(rss, "parse_release", lambda n, k: boom(n) or real_parse(n, k))
    if breaks == "loading":

        def load(conn, unit, now, *rest):
            if unit.kind == "movie":
                raise RuntimeError("unexpected")
            return real_load(conn, unit, now, *rest)

        monkeypatch.setattr(rss, "load_context", load)
    if breaks == "judging":
        monkeypatch.setattr(
            rss, "build_candidate", lambda i, c, **kw: boom(i.title) or real_build(i, c, **kw)
        )

    class _Breaks(Grabber):
        def grab(self, verdict, ctx, **kw):
            if breaks == "grabbing":
                boom(verdict.candidate.name)
            return super().grab(verdict, ctx, **kw)

    feed = _Indexer(_item(FILM, 0, categories=(2040,), ago=timedelta(minutes=5)), _item(E01, 0))
    loop = world.loop(world.indexers(feed), grabber_class=_Breaks)

    assert loop.poll() == 1

    assert [a[0] for a in world.client.adds] == [E01]
    assert rss._load_cursor(world.conn, feed.id) is not None


def test_a_bare_zero_padded_imdb_id_names_the_show(world):
    world.conn.execute(
        "UPDATE engine_series SET imdb_id = 'tt0123456' WHERE id = ?", (world.series,)
    )
    world.conn.commit()
    feed = _Indexer(_item("Exemple.Spectacle.S01E01.1080p.WEB-DL.x264-GRP", 0, imdbid="0123456"))
    assert world.loop(world.indexers(feed)).poll() == 1


def test_a_post_dated_in_the_future_is_not_read_again_before_its_date(world):
    feed = _Indexer(_item(E01, 0, ago=-timedelta(hours=2)))
    slots = world.indexers(feed)
    loop = world.loop(slots)
    assert loop.poll() == 1
    state.set_grab_state(world.conn, world.grabs()[0]["id"], "cancelled", ISO)

    assert loop.poll() == 0
    assert len(world.grabs()) == 1


def test_a_future_post_stays_covered_while_the_cursor_moves_past_other_posts():
    future = _item(E01, 0, guid="future", ago=-timedelta(hours=2))
    cursor = rss._advance(None, [future], NOW)
    for minutes in (10, 20, 30):
        now = NOW + timedelta(minutes=minutes)
        other = replace(_item(E02, 0, guid=f"o{minutes}"), pubdate=now)
        assert not cursor.covers(other)
        assert cursor.covers(future)
        cursor = rss._advance(cursor, [other], now)
    assert cursor.covers(future)
    # Once its date has passed the cursor is past it, and it is no longer kept by id.
    later = NOW + timedelta(hours=3)
    cursor = rss._advance(cursor, [replace(_item(E02, 0, guid="late"), pubdate=later)], later)
    assert "future" not in cursor.posts and cursor.covers(future)


def test_a_cursor_keeps_at_most_a_set_number_of_posts_dated_soonest_first():
    now = NOW
    items = [
        replace(_item("x", 0, guid=f"g{n}"), pubdate=now + timedelta(minutes=n + 1))
        for n in range(rss.MAX_KEPT_POSTS + 5)
    ]
    cursor = rss._advance(None, items, now)
    assert len(cursor.posts) == rss.MAX_KEPT_POSTS
    assert "g0" in cursor.posts and f"g{rss.MAX_KEPT_POSTS + 4}" not in cursor.posts


def test_a_full_waiting_list_stops_the_grabs_of_a_title(world):
    class _Full(Grabber):
        tried: list[str] = []

        def grab(self, verdict, ctx, **kwargs):
            self.tried.append(verdict.candidate.name)
            raise WaitingFull("too many grabs wait")

    feed = _Indexer(_item(E01, 0), _item(E02, 0))
    loop = world.loop(world.indexers(feed), grabber_class=_Full)
    assert loop.poll() == 0
    assert len(_Full.tried) == 1


def test_picks_for_one_title_are_not_all_checked_against_the_same_free_space(world, monkeypatch):
    # Room for either episode alone, and not for both.
    monkeypatch.setattr(rss, "free_bytes_for", lambda conn, unit: 3 * 1024**3 + 100 * 1024**2)
    feed = _Indexer(_item(E01, 0), _item(E02, 0))
    assert world.loop(world.indexers(feed)).poll() == 1


def test_a_started_loop_is_not_started_twice_nor_while_a_stopped_thread_still_runs(
    world, monkeypatch
):
    loop = world.loop(world.indexers(_Indexer()))
    polling, release = threading.Event(), threading.Event()

    def held_poll():
        polling.set()
        release.wait()

    # The thread polls at once and stays in the poll, so it cannot end before it is let go.
    monkeypatch.setattr(loop, "poll", held_poll)
    monkeypatch.setattr(loop, "_interval_s", 0)
    loop.start()
    try:
        assert polling.wait(timeout=5)
        first = loop._thread
        loop.start()
        assert loop._thread is first
        loop.stop(timeout=0)  # told to stop, and not yet ended
        with pytest.raises(RuntimeError):
            loop.start()
    finally:
        release.set()
        loop.stop(timeout=5)


def test_a_release_too_big_for_the_free_space_on_its_root_is_not_grabbed(world, tmp_path):
    root = store.add_root_folder(world.conn, "movie", str(tmp_path), ISO)
    world.conn.execute(
        "UPDATE engine_movies SET root_folder_id = ? WHERE id = ?", (root, world.movie)
    )
    world.conn.commit()
    feed = _Indexer(replace(_item(FILM, 0, categories=(2040,)), size=2**62))
    assert world.loop(world.indexers(feed)).poll() == 0


def test_a_proper_from_the_same_group_is_grabbed_for_a_file_already_at_the_cutoff(world, tmp_path):
    _on_a_readable_disk(world, tmp_path)
    for n, episode in enumerate(world.episodes, 1):
        store.add_episode_file(
            world.conn, episode, f"e0{n}.mkv", ISO, quality_name="WEBDL-1080p", release_group="GRP"
        )
    feed = _Indexer(_item("Example.Show.S01E01.PROPER.1080p.WEB-DL.x264-GRP", 0))
    assert world.loop(world.indexers(feed)).poll() == 1
    assert world.grabs()[0]["origin"] == "upgrade"


@pytest.mark.parametrize(("days_ahead", "grabbed"), [(0, 1), (1, 0)], ids=["today", "tomorrow"])
def test_a_single_episode_is_taken_from_the_start_of_its_air_date(world, days_ahead, grabbed):
    day = (NOW + timedelta(days=days_ahead)).date().isoformat()
    store.add_episode(world.conn, world.series, 1, 3, air_date_utc=day)
    feed = _Indexer(_item("Example.Show.S01E03.1080p.WEB-DL.x264-GRP", 0))
    assert world.loop(world.indexers(feed)).poll() == grabbed


def test_a_season_pack_is_taken_when_its_last_episode_airs_within_the_day(world):
    store.add_episode(
        world.conn, world.series, 1, 3, air_date_utc=(NOW + timedelta(hours=12)).isoformat()
    )
    feed = _Indexer(_item("Example.Show.S01.1080p.WEB-DL.x264-GRP", 0))
    assert world.loop(world.indexers(feed)).poll() == 1


def test_a_feed_with_a_daily_limit_is_polled_only_as_often_as_a_quarter_of_the_limit_lasts(world):
    clock = [NOW]
    world.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: clock[0])
    feed = _Indexer(_old_post())
    loop = world.loop(world.indexers(feed, daily_query_limit=100), clock=lambda: clock[0])
    for n in range(96):
        clock[0] = NOW + n * timedelta(minutes=15)
        loop.poll()
    assert 20 <= len(feed.asked) <= 25


def test_a_busy_feed_read_in_several_pages_still_takes_no_more_than_a_quarter_of_the_limit(
    world, monkeypatch
):
    monkeypatch.setattr(rss, "PAGE_SIZE", 5)
    clock = [NOW]
    world.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: clock[0])

    class _Busy(_Indexer):
        """Three pages of posts have come since it was last read."""

        def rss(self, categories=None, *, limit=100, offset=0):
            if offset == 0:
                self.items = [*_filler(self.id, 2 * limit + 1, at=clock[0]), *self.items]
            return super().rss(categories, limit=limit, offset=offset)

    feed = _Busy(_old_post())
    loop = world.loop(world.indexers(feed, daily_query_limit=200), clock=lambda: clock[0])
    for n in range(96):
        clock[0] = NOW + n * timedelta(minutes=15)
        loop.poll()
    assert 30 <= len(feed.asked) <= 51


def test_a_limited_feed_reads_no_longer_at_a_time_than_lets_it_keep_up(world, monkeypatch):
    monkeypatch.setattr(rss, "PAGE_SIZE", 5)
    clock = [NOW]
    world.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: clock[0])
    every = timedelta(hours=1) / 9  # nine posts an hour: two pages of five hold them

    class _Timed(_Indexer):
        """A feed posting at a steady rate, noting when it is read and what it gives."""

        def rss(self, categories=None, *, limit=100, offset=0):
            while (at := self.posted + every) <= clock[0]:
                self.posted = at
                self.items.insert(0, _item(f"Unrelated.{at:%d%H%M%S}", self.id, ago=NOW - at))
            if offset == 0:
                reads.append(clock[0])
            page = super().rss(categories, limit=limit, offset=offset)
            given.update(i.guid for i in page)
            return page

    reads, given = [], set()
    feed = _Timed(_old_post())
    feed.posted = NOW
    loop = world.loop(world.indexers(feed, daily_query_limit=200), clock=lambda: clock[0])

    def run(start, hours):
        for n in range(hours * 4):
            clock[0] = start + n * timedelta(minutes=15)
            loop.poll()

    run(NOW, 6)
    back = NOW + timedelta(hours=14)  # eight hours in which nothing was read
    before = len(feed.asked)
    run(back, 30)

    since = [at for at in reads if at >= back]
    assert max(later - at for at, later in itertools.pairwise(since)) <= timedelta(hours=1)
    # Everything posted once it was back was read.
    posted = [i for i in feed.items if back < i.pubdate < clock[0] - timedelta(hours=1)]
    assert posted and {i.guid for i in posted} <= given
    # The thirty hours since took no more than their share, a quarter of the daily limit.
    assert len(feed.asked) - before <= 50 * 30 / 24 + 2


def test_a_backlog_that_waits_does_not_slow_the_feed(world):
    clock = [NOW]
    world.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: clock[0])
    feed = _Indexer(_old_post())
    # A quarter of the limit is a read every half hour.
    loop = world.loop(world.indexers(feed, daily_query_limit=192), clock=lambda: clock[0])
    search_state.enqueue(world.conn, Unit("movie", world.movie), "backlog", ISO)

    for quarter in range(8):
        clock[0] = NOW + quarter * timedelta(minutes=15)
        loop.poll()

    assert len(feed.asked) == 4


def test_a_film_posted_under_another_year_it_was_released_in_is_grabbed(world):
    world.conn.execute("UPDATE engine_movies SET release_years = '2014,2015'")
    feed = _Indexer(_item(FILM.replace("2014", "2015"), 0, categories=(2040,)))
    assert world.loop(world.indexers(feed)).poll() == 1


def test_a_post_goes_to_the_film_of_its_own_year_before_one_a_year_off(world):
    world.conn.execute("UPDATE engine_movies SET release_years = '2014,2015'")
    newer = store.add_movie(
        world.conn,
        tmdb_id=903,
        title="Example Film",
        now=ISO,
        year=2015,
        profile_id=world.movie_profile,
    )
    feed = _Indexer(_item(FILM.replace("2014", "2015"), 0, categories=(2040,)))
    assert world.loop(world.indexers(feed)).poll() == 1
    assert [g["title_id"] for g in world.grabs()] == [newer]


def test_a_film_posted_a_year_off_with_its_id_in_the_name_is_grabbed(world):
    feed = _Indexer(
        _item("Example.Film.2015.{tmdb-902}.1080p.BluRay.x264-GRP", 0, categories=(2040,))
    )
    assert world.loop(world.indexers(feed)).poll() == 1


def test_a_post_that_cannot_be_judged_does_not_cost_the_poll_the_others(world):
    unconvertible = datetime.max.replace(tzinfo=timezone(-timedelta(hours=14)))
    feed = _Indexer(replace(_item(E01, 0, guid="bad"), pubdate=unconvertible), _item(E01, 0))
    loop = world.loop(world.indexers(feed))

    assert loop.poll() == 1

    assert world.client.adds == [(E01, "mm-tv", 50)]


def test_a_second_pick_of_a_round_goes_to_another_disk_with_room(
    world, conn, monkeypatch, tmp_path
):
    for name in ("flash", "archive"):
        folder = tmp_path / name / "tv"
        folder.mkdir(parents=True)
        (folder / "keep").write_bytes(b"x")
        disk = conn.execute(
            "INSERT INTO engine_disks (name, path, shared, added_at) VALUES (?, ?, 1, ?)",
            (name, str(folder.parent), ISO),
        ).lastrowid
        root = store.add_root_folder(conn, "tv", str(folder), ISO)
        conn.execute(
            "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = '2' WHERE id = ?",
            (disk, root),
        )
    conn.execute("UPDATE engine_series SET plex_library_id = '2'")
    store.set_title_path(conn, "series", world.series, root, "Example Show")
    conn.commit()
    # Room for one of the two episodes on each disk, and not for both on either.
    monkeypatch.setattr(unwritten, "free_on", lambda _folder: 3 * 1024**3)
    monkeypatch.setattr(unwritten, "same_source", lambda one, two: one == two)
    monkeypatch.setattr(unwritten, "_usage", lambda path: (len(path) * 10**12, 3 * 1024**3))
    space._free_reads.reset()
    loop = world.loop(world.indexers(_Indexer(_item(E01, 0), _item(E02, 0))))

    assert loop.poll() == 2
