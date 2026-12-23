"""Wanted rules and eviction: evicted media is never fetched again unless a person asks."""

from __future__ import annotations

import sqlite3

import pytest

from mediaman.domain.engine import state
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
    ep_file = store.add_episode_file(conn, ep, "a.mkv", NOW, quality_resolution=720)
    mid = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW)
    movie_file = store.add_movie_file(conn, mid, "f.mkv", NOW, quality_resolution=720)
    wanted.file_vanished(conn, "episode", ep_file)
    wanted.file_vanished(conn, "movie", movie_file)
    assert ep not in _ids(wanted.wanted_episodes(conn, _always))
    assert wanted.wanted_movies(conn, _always) == []


def test_a_late_vanish_notice_for_a_replaced_file_keeps_the_new_file(conn, series):
    mid = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW)
    old = store.add_movie_file(conn, mid, "old.mkv", NOW, quality_resolution=720)
    new = store.add_movie_file(conn, mid, "new.mkv", LATER, quality_resolution=2160)
    wanted.file_vanished(conn, "movie", old)
    movie = store.get_movie(conn, mid)
    assert (movie["file_id"], movie["monitored"]) == (new, 1)
    ep = store.list_episodes(conn, series)[0]["id"]
    old_ep = store.add_episode_file(conn, ep, "old.mkv", NOW, quality_resolution=720)
    new_ep = store.add_episode_file(conn, ep, "new.mkv", LATER, quality_resolution=2160)
    wanted.file_vanished(conn, "episode", old_ep)
    row = store.get_episode(conn, ep)
    assert (row["file_id"], row["monitored"]) == (new_ep, 1)


def test_an_evicted_episode_renumbered_into_a_monitored_season_is_still_not_wanted(conn, series):
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    store.refresh_episodes(conn, series, [_ep(10, 2, 5), _ep(11, 1, 2), _ep(20, 2, 1)], LATER)
    moved = next(r for r in store.list_episodes(conn, series) if r["tmdb_episode_id"] == 10)
    assert moved["season_number"] == 2
    assert moved["id"] not in _ids(wanted.wanted_episodes(conn, _always))


def test_only_a_redownload_clears_eviction(conn, series):
    wanted.mark_evicted(conn, "series", series, 1, LATER, audit_id=42)
    store.refresh_episodes(conn, series, [_ep(10, 1, 1), _ep(11, 1, 2), _ep(20, 2, 1)], LATER)
    assert len(wanted.wanted_episodes(conn, _never)) == 1
    wanted.redownload(conn, "series", series, 1, now=LATER)
    assert len(wanted.wanted_episodes(conn, _never)) == 3
    seasons = store.get_seasons(conn, series)
    assert all(s["evicted_at"] is None and s["evicted_by_audit_id"] is None for s in seasons)


def test_an_eviction_records_its_audit_entry(conn, series):
    mid = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW)
    wanted.mark_evicted(conn, "series", series, 1, LATER, audit_id=42)
    wanted.mark_evicted(conn, "movie", mid, None, LATER, audit_id=43)
    season = next(s for s in store.get_seasons(conn, series) if s["season_number"] == 1)
    assert season["evicted_by_audit_id"] == 42
    assert store.get_movie(conn, mid)["evicted_by_audit_id"] == 43


def test_a_redownload_monitors_the_series_again_with_that_season_alone(conn, series):
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    conn.execute("UPDATE engine_series SET monitored = 0")
    conn.commit()
    wanted.redownload(conn, "series", series, 1, now=LATER)
    assert [r["season_number"] for r in wanted.wanted_episodes(conn, _never)] == [1, 1]


def test_a_redownload_of_a_season_that_does_not_exist_is_refused(conn, series):
    with pytest.raises(LookupError):
        wanted.redownload(conn, "series", series, 7, now=LATER)
    with pytest.raises(LookupError):
        wanted.redownload(conn, "movie", 999, now=LATER)


