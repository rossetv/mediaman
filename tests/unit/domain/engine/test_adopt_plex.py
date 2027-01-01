"""Adopting what Plex already holds, so the engine owns those files and never grabs them."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import adopt_plex, config_store, state
from mediaman.domain.engine.adopt_plex import adopt_from_plex
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide.profiles import below_cutoff
from mediaman.domain.engine.library import on_disk, store, wanted
from mediaman.domain.engine.metadata.tmdb import (
    TmdbError,
    TmdbNotFoundError,
    TmdbRateLimitedError,
    TmdbResponseError,
)
from mediaman.domain.engine.metadata.types import (
    AltTitle,
    EpisodeInfo,
    MovieInfo,
    SeasonInfo,
    SeriesInfo,
)
from mediaman.domain.engine.release import quality
from mediaman.domain.library.metadata._plex_types import _season_to_item

NOW = "2026-01-01T12:00:00+00:00"
GONE = "2020-01-01"
SOON = "2026-06-01"


def _profile(conn, kind, cutoff):
    """A profile whose cutoff is the quality named *cutoff*, spanning the kind's whole ladder."""
    tiers = quality.ladder(kind)
    names = {q.name: i for i, tier in enumerate(tiers) for q in tier}
    return config_store.add_profile(
        conn, name=f"{kind} profile", kind=kind, min_quality=tiers[1][0].name,
        cutoff_quality=cutoff, max_quality=tiers[-1][0].name, rank=names.get,
    )  # fmt: skip


class FakePlex:
    def __init__(self, movies=(), seasons=(), broken=()):
        self.movies = list(movies)
        self.seasons = list(seasons)
        self.broken = set(broken)

    def get_movie_items(self, library_id):
        if library_id in self.broken:
            raise ConnectionError("http://plex.invalid:32400/library?X-Plex-Token=secret")
        return self.movies

    def get_show_seasons(self, library_id, *, specials=False):
        return self.seasons


class FakeTmdb:
    def __init__(self, series=None, tvdb=None, fail=False, movie=None, error=None):
        self._error = error or TmdbRateLimitedError("slow down")
        self._movie = movie
        self._series = series
        self._tvdb = tvdb or {}
        self._fail = fail
        self.finds = []

    def series(self, tmdb_id):
        if self._fail:
            raise self._error
        return self._series

    def movie(self, tmdb_id):
        if self._fail:
            raise self._error
        return self._movie

    def find_by_tvdb(self, tvdb_id):
        self.finds.append(tvdb_id)
        return self._tvdb.get(tvdb_id)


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


def _season(number, episodes, *, tmdb=7, tvdb=70, show="Example Show", key="s1", aired=None):
    return {
        "show_title": show, "show_rating_key": key, "season_number": number,
        "tmdb_id": tmdb, "tvdb_id": tvdb, "year": 2019,
        "episodes": [
            {"key": f"e{number}{n}", "number": n, "path": p, "air_date": (aired or {}).get(n)}
            for n, p in episodes
        ],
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


@pytest.fixture(autouse=True)
def files_on_disk(monkeypatch):
    """Plex's made-up paths count as on disk; a test that checks the disk puts the check back."""
    real = adopt_plex._unusable
    monkeypatch.setattr(adopt_plex, "_unusable", lambda root, sizes: {})
    return lambda: monkeypatch.setattr(adopt_plex, "_unusable", real)


@pytest.fixture
def libs(conn):
    def make(monitor_new="all", library="1", kind="movie", root="/media/movies", profile=None):
        root_id = store.add_root_folder(conn, kind if kind != "anime" else "anime", root, NOW)
        config_store.set_library_settings(
            conn, library, kind=kind, root_folder_id=root_id, monitor_new=monitor_new,
            profile_id=profile,
        )  # fmt: skip
        return root_id

    return make


def _films(conn):
    """The films that have a file."""
    rows = conn.execute("SELECT title FROM engine_movies WHERE file_id IS NOT NULL ORDER BY id")
    return [title for (title,) in rows]


def _shows(conn):
    """Each show with how many files its episodes have."""
    rows = conn.execute(
        "SELECT s.title, COUNT(DISTINCT e.file_id) FROM engine_series s"
        " LEFT JOIN engine_episodes e ON e.series_id = s.id GROUP BY s.id ORDER BY s.id"
    )
    return [tuple(row) for row in rows]


def test_a_movie_in_plex_becomes_a_movie_with_its_file_and_quality(conn, libs):
    libs()
    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)

    assert _films(conn) == ["Example Film"]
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


def test_an_adopted_movie_at_the_cutoff_is_not_wanted_even_under_monitor_new_all(conn, libs):
    libs(monitor_new="all", profile=_profile(conn, "movie", "Bluray-1080p"))
    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)
    assert wanted.wanted_movies(conn, below_cutoff) == []


def test_an_adopted_movie_below_the_cutoff_is_wanted_for_an_upgrade(conn, libs):
    libs(monitor_new="all", profile=_profile(conn, "movie", "Bluray-2160p"))
    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)
    assert [m["tmdb_id"] for m in wanted.wanted_movies(conn, below_cutoff)] == [50]


def test_a_movie_is_monitored_only_when_the_library_monitors_new_titles(conn, libs):
    libs(monitor_new="none")
    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)
    assert conn.execute("SELECT monitored FROM engine_movies").fetchone()[0] == 0


def test_running_again_adds_nothing_and_reports_the_title_as_tracked(conn, libs):
    libs()
    plex = FakePlex(movies=[_movie()])
    adopt_from_plex(conn, plex, None, now=NOW)
    again = adopt_from_plex(conn, plex, None, now=NOW)

    assert [(s.title, s.reason) for s in again.skipped] == [("Example Film", "already tracked")]
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_movie_files").fetchone()[0] == 1


def test_a_movie_whose_files_lie_outside_the_root_folder_is_skipped_not_added(conn, libs):
    libs()
    elsewhere = _movie(path="/other/Example Film (2020)/Example.Film.mkv")
    summary = adopt_from_plex(conn, FakePlex(movies=[elsewhere]), None, now=NOW)

    assert "Example Film" in [s.title for s in summary.skipped]
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0


def test_a_movie_whose_file_is_not_on_disk_is_not_added_saying_where_it_was_looked_for(
    conn, libs, tmp_path, files_on_disk
):
    files_on_disk()
    libs(root=str(tmp_path))
    missing = f"{tmp_path}/Example Film (2020)/Example.Film.mkv"
    summary = adopt_from_plex(conn, FakePlex(movies=[_movie(path=missing)]), None, now=NOW)

    assert [o.title for o in summary.owed] == ["library 1"]
    assert f"file is not on disk at {missing}" in summary.owed[0].reason
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0


def test_a_movie_found_on_disk_is_adopted(conn, libs, tmp_path, files_on_disk):
    files_on_disk()
    libs(root=str(tmp_path))
    there = tmp_path / "Example Film (2020)" / "Example.Film.mkv"
    there.parent.mkdir()
    there.write_bytes(b"x")
    film = _movie(path=str(there), size=1)
    adopt_from_plex(conn, FakePlex(movies=[film]), None, now=NOW)
    assert _films(conn) == ["Example Film"]


def test_a_movie_in_a_subfolder_of_the_library_gets_its_own_folder_not_the_subfolder(conn, libs):
    libs()
    films = [
        _movie(path="/media/movies/Action/Example Film (2020)/Example.Film.mkv"),
        _movie("Other Film", 51, "/media/movies/Action/Other Film (2021)/Other.Film.mkv"),
    ]
    adopt_from_plex(conn, FakePlex(movies=films), None, now=NOW)

    rows = conn.execute("SELECT id, path, file_id FROM engine_movies ORDER BY tmdb_id").fetchall()
    assert [r["path"] for r in rows] == ["Action/Example Film (2020)", "Action/Other Film (2021)"]
    assert [store.get_movie_file(conn, r["file_id"])["relative_path"] for r in rows] == [
        "Example.Film.mkv",
        "Other.Film.mkv",
    ]


def test_a_file_at_a_windows_path_is_skipped_with_the_reason(conn, libs):
    libs()
    windows = "D:\\Films\\Example Film (2020)\\Example.Film.mkv"
    summary = adopt_from_plex(conn, FakePlex(movies=[_movie(path=windows)]), None, now=NOW)

    assert _films(conn) == []
    assert [s.title for s in summary.skipped] == ["Example Film"]
    assert "Windows" in summary.skipped[0].reason


def test_a_show_whose_season_folder_sits_straight_under_the_root_is_skipped(conn, libs):
    libs(library="2", kind="tv", root="/media/tv")
    ep = "/media/tv/Season 01/Example.Show.S01E01.mkv"
    tmdb = FakeTmdb(series=_info())
    summary = adopt_from_plex(conn, FakePlex(seasons=[_season(1, [(1, ep)])]), tmdb, now=NOW)

    assert _shows(conn) == []
    assert [(s.title, s.reason) for s in summary.skipped] == [
        (
            "Example Show",
            "mediaman cannot tell which folder is the show's own, so it is left as it is",
        )
    ]


def test_a_show_whose_files_are_not_on_disk_is_owed_and_nothing_of_it_written(
    conn, libs, tmp_path, files_on_disk
):
    files_on_disk()
    libs(library="2", kind="tv", root=str(tmp_path))
    ep = f"{tmp_path}/Example Show/Season 01/Example.Show.S01E01.mkv"
    tmdb = FakeTmdb(series=_info())
    summary = adopt_from_plex(conn, FakePlex(seasons=[_season(1, [(1, ep)])]), tmdb, now=NOW)

    assert f"file is not on disk at {ep}" in summary.owed[0].reason
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0


def test_the_path_mapper_translates_plex_paths_to_the_engine_root(conn, libs):
    libs()
    in_plex = _movie(path="/plex/movies/Example Film (2020)/Example.Film.2020.720p.WEB-DL.mkv")
    mapper = PathMapper([("/plex/movies", "/media/movies")])
    adopt_from_plex(conn, FakePlex(movies=[in_plex]), None, now=NOW, from_plex=mapper)
    assert _films(conn) == ["Example Film"]


def test_a_movie_without_a_tmdb_id_is_skipped_with_the_reason(conn, libs):
    libs()
    summary = adopt_from_plex(conn, FakePlex(movies=[_movie(tmdb=None)]), None, now=NOW)
    assert _films(conn) == [] and "TMDB id" in summary.skipped[0].reason


