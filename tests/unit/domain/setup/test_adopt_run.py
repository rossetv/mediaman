"""Bringing a Plex library into the engine on first run: suggest, prepare, run."""

from __future__ import annotations

import json
import os

import pytest

from mediaman.domain.engine import config_store
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.metadata.types import EpisodeInfo, MovieInfo, SeasonInfo, SeriesInfo
from mediaman.domain.setup import adopt_run

NOW = "2026-01-01T12:00:00+00:00"


def _choose(conn, *ids):
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
        ("plex_libraries", json.dumps(list(ids)), NOW),
    )
    conn.commit()


def _item(conn, key, library, media_type, path):
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " added_at, file_path, file_size_bytes) VALUES (?, 'x', ?, ?, ?, ?, ?, 1)",
        (key, media_type, library, key, NOW, path),
    )
    conn.commit()


def _movie(title, tmdb, path):
    return {
        "title": title, "year": 2020, "tmdb_id": tmdb, "file_path": path,
        "tracked_files": [{"path": path, "size": 0}],
    }  # fmt: skip


def _season(show, key, number, tmdb, tvdb, path):
    return {
        "show_title": show, "show_rating_key": key, "season_number": number,
        "tmdb_id": tmdb, "tvdb_id": tvdb, "year": 2019,
        "episodes": [{"key": f"{key}e1", "number": 1, "path": path, "air_date": None}],
        "tracked_files": [{"path": path, "size": 0}],
    }  # fmt: skip


