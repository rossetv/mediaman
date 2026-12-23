"""Adopting Sonarr's series and Radarr's movies into the engine library, from invented arr JSON."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import pytest

import mediaman.domain.engine.migrate.adopt_titles as moves
from mediaman.domain.engine import state
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.metadata.tmdb import FindResult, TmdbError, TmdbRateLimitedError
from mediaman.domain.engine.migrate import id_map
from mediaman.domain.engine.migrate.adopt_titles import (
    FilesOnDisk,
    adopt_titles,
    find_tmdb_ids,
    missing_root_folders,
)
from mediaman.domain.engine.migrate.arr_read import slim_file, slim_movie, slim_series

NOW = "2026-03-01T12:00:00+00:00"


class FakeReport:
    def __init__(self) -> None:
        self.counts: dict[tuple[str, str], int] = {}
        self.lines: list[str] = []
        self.left_out: list[str] = []

    def adopted(self, kind: str, count: int = 1) -> None:
        self.counts[kind, "adopted"] = self.counts.get((kind, "adopted"), 0) + count

    def skipped(self, kind: str, count: int = 1) -> None:
        self.counts[kind, "skipped"] = self.counts.get((kind, "skipped"), 0) + count

    def unresolved(self, kind: str, line: str, *, left_out: bool = False) -> None:
        self.lines.append(f"{kind}: {line}")
        if left_out:
            self.left_out.append(f"{kind}: {line}")


class FakeTmdb:
    def __init__(self, found: int | None = None, fail: Exception | None = None) -> None:
        self.found, self.fail = found, fail
        self.asked: list[int] = []

    def find_by_tvdb(self, tvdb_id: int) -> FindResult:
        self.asked.append(tvdb_id)
        if self.fail is not None:
            raise self.fail
        return FindResult(series_tmdb_id=self.found)


def _series(**over):
    return {
        "id": 11,
        "title": "Harbour Lights",
        "year": 2019,
        "tvdbId": 70001,
        "tmdbId": 80001,
        "imdbId": "tt0000001",
        "seriesType": "anime",
        "status": "continuing",
        "monitored": True,
        "path": "/media/anime/Harbour Lights (2019)",
        "rootFolderPath": "/media/anime/",
        "seasons": [
            {"seasonNumber": 0, "monitored": False},
            {"seasonNumber": 1, "monitored": True},
        ],
        "alternateTitles": [{"title": "Minato no Akari", "sceneSeasonNumber": -1}],
        "added": "2020-01-02T03:04:05Z",
        **over,
    }


def _episodes():
    return [
        {
            "id": 101, "seasonNumber": 1, "episodeNumber": 1, "absoluteEpisodeNumber": 1,
            "sceneSeasonNumber": 2, "sceneEpisodeNumber": 5, "sceneAbsoluteEpisodeNumber": 14,
            "tvdbId": 90001, "title": "Arrival", "airDateUtc": "2019-04-06T15:30:00Z",
            "airDate": "2019-04-07",
            "monitored": True, "episodeFileId": 501,
        },
        {
            "id": 102, "seasonNumber": 1, "episodeNumber": 2, "absoluteEpisodeNumber": 2,
            "tvdbId": 90002, "title": "Departure", "airDateUtc": "2019-04-13T15:30:00Z",
            "monitored": True, "episodeFileId": 501,
        },
        {
            "id": 103, "seasonNumber": 0, "episodeNumber": 1, "tvdbId": 90003,
            "title": "Recap", "monitored": False, "episodeFileId": 0,
        },
    ]  # fmt: skip


def _episode_file(**over):
    return {
        "id": 501,
        "relativePath": "Season 01/Harbour Lights - S01E01-E02.mkv",
        "size": 2_000_000_000,
        "dateAdded": "2021-05-06T07:08:09Z",
        "sceneName": None,
        "releaseGroup": "GRP",
        "languages": [{"id": 8, "name": "Japanese"}, {"id": 1, "name": "English"}],
        "quality": {
            "quality": {"id": 7, "name": "Bluray-1080p Remux"},
            "revision": {"version": 2, "real": 1, "isRepack": True},
        },
        "mediaInfo": {"videoDynamicRangeType": "DV HDR10"},
        **over,
    }


def _movie(**over):
    return {
        "id": 21,
        "title": "Quiet Orchard",
        "year": 2018,
        "tmdbId": 60001,
        "monitored": True,
        "path": "/media/movies/Quiet Orchard (2018)",
        "alternateTitles": [{"title": "Le Verger Calme"}],
        **over,
    }


def _movie_file(**over):
    return {
        "id": 601,
        "movieId": 21,
        "relativePath": "Quiet Orchard (2018).mkv",
        "size": 8_000_000_000,
        "dateAdded": "2022-02-03T04:05:06Z",
        "language": {"id": 2, "name": "French"},
        "quality": {"quality": {"name": "Remux-2160p"}, "revision": {"version": 1, "real": 0}},
        **over,
    }


def _data(series=None, episodes=None, files=None, movies=(), movie_files=()):
    series = [_series()] if series is None else series
    return {
        "sonarr_series": series,
        "sonarr_episodes": {11: _episodes() if episodes is None else episodes},
        "sonarr_episodefiles": {11: [_episode_file()] if files is None else files},
        "radarr_movies": list(movies),
        "radarr_moviefiles": list(movie_files),
    }


@pytest.fixture
def roots(conn):
    store.add_root_folder(conn, "anime", "/media/anime", NOW)
    store.add_root_folder(conn, "movie", "/media/movies", NOW)
    _quality_profile(conn, "Example Default")
    conn.commit()


def _adopt(conn, data, report, now, **kwargs):
    """adopt_titles with each title's arr profile, by default none, mapped to a real one."""
    if "profiles" not in kwargs:
        default = conn.execute(
            "SELECT id FROM engine_quality_profiles WHERE name = 'Example Default'"
        ).fetchone()[0]
        kwargs["profiles"] = {"sonarr": {None: default}, "radarr": {None: default}}
    adopt_titles(conn, data, report, now, **kwargs)


def _besides_profiles(report):
    """The report's lines but those for titles given no profile (these tests pass no map)."""
    return [line for line in report.lines if not line.startswith("quality profiles:")]


def _only_series(conn):
    rows = conn.execute("SELECT * FROM engine_series").fetchall()
    assert len(rows) == 1
    return rows[0]


def test_a_series_keeps_sonarr_numbering_scene_numbers_and_specials_unwanted(conn, roots):
    report = FakeReport()
    _adopt(conn, _data(), report, NOW)

    series = _only_series(conn)
    assert (series["tmdb_id"], series["tvdb_id"], series["series_type"]) == (80001, 70001, "anime")
    assert series["numbering_source"] == "frozen"
    assert store.get_title_path(conn, "series", series["id"]) == (
        "/media/anime/Harbour Lights (2019)"
    )
    seasons = {s["season_number"]: s["monitored"] for s in store.get_seasons(conn, series["id"])}
    assert seasons == {0: 0, 1: 1}
    eps = {
        (e["season_number"], e["episode_number"]): e
        for e in store.list_episodes(conn, series["id"])
    }
    first = eps[1, 1]
    assert (first["scene_season"], first["scene_episode"], first["scene_absolute"]) == (2, 5, 14)
    assert (first["absolute_number"], first["tvdb_episode_id"]) == (1, 90001)
    assert first["air_date_utc"] == "2019-04-06T15:30:00+00:00"
    assert first["aired_on"] == "2019-04-07"
    assert eps[0, 1]["monitored"] == 0 and eps[0, 1]["file_id"] is None
    aliases = conn.execute(
        "SELECT alias, season_number, source FROM engine_title_aliases"
    ).fetchall()
    assert [tuple(a) for a in aliases] == [("Minato no Akari", None, "migrated")]
    assert id_map.engine_id(conn, "sonarr", "series", 11) == series["id"]
    assert id_map.engine_id(conn, "sonarr", "episode", 101) == first["id"]
    assert report.counts == {
        ("series", "adopted"): 1,
        ("episode", "adopted"): 3,
        ("episodefile", "adopted"): 1,
    }