def test_a_library_without_a_root_folder_is_skipped(conn):
    config_store.set_library_settings(conn, "9", kind="movie")
    summary = adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)
    assert _films(conn) == [] and summary.skipped[0].title == "library 9"


def _tv(conn, libs, monitor_new="all", profile=None):
    libs(monitor_new=monitor_new, library="2", kind="tv", root="/media/tv", profile=profile)


def _show_plex(*extra):
    return FakePlex(seasons=[_season(1, [(1, EP1), (2, EP2)]), *extra])


def test_a_show_is_taken_as_any_other_and_looked_at_next_for_what_its_files_say(conn, libs):
    _tv(conn, libs)
    adopt_from_plex(conn, _show_plex(), FakeTmdb(replace(_info(), anime=True)), now=NOW)

    show = conn.execute("SELECT * FROM engine_series").fetchone()
    assert (show["series_type"], show["last_refreshed_at"]) == ("standard", None)


def test_a_show_in_an_anime_library_is_taken_as_anime(conn, libs):
    libs(library="2", kind="anime", root="/media/tv")
    adopt_from_plex(conn, _show_plex(), FakeTmdb(_info()), now=NOW)

    assert conn.execute("SELECT series_type FROM engine_series").fetchone()[0] == "anime"


def test_a_show_gets_its_episodes_from_tmdb_and_its_files_attached(conn, libs):
    _tv(conn, libs)
    adopt_from_plex(conn, _show_plex(), FakeTmdb(_info()), now=NOW)

    assert _shows(conn) == [("Example Show", 2)]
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


def test_only_the_episode_missing_from_plex_is_wanted_when_the_files_meet_the_cutoff(conn, libs):
    _tv(conn, libs, monitor_new="all", profile=_profile(conn, "tv", "WEBDL-720p"))
    adopt_from_plex(conn, _show_plex(), FakeTmdb(_info()), now=NOW)
    assert [r["episode_number"] for r in wanted.wanted_episodes(conn, below_cutoff)] == [3]


def test_an_adopted_episode_below_the_cutoff_is_wanted_for_an_upgrade(conn, libs):
    _tv(conn, libs, monitor_new="all", profile=_profile(conn, "tv", "Bluray-1080p"))
    adopt_from_plex(conn, _show_plex(), FakeTmdb(_info()), now=NOW)
    # episode 1 is a 720p web file and episode 2 a 1080p Blu-ray: only the first can be upgraded
    assert [r["episode_number"] for r in wanted.wanted_episodes(conn, below_cutoff)] == [1, 3]


def test_under_monitor_new_none_nothing_of_an_adopted_show_is_wanted(conn, libs):
    _tv(conn, libs, monitor_new="none", profile=_profile(conn, "tv", "Bluray-2160p"))
    adopt_from_plex(conn, _show_plex(), FakeTmdb(_info()), now=NOW)
    assert wanted.wanted_episodes(conn, below_cutoff) == []


def test_a_file_holding_two_episodes_is_one_file_for_both(conn, libs):
    _tv(conn, libs)
    both = "/media/tv/Example Show/Season 01/Example.Show.S01E01E02.1080p.WEB-DL.mkv"
    plex = FakePlex(seasons=[_season(1, [(1, both), (2, both)])])
    adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 1
    linked = conn.execute(
        "SELECT file_id FROM engine_episodes WHERE file_id IS NOT NULL"
    ).fetchall()
    assert len(linked) == 2 and len({r[0] for r in linked}) == 1


def test_a_show_known_to_plex_only_by_tvdb_is_found_through_tmdb(conn, libs):
    _tv(conn, libs)
    plex = FakePlex(seasons=[_season(1, [(1, EP1)], tmdb=None)])
    tmdb = FakeTmdb(_info(), tvdb={70: 7})
    adopt_from_plex(conn, plex, tmdb, now=NOW)

    assert tmdb.finds == [70] and _shows(conn) == [("Example Show", 1)]


def test_a_show_is_skipped_when_no_tmdb_client_is_given(conn, libs):
    _tv(conn, libs)
    summary = adopt_from_plex(conn, _show_plex(), None, now=NOW)
    assert "TMDB" in summary.skipped[0].reason
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0


def test_a_tmdb_failure_leaves_nothing_of_the_show_behind(conn, libs):
    _tv(conn, libs)
    summary = adopt_from_plex(conn, _show_plex(), FakeTmdb(fail=True), now=NOW)
    assert len(summary.owed) == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0


def test_a_show_whose_files_match_no_tmdb_episode_is_rolled_back(conn, libs):
    _tv(conn, libs)
    plex = FakePlex(seasons=[_season(5, [(1, EP1)])])
    summary = adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

    assert summary.skipped[-1].title == "Example Show"
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0


def test_a_show_is_adopted_once_when_run_twice(conn, libs):
    _tv(conn, libs)
    tmdb = FakeTmdb(_info())
    adopt_from_plex(conn, _show_plex(), tmdb, now=NOW)
    again = adopt_from_plex(conn, _show_plex(), tmdb, now=NOW)

    assert again.skipped[0].reason == "already tracked"
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 2


def test_a_second_copy_of_an_episode_in_plex_does_not_replace_the_first(conn, libs):
    _tv(conn, libs)
    copy = "/media/tv/Example Show/Season 01/Example.Show.S01E01.2160p.WEB-DL.mkv"
    plex = FakePlex(seasons=[_season(1, [(1, EP1), (1, copy)])])
    adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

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


@pytest.mark.parametrize("kind", ["movie", "series"])
def test_an_adopted_title_keeps_which_of_its_other_names_is_the_original(conn, libs, kind):
    names = (AltTitle("Film Exemple", "original"),)
    if kind == "movie":
        libs()
        plex = FakePlex(movies=[_movie()])
        tmdb = FakeTmdb(movie=MovieInfo(50, "Example Film", alt_titles=names))
    else:
        _tv(conn, libs)
        plex, tmdb = _show_plex(), FakeTmdb(replace(_info(), alt_titles=names))

    adopt_from_plex(conn, plex, tmdb, now=NOW)

    assert conn.execute("SELECT source FROM engine_title_aliases").fetchone()[0] == "original"


def test_a_movie_tmdb_is_not_found_for_is_adopted_with_plex_data(conn, libs):
    libs()
    tmdb = FakeTmdb(fail=True, error=TmdbNotFoundError("gone"))
    summary = adopt_from_plex(conn, FakePlex(movies=[_movie()]), tmdb, now=NOW)
    row = conn.execute("SELECT * FROM engine_movies").fetchone()
    assert summary.skipped == []
    assert row["runtime_minutes"] is None and row["title"] == "Example Film"


@pytest.mark.parametrize("error", [TmdbRateLimitedError("slow down"), TmdbError("HTTP 503")])
def test_a_movie_is_left_for_the_next_run_when_tmdb_is_briefly_unavailable(conn, libs, error):
    libs()
    tmdb = FakeTmdb(fail=True, error=error)
    summary = adopt_from_plex(conn, FakePlex(movies=[_movie()]), tmdb, now=NOW)
    assert [(o.title, o.reason) for o in summary.owed] == [
        ("Example Film", "TMDB could not be read for it")
    ]
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0


def test_a_library_plex_cannot_list_is_owed_without_url_or_token(conn, libs):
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
    assert _films(conn) == ["Example Film"]
    owed = summary.owed[0]
    assert owed.title == "library 1"
    assert "secret" not in owed.reason and "plex.invalid" not in owed.reason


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
    adopt_from_plex(conn, FakePlex(seasons=[first, other]), tmdb, now=NOW)
    assert [files for _, files in _shows(conn)] == [1, 1]


def test_files_a_show_could_not_take_leave_their_episodes_unwanted(conn, libs):
    _tv(conn, libs)
    stray = "/media/tv/Example Show Remux/S01E02.mkv"
    plex = FakePlex(seasons=[_season(1, [(1, EP1), (2, stray)]), _season(9, [(1, EP1 + "x")])])
    summary = adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)
    assert _shows(conn) == [("Example Show", 1)]
    assert summary.skipped == []
    ep2 = conn.execute("SELECT monitored FROM engine_episodes WHERE episode_number = 2").fetchone()
    assert ep2["monitored"] == 0


def test_a_film_takes_its_largest_file_under_the_root_folder(conn, libs):
    libs()
    base = "/media/movies/Example Film (2020)/"
    big, small = base + "Example.Film.2020.1080p.BluRay.mkv", base + "Example.Film.2020.720p.mkv"
    movie = _movie(path=big)
    movie["tracked_files"] = [
        {"path": big, "size": 9_000},
        {"path": small, "size": 5_000},
        {"path": "/other/Example Film (2020)/Example.Film.mkv", "size": 7_000},
        {"path": "/media/movies/Loose.mkv", "size": 1_000},
    ]
    summary = adopt_from_plex(conn, FakePlex(movies=[movie]), None, now=NOW)

    assert summary.skipped == []
    names = [row[0] for row in conn.execute("SELECT relative_path FROM engine_movie_files")]
    assert names == ["Example.Film.2020.1080p.BluRay.mkv"]


@pytest.mark.parametrize(
    "path",
    [
        "/media/tv/Example.Show.S01E02.mkv",
        "/elsewhere/Example Show/Example.Show.S01E02.mkv",
    ],
    ids=["loose in the root folder", "outside the root folder"],
)
def test_a_file_that_cannot_be_placed_leaves_its_episode_unwanted(conn, libs, path):
    _tv(conn, libs, profile=_profile(conn, "tv", "WEBDL-720p"))
    plex = FakePlex(seasons=[_season(1, [(1, EP1), (2, path)])])
    adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

    assert _shows(conn) == [("Example Show", 1)]
    assert [r["episode_number"] for r in wanted.wanted_episodes(conn, below_cutoff)] == [3]


def test_a_file_without_an_episode_number_keeps_no_show_out(conn, libs):
    _tv(conn, libs)
    nameless = "/media/tv/Example Show/Season 01/Extras.mkv"
    plex = FakePlex(seasons=[_season(1, [(1, EP1), (None, nameless)])])
    summary = adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)
    assert _shows(conn) == [("Example Show", 1)] and summary.skipped == []


def test_an_episode_plex_holds_no_file_for_stays_wanted(conn, libs):
    _tv(conn, libs, profile=_profile(conn, "tv", "WEBDL-720p"))
    plex = FakePlex(seasons=[_season(1, [(1, EP1), (2, "")])])
    summary = adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)
    assert summary.skipped == []
    assert [r["episode_number"] for r in wanted.wanted_episodes(conn, below_cutoff)] == [2, 3]


