"""Wanted rules and eviction: evicted media is never fetched again unless a person asks."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.library import store, wanted

NOW = "2026-01-01T12:00:00+00:00"
LATER = "2026-02-01T12:00:00+00:00"


def _ep(tmdb: int, season: int, number: int):
    return {"tmdb_episode_id": tmdb, "season_number": season, "episode_number": number}


def _never(file_row, profile):
    return False


def _always(file_row, profile):
    return True


def _ids(rows):
    return [r["id"] for r in rows]


@pytest.fixture
def series(conn):
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    store.refresh_episodes(conn, sid, [_ep(10, 1, 1), _ep(11, 1, 2), _ep(20, 2, 1)], NOW)
    return sid


def test_an_episode_without_a_file_is_wanted_until_any_monitor_flag_is_off(conn, series):
    assert len(wanted.wanted_episodes(conn, _never)) == 3
    conn.execute("UPDATE engine_seasons SET monitored = 0 WHERE season_number = 2")
    assert len(wanted.wanted_episodes(conn, _never)) == 2
    conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE episode_number = 2")
    assert len(wanted.wanted_episodes(conn, _never)) == 1
    conn.execute("UPDATE engine_series SET monitored = 0")
    assert wanted.wanted_episodes(conn, _never) == []


def test_a_file_is_wanted_only_when_the_caller_says_it_is_below_cutoff(conn, series):
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW, quality_resolution=480)
    assert ep not in _ids(wanted.wanted_episodes(conn, _never))
    assert ep in _ids(wanted.wanted_episodes(conn, _always))


def test_a_file_of_unknown_quality_counts_as_at_cutoff(conn, series):
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    assert ep not in _ids(wanted.wanted_episodes(conn, _always))


def test_the_callable_gets_the_files_profile(conn):
    conn.execute(
        "INSERT INTO engine_quality_profiles (id, name, kind, min_quality, cutoff_quality, max_quality) VALUES (7, 'Example', 'movie', 'a', 'b', 'c')"
    )
    mid = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW, profile_id=7)
    store.add_movie_file(conn, mid, "f.mkv", NOW, quality_resolution=720)
    seen = []
    wanted.wanted_movies(
        conn, lambda f, p: seen.append((f["quality_resolution"], p["id"])) or False
    )
    assert seen == [(720, 7)]


def test_an_evicted_movie_is_not_wanted_even_after_its_file_is_gone(conn):
    mid = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW)
    store.add_movie_file(conn, mid, "f.mkv", NOW, quality_resolution=720)
    wanted.mark_evicted(conn, "movie", mid, None, LATER)
    movie = store.get_movie(conn, mid)
    assert movie["evicted_at"] == LATER and movie["file_id"] is None and not movie["monitored"]
    assert wanted.wanted_movies(conn, _always) == []


def test_evict_then_refresh_is_not_wanted(conn, series):
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW, quality_resolution=720)
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    store.refresh_episodes(
        conn, series, [_ep(10, 1, 1), _ep(11, 1, 2), _ep(12, 1, 3), _ep(20, 2, 1)], LATER
    )
    assert _ids(wanted.wanted_episodes(conn, _always)) == [
        r["id"] for r in store.list_episodes(conn, series) if r["season_number"] == 2
    ]


def test_eviction_unmonitors_and_clears_the_file_link_together(conn, series):
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW, quality_resolution=720)
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    row = store.get_episode(conn, ep)
    assert row["file_id"] is None and row["monitored"] == 0
    season = next(s for s in store.get_seasons(conn, series) if s["season_number"] == 1)
    assert season["evicted_at"] == LATER and season["monitored"] == 0


def test_a_vanished_file_unmonitors_its_episode_and_movie(conn, series):
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW, quality_resolution=720)
    mid = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW)
    store.add_movie_file(conn, mid, "f.mkv", NOW, quality_resolution=720)
    wanted.file_vanished(conn, "episode", ep)
    wanted.file_vanished(conn, "movie", mid)
    assert ep not in _ids(wanted.wanted_episodes(conn, _always))
    assert wanted.wanted_movies(conn, _always) == []


def test_an_evicted_episode_renumbered_into_a_monitored_season_is_still_not_wanted(conn, series):
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    store.refresh_episodes(conn, series, [_ep(10, 2, 5), _ep(11, 1, 2), _ep(20, 2, 1)], LATER)
    moved = next(r for r in store.list_episodes(conn, series) if r["tmdb_episode_id"] == 10)
    assert moved["season_number"] == 2
    assert moved["id"] not in _ids(wanted.wanted_episodes(conn, _always))


def test_only_a_redownload_clears_eviction(conn, series):
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    store.refresh_episodes(conn, series, [_ep(10, 1, 1), _ep(11, 1, 2), _ep(20, 2, 1)], LATER)
    assert len(wanted.wanted_episodes(conn, _never)) == 1
    wanted.redownload(conn, "series", series, 1)
    assert len(wanted.wanted_episodes(conn, _never)) == 3
    assert all(s["evicted_at"] is None for s in store.get_seasons(conn, series))


def test_an_evicted_season_is_not_wanted_even_if_something_re_monitored_it(conn, series):
    conn.execute("UPDATE engine_seasons SET evicted_at = ? WHERE season_number = 1", (NOW,))
    mid = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW)
    conn.execute("UPDATE engine_movies SET evicted_at = ? WHERE id = ?", (NOW, mid))
    assert [r["season_number"] for r in wanted.wanted_episodes(conn, _never)] == [2]
    assert wanted.wanted_movies(conn, _never) == []