def test_a_multi_episode_file_is_linked_to_each_episode_with_its_quality(conn, roots):
    _adopt(conn, _data(), FakeReport(), NOW)

    series = _only_series(conn)
    eps = {
        (e["season_number"], e["episode_number"]): e
        for e in store.list_episodes(conn, series["id"])
    }
    assert eps[1, 1]["file_id"] == eps[1, 2]["file_id"] is not None
    f = store.get_episode_file(conn, eps[1, 1]["file_id"])
    assert f["relative_path"] == "Season 01/Harbour Lights - S01E01-E02.mkv"
    assert (f["quality_name"], f["quality_source"], f["quality_modifier"]) == (
        "Remux-1080p", "bluray", "remux"
    )  # fmt: skip
    assert (f["quality_known"], f["revision_version"], f["revision_real"]) == (1, 2, 1)
    assert (f["dolby_vision"], f["hdr"]) == (1, 1)
    assert json.loads(f["languages"]) == ["ja", "en"]
    assert (f["size_bytes"], f["release_group"]) == (2_000_000_000, "GRP")
    assert f["added_at"] == "2021-05-06T07:08:09+00:00"
    assert id_map.engine_id(conn, "sonarr", "episodefile", 501) == f["id"]


def test_a_quality_name_the_ladder_lacks_is_read_from_the_file_name(conn, roots):
    files = [
        _episode_file(
            sceneName="Harbour.Lights.S01E01E02.1080p.BluRay.Remux-GRP",
            quality={"quality": {"name": "Bluray-1080p Something"}},
        )
    ]
    _adopt(conn, _data(files=files), FakeReport(), NOW)

    f = conn.execute("SELECT * FROM engine_episode_files").fetchone()
    assert f["quality_name"] == "Remux-1080p" and f["quality_known"] == 1


def test_a_quality_nothing_can_read_is_kept_unknown_and_reported(conn, roots):
    files = [
        _episode_file(
            sceneName=None,
            relativePath="Season 01/episode.mkv",
            quality={"quality": {"name": "Unknown"}},
        )
    ]
    report = FakeReport()
    _adopt(conn, _data(files=files), report, NOW)

    f = conn.execute("SELECT * FROM engine_episode_files").fetchone()
    assert f["quality_known"] == 0
    assert any(line.startswith("quality:") for line in report.lines)


def test_running_twice_adds_nothing_and_counts_the_titles_as_skipped(conn, roots):
    data = _data(movies=[_movie()], movie_files=[_movie_file()])
    _adopt(conn, data, FakeReport(), NOW)
    report = FakeReport()
    _adopt(conn, data, report, NOW)

    counts = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("engine_series", "engine_episodes", "engine_episode_files", "engine_movies",
                  "engine_movie_files", "engine_title_aliases", "arr_id_map")
    }  # fmt: skip
    assert counts == {
        "engine_series": 1, "engine_episodes": 3, "engine_episode_files": 1, "engine_movies": 1,
        "engine_movie_files": 1, "engine_title_aliases": 2, "arr_id_map": 7,
    }  # fmt: skip
    assert report.counts == {("series", "skipped"): 1, ("movie", "skipped"): 1}
    assert report.lines == []


def test_a_title_whose_engine_row_is_gone_is_adopted_again(conn, roots):
    data = _data(movies=[_movie()], movie_files=[_movie_file()])
    _adopt(conn, data, FakeReport(), NOW)
    for table in (
        "engine_episode_files",
        "engine_episodes",
        "engine_seasons",
        "engine_series",
        "engine_movie_files",
        "engine_movies",
    ):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()

    report = FakeReport()
    _adopt(conn, data, report, NOW)

    assert id_map.engine_id(conn, "sonarr", "series", 11) == _only_series(conn)["id"]
    assert report.counts[("series", "adopted")] == 1 and report.counts[("movie", "adopted")] == 1
    assert _besides_profiles(report) == []


def test_a_series_whose_episode_names_an_unlisted_file_is_left_out(conn, roots):
    episodes = _episodes()
    episodes[2]["episodeFileId"] = 777
    report = FakeReport()
    _adopt(conn, _data(episodes=episodes), report, NOW)

    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0
    assert len(report.lines) == 1 and "777" in report.lines[0]


def test_a_movie_radarr_says_has_a_file_it_did_not_list_is_left_out(conn, roots):
    report = FakeReport()
    _adopt(conn, _data(series=[], movies=[_movie(hasFile=True, movieFileId=601)]), report, NOW)

    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0
    assert len(report.lines) == 1


def test_a_series_without_a_tmdb_id_and_no_key_is_reported_not_invented(conn, roots):
    report = FakeReport()
    _adopt(conn, _data(series=[_series(tmdbId=0)]), report, NOW)

    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0
    assert len(report.lines) == 1 and "TMDB" in report.lines[0]


def test_a_series_without_a_tmdb_id_takes_the_one_found_by_its_tvdb_id(conn, roots):
    data = _data(series=[_series(tmdbId=None)])
    tmdb_ids = find_tmdb_ids(conn, data, FakeTmdb(80555))
    _adopt(conn, data, FakeReport(), NOW, tmdb_ids=tmdb_ids)

    assert _only_series(conn)["tmdb_id"] == 80555


@pytest.mark.parametrize(
    ("tmdb", "reason"),
    [
        (FakeTmdb(None), "TMDB has no series for TVDB id 70001"),
        (FakeTmdb(fail=TmdbError("TMDB could not be reached")), "could not be reached"),
    ],
)
def test_a_series_tmdb_cannot_find_is_reported_with_why(conn, roots, tmdb, reason):
    data = _data(series=[_series(tmdbId=None)])
    report = FakeReport()
    _adopt(conn, data, report, NOW, tmdb_ids=find_tmdb_ids(conn, data, tmdb))

    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0
    assert len(report.lines) == 1 and reason in report.lines[0]


def test_tmdb_is_not_asked_again_for_a_series_already_adopted(conn, roots):
    data = _data(series=[_series(tmdbId=None)])
    _adopt(conn, data, FakeReport(), NOW, tmdb_ids=find_tmdb_ids(conn, data, FakeTmdb(80555)))
    tmdb = FakeTmdb(80555)

    assert find_tmdb_ids(conn, data, tmdb) == {}
    assert tmdb.asked == []


def test_a_rate_limit_stops_the_tmdb_lookups_and_names_why_for_the_rest(conn, roots):
    series = [_series(id=n, tmdbId=None, tvdbId=70000 + n) for n in (1, 2, 3)]
    tmdb = FakeTmdb(fail=TmdbRateLimitedError("TMDB's request limit is reached"))

    found = find_tmdb_ids(conn, {"sonarr_series": series}, tmdb)

    assert tmdb.asked == [70001]
    assert set(found) == {70001, 70002, 70003}
    assert all("request limit" in str(reason) for reason in found.values())