def test_a_rolled_back_show_is_skipped_with_its_first_reason(conn, libs):
    _tv(conn, libs)
    loose = "/media/tv/Example.Show.S05E01.mkv"
    plex = FakePlex(seasons=[_season(5, [(1, EP1), (2, loose)])])
    summary = adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

    assert [(s.title, s.reason) for s in summary.skipped] == [
        ("Example Show", "file is loose in the root folder (and 1 more file)")
    ]
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0


def _dated(*days):
    """A TMDB show whose episodes 1.. air on the given days."""
    episodes = tuple(
        EpisodeInfo(1, n, title=f"Ep {n}", air_date_utc=day, tmdb_episode_id=100 + n)
        for n, day in enumerate(days, start=1)
    )
    return SeriesInfo(
        tmdb_id=7, title="Example Show", tvdb_id=70, year=2019, seasons=(SeasonInfo(1, episodes),)
    )  # fmt: skip


def _file_of(conn, number):
    row = conn.execute(
        "SELECT f.relative_path FROM engine_episodes e"
        " JOIN engine_episode_files f ON f.id = e.file_id WHERE e.episode_number = ?",
        (number,),
    ).fetchone()
    return row and row[0]


def test_air_dates_within_a_day_attach_by_number(conn, libs):
    _tv(conn, libs)
    plex = FakePlex(seasons=[_season(1, [(1, EP1)], aired={1: "2020-03-02"})])
    tmdb = FakeTmdb(_dated("2020-03-01T23:00:00+00:00", "2020-03-08"))
    adopt_from_plex(conn, plex, tmdb, now=NOW)
    assert _file_of(conn, 1).endswith("S01E01.720p.WEB-DL.mkv")


def test_the_air_date_of_a_real_season_item_reaches_the_cross_check(conn, libs):
    _tv(conn, libs)
    ep = SimpleNamespace(
        ratingKey=21, index=1, addedAt=None, originallyAvailableAt=datetime(2020, 3, 15),
        media=[SimpleNamespace(parts=[SimpleNamespace(file=EP1, size=500)])],
    )  # fmt: skip
    show = SimpleNamespace(
        ratingKey=10, title="Example Show", updatedAt=None, thumb="/t", guid="local://1",
        guids=[], genres=[], studio=None, librarySectionTitle="TV Shows", year=2019,
    )  # fmt: skip
    season = SimpleNamespace(ratingKey=11, index=1, addedAt=None, episodes=lambda: [ep])
    item = {**_season(1, []), **_season_to_item(show, season)}
    item["tmdb_id"], item["tvdb_id"] = 7, 70
    tmdb = FakeTmdb(_dated("2020-03-01", "2020-03-08", "2020-03-15"))
    adopt_from_plex(conn, FakePlex(seasons=[item]), tmdb, now=NOW)
    assert _file_of(conn, 3).endswith("S01E01.720p.WEB-DL.mkv") and _file_of(conn, 1) is None


def test_a_file_without_an_air_date_attaches_by_number(conn, libs):
    _tv(conn, libs)
    plex = FakePlex(seasons=[_season(1, [(1, EP1)])])
    adopt_from_plex(conn, plex, FakeTmdb(_dated("2020-03-01", "2020-03-08")), now=NOW)
    assert _file_of(conn, 1).endswith("S01E01.720p.WEB-DL.mkv")


def test_a_file_whose_number_disagrees_in_air_date_goes_to_the_episode_that_aired_then(conn, libs):
    _tv(conn, libs)
    # Plex numbers it 1 but it aired on the day TMDB lists as episode 3
    plex = FakePlex(seasons=[_season(1, [(1, EP1)], aired={1: "2020-03-15"})])
    tmdb = FakeTmdb(_dated("2020-03-01", "2020-03-08", "2020-03-15"))
    summary = adopt_from_plex(conn, plex, tmdb, now=NOW)

    assert summary.skipped == []
    assert _file_of(conn, 3).endswith("S01E01.720p.WEB-DL.mkv") and _file_of(conn, 1) is None


def test_a_file_whose_air_date_fits_no_single_episode_is_not_attached_and_not_wanted(conn, libs):
    _tv(conn, libs, profile=_profile(conn, "tv", "WEBDL-720p"))
    plex = FakePlex(
        seasons=[_season(1, [(1, EP1), (2, EP2)], aired={1: "2020-03-01", 2: "2020-04-20"})]
    )
    tmdb = FakeTmdb(_dated("2020-03-01", "2020-03-08", "2020-03-08"))
    adopt_from_plex(conn, plex, tmdb, now=NOW)

    assert _file_of(conn, 1) is not None and _file_of(conn, 2) is None
    # episode 2 is not fetched again; episode 3 is not in Plex and still is
    assert [r["episode_number"] for r in wanted.wanted_episodes(conn, below_cutoff)] == [3]


def test_two_files_aired_on_one_day_are_not_both_attached_to_it(conn, libs):
    _tv(conn, libs)
    plex = FakePlex(
        seasons=[_season(1, [(1, EP1), (2, EP2)], aired={1: "2020-03-08", 2: "2020-03-08"})]
    )
    tmdb = FakeTmdb(_dated("2020-01-01", "2020-01-08", "2020-03-08"))
    adopt_from_plex(conn, plex, tmdb, now=NOW)
    assert _file_of(conn, 3) is not None
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 1


def test_a_movie_that_cannot_come_across_is_one_line_however_many_files_it_has(conn, libs):
    libs()
    movie = _movie()
    movie["tracked_files"] = [
        {"path": f"/elsewhere/Example Film (2020)/part{n}.mkv", "size": 1_000} for n in range(3)
    ]
    summary = adopt_from_plex(conn, FakePlex(movies=[movie]), None, now=NOW)

    assert [(s.title, s.reason) for s in summary.skipped] == [
        ("Example Film", "file is outside the root folder (and 2 more files)")
    ]


def test_a_show_that_cannot_come_across_is_one_line_however_many_files_it_has(conn, libs):
    _tv(conn, libs)
    loose = [f"/media/tv/Example.Show.S01E0{n}.mkv" for n in (1, 2, 3)]
    plex = FakePlex(seasons=[_season(1, [(n, p) for n, p in enumerate(loose, 1)])])
    summary = adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

    assert _shows(conn) == []
    assert [(s.title, s.reason) for s in summary.skipped if s.title == "Example Show"] == [
        ("Example Show", "file is loose in the root folder (and 2 more files)")
    ]


ARRIVED = datetime.fromisoformat("2023-05-04T08:00:00+00:00")


def test_an_adopted_movie_file_dates_from_when_plex_had_it_not_the_adoption(conn, libs):
    libs()
    other = _movie(title="Other", tmdb=51, path="/media/movies/Other (2020)/Other.mkv")
    films = [{**_movie(), "added_at": ARRIVED}, other]

    adopt_from_plex(conn, FakePlex(movies=films), None, now=NOW)

    added = conn.execute(
        "SELECT m.tmdb_id, f.added_at FROM engine_movies m"
        " JOIN engine_movie_files f ON f.id = m.file_id ORDER BY m.tmdb_id"
    ).fetchall()
    assert [tuple(r) for r in added] == [(50, ARRIVED.isoformat()), (51, NOW)]


def test_an_adopted_episode_file_dates_from_when_plex_had_its_season(conn, libs):
    _tv(conn, libs)
    plex = FakePlex(seasons=[{**_season(1, [(1, EP1), (2, EP2)]), "added_at": ARRIVED}])

    adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

    dates = {r[0] for r in conn.execute("SELECT added_at FROM engine_episode_files")}
    assert dates == {ARRIVED.isoformat()}


# --- titles asked for before the library is read ---


def _asked_movie(conn, root, **more):
    film = store.add_movie(
        conn, tmdb_id=50, title="Example Film", now=NOW, root_folder_id=root, path="Example Film",
        plex_library_id="1", **more,
    )  # fmt: skip
    conn.commit()
    return film


def _asked_show(conn, root, seasons=3, asked=1):
    """A show with two aired episodes a season, of which only season *asked* is wanted."""
    show = store.add_series(
        conn, tmdb_id=7, title="Example Show", now=NOW, monitor_new="none", tvdb_id=70,
        root_folder_id=root, path="Example Show", plex_library_id="1",
    )  # fmt: skip
    for season in range(1, seasons + 1):
        store.add_season(conn, show, season, season == asked)
        for n in (1, 2):
            store.add_episode(
                conn, show, season, n, monitored=int(season == asked), air_date_utc=GONE
            )
    conn.commit()
    return show


def _plex_show(*seasons, episodes=(1, 2)):
    return FakePlex(
        seasons=[
            _season(s, [
                (n, f"/media/tv/Drama/Example Show/Season {s:02d}/Show.S{s:02d}E{n:02d}.1080p.mkv")
                for n in episodes
            ])
            for s in seasons
        ]
    )  # fmt: skip


def _held(conn):
    return [
        (e["season_number"], e["episode_number"], e["file_id"] is not None, e["monitored"])
        for e in conn.execute(
            "SELECT * FROM engine_episodes ORDER BY season_number, episode_number"
        )
    ]


def _grab(conn, tracking="t1", **items):
    kind = "movie" if "movie_id" in items else "tv"
    grab = state.begin_grab(
        conn, tracking_id=tracking, kind=kind, title_id=1, release_title="R", origin="press",
        now=NOW, **items,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "downloading", NOW)
    return grab


def test_a_film_asked_for_before_the_library_was_read_takes_the_file_plex_has(conn, libs):
    root = libs(profile=_profile(conn, "movie", "Bluray-1080p"))
    film = _asked_movie(conn, root)
    assert wanted.wanted_movies(conn, below_cutoff) != []

    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)
    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)

    assert wanted.wanted_movies(conn, below_cutoff) == []
    assert store.get_title_path(conn, "movie", film) == "/media/movies/Example Film (2020)"
    row = store.get_movie(conn, film)
    assert (row["monitored"], row["file_id"]) == (1, 1)
    assert conn.execute("SELECT COUNT(*) FROM engine_movie_files").fetchone()[0] == 1