def test_a_redownload_searches_a_given_up_season_again(conn, series):
    for _ in range(state.FAILURE_CAP):
        state.record_failure(conn, "tv", series, NOW, season_number=1)
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    wanted.redownload(conn, "series", series, 1, now=LATER)
    row = conn.execute(
        "SELECT failures, gave_up_at FROM engine_wanted_attempts WHERE season_number = 1"
    ).fetchone()
    assert (row["failures"], row["gave_up_at"]) == (0, None)


def test_a_redownload_leaves_episodes_the_source_dropped_unmonitored(conn, series):
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    store.refresh_episodes(conn, series, [_ep(11, 1, 2), _ep(20, 2, 1)], LATER)
    wanted.redownload(conn, "series", series, 1, now=LATER)
    gone = next(r for r in store.list_episodes(conn, series) if r["tmdb_episode_id"] == 10)
    assert gone["monitored"] == 0


@pytest.mark.parametrize("want_again", ["redownload", "want"])
def test_asking_again_wants_an_unlisted_episode_of_a_show_with_its_own_numbers(
    conn, series, want_again
):
    conn.execute("UPDATE engine_series SET numbering_source = 'frozen'")
    conn.commit()
    had = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, had, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(11, 1, 2), _ep(20, 2, 1)], LATER)
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    assert had not in _ids(wanted.wanted_episodes(conn, _never))
    if want_again == "redownload":
        wanted.redownload(conn, "series", series, 1, now=LATER)
    else:
        conn.execute("UPDATE engine_seasons SET evicted_at = NULL")
        conn.commit()
        wanted.want(conn, "series", series, [1])
    assert had in _ids(wanted.wanted_episodes(conn, _never))


def test_a_redownload_monitors_a_dropped_episode_a_person_kept(conn, series):
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    store.refresh_episodes(conn, series, [_ep(11, 1, 2), _ep(20, 2, 1)], LATER)
    kept = next(r for r in store.list_episodes(conn, series) if r["tmdb_episode_id"] == 10)
    conn.execute("UPDATE engine_episodes SET numbering_settled = 1 WHERE id = ?", (kept["id"],))
    conn.commit()
    wanted.redownload(conn, "series", series, 1, now=LATER)
    assert kept["id"] in _ids(wanted.wanted_episodes(conn, _never))


def test_an_eviction_reports_the_active_grabs_it_touches(conn, series):
    s1, s1e2, s2 = (r["id"] for r in store.list_episodes(conn, series))
    mid = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW)
    g1 = _grab(conn, "t1", episode_ids=[s1])
    _grab(conn, "t2", episode_ids=[s2])
    done = _grab(conn, "t3", episode_ids=[s1e2])
    state.set_grab_state(conn, done, "failed", NOW)
    gm = _grab(conn, "t4", kind="movie", movie_id=mid)
    assert wanted.mark_evicted(conn, "series", series, 1, LATER) == [g1]
    assert wanted.mark_evicted(conn, "movie", mid, None, LATER) == [gm]


def _grab(conn, tracking_id, kind="tv", **items):
    return state.begin_grab(
        conn, tracking_id=tracking_id, kind=kind, title_id=1, release_title="Example.Release",
        origin="press", now=NOW, **items,
    )  # fmt: skip


def test_an_evicted_season_is_not_wanted_even_if_something_re_monitored_it(conn, series):
    conn.execute("UPDATE engine_seasons SET evicted_at = ? WHERE season_number = 1", (NOW,))
    mid = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW)
    conn.execute("UPDATE engine_movies SET evicted_at = ? WHERE id = ?", (NOW, mid))
    assert [r["season_number"] for r in wanted.wanted_episodes(conn, _never)] == [2]
    assert wanted.wanted_movies(conn, _never) == []


# === The profile below_cutoff is judged against ===


