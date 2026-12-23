"""Adopting the arrs' root folders, quality profiles, library settings and blocklist."""

from __future__ import annotations

import json

import pytest

from mediaman.domain.engine import config_store
from mediaman.domain.engine.library import store
from mediaman.domain.engine.migrate import config
from mediaman.platform.db.engine_schema import DEFAULT_PROFILE_NAMES

NOW = "2026-01-01T12:00:00+00:00"


class FakeReport:
    def __init__(self):
        self.counts: dict[tuple[str, str], int] = {}
        self.lines: list[str] = []

    def adopted(self, kind, count=1):
        self.counts[(kind, "adopted")] = self.counts.get((kind, "adopted"), 0) + count

    def skipped(self, kind, count=1):
        self.counts[(kind, "skipped")] = self.counts.get((kind, "skipped"), 0) + count

    def unresolved(self, kind, line):
        self.lines.append(f"{kind}: {line}")

    def said(self, text):
        return any(text in line for line in self.lines)


def _item(quality_id, name, allowed=True):
    return {"quality": {"id": quality_id, "name": name}, "items": [], "allowed": allowed}


def _group(group_id, name, members, allowed=True):
    return {
        "id": group_id,
        "name": name,
        "allowed": allowed,
        "items": [{"quality": {"id": i, "name": n}, "items": []} for i, n in members],
    }


def _sonarr_profile(items, cutoff, name="Any", profile_id=1, **extra):
    return {
        "id": profile_id,
        "name": name,
        "upgradeAllowed": True,
        "cutoff": cutoff,
        "items": items,
        **extra,
    }


# SDTV, HDTV-720p, WEB 720p (a group), Bluray-1080p, Bluray-2160p
_TV_ITEMS = [
    _item(1, "SDTV"),
    _item(4, "HDTV-720p"),
    _group(1001, "WEB 720p", [(5, "WEBRip-720p"), (6, "WEBDL-720p")]),
    _item(7, "Bluray-1080p"),
    _item(19, "Bluray-2160p"),
]


@pytest.fixture
def report():
    return FakeReport()


@pytest.fixture(autouse=True)
def _no_profiles_yet(conn):
    """Without the two a new database starts with: these tests are of what is added."""
    conn.execute("DELETE FROM engine_quality_profiles")
    conn.commit()


def _run(conn, report, **data):
    config.adopt_config(conn, data, report, NOW)


def _only_profile(conn):
    (profile,) = config_store.list_profiles(conn)
    return profile


# --- root folders ---


def test_roots_take_their_kind_from_the_app_and_a_sonarr_root_of_mostly_anime_is_anime(
    conn, report
):
    _run(
        conn,
        report,
        radarr_rootfolders=[{"path": "/movies"}],
        sonarr_rootfolders=[{"path": "/tv"}, {"path": "/anime"}],
        sonarr_series=[
            {"id": 1, "path": "/tv/Plain Show", "seriesType": "standard"},
            {"id": 3, "path": "/tv/Other Show", "seriesType": "standard"},
            {"id": 4, "path": "/tv/Odd Cartoon", "seriesType": "anime"},
            {"id": 2, "path": "/anime/Cartoon Show", "seriesType": "anime"},
        ],
    )
    kinds = {
        r["path"]: r["kind"] for r in conn.execute("SELECT path, kind FROM engine_root_folders")
    }
    assert kinds == {"/movies": "movie", "/tv": "tv", "/anime": "anime"}


def test_a_root_folder_is_adopted_once_however_often_the_run_is_repeated(conn, report):
    data = {"radarr_rootfolders": [{"path": "/movies/"}]}
    _run(conn, report, **data)
    _run(conn, report, **data)
    assert conn.execute("SELECT COUNT(*) FROM engine_root_folders").fetchone()[0] == 1
    assert report.counts[("root folders", "adopted")] == 1
    assert report.counts[("root folders", "skipped")] == 1