@pytest.mark.parametrize("why", ["evicted", "has a file", "not on disk"])
def test_a_tracked_film_takes_no_file_it_should_not(conn, libs, tmp_path, files_on_disk, why):
    film = _asked_movie(conn, libs())
    if why == "evicted":
        wanted.mark_evicted(conn, "movie", film, None, NOW)
    elif why == "has a file":
        store.add_movie_file(conn, film, "mine.mkv", NOW, size_bytes=1)
    else:
        files_on_disk()
    conn.commit()
    before = tuple(store.get_movie(conn, film))

    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)

    assert tuple(store.get_movie(conn, film)) == before


def test_one_season_asked_for_first_leaves_every_file_of_the_show_known_and_the_wish_as_it_was(
    conn, libs
):
    show = _asked_show(conn, libs(kind="tv", root="/media/tv"))

    adopt_from_plex(conn, _plex_show(1, 2, 3), None, now=NOW)

    assert _held(conn) == [(s, n, True, int(s == 1)) for s in (1, 2, 3) for n in (1, 2)]
    assert store.get_title_path(conn, "series", show) == "/media/tv/Drama/Example Show"
    adopt_from_plex(conn, _plex_show(1, 2, 3), None, now=NOW)
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 6


def test_an_episode_with_a_file_keeps_it_and_one_in_another_folder_is_left_alone(conn, libs):
    show = _asked_show(conn, libs(kind="tv", root="/media/tv"), seasons=1)
    (first, second) = [e["id"] for e in store.list_episodes(conn, show)]
    mine = store.add_episode_file(conn, first, "Season 01/mine.mkv", NOW, size_bytes=1)
    conn.commit()

    summary = adopt_from_plex(conn, _plex_show(1), None, now=NOW)

    assert [x.reason for x in summary.skipped] == ["already tracked"]
    assert store.get_episode(conn, first)["file_id"] == mine
    assert store.get_episode(conn, second)["file_id"] is None
    assert store.get_title_path(conn, "series", show) == "/media/tv/Example Show"


def test_a_download_under_way_for_what_plex_has_is_stopped(conn, libs):
    film = _asked_movie(conn, libs())
    grab = _grab(conn, movie_id=film)

    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)

    assert state.get_grab(conn, grab)["state"] == "cancelled"
    assert store.get_movie(conn, film)["file_id"] is not None


def _pressed_after_stops(monkeypatch, conn, times=1, **items):
    """A download asked for between a stopping of downloads and the write, *times* times over;
    holds their grabs."""
    stop, grabs = adopt_plex.stop_downloads, []

    def stop_then_press(*args, **kwargs):
        stopped = stop(*args, **kwargs)
        asked = [kwargs.get("movie_id"), *kwargs.get("episode_ids", ())]
        ours = {items.get("movie_id"), *items.get("episode_ids", ())} - {None}
        if len(grabs) < times and ours.intersection(asked):
            grabs.append(_grab(conn, f"late{len(grabs)}", **items))
        return stopped

    monkeypatch.setattr(adopt_plex, "stop_downloads", stop_then_press)
    return grabs


def test_a_film_s_download_that_slips_in_is_stopped_in_the_same_reading(conn, libs, monkeypatch):
    film = _asked_movie(conn, libs())
    grabs = _pressed_after_stops(monkeypatch, conn, movie_id=film)

    summary = adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)

    assert [state.get_grab(conn, g)["state"] for g in grabs] == ["cancelled"]
    assert store.get_movie(conn, film)["file_id"] is not None
    assert (summary.owed, summary.late) == ([], 0)


@pytest.mark.parametrize("downloading", [(0,), (0, 1)])
def test_an_episode_s_download_that_slips_in_is_stopped_in_the_same_reading(
    conn, libs, monkeypatch, downloading
):
    show = _asked_show(conn, libs(kind="tv", root="/media/tv"), seasons=1)
    episodes = [e["id"] for e in store.list_episodes(conn, show)]
    pressed = [episodes[i] for i in downloading]
    grabs = _pressed_after_stops(monkeypatch, conn, episode_ids=pressed)

    summary = adopt_from_plex(conn, _plex_show(1), None, now=NOW)

    assert [state.get_grab(conn, g)["state"] for g in grabs] == ["cancelled"]
    assert _held(conn) == [(1, 1, True, 1), (1, 2, True, 1)]
    assert summary.owed == []


def test_a_download_that_slips_in_for_an_episode_kept_in_another_folder_is_stopped(
    conn, libs, monkeypatch
):
    show = _asked_show(conn, libs(kind="tv", root="/media/tv"), seasons=1)
    (first, second) = [e["id"] for e in store.list_episodes(conn, show)]
    store.add_episode_file(conn, first, "Season 01/mine.mkv", NOW, size_bytes=1)
    conn.commit()
    grabs = _pressed_after_stops(monkeypatch, conn, episode_ids=[second])

    summary = adopt_from_plex(conn, _plex_show(1), None, now=NOW)

    assert [state.get_grab(conn, g)["state"] for g in grabs] == ["cancelled"]
    assert store.get_episode(conn, second)["monitored"] == 0
    assert summary.owed == []


def test_a_download_that_slips_in_again_and_again_is_left_owed_after_a_few_tries(
    conn, libs, monkeypatch
):
    film = _asked_movie(conn, libs())
    grabs = _pressed_after_stops(monkeypatch, conn, times=99, movie_id=film)

    summary = adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)

    assert len(grabs) == adopt_plex.TRIES
    assert ([o.title for o in summary.owed], summary.late, summary.skipped) == (
        ["Example Film"], 1, []
    )  # fmt: skip
    assert store.get_movie(conn, film)["file_id"] is None


def test_an_episode_elsewhere_whose_download_keeps_slipping_in_is_owed_beside_what_was_taken(
    conn, libs, monkeypatch
):
    show = _asked_show(conn, libs(kind="tv", root="/media/tv"), seasons=2)
    episodes = [e["id"] for e in store.list_episodes(conn, show)]
    store.add_episode_file(conn, episodes[0], "Season 01/mine.mkv", NOW, size_bytes=1)
    conn.commit()
    _pressed_after_stops(monkeypatch, conn, times=99, episode_ids=episodes[2:3])
    plex = FakePlex(
        seasons=[
            _season(1, [(2, "/media/tv/Example Show/Season 01/Show.S01E02.1080p.mkv")]),
            _season(2, [(1, "/media/tv/Drama/Example Show/Season 02/Show.S02E01.1080p.mkv")]),
        ]
    )

    summary = adopt_from_plex(conn, plex, None, now=NOW)

    assert store.get_episode(conn, episodes[1])["file_id"] is not None
    assert [o.title for o in summary.owed] == ["Example Show"]


def test_a_download_that_slips_in_is_left_alone_where_plex_gives_its_file_no_size(
    conn, libs, monkeypatch
):
    film = _asked_movie(conn, libs())
    grabs = _pressed_after_stops(monkeypatch, conn, movie_id=film)

    summary = adopt_from_plex(conn, FakePlex(movies=[_movie(size=0)]), None, now=NOW)

    assert summary.owed == [] and adopt_plex.files_not_found(conn) == 1
    assert store.get_movie(conn, film)["file_id"] is None
    assert state.get_grab(conn, grabs[0])["state"] == "downloading"


def test_a_download_being_put_in_the_library_goes_on_and_its_title_is_not_touched(conn, libs):
    film = _asked_movie(conn, libs())
    grab = _grab(conn, movie_id=film)
    state.set_grab_state(conn, grab, "completed", NOW)
    state.set_grab_state(conn, grab, "importing", NOW)

    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)

    assert state.get_grab(conn, grab)["state"] == "importing"
    row = store.get_movie(conn, film)
    assert (row["file_id"], row["path"]) == (None, "Example Film")


def test_a_season_s_download_is_stopped_for_the_episode_plex_has_and_the_rest_stays_wanted(
    conn, libs
):
    show = _asked_show(conn, libs(kind="tv", root="/media/tv"), seasons=1)
    (first, second) = [e["id"] for e in store.list_episodes(conn, show)]
    grab = _grab(conn, episode_ids=[first, second])

    adopt_from_plex(conn, _plex_show(1, episodes=(1,)), None, now=NOW)

    assert state.get_grab(conn, grab)["state"] == "cancelled"
    assert _held(conn) == [(1, 1, True, 1), (1, 2, False, 1)]


# --- what is still owed ---


class _Libraries(FakePlex):
    """Two film libraries, "1" in /media/movies and "2" in /media/more, of three films each."""

    def get_movie_items(self, library_id):
        super().get_movie_items(library_id)
        root = "movies" if library_id == "1" else "more"
        first = int(library_id) * 100
        return [
            _movie(f"Film {n}", n, f"/media/{root}/Film {n} (2020)/Film.{n}.1080p.mkv", size=10)
            for n in range(first, first + 3)
        ]


@pytest.fixture
def two_libraries(libs):
    libs(monitor_new="none")
    libs(monitor_new="none", library="2", root="/media/more")


def test_a_library_plex_drops_is_owed_by_name_and_the_other_still_comes(conn, two_libraries):
    summary = adopt_from_plex(
        conn,
        _Libraries(broken=["2"]),
        FakeTmdb(movie=None),
        now=NOW,
        names={"1": "Films", "2": "More Films"},
    )

    assert len(_films(conn)) == 3
    assert [o.title for o in summary.owed] == ["More Films"] and summary.skipped == []


def test_titles_tmdb_was_not_read_for_are_owed_and_it_is_not_asked_for_ever(conn, two_libraries):
    asked = []

    class Down(FakeTmdb):
        def movie(self, tmdb_id):
            asked.append(tmdb_id)
            raise TmdbRateLimitedError("slow down")

    summary = adopt_from_plex(conn, _Libraries(), Down(), now=NOW)

    assert len(summary.owed) == 6 and summary.skipped == []
    assert len(asked) == 5


@pytest.mark.parametrize("how", ["not there", "silent"])
def test_a_library_with_none_of_its_titles_on_disk_is_owed_not_skipped(
    conn, two_libraries, monkeypatch, how
):
    def unusable(root, sizes):
        if root != "/media/more":
            return {}
        if how == "silent":
            raise on_disk.DiskSilent(root)
        return dict.fromkeys(sizes, "is not on disk")

    monkeypatch.setattr(adopt_plex, "_unusable", unusable)

    summary = adopt_from_plex(conn, _Libraries(), FakeTmdb(), now=NOW)

    assert len(_films(conn)) == 3
    assert [o.title for o in summary.owed] == ["library 2"] and summary.skipped == []