def test_a_series_outside_every_engine_root_folder_is_reported(conn, roots):
    report = FakeReport()
    _adopt(conn, _data(series=[_series(path="/elsewhere/Harbour Lights")]), report, NOW)

    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0
    assert len(report.lines) == 1 and "root folder" in report.lines[0]


def test_a_title_the_library_refuses_leaves_nothing_and_the_next_still_lands(conn, roots):
    bad_file = _episode_file(relativePath="../outside.mkv")
    report = FakeReport()
    conn.execute("BEGIN")  # the command runs every adopter in one transaction
    _adopt(
        conn, _data(files=[bad_file], movies=[_movie()], movie_files=[_movie_file()]), report, NOW
    )

    for table in ("engine_series", "engine_episodes", "engine_episode_files", "engine_seasons"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
    assert id_map.engine_id(conn, "sonarr", "series", 11) is None
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 1
    lines = _besides_profiles(report)
    assert len(lines) == 1 and lines[0].startswith("series:")
    assert report.counts == {("movie", "adopted"): 1, ("moviefile", "adopted"): 1}


def test_adopting_the_cut_down_arr_records_keeps_every_field_that_is_read(conn, roots):
    data = _data(movies=[_movie()], movie_files=[slim_file(_movie_file())])
    data["sonarr_series"] = [slim_series(_series())]
    data["sonarr_episodefiles"] = {11: [slim_file(_episode_file())]}
    data["radarr_movies"] = [slim_movie(_movie())]

    _adopt(conn, data, FakeReport(), NOW)

    series = _only_series(conn)
    eps = {e["episode_number"]: e for e in store.list_episodes(conn, series["id"])}
    f = store.get_episode_file(conn, eps[1]["file_id"])
    assert (f["quality_name"], f["revision_real"], f["dolby_vision"], f["hdr"]) == (
        "Remux-1080p", 1, 1, 1
    )  # fmt: skip
    assert json.loads(f["languages"]) == ["ja", "en"]
    assert series["series_type"] == "anime" and series["tvdb_id"] == 70001
    movie = conn.execute("SELECT * FROM engine_movies").fetchone()
    assert json.loads(store.get_movie_file(conn, movie["file_id"])["languages"]) == ["fr"]
    assert conn.execute("SELECT COUNT(*) FROM engine_title_aliases").fetchone()[0] == 2


def test_the_episodes_of_a_series_already_adopted_are_not_read_again(conn, roots):
    class Asked(dict):
        asked: list[int] = []

        def get(self, key, default=None):
            self.asked.append(key)
            return super().get(key, default)

    data = _data()
    data["sonarr_episodes"] = Asked(data["sonarr_episodes"])
    _adopt(conn, data, FakeReport(), NOW)
    data["sonarr_episodes"].asked.clear()

    _adopt(conn, data, FakeReport(), NOW)

    assert data["sonarr_episodes"].asked == []


def test_a_movie_comes_with_its_file_and_alternate_titles(conn, roots):
    _adopt(
        conn, _data(series=[], movies=[_movie()], movie_files=[_movie_file()]), FakeReport(), NOW
    )

    movie = conn.execute("SELECT * FROM engine_movies").fetchone()
    assert store.get_title_path(conn, "movie", movie["id"]) == "/media/movies/Quiet Orchard (2018)"
    f = store.get_movie_file(conn, movie["file_id"])
    assert (f["quality_name"], f["revision_real"]) == ("Remux-2160p", 0)
    assert json.loads(f["languages"]) == ["fr"]
    assert f["added_at"] == "2022-02-03T04:05:06+00:00"
    alias = conn.execute("SELECT alias, source FROM engine_title_aliases").fetchone()
    assert tuple(alias) == ("Le Verger Calme", "migrated")
    assert id_map.engine_id(conn, "radarr", "moviefile", 601) == f["id"]


def test_nothing_is_committed_inside_the_callers_transaction(conn, roots):
    conn.execute("BEGIN")
    _adopt(conn, _data(movies=[_movie()], movie_files=[_movie_file()]), FakeReport(), NOW)
    assert conn.in_transaction
    conn.rollback()

    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM arr_id_map").fetchone()[0] == 0


def test_a_file_no_longer_adopted_loses_its_old_id_map_row_when_the_title_returns(conn, roots):
    _adopt(conn, _data(), FakeReport(), NOW)
    for table in ("engine_episode_files", "engine_episodes", "engine_seasons", "engine_series"):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()
    episodes = [{**ep, "episodeFileId": 0} for ep in _episodes()]

    _adopt(conn, _data(episodes=episodes, files=[]), FakeReport(), NOW)

    assert id_map.engine_id(conn, "sonarr", "episodefile", 501) is None


# --- quality profiles ---


def _quality_profile(conn, name):
    cur = conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES (?, 'tv', 'HDTV-720p', 'Bluray-1080p', 'Bluray-1080p')",
        (name,),
    )
    return cur.lastrowid


@pytest.fixture
def library_profile(conn, roots):
    """A Plex library on the anime root folder, with its own profile; returns that profile."""
    profile = _quality_profile(conn, "Example Library HD")
    anime_root = conn.execute(
        "SELECT id FROM engine_root_folders WHERE path = '/media/anime'"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, profile_id, root_folder_id)"
        " VALUES ('7', 'anime', ?, ?)",
        (profile, anime_root),
    )
    conn.commit()
    return profile


def _effective_profiles(conn):
    """Each title's profile as the engine resolves it: its own, else its library's."""
    return [
        r[0]
        for r in conn.execute(
            "SELECT COALESCE(t.profile_id, l.profile_id) FROM ("
            " SELECT profile_id, plex_library_id FROM engine_series"
            " UNION ALL SELECT profile_id, plex_library_id FROM engine_movies) t"
            " LEFT JOIN engine_library_settings l ON l.plex_library_id = t.plex_library_id"
        )
    ]


def test_a_series_on_its_librarys_profile_follows_the_library(conn, library_profile):
    _adopt(
        conn,
        _data(series=[_series(qualityProfileId=4)]),
        FakeReport(),
        NOW,
        profiles={"sonarr": {4: library_profile}},
    )

    series = _only_series(conn)
    assert (series["plex_library_id"], series["profile_id"]) == ("7", None)


def test_a_series_on_another_profile_keeps_its_own(conn, library_profile):
    own = _quality_profile(conn, "Example Ultra HD")
    _adopt(
        conn,
        _data(series=[_series(qualityProfileId=5)]),
        FakeReport(),
        NOW,
        profiles={"sonarr": {5: own}},
    )

    series = _only_series(conn)
    assert (series["plex_library_id"], series["profile_id"]) == ("7", own)


def test_no_adopted_title_is_left_without_a_profile(conn, library_profile):
    movie_profile = _quality_profile(conn, "Example Movie HD")
    _adopt(
        conn,
        _data(series=[_series(qualityProfileId=4)], movies=[_movie(qualityProfileId=3)]),
        FakeReport(),
        NOW,
        profiles={"sonarr": {4: library_profile}, "radarr": {3: movie_profile}},
    )

    # The movie's root folder has no library, so it keeps its own profile.
    assert sorted(_effective_profiles(conn)) == sorted([library_profile, movie_profile])


