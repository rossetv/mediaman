"""Adopting what Plex already holds, so the engine owns those files and never grabs them."""

from __future__ import annotations

from dataclasses import replace

import pytest

from mediaman.domain.engine import config_store
from mediaman.domain.engine.adopt_plex import adopt_from_plex
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.metadata.tmdb import FindResult, TmdbRateLimitedError
from mediaman.domain.engine.metadata.types import (
    AltTitle,
    EpisodeInfo,
    MovieInfo,
    SeasonInfo,
    SeriesInfo,
)

NOW = "2026-01-01T12:00:00+00:00"
GONE = "2020-01-01"
SOON = "2026-06-01"


def _never(file_row, profile):
    return False


class FakePlex:
    def __init__(self, movies=(), seasons=(), broken=()):
        self.movies = list(movies)
        self.seasons = list(seasons)
        self.broken = set(broken)

    def get_movie_items(self, library_id):
        if library_id in self.broken:
            raise ConnectionError("http://plex.invalid:32400/library?X-Plex-Token=secret")
        return self.movies

    def get_show_seasons(self, library_id):
        return self.seasons


class FakeTmdb:
    def __init__(self, series=None, tvdb=None, fail=False, movie=None):
        self._movie = movie
        self._series = series
        self._tvdb = tvdb or {}
        self._fail = fail
        self.finds = []

    def series(self, tmdb_id):
        if self._fail:
            raise TmdbRateLimitedError("slow down")
        return self._series

    def movie(self, tmdb_id):
        if self._fail:
            raise TmdbRateLimitedError("slow down")
        return self._movie

    def find_by_tvdb(self, tvdb_id):
        self.finds.append(tvdb_id)
        return FindResult(series_tmdb_id=self._tvdb.get(tvdb_id))


def _movie(
    title="Example Film",
    tmdb=50,
    path="/media/movies/Example Film (2020)/Example.Film.2020.1080p.BluRay.x264-GRP.mkv",
    size=4_000_000_000,
):
    return {
        "title": title, "year": 2020, "tmdb_id": tmdb, "file_path": path,
        "tracked_files": [{"path": path, "size": size}],
    }  # fmt: skip


def _season(number, episodes, *, tmdb=7, tvdb=70, show="Example Show", key="s1"):
    return {
        "show_title": show, "show_rating_key": key, "season_number": number,
        "tmdb_id": tmdb, "tvdb_id": tvdb, "year": 2019,
        "episodes": [{"key": f"e{number}{n}", "number": n, "path": p} for n, p in episodes],
        "tracked_files": [{"path": p, "size": 500} for _, p in episodes],
    }  # fmt: skip


def _info(aired=GONE):
    def ep(n, air=aired):
        return EpisodeInfo(1, n, title=f"Ep {n}", air_date_utc=air, tmdb_episode_id=100 + n)

    return SeriesInfo(
        tmdb_id=7, title="Example Show", tvdb_id=70, year=2019,
        seasons=(SeasonInfo(1, (ep(1), ep(2), ep(3, SOON))),),
    )  # fmt: skip


EP1 = "/media/tv/Example Show/Season 01/Example.Show.S01E01.720p.WEB-DL.mkv"
EP2 = "/media/tv/Example Show/Season 01/Example.Show.S01E02.1080p.BluRay.mkv"


@pytest.fixture
def libs(conn):
    def make(monitor_new="all", library="1", kind="movie", root="/media/movies"):
        root_id = store.add_root_folder(conn, kind if kind != "anime" else "anime", root, NOW)
        config_store.set_library_settings(
            conn, library, kind=kind, root_folder_id=root_id, monitor_new=monitor_new
        )
        return root_id

    return make


def test_a_movie_in_plex_becomes_a_movie_with_its_file_and_quality(conn, libs):
    libs()
    summary = adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)

    assert [(a.title, a.kind, a.files) for a in summary.adopted] == [("Example Film", "movie", 1)]
    movie = conn.execute("SELECT * FROM engine_movies").fetchone()
    assert (movie["tmdb_id"], movie["path"], movie["plex_library_id"]) == (
        50,
        "Example Film (2020)",
        "1",
    )
    f = store.get_movie_file(conn, movie["file_id"])
    assert f["relative_path"].endswith("x264-GRP.mkv") and "/" not in f["relative_path"]
    assert (f["quality_name"], f["size_bytes"], f["quality_known"]) == (
        "Bluray-1080p",
        4_000_000_000,
        1,
    )
    assert store.get_title_path(conn, "movie", movie["id"]) == ("/media/movies/Example Film (2020)")


def test_an_adopted_movie_is_not_wanted_even_under_monitor_new_all(conn, libs):
    libs(monitor_new="all")
    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)
    assert wanted.wanted_movies(conn, _never) == []


def test_a_movie_is_monitored_only_when_the_library_monitors_new_titles(conn, libs):
    libs(monitor_new="none")
    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)
    assert conn.execute("SELECT monitored FROM engine_movies").fetchone()[0] == 0