def _touch(path):
    """Put a file where Plex says one is, so mediaman finds it on disk."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"x")
    return path


class FakePlex:
    def __init__(self, movies=None, seasons=None, locations=None):
        self.movies = movies or {}
        self.seasons = seasons or {}
        self.locations = locations or {}
        self.listed = []

    def get_libraries(self):
        return [
            {"id": lib, "type": "movie", "title": f"Library {lib}", "folders": folders}
            for lib, folders in self.locations.items()
        ]

    def get_movie_items(self, library_id):
        self.listed.append(library_id)
        return self.movies[library_id]

    def get_show_seasons(self, library_id, *, specials=False):
        self.listed.append(library_id)
        return self.seasons[library_id]


class FakeTmdb:
    def __init__(self, known):
        self._known = known  # tvdb id -> series info

    def find_by_tvdb(self, tvdb_id):
        from mediaman.domain.engine.metadata.tmdb import FindResult

        info = self._known.get(tvdb_id)
        return FindResult(series_tmdb_id=info.tmdb_id if info else None)

    def movie(self, tmdb_id):
        return MovieInfo(tmdb_id=tmdb_id, title="Film", year=2020)

    def series(self, tmdb_id):
        return next(i for i in self._known.values() if i.tmdb_id == tmdb_id)


def _info(tmdb, tvdb, title):
    ep = EpisodeInfo(1, 1, title="One", air_date_utc="2020-01-01", tmdb_episode_id=tmdb * 10 + 1)
    ep2 = EpisodeInfo(1, 2, title="Two", air_date_utc="2020-01-08", tmdb_episode_id=tmdb * 10 + 2)
    return SeriesInfo(tmdb_id=tmdb, title=title, tvdb_id=tvdb, year=2019,
                      seasons=(SeasonInfo(1, (ep, ep2)),))  # fmt: skip


@pytest.fixture
def folders(tmp_path):
    movies = tmp_path / "movies"
    tv = tmp_path / "tv"
    movies.mkdir()
    tv.mkdir()
    return str(movies), str(tv)


# === suggest_libraries ===


def test_suggestions_give_each_scanned_library_its_kind_and_the_folder_plex_lists(conn, folders):
    movies, tv = folders
    _choose(conn, "1", "2")
    # Every film sits in one subfolder: the library's own folder is still the one suggested.
    _item(conn, "m1", 1, "movie", f"{movies}/Action/Film A (2020)/Film.A.mkv")
    _item(conn, "m2", 1, "movie", f"{movies}/Action/Film B (2021)/Film.B.mkv")
    _item(conn, "s1", 2, "season", f"{tv}/Show A/Season 01")
    adopt_run.ensure_scanned(conn, FakePlex(locations={"1": [movies], "2": [f"{tv}/"]}))

    assert adopt_run.suggest_libraries(conn) == [
        {"plex_library": "1", "kind": "movie", "folder": movies, "folder_present": True},
        {"plex_library": "2", "kind": "tv", "folder": tv, "folder_present": True},
    ]


def test_a_library_plex_lists_no_usable_folder_for_suggests_none(conn):
    _choose(conn, "1", "2")
    _item(conn, "m1", 1, "movie", "/nowhere/movies/Film A (2020)/Film.A.mkv")
    _item(conn, "m2", 2, "movie", "/nowhere/more/Film B (2021)/Film.B.mkv")
    adopt_run.ensure_scanned(conn, FakePlex(locations={"1": ["D:\\Films"]}))
    assert [s["folder"] for s in adopt_run.suggest_libraries(conn)] == ["", ""]


def test_plex_must_be_read_while_a_scanned_librarys_folders_are_not_known(conn):
    _choose(conn, "1")
    _item(conn, "m1", 1, "movie", "/nowhere/movies/Film A (2020)/Film.A.mkv")
    assert adopt_run.needs_scan(conn)
    adopt_run.ensure_scanned(conn, FakePlex(locations={"1": ["/nowhere/movies"]}))
    assert not adopt_run.needs_scan(conn)


def test_a_library_not_chosen_or_not_scanned_is_not_suggested(conn):
    _choose(conn, "1", "3")
    _item(conn, "m1", 1, "movie", "/nowhere/a/Film/f.mkv")
    _item(conn, "m2", 2, "movie", "/nowhere/b/Film/f.mkv")
    assert [s["plex_library"] for s in adopt_run.suggest_libraries(conn)] == ["1"]


# === prepare ===


def test_prepare_creates_the_root_folders_and_library_settings(conn, folders):
    movies, tv = folders
    adopt_run.prepare(
        conn,
        [
            {"plex_library": "1", "kind": "movie", "folder": movies},
            {"plex_library": "2", "kind": "anime", "folder": tv},
        ],
    )
    roots = {r["path"]: r["kind"] for r in store.list_root_folders(conn)}
    assert roots == {movies: "movie", tv: "anime"}
    one = config_store.get_library_settings(conn, "1")
    two = config_store.get_library_settings(conn, "2")
    assert (one["kind"], two["kind"], two["series_type_default"]) == ("movie", "anime", "anime")
    assert store.list_root_folders(conn)[0]["id"] == one["root_folder_id"]


@pytest.mark.parametrize(
    "bad",
    [
        {"plex_library": "1", "kind": "music", "folder": "{movies}"},
        {"plex_library": "1", "kind": "movie", "folder": "relative/path"},
        {"plex_library": "1", "kind": "movie", "folder": "/nowhere/at/all"},
        {"plex_library": "", "kind": "movie", "folder": "{movies}"},
    ],
)
def test_prepare_refuses_a_bad_choice_and_writes_nothing(conn, folders, bad):
    movies, tv = folders
    good = {"plex_library": "9", "kind": "tv", "folder": tv}
    bad = {k: v.format(movies=movies) for k, v in bad.items()}
    with pytest.raises(ValueError):
        adopt_run.prepare(conn, [good, bad])
    assert store.list_root_folders(conn) == []
    assert config_store.list_library_settings(conn) == []


def test_prepare_refuses_a_folder_that_overlaps_a_root_and_undoes_the_earlier_choices(
    conn, folders
):
    movies, tv = folders
    import os

    inner = os.path.join(movies, "inner")
    os.mkdir(inner)
    with pytest.raises(ValueError, match="overlaps"):
        adopt_run.prepare(
            conn,
            [
                {"plex_library": "2", "kind": "tv", "folder": tv},
                {"plex_library": "1", "kind": "movie", "folder": movies},
                {"plex_library": "3", "kind": "movie", "folder": inner},
            ],
        )
    assert store.list_root_folders(conn) == []
    assert config_store.list_library_settings(conn) == []


def test_prepare_refuses_a_folder_already_set_up_for_another_kind(conn, folders):
    movies, _ = folders
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": movies}])
    with pytest.raises(ValueError, match="another kind"):
        adopt_run.prepare(conn, [{"plex_library": "2", "kind": "tv", "folder": movies}])


def _profile_of(conn, library):
    profile_id = config_store.get_library_settings(conn, library)["profile_id"]
    return None if profile_id is None else config_store.get_profile(conn, profile_id)["name"]


def test_a_new_library_is_given_the_default_profile_of_its_kind(conn, folders):
    movies, tv = folders
    adopt_run.prepare(
        conn,
        [
            {"plex_library": "1", "kind": "movie", "folder": movies},
            {"plex_library": "2", "kind": "anime", "folder": tv},
        ],
    )
    assert (_profile_of(conn, "1"), _profile_of(conn, "2")) == ("1080p films", "1080p TV")


def test_reading_in_a_new_library_wants_nothing_it_holds_and_nothing_old(conn, folders):
    movies, tv = folders
    _choose(conn, "1", "2")
    _item(conn, "m1", 1, "movie", f"{movies}/Film (2020)/Film.720p.mkv")
    _item(conn, "s1", 2, "season", f"{tv}/Show/Season 01")
    adopt_run.prepare(
        conn,
        [
            {"plex_library": "1", "kind": "movie", "folder": movies},
            {"plex_library": "2", "kind": "tv", "folder": tv},
        ],
    )
    film = _touch(f"{movies}/Film (2020)/Film.2020.720p.WEB-DL-GRP.mkv")
    episode = _touch(f"{tv}/Show/Season 01/Show.S01E01.720p.mkv")
    plex = FakePlex(
        movies={"1": [_movie("Film", 50, film)]},
        seasons={"2": [_season("Show", "k", 1, 7, 70, episode)]},
        locations={"1": [movies], "2": [tv]},
    )

    adopt_run.run(conn, plex, FakeTmdb({70: _info(7, 70, "Show")}), lambda *a: None)

    # Every file counts as below the cutoff, so a film that is followed would be listed.
    assert wanted.wanted_movies(conn, lambda *a: True) == []
    assert [e["episode_number"] for e in wanted.wanted_episodes(conn, lambda *a: True)] == []
    # An episode that airs from now on is still fetched.
    assert [config_store.get_library_settings(conn, lib)["monitor_new"] for lib in "12"] == [
        "none",
        "future",
    ]


def test_a_library_already_set_up_without_a_profile_is_left_without_one(conn, folders):
    movies, _ = folders
    root = store.add_root_folder(conn, "movie", movies, "2026-01-01")
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=root)

    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": movies}])

    assert _profile_of(conn, "1") is None


def test_a_library_changed_to_another_kind_takes_that_kinds_default(conn, folders):
    movies, tv = folders
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": movies}])

    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "tv", "folder": tv}])

    assert _profile_of(conn, "1") == "1080p TV"


def test_a_new_library_has_no_profile_where_the_owner_removed_the_default(conn, folders):
    movies, _ = folders
    conn.execute("DELETE FROM engine_quality_profiles")

    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": movies}])

    assert _profile_of(conn, "1") is None


def test_preparing_again_reuses_the_root_and_keeps_the_librarys_profile(conn, folders):
    movies, _ = folders
    choice = [{"plex_library": "1", "kind": "movie", "folder": movies}]
    adopt_run.prepare(conn, choice)
    config_store.set_library_settings(
        conn, "1", kind="movie", root_folder_id=store.list_root_folders(conn)[0]["id"],
        monitor_new="none",
    )  # fmt: skip
    adopt_run.prepare(conn, choice)
    assert len(store.list_root_folders(conn)) == 1
    assert config_store.get_library_settings(conn, "1")["monitor_new"] == "none"


# === run ===


def test_run_adopts_movies_and_shows_and_reports_progress_and_what_is_wanted(conn, folders):
    movies, tv = folders
    _choose(conn, "1", "2")
    _item(conn, "m1", 1, "movie", f"{movies}/Film (2020)/Film.2020.1080p.BluRay.x264-GRP.mkv")
    _item(conn, "s1", 2, "season", f"{tv}/Show/Season 01")
    adopt_run.prepare(
        conn,
        [
            {"plex_library": "1", "kind": "movie", "folder": movies},
            {"plex_library": "2", "kind": "tv", "folder": tv},
        ],
    )
    film = _touch(f"{movies}/Film (2020)/Film.2020.1080p.BluRay-GRP.mkv")
    episode = _touch(f"{tv}/Show/Season 01/Show.S01E01.mkv")
    plex = FakePlex(
        movies={"1": [_movie("Film", 50, film)]},
        seasons={"2": [_season("Show", "k", 1, 7, 70, episode)]},
        locations={"1": [movies], "2": [tv]},
    )
    seen = []
    summary = adopt_run.run(
        conn, plex, FakeTmdb({70: _info(7, 70, "Show")}), lambda *a: seen.append(a)
    )

    assert (summary["movies"], summary["series"], summary["skipped_total"]) == (1, 1, 0)
    assert summary["wanted"] == 0  # the second episode has no file, but it aired long ago
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 1
    assert seen == [("adopt", 0, 2), ("adopt", 1, 2), ("adopt", 2, 2)]


def test_a_second_reading_does_not_list_what_is_tracked_as_left_out(conn, folders):
    movies, _ = folders
    _choose(conn, "1")
    _item(conn, "m1", 1, "movie", f"{movies}/Film (2020)/Film.mkv")
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": movies}])
    film = _touch(f"{movies}/Film (2020)/Film.2020.1080p.BluRay-GRP.mkv")
    plex = FakePlex(movies={"1": [_movie("Film", 50, film)]}, locations={"1": [movies]})
    adopt_run.run(conn, plex, FakeTmdb({}), lambda *a: None)

    again = adopt_run.run(conn, plex, FakeTmdb({}), lambda *a: None)

    assert (again["skipped"], again["skipped_total"]) == ([], 0)


def test_a_show_without_a_tmdb_match_is_skipped_with_its_reason(conn, folders):
    _, tv = folders
    _choose(conn, "2")
    _item(conn, "s1", 2, "season", f"{tv}/Show/Season 01")
    adopt_run.prepare(conn, [{"plex_library": "2", "kind": "tv", "folder": tv}])
    plex = FakePlex(seasons={"2": [_season("Show", "k", 1, None, 70, f"{tv}/Show/S01E01.mkv")]})

    summary = adopt_run.run(conn, plex, FakeTmdb({}), lambda *a: None)

    assert summary["series"] == 0
    assert [s["title"] for s in summary["skipped"]] == ["Show"] and summary["skipped"][0]["reason"]


def test_the_skipped_list_is_capped_but_counted(conn, folders):
    movies, _ = folders
    _choose(conn, "1")
    _item(conn, "m", 1, "movie", f"{movies}/A/a.mkv")
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": movies}])
    many = [
        _movie(f"Film {n}", None, f"{movies}/F{n}/f.mkv")
        for n in range(adopt_run.SKIPPED_LISTED + 7)
    ]

    summary = adopt_run.run(conn, FakePlex(movies={"1": many}), None, lambda *a: None)

    assert len(summary["skipped"]) == adopt_run.SKIPPED_LISTED
    assert summary["skipped_total"] == adopt_run.SKIPPED_LISTED + 7


def test_a_film_with_several_unusable_files_is_one_owed_library(conn, folders):
    movies, _ = folders
    _choose(conn, "1")
    _item(conn, "m", 1, "movie", f"{movies}/A/a.mkv")
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": movies}])
    film = _movie("Film", 50, f"{movies}/Film (2020)/one.mkv")  # none of its files is on disk
    film["tracked_files"].append({"path": f"{movies}/Film (2020)/two.mkv", "size": 900})

    summary = adopt_run.run(conn, FakePlex(movies={"1": [film]}), None, lambda *a: None)

    assert (summary["movies"], summary["skipped_total"], summary["owed_total"]) == (0, 0, 1)
    assert summary["partial_total"] == 0


def test_a_film_that_came_across_without_some_files_is_listed_apart_not_as_skipped(conn, folders):
    movies, _ = folders
    _choose(conn, "1")
    _item(conn, "m", 1, "movie", f"{movies}/A/a.mkv")
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": movies}])
    film = _movie("Film", 50, _touch(f"{movies}/Film (2020)/Film.mkv"))
    film["tracked_files"].append({"path": "/elsewhere/Film (2020)/Film.mkv", "size": 900})

    summary = adopt_run.run(conn, FakePlex(movies={"1": [film]}), None, lambda *a: None)

    assert (summary["movies"], summary["skipped_total"]) == (1, 0)
    assert summary["partial_total"] == 1
    assert summary["partial"] == [
        {"title": "Film", "reason": "1 file was left out (file is outside the root folder)"}
    ]


def test_plex_folders_unlike_the_chosen_root_are_mapped_so_their_files_are_adopted(conn, tmp_path):
    local = tmp_path / "films"
    _touch(f"{local}/Film (2020)/Film.2020.720p.WEB-DL.mkv")
    _choose(conn, "1")
    _item(conn, "m1", 1, "movie", "/plexside/films/Film (2020)/Film.mkv")
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": str(local)}])
    plex = FakePlex(
        movies={"1": [_movie("Film", 50, "/plexside/films/Film (2020)/Film.2020.720p.WEB-DL.mkv")]},
        locations={"1": ["/plexside/films"]},
    )

    summary = adopt_run.run(conn, plex, None, lambda *a: None)

    assert summary["movies"] == 1
    path = conn.execute("SELECT path FROM engine_movies").fetchone()[0]
    assert path == "Film (2020)"


def test_a_library_whose_titles_share_a_subfolder_maps_from_plexs_own_folder(conn, tmp_path):
    local = tmp_path / "films"
    names = ("Action/Film (2020)/Film.mkv", "Action/Other (2021)/Other.mkv")
    for name in names:
        _touch(f"{local}/{name}")
        _item(conn, name, 1, "movie", f"/plexside/films/{name}")
    _choose(conn, "1")
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": str(local)}])
    plex = FakePlex(
        movies={"1": [_movie("Film", 50, f"/plexside/films/{names[0]}"),
                      _movie("Other", 51, f"/plexside/films/{names[1]}")]},
        locations={"1": ["/plexside/films"]},
    )  # fmt: skip

    summary = adopt_run.run(conn, plex, None, lambda *a: None)

    assert (summary["movies"], summary["skipped_total"]) == (2, 0)
    rows = conn.execute("SELECT id, file_id FROM engine_movies ORDER BY tmdb_id").fetchall()
    on_disk = [
        os.path.join(
            store.get_title_path(conn, "movie", r["id"]),
            store.get_movie_file(conn, r["file_id"])["relative_path"],
        )
        for r in rows
    ]
    assert on_disk == [f"{local}/{name}" for name in names]


def test_a_show_in_a_subfolder_of_the_library_keeps_its_own_folder_for_later_downloads(
    conn, tmp_path
):
    local = tmp_path / "tv"
    name = "Drama/Show (2019)/Season 01/Show.S01E01.mkv"
    _touch(f"{local}/{name}")
    _choose(conn, "2")
    _item(conn, "s1", 2, "season", "/plexside/tv/Drama/Show (2019)/Season 01")
    adopt_run.prepare(conn, [{"plex_library": "2", "kind": "tv", "folder": str(local)}])
    plex = FakePlex(
        seasons={"2": [_season("Show", "k", 1, 7, 70, f"/plexside/tv/{name}")]},
        locations={"2": ["/plexside/tv"]},
    )

    summary = adopt_run.run(conn, plex, FakeTmdb({70: _info(7, 70, "Show")}), lambda *a: None)

    assert summary["series"] == 1
    (series,) = conn.execute("SELECT id FROM engine_series").fetchall()
    folder = store.get_title_path(conn, "series", series["id"])
    assert folder == f"{local}/Drama/Show (2019)"
    (held,) = conn.execute(
        "SELECT f.relative_path FROM engine_episode_files f"
        " JOIN engine_episodes e ON e.file_id = f.id WHERE e.series_id = ?",
        (series["id"],),
    ).fetchall()
    # The season folder sits right under the show's, where a new episode of it is put.
    assert held[0] == "Season 01/Show.S01E01.mkv"
    assert os.path.isfile(os.path.join(folder, held[0]))


def test_a_title_whose_mapped_file_is_not_on_disk_is_not_added_and_says_where_it_would_be(
    conn, tmp_path
):
    local = tmp_path / "films"
    local.mkdir()
    _choose(conn, "1")
    _item(conn, "m1", 1, "movie", "/plexside/films/Film (2020)/Film.mkv")
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": str(local)}])
    plex = FakePlex(
        movies={"1": [_movie("Film", 50, "/plexside/films/Film (2020)/Film.mkv")]},
        locations={"1": ["/plexside/films"]},
    )

    summary = adopt_run.run(conn, plex, None, lambda *a: None)

    assert summary["movies"] == 0
    assert f"file is not on disk at {local}/Film (2020)/Film.mkv" in summary["owed"][0]["reason"]
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0


def test_of_several_plex_folders_only_the_one_named_like_the_root_is_mapped(conn, tmp_path):
    local = tmp_path / "films"
    _touch(f"{local}/Film (2020)/Film.mkv")
    _touch(f"{local}/Other (2021)/Other.mkv")
    _choose(conn, "1")
    _item(conn, "m1", 1, "movie", "/plexside/films/Film (2020)/Film.mkv")
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": str(local)}])
    plex = FakePlex(
        movies={"1": [_movie("Film", 50, "/plexside/films/Film (2020)/Film.mkv"),
                      _movie("Other", 51, "/plexside/more/Other (2021)/Other.mkv")]},
        locations={"1": ["/plexside/more", "/plexside/films"]},
    )  # fmt: skip

    summary = adopt_run.run(conn, plex, None, lambda *a: None)

    # The other folder's film is not put onto the root's file of the same name.
    assert summary["movies"] == 1
    assert conn.execute("SELECT tmdb_id FROM engine_movies").fetchone()[0] == 50


def test_a_failing_library_is_owed_by_its_name_and_the_others_still_run(conn, folders):
    movies, tv = folders
    _choose(conn, "1", "2")
    _item(conn, "m1", 1, "movie", f"{movies}/A/a.mkv")
    _item(conn, "s1", 2, "season", f"{tv}/S/Season 01")
    adopt_run.prepare(
        conn,
        [
            {"plex_library": "1", "kind": "movie", "folder": movies},
            {"plex_library": "2", "kind": "tv", "folder": tv},
        ],
    )

    class Flaky(FakePlex):
        def get_movie_items(self, library_id):
            raise ConnectionError("down")

    episode = _touch(f"{tv}/Show/S01E01.mkv")
    plex = Flaky(
        locations={"1": [movies], "2": [tv]},
        seasons={"2": [_season("Show", "k", 1, 7, 70, episode)]},
    )
    summary = adopt_run.run(conn, plex, FakeTmdb({70: _info(7, 70, "Show")}), lambda *a: None)

    assert summary["series"] == 1
    assert [o["title"] for o in summary["owed"]] == ["Library 1"]


def test_run_does_not_scan_when_the_libraries_already_have_items(conn, folders, monkeypatch):
    movies, _ = folders
    _choose(conn, "1")
    _item(conn, "m", 1, "movie", f"{movies}/A/a.mkv")
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": movies}])
    monkeypatch.setattr(
        "mediaman.domain.library.scanner.engine.ScanEngine",
        lambda **kw: pytest.fail("scanned without need"),
    )
    adopt_run.run(conn, FakePlex(movies={"1": []}), None, lambda *a: None)


def test_run_scans_first_when_a_chosen_library_has_no_items(conn, folders, monkeypatch):
    movies, _ = folders
    _choose(conn, "1")
    calls = []

    class Plex(FakePlex):
        def get_libraries(self):
            return [{"id": "1", "type": "movie", "title": "Films"}]

    class FakeScan:
        def __init__(self, **kw):
            calls.append(kw)
            self.conn = kw["conn"]

        def sync_library(self):
            _item(self.conn, "m", 1, "movie", f"{movies}/A/a.mkv")
            return {}

    monkeypatch.setattr("mediaman.domain.library.scanner.engine.ScanEngine", FakeScan)
    seen = []
    adopt_run.ensure_scanned(conn, Plex(), lambda *a: seen.append(a))

    assert calls[0]["library_ids"] == ["1"] and calls[0]["library_types"] == {"1": "movie"}
    assert [s["plex_library"] for s in adopt_run.suggest_libraries(conn)] == ["1"]
    assert seen == [("sync", 0, 1), ("sync", 1, 1)]


# === choices, sync and progress edge cases ===


def _tv_profile(conn):
    from mediaman.domain.engine.release import quality

    tiers = quality.ladder("tv")
    names = {q.name: i for i, tier in enumerate(tiers) for q in tier}
    return config_store.add_profile(
        conn, name="tv profile", kind="tv", min_quality=tiers[1][0].name,
        cutoff_quality=tiers[1][0].name, max_quality=tiers[-1][0].name, rank=names.get,
    )  # fmt: skip


@pytest.mark.parametrize("bad", [None, "movies", ["1"], 7])
def test_a_choice_that_is_not_an_object_is_refused_in_words(conn, bad):
    with pytest.raises(ValueError, match="Each choice"):
        adopt_run.prepare(conn, [bad])


@pytest.mark.parametrize(
    ("before", "after", "series_type"), [("tv", "anime", "anime"), ("anime", "tv", "standard")]
)
def test_switching_between_tv_and_anime_keeps_the_profile_and_resets_the_series_type(
    conn, folders, before, after, series_type
):
    _, tv = folders
    adopt_run.prepare(conn, [{"plex_library": "2", "kind": before, "folder": tv}])
    profile = _tv_profile(conn)
    root = config_store.get_library_settings(conn, "2")["root_folder_id"]
    config_store.set_library_settings(
        conn, "2", kind=before, root_folder_id=root, profile_id=profile,
        series_type_default="anime" if before == "anime" else "standard",
    )  # fmt: skip

    adopt_run.prepare(conn, [{"plex_library": "2", "kind": after, "folder": tv}])

    now = config_store.get_library_settings(conn, "2")
    assert (now["kind"], now["series_type_default"], now["profile_id"]) == (
        after, series_type, profile,
    )  # fmt: skip


def test_preparing_with_the_same_kind_keeps_the_series_type_chosen_for_it(conn, folders):
    _, tv = folders
    adopt_run.prepare(conn, [{"plex_library": "2", "kind": "tv", "folder": tv}])
    root = config_store.get_library_settings(conn, "2")["root_folder_id"]
    config_store.set_library_settings(
        conn, "2", kind="tv", root_folder_id=root, series_type_default="anime"
    )
    adopt_run.prepare(conn, [{"plex_library": "2", "kind": "tv", "folder": tv}])
    assert config_store.get_library_settings(conn, "2")["series_type_default"] == "anime"


def test_wanted_leaves_out_episodes_that_have_not_aired(conn, folders):
    _, tv = folders
    _choose(conn, "2")
    _item(conn, "s1", 2, "season", f"{tv}/Show/Season 01")
    adopt_run.prepare(conn, [{"plex_library": "2", "kind": "tv", "folder": tv}])
    # A library that follows everything, so an aired episode with no file is wanted.
    conn.execute("UPDATE engine_library_settings SET monitor_new = 'all'")
    conn.commit()
    episode = _touch(f"{tv}/Show/S01E01.mkv")
    plex = FakePlex(seasons={"2": [_season("Show", "k", 1, 7, 70, episode)]})
    adopt_run.run(conn, plex, FakeTmdb({70: _info(7, 70, "Show")}), lambda *a: None)
    # One episode has a file; the other is monitored, has none and has not aired yet.
    conn.execute("UPDATE engine_episodes SET air_date_utc = '2999-01-01' WHERE file_id IS NULL")
    conn.commit()

    assert adopt_run._count_wanted(conn) == 0
    conn.execute("UPDATE engine_episodes SET air_date_utc = '2020-01-01' WHERE file_id IS NULL")
    conn.commit()
    assert adopt_run._count_wanted(conn) == 1
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE file_id IS NULL")
    conn.commit()
    assert adopt_run._count_wanted(conn) == 0  # held for review: nothing searches for it


class _SyncPlex(FakePlex):
    def get_libraries(self):
        return [{"id": "1", "type": "movie", "title": "Films"}]


def test_a_library_empty_in_plex_is_synced_once_not_on_every_run(conn, monkeypatch):
    _choose(conn, "1")
    syncs = []

    class EmptyScan:
        def __init__(self, **kw):
            pass

        def sync_library(self):
            syncs.append(1)
            return {}

    monkeypatch.setattr("mediaman.domain.library.scanner.engine.ScanEngine", EmptyScan)

    adopt_run.ensure_scanned(conn, _SyncPlex())
    adopt_run.ensure_scanned(conn, _SyncPlex())

    assert syncs == [1]


def test_a_sync_that_another_run_finished_while_this_one_waited_is_not_done_again(
    conn, folders, monkeypatch
):
    movies, _ = folders
    _choose(conn, "1")

    class OtherRunSyncs:
        def __enter__(self):
            _item(conn, "m", 1, "movie", f"{movies}/A/a.mkv")

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr("mediaman.domain.eviction.run.PASS_LOCK", OtherRunSyncs())
    monkeypatch.setattr(
        "mediaman.domain.library.scanner.engine.ScanEngine",
        lambda **kw: pytest.fail("synced again after the other run's sync"),
    )

    adopt_run.ensure_scanned(conn, _SyncPlex())


def test_a_library_with_no_root_folder_counts_as_done_in_progress(conn, folders):
    movies, _ = folders
    _choose(conn, "1", "2")
    _item(conn, "m", 1, "movie", f"{movies}/A/a.mkv")
    _item(conn, "s", 2, "season", "/nowhere/Show/Season 01")
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": movies}])
    config_store.set_library_settings(conn, "2", kind="tv")  # no root folder
    seen = []

    adopt_run.run(conn, FakePlex(movies={"1": []}), None, lambda *a: seen.append(a))

    assert seen == [("adopt", 1, 2), ("adopt", 2, 2)]


class _Asked(Exception):
    pass


def test_a_stop_asked_before_the_next_library_ends_the_run_and_that_library_is_never_listed(
    conn, folders
):
    movies, tv = folders
    _choose(conn, "1", "2")
    _item(conn, "m1", 1, "movie", f"{movies}/A/a.mkv")
    _item(conn, "s1", 2, "season", f"{tv}/S/Season 01")
    adopt_run.prepare(
        conn,
        [
            {"plex_library": "1", "kind": "movie", "folder": movies},
            {"plex_library": "2", "kind": "tv", "folder": tv},
        ],
    )
    plex = FakePlex(movies={"1": []}, seasons={"2": []})
    asked = []

    def progress(phase, done, total):
        # Raises once only, so the run cannot lean on a later progress call to stop.
        if (phase, done) == ("adopt", 1) and not asked:
            asked.append(1)
            raise _Asked

    with pytest.raises(_Asked):
        adopt_run.run(conn, plex, None, progress)

    assert plex.listed == ["1"]
