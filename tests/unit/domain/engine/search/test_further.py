"""What can be found is found, however many posts a title has and however few queries a day an
indexer allows, and an indexer is asked more only when its first answer settled nothing."""

from __future__ import annotations

import re
import time
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService, InMemoryStatusStore
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import ticker
from mediaman.domain.engine.search.runner import SearchRunner
from mediaman.platform.db import get_db

START = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
FILM = "Example.Film.{n}.2019.1080p.WEB-DL.x264-GRP{g}"
CAM = "Example.Film.{n}.2019.CAM.x264-GRP{g}"
EPISODE = "Example.Show.S01E{n:02d}.1080p.WEB-DL.x264-GRP{g}"
PACK = "Example.Show.S01.1080p.WEB-DL.x264-GRP"


class _Indexer:
    """Holds posts, newest first, and answers as an indexer does: a page at a time, and by an id
    only those that carry one."""

    def __init__(self, *posts: str, untagged: tuple[str, ...] = ()) -> None:
        self.posts = [*((p, True) for p in posts), *((p, False) for p in untagged)]
        self.id = 0
        self.asked: list[tuple[str, int, int | None]] = []

    def search(
        self, kind, *, ids=None, season=None, episode=None, query=None, offset=0, limit=100, **_
    ):
        self.asked.append(("id" if ids else str(query), offset, episode))
        found = [p for p, tagged in self.posts if tagged or not ids]
        if season is not None:
            found = [p for p in found if f".S{season:02d}" in p]
        if episode is not None:
            found = [p for p in found if f"E{episode:02d}." in p]
        if season is None and query:
            wanted = re.sub(r"\W+", ".", query) + "."
            found = [p for p in found if p.startswith(wanted)]
        return [self._item(p) for p in found[offset : offset + limit]]

    def _item(self, name: str) -> NewznabItem:
        return NewznabItem(
            title=name, guid=f"guid-{self.id}-{name}", link="https://dl.example.invalid/get",
            size=2 * 1024**3, pubdate=START - timedelta(days=20), indexer_id=self.id,
            categories=(), grabs=None, tvdbid=None, imdbid=None, tmdbid=None, tvmazeid=None,
        )  # fmt: skip


class _Grabber:
    """Each grab is on the disk at once."""

    def __init__(self, world: _World) -> None:
        self.world = world
        self.names: list[str] = []

    def grab(self, verdict, ctx, **_):
        c = verdict.candidate
        self.names.append(c.name)
        now = self.world.now.isoformat()
        fields = {"quality_name": "WEBDL-1080p"}
        if ctx.unit.kind == "tv":
            store.add_episode_file(get_db(), c.episode_ids, f"{c.name}.mkv", now, **fields)
        else:
            store.add_movie_file(get_db(), ctx.unit.title_id, f"{c.name}.mkv", now, **fields)
        return f"ref-{len(self.names)}"


class _World:
    def __init__(self, conn) -> None:
        self.conn = conn
        self.now = START
        self.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: self.now)
        self.grabber = _Grabber(self)
        self.runner: SearchRunner | None = None

    def _profile(self, kind: str) -> int:
        return self.conn.execute(
            "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
            " max_quality) VALUES (?, ?, 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p')",
            (f"Example {kind}", kind),
        ).lastrowid

    def season(self, episodes: int) -> Unit:
        series = store.add_series(
            self.conn, tmdb_id=901, title="Example Show", now=START.isoformat(), tvdb_id=4242,
            profile_id=self._profile("tv"),
        )  # fmt: skip
        aired = (START - timedelta(days=30)).isoformat()
        for n in range(1, episodes + 1):
            store.add_episode(self.conn, series, 1, n, air_date_utc=aired)
        return Unit("tv", series, 1)

    def films(self, count: int) -> list[Unit]:
        profile = self._profile("movie")
        return [
            Unit("movie", store.add_movie(
                self.conn, tmdb_id=700 + n, title=f"Example Film {n}", now=START.isoformat(),
                year=2019, imdb_id=f"tt{n:07d}", profile_id=profile,
            ))
            for n in range(count)
        ]  # fmt: skip

    def start(self, *indexers: _Indexer, limits: tuple[int | None, ...] = ()) -> None:
        slots = []
        for n, indexer in enumerate(indexers):
            indexer.id = self.conn.execute(
                "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
                " VALUES (?, ?, 'x', ?)",
                (f"indexer-{n}", f"https://indexer-{n}.example.invalid", START.isoformat()),
            ).lastrowid
            limit = limits[n] if limits else None
            slots.append(IndexerSlot(indexer.id, f"Indexer {n}", indexer, daily_query_limit=limit))
        self.conn.commit()
        self.runner = SearchRunner(
            slots, self.status, self.grabber, clock=lambda: self.now,
            per_indexer_s=2.0, deadline_s=3.0,
        )  # fmt: skip
        self.runner.start()

    def press(self, unit: Unit) -> None:
        self.runner.press(unit)
        for _ in range(400):
            left = self.conn.execute(
                "SELECT COUNT(*) FROM engine_search_jobs WHERE finished_at IS NULL"
            ).fetchone()[0]
            if not left:
                return
            time.sleep(0.01)
        raise AssertionError("the press did not end")

    def run(self, days: float) -> None:
        """The engine's ticks, an hour apart."""
        end = self.now + timedelta(days=days)
        while self.now < end:
            ticker.queue_due(self.conn, self.now)
            ticker.search_tick(self.conn, self.runner, self.now, cap=500)
            self.now += timedelta(hours=1)

    def missing(self) -> int:
        return self.conn.execute(
            "SELECT (SELECT COUNT(*) FROM engine_episodes WHERE file_id IS NULL)"
            " + (SELECT COUNT(*) FROM engine_movies WHERE file_id IS NULL)"
        ).fetchone()[0]