def test_a_title_with_no_profile_and_no_library_waits_for_a_later_run(conn, roots):
    data = _data(series=[], movies=[_movie(qualityProfileId=8)])
    report = FakeReport()
    _adopt(conn, data, report, NOW, profiles={})

    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0
    assert len(report.lines) == 1
    assert report.lines[0].startswith("movie: Quiet Orchard (2018): no quality rules")

    own = _quality_profile(conn, "Example Movie HD")
    _adopt(conn, data, FakeReport(), NOW, profiles={"radarr": {8: own}})

    assert conn.execute("SELECT profile_id FROM engine_movies").fetchone()[0] == own


def _movies_root(conn):
    return conn.execute(
        "SELECT id FROM engine_root_folders WHERE path = '/media/movies'"
    ).fetchone()[0]


def _link_library(conn, library_id, root_id):
    conn.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, profile_id, root_folder_id)"
        " VALUES (?, 'movie', ?, ?)",
        (library_id, _quality_profile(conn, f"Example Library {library_id}"), root_id),
    )
    conn.commit()


def test_a_run_after_a_library_is_linked_gives_an_adopted_title_that_library(conn, roots):
    data = _data(series=[], movies=[_movie()])
    _adopt(conn, data, FakeReport(), NOW)
    _link_library(conn, "12", _movies_root(conn))
    report = FakeReport()

    _adopt(conn, data, report, NOW)

    assert conn.execute("SELECT plex_library_id FROM engine_movies").fetchone()[0] == "12"
    assert report.counts == {("movie", "skipped"): 1, ("library links", "adopted"): 1}


def test_an_adopted_title_whose_root_two_libraries_share_stays_unlinked(conn, roots):
    data = _data(series=[], movies=[_movie()])
    _adopt(conn, data, FakeReport(), NOW)
    _link_library(conn, "12", _movies_root(conn))
    _link_library(conn, "13", _movies_root(conn))

    _adopt(conn, data, FakeReport(), NOW)

    assert conn.execute("SELECT plex_library_id FROM engine_movies").fetchone()[0] is None


def test_each_root_folder_not_on_disk_is_named_with_how_many_titles_go_in_it(conn, tmp_path):
    (tmp_path / "anime").mkdir()
    store.add_root_folder(conn, "anime", str(tmp_path / "anime"), NOW)
    store.add_root_folder(conn, "movie", str(tmp_path / "movies"), NOW)
    store.add_root_folder(conn, "movie", str(tmp_path / "empty"), NOW)
    conn.commit()
    data = {
        "sonarr_series": [_series(path=str(tmp_path / "anime" / "Harbour Lights (2019)"))],
        "radarr_movies": [
            _movie(id=n, path=str(tmp_path / "movies" / f"Film {n}")) for n in (1, 2)
        ],
    }

    assert missing_root_folders(conn, data, {str(tmp_path / "anime")}) == {
        str(tmp_path / "empty"): 0,
        str(tmp_path / "movies"): 2,
    }


def _episode_rows(conn):
    series = _only_series(conn)
    return {
        (e["season_number"], e["episode_number"]): e
        for e in store.list_episodes(conn, series["id"])
    }


def _sonarr_since():
    """What Sonarr holds some weeks after the move: S01E01 upgraded to a file of its own,
    S01E02 on another new file, a new S01E03 with its file, and the special wanted."""
    episodes = _episodes()
    episodes[0]["episodeFileId"] = 502
    episodes[1]["episodeFileId"] = 503
    episodes[2]["monitored"] = True
    episodes.append(
        {"id": 104, "seasonNumber": 1, "episodeNumber": 3, "title": "Return",
         "monitored": True, "episodeFileId": 504}
    )  # fmt: skip
    files = [
        _episode_file(id=502, relativePath="Season 01/Harbour Lights - S01E01.mkv"),
        _episode_file(id=503, relativePath="Season 01/Harbour Lights - S01E02.mkv"),
        _episode_file(id=504, relativePath="Season 01/Harbour Lights - S01E03.mkv"),
    ]
    return episodes, files


def test_a_refresh_brings_in_new_episodes_and_files_and_drops_the_files_sonarr_replaced(
    conn, roots
):
    _adopt(conn, _data(), FakeReport(), NOW)
    before = _episode_rows(conn)
    old_file = before[1, 1]["file_id"]
    episodes, files = _sonarr_since()

    report = FakeReport()
    _adopt(conn, _data(episodes=episodes, files=files), report, NOW, refresh=True)

    after = _episode_rows(conn)
    assert len(after) == 4
    assert {k: after[k]["id"] for k in before} == {k: v["id"] for k, v in before.items()}
    assert store.get_episode_file(conn, old_file) is None
    assert id_map.engine_id(conn, "sonarr", "episodefile", 501) is None
    paths = {k: store.get_episode_file(conn, after[k]["file_id"])["relative_path"]
             for k in ((1, 1), (1, 2), (1, 3))}  # fmt: skip
    assert paths == {
        (1, 1): "Season 01/Harbour Lights - S01E01.mkv",
        (1, 2): "Season 01/Harbour Lights - S01E02.mkv",
        (1, 3): "Season 01/Harbour Lights - S01E03.mkv",
    }
    assert after[0, 1]["monitored"] == 1
    assert id_map.engine_id(conn, "sonarr", "episode", 104) == after[1, 3]["id"]
    assert report.counts[("series refreshed", "adopted")] == 1
    assert report.counts[("episodefile dropped", "adopted")] == 1


def test_a_second_refresh_of_an_unchanged_title_changes_nothing(conn, roots):
    episodes, files = _sonarr_since()
    data = _data(episodes=episodes, files=files)
    _adopt(conn, data, FakeReport(), NOW)
    rows = conn.execute("SELECT * FROM engine_episodes ORDER BY id").fetchall()
    file_rows = conn.execute("SELECT * FROM engine_episode_files ORDER BY id").fetchall()

    report = FakeReport()
    _adopt(conn, data, report, NOW, refresh=True)

    assert [tuple(r) for r in conn.execute("SELECT * FROM engine_episodes ORDER BY id")] == [
        tuple(r) for r in rows
    ]
    assert [tuple(r) for r in conn.execute("SELECT * FROM engine_episode_files ORDER BY id")] == [
        tuple(r) for r in file_rows
    ]
    assert ("episode", "adopted") not in report.counts


def test_an_episode_sonarr_no_longer_lists_is_no_longer_wanted(conn, roots):
    _adopt(conn, _data(), FakeReport(), NOW)

    _adopt(conn, _data(episodes=_episodes()[:1]), FakeReport(), NOW, refresh=True)

    after = _episode_rows(conn)
    assert (after[1, 2]["monitored"], after[1, 2]["file_id"]) == (0, None)
    assert after[1, 1]["file_id"] is not None


def test_a_refresh_sonarr_cannot_back_leaves_the_series_as_it_was(conn, roots):
    _adopt(conn, _data(), FakeReport(), NOW)
    before = [tuple(r) for r in conn.execute("SELECT * FROM engine_episodes ORDER BY id")]
    episodes, _ = _sonarr_since()

    report = FakeReport()
    _adopt(conn, _data(episodes=episodes, files=[]), report, NOW, refresh=True)

    assert [tuple(r) for r in conn.execute("SELECT * FROM engine_episodes ORDER BY id")] == before
    assert any(line.startswith("series refreshed: Harbour Lights") for line in report.lines)