def _profile(conn, pid, **cols):
    conn.execute(
        "INSERT INTO engine_quality_profiles (id, name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES (?, ?, 'tv', 'a', 'b', 'c')",
        (pid, f"Example {pid}"),
    )
    if cols:
        sets = ", ".join(f"{k} = ?" for k in cols)
        conn.execute(
            f"UPDATE engine_quality_profiles SET {sets} WHERE id = ?", (*cols.values(), pid)
        )
    conn.commit()


def _profiles_seen(conn, which):
    seen = []
    fetch = wanted.wanted_episodes if which == "tv" else wanted.wanted_movies
    fetch(conn, lambda f, p: seen.append(None if p is None else dict(p)) or False)
    return seen


def test_a_title_without_a_profile_is_judged_by_its_librarys(conn):
    _profile(conn, 3)
    conn.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, profile_id) VALUES ('L1', 'tv', 3)"
    )
    conn.commit()
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW, plex_library_id="L1")
    store.refresh_episodes(conn, sid, [_ep(10, 1, 1)], NOW)
    store.add_episode_file(
        conn, store.list_episodes(conn, sid)[0]["id"], "a.mkv", NOW, quality_resolution=480
    )
    mid = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW, plex_library_id="L1")
    store.add_movie_file(conn, mid, "f.mkv", NOW, quality_resolution=480)
    assert [p["id"] for p in _profiles_seen(conn, "tv")] == [3]
    assert [p["id"] for p in _profiles_seen(conn, "movie")] == [3]


def test_a_title_with_no_profile_anywhere_is_judged_with_none(conn):
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW, plex_library_id="L9")
    store.refresh_episodes(conn, sid, [_ep(10, 1, 1)], NOW)
    store.add_episode_file(
        conn, store.list_episodes(conn, sid)[0]["id"], "a.mkv", NOW, quality_resolution=480
    )
    assert _profiles_seen(conn, "tv") == [None]


def test_a_titles_overrides_apply_on_top_of_its_profile(conn):
    _profile(conn, 3, upgrades_allowed=1)
    _profile(conn, 4)
    conn.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, profile_id) VALUES ('L1', 'tv', 4)"
    )
    conn.commit()
    overrides = '{"cutoff_quality": "c", "upgrades_allowed": false, "refused_terms": ["cam"]}'
    sid = store.add_series(
        conn, tmdb_id=1, title="Example Show", now=NOW, profile_id=3, profile_overrides=overrides,
        plex_library_id="L1",
    )  # fmt: skip
    store.refresh_episodes(conn, sid, [_ep(10, 1, 1)], NOW)
    store.add_episode_file(
        conn, store.list_episodes(conn, sid)[0]["id"], "a.mkv", NOW, quality_resolution=480
    )
    (seen,) = _profiles_seen(conn, "tv")
    assert (seen["id"], seen["cutoff_quality"], seen["min_quality"]) == (3, "c", "a")
    assert (seen["upgrades_allowed"], seen["refused_terms"]) == (0, '["cam"]')


def test_the_wanted_lists_take_the_same_queries_for_one_title_or_many(conn):
    _profile(conn, 3)

    def queries(n):
        sid = store.add_series(conn, tmdb_id=100 + n, title="Example", now=NOW, profile_id=3)
        store.refresh_episodes(conn, sid, [_ep(1000 * n + i, 1, i) for i in range(1, n + 1)], NOW)
        for row in store.list_episodes(conn, sid):
            store.add_episode_file(
                conn, row["id"], f"e{row['id']}.mkv", NOW, quality_resolution=480
            )
        mid = store.add_movie(conn, tmdb_id=500 + n, title="Example", now=NOW, profile_id=3)
        store.add_movie_file(conn, mid, "f.mkv", NOW, quality_resolution=480)
        statements = []
        conn.set_trace_callback(statements.append)
        try:
            wanted.wanted_episodes(conn, _always)
            wanted.wanted_movies(conn, _always)
        finally:
            conn.set_trace_callback(None)
        return len(statements)

    assert queries(1) == queries(4)


# === Intent first ===