def test_running_again_adds_nothing_and_reports_the_title_as_tracked(conn, libs):
    libs()
    plex = FakePlex(movies=[_movie()])
    adopt_from_plex(conn, plex, None, now=NOW)
    again = adopt_from_plex(conn, plex, None, now=NOW)

    assert again.adopted == []
    assert [(s.title, s.reason) for s in again.skipped] == [("Example Film", "already tracked")]
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_movie_files").fetchone()[0] == 1


def test_a_movie_whose_files_lie_outside_the_root_folder_is_skipped_not_added(conn, libs):
    libs()
    elsewhere = _movie(path="/other/Example Film (2020)/Example.Film.mkv")
    summary = adopt_from_plex(conn, FakePlex(movies=[elsewhere]), None, now=NOW)

    assert summary.adopted == [] and len(summary.skipped) == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0


def test_the_path_mapper_translates_plex_paths_to_the_engine_root(conn, libs):
    libs()
    in_plex = _movie(path="/plex/movies/Example Film (2020)/Example.Film.2020.720p.WEB-DL.mkv")
    mapper = PathMapper([("/plex/movies", "/media/movies")])
    summary = adopt_from_plex(conn, FakePlex(movies=[in_plex]), None, now=NOW, from_plex=mapper)
    assert len(summary.adopted) == 1


def test_a_movie_without_a_tmdb_id_is_skipped_with_the_reason(conn, libs):
    libs()
    summary = adopt_from_plex(conn, FakePlex(movies=[_movie(tmdb=None)]), None, now=NOW)
    assert summary.adopted == [] and "TMDB id" in summary.skipped[0].reason


def test_a_library_without_a_root_folder_is_skipped(conn):
    config_store.set_library_settings(conn, "9", kind="movie")
    summary = adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)
    assert summary.adopted == [] and summary.skipped[0].title == "library 9"


def _tv(conn, libs, monitor_new="all"):
    libs(monitor_new=monitor_new, library="2", kind="tv", root="/media/tv")


def _show_plex(*extra):
    return FakePlex(seasons=[_season(1, [(1, EP1), (2, EP2)]), *extra])


def test_a_show_gets_its_episodes_from_tmdb_and_its_files_attached(conn, libs):
    _tv(conn, libs)
    summary = adopt_from_plex(conn, _show_plex(), FakeTmdb(_info()), now=NOW)

    assert [(a.title, a.kind, a.files) for a in summary.adopted] == [("Example Show", "series", 2)]
    series = conn.execute("SELECT * FROM engine_series").fetchone()
    assert (series["path"], series["monitor_new"], series["plex_library_id"]) == (
        "Example Show",
        "all",
        "2",
    )
    eps = store.list_episodes(conn, series["id"])
    assert [e["episode_number"] for e in eps] == [1, 2, 3]
    assert [e["file_id"] is not None for e in eps] == [True, True, False]
    f = store.get_episode_file(conn, eps[0]["file_id"])
    assert (f["relative_path"], f["quality_name"]) == (
        "Season 01/Example.Show.S01E01.720p.WEB-DL.mkv", "WEBDL-720p",
    )  # fmt: skip


def test_only_the_episode_missing_from_plex_is_wanted_and_adopted_files_are_not(conn, libs):
    _tv(conn, libs, monitor_new="all")
    adopt_from_plex(conn, _show_plex(), FakeTmdb(_info()), now=NOW)
    assert [r["episode_number"] for r in wanted.wanted_episodes(conn, _never)] == [3]


def test_under_monitor_new_none_nothing_of_an_adopted_show_is_wanted(conn, libs):
    _tv(conn, libs, monitor_new="none")
    adopt_from_plex(conn, _show_plex(), FakeTmdb(_info()), now=NOW)
    assert wanted.wanted_episodes(conn, _never) == []


def test_a_file_holding_two_episodes_is_one_file_for_both(conn, libs):
    _tv(conn, libs)
    both = "/media/tv/Example Show/Season 01/Example.Show.S01E01E02.1080p.WEB-DL.mkv"
    plex = FakePlex(seasons=[_season(1, [(1, both), (2, both)])])
    summary = adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

    assert summary.adopted[0].files == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 1
    linked = conn.execute(
        "SELECT file_id FROM engine_episodes WHERE file_id IS NOT NULL"
    ).fetchall()
    assert len(linked) == 2 and len({r[0] for r in linked}) == 1


def test_a_show_known_to_plex_only_by_tvdb_is_found_through_tmdb(conn, libs):
    _tv(conn, libs)
    plex = FakePlex(seasons=[_season(1, [(1, EP1)], tmdb=None)])
    tmdb = FakeTmdb(_info(), tvdb={70: 7})
    summary = adopt_from_plex(conn, plex, tmdb, now=NOW)

    assert tmdb.finds == [70] and len(summary.adopted) == 1


def test_a_show_is_skipped_when_no_tmdb_client_is_given(conn, libs):
    _tv(conn, libs)
    summary = adopt_from_plex(conn, _show_plex(), None, now=NOW)
    assert summary.adopted == [] and "TMDB" in summary.skipped[0].reason
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0