def test_a_refresh_follows_a_movie_upgraded_unwanted_or_emptied_in_radarr(conn, roots):
    _adopt(conn, _data(series=[], movies=[_movie()], movie_files=[_movie_file()]), FakeReport(),
           NOW)  # fmt: skip
    movie = conn.execute("SELECT * FROM engine_movies").fetchone()
    upgraded = _movie_file(id=602, relativePath="Quiet Orchard (2018) Remux.mkv")

    _adopt(conn, _data(series=[], movies=[_movie(monitored=False)], movie_files=[upgraded]),
           FakeReport(), NOW, refresh=True)  # fmt: skip
    now = conn.execute("SELECT * FROM engine_movies").fetchone()
    files = conn.execute("SELECT id, relative_path FROM engine_movie_files").fetchall()

    assert now["monitored"] == 0
    assert [tuple(f) for f in files] == [(now["file_id"], "Quiet Orchard (2018) Remux.mkv")]
    assert now["file_id"] != movie["file_id"]

    _adopt(conn, _data(series=[], movies=[_movie()], movie_files=[]), FakeReport(), NOW,
           refresh=True)  # fmt: skip
    assert conn.execute("SELECT file_id FROM engine_movies").fetchone()[0] is None
    assert conn.execute("SELECT COUNT(*) FROM engine_movie_files").fetchone()[0] == 0


def test_episodes_sonarr_renumbered_keep_their_engine_rows(conn, roots):
    _adopt(conn, _data(), FakeReport(), NOW)
    first = id_map.engine_id(conn, "sonarr", "episode", 101)
    episodes = _episodes()
    episodes[0]["episodeNumber"], episodes[1]["episodeNumber"] = 2, 1

    _adopt(conn, _data(episodes=episodes), FakeReport(), NOW, refresh=True)

    after = _episode_rows(conn)
    assert len(after) == 3
    assert after[1, 2]["id"] == first == id_map.engine_id(conn, "sonarr", "episode", 101)
    assert after[1, 2]["title"] == "Arrival"


def test_an_episode_sonarr_made_again_under_a_new_id_is_mapped_by_that_id_alone(conn, roots):
    _adopt(conn, _data(), FakeReport(), NOW)
    row = id_map.engine_id(conn, "sonarr", "episode", 102)
    episodes = _episodes()
    episodes[1]["id"] = 152

    _adopt(conn, _data(episodes=episodes), FakeReport(), NOW, refresh=True)

    assert id_map.engine_id(conn, "sonarr", "episode", 152) == row
    assert id_map.engine_id(conn, "sonarr", "episode", 102) is None


def test_a_refresh_follows_a_title_folder_renamed_or_moved_to_another_root(conn, roots):
    other_root = store.add_root_folder(conn, "anime", "/media/anime2", NOW)
    _adopt(conn, _data(), FakeReport(), NOW)
    _link_library(conn, "9", other_root)

    renamed = _series(path="/media/anime/Harbour Lights (2019) [x]")
    _adopt(conn, _data(series=[renamed]), FakeReport(), NOW, refresh=True)
    assert _only_series(conn)["path"] == "Harbour Lights (2019) [x]"

    moved = _series(path="/media/anime2/Harbour Lights (2019)")
    _adopt(conn, _data(series=[moved]), FakeReport(), NOW, refresh=True)
    series = _only_series(conn)
    assert (series["root_folder_id"], series["path"]) == (other_root, "Harbour Lights (2019)")
    assert series["plex_library_id"] == "9"


def test_a_refresh_follows_a_movie_folder_renamed_in_radarr(conn, roots):
    data = _data(series=[], movies=[_movie()], movie_files=[_movie_file()])
    _adopt(conn, data, FakeReport(), NOW)

    renamed = _movie(path="/media/movies/Quiet Orchard (2018) {tmdb-60001}")
    _adopt(conn, _data(series=[], movies=[renamed], movie_files=[_movie_file()]), FakeReport(),
           NOW, refresh=True)  # fmt: skip

    path = conn.execute("SELECT path FROM engine_movies").fetchone()[0]
    assert path == "Quiet Orchard (2018) {tmdb-60001}"


@pytest.mark.parametrize("refresh", [True, False], ids=["refresh", "plain-run"])
def test_a_movie_radarr_added_again_under_a_new_id_keeps_its_engine_title(conn, roots, refresh):
    _adopt(conn, _data(series=[], movies=[_movie()], movie_files=[_movie_file()]), FakeReport(),
           NOW)  # fmt: skip
    title = id_map.engine_id(conn, "radarr", "movie", 21)
    again = _movie(id=33)

    report = FakeReport()
    _adopt(conn, _data(series=[], movies=[again], movie_files=[_movie_file(movieId=33)]), report,
           NOW, refresh=refresh)  # fmt: skip

    assert _besides_profiles(report) == []
    assert id_map.engine_id(conn, "radarr", "movie", 33) == title
    assert id_map.engine_id(conn, "radarr", "movie", 21) is None
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 1


def test_a_series_sonarr_added_again_under_a_new_id_keeps_its_engine_title(conn, roots):
    _adopt(conn, _data(), FakeReport(), NOW)
    title = id_map.engine_id(conn, "sonarr", "series", 11)
    data = _data(series=[_series(id=12)])
    data["sonarr_episodes"] = {12: _episodes()}
    data["sonarr_episodefiles"] = {12: [_episode_file()]}

    report = FakeReport()
    _adopt(conn, data, report, NOW, refresh=True)

    assert _besides_profiles(report) == []
    assert id_map.engine_id(conn, "sonarr", "series", 12) == title


def test_a_title_still_listed_under_its_old_id_is_not_taken_by_a_second_record(conn, roots):
    _adopt(conn, _data(series=[], movies=[_movie()], movie_files=[_movie_file()]), FakeReport(),
           NOW)  # fmt: skip
    twin = _movie(id=33)

    report = FakeReport()
    _adopt(conn, _data(series=[], movies=[_movie(), twin], movie_files=[_movie_file()]), report,
           NOW)  # fmt: skip

    assert any("already another movie" in line for line in report.lines)
    assert id_map.engine_id(conn, "radarr", "movie", 21) is not None
    assert id_map.engine_id(conn, "radarr", "movie", 33) is None


def _engine_movie(conn):
    """The movie as the engine holds it after adding it itself, with no id map row."""
    root = conn.execute("SELECT id FROM engine_root_folders WHERE kind = 'movie'").fetchone()[0]
    movie = store.add_movie(
        conn, tmdb_id=60001, title="Quiet Orchard", now=NOW, root_folder_id=root,
        path="Quiet Orchard (2018)",
    )  # fmt: skip
    file_id = store.add_movie_file(conn, movie, "Quiet Orchard (2018).mkv", NOW)
    conn.commit()
    return movie, file_id


@pytest.mark.parametrize("refresh", [True, False], ids=["refresh", "plain-run"])
def test_a_movie_the_engine_added_itself_is_matched_to_radarr_not_reported(conn, roots, refresh):
    movie, _ = _engine_movie(conn)
    data = _data(series=[], movies=[_movie()], movie_files=[_movie_file()])

    report = FakeReport()
    _adopt(conn, data, report, NOW, refresh=refresh)

    assert _besides_profiles(report) == []
    assert id_map.engine_id(conn, "radarr", "movie", 21) == movie
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 1