def test_a_root_folder_inside_another_is_reported_not_fatal(conn, report):
    _run(conn, report, radarr_rootfolders=[{"path": "/media"}, {"path": "/media/movies"}])
    assert report.said("/media/movies was not added")
    assert conn.execute("SELECT COUNT(*) FROM engine_root_folders").fetchone()[0] == 1


# --- quality profiles ---


def test_a_profile_becomes_lowest_allowed_cutoff_and_highest_allowed(conn, report):
    profile = _sonarr_profile(_TV_ITEMS, cutoff=7)
    _run(conn, report, sonarr_profiles=[profile])
    got = _only_profile(conn)
    assert (got["min_quality"], got["cutoff_quality"], got["max_quality"]) == (
        "SDTV",
        "Bluray-1080p",
        "Bluray-2160p",
    )
    assert got["kind"] == "tv"
    assert got["upgrades_allowed"] == 1
    assert got["dolby_vision_allowed"] == 1


def test_a_disallowed_quality_at_the_edge_does_not_set_the_bounds(conn, report):
    items = [
        _item(1, "SDTV", allowed=False),
        *_TV_ITEMS[1:4],
        _item(19, "Bluray-2160p", allowed=False),
    ]
    _run(conn, report, sonarr_profiles=[_sonarr_profile(items, cutoff=7)])
    got = _only_profile(conn)
    assert (got["min_quality"], got["max_quality"]) == ("HDTV-720p", "Bluray-1080p")


def test_a_group_as_cutoff_means_its_lowest_member(conn, report):
    items = [
        _item(4, "HDTV-720p"),
        _group(1002, "Mixed", [(8, "Bluray-1080p"), (9, "Bluray-720p")]),
        _item(19, "Bluray-2160p"),
    ]
    _run(conn, report, sonarr_profiles=[_sonarr_profile(items, cutoff=1002)])
    assert _only_profile(conn)["cutoff_quality"] == "Bluray-720p"


def test_sonarrs_name_for_a_remux_is_read_as_the_engines(conn, report):
    items = [_item(7, "Bluray-1080p"), _item(30, "Bluray-2160p Remux")]
    _run(conn, report, sonarr_profiles=[_sonarr_profile(items, cutoff=30)])
    got = _only_profile(conn)
    assert (got["cutoff_quality"], got["max_quality"]) == ("Remux-2160p", "Remux-2160p")


def test_a_gap_in_the_allowed_qualities_is_reported_in_plain_words(conn, report):
    items = [
        _item(4, "HDTV-720p"),
        _item(7, "Bluray-1080p", allowed=False),
        _item(19, "Bluray-2160p"),
    ]
    _run(conn, report, sonarr_profiles=[_sonarr_profile(items, cutoff=19)])
    assert report.said("skips")
    assert report.said("Bluray-1080p")
    assert report.said("the engine takes every step in between")


def test_a_profile_with_no_gap_and_its_own_order_unchanged_is_not_flagged(conn, report):
    _run(conn, report, sonarr_profiles=[_sonarr_profile(_TV_ITEMS[:1], cutoff=1)])
    assert report.lines == []


def test_qualities_in_an_order_of_their_own_are_reported(conn, report):
    items = [_item(19, "Bluray-2160p"), _item(1, "SDTV")]
    _run(conn, report, sonarr_profiles=[_sonarr_profile(items, cutoff=19)])
    assert report.said("order of its own")


def test_a_cutoff_outside_the_allowed_range_is_moved_in_and_reported(conn, report):
    items = [_item(1, "SDTV", allowed=False), _item(4, "HDTV-720p"), _item(7, "Bluray-1080p")]
    _run(conn, report, sonarr_profiles=[_sonarr_profile(items, cutoff=1)])
    assert _only_profile(conn)["cutoff_quality"] == "HDTV-720p"