_WRITES = {
    "mark_evicted": lambda c, s: wanted.mark_evicted(c, "series", s, 1, LATER),
    "file_vanished": lambda c, s: wanted.file_vanished(c, "episode", 1),
    "redownload": lambda c, s: wanted.redownload(c, "series", s, 1, now=LATER),
    "set_episodes_wanted": lambda c, s: wanted.set_episodes_wanted(c, s, [(1, 1)], True),
}


@pytest.mark.parametrize("name", sorted(_WRITES))
def test_a_wanted_write_refuses_to_join_a_transaction_the_caller_has_open(conn, series, name):
    conn.execute("UPDATE engine_series SET title = 'Renamed'")
    with pytest.raises(state.OpenTransactionError):
        _WRITES[name](conn, series)
    conn.rollback()


def test_an_eviction_is_on_disk_for_another_connection_when_it_returns(conn, series, db_path):
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    other = sqlite3.connect(db_path)
    try:
        row = other.execute(
            "SELECT evicted_at FROM engine_seasons WHERE series_id = ? AND season_number = 1",
            (series,),
        ).fetchone()
        assert row == (LATER,)
    finally:
        other.close()


def test_a_flagged_episode_is_not_wanted_and_one_a_show_numbers_itself_is(conn, series):
    conn.execute("UPDATE engine_series SET numbering_source = 'frozen'")
    first, second, third = _ids(store.list_episodes(conn, series))
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE id = ?", (first,))
    conn.execute("UPDATE engine_episodes SET gone_from_source_at = ? WHERE id = ?", (NOW, second))
    assert _ids(wanted.wanted_episodes(conn, _always)) == [second, third]


def test_evicting_a_missing_title_raises_lookup_error(conn):
    with pytest.raises(LookupError):
        wanted.mark_evicted(conn, "movie", 99, None, NOW)
    with pytest.raises(LookupError):
        wanted.mark_evicted(conn, "series", 99, 1, NOW)


def _season(conn, series, number):
    return next(s for s in store.get_seasons(conn, series) if s["season_number"] == number)


def _monitored(conn, series, season):
    return [
        e["monitored"] for e in store.list_episodes(conn, series) if e["season_number"] == season
    ]


def _grab_for(conn, series, season, tracking="t1"):
    ids = [e["id"] for e in store.list_episodes(conn, series) if e["season_number"] == season]
    return state.begin_grab(
        conn, tracking_id=tracking, kind="tv", title_id=series, release_title="r",
        origin="press", now=NOW, episode_ids=ids,
    )  # fmt: skip


def test_evicting_a_whole_series_evicts_each_season_and_follows_no_new_one(conn, series):
    grab = _grab_for(conn, series, 2)

    assert wanted.evict_series(conn, series, LATER) == [grab]

    assert [s["evicted_at"] for s in store.get_seasons(conn, series)] == [LATER, LATER]
    assert store.get_series(conn, series)["monitor_new"] == "none"
    assert wanted.wanted_episodes(conn, _never) == []
    assert store.show_evicted(conn, series)


def test_wanting_one_season_back_after_a_whole_eviction_keeps_the_rest_evicted(conn, series):
    wanted.evict_series(conn, series, LATER)

    wanted.redownload_series(conn, series, {1}, LATER)

    assert (_season(conn, series, 1)["evicted_at"], _season(conn, series, 2)["evicted_at"]) == (
        None,
        LATER,
    )
    assert _monitored(conn, series, 1) == [1, 1] and _monitored(conn, series, 2) == [0]
    assert store.show_evicted(conn, series)


def test_wanting_the_whole_show_back_clears_every_eviction_and_follows_new_seasons(conn, series):
    store.refresh_episodes(conn, series, [_ep(5, 0, 1), _ep(10, 1, 1), _ep(20, 2, 1)], NOW)
    wanted.evict_series(conn, series, LATER)

    wanted.redownload_series(conn, series, None, LATER)

    assert all(s["evicted_at"] is None for s in store.get_seasons(conn, series))
    # Specials are cleared of the eviction but not wanted
    assert _monitored(conn, series, 0) == [0] and _monitored(conn, series, 2) == [1]
    assert store.get_series(conn, series)["monitor_new"] == "all"
    assert not store.show_evicted(conn, series)