def test_a_refreshed_engine_movie_keeps_its_file_row_at_radarrs_path(conn, roots):
    movie, file_id = _engine_movie(conn)
    data = _data(series=[], movies=[_movie()], movie_files=[_movie_file()])

    _adopt(conn, data, FakeReport(), NOW, refresh=True)
    report = FakeReport()
    _adopt(conn, data, report, NOW, refresh=True)

    files = conn.execute("SELECT id, movie_id FROM engine_movie_files").fetchall()
    assert [tuple(f) for f in files] == [(file_id, movie)]
    assert id_map.engine_id(conn, "radarr", "moviefile", 601) == file_id
    assert conn.execute("SELECT file_id FROM engine_movies").fetchone()[0] == file_id
    assert _besides_profiles(report) == []


def test_a_movie_mapped_to_a_record_radarr_still_lists_is_not_taken_by_another(conn, roots):
    movie, _ = _engine_movie(conn)
    data = _data(series=[], movies=[_movie(), _movie(id=33)], movie_files=[_movie_file()])

    report = FakeReport()
    _adopt(conn, data, report, NOW, refresh=True)
    _adopt(conn, data, report, NOW, refresh=True)

    assert id_map.engine_id(conn, "radarr", "movie", 21) == movie
    assert id_map.engine_id(conn, "radarr", "movie", 33) is None
    assert any("already another movie" in line for line in report.left_out)


def test_a_series_the_engine_added_itself_is_refreshed_to_sonarrs_numbering_in_place(conn, roots):
    root = conn.execute("SELECT id FROM engine_root_folders WHERE kind = 'anime'").fetchone()[0]
    series = store.add_series(
        conn, tmdb_id=80001, title="Harbour Lights", now=NOW, series_type="anime",
        tvdb_id=70001, root_folder_id=root, path="Harbour Lights (2019)",
    )  # fmt: skip
    first = store.add_episode(conn, series, 1, 1, tmdb_episode_id=1)
    second = store.add_episode(conn, series, 1, 2, tmdb_episode_id=2)
    held = store.add_episode_file(
        conn, [first, second], "Season 01/Harbour Lights - S01E01-E02.mkv", NOW
    )
    conn.commit()

    report = FakeReport()
    _adopt(conn, _data(), report, NOW, refresh=True)

    assert _besides_profiles(report) == []
    assert id_map.engine_id(conn, "sonarr", "series", 11) == series
    assert id_map.engine_id(conn, "sonarr", "episode", 101) == first
    assert id_map.engine_id(conn, "sonarr", "episodefile", 501) == held
    assert [r[0] for r in conn.execute("SELECT id FROM engine_episode_files")] == [held]
    assert _only_series(conn)["numbering_source"] == "frozen"


def test_an_engine_series_of_another_tmdb_id_sharing_the_tvdb_id_is_not_merged(conn, roots):
    root = conn.execute("SELECT id FROM engine_root_folders WHERE kind = 'anime'").fetchone()[0]
    other = store.add_series(
        conn, tmdb_id=80999, title="Harbour Lights: Second Tide", now=NOW, tvdb_id=70001,
        root_folder_id=root, path="Harbour Lights Second Tide",
    )  # fmt: skip
    conn.commit()

    _adopt(conn, _data(), FakeReport(), NOW, refresh=True)

    assert id_map.engine_id(conn, "sonarr", "series", 11) not in (None, other)
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 2


def test_two_sonarr_series_of_one_tmdb_id_map_the_engine_series_of_the_same_tvdb_id(conn, roots):
    root = conn.execute("SELECT id FROM engine_root_folders WHERE kind = 'anime'").fetchone()[0]
    engine = store.add_series(
        conn, tmdb_id=80001, title="Harbour Lights", now=NOW, tvdb_id=70001,
        root_folder_id=root, path="Harbour Lights (2019)",
    )  # fmt: skip
    conn.commit()
    # The other record is listed first and shares the TMDB id, but is another show by TVDB id.
    data = _data(series=[_series(id=11, tvdbId=70002), _series(id=12, tvdbId=70001)])

    report = FakeReport()
    _adopt(conn, data, report, NOW)

    assert id_map.engine_id(conn, "sonarr", "series", 12) == engine
    assert id_map.engine_id(conn, "sonarr", "series", 11) is None
    assert any("already another series" in line for line in report.lines)
    assert not any("already another series" in line for line in report.left_out)


def test_a_series_sonarr_holds_no_tmdb_id_for_is_matched_to_the_engines_by_tvdb_id(conn, roots):
    root = conn.execute("SELECT id FROM engine_root_folders WHERE kind = 'anime'").fetchone()[0]
    series = store.add_series(
        conn, tmdb_id=80555, title="Harbour Lights", now=NOW, tvdb_id=70001,
        root_folder_id=root, path="Harbour Lights (2019)",
    )  # fmt: skip
    conn.commit()
    data = _data(series=[_series(tmdbId=None)])

    report = FakeReport()
    _adopt(conn, data, report, NOW, tmdb_ids=find_tmdb_ids(conn, data, FakeTmdb(80555)))

    assert _besides_profiles(report) == []
    assert id_map.engine_id(conn, "sonarr", "series", 11) == series


@pytest.mark.parametrize(
    ("data", "left_out"),
    [
        (_data(series=[], movies=[_movie(tmdbId=None)]), True),
        (_data(series=[_series(tmdbId=None, tvdbId=None)]), True),
        (_data(series=[], movies=[_movie(path="/elsewhere/Quiet Orchard (2018)")]), False),
    ],
    ids=["movie-no-tmdb", "series-no-ids", "no-root-folder"],
)
def test_only_a_title_that_can_never_be_adopted_is_marked_left_out(conn, roots, data, left_out):
    report = FakeReport()
    _adopt(conn, data, report, NOW)

    assert len(report.lines) == 1
    assert bool(report.left_out) is left_out


def test_a_series_tmdb_has_no_entry_for_is_left_out_but_a_failed_lookup_is_not(conn, roots):
    data = _data(series=[_series(tmdbId=None)])
    none_found = FakeReport()
    _adopt(conn, data, none_found, NOW, tmdb_ids=find_tmdb_ids(conn, data, FakeTmdb(None)))
    failed = FakeReport()
    _adopt(conn, data, failed, NOW,
           tmdb_ids=find_tmdb_ids(conn, data, FakeTmdb(fail=TmdbError("down"))))  # fmt: skip

    assert len(none_found.left_out) == 1
    assert failed.lines and failed.left_out == []


# --- titles asked for before the move ---


@pytest.fixture
def on_disk(conn, tmp_path):
    """Root folders that are there, holding the files of Harbour Lights and Quiet Orchard."""
    found = {}
    for name, kind, title, file in (
        ("anime", "anime", "Harbour Lights (2019)", _episode_file()["relativePath"]),
        ("movies", "movie", "Quiet Orchard (2018)", _movie_file()["relativePath"]),
    ):
        path = tmp_path / name / title / file
        path.parent.mkdir(parents=True)
        path.write_bytes(b"x")
        found[kind] = (store.add_root_folder(conn, kind, str(tmp_path / name), NOW), path)
    conn.commit()
    return found