def test_a_profile_that_allows_nothing_the_engine_takes_is_not_adopted(conn, report):
    items = [_item(8, "Raw-HD"), _item(1, "SDTV", allowed=False)]
    _run(conn, report, sonarr_profiles=[_sonarr_profile(items, cutoff=8)])
    assert config_store.list_profiles(conn) == []
    assert report.said("allows no quality the engine can take")


def test_profiles_of_the_same_name_in_both_apps_stay_apart_and_a_rerun_adds_none(conn, report):
    movie = _sonarr_profile([_item(5, "DVD"), _item(7, "Bluray-1080p")], cutoff=7, profile_id=3)
    data = {"sonarr_profiles": [_sonarr_profile(_TV_ITEMS, cutoff=7)], "radarr_profiles": [movie]}
    _run(conn, report, **data)
    _run(conn, report, **data)
    profiles = config_store.list_profiles(conn)
    assert sorted((p["name"], p["kind"]) for p in profiles) == [
        ("Any", "tv"),
        ("Any (movies)", "movie"),
    ]


def test_the_language_comes_from_the_profile_and_its_custom_formats(conn, report):
    profile = _sonarr_profile(
        _TV_ITEMS[:1],
        cutoff=1,
        language={"id": 1, "name": "English"},
        formatItems=[
            {"name": "Original language", "score": 50},
            {"name": "Odd format", "score": 7},
            {"name": "Ignored", "score": 0},
        ],
    )
    _run(conn, report, sonarr_profiles=[profile])
    got = _only_profile(conn)
    assert got["preferred_language"] == "en"
    assert got["prefer_original_language"] == 1
    assert report.said("Odd format")
    assert not report.said("Ignored")


def test_a_language_set_only_by_a_custom_format_is_found(conn, report):
    profile = _sonarr_profile(
        _TV_ITEMS[:1],
        cutoff=1,
        formatItems=[
            {"name": "English audio", "score": 100},
            {"name": "No English", "score": -100},
        ],
    )
    _run(conn, report, sonarr_profiles=[profile])
    assert _only_profile(conn)["preferred_language"] == "en"


# --- library settings ---


def _library(conn, library_id, titles):
    """Tick a Plex library and give it scanned titles: (media_type, tmdb_id, tvdb_id)."""
    ticked = json.loads(
        (
            conn.execute("SELECT value FROM settings WHERE key = 'plex_libraries'").fetchone()
            or ["[]"]
        )[0]
    )
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('plex_libraries', ?, 0, ?)",
        (json.dumps([*ticked, str(library_id)]), NOW),
    )
    for n, (media_type, tmdb_id, tvdb_id) in enumerate(titles):
        conn.execute(
            "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
            " added_at, file_path, file_size_bytes, tmdb_id, tvdb_id)"
            " VALUES (?, 'x', ?, ?, ?, ?, '/x', 1, ?, ?)",
            (
                f"{library_id}-{n}",
                media_type,
                library_id,
                f"rk{library_id}{n}",
                NOW,
                tmdb_id,
                tvdb_id,
            ),
        )
    conn.commit()


def _arr_data():
    movie_profile = _sonarr_profile(
        [_item(5, "DVD"), _item(7, "Bluray-1080p")], cutoff=7, profile_id=3
    )
    return {
        "radarr_rootfolders": [{"path": "/movies"}],
        "sonarr_rootfolders": [{"path": "/tv"}, {"path": "/anime"}],
        "radarr_profiles": [movie_profile],
        "sonarr_profiles": [_sonarr_profile(_TV_ITEMS, cutoff=7, profile_id=1)],
        "radarr_movies": [
            {"id": 10, "tmdbId": 100, "path": "/movies/Film A", "qualityProfileId": 3},
            {"id": 11, "tmdbId": 101, "path": "/movies/Film B", "qualityProfileId": 3},
        ],
        "sonarr_series": [
            {
                "id": 20,
                "tvdbId": 200,
                "path": "/tv/Show A",
                "qualityProfileId": 1,
                "seriesType": "standard",
            },
            {
                "id": 21,
                "tvdbId": 201,
                "path": "/anime/Show B",
                "qualityProfileId": 1,
                "seriesType": "anime",
            },
        ],
    }