def test_a_tmdb_failure_leaves_nothing_of_the_show_behind(conn, libs):
    _tv(conn, libs)
    summary = adopt_from_plex(conn, _show_plex(), FakeTmdb(fail=True), now=NOW)
    assert summary.adopted == [] and len(summary.skipped) == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0


def test_a_show_whose_files_match_no_tmdb_episode_is_rolled_back(conn, libs):
    _tv(conn, libs)
    plex = FakePlex(seasons=[_season(5, [(1, EP1)])])
    summary = adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

    assert summary.adopted == [] and len(summary.skipped) == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0


def test_a_show_is_adopted_once_when_run_twice(conn, libs):
    _tv(conn, libs)
    tmdb = FakeTmdb(_info())
    adopt_from_plex(conn, _show_plex(), tmdb, now=NOW)
    again = adopt_from_plex(conn, _show_plex(), tmdb, now=NOW)

    assert again.adopted == [] and again.skipped[0].reason == "already tracked"
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 2


def test_a_second_copy_of_an_episode_in_plex_does_not_replace_the_first(conn, libs):
    _tv(conn, libs)
    copy = "/media/tv/Example Show/Season 01/Example.Show.S01E01.2160p.WEB-DL.mkv"
    plex = FakePlex(seasons=[_season(1, [(1, EP1), (1, copy)])])
    summary = adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

    assert summary.adopted[0].files == 1
    names = [r[0] for r in conn.execute("SELECT relative_path FROM engine_episode_files")]
    assert names == ["Season 01/Example.Show.S01E01.720p.WEB-DL.mkv"]


def test_a_movie_gets_its_details_from_tmdb(conn, libs):
    libs()
    info = MovieInfo(
        50, "Example Film", imdb_id="tt0000050", original_language="fr", runtime_minutes=104,
        alt_titles=(AltTitle("Film Exemple", "tmdb"),),
    )  # fmt: skip
    adopt_from_plex(conn, FakePlex(movies=[_movie()]), FakeTmdb(movie=info), now=NOW)
    row = conn.execute("SELECT * FROM engine_movies").fetchone()
    assert (row["runtime_minutes"], row["original_language"], row["imdb_id"]) == (
        104,
        "fr",
        "tt0000050",
    )
    assert conn.execute("SELECT alias FROM engine_title_aliases").fetchone()[0] == "Film Exemple"


def test_a_tmdb_failure_for_a_movie_still_adopts_it_with_plex_data(conn, libs):
    libs()
    summary = adopt_from_plex(conn, FakePlex(movies=[_movie()]), FakeTmdb(fail=True), now=NOW)
    row = conn.execute("SELECT * FROM engine_movies").fetchone()
    assert len(summary.adopted) == 1 and summary.skipped == []
    assert row["runtime_minutes"] is None and row["title"] == "Example Film"


def test_a_library_plex_cannot_list_is_skipped_without_url_or_token(conn, libs):
    libs(library="1")
    libs(library="2", root="/media/more")
    plex = FakePlex(
        movies=[
            _movie(
                path="/media/more/Example Film (2020)/Example.Film.2020.1080p.BluRay.x264-GRP.mkv"
            )
        ],
        broken={"1"},
    )
    summary = adopt_from_plex(conn, plex, None, now=NOW)
    assert [a.title for a in summary.adopted] == ["Example Film"]
    skipped = summary.skipped[0]
    assert skipped.title == "library 1"
    assert "secret" not in skipped.reason and "plex.invalid" not in skipped.reason


def test_a_rolled_back_show_leaves_nothing_even_inside_an_open_transaction(conn, libs):
    _tv(conn, libs)
    conn.execute("BEGIN")
    plex = FakePlex(seasons=[_season(5, [(1, EP1)])])
    adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM engine_episodes").fetchone()[0] == 0
    conn.rollback()


def test_two_shows_with_the_same_title_are_both_adopted(conn, libs):
    _tv(conn, libs)
    other = _season(1, [(1, "/media/tv/Other/S01E01.mkv")], tmdb=8, tvdb=80, key="s2")
    first = _season(1, [(1, EP1)])
    tmdb = FakeTmdb(_info())
    tmdb.series = lambda tmdb_id: replace(_info(), tmdb_id=tmdb_id)
    summary = adopt_from_plex(conn, FakePlex(seasons=[first, other]), tmdb, now=NOW)
    assert len(summary.adopted) == 2


def test_files_a_show_could_not_take_are_listed_and_their_episodes_not_wanted(conn, libs):
    _tv(conn, libs)
    stray = "/media/tv/Example Show Remux/S01E02.mkv"
    plex = FakePlex(seasons=[_season(1, [(1, EP1), (2, stray)]), _season(9, [(1, EP1 + "x")])])
    summary = adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)
    reasons = {s.reason for s in summary.skipped}
    assert "file is in a second folder of the show" in reasons
    assert "file matches no episode TMDB lists" in reasons
    ep2 = conn.execute("SELECT monitored FROM engine_episodes WHERE episode_number = 2").fetchone()
    assert ep2["monitored"] == 0