def _disk(tmp_path):
    return FilesOnDisk({f"{tmp_path}/{name}" for name in ("anime", "movies")})


def _their_movie(tmp_path):
    film = _movie(path=f"{tmp_path}/movies/Quiet Orchard (2018)", hasFile=True, movieFileId=601)
    return _data(series=[], movies=[film], movie_files=[_movie_file(size=1)])


def _asked_film(conn, root):
    film = store.add_movie(
        conn, tmdb_id=60001, title="Quiet Orchard", now=NOW, root_folder_id=root, path="Orchard"
    )
    conn.commit()
    return film


def test_a_film_asked_for_before_the_move_takes_radarrs_file_and_its_download_is_stopped(
    conn, on_disk, tmp_path
):
    film = _asked_film(conn, on_disk["movie"][0])
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=film, release_title="R", origin="press",
        now=NOW, movie_id=film,
    )  # fmt: skip
    data = _their_movie(tmp_path)

    @contextmanager
    def idle():
        conn.commit()
        yield

    adopt_titles(conn, data, FakeReport(), NOW, disk=_disk(tmp_path), idle=idle)
    conn.commit()
    adopt_titles(conn, data, FakeReport(), NOW, disk=_disk(tmp_path), idle=idle)

    row = store.get_movie(conn, film)
    assert (row["path"], row["monitored"]) == ("Quiet Orchard (2018)", 1)
    assert store.get_movie_file(conn, row["file_id"])["relative_path"] == "Quiet Orchard (2018).mkv"
    assert conn.execute("SELECT COUNT(*) FROM engine_movie_files").fetchone()[0] == 1
    assert state.get_grab(conn, grab)["state"] == "cancelled"


def _pressed_after_stops(monkeypatch, conn, times=1, **items):
    """A download asked for right after the move stopped those under way, *times* times over;
    holds their grabs."""
    stop, grabs = moves.stop_downloads, []
    kind = "movie" if "movie_id" in items else "tv"
    title = items.pop("title_id", items.get("movie_id"))

    def stop_then_press(*args, **kwargs):
        stopped = stop(*args, **kwargs)
        if len(grabs) < times:
            grabs.append(
                state.begin_grab(
                    conn,
                    tracking_id=f"late{len(grabs)}",
                    kind=kind,
                    title_id=title,
                    release_title="R",
                    origin="press",
                    now=NOW,
                    **items,
                )
            )
        return stopped

    monkeypatch.setattr(moves, "stop_downloads", stop_then_press)
    return grabs


def _move(conn, data, tmp_path):
    @contextmanager
    def idle():
        conn.commit()
        yield

    report = FakeReport()
    adopt_titles(conn, data, report, NOW, disk=_disk(tmp_path), idle=idle)
    conn.commit()
    return report


def test_a_download_that_slips_in_under_a_move_is_stopped_and_radarrs_file_taken(
    conn, on_disk, tmp_path, monkeypatch
):
    film = _asked_film(conn, on_disk["movie"][0])
    state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=film, release_title="R", origin="press",
        now=NOW, movie_id=film,
    )  # fmt: skip
    grabs = _pressed_after_stops(monkeypatch, conn, movie_id=film)

    _move(conn, _their_movie(tmp_path), tmp_path)

    assert [state.get_grab(conn, g)["state"] for g in grabs] == ["cancelled"]
    assert store.get_movie(conn, film)["file_id"] is not None


def test_an_episode_s_download_that_slips_in_under_a_move_is_stopped(
    conn, on_disk, tmp_path, monkeypatch
):
    show = store.add_series(
        conn, tmdb_id=80001, title="Harbour Lights", now=NOW, monitor_new="none", tvdb_id=70001,
        root_folder_id=on_disk["anime"][0], path="Harbour Lights",
    )  # fmt: skip
    store.add_season(conn, show, 1, False)
    ids = [store.add_episode(conn, show, 1, n, monitored=0) for n in (1, 2)]
    state.begin_grab(
        conn, tracking_id="t1", kind="tv", title_id=show, release_title="R", origin="press",
        now=NOW, episode_ids=ids[:1],
    )  # fmt: skip
    grabs = _pressed_after_stops(monkeypatch, conn, title_id=show, episode_ids=ids[:1])
    data = _data(
        [_series(path=f"{tmp_path}/anime/Harbour Lights (2019)")], files=[_episode_file(size=1)]
    )

    _move(conn, data, tmp_path)

    assert [state.get_grab(conn, g)["state"] for g in grabs] == ["cancelled"]
    assert store.get_episode(conn, ids[0])["file_id"] is not None


def test_a_download_that_slips_in_again_and_again_under_a_move_is_reported(
    conn, on_disk, tmp_path, monkeypatch
):
    film = _asked_film(conn, on_disk["movie"][0])
    state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=film, release_title="R", origin="press",
        now=NOW, movie_id=film,
    )  # fmt: skip
    grabs = _pressed_after_stops(monkeypatch, conn, times=99, movie_id=film)

    report = _move(conn, _their_movie(tmp_path), tmp_path)

    assert len(grabs) == moves.TRIES
    assert any("kept starting" in line for line in report.lines)
    assert store.get_movie(conn, film)["file_id"] is None


def test_a_file_radarr_lists_that_is_not_on_disk_is_not_recorded(conn, on_disk, tmp_path):
    film = _asked_film(conn, on_disk["movie"][0])
    on_disk["movie"][1].unlink()

    adopt_titles(conn, _their_movie(tmp_path), FakeReport(), NOW, disk=_disk(tmp_path))

    row = store.get_movie(conn, film)
    assert (row["file_id"], row["path"]) == (None, "Orchard")


def test_a_season_asked_for_before_the_move_takes_sonarrs_files_by_air_date_and_keeps_its_wish(
    conn, on_disk, tmp_path
):
    show = store.add_series(
        conn, tmdb_id=80001, title="Harbour Lights", now=NOW, monitor_new="none", tvdb_id=70001,
        root_folder_id=on_disk["anime"][0], path="Harbour Lights",
    )  # fmt: skip
    store.add_season(conn, show, 1, False)
    store.add_season(conn, show, 2, True)
    # Sonarr's 1x01 and 1x02 are a day's 1x01 and 2x01 here; 1x02 here aired much later.
    for season, number, aired in ((1, 1, "2019-04-06"), (2, 1, "2019-04-13"), (1, 2, "2021-01-01")):
        store.add_episode(
            conn, show, season, number, monitored=int(season == 2), air_date_utc=aired
        )
    conn.commit()
    series = _series(path=f"{tmp_path}/anime/Harbour Lights (2019)")

    adopt_titles(
        conn, _data([series], _episodes(), [_episode_file(size=1)]), FakeReport(), NOW,
        disk=_disk(tmp_path),
    )  # fmt: skip

    held = [
        (e["season_number"], e["episode_number"], e["file_id"] is not None, e["monitored"])
        for e in store.list_episodes(conn, show)
    ]
    assert held == [(1, 1, True, 0), (1, 2, False, 0), (2, 1, True, 1)]
    assert store.get_series(conn, show)["path"] == "Harbour Lights (2019)"