def test_one_title_missing_from_a_library_that_is_there_is_skipped_for_good(
    conn, two_libraries, monkeypatch
):
    monkeypatch.setattr(
        adopt_plex,
        "_unusable",
        lambda root, sizes: {p: "is not on disk" for p in sizes if "Film 201" in p},
    )

    summary = adopt_from_plex(conn, _Libraries(), FakeTmdb(), now=NOW)

    assert [x.title for x in summary.skipped] == ["Film 201"] and summary.owed == []


# --- files that are not the ones Plex has ---


def test_a_folder_that_holds_another_copy_of_the_film_is_not_taken_for_plexs(
    conn, libs, tmp_path, files_on_disk
):
    files_on_disk()
    libs(root=str(tmp_path))
    film = tmp_path / "Example Film (2020)" / "Example Film.mkv"
    film.parent.mkdir()
    film.write_bytes(b"x" * 5000)

    wrong = adopt_from_plex(
        conn, FakePlex(movies=[_movie(path=str(film), size=100)]), None, now=NOW
    )
    assert _films(conn) == []
    assert "another size" in wrong.owed[0].reason
    adopt_from_plex(conn, FakePlex(movies=[_movie(path=str(film), size=5000)]), None, now=NOW)
    assert _films(conn) == ["Example Film"]


# --- a show's own folder ---


def _three_seasons(tvdb=70):
    return SeriesInfo(
        tmdb_id=7, title="Example Show", tvdb_id=tvdb, year=2019,
        seasons=tuple(
            SeasonInfo(s, tuple(
                EpisodeInfo(s, n, title=f"E{n}", air_date_utc=GONE, tmdb_episode_id=s * 100 + n)
                for n in (1, 2)
            ))
            for s in (1, 2, 3)
        ),
    )  # fmt: skip


def _in_folders(name, seasons=(1, 2, 3), show="Example Show"):
    return FakePlex(
        seasons=[
            _season(s, [
                (n, f"/media/tv/{show}/{name.format(s)}/Show.S0{s}E0{n}.mkv".replace("//", "/"))
                for n in (1, 2)
            ])
            for s in seasons
        ]
    )  # fmt: skip


@pytest.mark.parametrize(
    "name",
    ["Staffel {}", "Season {} (2019)", "Example.Show.S0{}.1080p.BluRay-GRP", "Saison 0{}", "Season {} - 1080p", "Teil {}", "{}"],
)  # fmt: skip
@pytest.mark.parametrize("seasons", [(1, 2, 3), (1,)], ids=["all seasons", "one season"])
def test_a_show_keeps_its_own_folder_however_its_season_folders_are_named(
    conn, libs, name, seasons
):
    libs(kind="tv", root="/media/tv", monitor_new="future")

    summary = adopt_from_plex(
        conn, _in_folders(name, seasons), FakeTmdb(series=_three_seasons()), now=NOW
    )

    assert summary.skipped == []
    assert conn.execute("SELECT path FROM engine_series").fetchone()[0] == "Example Show"
    files = conn.execute("SELECT relative_path FROM engine_episode_files ORDER BY 1").fetchall()
    assert len(files) == 2 * len(seasons)
    assert all(f[0].startswith(name.format(s)) for f, s in zip(files[::2], seasons, strict=True))


@pytest.mark.parametrize(
    "paths",
    [
        # Each season in a folder of its own under the root, and none for the show.
        {1: "Example.Show.S01.1080p-GRP", 2: "Example.Show.S02.1080p-GRP"},
        # Both seasons in the folder of one, under the root.
        {1: "Season 01", 2: "Season 01"},
        # Nothing says which of the two is the show's.
        {1: "Something/Else"},
        {1: "Season 01"},
    ],
    ids=[
        "no folder for the show",
        "one season's",
        "strange names",
        "season under the root",
    ],
)
def test_a_show_whose_folder_cannot_be_told_is_left_for_a_person(conn, libs, paths):
    libs(kind="tv", root="/media/tv", monitor_new="future")
    plex = FakePlex(
        seasons=[_season(s, [(1, f"/media/tv/{f}/S0{s}E01.mkv")]) for s, f in paths.items()]
    )

    summary = adopt_from_plex(conn, plex, FakeTmdb(series=_three_seasons()), now=NOW)

    assert [x.title for x in summary.skipped] == ["Example Show"]
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0


def test_a_folder_two_shows_share_is_neither_s_own(conn, libs):
    libs(kind="tv", root="/media/tv", monitor_new="future")
    plex = FakePlex(
        seasons=[
            _season(1, [(1, "/media/tv/Example Shows/a.S01E01.mkv")]),
            _season(
                1, [(1, "/media/tv/Example Shows/b.S01E01.mkv")],
                show="Example Shows", key="s2", tmdb=8, tvdb=80,
            ),
        ]
    )  # fmt: skip

    summary = adopt_from_plex(conn, plex, FakeTmdb(series=_three_seasons()), now=NOW)

    assert _shows(conn) == [] and len(summary.skipped) == 2


# --- episodes TMDB does not list, and specials ---


def _daily(*numbers):
    return SeriesInfo(
        tmdb_id=7, title="Example Show", tvdb_id=70, year=2019,
        seasons=(SeasonInfo(1, tuple(
            EpisodeInfo(1, n, title=f"E{n}", air_date_utc=f"2020-01-{n:02d}", tmdb_episode_id=n)
            for n in numbers
        )),),
    )  # fmt: skip


def test_an_episode_newer_than_tmdbs_list_is_not_recorded_as_the_one_before_it(conn, libs):
    libs(kind="tv", root="/media/tv", monitor_new="future")
    files = [(n, f"/media/tv/Example Show/Season 01/S01E{n:02d}.mkv") for n in (8, 9, 11)]
    season = _season(1, files, aired={n: datetime(2020, 1, n) for n in (8, 9, 11)})

    adopt_from_plex(
        conn, FakePlex(seasons=[season]), FakeTmdb(series=_daily(*range(1, 11))), now=NOW
    )

    held = conn.execute(
        "SELECT episode_number FROM engine_episodes WHERE file_id IS NOT NULL ORDER BY 1"
    ).fetchall()
    assert [n for (n,) in held] == [8, 9]


def test_a_special_is_read_only_where_its_number_and_date_are_tmdbs(conn, libs):
    libs(kind="tv", root="/media/tv", monitor_new="future")
    info = replace(
        _info(),
        seasons=(
            SeasonInfo(0, tuple(
                EpisodeInfo(0, n, title=f"S{n}", air_date_utc=f"2019-0{n}-01", tmdb_episode_id=n)
                for n in (1, 2)
            )),
            *_info().seasons,
        ),
    )  # fmt: skip
    folder = "/media/tv/Example Show/Specials"
    specials = _season(
        0, [(1, f"{folder}/S00E01.mkv"), (2, f"{folder}/S00E02.mkv")],
        aired={1: datetime(2019, 1, 1), 2: datetime(2018, 6, 1)},
    )  # fmt: skip

    adopt_from_plex(
        conn, FakePlex(seasons=[specials, _season(1, [(1, EP1)])]), FakeTmdb(series=info), now=NOW
    )

    assert _held(conn)[:2] == [(0, 1, True, 0), (0, 2, False, 0)]


# --- a second copy, and what a person asked for ---


def test_a_film_a_person_asks_for_while_tmdb_is_read_takes_the_file(conn, libs):
    libs(monitor_new="none")

    class Slow(FakeTmdb):
        def movie(self, tmdb_id):
            if tmdb_id == 50:
                store.add_movie(conn, tmdb_id=50, title="Example Film", now=NOW)
                conn.commit()
            return MovieInfo(tmdb_id=tmdb_id, title="x")

    films = [_movie(), _movie("Other Film", 51, "/media/movies/Other Film (2021)/o.mkv")]
    adopt_from_plex(conn, FakePlex(movies=films), Slow(), now=NOW)

    assert len(_films(conn)) == 2
    assert (
        conn.execute("SELECT COUNT(*) FROM engine_movies WHERE file_id IS NULL").fetchone()[0] == 0
    )


@pytest.mark.parametrize("follows", ["none", "all"])
def test_a_film_asked_for_that_turns_out_to_be_there_is_improved_only_where_all_are(
    conn, libs, follows
):
    root = libs(monitor_new=follows, profile=_profile(conn, "movie", "Bluray-2160p"))
    _asked_movie(conn, root)

    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)

    assert len(wanted.wanted_movies(conn, below_cutoff)) == (1 if follows == "all" else 0)


def test_of_a_season_asked_for_only_what_is_missing_is_still_wanted(conn, libs):
    profile = _profile(conn, "tv", "Bluray-2160p")
    _asked_show(conn, libs("future", kind="tv", root="/media/tv", profile=profile))

    adopt_from_plex(conn, _plex_show(1, episodes=(1,)), None, now=NOW)

    assert [e["episode_number"] for e in wanted.wanted_episodes(conn, below_cutoff)] == [2]


def test_a_film_in_two_libraries_keeps_the_first_copy(conn, two_libraries):
    class Both(FakePlex):
        def get_movie_items(self, library_id):
            root = "movies" if library_id == "1" else "more"
            return [_movie(path=f"/media/{root}/Example Film (2020)/f.mkv")]

    adopt_from_plex(conn, Both(), None, now=NOW)

    film = conn.execute("SELECT id FROM engine_movies").fetchone()[0]
    assert store.get_title_path(conn, "movie", film) == "/media/movies/Example Film (2020)"
    assert conn.execute("SELECT COUNT(*) FROM engine_movie_files").fetchone()[0] == 1


def test_episodes_plex_has_in_another_folder_are_not_fetched(conn, libs):
    root = libs("future", kind="tv", root="/media/tv")
    libs("future", kind="tv", root="/media/old", library="2")
    show = _asked_show(conn, root, seasons=1)
    mine = store.add_episode(conn, show, 1, 3, monitored=1, air_date_utc=GONE)
    store.add_episode_file(conn, mine, "Season 01/new.mkv", NOW, size_bytes=1)
    conn.commit()
    grab = _grab(conn, episode_ids=[e["id"] for e in store.list_episodes(conn, show)][:1])

    class Elsewhere(FakePlex):
        def get_show_seasons(self, library_id, *, specials=False):
            path = {"1": EP1.replace("Example Show/", "Example Show (2019)/"), "2": EP2}[library_id]
            path = path.replace("/media/tv", "/media/old") if library_id == "2" else path
            return [_season(1, [(int(library_id), path)])]

    adopt_from_plex(conn, Elsewhere(), None, now=NOW)

    assert wanted.wanted_episodes(conn, lambda *_: False) == []
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 1
    assert state.get_grab(conn, grab)["state"] == "cancelled"