@pytest.fixture
def world(conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    w = _World(conn)
    yield w
    if w.runner is not None:
        w.runner.stop()


def _posts(episodes: int, each: int) -> list[str]:
    return [EPISODE.format(n=n, g=g) for n in range(episodes, 0, -1) for g in range(each)]


# === What is found ===


def test_a_season_with_more_posts_than_a_page_is_found_whole_by_one_press(world):
    unit = world.season(22)
    indexer = _Indexer(*_posts(22, 8))
    world.start(indexer)

    world.press(unit)

    assert world.missing() == 0
    # The press takes what its first page has; the rest asks that page again, then the next.
    assert [offset for _, offset, _ in indexer.asked] == [0, 0, 100]


def test_a_season_with_more_posts_than_any_search_reads_is_found_whole_in_time(world):
    # The first five episodes are nowhere, and must not keep the search from the next ones.
    world.season(16)
    indexer = _Indexer(*(p for p in _posts(16, 60) if not re.search(r"E0[1-5]\.", p)))
    world.start(indexer)

    world.run(days=4)

    assert world.missing() == 5


class _ByDate(_Indexer):
    """Knows its posts by the year and the day in their names alone."""

    def search(self, kind, *, season=None, episode=None, **asked):
        page = super().search(kind, episode=None, **asked)
        self.asked[-1] = (*self.asked[-1][:2], episode)
        day = f".{season}." + (str(episode).replace("/", ".") + "." if episode else "")
        return [item for item in page if day in item.title]


def test_a_nightly_show_posted_by_date_is_found_for_one_query_more(world):
    unit = world.season(1)
    nights = [START - timedelta(days=n) for n in range(10, 0, -1)]
    for n, night in enumerate(nights, 2):
        store.add_episode(
            world.conn,
            unit.title_id,
            1,
            n,
            air_date_utc=night.isoformat(),
            aired_on=night.date().isoformat(),
            monitored=0,
        )
    last = nights[-1]
    world.conn.execute(
        "UPDATE engine_episodes SET monitored = episode_number = 11 WHERE series_id = ?",
        (unit.title_id,),
    )
    names = [f"Example.Show.{night:%Y.%m.%d}.Some.Guest.1080p.WEB-DL.x264-GRP" for night in nights]
    indexer = _ByDate(*names)
    world.start(indexer)

    world.press(unit)

    assert world.grabber.names == [names[-1]]
    assert sorted(str(asked) for _, _, asked in indexer.asked) == [f"{last:%m/%d}", "11"]


def test_a_good_copy_behind_a_page_of_bad_ones_is_found(world):
    [film] = world.films(1)
    good = FILM.format(n=0, g=1)
    indexer = _Indexer(*(CAM.format(n=0, g=g) for g in range(150)), good)
    world.start(indexer)

    world.press(film)

    assert world.grabber.names == [good]


def test_a_post_that_carries_no_id_is_found_by_its_name_and_judged_like_any_other(world):
    [film] = world.films(1)
    good, other = FILM.format(n=0, g=1), "Example.Film.0.2019.Extra.1080p.WEB-DL.x264-GRP"
    world.start(_Indexer(untagged=(other, CAM.format(n=0, g=2), good)))

    world.press(film)

    assert world.grabber.names == [good]


def test_a_post_that_carries_no_id_is_found_without_a_press(world):
    world.films(1)
    world.start(_Indexer(untagged=(FILM.format(n=0, g=1),)))

    world.run(days=0.1)

    assert world.missing() == 0


def test_a_post_that_carries_no_id_is_in_the_list_a_person_picks_from(world):
    world.films(1)
    good = FILM.format(n=0, g=1)
    world.start(_Indexer(untagged=(good,)))

    assert [r.name for r in world.runner.search_releases(TitleKey("movie", 700))] == [good]


# === What it costs ===


def test_a_press_for_a_common_film_asks_once(world):
    [film] = world.films(1)
    indexer = _Indexer(*(FILM.format(n=0, g=g) for g in range(300)))
    world.start(indexer)

    world.press(film)

    assert world.missing() == 0
    assert len(indexer.asked) == 1


def test_a_press_for_a_season_with_a_pack_asks_once(world):
    unit = world.season(22)
    indexer = _Indexer(PACK, *_posts(22, 8))
    world.start(indexer)

    world.press(unit)

    assert world.grabber.names == [PACK]
    assert len(indexer.asked) == 1


def test_a_title_nobody_has_costs_one_more_query_a_press_and_few_a_week(world):
    [film] = world.films(1)
    indexer = _Indexer()
    world.start(indexer)

    world.press(film)
    assert [how for how, _, _ in indexer.asked] == ["id", "Example Film 0 2019"]

    indexer.asked.clear()
    world.run(days=10)
    how = Counter("id" if a == "id" else "name" for a, _, _ in indexer.asked)
    assert how["id"] <= 17
    assert how["name"] <= how["id"] // 4 + 1


def test_a_title_with_only_bad_copies_is_asked_for_a_few_pages_at_most(world):
    [film] = world.films(1)
    indexer = _Indexer(*(CAM.format(n=0, g=g) for g in range(1000)))
    world.start(indexer)

    world.press(film)

    assert len(indexer.asked) <= 7
    assert max(offset for _, offset, _ in indexer.asked) == 200


def test_an_indexer_that_repeats_its_first_page_is_asked_for_no_third(world):
    [film] = world.films(1)

    class _Stuck(_Indexer):
        def search(self, kind, *, offset=0, **kw):
            found = super().search(kind, offset=0, **kw)
            self.asked[-1] = (self.asked[-1][0], offset, None)
            return found

    indexer = _Stuck(*(CAM.format(n=0, g=g) for g in range(150)))
    world.start(indexer)

    world.press(film)

    assert [offset for how, offset, _ in indexer.asked if how == "id"] == [0, 100]


def test_a_better_copy_of_a_file_already_there_is_not_looked_for_further(world):
    [film] = world.films(1)
    store.add_movie_file(
        world.conn, film.title_id, "a.mkv", START.isoformat(), quality_name="HDTV-720p"
    )
    indexer = _Indexer(*(CAM.format(n=0, g=g) for g in range(150)))
    world.start(indexer)

    world.press(film)

    assert len(indexer.asked) == 1


# === Daily limits ===


class _ById(_Indexer):
    """Notes which film each query was for."""

    def __init__(self) -> None:
        super().__init__()
        self.films: list[str] = []

    def search(self, kind, *, ids=None, query=None, **kw):
        self.films.append(str(query))
        return super().search(kind, ids=ids, query=query, **kw)


def test_every_film_is_asked_for_within_days_however_few_queries_a_day_there_are(world):
    world.films(100)
    indexer = _ById()
    world.start(indexer, limits=(60,))

    world.run(days=3)

    assert len(set(indexer.films)) == 100


def test_an_indexer_with_a_limit_is_asked_for_every_film_beside_one_with_none(world):
    world.films(40)
    limited, free = _ById(), _ById()
    world.start(limited, free, limits=(20, None))

    world.run(days=6)

    assert len(set(limited.films)) == 40
    # Its films are not asked of the other any more often for it.
    assert max(Counter(free.films).values()) <= 16


def test_searches_a_limit_stopped_wait_and_go_first_the_next_day(world):
    films = world.films(3)
    indexer = _ById()
    world.start(indexer, limits=(3,))
    for film in films:
        search_state.enqueue(world.conn, film, "backlog", world.now.isoformat())

    while world.runner.run_next() is not None:
        pass
    assert [f[-6] for f in indexer.films] == ["0", "1"]
    progress = search_state.search_progress(world.conn, films[2])
    assert (progress.searches, progress.last_searched_at) == (0, None)

    world.now += timedelta(days=1)
    search_state.enqueue(world.conn, films[0], "backlog", world.now.isoformat())
    world.runner.run_next()
    assert indexer.films[-1] == "Example Film 2 2019"


def test_a_press_still_runs_while_only_the_share_kept_for_presses_is_left(world):
    films = world.films(2)
    indexer = _Indexer(FILM.format(n=1, g=0))
    world.start(indexer, limits=(10,))
    for _ in range(8):
        world.status.record_query(indexer.id)
    search_state.enqueue(world.conn, films[0], "backlog", world.now.isoformat())
    # Left waiting by a restart, so the tick is what runs it.
    search_state.enqueue(world.conn, films[1], "press", world.now.isoformat())

    assert world.runner.run_next() == "grabbed"
    assert world.runner.run_next() is None


def test_a_press_the_limit_stopped_is_searched_for_when_the_day_is_over(world):
    [film] = world.films(1)
    indexer = _Indexer(FILM.format(n=0, g=0))
    world.start(indexer, limits=(10,))
    for _ in range(10):
        world.status.record_query(indexer.id)
    world.press(film)
    assert world.missing() == 1

    world.run(days=0.5)
    assert indexer.asked == []
    world.run(days=0.1)
    assert world.missing() == 0
