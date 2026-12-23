"""The metadata refresh: what a title's sources write, what a failed source leaves, the cap."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.library import namesakes, store, wanted
from mediaman.domain.engine.metadata import refresh
from mediaman.domain.engine.metadata.anime_lists import AnimeEntry, AnimeLookup
from mediaman.domain.engine.metadata.refresh import (
    RETRY_AFTER,
    RefreshSources,
    _recent_episodes,
    airs_by_date,
    refresh_title,
    run_due_refreshes,
)
from mediaman.domain.engine.metadata.tmdb import (
    EpisodeGroupSummary,
    NamedTitle,
    TmdbAuthError,
    TmdbError,
    TmdbRateLimitedError,
    TmdbUnreachableError,
)
from mediaman.domain.engine.metadata.tvmaze import TvmazeError, TvmazeNotFoundError, TvmazeShow
from mediaman.domain.engine.metadata.types import (
    AltTitle,
    EpisodeInfo,
    MovieInfo,
    SeasonInfo,
    SeriesInfo,
)
from mediaman.domain.engine.metadata.xem import XemError
from mediaman.domain.engine.search.context import load_context

NOW = datetime.fromisoformat("2026-03-01T12:00:00+00:00")
LONG_AGO = "2025-01-01T00:00:00+00:00"


def _info(tmdb_id=1, *, runtime=42, status="Returning Series", episodes=3, **extra):
    eps = tuple(
        EpisodeInfo(1, n, title=f"Part {n}", tmdb_episode_id=tmdb_id * 100 + n,
                    air_date_utc=f"2020-01-0{n}")
        for n in range(1, episodes + 1)
    )  # fmt: skip
    return SeriesInfo(
        tmdb_id=tmdb_id,
        title="Example Show",
        status=status,
        runtime_minutes=runtime,
        seasons=(SeasonInfo(1, eps),),
        alt_titles=(AltTitle("Sample Show", "tmdb"),),
        **extra,
    )


class FakeTmdb:
    def __init__(self, conn=None):
        self.conn = conn
        self.series_calls: list[int] = []
        self.infos: dict[int, SeriesInfo] = {}
        self.movies: dict[int, MovieInfo] = {}
        self.error: Exception | None = None
        self.groups: tuple[EpisodeGroupSummary, ...] = ()
        self.tvdb_asked: list[tuple[int, int]] = []
        self.found: tuple[NamedTitle, ...] = ()
        self.named_calls: list[str] = []
        self.some_calls: list[tuple[int, tuple[int, ...]]] = []

    def named(self, name):
        self.named_calls.append(name)
        return self.found

    def named_films(self, name, year):
        self.named_calls.append((name, year))
        return self.found

    def some_seasons(self, tmdb_id, seasons):
        self.some_calls.append((tmdb_id, tuple(seasons)))
        return self.infos[tmdb_id]

    def series(self, tmdb_id):
        # a read must never hold the database
        assert self.conn is None or not self.conn.in_transaction
        self.series_calls.append(tmdb_id)
        if self.error:
            raise self.error
        return self.infos.get(tmdb_id) or _info(tmdb_id)

    def movie(self, tmdb_id):
        assert self.conn is None or not self.conn.in_transaction
        if self.error:
            raise self.error
        return self.movies[tmdb_id]

    def episode_groups(self, tmdb_id):
        return self.groups

    def tvdb_episode_ids(self, tmdb_id, episodes):
        self.tvdb_asked = list(episodes)
        return dict.fromkeys(self.tvdb_asked)


class FakeTvmaze:
    def __init__(self, error=None, seasons=()):
        self.error, self.seasons = error, seasons

    def lookup(self, *, tvdb_id=None, imdb_id=None):
        if self.error:
            raise self.error
        return TvmazeShow(tvmaze_id=77, title="Example Show", tvdb_id=tvdb_id)

    def episodes(self, tvmaze_id):
        if self.error:
            raise self.error
        return self.seasons


class FakeXem:
    def __init__(self, mapping=(), error=None, names=None):
        self._mapping, self.error = mapping, error
        self.names = names or {}
        self.name_reads = 0

    def mapping(self, tvdb_id):
        if self.error:
            raise self.error
        return self._mapping

    def all_names(self):
        self.name_reads += 1
        if self.error:
            raise self.error
        return self.names


class FakeAnime:
    def __init__(self, tmdb=None, tvdb=None):
        self._lookup = AnimeLookup(tvdb or {}, tmdb or {})

    def lookup(self):
        return self._lookup


def _series(conn, tmdb_id=1, **fields):
    return store.add_series(conn, tmdb_id=tmdb_id, title=f"Show {tmdb_id}", now=LONG_AGO, **fields)


def _movie(conn, tmdb_id=500, **fields):
    return store.add_movie(conn, tmdb_id=tmdb_id, title=f"Film {tmdb_id}", now=LONG_AGO, **fields)


def _aliases(conn):
    return [r["alias"] for r in conn.execute("SELECT alias FROM engine_title_aliases ORDER BY id")]


def _sources(conn, **kwargs):
    kwargs.setdefault("tmdb", FakeTmdb(conn))
    return RefreshSources(**kwargs)


# --- one title ---------------------------------------------------------------------------


def test_a_series_refresh_writes_its_episodes_runtime_status_and_names(conn):
    series = _series(conn)
    plan = refresh_title(conn, "series", series, NOW, _sources(conn))
    row = store.get_series(conn, series)
    assert plan is not None and len(plan.episodes) == 3
    assert len(store.list_episodes(conn, series)) == 3
    assert (row["runtime_minutes"], row["status"]) == (42, "Returning Series")
    assert row["last_refreshed_at"] == NOW.isoformat()
    assert _aliases(conn) == ["Show 1", "Sample Show"]  # the name it had, then TMDB's others


def test_a_failed_read_writes_nothing_and_keeps_what_is_stored(conn):
    series = _series(conn, runtime_minutes=30, status="Ended")
    refresh_title(conn, "series", series, NOW, _sources(conn))
    before = [dict(r) for r in store.list_episodes(conn, series)]
    tmdb = FakeTmdb(conn)
    tmdb.error = TmdbError("could not be reached")
    later = NOW + timedelta(days=3)
    assert refresh_title(conn, "series", series, later, _sources(conn, tmdb=tmdb)) is None
    row = store.get_series(conn, series)
    assert row["last_refreshed_at"] == NOW.isoformat()
    assert row["runtime_minutes"] == 42
    assert [dict(r) for r in store.list_episodes(conn, series)] == before


@pytest.mark.parametrize("failing", ["tvmaze", "xem"])
def test_a_refresh_goes_on_when_tvmaze_or_xem_fails(conn, failing):
    series = _series(conn, series_type="anime", tvdb_id=9)
    sources = _sources(
        conn,
        tvmaze=FakeTvmaze(TvmazeError("down") if failing == "tvmaze" else None),
        xem=FakeXem(error=XemError("down") if failing == "xem" else None),
    )
    assert refresh_title(conn, "series", series, NOW, sources) is not None
    assert len(store.list_episodes(conn, series)) == 3


def test_numbers_xem_gave_are_kept_while_it_is_down_and_no_other_count_joins_them(conn):
    series = _series(conn, series_type="anime", tvdb_id=9)
    mapping = tuple(
        EpisodeInfo(1, n, absolute_number=10 + n, scene_season=2, scene_episode=n)
        for n in (1, 2, 3)
    )
    tmdb = FakeTmdb(conn)
    up = _sources(conn, tmdb=tmdb, tvmaze=FakeTvmaze(seasons=_info().seasons), xem=FakeXem(mapping))
    refresh_title(conn, "series", series, NOW, up)

    tmdb.infos[1] = _info(episodes=4)
    down = _sources(
        conn,
        tmdb=tmdb,
        tvmaze=FakeTvmaze(seasons=_info(episodes=4).seasons),
        xem=FakeXem(error=XemError("down")),
    )
    assert refresh_title(conn, "series", series, NOW + timedelta(days=1), down) is not None
    rows = store.list_episodes(conn, series)
    assert [r["absolute_number"] for r in rows] == [11, 12, 13, None]
    assert [r["scene_season"] for r in rows] == [2, 2, 2, None]
    assert not any(r["numbering_review"] for r in rows)


def test_an_anime_added_while_xem_is_down_is_numbered_once_it_answers_within_the_hour(conn):
    series = _series(conn, series_type="anime", tvdb_id=9)
    tmdb = FakeTmdb(conn)
    tmdb.infos[1] = _info(status="Ended")
    tvmaze = FakeTvmaze(seasons=_info().seasons)
    xem = FakeXem(
        tuple(EpisodeInfo(1, n, absolute_number=10 + n, scene_season=2) for n in (1, 2, 3)),
        error=XemError("down"),
    )
    sources = _sources(conn, tmdb=tmdb, tvmaze=tvmaze, xem=xem)

    def numbers():
        return [
            (r["absolute_number"], r["scene_season"]) for r in store.list_episodes(conn, series)
        ]

    refresh_title(conn, "series", series, NOW, sources)
    assert numbers() == [(None, None)] * 3
    xem.error = None
    assert run_due_refreshes(conn, NOW + timedelta(hours=1), 5, sources) == 1
    assert numbers() == [(11, 2), (12, 2), (13, 2)]
    assert run_due_refreshes(conn, NOW + timedelta(hours=2), 5, sources) == 0


def test_an_episode_imported_while_xem_is_down_is_numbered_where_it_lies_once_it_answers(conn):
    series = _series(conn, series_type="anime", tvdb_id=9)
    xem = FakeXem(
        tuple(
            EpisodeInfo(1, n, absolute_number=10 + n, scene_season=2, scene_episode=n)
            for n in (1, 2, 3)
        ),
        error=XemError("down"),
    )
    sources = _sources(conn, tvmaze=FakeTvmaze(seasons=_info().seasons), xem=xem)
    refresh_title(conn, "series", series, NOW, sources)
    episode = store.list_episodes(conn, series)[0]["id"]
    file_id = store.add_episode_file(conn, episode, "Season 01/S01E01.mkv", NOW.isoformat())

    xem.error = None
    run_due_refreshes(conn, NOW + timedelta(hours=1), 5, sources)
    row = store.get_episode(conn, episode)
    assert (row["absolute_number"], row["scene_season"], row["scene_episode"]) == (11, 2, 1)
    assert (row["season_number"], row["episode_number"], row["file_id"]) == (1, 1, file_id)
    assert store.get_episode_file(conn, file_id)["relative_path"] == "Season 01/S01E01.mkv"


def test_an_anime_xem_had_nothing_for_is_numbered_from_the_other_sources_while_it_is_down(conn):
    series = _series(conn, series_type="anime", tvdb_id=9)
    tmdb = FakeTmdb(conn)
    xem = FakeXem()
    refresh_title(conn, "series", series, NOW, _sources(conn, tmdb=tmdb, xem=xem))
    tmdb.infos[1] = _info(episodes=4)
    xem.error = XemError("down")
    sources = _sources(
        conn, tmdb=tmdb, tvmaze=FakeTvmaze(seasons=_info(episodes=4).seasons), xem=xem
    )
    refresh_title(conn, "series", series, NOW + timedelta(days=1), sources)
    assert [r["absolute_number"] for r in store.list_episodes(conn, series)] == [1, 2, 3, 4]


def _taken(conn, series_id, name):
    """The (season, episode) places a release of this name is read as holding."""
    item = NewznabItem(
        title=name, guid=name, link="https://indexer.example.invalid/get", size=None,
        pubdate=None, indexer_id=1, categories=(), grabs=None, tvdbid=None, imdbid=None,
        tmdbid=None, tvmazeid=None,
    )  # fmt: skip
    places = {
        r["id"]: (r["season_number"], r["episode_number"])
        for r in store.list_episodes(conn, series_id)
    }
    ctx = load_context(conn, Unit("tv", series_id), NOW)
    return [places[i] for i in build_candidate(item, ctx).episode_ids]


def test_while_xem_is_down_only_the_first_season_is_taken_by_season_and_episode(conn):
    profile = conn.execute("SELECT id FROM engine_quality_profiles WHERE kind = 'tv'").fetchone()
    series = _series(conn, series_type="anime", tvdb_id=9, profile_id=profile["id"])
    tmdb = FakeTmdb(conn)
    seasons = tuple(
        SeasonInfo(s, (EpisodeInfo(s, 1, tmdb_episode_id=10 + s, air_date_utc="2020-01-01"),))
        for s in (0, 1, 2)
    )
    tmdb.infos[1] = SeriesInfo(tmdb_id=1, title="Example Show", seasons=seasons)
    xem = FakeXem(error=XemError("down"))
    sources = _sources(conn, tmdb=tmdb, xem=xem)
    refresh_title(conn, "series", series, NOW, sources)

    assert _taken(conn, series, "Example.Show.S01E01.1080p.WEB-DL-GRP") == [(1, 1)]
    assert _taken(conn, series, "Example.Show.S02E01.1080p.WEB-DL-GRP") == []
    assert _taken(conn, series, "Example.Show.S00E01.1080p.WEB-DL-GRP") == []
    assert _taken(conn, series, "Example.Show.S02.1080p.WEB-DL-GRP") == []

    xem.error = None
    refresh_title(conn, "series", series, NOW + timedelta(hours=1), sources)
    assert _taken(conn, series, "Example.Show.S02E01.1080p.WEB-DL-GRP") == [(2, 1)]


def test_a_frozen_anime_takes_its_stored_episodes_as_before_while_xem_is_down(conn):
    profile = conn.execute("SELECT id FROM engine_quality_profiles WHERE kind = 'tv'").fetchone()
    series = _series(
        conn, series_type="anime", tvdb_id=9, numbering_source="frozen", profile_id=profile["id"]
    )
    store.add_season(conn, series, 2, True)
    store.add_episode(conn, series, 2, 1, tmdb_episode_id=12, title="Part 1")
    refresh_title(conn, "series", series, NOW, _sources(conn, xem=FakeXem(error=XemError("down"))))
    assert _taken(conn, series, "Example.Show.S02E01.1080p.WEB-DL-GRP") == [(2, 1)]


@pytest.mark.parametrize("known_to_xem", [True, False])
def test_a_frozen_anime_xem_numbers_takes_no_new_episode_while_it_is_down(conn, known_to_xem):
    series = _series(conn, series_type="anime", tvdb_id=9, numbering_source="frozen")
    store.add_season(conn, series, 1, True)
    for n in (1, 2):
        store.add_episode(
            conn, series, 1, n, tmdb_episode_id=100 + n, title=f"Part {n}",
            air_date_utc=f"2020-01-0{n}", absolute_number=n,
        )  # fmt: skip
    tmdb = FakeTmdb(conn)
    tmdb.infos[1] = _info(episodes=2)
    mapping = (EpisodeInfo(1, 3, absolute_number=4),) if known_to_xem else ()
    xem = FakeXem(mapping)
    sources = _sources(conn, tmdb=tmdb, tvmaze=FakeTvmaze(seasons=_info().seasons), xem=xem)
    refresh_title(conn, "series", series, NOW, sources)

    tmdb.infos[1] = _info(episodes=3)
    xem.error = XemError("down")
    refresh_title(conn, "series", series, NOW + timedelta(days=1), sources)
    numbers = [r["absolute_number"] for r in store.list_episodes(conn, series)]
    assert numbers == ([1, 2] if known_to_xem else [1, 2, 3])

    xem.error = None
    refresh_title(conn, "series", series, NOW + timedelta(days=2), sources)
    numbers = [r["absolute_number"] for r in store.list_episodes(conn, series)]
    assert numbers == ([1, 2, 4] if known_to_xem else [1, 2, 3])


def test_xems_scene_names_become_aliases_from_one_read_a_day(conn):
    one = _series(conn, 1, series_type="anime", tvdb_id=9)
    two = _series(conn, 2, tvdb_id=10)  # not an anime
    xem = FakeXem(
        names={
            9: (AltTitle("Scene Name", "xem"), AltTitle("Scene Name Two", "xem", 2)),
            10: (AltTitle("Other Scene Name", "xem"),),
        }
    )
    sources = _sources(conn, xem=xem)
    refresh_title(conn, "series", one, NOW, sources)
    refresh_title(conn, "series", two, NOW, sources)
    found = conn.execute(
        "SELECT title_id, alias, season_number FROM engine_title_aliases"
        " WHERE source = 'xem' ORDER BY id"
    ).fetchall()
    assert [tuple(r) for r in found] == [
        (one, "Scene Name", None),
        (one, "Scene Name Two", 2),
        (two, "Other Scene Name", None),
    ]
    assert xem.name_reads == 1
    refresh_title(conn, "series", one, NOW + timedelta(days=1), sources)
    assert xem.name_reads == 2


def test_tvmaze_not_knowing_the_show_is_not_a_failure(conn):
    series = _series(conn)
    sources = _sources(conn, tvmaze=FakeTvmaze(TvmazeNotFoundError("none")))
    assert refresh_title(conn, "series", series, NOW, sources) is not None
    assert store.get_series(conn, series)["tvmaze_id"] is None


def test_the_tvmaze_id_found_is_kept_for_the_next_refresh(conn):
    series = _series(conn, tvdb_id=9)
    refresh_title(conn, "series", series, NOW, _sources(conn, tvmaze=FakeTvmaze()))
    assert store.get_series(conn, series)["tvmaze_id"] == 77


def test_the_anime_list_that_marks_an_anime_series_absolute_numbers_its_episodes(conn):
    series = _series(conn, series_type="anime")
    anime = FakeAnime({1: (AnimeEntry(1, None, 0, absolute=True),)})
    refresh_title(conn, "series", series, NOW, _sources(conn, anime=anime))
    assert [r["absolute_number"] for r in store.list_episodes(conn, series)] == [1, 2, 3]
    other = _series(conn, tmdb_id=2, series_type="anime")
    refresh_title(conn, "series", other, NOW, _sources(conn, anime=FakeAnime()))
    assert [r["absolute_number"] for r in store.list_episodes(conn, other)] == [None] * 3


def test_the_anime_list_numbers_by_a_shared_tvdb_series_are_not_used_for_the_sequel(conn):
    # The sequel's episodes are 13 to 24 in the TVDB series it shares with its first part, so
    # the entry's offset matters and the sequel's own season 1 numbers would be wrong.
    series = _series(conn, series_type="anime", tvdb_id=9)
    anime = FakeAnime(tvdb={9: (AnimeEntry(1, None, 12, absolute=True),)})
    refresh_title(conn, "series", series, NOW, _sources(conn, anime=anime))
    assert [r["absolute_number"] for r in store.list_episodes(conn, series)] == [None] * 3


def test_a_frozen_series_reads_tvdb_ids_only_for_episodes_no_stored_row_holds(conn):
    series = _series(conn, numbering_source="frozen")
    store.add_season(conn, series, 1, True)
    store.add_episode(conn, series, 1, 1, tmdb_episode_id=101, title="Part 1")
    tmdb = FakeTmdb(conn)
    refresh_title(conn, "series", series, NOW, _sources(conn, tmdb=tmdb))
    assert tmdb.tvdb_asked == [(1, 3), (1, 2)]


def test_a_new_episode_of_a_frozen_series_is_found_behind_many_specials_tmdb_alone_has(conn):
    series = _series(conn, numbering_source="frozen")
    store.add_season(conn, series, 1, True)
    for n in (1, 2):
        store.add_episode(
            conn, series, 1, n, tmdb_episode_id=100 + n, title=f"Part {n}",
            air_date_utc=f"2020-01-0{n}",
        )  # fmt: skip
    specials = tuple(EpisodeInfo(0, n, tmdb_episode_id=1000 + n) for n in range(1, 46))
    tmdb = FakeTmdb(conn)
    tmdb.infos[1] = SeriesInfo(
        tmdb_id=1, title="Show 1", seasons=(SeasonInfo(0, specials), *_info().seasons)
    )
    sources = _sources(conn, tmdb=tmdb)

    def asked(at):
        tmdb.tvdb_asked = []
        assert refresh_title(conn, "series", series, at, sources) is not None
        return len(tmdb.tvdb_asked)

    assert asked(NOW) == 40
    assert (1, 3) in {
        (r["season_number"], r["episode_number"]) for r in store.list_episodes(conn, series)
    }
    # only what was never asked, then nothing until TMDB may have filled an id in
    assert asked(NOW + timedelta(days=1)) == 6
    assert asked(NOW + timedelta(days=2)) == 0
    assert asked(NOW + timedelta(days=7)) == 39


@pytest.mark.parametrize("kind", ["series", "movie"])
def test_a_renamed_title_takes_the_new_name_and_keeps_the_old_as_an_alias(conn, kind):
    tmdb = FakeTmdb(conn)
    root = store.add_root_folder(conn, "tv" if kind == "series" else "movie", "/media", LONG_AGO)
    where = {"root_folder_id": root, "path": "Working Name"}
    if kind == "series":
        title = _series(conn, **where)
    else:
        title = _movie(conn, **where)
        tmdb.movies[500] = MovieInfo(500, "Final Name")
    refresh_title(conn, kind, title, NOW, _sources(conn, tmdb=tmdb))
    table = "engine_series" if kind == "series" else "engine_movies"
    row = conn.execute(f"SELECT * FROM {table}").fetchone()
    new = "Example Show" if kind == "series" else "Final Name"
    old = "Show 1" if kind == "series" else "Film 500"
    assert (row["title"], row["path"]) == (new, "Working Name")
    assert old in _aliases(conn)


def test_a_frozen_series_keeps_its_own_name_until_tmdb_renames_it(conn):
    series = _series(conn, numbering_source="frozen")
    tmdb = FakeTmdb(conn)
    sources = _sources(conn, tmdb=tmdb)
    refresh_title(conn, "series", series, NOW, sources)
    assert store.get_series(conn, series)["title"] == "Show 1"
    assert "Example Show" in _aliases(conn)

    tmdb.infos[1] = SeriesInfo(tmdb_id=1, title="Renamed Show", seasons=_info().seasons)
    refresh_title(conn, "series", series, NOW + timedelta(days=1), sources)
    assert store.get_series(conn, series)["title"] == "Renamed Show"
    assert {"Show 1", "Example Show"} <= set(_aliases(conn))


def test_a_movie_refresh_writes_runtime_and_names_and_returns_an_empty_plan(conn):
    movie = _movie(conn)
    tmdb = FakeTmdb(conn)
    tmdb.movies[500] = MovieInfo(
        500, "Film 500", runtime_minutes=101, year=1999, alt_titles=(AltTitle("Other", "tmdb"),)
    )
    plan = refresh_title(conn, "movie", movie, NOW, _sources(conn, tmdb=tmdb))
    row = store.get_movie(conn, movie)
    assert plan is not None and plan.episodes == ()
    assert (row["runtime_minutes"], row["year"]) == (101, 1999)
    assert row["last_refreshed_at"] == NOW.isoformat()


def test_a_title_that_is_gone_or_a_kind_that_is_unknown(conn):
    assert refresh_title(conn, "series", 999, NOW, _sources(conn)) is None
    with pytest.raises(ValueError):
        refresh_title(conn, "episode", 1, NOW, _sources(conn))


def test_without_a_tmdb_client_nothing_is_refreshed(conn):
    series = _series(conn)
    assert refresh_title(conn, "series", series, NOW, RefreshSources(tmdb=None)) is None
    assert run_due_refreshes(conn, NOW, 5, RefreshSources(tmdb=None)) == 0


# --- the due pass ------------------------------------------------------------------------


def test_a_pass_refreshes_at_most_the_limit_and_the_never_refreshed_come_first(conn):
    old = _series(conn, 1)
    refresh_title(conn, "series", old, NOW - timedelta(days=2), _sources(conn))
    fresh = [_series(conn, n) for n in (2, 3, 4)]
    sources = _sources(conn)
    assert run_due_refreshes(conn, NOW, 2, sources) == 2
    done = [i for i in fresh if store.get_series(conn, i)["last_refreshed_at"]]
    assert len(done) == 2 and store.get_series(conn, old)["last_refreshed_at"] != NOW.isoformat()
    assert run_due_refreshes(conn, NOW, 2, sources) == 2
    assert all(store.get_series(conn, i)["last_refreshed_at"] for i in fresh)


def test_series_and_movies_share_the_limit(conn):
    _series(conn, 1)
    _movie(conn)
    tmdb = FakeTmdb(conn)
    tmdb.movies[500] = MovieInfo(500, "Film 500")
    assert run_due_refreshes(conn, NOW, 5, _sources(conn, tmdb=tmdb)) == 2


def test_a_title_refreshed_within_the_hour_is_not_picked_again(conn):
    series = _series(conn)
    sources = _sources(conn)
    assert run_due_refreshes(conn, NOW, 5, sources) == 1
    assert run_due_refreshes(conn, NOW + timedelta(minutes=30), 5, sources) == 0
    assert sources.tmdb.series_calls == [1]
    assert store.get_series(conn, series)["last_refreshed_at"] == NOW.isoformat()


def test_an_aired_episode_still_titled_tba_does_not_make_a_series_due_every_pass(conn):
    _series(conn)
    sources = _sources(conn)
    tba = EpisodeInfo(1, 1, title="TBA", tmdb_episode_id=101, air_date_utc="2026-02-27")
    sources.tmdb.infos[1] = SeriesInfo(1, "Example Show", seasons=(SeasonInfo(1, (tba,)),))
    assert run_due_refreshes(conn, NOW, 5, sources) == 1
    assert run_due_refreshes(conn, NOW + timedelta(minutes=30), 5, sources) == 0
    assert run_due_refreshes(conn, NOW + timedelta(hours=2), 5, sources) == 1


def test_a_failed_title_is_left_for_an_hour_and_then_tried_again(conn):
    series = _series(conn)
    tmdb = FakeTmdb(conn)
    tmdb.error = TmdbError("could not be reached")
    sources = _sources(conn, tmdb=tmdb)
    assert run_due_refreshes(conn, NOW, 5, sources) == 0
    assert run_due_refreshes(conn, NOW + RETRY_AFTER / 2, 5, sources) == 0
    assert tmdb.series_calls == [1]
    tmdb.error = None
    assert run_due_refreshes(conn, NOW + RETRY_AFTER, 5, sources) == 1
    assert store.get_series(conn, series)["last_refreshed_at"] is not None
    assert sources.retry_at == {}


def test_one_failing_title_does_not_stop_the_others(conn):
    bad, good = _series(conn, 1), _series(conn, 2)
    tmdb = FakeTmdb(conn)
    original = tmdb.series

    def series(tmdb_id):
        if tmdb_id == 1:
            raise TmdbError("no")
        return original(tmdb_id)

    tmdb.series = series
    assert run_due_refreshes(conn, NOW, 5, _sources(conn, tmdb=tmdb)) == 1
    assert store.get_series(conn, bad)["last_refreshed_at"] is None
    assert store.get_series(conn, good)["last_refreshed_at"] is not None


@pytest.mark.parametrize(
    ("error", "minutes"),
    [
        (TmdbRateLimitedError("slow down", 120), 2),
        (TmdbAuthError("refused"), 60),
        (TmdbUnreachableError("no answer"), 4),
    ],
)
def test_tmdb_refusing_limiting_or_not_answering_pauses_the_whole_pass(conn, error, minutes):
    _series(conn, 1)
    _series(conn, 2)
    tmdb = FakeTmdb(conn)
    tmdb.error = error
    sources = _sources(conn, tmdb=tmdb)
    assert run_due_refreshes(conn, NOW, 5, sources) == 0
    assert tmdb.series_calls == [1]
    assert sources.paused_until == NOW + timedelta(minutes=minutes)
    tmdb.error = None
    assert run_due_refreshes(conn, NOW + timedelta(seconds=30), 5, sources) == 0
    assert run_due_refreshes(conn, NOW + timedelta(hours=2), 5, sources) == 2


def test_a_pass_stops_when_asked_to(conn):
    _series(conn, 1)
    _series(conn, 2)
    assert run_due_refreshes(conn, NOW, 5, _sources(conn), should_stop=lambda: True) == 0


def test_an_ended_series_with_nothing_recent_is_not_refreshed_again_soon(conn):
    series = _series(conn)
    sources = _sources(conn, tmdb=FakeTmdb(conn))
    sources.tmdb.infos[1] = _info(status="Ended")
    run_due_refreshes(conn, NOW, 5, sources)
    assert run_due_refreshes(conn, NOW + timedelta(days=40), 5, sources) == 1  # past 30 days
    assert run_due_refreshes(conn, NOW + timedelta(days=41), 5, sources) == 0
    assert store.get_series(conn, series)["status"] == "Ended"


@pytest.mark.parametrize("source", ["tmdb", "frozen"])
def test_an_episode_tmdb_no_longer_lists_is_looked_for_and_a_short_answer_changes_nothing(
    conn, source
):
    series = _series(conn, numbering_source=source)
    for n in (1, 2, 3):
        store.add_episode(conn, series, 1, n, tmdb_episode_id=100 + n, air_date_utc="2020-01-01")
    sources = _sources(conn, tmdb=FakeTmdb(conn))
    one = _info(episodes=1)
    for day, (answer, gone) in enumerate(
        ((replace(one, whole=False), 0), (replace(one, seasons=()), 0), (one, 2), (_info(), 0))
    ):
        sources.tmdb.infos[1] = answer
        refresh_title(conn, "series", series, NOW + timedelta(days=day), sources)
        looked_for = wanted.wanted_episodes(conn, lambda *_a: False)
        assert [r["episode_number"] for r in looked_for] == [1, 2, 3]
        assert sum(r["gone_from_source_at"] is not None for r in looked_for) == gone


def test_no_stored_episode_is_found_gone_while_an_id_of_tmdbs_is_still_to_be_read(
    conn, monkeypatch
):
    monkeypatch.setattr(refresh, "_TVDB_LOOKUPS", 1)
    series = _series(conn, numbering_source="frozen")
    for n in (1, 2, 3):
        store.add_episode(
            conn, series, 1, n, tvdb_episode_id=500 + n, title=f"Old {n}", air_date_utc="2019-01-01"
        )
    sources = _sources(conn, tmdb=FakeTmdb(conn))
    sources.tmdb.infos[1] = _info(episodes=2)
    tvdb = {(1, 1): 501, (1, 2): 502}
    sources.tmdb.tvdb_episode_ids = lambda _id, places: {p: tvdb[p] for p in places}

    def gone(day):
        refresh_title(conn, "series", series, NOW + timedelta(days=day), sources)
        rows = store.list_episodes(conn, series)
        return [r["episode_number"] for r in rows if r["gone_from_source_at"]]

    assert (gone(0), gone(1)) == ([], [3])


def test_a_movie_read_before_is_not_due_until_its_release_dates_say_so(conn):
    movie = _movie(conn)
    tmdb = FakeTmdb(conn)
    tmdb.movies[500] = MovieInfo(
        500, "Film 500", cinema_date="2020-01-01", physical_date="2020-06-01"
    )
    sources = _sources(conn, tmdb=tmdb)
    assert run_due_refreshes(conn, NOW, 5, sources) == 1
    # released long ago: only the 180-day rule makes it due again
    assert run_due_refreshes(conn, NOW + timedelta(days=20), 5, sources) == 0
    assert run_due_refreshes(conn, NOW + timedelta(days=181), 5, sources) == 1
    assert store.get_movie(conn, movie)["last_refreshed_at"] is not None


def _stored_date(conn, movie):
    return conn.execute("SELECT release_date FROM engine_movies WHERE id = ?", (movie,)).fetchone()[
        0
    ]


def test_a_movie_refresh_stores_the_home_release_date_over_the_cinema_one(conn):
    movie = _movie(conn)
    tmdb = FakeTmdb(conn)
    tmdb.movies[500] = MovieInfo(
        500, "Film 500", cinema_date="2026-01-01", digital_date="2026-03-10",
        physical_date="2026-04-01",
    )  # fmt: skip
    refresh_title(conn, "movie", movie, NOW, _sources(conn, tmdb=tmdb))
    assert _stored_date(conn, movie) == "2026-03-10"


def test_a_movie_with_only_a_cinema_date_stores_that(conn):
    movie = _movie(conn)
    tmdb = FakeTmdb(conn)
    tmdb.movies[500] = MovieInfo(500, "Film 500", cinema_date="2026-01-01")
    refresh_title(conn, "movie", movie, NOW, _sources(conn, tmdb=tmdb))
    assert _stored_date(conn, movie) == "2026-01-01"


def test_a_movie_refresh_with_no_date_keeps_the_stored_one(conn):
    movie = _movie(conn)
    conn.execute("UPDATE engine_movies SET release_date = '2026-05-01'")
    conn.commit()
    tmdb = FakeTmdb(conn)
    tmdb.movies[500] = MovieInfo(500, "Film 500")
    refresh_title(conn, "movie", movie, NOW, _sources(conn, tmdb=tmdb))
    assert _stored_date(conn, movie) == "2026-05-01"


def test_a_stored_old_release_date_lets_a_movie_rest_after_a_restart(conn):
    namesakes.learn_films(conn, _movie(conn), (), NOW.isoformat())
    conn.execute(
        "UPDATE engine_movies SET release_date = '2020-06-01', release_years = '2020',"
        " last_refreshed_at = ?",
        ((NOW - timedelta(days=20)).isoformat(),),
    )
    conn.commit()
    assert run_due_refreshes(conn, NOW, 5, _sources(conn, tmdb=FakeTmdb(conn))) == 0


@pytest.mark.parametrize(
    ("dates", "asked"),
    [
        ({"cinema_date": "2026-01-20"}, True),
        ({"cinema_date": "2023-01-20"}, False),
        ({"cinema_date": "2025-11-01", "digital_date": "2026-01-20"}, False),
    ],
    ids=["no home date yet", "long out of cinemas", "home date known"],
)
def test_a_film_with_only_a_recent_cinema_date_is_asked_again_after_a_day(conn, dates, asked):
    movie = _movie(conn)
    tmdb = FakeTmdb(conn)
    tmdb.movies[500] = MovieInfo(500, "Film 500", **dates)
    sources = _sources(conn, tmdb=tmdb)
    refresh_title(conn, "movie", movie, NOW - timedelta(days=2), sources)
    assert run_due_refreshes(conn, NOW, 5, sources) == int(asked)


def test_recent_episodes_start_at_the_first_day_of_the_window_whatever_the_time_of_day(conn):
    series = _series(conn)
    for number, stamp in enumerate(
        ("2026-01-28T23:59:59+00:00", "2026-01-29", "2026-01-29T00:00:00+00:00", "2026-02-20"),
        start=1,
    ):
        store.add_episode(conn, series, 1, number, air_date_utc=stamp)

    found = _recent_episodes(conn, NOW)

    assert [e["air_date_utc"][:10] for e in found[series]] == ["2026-01-29"] * 2 + ["2026-02-20"]


def test_recent_episodes_are_read_through_the_air_date_index(conn):
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    _recent_episodes(conn, NOW)
    conn.set_trace_callback(None)

    query = next(s for s in seen if "FROM engine_episodes" in s)
    plan = " ".join(str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + query))
    assert "idx_engine_episodes_air_date" in plan


def test_a_movie_refresh_keeps_the_years_it_was_released_in(conn):
    movie = _movie(conn)
    tmdb = FakeTmdb(conn)
    tmdb.movies[500] = MovieInfo(500, "Film 500", release_years=(2014, 2015))
    refresh_title(conn, "movie", movie, NOW, _sources(conn, tmdb=tmdb))
    assert store.get_movie(conn, movie)["release_years"] == "2014,2015"


def _frozen_listing(conn, *extra, **fields):
    """A frozen series holding S01E01 and E02, whose source lists *extra* too."""
    series = _series(conn, numbering_source="frozen", **fields)
    store.add_season(conn, series, 1, True)
    for n in (1, 2):
        store.add_episode(
            conn, series, 1, n, tmdb_episode_id=100 + n, title=f"Part {n}",
            air_date_utc=f"2020-01-0{n}",
        )  # fmt: skip
    tmdb = FakeTmdb(conn)
    _list(tmdb, *extra)
    return series, tmdb, _sources(conn, tmdb=tmdb)


def _list(tmdb, *extra):
    stored = _info(episodes=2)
    seasons = {1: list(stored.seasons[0].episodes)}
    for ep in extra:
        seasons.setdefault(ep.season_number, []).append(ep)
    listed = tuple(SeasonInfo(n, tuple(eps)) for n, eps in sorted(seasons.items()))
    tmdb.infos[1] = replace(stored, seasons=listed)


def _review(conn, series):
    return [
        (r["season_number"], r["episode_number"], r["title"])
        for r in store.episodes_for_review(conn, series)
    ]


def test_a_new_episode_that_cannot_be_placed_is_put_up_for_review_and_logged_once(conn, caplog):
    first = EpisodeInfo(3, 1, title="Later", tmdb_episode_id=301, air_date_utc="2020-03-01")
    profile = conn.execute("SELECT id FROM engine_quality_profiles WHERE kind = 'tv'").fetchone()
    series, tmdb, sources = _frozen_listing(conn, first, profile_id=profile["id"])
    for day in (0, 1):
        refresh_title(conn, "series", series, NOW + timedelta(days=day), sources)
    assert _review(conn, series) == [(3, 1, "Later")]
    assert caplog.text.count("S03E01") == 1
    # Only shown: no search knows of it, or a pack of its season would be refused for it.
    shown = store.episodes_for_review(conn, series)[0]["id"]
    assert shown not in {e.id for e in load_context(conn, Unit("tv", series, 1), NOW).episodes}
    # The one put up is no proof of how its season is numbered: the next is not taken.
    then = EpisodeInfo(3, 2, title="Later still", tmdb_episode_id=302, air_date_utc="2020-03-08")
    _list(tmdb, first, then)
    refresh_title(conn, "series", series, NOW + timedelta(days=2), sources)
    assert _review(conn, series) == [(3, 1, "Later"), (3, 2, "Later still")]


def test_a_new_episode_at_a_held_number_is_noted_on_that_episode_which_stays_wanted(conn):
    other = EpisodeInfo(1, 2, title="Other", tmdb_episode_id=999, air_date_utc="2020-02-01")
    series, _, sources = _frozen_listing(conn, other)
    refresh_title(conn, "series", series, NOW, sources)
    refresh_title(conn, "series", series, NOW + timedelta(days=1), sources)
    assert _review(conn, series) == [(1, 2, "Part 2")]
    held = store.episodes_for_review(conn, series)[0]
    assert not held["numbering_review"]  # what every search goes by
    store.accept_source_numbering(conn, held["id"])
    refresh_title(conn, "series", series, NOW + timedelta(days=2), sources)
    assert _review(conn, series) == []


@pytest.mark.parametrize("stored", ["on disk", "with no air date"])
def test_a_new_episode_at_the_number_of_one_on_disk_or_undated_is_noted(conn, stored):
    series, tmdb, sources = _frozen_listing(conn)
    # The source lists another, later S01E02 and no longer the stored one.
    first = _info(episodes=1).seasons[0].episodes[0]
    other = EpisodeInfo(1, 2, title="Other", tmdb_episode_id=999, air_date_utc="2020-02-01")
    tmdb.infos[1] = replace(tmdb.infos[1], seasons=(SeasonInfo(1, (first, other)),))
    second = store.list_episodes(conn, series)[1]["id"]
    if stored == "on disk":
        store.add_episode_file(conn, second, "S01E02.mkv", LONG_AGO)
    else:
        conn.execute("UPDATE engine_episodes SET air_date_utc = NULL WHERE id = ?", (second,))
        conn.commit()
    before = store.get_episode(conn, second)
    refresh_title(conn, "series", series, NOW, sources)
    assert _review(conn, series) == [(1, 2, "Part 2")]
    held = store.get_episode(conn, second)
    assert (held["numbering_review"], held["file_id"]) == (0, before["file_id"])


@pytest.mark.parametrize(
    "ids", [{"tvdb_episode_id": 502}, {"tmdb_episode_id": 102}], ids=["no TMDB id", "made anew"]
)
def test_a_stored_episode_listed_under_other_ids_and_title_is_not_put_up(conn, ids):
    series = _series(conn, numbering_source="frozen")
    store.add_season(conn, series, 1, True)
    store.add_episode(
        conn, series, 1, 1, tmdb_episode_id=101, title="Part 1", air_date_utc="2020-01-01"
    )
    store.add_episode(conn, series, 1, 2, title="Part 2", air_date_utc="2020-01-02", **ids)
    first = _info(episodes=1).seasons[0].episodes[0]
    again = EpisodeInfo(1, 2, title="Another", tmdb_episode_id=999, air_date_utc="2020-01-02")
    tmdb = FakeTmdb(conn)
    _list(tmdb)
    tmdb.infos[1] = replace(tmdb.infos[1], seasons=(SeasonInfo(1, (first, again)),))
    refresh_title(conn, "series", series, NOW, _sources(conn, tmdb=tmdb))
    assert _review(conn, series) == []


@pytest.mark.parametrize(
    ("aired", "follows"),
    [("2019-01-01", "all"), ("2020-02-01", "none")],
    ids=["an old one", "a show not followed"],
)
def test_nothing_is_put_up_for_an_episode_that_is_not_a_followed_shows_new_one(
    conn, aired, follows
):
    other = EpisodeInfo(1, 2, title="Other", tmdb_episode_id=999, air_date_utc=aired)
    series, _, sources = _frozen_listing(conn, other, monitor_new=follows)
    refresh_title(conn, "series", series, NOW, sources)
    assert _review(conn, series) == []


def _rested_movies(conn, *monitored):
    """Films refreshed two days ago and long since out, which the schedule leaves alone."""
    for n, looked_for in enumerate(monitored):
        _movie(conn, 500 + n, monitored=looked_for)
    conn.execute(
        "UPDATE engine_movies SET release_date = '2020-01-01', last_refreshed_at = ?",
        ((NOW - timedelta(days=2)).isoformat(),),
    )
    conn.commit()


def test_a_wanted_film_with_no_release_years_is_asked_for_them_once(conn):
    _rested_movies(conn, 1, 0)
    tmdb = FakeTmdb(conn)
    tmdb.movies[500] = MovieInfo(500, "Film 500")  # TMDB has no such date for it
    sources = _sources(conn, tmdb=tmdb)
    assert run_due_refreshes(conn, NOW, 10, sources) == 1
    assert run_due_refreshes(conn, NOW + timedelta(days=2), 10, sources) == 0


def test_films_awaiting_release_years_take_only_the_slots_left_over(conn):
    _rested_movies(conn, 1)
    series = _series(conn)
    refresh_title(conn, "series", series, NOW - timedelta(days=1), _sources(conn))
    assert run_due_refreshes(conn, NOW, 1, _sources(conn)) == 1
    assert store.get_series(conn, series)["last_refreshed_at"] == NOW.isoformat()


# --- other shows of the same name ----------------------------------------------------------


def _named(tmdb_id, name, year=2024, popularity=50.0):
    return NamedTitle(tmdb_id, (name,), year, popularity)


def _shares_its_name(conn, *found, ended=True):
    """A series, and a source that knows *found* by a search for its name."""
    series = _series(conn)
    tmdb = FakeTmdb(conn)
    tmdb.infos = {
        s.tmdb_id: _info(s.tmdb_id, status="Ended" if ended else "Returning Series") for s in found
    }
    tmdb.found = (_named(1, "Example Show", 2005, 100.0), *found)
    return series, tmdb


def test_a_show_of_the_same_name_is_learned_once_and_asked_about_once_a_month(conn):
    series, tmdb = _shares_its_name(
        conn, _named(7, "Example Show"), _named(8, "Example Show Abroad"), _named(9, "Example Show", popularity=1.0),
        _named(10, "Example Show", year=None),
    )  # fmt: skip
    sources = _sources(conn, tmdb=tmdb)
    refresh_title(conn, "series", series, NOW, sources)
    [other] = namesakes.namesakes(conn, series)
    assert (other.tmdb_id, other.episodes[1, 1].title) == (7, "Part 1")
    # Only the seasons this show has are read of it, in one call.
    assert tmdb.some_calls == [(7, (1,))]

    refresh_title(conn, "series", series, NOW + timedelta(days=20), sources)
    assert tmdb.named_calls == ["Example Show", "Sample Show"]  # each name it goes by
    refresh_title(conn, "series", series, NOW + timedelta(days=40), sources)
    # One that has ended changes no more.
    assert (len(tmdb.named_calls), len(tmdb.some_calls)) == (4, 1)


def test_a_show_of_the_same_name_that_still_runs_is_read_again_a_month_later(conn):
    series, tmdb = _shares_its_name(conn, _named(7, "Example Show"), ended=False)
    for days in (0, 40):
        refresh_title(conn, "series", series, NOW + timedelta(days=days), _sources(conn, tmdb=tmdb))
    assert len(tmdb.some_calls) == 2


def test_files_are_judged_again_after_a_refresh_only_where_the_guide_changed(conn):
    series, tmdb = _shares_its_name(conn, _named(2, "Example Show"))
    store.add_series(conn, tmdb_id=2, title="Example Show (2024)", now=LONG_AGO)

    def judged(days):
        refresh_title(conn, "series", series, NOW + timedelta(days=days), _sources(conn, tmdb=tmdb))
        return namesakes.take_due(conn)

    assert judged(0)
    assert not judged(1)
    tmdb.infos[1] = replace(tmdb.infos.get(1) or _info(1), runtime_minutes=55)
    assert judged(2)


def test_a_show_of_the_same_name_in_the_library_is_known_without_a_call_for_it(conn):
    series, tmdb = _shares_its_name(conn, _named(2, "Example Show"))
    other = store.add_series(conn, tmdb_id=2, title="Example Show (2024)", now=LONG_AGO)
    refresh_title(conn, "series", series, NOW, _sources(conn, tmdb=tmdb))
    assert tmdb.some_calls == []
    assert [s.series_id for s in namesakes.namesakes(conn, series)] == [other]
    assert [s.series_id for s in namesakes.namesakes(conn, other)] == [series]


def test_a_show_whose_title_is_an_alias_of_the_series_is_learned(conn):
    series, tmdb = _shares_its_name(conn, _named(7, "Sample Show"))
    refresh_title(conn, "series", series, NOW, _sources(conn, tmdb=tmdb))
    [other] = namesakes.namesakes(conn, series)
    assert other.tmdb_id == 7 and other.goes_by(["Sample Show"])


def _film_of_one_name(conn, *found):
    """A film, 100 minutes long and read once before, and a source that knows *found*, each of 92
    minutes, by a search for its name."""
    movie = _movie(conn)
    conn.execute(
        "UPDATE engine_movies SET release_date = '2019-06-01', last_refreshed_at = ?",
        ((NOW - timedelta(days=20)).isoformat(),),
    )
    conn.commit()
    tmdb = FakeTmdb(conn)
    tmdb.movies = {f.tmdb_id: MovieInfo(f.tmdb_id, f.names[0], year=f.year, runtime_minutes=92,
                   imdb_id=f"tt{f.tmdb_id}") for f in found}  # fmt: skip
    tmdb.movies[500] = MovieInfo(500, "Lantern", year=2019, digital_date="2019-06-01")
    tmdb.found = (_named(500, "Lantern", 2019, 100.0), *found)
    return movie, tmdb


def test_the_films_of_a_films_name_and_year_are_learned_with_how_long_they_run(conn):
    movie, tmdb = _film_of_one_name(
        conn, _named(7, "Lantern", 2019), _named(8, "Lantern Street", 2019), _named(9, "Lantern", 2019, 1.0),
        _named(10, "Lantern", None),
    )  # fmt: skip
    refresh_title(conn, "movie", movie, NOW, _sources(conn, tmdb=tmdb))
    _, other = namesakes.films(conn, movie)
    assert (other.tmdb_id, other.year, other.minutes, other.imdb_id) == (7, 2019, 92, "tt7")


def test_a_film_read_long_ago_is_read_once_more_for_the_films_of_its_name(conn):
    _, tmdb = _film_of_one_name(conn, _named(7, "Lantern", 2019))
    other = _series(conn)
    sources = _sources(conn, tmdb=tmdb)
    # It takes no slot of a title that is due.
    assert run_due_refreshes(conn, NOW, 1, sources) == 1
    assert store.get_series(conn, other)["last_refreshed_at"] == NOW.isoformat()
    assert run_due_refreshes(conn, NOW, 1, sources) == 1
    assert run_due_refreshes(conn, NOW + timedelta(hours=2), 5, sources) == 0


def test_a_refresh_goes_on_when_the_search_for_its_name_fails(conn):
    series, tmdb = _shares_its_name(conn)
    tmdb.named = _raises(TmdbError("down"))
    assert refresh_title(conn, "series", series, NOW, _sources(conn, tmdb=tmdb)) is not None
    assert namesakes.learned(conn, series)[0] is None


def _raises(error):
    def ask(*_args):
        raise error

    return ask


def test_a_show_after_midnight_gets_its_night_and_keeps_it_while_tvmaze_is_silent(conn):
    """TMDB gives the day after the night that TVmaze, and those who post it, give."""
    series = _series(conn, tvdb_id=4242)
    conn.execute("UPDATE engine_series SET tvmaze_id = 77 WHERE id = ?", (series,))
    conn.commit()
    guests = ("Ada Example", "Bob Someone", "Cleo Other")
    ours = tuple(
        EpisodeInfo(1, n, title=guest, tmdb_episode_id=n, air_date_utc=f"2026-02-{16 + n}")
        for n, guest in enumerate(guests, 1)
    )
    theirs = tuple(
        EpisodeInfo(1, n, title=guest, air_date_utc=f"2026-02-{16 + n}T05:35:00+00:00",
                    aired_on=f"2026-02-{15 + n}", after_midnight=True)
        for n, guest in enumerate(guests, 1)
    )  # fmt: skip
    tmdb = FakeTmdb(conn)
    tmdb.infos[1] = SeriesInfo(1, "Example Show", seasons=(SeasonInfo(1, ours),), by_date=True)
    tvmaze = FakeTvmaze(seasons=(SeasonInfo(1, theirs),))

    for error in (None, TvmazeError("down")):
        tvmaze.error = error
        refresh_title(conn, "series", series, NOW, _sources(conn, tmdb=tmdb, tvmaze=tvmaze))
        nights = [row["aired_on"] for row in store.list_episodes(conn, series)]
        assert nights == ["2026-02-16", "2026-02-17", "2026-02-18"]
    assert airs_by_date(conn, series)

    tmdb.infos[1] = SeriesInfo(1, "Example Show", seasons=(SeasonInfo(1, ours),))
    refresh_title(conn, "series", series, NOW, _sources(conn, tmdb=tmdb, tvmaze=tvmaze))
    assert not airs_by_date(conn, series)