def test_a_library_is_linked_to_the_root_and_profile_its_titles_use(conn, report):
    _library(conn, 1, [("movie", 100, None), ("movie", 101, None)])
    _library(conn, 2, [("season", None, 200), ("season", None, 200)])
    _library(conn, 3, [("season", None, 201)])
    _run(conn, report, **_arr_data())
    roots = {r["id"]: r["path"] for r in conn.execute("SELECT id, path FROM engine_root_folders")}
    profiles = {p["id"]: p["kind"] for p in config_store.list_profiles(conn)}
    settings = {s["plex_library_id"]: s for s in config_store.list_library_settings(conn)}
    assert [
        (s["kind"], roots[s["root_folder_id"]], profiles[s["profile_id"]])
        for s in settings.values()
    ] == [
        ("movie", "/movies", "movie"),
        ("tv", "/tv", "tv"),
        ("anime", "/anime", "tv"),
    ]
    assert settings["3"]["series_type_default"] == "anime"
    # Reading Plex later for what the apps lack fetches nothing old.
    assert [s["monitor_new"] for s in settings.values()] == ["none", "future", "future"]
    assert not [line for line in report.lines if line.startswith("library settings")]


def test_a_tvdb_id_is_never_matched_against_another_series_tmdb_id(conn, report):
    data = _arr_data()
    data["sonarr_series"][0]["tmdbId"] = 201  # Show A's TMDB id is Show B's TVDB id
    _library(conn, 3, [("season", None, 201)])
    _run(conn, report, **data)
    (settings,) = config_store.list_library_settings(conn)
    path = conn.execute(
        "SELECT path FROM engine_root_folders WHERE id = ?", (settings["root_folder_id"],)
    ).fetchone()[0]
    assert path == "/anime"


def test_adopt_config_returns_each_apps_profile_map_on_every_run(conn, report):
    data = _arr_data()
    first = config.adopt_config(conn, data, report, NOW)
    again = config.adopt_config(conn, data, report, NOW)
    kinds = {p["id"]: p["kind"] for p in config_store.list_profiles(conn)}
    assert first == again
    assert {app: {k: kinds[v] for k, v in m.items()} for app, m in first.items()} == {
        "sonarr": {1: "tv"},
        "radarr": {3: "movie"},
    }


def test_a_library_whose_profile_was_not_adopted_is_left_unlinked_until_a_later_run(conn, report):
    _library(conn, 1, [("movie", 100, None), ("movie", 101, None)])
    data = _arr_data()
    _run(conn, report, **{**data, "radarr_profiles": []})
    assert config_store.get_library_settings(conn, "1") is None
    assert report.said("Plex library 1 has no quality profile to link to")

    _run(conn, report, **data)

    linked = config_store.get_library_settings(conn, "1")
    assert linked is not None
    assert linked["profile_id"] is not None and linked["root_folder_id"] is not None


def test_a_library_with_titles_the_arrs_do_not_have_is_reported_not_linked(conn, report):
    _library(conn, 1, [("movie", 999, None)])
    _library(conn, 2, [])
    _run(conn, report, **_arr_data())
    assert config_store.list_library_settings(conn) == []
    assert report.said("Plex library 1 has no title that the films app also has")
    assert report.said("Plex library 2 has no scanned titles")


def test_a_library_of_mixed_roots_goes_to_the_one_most_use_and_says_so(conn, report):
    data = _arr_data()
    data["radarr_rootfolders"].append({"path": "/films"})
    data["radarr_movies"].append(
        {"id": 12, "tmdbId": 102, "path": "/films/Film C", "qualityProfileId": 3}
    )
    _library(conn, 1, [("movie", 100, None), ("movie", 101, None), ("movie", 102, None)])
    _run(conn, report, **data)
    (settings,) = config_store.list_library_settings(conn)
    path = conn.execute(
        "SELECT path FROM engine_root_folders WHERE id = ?", (settings["root_folder_id"],)
    ).fetchone()[0]
    assert path == "/movies"
    assert report.said("different root folders")