def test_a_film_radarr_does_not_want_is_not_improved_for_having_been_asked_for(
    conn, on_disk, tmp_path
):
    film = _asked_film(conn, on_disk["movie"][0])
    data = _their_movie(tmp_path)
    data["radarr_movies"][0]["monitored"] = False

    adopt_titles(conn, data, FakeReport(), NOW, disk=_disk(tmp_path))

    row = store.get_movie(conn, film)
    assert (row["file_id"] is not None, row["monitored"]) == (True, 0)


@pytest.mark.parametrize("wrong", ["gone", "another size"])
def test_a_film_whose_file_is_not_as_radarr_lists_it_is_left_out_and_said(
    conn, on_disk, tmp_path, wrong
):
    data = _their_movie(tmp_path)
    if wrong == "gone":
        on_disk["movie"][1].unlink()
    else:
        on_disk["movie"][1].write_bytes(b"another copy")
    report = FakeReport()
    default = _quality_profile(conn, "Example Default")

    disk = _disk(tmp_path)
    adopt_titles(
        conn, data, report, NOW, disk=disk, profiles={"radarr": {None: default}, "sonarr": {}}
    )

    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0
    assert any("Quiet Orchard" in line and "file is not" in line for line in report.lines)
    assert disk.lost.total() == 1 and disk.found.total() == 0


def test_an_episode_whose_file_is_not_on_disk_is_not_wanted_and_the_show_still_comes(
    conn, on_disk, tmp_path
):
    default = _quality_profile(conn, "Example Default")
    episodes = [*_episodes(), {"id": 104, "seasonNumber": 1, "episodeNumber": 3,
                               "monitored": True, "episodeFileId": 502}]  # fmt: skip
    files = [_episode_file(size=1), _episode_file(id=502, relativePath="Season 01/gone.mkv")]
    series = _series(path=f"{tmp_path}/anime/Harbour Lights (2019)")
    report = FakeReport()

    adopt_titles(
        conn, _data([series], episodes, files), report, NOW, disk=_disk(tmp_path),
        profiles={"sonarr": {None: default}, "radarr": {}},
    )  # fmt: skip

    held = conn.execute(
        "SELECT episode_number, file_id IS NOT NULL, monitored FROM engine_episodes"
        " WHERE season_number = 1 ORDER BY 1"
    ).fetchall()
    assert [tuple(e) for e in held] == [(1, 1, 1), (2, 1, 1), (3, 0, 0)]
    assert [line.split(":")[0] for line in report.lines] == ["files left out"]


@pytest.mark.parametrize("resolution", [1080, 0])
def test_a_download_stopped_for_a_worse_file_of_radarrs_is_told(
    conn, on_disk, tmp_path, resolution
):
    film = _asked_film(conn, on_disk["movie"][0])
    state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=film, release_title="R", origin="press",
        now=NOW, movie_id=film, quality_name="Bluray-1080p", quality_resolution=resolution,
    )  # fmt: skip
    data = _their_movie(tmp_path)
    data["radarr_moviefiles"][0]["quality"] = {"quality": {"name": "SDTV"}}
    report = FakeReport()

    @contextmanager
    def idle():
        conn.commit()
        yield

    adopt_titles(conn, data, report, NOW, disk=_disk(tmp_path), idle=idle)

    assert store.get_movie(conn, film)["file_id"] is not None
    assert [line.split(":")[0] for line in report.lines] == (["worse copies"] if resolution else [])


def test_a_file_whose_name_cannot_be_kept_stops_no_download_and_the_rest_of_its_show_comes(
    conn, on_disk, tmp_path
):
    film = _asked_film(conn, on_disk["movie"][0])
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=film, release_title="R", origin="press",
        now=NOW, movie_id=film,
    )  # fmt: skip
    data = _their_movie(tmp_path)
    data["radarr_moviefiles"][0]["relativePath"] = "Quiet\\Orchard.mkv"
    data["sonarr_series"] = [_series(path=f"{tmp_path}/anime/Harbour Lights (2019)")]
    data["sonarr_episodes"] = {11: [*_episodes(), {"id": 104, "seasonNumber": 1,
        "episodeNumber": 3, "monitored": True, "episodeFileId": 502}]}  # fmt: skip
    odd = _episode_file(id=502, relativePath="Season 01\\odd.mkv")
    data["sonarr_episodefiles"] = {11: [_episode_file(size=1), odd]}
    default = _quality_profile(conn, "Example Default")
    report = FakeReport()

    @contextmanager
    def idle():
        conn.commit()
        yield

    adopt_titles(
        conn, data, report, NOW, disk=_disk(tmp_path), idle=idle,
        profiles={"sonarr": {None: default}, "radarr": {}},
    )  # fmt: skip

    assert state.get_grab(conn, grab)["state"] != "cancelled"
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 1
    assert [line.split(":")[0] for line in report.lines] == ["files left out", "movie files"]
    assert all("backslash" in line for line in report.lines)


def test_an_episode_s_file_sonarr_gives_no_size_of_waits_for_its_download(conn, on_disk, tmp_path):
    show = store.add_series(
        conn, tmdb_id=80001, title="Harbour Lights", now=NOW, monitor_new="none", tvdb_id=70001,
        root_folder_id=on_disk["anime"][0], path="Harbour Lights",
    )  # fmt: skip
    store.add_season(conn, show, 1, False)
    ids = [store.add_episode(conn, show, 1, n, monitored=0) for n in (1, 2)]
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="tv", title_id=show, release_title="R", origin="press",
        now=NOW, episode_ids=ids[:1],
    )  # fmt: skip
    data = _data([_series(path=f"{tmp_path}/anime/Harbour Lights (2019)")], _episodes(),
                 [_episode_file(size=0)])  # fmt: skip
    reports = []

    @contextmanager
    def idle():
        conn.commit()
        yield

    for state_after in ("failed", None):
        reports.append(FakeReport())
        adopt_titles(conn, data, reports[-1], NOW, disk=_disk(tmp_path), idle=idle)
        conn.commit()
        if state_after:
            waits = state.get_grab(conn, grab)["state"], store.get_episode(conn, ids[0])["file_id"]
            state.set_grab_state(conn, grab, state_after, NOW)

    assert waits == ("sending", None)
    assert any("no size" in line for line in reports[0].lines)
    # Nothing of the show is wanted, but the next run still looks for it.
    assert store.get_episode(conn, ids[0])["file_id"] is not None


def test_an_adopted_file_that_is_another_shows_of_the_same_name_is_found(conn, roots, tmp_path):
    wrong = "Harbour.Lights.S01E01E02.2024.2160p.NF.WEB-DL.H.265-GRP"
    data = _data(files=[_episode_file(sceneName=wrong)])
    _adopt(conn, data, FakeReport(), NOW)
    store.add_series(conn, tmdb_id=5, title="Harbour Lights (2024)", now=NOW, year=2024)
    file = conn.execute("SELECT * FROM engine_episode_files").fetchone()
    assert file["release_title"] == wrong
    # These tests' library is on no disk, and a file that cannot be seen is not judged.
    conn.execute("UPDATE engine_root_folders SET path = ? WHERE kind = 'anime'", (str(tmp_path),))
    conn.commit()
    path = Path(store.get_title_path(conn, "series", file["series_id"])) / file["relative_path"]
    path.parent.mkdir(parents=True)
    path.write_bytes(b"video")
    namesakes.look_over(conn, read=lambda _path: 2700.0)
    [row] = {r["other_show"] for r in namesakes.files_of_others(conn)}
    assert row == "Harbour Lights (2024)"