def test_a_file_of_two_episodes_is_one_file_also_when_the_second_is_listed_later(conn, libs):
    libs("future", kind="tv", root="/media/tv")
    both = "/media/tv/Example Show/Season 01/Example.Show.S01E01E02.mkv"
    plex = FakePlex(seasons=[_season(1, [(1, both), (2, both)])])
    adopt_from_plex(conn, plex, FakeTmdb(series=_daily(1)), now=NOW)
    show = conn.execute("SELECT id FROM engine_series").fetchone()[0]
    store.add_episode(conn, show, 1, 2)
    conn.commit()

    adopt_from_plex(conn, plex, FakeTmdb(series=_daily(1)), now=NOW)

    assert [held for _, _, held, _ in _held(conn)] == [True, True]
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 1


# --- only what is seen on a disk counts ---


def test_a_copy_plex_only_remembers_changes_nothing_that_was_asked_for(
    conn, libs, files_on_disk, tmp_path
):
    show = _asked_show(conn, libs("future", kind="tv", root="/media/tv"), seasons=1)
    grab = _grab(conn, episode_ids=[e["id"] for e in store.list_episodes(conn, show)])
    files_on_disk()
    there = tmp_path / "Example Show" / "S01E02.mkv"

    def reading():
        gone = f"{tmp_path}/died/Example Show/S01E01.mkv"
        plex = FakePlex(seasons=[_season(1, [(1, gone), (2, str(there))])])
        adopt_from_plex(conn, plex, None, now=NOW)

    reading()
    after = _held(conn), state.get_grab(conn, grab)["state"]
    there.parent.mkdir()
    there.write_bytes(b"x" * 500)
    reading()

    assert after == ([(1, 1, False, 1), (1, 2, False, 1)], "downloading")
    # The one that is there is wanted no more.
    assert _held(conn) == [(1, 1, False, 1), (1, 2, False, 0)]
    assert state.get_grab(conn, grab)["state"] == "cancelled"


def test_a_silent_disk_outside_the_folder_is_looked_at_once_and_changes_nothing(
    conn, libs, monkeypatch
):
    show = _asked_show(conn, libs("future", kind="tv", root="/media/tv"), seasons=1)
    other = store.add_series(conn, tmdb_id=8, title="Other Show", now=NOW, monitor_new="none")
    store.add_season(conn, other, 1, True)
    store.add_episode(conn, other, 1, 1, monitored=1, air_date_utc=GONE)
    conn.commit()
    looked = []

    def unusable(root, sizes):
        if sizes:
            looked.append(root)
            raise on_disk.DiskSilent(root)
        return {}

    monkeypatch.setattr(adopt_plex, "_unusable", unusable)
    plex = FakePlex(
        seasons=[
            _season(1, [(1, "/mnt/attic/tv/Example Show/S01E01.mkv")]),
            _season(1, [(1, "/mnt/attic/tv/Other Show/S01E01.mkv")], show="Other Show", key="s2",
                    tmdb=8, tvdb=80),
        ]
    )  # fmt: skip

    adopt_from_plex(conn, plex, None, now=NOW)

    assert looked == ["/mnt/attic"]
    assert [e["monitored"] for e in store.list_episodes(conn, show)] == [1, 1]
    assert [e["monitored"] for e in store.list_episodes(conn, other)] == [1]


def test_a_name_that_cannot_be_kept_stops_no_download_and_keeps_no_show_out(conn, libs):
    film = _asked_movie(conn, libs())
    grab = _grab(conn, movie_id=film)
    libs(kind="tv", root="/media/tv", library="2")
    odd = EP2.replace("Example.Show", "Example\\Show")
    plex = FakePlex(
        movies=[_movie(path="/media/movies/Example Film (2020)/a\\b.mkv")],
        seasons=[_season(1, [(1, EP1), (2, odd)])],
    )

    summary = adopt_from_plex(conn, plex, FakeTmdb(series=_info()), now=NOW)

    assert state.get_grab(conn, grab)["state"] == "downloading"
    assert [(s.title, "backslash" in s.reason) for s in summary.skipped] == [("Example Film", True)]
    assert _shows(conn) == [("Example Show", 1)]


@pytest.mark.parametrize(("quality", "told"), [("Bluray-1080p", True), ("SDTV", False)])
def test_a_download_stopped_for_a_much_worse_copy_is_worth_telling(conn, libs, quality, told):
    film = _asked_movie(conn, libs())
    store.add_movie_file(
        conn, film, "mine.mkv", NOW, size_bytes=1, quality_name="HDTV-480p",
        quality_resolution=480, quality_known=1,
    )  # fmt: skip
    conn.commit()
    resolution = {"Bluray-1080p": 1080, "SDTV": 480}[quality]

    said = adopt_plex.worse_than_stopped(conn, {("movie_id", film): (quality, resolution)})

    assert (said is not None and quality in said) is told


# --- the odd files of a show ---


def _seasons_at(where):
    """Three seasons of two episodes, each in its season's folder but for those *where* names."""
    return [
        _season(s, [
            (n, where.get((s, n), f"/media/tv/Example Show/Season 0{s}") + f"/S0{s}E0{n}.mkv")
            for n in (1, 2)
        ])
        for s in (1, 2, 3)
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("where", "strays", "came"),
    [
        # In the folder of another season of the show.
        ({(2, 1): "/media/tv/Example Show/Season 01"}, [], 6),
        # Two seasons in one folder of the show's.
        ({(s, n): "/media/tv/Example Show/Discs" for s in (1, 2) for n in (1, 2)}, [], 6),
        # Somewhere else altogether.
        ({(2, 1): "/media/tv/Incoming"}, [], 5),
        # What Plex takes for another show, with an id and without.
        ({}, [(None, None)], 6),
        ({}, [(9, 90)], 6),
    ],
    ids=[
        "another season's folder",
        "seasons mixed",
        "elsewhere",
        "an unknown show's",
        "another show's",
    ],
)
def test_one_odd_file_does_not_keep_a_show_out(conn, libs, where, strays, came):
    libs(kind="tv", root="/media/tv", monitor_new="future")
    odd = [
        _season(1, [(1, "/media/tv/Example Show/Season 01/extra.mkv")], show="Stray", key="s9",
                tmdb=tmdb, tvdb=tvdb)
        for tmdb, tvdb in strays
    ]  # fmt: skip

    adopt_from_plex(
        conn, FakePlex(seasons=_seasons_at(where) + odd), FakeTmdb(_three_seasons()), now=NOW
    )

    assert _shows(conn) == [("Example Show", came)]
    assert conn.execute("SELECT path FROM engine_series").fetchone()[0] == "Example Show"
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == came


def test_a_season_wrongly_filed_in_a_folder_named_otherwise_still_comes(conn, libs):
    libs(kind="tv", root="/media/tv", monitor_new="future")
    plex = FakePlex(
        seasons=[
            _season(s, [(1, f"/media/tv/exsh/Season 0{at}/S0{s}E01.mkv")])
            for s, at in ((1, 1), (2, 1), (3, 3))
        ]
    )

    adopt_from_plex(conn, plex, FakeTmdb(_three_seasons()), now=NOW)

    assert [files for _, files in _shows(conn)] == [3]
    assert conn.execute("SELECT path FROM engine_series").fetchone()[0] == "exsh"


# --- owed, and for how long ---


def _missing(monkeypatch, *names):
    monkeypatch.setattr(
        adopt_plex,
        "_unusable",
        lambda root, sizes: {
            p: f"is not on disk at {p}" for p in sizes if any(name in p for name in names)
        },
    )


def _later(days):
    return (datetime.fromisoformat(NOW) + timedelta(days=days)).isoformat()


def test_a_library_many_of_whose_files_are_missing_is_owed_for_a_week_and_then_done_without(
    conn, two_libraries, monkeypatch
):
    _missing(monkeypatch, "Film 201", "Film 202")

    def reading(days):
        return adopt_from_plex(conn, _Libraries(), FakeTmdb(), now=_later(days))

    first = reading(0)
    assert len(_films(conn)) == 4
    sooner, late = reading(6), reading(8)

    assert first.skipped == []
    assert [o.title for o in first.owed] == [o.title for o in sooner.owed] == ["library 2"]
    assert "2 of its 3 files are not in /media/more" in first.owed[0].reason
    assert late.owed == []
    left = [s.title for s in late.skipped if s.reason != adopt_plex.ALREADY]
    assert left == ["library 2", "Film 201", "Film 202"]


def test_a_library_whose_files_came_back_is_waited_for_afresh_the_next_time(
    conn, two_libraries, monkeypatch
):
    everything = _Libraries().get_movie_items("2")

    def reading(days, *missing):
        _missing(monkeypatch, *missing)
        conn.execute("DELETE FROM engine_movies")
        return adopt_from_plex(conn, _Libraries(), FakeTmdb(), now=_later(days))

    reading(0, *(m["title"] for m in everything))
    reading(1)

    assert len(reading(9, "Film 201", "Film 202").owed) == 1


def test_a_library_plex_no_longer_has_is_not_owed_but_one_it_cannot_say_of_is(conn, two_libraries):
    def reading(names):
        return adopt_from_plex(conn, _Libraries(broken=["2"]), FakeTmdb(), now=NOW, names=names)

    gone, silent = reading({"1": "Films"}), reading({})

    assert gone.owed == [] and gone.skipped[-1].title == "library 2"
    assert [o.title for o in silent.owed] == ["library 2"]


def test_a_show_tmdb_has_no_longer_is_left_out_and_one_it_answers_wrongly_for_a_week(conn, libs):
    libs(kind="tv", root="/media/tv")

    def reading(error, days=0):
        tmdb = FakeTmdb(fail=True, error=error)
        return adopt_from_plex(conn, _show_plex(), tmdb, now=_later(days))

    gone = reading(TmdbNotFoundError("404"))
    wrong, still = (reading(TmdbResponseError("no name"), days) for days in (0, 8))
    away = reading(TmdbRateLimitedError("slow down"), 30)

    assert [len(r.owed) for r in (gone, wrong, still, away)] == [0, 1, 0, 1]
    assert len(gone.skipped) == len(still.skipped) == 1


