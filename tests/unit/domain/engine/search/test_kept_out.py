"""The titles still missing because one quality setting keeps their copies out."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine.library import store
from mediaman.domain.engine.search import turned_down

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
ISO = NOW.isoformat()
AIRED = (NOW - timedelta(days=3)).isoformat()
_GB = 1024**3


def _profile(conn, name, kind, **columns) -> int:
    values = {
        "name": name, "kind": kind, "min_quality": "HDTV-720p",
        "cutoff_quality": "WEBDL-1080p", "max_quality": "Bluray-1080p", **columns,
    }  # fmt: skip
    cur = conn.execute(
        f"INSERT INTO engine_quality_profiles ({', '.join(values)})"
        f" VALUES ({', '.join('?' * len(values))})",
        tuple(values.values()),
    )
    return int(cur.lastrowid or 0)


@pytest.fixture
def library(conn):
    """A film library "1" and a show library "2" with the same plain rules."""
    for key, kind in (("1", "movie"), ("2", "tv")):
        conn.execute(
            "INSERT INTO engine_library_settings (plex_library_id, kind, profile_id)"
            " VALUES (?, ?, ?)",
            (key, kind, _profile(conn, f"Example {kind}", kind)),
        )
    return conn


def _film(conn, number=1, **fields) -> int:
    fields.setdefault("plex_library_id", "1")
    return store.add_movie(conn, tmdb_id=number, title=f"Film {number:03}", now=ISO, **fields)


def _show(conn, seasons: dict[int, int], number=900) -> tuple[int, dict[tuple[int, int], int]]:
    """A show with that many aired episodes in each season, and their ids."""
    series = store.add_series(
        conn, tmdb_id=number, title=f"Show {number}", now=ISO, plex_library_id="2"
    )
    episodes = {
        (season, n): store.add_episode(conn, series, season, n, air_date_utc=AIRED)
        for season, count in seasons.items()
        for n in range(1, count + 1)
    }
    return series, episodes


def _kept(conn, title_id, quality, *, kind="movie", place=(-1, -1), name="", size=4 * _GB,
          dv=False, languages='["en"]'):  # fmt: skip
    conn.execute(
        "INSERT INTO turned_down VALUES (?, ?, ?, ?, ?, ?, ?, 100, ?, ?, ?)",
        (kind, title_id, *place, quality, name or f"Example.{quality}-GRP", size, int(dv),
         languages, ISO),
    )  # fmt: skip


def _out(conn):
    conn.commit()
    return turned_down.kept_out(conn, NOW)


@pytest.mark.parametrize(
    ("rule", "columns", "copy"),
    [
        ("hi", {}, {"quality": "Bluray-2160p"}),
        ("lo", {}, {"quality": "SDTV"}),
        ("dv", {"dolby_vision_allowed": 0}, {"quality": "WEBDL-1080p", "dv": True}),
        ("terms", {"refused_terms": '["x265"]'}, {"quality": "WEBDL-1080p", "name": "A.x265-G"}),
        (
            "language",
            {"preferred_language": "en", "refuse_without_preferred": 1},
            {"quality": "WEBDL-1080p", "languages": '["fr"]'},
        ),
        ("small", {"min_mb_per_min": 50}, {"quality": "WEBDL-1080p", "size": _GB}),
        ("big", {"max_mb_per_min": 20}, {"quality": "WEBDL-1080p"}),
    ],
)
def test_a_title_is_told_by_the_rule_that_alone_keeps_its_copy_out(library, rule, columns, copy):
    film = _film(library, profile_id=_profile(library, "Own", "movie", **columns), year=2014)
    _kept(library, film, **copy)

    [item] = _out(library)["items"]

    assert (item["ref"], item["kind"], item["year"], item["what"]) == (
        "tmdb-movie-1",
        "movie",
        2014,
        "",
    )
    assert (item["rule"], item["quality"]) == (rule, copy["quality"])
    assert item["words"] == (["x265"] if rule == "terms" else [])
    assert (item["library"], item["profile_id"] is not None) == (None, True)


def test_a_copy_two_settings_keep_out_makes_no_item(library):
    film = _film(library)
    library.execute("UPDATE engine_quality_profiles SET dolby_vision_allowed = 0")
    _kept(library, film, "Bluray-2160p", dv=True)

    assert _out(library) == {"items": [], "unreadable": 0, "arrived": 0}


def test_the_best_copy_kept_out_names_the_rule(library):
    library.execute("UPDATE engine_quality_profiles SET refused_terms = '[\"x265\"]'")
    film, other = _film(library), _film(library, 2)
    _kept(library, film, "SDTV")
    _kept(library, film, "Remux-2160p")
    _kept(library, other, "SDTV")
    _kept(library, other, "WEBDL-1080p", name="B.x265-G")

    first, second = _out(library)["items"]

    assert (first["rule"], first["quality"], first["library"]) == ("hi", "Remux-2160p", "1")
    assert (second["rule"], second["quality"]) == ("terms", "WEBDL-1080p")


def test_at_one_quality_the_rule_keeping_out_more_copies_wins(library):
    library.execute(
        "UPDATE engine_quality_profiles SET refused_terms = '[\"x265\"]', max_mb_per_min = 50"
    )
    film = _film(library)
    _kept(library, film, "WEBDL-1080p", name="C.x265-G", size=_GB)
    _kept(library, film, "WEBRip-1080p", size=9 * _GB)
    _kept(library, film, "HDTV-720p", size=9 * _GB)

    [item] = _out(library)["items"]

    assert item["rule"] == "big"


def test_unreadable_and_cinema_copies_are_never_items(library):
    unreadable, cinema = _film(library), _film(library, 2)
    _kept(library, unreadable, "Unknown")
    _kept(library, cinema, "CAM")
    _kept(library, cinema, "DVDSCR")

    assert _out(library) == {"items": [], "unreadable": 1, "arrived": 0}


def test_a_title_that_has_arrived_is_a_number_and_one_not_wanted_or_not_out_is_nothing(library):
    arrived, unwanted, coming, later = (_film(library, n) for n in range(1, 5))
    store.add_movie_file(library, arrived, "f.mkv", ISO, quality_name="WEBDL-1080p")
    library.execute("UPDATE engine_movies SET monitored = 0 WHERE id = ?", (unwanted,))
    grab = library.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, origin, release_title, state,"
        " created_at, updated_at, state_since)"
        " VALUES ('g1', 'movie', ?, 'search', 'r', 'downloading', ?, ?, ?)",
        (coming, ISO, ISO, ISO),
    ).lastrowid
    library.execute(
        "INSERT INTO engine_grab_items (grab_id, movie_id, active) VALUES (?, ?, 1)",
        (grab, coming),
    )
    library.execute("UPDATE engine_movies SET release_date = '2026-04-01' WHERE id = ?", (later,))
    for film in (arrived, unwanted, coming, later):
        _kept(library, film, "SDTV")

    assert _out(library) == {"items": [], "unreadable": 0, "arrived": 1}


def test_a_file_in_the_wrong_language_leaves_the_film_missing(library):
    film = _film(library)
    file = store.add_movie_file(library, film, "f.mkv", ISO, quality_name="WEBDL-1080p")
    library.execute(
        "UPDATE engine_movie_files SET other_show_state = 'again' WHERE id = ?", (file,)
    )
    _kept(library, film, "SDTV")

    assert [i["ref"] for i in _out(library)["items"]] == ["tmdb-movie-1"]


@pytest.mark.parametrize(
    ("here", "what"),
    [
        ([], ""),
        ([(1, 1), (1, 2)], "Season 2"),
        ([(1, 1), (1, 2), (2, 1)], "Season 2, episode 2"),
        ([(1, 1), (2, 1)], "2 episodes"),
    ],
)
def test_a_show_says_which_part_of_it_is_missing(library, here, what):
    series, episodes = _show(library, {1: 2, 2: 2})
    for place in here:
        store.add_episode_file(library, episodes[place], f"{place}.mkv", ISO)
    for season in (1, 2):
        _kept(library, series, "SDTV", kind="tv", place=(season, -1))

    [item] = _out(library)["items"]

    assert (item["ref"], item["what"]) == ("tmdb-tv-900", what)


def test_a_copy_of_an_episode_that_is_here_keeps_nothing_out(library):
    series, episodes = _show(library, {1: 2})
    store.add_episode_file(library, episodes[1, 1], "a.mkv", ISO)
    _kept(library, series, "SDTV", kind="tv", place=(1, 1))

    assert _out(library) == {"items": [], "unreadable": 0, "arrived": 1}


def test_an_episode_with_a_copy_the_rules_take_is_left_out_of_what_is_kept_out(library):
    series, _ = _show(library, {1: 2})
    _kept(library, series, "Remux-2160p", kind="tv", place=(1, 1))
    _kept(library, series, "WEBDL-1080p", kind="tv", place=(1, 1))
    _kept(library, series, "Remux-2160p", kind="tv", place=(1, 2))

    [item] = _out(library)["items"]

    assert item["what"] == "Season 1, episode 2"


def test_a_show_with_400_copies_is_one_item(library):
    series, _ = _show(library, {1: 100})
    for number in range(1, 101):
        for quality in ("SDTV", "DVD", "Bluray-2160p", "Remux-2160p"):
            _kept(library, series, quality, kind="tv", place=(1, number))

    [item] = _out(library)["items"]

    assert (item["quality"], item["rule"]) == ("Bluray-2160p", "hi")


@pytest.mark.parametrize("titles", [0, 12, 300])
def test_the_statements_do_not_grow_with_the_titles(library, titles):
    for number in range(1, titles + 1):
        _kept(library, _film(library, number), "SDTV")
    library.commit()
    run: list[str] = []
    library.set_trace_callback(run.append)

    found = turned_down.kept_out(library, NOW)

    library.set_trace_callback(None)
    assert len(found["items"]) == titles
    assert len(run) <= 8