def test_wanting_back_a_season_the_show_lacks_is_refused_and_changes_nothing(conn, series):
    wanted.evict_series(conn, series, LATER)

    with pytest.raises(LookupError):
        wanted.redownload_series(conn, series, {1, 9}, LATER)

    assert _season(conn, series, 1)["evicted_at"] == LATER


def test_not_wanting_a_season_keeps_its_files_and_returns_its_downloads(conn, series):
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    grab = _grab_for(conn, series, 2)

    assert wanted.unmonitor(conn, "series", series, {2}, LATER) == [grab]

    assert _season(conn, series, 2)["monitored"] == 0 and _monitored(conn, series, 2) == [0]
    assert _monitored(conn, series, 1) == [1, 1]
    assert store.get_episode(conn, ep)["file_id"] is not None
    assert _season(conn, series, 2)["evicted_at"] is None
    assert store.get_series(conn, series)["monitor_new"] == "all"


def test_not_wanting_the_whole_show_follows_no_new_season_and_restarts_the_search_count(
    conn, series
):
    wanted.unmonitor(conn, "series", series, None, LATER)

    assert wanted.wanted_episodes(conn, _never) == []
    assert store.get_series(conn, series)["monitor_new"] == "none"
    reset = conn.execute(
        "SELECT season_number FROM engine_wanted_attempts WHERE reset_at = ? ORDER BY 1", (LATER,)
    )
    assert [r[0] for r in reset] == [1, 2]


def test_not_wanting_a_movie_leaves_its_file_and_an_unknown_one_is_refused(conn):
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    store.add_movie_file(conn, movie, "film.mkv", NOW)

    wanted.unmonitor(conn, "movie", movie, None, LATER)

    row = store.get_movie(conn, movie)
    assert row["monitored"] == 0 and row["file_id"] is not None
    with pytest.raises(LookupError):
        wanted.unmonitor(conn, "movie", movie + 1, None, LATER)
    with pytest.raises(ValueError):
        wanted.unmonitor(conn, "movie", movie, {1}, LATER)


def test_wanting_skips_an_evicted_season_and_only_a_redownload_clears_it(conn, series):
    wanted.unmonitor(conn, "series", series, {1, 2}, NOW)
    wanted.mark_evicted(conn, "series", series, 2, NOW)

    wanted.want(conn, "series", series, {1, 2})

    assert _monitored(conn, series, 1) == [1, 1] and _monitored(conn, series, 2) == [0]
    assert _season(conn, series, 2)["evicted_at"] == NOW


def test_wanting_a_show_that_was_not_wanted_follows_its_new_seasons_again(conn, series):
    wanted.unmonitor(conn, "series", series, None, NOW)

    wanted.want(conn, "series", series, {1}, follow=True)

    assert store.get_series(conn, series)["monitor_new"] == "all"
    assert _monitored(conn, series, 1) == [1, 1] and _monitored(conn, series, 2) == [0]


def test_a_wholly_evicted_show_is_not_made_to_follow_new_seasons_by_wanting(conn, series):
    wanted.evict_series(conn, series, NOW)

    wanted.want(conn, "series", series, set(), follow=True)

    assert store.get_series(conn, series)["monitor_new"] == "none"


def test_wanting_an_evicted_movie_changes_nothing(conn):
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    wanted.mark_evicted(conn, "movie", movie, None, NOW)

    wanted.want(conn, "movie", movie)

    assert store.get_movie(conn, movie)["monitored"] == 0
    with pytest.raises(LookupError):
        wanted.want(conn, "movie", movie + 1)