def test_what_went_wrong_is_said_without_the_error_itself(conn, two_libraries, monkeypatch, caplog):
    def fails(*args, **kwargs):
        raise sqlite3.IntegrityError("UNIQUE constraint failed: engine_movies.tmdb_id")

    monkeypatch.setattr(store, "add_movie", fails)

    summary = adopt_from_plex(conn, _Libraries(broken=["2"]), FakeTmdb(), now=NOW)

    reasons = [s.reason for s in summary.skipped + summary.owed]
    assert len(reasons) == 4
    assert not any("constraint" in r or "ConnectionError" in r for r in reasons)
    assert "constraint" in caplog.text and "ConnectionError" in caplog.text


@pytest.mark.parametrize("some_there", [False, True])
def test_a_library_none_of_whose_files_could_be_looked_for_is_owed(conn, libs, some_there):
    libs(monitor_new="none")
    films = [
        _movie(f"Film {n}", n, f"/media/elsewhere/Film {n} (2020)/Film.{n}.mkv") for n in (1, 2, 3)
    ]
    if some_there:
        films.append(_movie())

    summary = adopt_from_plex(conn, FakePlex(movies=films), None, now=NOW)

    assert len(summary.skipped) == 3
    assert [o.title for o in summary.owed] == ([] if some_there else ["library 1"])


# --- a file nobody knows the size of ---


@pytest.mark.parametrize("size", [0, 4_000])
def test_a_file_plex_gives_no_size_of_waits_for_the_download_under_way(conn, libs, size):
    film = _asked_movie(conn, libs(monitor_new="none"))
    show = _asked_show(conn, libs("none", kind="tv", root="/media/tv", library="2"), seasons=1)
    episodes = [e["id"] for e in store.list_episodes(conn, show)]
    grabs = [_grab(conn, movie_id=film), _grab(conn, "t2", episode_ids=episodes)]
    season = _season(1, [(1, EP1), (2, EP2.replace("Example Show/", "Second/"))])
    season["tracked_files"] = [{**f, "size": size} for f in season["tracked_files"]]
    plex = FakePlex(movies=[_movie(size=size)], seasons=[season])

    def reading():
        return adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

    reading()
    unsure = size == 0
    had = store.get_movie(conn, film)["file_id"] is not None, _held(conn)[0][2]
    states = {state.get_grab(conn, grab)["state"] for grab in grabs}
    left = adopt_plex.files_not_found(conn)
    for grab in grabs if unsure else ():
        state.set_grab_state(conn, grab, "failed", NOW)
    reading()

    assert had == (not unsure, not unsure)
    assert states == {"downloading" if unsure else "cancelled"}
    assert left == (3 if unsure else 0)
    # With the download over, the next reading takes them.
    assert store.get_movie(conn, film)["file_id"] is not None and _held(conn)[0][2]
    assert adopt_plex.files_not_found(conn) == 0


# --- another reading may bring the rest ---


def test_files_a_reading_did_not_find_are_known_until_one_does(conn, two_libraries, monkeypatch):
    counts = []

    def reading(days, *missing):
        _missing(monkeypatch, *missing)
        adopt_from_plex(conn, _Libraries(), FakeTmdb(), now=_later(days))
        counts.append(adopt_plex.files_not_found(conn))

    reading(0, "Film 201", "Film 202")
    reading(9, "Film 201", "Film 202")  # owed no longer
    reading(10, "Film 201")  # too few to be owed
    reading(11)

    assert counts == [2, 2, 1, 0]


@pytest.mark.parametrize("first", ["1970-01-01T00:00:10+00:00", "2030-01-01T00:00:00+00:00"])
def test_a_first_reading_at_a_wrong_clock_does_not_use_up_the_week(
    conn, two_libraries, monkeypatch, first
):
    _missing(monkeypatch, "Film 20")
    owed = [
        len(adopt_from_plex(conn, _Libraries(), FakeTmdb(), now=now).owed)
        for now in (first, _later(1), _later(5), _later(9))
    ]

    assert owed == [1, 1, 1, 0]


def test_films_loose_in_the_folder_are_said_to_be_so_and_not_owed(conn, libs):
    libs(monitor_new="none")
    films = [_movie(f"Film {n}", n, f"/media/movies/Film {n}.mkv") for n in (1, 2, 3)]

    summary = adopt_from_plex(conn, FakePlex(movies=films), None, now=NOW)

    assert summary.owed == []
    assert "folder of its own" in summary.skipped[-1].reason
    assert adopt_plex.files_not_found(conn) == 3


# --- whose folder it is ---


def _files(season, folder, *numbers, **show):
    files = [(n, f"/media/tv/{folder}/S0{season}E0{n}.mkv") for n in numbers]
    return _season(season, files, **show)


def test_the_deepest_folder_named_after_the_show_is_its_own_and_not_one_round_another_shows(
    conn, libs
):
    libs(kind="tv", root="/media/tv", monitor_new="future")
    outer, own = "Example Show", "Example Show/Example Show (2019)"
    nights = {"show": "Example Show Nights", "key": "n", "tmdb": 8, "tvdb": 80}

    class Both(FakeTmdb):
        def series(self, tmdb_id):
            if tmdb_id == 7:
                return _three_seasons()
            return replace(_info(), tmdb_id=8, tvdb_id=80, title="Example Show Nights")

    plex = FakePlex(
        seasons=[
            _files(1, f"{own}/Season 01", 1, 2),
            _files(2, f"{own}/Season 02", 1),
            _files(3, outer, 1),
            _files(1, f"{outer}/Example Show Nights/Season 01", 1, **nights),
        ]
    )

    adopt_from_plex(conn, plex, Both(), now=NOW)

    paths = conn.execute("SELECT path FROM engine_series ORDER BY tmdb_id").fetchall()
    assert [p[0] for p in paths] == [own, f"{outer}/Example Show Nights"]


@pytest.mark.parametrize(
    ("folder", "came"),
    [("Example Show", True), ("Example Show/Season 01", True), ("Example Show/Box", False)],
)
def test_a_show_keeps_its_folder_round_a_spin_off_s_only_with_its_files_straight_in_it(
    conn, libs, folder, came
):
    libs(kind="tv", root="/media/tv", monitor_new="future")
    nights = {"show": "Example Show Nights", "key": "n", "tmdb": None, "tvdb": 80}
    plex = FakePlex(
        seasons=[
            _files(1, folder, 1, 2),
            _files(1, "Example Show/Example Show Nights", 1, 2, 3, **nights),
        ]
    )

    summary = adopt_from_plex(conn, plex, FakeTmdb(_info()), now=NOW)

    assert [show for show in _shows(conn) if show[1]] == ([("Example Show", 2)] if came else [])
    assert ("Example Show" in [x.title for x in summary.skipped]) is not came
    assert [row[0] for row in conn.execute("SELECT path FROM engine_series")] == (
        ["Example Show"] if came else []
    )


@pytest.mark.parametrize(
    ("folders", "own"),
    [
        # Half of the files, but one episode's: the name says so, or only its files do.
        (("Example Show/Example.Show.S01E01.1080p-GRP", "Example Show/Season 01"), "Example Show"),
        (("Example Show/Example.Show.Pilot-GRP", "Example Show/Season 01"), "Example Show"),
        # The only episode there is.
        (("Example Show/Example.Show.S01E01.1080p-GRP",), "Example Show"),
        (("Example Show/Example.Show.Pilot-GRP",), "Example Show"),
        (("Example.Show.S01E01.1080p-GRP",), None),
    ],
)
def test_the_folder_of_one_episode_s_download_is_not_the_shows(conn, libs, folders, own):
    libs(kind="tv", root="/media/tv", monitor_new="future")
    files = [(n, f"/media/tv/{folder}/e{n}.mkv") for n, folder in enumerate(folders, 1)]

    adopt_from_plex(conn, FakePlex(seasons=[_season(1, files)]), FakeTmdb(_info()), now=NOW)

    paths = [row[0] for row in conn.execute("SELECT path FROM engine_series")]
    assert paths == ([own] if own else [])


def test_of_two_folders_named_after_the_show_the_one_with_most_files_is_its_own(conn, libs):
    libs(kind="tv", root="/media/tv", monitor_new="future")
    plex = FakePlex(
        seasons=[
            _files(1, "Example Show/Example Show Complete", 1, 2),
            _files(2, "Example Show/Season 02", 1, 2),
        ]
    )

    adopt_from_plex(conn, plex, FakeTmdb(_three_seasons()), now=NOW)

    assert [files for _, files in _shows(conn)] == [4]


@pytest.mark.parametrize(
    ("folder", "own"),
    [("Box/Example.Show.S01.1080p-GRP", "Box"), ("Example.Show.S01.1080p-GRP", None)],
)
def test_the_folder_of_one_season_s_release_is_not_the_shows(conn, libs, folder, own):
    libs(kind="tv", root="/media/tv", monitor_new="future")

    adopt_from_plex(conn, FakePlex(seasons=[_files(1, folder, 1, 2)]), FakeTmdb(_info()), now=NOW)

    paths = [row[0] for row in conn.execute("SELECT path FROM engine_series")]
    assert paths == ([own] if own else [])


# --- A library on several disks -------------------------------------------


@pytest.fixture
def two_disks(conn, libs):
    """Make library "1" of *kind*, its own root folder under /media and another under /flash."""

    def make(kind="movie"):
        sub = "movies" if kind == "movie" else "tv"
        home = libs(kind=kind, root=f"/media/{sub}")
        other = store.add_root_folder(conn, kind, f"/flash/{sub}", NOW)
        conn.execute(
            "INSERT INTO engine_disks (id, name, path, shared, added_at)"
            " VALUES (2, 'Flash', '/flash', 1, ?)",
            (NOW,),
        )
        conn.execute(
            "UPDATE engine_root_folders SET disk_id = 2, plex_library_id = '1' WHERE id = ?",
            (other,),
        )
        return home, other

    return make


def _places(conn, kind="episode"):
    rows = conn.execute(
        "SELECT root_folder_id, path FROM engine_file_places WHERE kind = ? ORDER BY path", (kind,)
    )
    return [tuple(row) for row in rows]


def _move(conn, state, source, target, *, made=True):
    files = [{"file_id": 1, "from": source, "to": target, "size": 1, "made": made}]
    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, files, asked_at)"
        " VALUES ('movie', 1, 1, 2, 'asked', ?, ?, ?)",
        (state, json.dumps(files), NOW),
    )


FLASH_FILM = "/flash/movies/Example Film (2020)/Example.Film.2020.mkv"


