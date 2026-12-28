"""What can be found is found, however many posts a title has and however few queries a day an
indexer allows, and an indexer is asked more only when its first answer settled nothing."""

from __future__ import annotations

import re
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import EngineUnavailable, GrabRefused, TitleKey
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.indexers.newznab import (
    NewznabItem,
    NewznabPage,
    NewznabRateLimitedError,
    NewznabUnsupportedSearchError,
)
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.live import engine, ticker
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.search.runner import SearchRunner, take_query
from mediaman.platform.db import get_db
from tests.helpers.grabbers import grabber_for
from tests.helpers.status_store import InMemoryStatusStore

from .test_runner import _Client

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
            categories=(), tvdbid=None, imdbid=None, tmdbid=None,
        )  # fmt: skip


class _Grabber:
    """Each grab is on the disk at once, but for what a resting indexer offers or is refused."""

    def __init__(self, world: _World) -> None:
        self.world = world
        self.names: list[str] = []
        self.refused: set[str] = set()

    def grab(self, verdict, ctx, **_):
        c = verdict.candidate
        if self.world.status.is_blocked(c.indexer_id):
            raise EngineUnavailable("the indexer rests")
        if c.name in self.refused:
            raise GrabRefused(c.name)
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
        self.reads = 0

    def clock(self) -> datetime:
        """No two readings alike."""
        self.reads += 1
        return self.now + timedelta(microseconds=self.reads)

    def _profile(self, kind: str) -> int:
        return self.conn.execute(
            "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
            " max_quality) VALUES (?, ?, 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p')",
            (f"Example {kind}", kind),
        ).lastrowid

    def season(self, episodes: int, *, last_airs: datetime | None = None) -> Unit:
        series = store.add_series(
            self.conn, tmdb_id=901, title="Example Show", now=START.isoformat(), tvdb_id=4242,
            profile_id=self._profile("tv"),
        )  # fmt: skip
        aired = (START - timedelta(days=30)).isoformat()
        for n in range(1, episodes + 1):
            late = last_airs is not None and n == episodes
            at = last_airs.isoformat() if late else aired
            store.add_episode(self.conn, series, 1, n, air_date_utc=at)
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
            # No feed is read here, so none of a limit is held for one.
            slots.append(
                IndexerSlot(
                    indexer.id, f"Indexer {n}", indexer, daily_query_limit=limit, rss_enabled=False
                )
            )
        self.conn.commit()
        self._slots = slots
        self.restart()

    def spend_automatic(self, count: int) -> None:
        """*count* of the first indexer's queries of the day that nobody pressed for."""
        for _ in range(count):
            assert take_query(self.conn, self.status, self._slots[0], pressed=False)

    def restart(self) -> None:
        if self.runner is not None:
            self.runner.stop()
        # Real seconds, of which a busy machine may need many.
        self.runner = SearchRunner(
            self._slots, self.status, self.grabber, clock=self.clock,
            per_indexer_s=60.0, deadline_s=90.0,
        )  # fmt: skip
        self.runner.start()

    def press(self, unit: Unit) -> None:
        self.runner.press(unit)
        give_up = time.monotonic() + 120
        while time.monotonic() < give_up:
            left = self.conn.execute(
                "SELECT COUNT(*) FROM engine_search_jobs WHERE finished_at IS NULL"
            ).fetchone()[0]
            if not left:
                return
            time.sleep(0.01)
        raise AssertionError("the press did not end")

    def run(self, days: float, *, step: timedelta = timedelta(hours=1)) -> None:
        """The engine's ticks, *step* apart."""
        end = self.now + timedelta(days=days)
        while self.now < end:
            ticker.queue_due(self.conn, self.now)
            ticker.search_tick(self.conn, self.runner, self.now, cap=500)
            self.now += step

    def missing(self) -> int:
        return self.conn.execute(
            "SELECT (SELECT COUNT(*) FROM engine_episodes WHERE file_id IS NULL)"
            " + (SELECT COUNT(*) FROM engine_movies WHERE file_id IS NULL)"
        ).fetchone()[0]