@pytest.mark.parametrize("policy", ["future", "all"])
def test_wanting_a_show_keeps_a_policy_that_already_follows_new_seasons(conn, series, policy):
    conn.execute("UPDATE engine_series SET monitor_new = ? WHERE id = ?", (policy, series))
    conn.commit()

    wanted.want(conn, "series", series, {1}, follow=True)

    assert store.get_series(conn, series)["monitor_new"] == policy


def test_wanting_the_whole_show_back_keeps_a_policy_that_follows_only_future_seasons(conn, series):
    wanted.evict_series(conn, series, LATER)
    conn.execute("UPDATE engine_series SET monitor_new = 'future' WHERE id = ?", (series,))
    conn.commit()

    wanted.redownload_series(conn, series, None, LATER)

    assert store.get_series(conn, series)["monitor_new"] == "future"
    assert not store.show_evicted(conn, series)


def test_evicting_one_season_and_then_not_wanting_the_show_is_not_a_whole_eviction(conn, series):
    wanted.mark_evicted(conn, "series", series, 1, NOW)
    wanted.unmonitor(conn, "series", series, None, LATER)

    assert store.get_series(conn, series)["monitor_new"] == "none"
    assert not store.show_evicted(conn, series)
    store.add_season(conn, series, 3, now=LATER)
    assert _season(conn, series, 3)["evicted_at"] is None


def test_a_season_the_source_adds_to_a_wholly_evicted_show_is_evicted_as_it_appears(conn, series):
    wanted.evict_series(conn, series, NOW)

    store.add_season(conn, series, 3, now=LATER)

    assert _season(conn, series, 3)["evicted_at"] == LATER


def _wanted_pairs(conn):
    return [(r["season_number"], r["episode_number"]) for r in wanted.wanted_episodes(conn, _never)]


def test_wanting_an_episode_of_a_show_not_wanted_wants_it_alone(conn, series):
    conn.execute("UPDATE engine_series SET monitored = 0")
    conn.commit()

    assert wanted.set_episodes_wanted(conn, series, [(1, 2)], True) == []

    assert _wanted_pairs(conn) == [(1, 2)]


def test_stopping_an_episode_returns_only_the_grabs_left_with_nothing_wanted(conn, series):
    ids = {
        (e["season_number"], e["episode_number"]): e["id"]
        for e in store.list_episodes(conn, series)
    }
    both = _grab(conn, "a", episode_ids=[ids[(1, 1)], ids[(1, 2)]])
    alone = _grab(conn, "b", episode_ids=[ids[(2, 1)]])

    stopped = wanted.set_episodes_wanted(conn, series, [(1, 1), (2, 1)], False)

    assert stopped == [alone] and both not in stopped
    assert _wanted_pairs(conn) == [(1, 2)]


def test_asking_again_wants_an_episode_with_no_source_number_recorded(conn, series):
    wanted.mark_evicted(conn, "series", series, 1, LATER)
    # A row a refresh added has no source number until the next one.
    conn.execute("UPDATE engine_episodes SET source_season = NULL, source_episode = NULL")
    conn.commit()
    wanted.redownload(conn, "series", series, 1, now=LATER)
    assert len(wanted.wanted_episodes(conn, _never)) == 3


@pytest.mark.parametrize("want_again", ["redownload", "want"])
def test_asking_for_a_season_the_source_lacks_altogether_wants_all_of_it(conn, series, want_again):
    store.add_season(conn, series, 3, False, now=NOW)
    dates = ["2020-01-01", "2999-01-01", None]
    episodes = [
        store.add_episode(conn, series, 3, n, air_date_utc=date, monitored=0)
        for n, date in enumerate(dates, 1)
    ]
    store.refresh_episodes(conn, series, [_ep(10, 1, 1), _ep(11, 1, 2), _ep(20, 2, 1)], LATER)
    if want_again == "redownload":
        wanted.redownload(conn, "series", series, 3, now=LATER)
    else:
        wanted.want(conn, "series", series, [3])
    rows = wanted.wanted_episodes(conn, _never)
    assert [r["id"] for r in rows if r["season_number"] == 3] == episodes