def test_a_library_already_set_up_is_left_as_the_admin_has_it(conn, report):
    _library(conn, 1, [("movie", 100, None)])
    config_store.set_library_settings(conn, "1", kind="movie", monitor_new="none")
    _run(conn, report, **_arr_data())
    (settings,) = config_store.list_library_settings(conn)
    assert (settings["profile_id"], settings["monitor_new"]) == (None, "none")


def _set_up(conn, library, kind, folder, **more):
    """A library as setup leaves it before any title is in: its folder and the profile new
    libraries of its kind start with."""
    name = DEFAULT_PROFILE_NAMES["movie" if kind == "movie" else "tv"]
    fields = {"min_quality": "WEBDL-1080p", "cutoff_quality": "Bluray-1080p"}
    held = [p["id"] for p in config_store.list_profiles(conn) if p["name"] == name]
    profile = held or [
        config_store.add_profile(
            conn, name=name, kind="movie" if kind == "movie" else "tv", rank=lambda _: 1,
            max_quality="Bluray-1080p", **fields,
        )
    ]  # fmt: skip
    root = store.add_root_folder(conn, kind, folder, NOW)
    config_store.set_library_settings(
        conn,
        str(library),
        kind=kind,
        profile_id=profile[0],
        root_folder_id=root,
        series_type_default="anime" if kind == "anime" else "standard",
        **more,
    )
    conn.commit()


def _linked(conn, library):
    s = config_store.get_library_settings(conn, str(library))
    root = conn.execute(
        "SELECT path FROM engine_root_folders WHERE id = ?", (s["root_folder_id"],)
    ).fetchone()
    profile = config_store.get_profile(conn, s["profile_id"])
    return s["kind"], profile["name"], root and root[0], s["monitor_new"], s["series_type_default"]


def test_a_library_set_up_before_the_move_takes_the_apps_profile_and_keeps_its_own_choices(
    conn, report
):
    _library(conn, 1, [("movie", 100, None), ("movie", 101, None)])
    _library(conn, 2, [("season", None, 200)])
    _set_up(conn, 1, "movie", "/movies", monitor_new="none")
    # The person says anime where Sonarr does not, and gave a folder Sonarr keeps nothing in.
    _set_up(conn, 2, "anime", "/cartoons", monitor_new="future")

    _run(conn, report, **_arr_data())

    assert _linked(conn, 1) == ("movie", "Any (movies)", "/movies", "none", "standard")
    assert _linked(conn, 2) == ("anime", "Any", "/tv", "future", "anime")


def test_a_library_whose_folder_lies_in_the_apps_own_keeps_it_and_takes_the_profile(conn, report):
    data = _arr_data()
    data["radarr_rootfolders"] = [{"path": "/media"}]
    data["radarr_movies"][0]["path"] = "/media/films/Film A"
    _library(conn, 1, [("movie", 100, None)])
    _set_up(conn, 1, "movie", "/media/films")

    _run(conn, report, **data)

    assert _linked(conn, 1)[1:3] == ("Any (movies)", "/media/films")


@pytest.mark.parametrize("held", ["a file", "a title of the app", "a profile of its own"])
def test_a_library_with_something_in_it_or_a_profile_chosen_for_it_is_left_as_it_is(
    conn, report, held
):
    _library(conn, 1, [("movie", 100, None)])
    _set_up(conn, 1, "movie", "/films")
    if held == "a profile of its own":
        own = config_store.add_profile(
            conn, name="Mine", kind="movie", rank=lambda _: 1, min_quality="WEBDL-1080p",
            cutoff_quality="Bluray-1080p", max_quality="Bluray-1080p",
        )  # fmt: skip
        conn.execute("UPDATE engine_library_settings SET profile_id = ?", (own,))
    else:
        film = store.add_movie(conn, tmdb_id=900, title="Film Z", now=NOW, plex_library_id="1")
        if held == "a file":
            store.add_movie_file(conn, film, "z.mkv", NOW, size_bytes=1)
        else:
            conn.execute("INSERT INTO arr_id_map VALUES ('radarr', 'movie', 77, ?)", (film,))
    conn.commit()
    before = _linked(conn, 1)

    _run(conn, report, **_arr_data())

    assert _linked(conn, 1) == before