@pytest.fixture
def world(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    # Searches wait until a download client is set up.
    conn.execute(
        "INSERT INTO engine_download_clients (kind, name, url)"
        " VALUES ('stand-in', 'client', 'http://client.example.invalid')"
    )
    w = _World(conn)
    w.folder = tmp_path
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


def _nightly(world) -> tuple[Unit, date]:
    """A show on every night, of which only the last one's episode is wanted."""
    unit = world.season(1)
    nights = [START - timedelta(days=n) for n in range(10, 0, -1)]
    for n, night in enumerate(nights, 2):
        store.add_episode(
            world.conn, unit.title_id, 1, n, air_date_utc=night.isoformat(),
            aired_on=night.date().isoformat(), monitored=int(n == 11),
        )  # fmt: skip
    world.conn.execute(
        "UPDATE engine_episodes SET monitored = 0 WHERE series_id = ? AND episode_number = 1",
        (unit.title_id,),
    )
    world.conn.commit()
    return unit, nights[-1].date()


def _dated(night: date) -> str:
    return f"Example.Show.{night:%Y.%m.%d}.Some.Guest.1080p.WEB-DL.x264-GRP"


def test_a_nightly_show_posted_by_date_is_found_for_one_query_more(world):
    unit, last = _nightly(world)
    indexer = _ByDate(_dated(last - timedelta(days=1)), _dated(last))
    world.start(indexer)

    world.press(unit)

    assert world.grabber.names == [_dated(last)]
    assert sorted(str(asked) for _, _, asked in indexer.asked) == [f"{last:%m/%d}", "11"]


def test_a_search_by_date_the_daily_limit_cut_short_was_not_made_and_keeps_its_place(world):
    """The limit leaves it one of its two queries: by the number or by the date."""
    unit, last = _nightly(world)
    indexer = _ByDate()
    world.start(indexer, limits=(2,))
    search_state.enqueue(world.conn, unit, "backlog", START.isoformat())

    assert world.runner.run_next() == search_state.DAILY_LIMIT

    assert len(indexer.asked) == 1
    progress = search_state.search_progress(world.conn, unit)
    # It waits for the limit to start again, so nothing looks meanwhile.
    assert (progress.searches, progress.outcome, progress.looking) == (0, "daily_limit", False)
    # As the Downloads list counts it.
    told, in_vain = engine._progress(world.conn, [unit], world.runner.waited_for())
    assert (told, in_vain) == ({unit: progress}, set())


def test_a_good_copy_behind_a_page_of_bad_ones_is_found(world):
    [film] = world.films(1)
    good = FILM.format(n=0, g=1)
    indexer = _Indexer(*(CAM.format(n=0, g=g) for g in range(150)), good)
    world.start(indexer)

    world.press(film)

    assert world.grabber.names == [good]


def test_a_film_found_on_a_later_page_is_not_asked_for_without_its_year_too(world):
    [film] = world.films(1)
    world.conn.execute("UPDATE engine_movies SET release_years = '2019,2020'")
    good = FILM.format(n=0, g=1)
    indexer = _Indexer(*(CAM.format(n=0, g=g) for g in range(150)), good)
    world.start(indexer)

    world.press(film)

    assert world.grabber.names == [good]
    assert [how for how, _, _ in indexer.asked] == ["id", "id"]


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


def _shares_its_name(world, episodes: int = 3) -> None:
    """Another show of the season's name, whose posts an indexer gives for this one's id too."""
    now, aired = START.isoformat(), (START - timedelta(days=400)).isoformat()
    other = store.add_series(
        world.conn, tmdb_id=902, title="Example Show (2019)", now=now, year=2019
    )
    for n in range(1, episodes + 1):
        store.add_episode(world.conn, other, 1, n, air_date_utc=aired, title=f"The Part of {n}")
    # Nothing of it is wanted, or missing.
    world.conn.execute("UPDATE engine_series SET monitored = 0 WHERE id = ?", (other,))
    show = world.conn.execute("SELECT id FROM engine_series WHERE tmdb_id = 901").fetchone()[0]
    store.add_alias(world.conn, "series", show, "Example Show UK", "tmdb")
    namesakes.link(world.conn)
    world.conn.commit()


@pytest.mark.parametrize("pressed", [True, False])
def test_posts_that_may_be_another_shows_do_not_end_the_look_for_those_that_say(world, pressed):
    unit = world.season(3)
    _shares_its_name(world)
    says = [f"Example.Show.UK.S01E{n:02d}.720p.WEB-DL.x264-GRP" for n in (1, 2)]
    silent = [EPISODE.format(n=n, g=1) for n in (1, 2, 3)]
    # The first is seen at once, by its id, and must not end the look for the second either.
    world.start(_Indexer(*silent, says[0], untagged=(says[1],)))

    if pressed:
        world.press(unit)
    else:
        search_state.enqueue(world.conn, unit, "new_episode", START.isoformat())
        world.runner.run_next()
        world.conn.execute("UPDATE engine_episodes SET file_id = NULL")
        world.conn.commit()
        world.grabber.names.clear()
        search_state.enqueue(world.conn, unit, "new_episode", START.isoformat())
        world.runner.run_next()

    # What nothing surer brings is taken all the same.
    assert sorted(world.grabber.names) == sorted([*says, silent[2]])


@pytest.mark.parametrize("shared", [False, True])
def test_posts_that_may_be_another_shows_cost_no_other_episode_its_own_question(world, shared):
    unit = world.season(16)
    if shared:
        _shares_its_name(world, 16)
    # More posts than any search reads: what they leave out is asked for an episode at a time.
    world.start(_Indexer(*_posts(16, 60)))
    world.press(unit)
    assert len(world.grabber.names) == 9


def test_a_post_that_carries_no_id_is_in_the_list_a_person_picks_from(world):
    world.films(1)
    good = FILM.format(n=0, g=1)
    world.start(_Indexer(untagged=(good,)))

    assert [r.name for r in world.runner.search_releases(TitleKey("movie", 700))] == [good]


def _known_as(world, unit: Unit, alias: str) -> None:
    """The title had this name when its folder was made."""
    kind = "movie" if unit.kind == "movie" else "series"
    # A folder that is there: one that is missing holds its searches back.
    library = world.folder / kind
    (library / alias).mkdir(parents=True, exist_ok=True)
    root = world.conn.execute(
        "INSERT INTO engine_root_folders (kind, path, added_at) VALUES (?, ?, ?)"
        " ON CONFLICT DO UPDATE SET path = excluded.path RETURNING id",
        ("movie" if kind == "movie" else "tv", str(library), START.isoformat()),
    ).fetchone()[0]
    store.add_alias(world.conn, kind, unit.title_id, alias, "tmdb")
    store.set_title_path(world.conn, kind, unit.title_id, root, alias)


OLD_FILM = "Former.Film.2019.1080p.WEB-DL.x264-GRP"


def test_a_film_posted_under_its_other_name_is_found_once_its_own_name_found_nothing(world):
    [film] = world.films(1)
    _known_as(world, film, "Former Film")
    indexer = _Indexer(untagged=(OLD_FILM,))
    world.start(indexer)

    world.press(film)

    assert world.grabber.names == [OLD_FILM]
    asked = [how for how, _, _ in indexer.asked]
    assert asked == ["id", "Example Film 0 2019", "Former Film 2019"]


def test_an_indexer_that_searches_by_words_alone_is_asked_by_the_other_name_too(world):
    class _WordsOnly(_Indexer):
        def search(self, kind, *, ids=None, **kw):
            return NewznabPage(super().search(kind, **kw))

    [film] = world.films(1)
    _known_as(world, film, "Former Film")
    indexer = _WordsOnly(OLD_FILM)
    world.start(indexer)

    world.press(film)

    assert world.grabber.names == [OLD_FILM]
    assert [how for how, _, _ in indexer.asked] == ["Example Film 0 2019", "Former Film 2019"]


def test_a_renamed_anime_is_found_under_the_name_it_had_without_a_press(world):
    unit = world.season(2)
    world.conn.execute("UPDATE engine_series SET series_type = 'anime'")
    _known_as(world, unit, "Former Show")
    old = [f"Former.Show.S01E{n:02d}.1080p.WEB-DL.x264-GRP" for n in (1, 2)]

    class _Named(_Indexer):
        def search(self, kind, *, season=None, query=None, ids=None, **kw):
            found = super().search(kind, ids=ids, query=query, **kw)
            # A query of a season is by the show's name too, where it carries no id.
            return found if ids or season is None else []

    world.start(_Named(untagged=tuple(old)))

    world.run(days=2)

    assert sorted(world.grabber.names) == old


def test_a_new_episode_is_not_asked_for_by_another_name_until_it_is_a_day_old(world):
    unit = world.season(1, last_airs=START)
    _known_as(world, unit, "Former Show")
    indexer = _Indexer()
    world.start(indexer)

    world.run(days=1)
    # The season is asked for by its own name meanwhile.
    assert {how for how, _, _ in indexer.asked} == {"id", "Example Show"}

    world.run(days=9)
    assert "Former Show" in {how for how, _, _ in indexer.asked}


@pytest.mark.parametrize("theirs", ["Former Show", "Third Show"], ids=["its name", "an alias"])
def test_a_name_another_title_of_the_library_is_known_by_is_never_asked_by(world, theirs):
    unit = world.season(3)
    _known_as(world, unit, "Former Show")
    other = store.add_series(
        world.conn, tmdb_id=950, title=theirs, now=START.isoformat(), monitored=0
    )
    if theirs != "Former Show":
        store.add_alias(world.conn, "series", other, "Former Show", "tmdb")
    indexer = _Indexer()
    world.start(indexer)

    world.press(unit)

    assert {how for how, _, _ in indexer.asked} == {"id", "Example Show"}


def test_a_name_only_a_source_lists_is_not_asked_by(world):
    unit = world.season(3)
    store.add_alias(world.conn, "series", unit.title_id, "Former Show", "tmdb")
    indexer = _Indexer(untagged=("Former.Show.S01E01.1080p.WEB-DL.x264-GRP",))
    world.start(indexer)

    world.press(unit)

    assert {how for how, _, _ in indexer.asked} == {"id", "Example Show"}


def test_a_film_its_own_name_finds_is_not_asked_for_by_another(world):
    [film] = world.films(1)
    _known_as(world, film, "Former Film")
    indexer = _Indexer(untagged=(FILM.format(n=0, g=1), OLD_FILM))
    world.start(indexer)

    world.press(film)

    assert [how for how, _, _ in indexer.asked] == ["id", "Example Film 0 2019"]


def test_what_the_first_page_held_is_grabbed_before_an_indexer_out_of_requests_rests(world):
    world.season(4)

    class _OnePage(_Indexer):
        def search(self, kind, *, offset=0, **kw):
            if offset:
                raise NewznabRateLimitedError("request limit reached")
            return super().search(kind, offset=offset, **kw)

    indexer = _OnePage(*(p for p in _posts(4, 60) if not re.search(r"E0[12]\.", p)))
    world.start(indexer)

    world.run(days=0.01)

    assert world.missing() == 2
    assert world.status.get(indexer.id).disabled_until == START + timedelta(hours=1)


def test_a_release_picked_from_the_list_is_grabbed_though_reading_the_list_met_the_indexers_limit(
    world,
):
    world.season(2)  # the second episode is nowhere, so the list is read on

    class _OnePage(_Indexer):
        def search(self, kind, *, offset=0, **kw):
            if offset:
                raise NewznabRateLimitedError("request limit reached")
            return super().search(kind, offset=offset, **kw)

        def fetch_nzb(self, url):
            return b"<nzb>example</nzb>"

    indexer, client = _OnePage(*_posts(1, 150)), _Client()
    world.start(indexer)
    [pick, *_] = world.runner.search_releases(TitleKey("tv", 901), 1)
    assert world.status.is_blocked(indexer.id)
    slots = {s.id: s for s in world._slots}
    grabber = grabber_for(client, slots, world.status, clock=world.clock)
    engine = LiveEngine(
        SimpleNamespace(connect=lambda: world.conn, grabber=grabber, runner=world.runner)
    )

    engine.grab(pick, picked=True)

    assert [name for name, *_ in client.adds] == [pick.name]


def test_a_release_deleted_by_hand_does_not_keep_a_search_from_looking_further(world):
    [film] = world.films(1)
    deleted, other = FILM.format(n=0, g="A"), FILM.format(n=0, g="B")
    world.conn.commit()
    grab = state.begin_grab(
        world.conn, tracking_id="track-1", kind="movie", title_id=film.title_id,
        release_title=deleted, origin="backlog", now=START.isoformat(), movie_id=film.title_id,
    )  # fmt: skip
    assert failures.job_deleted(world.conn, grab, now=START.isoformat())
    world.grabber.refused.add(deleted)
    world.start(_Indexer(deleted, *(CAM.format(n=0, g=g) for g in range(120)), other))

    world.run(days=0.1)

    assert world.grabber.names == [other]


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


@pytest.mark.parametrize("other", [[], ["Former Film"]], ids=["one name", "another name"])
def test_a_title_nobody_has_costs_a_query_more_a_press_for_each_name_and_few_a_week(world, other):
    [film] = world.films(1)
    for name in other:
        _known_as(world, film, name)
    indexer = _Indexer()
    world.start(indexer)

    world.press(film)
    named = ["Example Film 0 2019", *(f"{name} 2019" for name in other)]
    assert [how for how, _, _ in indexer.asked] == ["id", *named]

    indexer.asked.clear()
    world.run(days=10)
    how = Counter("id" if a == "id" else "name" for a, _, _ in indexer.asked)
    assert how["id"] <= 17
    assert how["name"] <= how["id"] // 4 + 1


@pytest.mark.parametrize("a_day", [10, 8], ids=["a search a week", "a search in two or three"])
def test_a_backlog_too_long_for_its_days_gets_to_each_titles_other_name(world, a_day):
    for film in world.films(50):
        _known_as(world, film, f"Former Film {film.title_id}")

    class _Known(_ById):
        def search(self, kind, *, ids=None, query=None, **kw):
            if not ids:
                named.add(query)
            return super().search(kind, ids=ids, query=query, **kw)

    named: set[str] = set()
    world.start(_Known(), limits=(a_day,))

    # At eight a day a title's turn comes every three weeks or so, its other name after some 100 days.
    world.run(days=110, step=timedelta(hours=3))

    assert sum(q.startswith("Former") for q in named) == 50
    assert sum(q.startswith("Example") for q in named) == 50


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
    world.start(indexer, limits=(96,))

    world.run(days=3)

    assert len(set(indexer.films)) == 100


def test_an_indexer_with_a_limit_is_asked_for_every_film_beside_one_with_none_and_through_restarts(
    world,
):
    world.films(40)
    limited, free = _ById(), _ById()
    world.start(limited, free, limits=(20, None))

    for _ in range(6):
        world.run(days=1)
        world.restart()

    assert len(set(limited.films)) == 40
    # Its films are not asked of the other any more often for it.
    assert max(Counter(free.films).values()) <= 16


def test_of_two_indexers_the_one_with_the_smaller_limit_is_asked_for_every_film_too(world):
    world.films(60)
    more, less = _ById(), _ById()
    world.start(more, less, limits=(80, 40))

    world.run(days=6)

    assert (len(set(more.films)), len(set(less.films))) == (60, 60)


def test_an_indexer_that_cannot_answer_for_a_film_it_owes_does_not_have_the_others_asked_on(world):
    [film] = world.films(1)

    class _Unable(_Indexer):
        def search(self, kind, **_):
            raise NewznabUnsupportedSearchError("no such search")

    unable, free = _Unable(), _ById()
    world.start(unable, free, limits=(10, None))
    world.spend_automatic(5)

    world.run(days=2)

    assert 1 < len(free.films) <= 14
    assert search_state.search_progress(world.conn, film).searches <= 11


def test_a_film_that_came_meanwhile_is_not_searched_for_at_the_indexer_that_owed_it(world):
    [film] = world.films(1)
    limited, free = _Indexer(), _Indexer()
    world.start(limited, free, limits=(10, None))
    world.spend_automatic(5)
    world.run(days=0.1)
    now = world.now.isoformat()
    store.add_movie_file(world.conn, film.title_id, "a.mkv", now, quality_name="WEBDL-1080p")

    world.run(days=1)

    assert free.asked and limited.asked == []


@pytest.mark.parametrize("hour", [1, 13, 20])
def test_a_new_episode_is_found_at_once_at_any_hour_however_long_the_backlog(world, hour):
    airs = START.replace(day=3, hour=hour)

    class _Later(_Indexer):
        def search(self, kind, **kw):
            return super().search(kind, **kw) if world.now > airs else []

    world.films(200)
    world.season(1, last_airs=airs)
    world.start(_Later(EPISODE.format(n=1, g=1)), limits=(60,))

    world.run(days=(airs - START) / timedelta(days=1))
    world.run(days=0.1)

    assert world.grabber.names == [EPISODE.format(n=1, g=1)]


def test_an_evening_of_new_episodes_is_served_within_the_hour_beside_a_backlog(world):
    airs = START.replace(day=3, hour=20)
    names = [f"Example.Show.{n}.S01E01.1080p.WEB-DL.x264-GRP" for n in range(5)]
    # Films with only bad copies, so that each of their searches costs several queries.
    bad = [CAM.format(n=n, g=g) for n in range(25) for g in range(300)]

    class _Evening(_Indexer):
        def search(self, kind, *, ids, offset=0, **kw):
            if not ids:
                return []
            if "tvdbid" not in ids:
                film = int(ids["imdbid"][2:])
                return [self._item(p) for p in bad[300 * film :][offset : offset + 100]]
            n = ids["tvdbid"] - 4000
            posted = world.now >= airs + timedelta(minutes=40)
            return [self._item(names[n])] if posted and not offset else []

    # Titles that had other names, which their searches could go on to.
    for film in world.films(25):
        _known_as(world, film, f"Former Film {film.title_id}")
    profile = world._profile("tv")
    for n in range(5):
        series = store.add_series(
            world.conn, tmdb_id=900 + n, title=f"Example Show {n}", now=START.isoformat(),
            tvdb_id=4000 + n, profile_id=profile,
        )  # fmt: skip
        store.add_episode(world.conn, series, 1, 1, air_date_utc=airs.isoformat())
        _known_as(world, Unit("tv", series, 1), f"Former Show {n}")
    world.start(_Evening(), limits=(160,))
    world.now = airs - timedelta(hours=20)

    world.run(days=21.25 / 24, step=timedelta(minutes=15))

    assert set(names) <= set(world.grabber.names)


def test_a_new_episode_waits_for_no_indexer_at_its_limit_that_its_season_was_owed_by(world):
    airs = START + timedelta(hours=4)

    class _Later(_Indexer):
        def search(self, kind, **kw):
            return super().search(kind, **kw) if world.now > airs else []

    world.season(2, last_airs=airs)  # the first episode is nowhere
    limited, free = _Indexer(), _Later(EPISODE.format(n=2, g=1))
    world.start(limited, free, limits=(10, None))
    world.spend_automatic(5)

    world.run(days=5 / 24, step=timedelta(minutes=15))

    assert world.grabber.names == [EPISODE.format(n=2, g=1)]
    assert limited.asked == []


def test_searches_a_limit_stopped_wait_and_go_first_the_next_day(world):
    world.now = START.replace(hour=23)
    films = world.films(3)
    indexer = _ById()
    world.start(indexer, limits=(5,))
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
    world.spend_automatic(5)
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


def test_a_press_held_for_its_librarys_disk_is_not_run_while_no_indexer_may_be_asked(
    world, tmp_path
):
    films = world.films(2)
    indexer = _Indexer(FILM.format(n=1, g=0))
    world.start(indexer, limits=(10,))
    for _ in range(10):
        world.status.record_query(indexer.id)
    root = store.add_root_folder(
        world.conn, "movie", str(tmp_path / "films"), world.now.isoformat()
    )
    store.set_title_path(world.conn, "movie", films[0].title_id, root, "Example Film")
    for film in films:
        search_state.enqueue(world.conn, film, "press", world.now.isoformat())

    assert world.runner.run_next() is not None  # the other's, to tell its person of the limit
    assert world.runner.run_next() is None
    assert films[0] in search_state.waiting_units(world.conn)