def test_a_film_on_another_disk_is_adopted_there(conn, two_disks):
    _, other = two_disks()

    summary = adopt_from_plex(conn, FakePlex(movies=[_movie(path=FLASH_FILM)]), None, now=NOW)

    assert summary.skipped == []
    assert _places(conn, "movie") == [(other, FLASH_FILM)]


def test_of_two_copies_of_a_film_the_one_on_the_librarys_own_disk_is_taken(conn, two_disks):
    home, _ = two_disks()
    here = "/media/movies/Example Film (2020)/Example.Film.2020.mkv"
    item = _movie(path=here)
    item["tracked_files"].insert(0, {"path": FLASH_FILM, "size": 4_000_000_000})

    adopt_from_plex(conn, FakePlex(movies=[item]), None, now=NOW)

    assert _places(conn, "movie") == [(home, here)]


@pytest.mark.parametrize(
    ("state", "made", "taken"),
    [("copying", False, 0), ("failed", True, 0), ("failed", False, 1), ("done", False, 1)],
)
def test_the_files_of_a_move_are_not_taken(conn, two_disks, state, made, taken):
    two_disks()
    _move(conn, state, "/media/movies/Example Film (2020)/Example.Film.2020.mkv", FLASH_FILM,
          made=made)  # fmt: skip

    adopt_from_plex(conn, FakePlex(movies=[_movie(path=FLASH_FILM)]), None, now=NOW)

    assert len(_places(conn, "movie")) == taken


@pytest.mark.parametrize("folder", ["Example Show", "Example Show (2019)"])
def test_a_show_on_two_disks_is_one_show(conn, two_disks, folder):
    home, other = two_disks("tv")
    ones = [(1, "/media/tv/Example Show/Season 01/S01E01.mkv")]
    ones.append((2, "/media/tv/Example Show/Season 01/S01E02.mkv"))
    third = f"/flash/tv/{folder}/Season 01/S01E03.mkv"
    plex = FakePlex(seasons=[_season(1, [*ones, (3, third)])])

    adopt_from_plex(conn, plex, FakeTmdb(series=_info()), now=NOW)

    assert _shows(conn) == [("Example Show", 3)]
    series = conn.execute("SELECT * FROM engine_series").fetchone()
    assert (series["root_folder_id"], series["path"]) == (home, "Example Show")
    assert _places(conn) == [(other, third), (home, ones[0][1]), (home, ones[1][1])]


def test_an_episode_found_on_another_disk_is_filed_there_for_a_tracked_show(conn, two_disks):
    home, other = two_disks("tv")
    first = "/media/tv/Example Show/Season 01/S01E01.mkv"
    second = "/flash/tv/Example Show/Season 01/S01E02.mkv"
    tmdb = FakeTmdb(series=_info())
    adopt_from_plex(conn, FakePlex(seasons=[_season(1, [(1, first)])]), tmdb, now=NOW)
    conn.execute("UPDATE engine_episodes SET monitored = 1")

    plex = FakePlex(seasons=[_season(1, [(1, first), (2, second)])])
    adopt_from_plex(conn, plex, tmdb, now=NOW)

    assert _places(conn) == [(other, second), (home, first)]
    series = conn.execute("SELECT root_folder_id FROM engine_series").fetchone()
    assert series["root_folder_id"] == home


def _on_record(conn):
    """The title each file is on record for, as (kind, title id, path), sorted."""
    rows = conn.execute("SELECT kind, title_id, path FROM engine_file_places")
    return sorted(tuple(row) for row in rows)


def _reason(summary):
    return [(s.title, s.reason) for s in summary.skipped if s.reason != adopt_plex.ALREADY]


UNDER_ANOTHER = "mediaman has its files under another title"


def test_a_tracked_show_is_known_by_the_name_tmdb_has_for_the_id_plex_gives(conn, libs):
    _tv(conn, libs)
    tmdb = FakeTmdb(series=_info())
    adopt_from_plex(conn, FakePlex(seasons=[_season(1, [(1, EP1)])]), tmdb, now=NOW)
    renamed = FakePlex(seasons=[_season(1, [(1, EP1), (2, EP2)], tmdb=8, show="Other Name")])

    adopt_from_plex(conn, renamed, tmdb, now=NOW)

    assert _shows(conn) == [("Example Show", 2)]


def test_a_film_plex_lists_twice_under_two_ids_is_recorded_once(conn, libs):
    libs()
    twice = _movie(title="Other Name", tmdb=51)

    summary = adopt_from_plex(conn, FakePlex(movies=[_movie(), twice]), None, now=NOW)

    assert _films(conn) == ["Example Film"]
    assert _reason(summary) == [("Other Name", UNDER_ANOTHER)]


def test_a_new_show_in_a_tracked_shows_folder_is_left_out(conn, libs):
    libs(library="2", kind="tv", root="/media/tv")
    root = conn.execute("SELECT id FROM engine_root_folders").fetchone()[0]
    store.add_series(
        conn, tmdb_id=5, title="Example Show", now=NOW, root_folder_id=root, path="Example Show"
    )

    summary = adopt_from_plex(conn, _show_plex(), FakeTmdb(series=_info()), now=NOW)

    assert _shows(conn) == [("Example Show", 0)]
    assert _reason(summary) == [("Example Show", UNDER_ANOTHER)]


def test_a_tracked_show_takes_no_file_on_record_for_another_and_wants_what_it_did(conn, libs):
    _tv(conn, libs)
    adopt_from_plex(conn, _show_plex(), FakeTmdb(series=_info()), now=NOW)
    held = _on_record(conn)
    root = conn.execute("SELECT id FROM engine_root_folders").fetchone()[0]
    other = store.add_series(
        conn, tmdb_id=8, title="Other Name", now=NOW, root_folder_id=root, path="Other Name"
    )
    for number in (1, 2):
        store.add_episode(conn, other, 1, number, air_date_utc=GONE)
    plex = FakePlex(seasons=[_season(1, [(1, EP1), (2, EP2)], tmdb=8, show="Other Name")])

    adopt_from_plex(conn, plex, FakeTmdb(series=_info()), now=NOW)

    assert _on_record(conn) == held
    assert [e["monitored"] for e in store.list_episodes(conn, other)] == [1, 1]


def test_a_film_asked_for_stays_so_when_plex_takes_a_namesakes_file_for_it(conn, libs):
    libs()
    adopt_from_plex(conn, FakePlex(movies=[_movie()]), None, now=NOW)
    held = _on_record(conn)
    root = conn.execute("SELECT id FROM engine_root_folders").fetchone()[0]
    store.add_movie(conn, tmdb_id=51, title="Example Film", now=NOW, root_folder_id=root)
    grab = _grab(conn, movie_id=2)

    adopt_from_plex(conn, FakePlex(movies=[_movie(tmdb=51)]), None, now=NOW)

    assert _on_record(conn) == held
    assert [m["tmdb_id"] for m in wanted.wanted_movies(conn, below_cutoff)] == [51]
    state_of = conn.execute("SELECT state FROM engine_grabs WHERE id = ?", (grab,)).fetchone()
    assert state_of[0] == "downloading"


def test_a_new_show_is_adopted_without_a_stray_file_on_record_for_another(conn, libs):
    _tv(conn, libs)
    root = conn.execute("SELECT id FROM engine_root_folders").fetchone()[0]
    other = store.add_series(
        conn, tmdb_id=5, title="Other Name", now=NOW, root_folder_id=root, path="Other Name"
    )
    slot = store.add_episode(conn, other, 1, 1, monitored=0)
    store.add_episode_file(conn, slot, "stray.S01E02.720p.mkv", NOW)
    conn.commit()
    plex = FakePlex(
        seasons=[_season(1, [(1, EP1), (2, "/media/tv/Other Name/stray.S01E02.720p.mkv")])]
    )

    adopt_from_plex(conn, plex, FakeTmdb(series=_info()), now=NOW)

    assert _shows(conn) == [("Other Name", 1), ("Example Show", 1)]
    assert [r["episode_number"] for r in wanted.wanted_episodes(conn, below_cutoff)] == [3]


def test_a_new_show_in_a_tracked_shows_folder_is_left_out_though_some_files_are_not_on_record(
    conn, libs
):
    _tv(conn, libs)
    adopt_from_plex(
        conn, FakePlex(seasons=[_season(1, [(1, EP1)])]), FakeTmdb(series=_info()), now=NOW
    )
    held = _on_record(conn)

    summary = adopt_from_plex(
        conn,
        FakePlex(seasons=[_season(1, [(1, EP1), (2, EP2)], tmdb=8, tvdb=80, show="Other Name")]),
        FakeTmdb(series=replace(_info(), title="Other Name", tvdb_id=80)),
        now=NOW,
    )

    assert _shows(conn) == [("Example Show", 1)]
    assert _on_record(conn) == held
    assert [title for title, _ in _reason(summary)] == ["Other Name"]


def test_a_film_recorded_for_another_while_tmdb_is_asked_is_not_recorded_again(conn, libs):
    root = libs()
    path = _movie()["file_path"]
    folder, name = path.removeprefix("/media/movies/").split("/")

    class Meanwhile(FakeTmdb):
        """Another title gets the file while TMDB answers."""

        def movie(self, tmdb_id):
            movie = store.add_movie(
                conn, tmdb_id=5, title="Other Name", now=NOW, root_folder_id=root, path=folder
            )
            store.add_movie_file(conn, movie, name, NOW)
            conn.commit()

    adopt_from_plex(conn, FakePlex(movies=[_movie()]), Meanwhile(), now=NOW)

    assert [p for _, _, p in _on_record(conn)] == [path]


@pytest.mark.parametrize("order", [1, -1], ids=["listed-first", "listed-second"])
def test_of_two_new_shows_plex_lists_with_the_very_same_files_one_is_taken(conn, libs, order):
    _tv(conn, libs)
    once = _season(1, [(1, EP1), (2, EP2)])
    twice = _season(1, [(1, EP1), (2, EP2)], tmdb=8, tvdb=80, show="Other Name", key="s2")

    summary = adopt_from_plex(
        conn, FakePlex(seasons=[once, twice][::order]), FakeTmdb(series=_info()), now=NOW
    )

    assert conn.execute("SELECT tmdb_id FROM engine_series").fetchall()[0][0] == 7
    assert _shows(conn) == [("Example Show", 2)]
    assert _reason(summary) == [("Other Name", UNDER_ANOTHER)]