def test_a_title_only_asked_for_does_not_keep_the_library_from_the_apps_profile(conn, report):
    _library(conn, 1, [("movie", 100, None)])
    _set_up(conn, 1, "movie", "/movies")
    store.add_movie(conn, tmdb_id=900, title="Film Z", now=NOW, plex_library_id="1")
    conn.commit()

    _run(conn, report, **_arr_data())

    assert _linked(conn, 1)[1] == "Any (movies)"


# --- blocklist ---


def _blocklist_data(**extra):
    return {
        "radarr_movies": [{"id": 10, "tmdbId": 100}],
        "sonarr_series": [{"id": 20, "tvdbId": 200}],
        "radarr_blocklist": [
            {
                "movieId": 10,
                "sourceTitle": "Film.A.2020.1080p",
                "publishedDate": "2025-06-01T10:00:00Z",
                "indexer": "Alpha (Prowlarr)",
                "size": 1234,
                "message": "bad par",
                "date": "2025-06-02T10:00:00Z",
            },
            {"movieId": 10, "sourceTitle": "Film.A.2020.720p"},
            {"movieId": 99, "sourceTitle": "Film.Z.2020.720p"},
        ],
        "sonarr_blocklist": [{"seriesId": 20, "sourceTitle": "Show.A.S01.1080p"}],
        **extra,
    }


@pytest.fixture
def titles(conn):
    movie = store.add_movie(conn, tmdb_id=100, title="Film A", now=NOW)
    series = store.add_series(conn, tmdb_id=500, title="Show A", now=NOW, tvdb_id=200)
    conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at) VALUES ('alpha', 'https://a.example', '', ?)",
        (NOW,),
    )
    conn.commit()
    return movie, series


def test_blocklist_entries_land_on_the_titles_found_by_tmdb_and_tvdb_id(conn, report, titles):
    movie, series = titles
    config.adopt_blocklist(conn, _blocklist_data(), report, NOW)
    rows = conn.execute(
        "SELECT kind, title_id, release_title, guid, indexer_id, published_at, size_bytes, reason,"
        " created_at FROM engine_blocklist ORDER BY release_title"
    ).fetchall()
    assert [(r["kind"], r["title_id"], r["release_title"]) for r in rows] == [
        ("movie", movie, "Film.A.2020.1080p"),
        ("movie", movie, "Film.A.2020.720p"),
        ("tv", series, "Show.A.S01.1080p"),
    ]
    first = rows[0]
    assert (first["guid"], first["size_bytes"], first["reason"]) == (None, 1234, "bad par")
    assert first["published_at"] == "2025-06-01T10:00:00Z"
    assert first["created_at"] == "2025-06-02T10:00:00Z"
    assert first["indexer_id"] is not None
    assert rows[1]["created_at"] == NOW


def test_a_blocklist_entry_for_a_title_the_engine_lacks_is_reported(conn, report, titles):
    config.adopt_blocklist(conn, _blocklist_data(), report, NOW)
    assert report.said("Film.Z.2020.720p")
    assert report.counts[("blocklist", "adopted")] == 3


def test_a_blocklist_adopted_twice_holds_each_entry_once(conn, report, titles):
    config.adopt_blocklist(conn, _blocklist_data(), report, NOW)
    config.adopt_blocklist(conn, _blocklist_data(), report, NOW)
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 3
    assert report.counts[("blocklist", "skipped")] == 3
