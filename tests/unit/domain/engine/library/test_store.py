"""The title store: files and unknown quality, safe paths, and refresh that keeps files."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mediaman.domain.engine import config_store, state
from mediaman.domain.engine.decide import planner
from mediaman.domain.engine.library import store
from tests.helpers.factories import insert_media_item, insert_settings

NOW = "2026-01-01T12:00:00+00:00"
LATER = "2026-02-01T12:00:00+00:00"


def _ep(tmdb: int, season: int, number: int, **extra):
    return {"tmdb_episode_id": tmdb, "season_number": season, "episode_number": number, **extra}


@pytest.fixture
def series(conn):
    return store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)


def test_a_file_without_quality_is_unknown_and_counts_as_at_cutoff(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    unknown = store.get_episode_file(conn, store.add_episode_file(conn, ep, "S01E01.mkv", NOW))
    known = store.get_episode_file(
        conn,
        store.add_episode_file(
            conn, ep, "S01E01.1080.mkv", NOW, quality_source="web", quality_resolution=1080
        ),
    )
    assert unknown["quality_known"] == 0 and store.unknown_quality_at_cutoff(unknown)
    assert known["quality_known"] == 1 and not store.unknown_quality_at_cutoff(known)
    assert store.get_episode(conn, ep)["file_id"] == known["id"]


def test_a_movie_file_becomes_the_movies_file(conn):
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    fid = store.add_movie_file(conn, movie, "film.mkv", NOW, quality_resolution=720)
    assert store.get_movie(conn, movie)["file_id"] == fid


@pytest.mark.parametrize(
    "bad", ["../escape", "a/../../b", "/etc/passwd", "C:/x", "a\\b", "", "..", "./"]
)
def test_a_title_path_cannot_escape_its_root(conn, series, bad):
    root = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    with pytest.raises(ValueError):
        store.set_title_path(conn, "series", series, root, bad)
    assert store.get_series(conn, series)["path"] is None


def test_the_title_path_is_stored_relative_and_joined_with_the_root(conn, series):
    root = store.add_root_folder(conn, "tv", "/media/tv/", NOW)
    store.set_title_path(conn, "series", series, root, "Example Show (2020)/")
    assert store.get_series(conn, series)["path"] == "Example Show (2020)"
    assert store.get_title_path(conn, "series", series) == "/media/tv/Example Show (2020)"


def test_a_stored_path_that_escapes_is_refused_on_read(conn, series):
    root = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    store.set_title_path(conn, "series", series, root, "ok")
    conn.execute("UPDATE engine_series SET path = '../x' WHERE id = ?", (series,))
    with pytest.raises(ValueError):
        store.get_title_path(conn, "series", series)


def test_root_folder_must_be_absolute(conn):
    with pytest.raises(ValueError):
        store.add_root_folder(conn, "tv", "relative/tv", NOW)


def test_unlisted_values_are_refused_before_writing(conn):
    with pytest.raises(ValueError):
        store.add_series(conn, tmdb_id=2, title="X", now=NOW, series_type="cartoon")
    with pytest.raises(ValueError):
        store.add_series(conn, tmdb_id=2, title="X", now=NOW, monitor_new="some")
    with pytest.raises(ValueError):
        store.add_root_folder(conn, "music", "/media/m", NOW)
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0


def test_alias_is_normalised_and_deduplicated(conn, series):
    store.add_alias(conn, "series", series, "The Example-Show!", "tmdb")
    store.add_alias(conn, "series", series, "the example show", "tmdb")
    rows = conn.execute("SELECT alias_normalised FROM engine_title_aliases").fetchall()
    assert [r[0] for r in rows] == ["theexampleshow"]


def test_refresh_matches_by_episode_id_and_follows_a_renumber(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, title="Pilot"), _ep(101, 1, 2)], NOW)
    first = {r["tmdb_episode_id"]: r["id"] for r in store.list_episodes(conn, series)}
    store.refresh_episodes(conn, series, [_ep(101, 1, 1), _ep(100, 1, 2, title="Pilot")], LATER)
    after = {r["tmdb_episode_id"]: r for r in store.list_episodes(conn, series)}
    assert after[100]["id"] == first[100] and after[100]["episode_number"] == 2
    assert after[101]["id"] == first[101] and after[101]["episode_number"] == 1
    assert len(after) == 2


def test_refresh_matches_by_tvdb_id_when_there_is_no_tmdb_id(conn, series):
    store.refresh_episodes(
        conn, series, [{"tvdb_episode_id": 7, "season_number": 1, "episode_number": 1}], NOW
    )
    store.refresh_episodes(
        conn,
        series,
        [{"tvdb_episode_id": 7, "season_number": 1, "episode_number": 1, "title": "T"}],
        LATER,
    )
    rows = store.list_episodes(conn, series)
    assert len(rows) == 1 and rows[0]["title"] == "T"


def test_refresh_never_renumbers_an_episode_with_a_file(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 2, 5)], LATER)
    row = store.get_episode(conn, ep)
    assert (row["season_number"], row["episode_number"]) == (1, 1)
    assert row["numbering_review"] == 1 and row["file_id"] is not None


def test_an_episode_the_source_lacks_keeps_its_number_and_asks_nothing(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 2), _ep(102, 1, 3)], NOW)
    with_file, without, _ = (r["id"] for r in store.list_episodes(conn, series))
    store.add_episode_file(conn, with_file, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(102, 1, 3)], LATER)
    kept = store.get_episode(conn, with_file)
    assert (kept["gone_from_source_at"], kept["numbering_review"]) == (LATER, 0)
    # One with no file is looked for as before.
    assert store.get_episode(conn, without)["gone_from_source_at"] == LATER
    assert without in _wanted_ids(conn)


@pytest.mark.parametrize("source", ["tmdb", "frozen"])
def test_an_answer_that_may_not_be_whole_finds_no_episode_gone(conn, source):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, numbering_source=source)
    for n in (1, 2, 3):
        store.add_episode(conn, sid, 1, n, tmdb_episode_id=100 + n)

    def gone():
        rows = store.list_episodes(conn, sid)
        return [r["episode_number"] for r in rows if r["gone_from_source_at"]]

    store.refresh_episodes(conn, sid, [_ep(101, 1, 1)], NOW, untied=None)
    assert gone() == []
    store.refresh_episodes(conn, sid, [_ep(101, 1, 1)], NOW)
    assert gone() == [2, 3]
    # The source has an episode at the third's number, though it could not be tied to it.
    store.refresh_episodes(conn, sid, [_ep(101, 1, 1)], LATER, untied={(1, 3)})
    assert gone() == [2]


@pytest.mark.parametrize("by", ["alone", "picked", "held", "nobody else"])
def test_an_episode_listed_anew_under_another_id_takes_the_wish_and_the_downloads_over(conn, by):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, monitor_new="none")
    store.add_season(conn, sid, 1)
    old, _ = (
        store.add_episode(conn, sid, 1, n, tmdb_episode_id=n, monitored=int(n == 1)) for n in (1, 2)
    )
    if by == "alone":
        conn.execute("INSERT INTO engine_meta VALUES (?, '1')", (f"{store.ALONE}{sid}:1",))
    grab = None
    if by in ("picked", "held"):
        grab = state.begin_grab(
            conn, tracking_id="t1", kind="tv", title_id=sid, release_title="Example.S01E01",
            origin="press", now=NOW, episode_ids=[old], picked=int(by == "picked"),
        )  # fmt: skip
        state.set_grab_state(conn, grab, "failed", NOW)
        conn.execute("UPDATE engine_grabs SET state = ? WHERE id = ?", ("held", grab))
        conn.commit()

    store.refresh_episodes(conn, sid, [_ep(101, 1, 1), _ep(2, 1, 2)], LATER)

    [now] = [r for r in store.list_episodes(conn, sid) if r["episode_number"] == 1]
    assert (now["tmdb_episode_id"], now["monitored"]) == (101, 1)
    assert _wanted_ids(conn) == {now["id"]}
    items = conn.execute("SELECT grab_id, episode_id FROM engine_grab_items").fetchall()
    assert [tuple(i) for i in items] == ([(grab, now["id"])] if grab else [])


def test_a_download_under_way_goes_with_an_episode_listed_anew_as_the_same(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, title="The Tide")], NOW)
    old = store.list_episodes(conn, series)[0]["id"]
    grab = _grab(conn, [old])
    store.refresh_episodes(conn, series, [_ep(101, 1, 1, title="The Tide")], LATER)
    [row] = store.list_episodes(conn, series)
    assert row["tmdb_episode_id"] == 101 and store.held_episodes(conn, series) == {row["id"]}
    assert conn.execute("SELECT grab_id FROM engine_grab_items").fetchone()[0] == grab


@pytest.mark.parametrize("there", [False, True])
def test_a_wanted_episode_moved_to_another_season_stays_wanted_and_nothing_else_there(conn, there):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, monitor_new="none")
    store.add_season(conn, sid, 2)
    first, second = (store.add_episode(conn, sid, 2, n, tmdb_episode_id=n) for n in (1, 2))
    if there:
        store.add_season(conn, sid, 3, monitored=False)
        store.add_episode(conn, sid, 3, 2, tmdb_episode_id=9)
    items = [_ep(1, 2, 1), _ep(2, 3, 1), *([_ep(9, 3, 2)] if there else [])]
    store.refresh_episodes(conn, sid, items, LATER)
    assert _wanted_ids(conn) == {first, second}


@pytest.mark.parametrize("asked_for", [(1, 2), (2,)])
def test_an_episode_that_shifts_onto_a_wanted_ones_number_keeps_its_own_choice(conn, asked_for):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, monitor_new="none")
    store.add_season(conn, sid, 1)
    ids = [
        store.add_episode(conn, sid, 1, n, tmdb_episode_id=n, monitored=int(n in asked_for))
        for n in (1, 2, 3)
    ]
    store.refresh_episodes(conn, sid, [_ep(1, 1, 1), _ep(3, 1, 2)], LATER)
    assert _wanted_ids(conn) == {ids[0]} & {ids[n - 1] for n in asked_for}
    # What was asked for is not lost: a person is asked about its number.
    assert [r["id"] for r in store.episodes_for_review(conn, sid)] == [ids[1]]


def test_a_wanted_episode_that_shifts_onto_another_wanted_ones_number_leaves_one_of_them(conn):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW)
    ids = [store.add_episode(conn, sid, 1, n, tmdb_episode_id=n) for n in (1, 2, 3)]
    store.refresh_episodes(conn, sid, [_ep(1, 1, 1), _ep(3, 1, 2)], LATER)
    assert [r["id"] for r in store.list_episodes(conn, sid)] == [ids[0], ids[2]]
    assert _wanted_ids(conn) == {ids[0], ids[2]}


def test_two_downloads_under_way_for_episodes_the_source_makes_one_stay_as_they_are(conn, series):
    listed = [_ep(n, 1, n, title="The Tide", air_date_utc="2020-01-01") for n in (1, 2)]
    store.refresh_episodes(conn, series, listed, NOW)
    first, second = (r["id"] for r in store.list_episodes(conn, series))
    _grab(conn, [first], tracking="t1")
    _grab(conn, [second], tracking="t2")
    store.refresh_episodes(conn, series, [{**listed[1], "episode_number": 1}], LATER)
    assert store.held_episodes(conn, series) == {first, second}


@pytest.mark.parametrize("alone", [True, False])
def test_what_joins_a_season_an_episode_moved_to_is_wanted_only_where_the_old_one_was_whole(
    conn, alone
):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, monitor_new="none")
    store.add_season(conn, sid, 2)
    store.add_season(conn, sid, 1)
    asked = store.add_episode(conn, sid, 2, 2, tmdb_episode_id=2)
    if alone:
        store.add_episode(conn, sid, 2, 1, tmdb_episode_id=1, monitored=0)
    base = [_ep(1, 2, 1)] if alone else [_ep(5, 1, 1)]
    store.refresh_episodes(conn, sid, [*base, _ep(2, 3, 1)], NOW)
    store.refresh_episodes(conn, sid, [*base, _ep(2, 3, 1), _ep(3, 3, 2)], LATER)
    [added] = [r["id"] for r in store.list_episodes(conn, sid) if r["tmdb_episode_id"] == 3]
    assert _wanted_ids(conn) == ({asked} if alone else {asked, added})


def test_an_unmonitored_episode_the_source_lacks_is_kept_and_stays_unmonitored(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 2)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE id = ?", (ep,))
    conn.commit()
    store.refresh_episodes(conn, series, [_ep(101, 1, 2)], LATER)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 2)], LATER)
    assert store.get_episode(conn, ep)["monitored"] == 0


def test_an_episode_with_an_active_grab_dropped_by_the_source_is_kept(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 2)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    gid = state.begin_grab(
        conn, tracking_id="t1", kind="tv", title_id=series, release_title="Example.S01E01",
        origin="press", now=NOW, episode_ids=[ep],
    )  # fmt: skip
    store.refresh_episodes(conn, series, [_ep(101, 1, 2)], LATER)
    assert store.get_episode(conn, ep) is not None
    items = conn.execute("SELECT active FROM engine_grab_items WHERE grab_id = ?", (gid,))
    assert [r[0] for r in items] == [1]


def test_an_empty_source_list_changes_nothing(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    store.refresh_episodes(conn, series, [], LATER)
    assert [r["tmdb_episode_id"] for r in store.list_episodes(conn, series)] == [100]
    assert store.get_series(conn, series)["last_refreshed_at"] == NOW


def test_an_evicted_episode_reissued_under_new_ids_starts_unmonitored(conn, series):
    first = [
        _ep(100, 1, 1, title="The Pilot", air_date_utc="2020-01-01"),
        _ep(101, 1, 2, title=None, air_date_utc="2020-01-08"),
        _ep(200, 2, 1, title="Later", air_date_utc="2021-01-01"),
    ]
    store.refresh_episodes(conn, series, first, NOW)
    conn.execute(
        "UPDATE engine_seasons SET evicted_at = ?, monitored = 0 WHERE season_number = 1", (NOW,)
    )
    conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE season_number = 1")
    conn.commit()
    reissued = [
        _ep(900, 2, 2, title="the pilot!", air_date_utc="2020-01-01T00:00:00Z"),
        _ep(901, 2, 3, title=None, air_date_utc="2020-01-08"),
        _ep(902, 2, 4, title="The Pilot", air_date_utc="2020-02-01"),
        _ep(200, 2, 1, title="Later", air_date_utc="2021-01-01"),
    ]
    store.refresh_episodes(conn, series, reissued, LATER)
    monitored = {r["tmdb_episode_id"]: r["monitored"] for r in store.list_episodes(conn, series)}
    assert (monitored[900], monitored[901], monitored[902], monitored[200]) == (0, 1, 1, 1)


def test_an_evicted_episode_reissued_with_a_local_date_a_day_off_its_utc_time_stays_unmonitored(
    conn, series
):
    store.refresh_episodes(
        conn, series, [_ep(100, 1, 1, title="Evening", air_date_utc="2020-01-06T02:00:00Z")], NOW
    )
    conn.execute("UPDATE engine_seasons SET evicted_at = ?, monitored = 0", (NOW,))
    conn.execute("UPDATE engine_episodes SET monitored = 0")
    conn.commit()
    relisted = [_ep(900, 2, 1, title="Evening", air_date_utc="2020-01-05")]
    store.refresh_episodes(conn, series, relisted, LATER)
    monitored = {r["tmdb_episode_id"]: r["monitored"] for r in store.list_episodes(conn, series)}
    assert monitored[900] == 0


def test_new_episodes_follow_monitor_new_and_evicted_seasons(conn):
    none = store.add_series(conn, tmdb_id=5, title="N", now=NOW, monitor_new="none")
    store.refresh_episodes(conn, none, [_ep(1, 1, 1)], NOW)
    assert store.list_episodes(conn, none)[0]["monitored"] == 0

    future = store.add_series(conn, tmdb_id=6, title="F", now=NOW, monitor_new="future")
    store.refresh_episodes(
        conn,
        future,
        [_ep(2, 1, 1, air_date_utc="2025-01-01"), _ep(3, 1, 2, air_date_utc="2027-01-01")],
        NOW,
    )
    assert [r["monitored"] for r in store.list_episodes(conn, future)] == [0, 1]

    store.add_season(conn, none, 2)
    conn.execute("UPDATE engine_seasons SET evicted_at = ? WHERE series_id = ?", (NOW, none))
    all_ = store.add_series(conn, tmdb_id=7, title="A", now=NOW)
    store.add_season(conn, all_, 1)
    conn.execute("UPDATE engine_seasons SET evicted_at = ? WHERE series_id = ?", (NOW, all_))
    store.refresh_episodes(conn, all_, [_ep(9, 1, 1)], NOW)
    assert store.list_episodes(conn, all_)[0]["monitored"] == 0


def test_refresh_needs_an_episode_id(conn, series):
    with pytest.raises(ValueError):
        store.refresh_episodes(conn, series, [{"season_number": 1, "episode_number": 1}], NOW)


@pytest.fixture
def profile(conn):
    conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality, max_quality)"
        " VALUES ('HD', 'tv', 'a', 'b', 'c')"
    )
    conn.commit()


@pytest.mark.parametrize(
    "overrides", ["not json", "[1, 2]", '{"no_such_field": 1}', '{"name": "other"}']
)
def test_a_title_with_bad_profile_overrides_is_refused_and_not_stored(conn, profile, overrides):
    with pytest.raises(ValueError, match="profile overrides|override fields"):
        store.add_series(
            conn, tmdb_id=1, title="Example Show", now=NOW, profile_overrides=overrides
        )
    with pytest.raises(ValueError, match="profile overrides|override fields"):
        store.add_movie(conn, tmdb_id=1, title="Example Film", now=NOW, profile_overrides=overrides)
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0


def test_valid_profile_overrides_are_stored(conn, profile):
    sid = store.add_series(
        conn, tmdb_id=1, title="Example Show", now=NOW, profile_overrides='{"max_quality": "x"}'
    )
    mid = store.add_movie(conn, tmdb_id=2, title="Example Film", now=NOW, profile_overrides=None)
    assert store.get_series(conn, sid)["profile_overrides"] == '{"max_quality": "x"}'
    assert store.get_movie(conn, mid)["profile_overrides"] is None


# --- shared episode ids, frozen numbering, None values ---------------------


def _shared_pair(conn, series):
    """Two episodes that share one tmdb id, as a frozen numbering leaves them."""
    a = store.add_episode(conn, series, 1, 1, tmdb_episode_id=100)
    b = store.add_episode(conn, series, 1, 2, tmdb_episode_id=100)
    return a, b


def _numbers(conn, *ids):
    return [
        (r["season_number"], r["episode_number"]) for r in (store.get_episode(conn, i) for i in ids)
    ]


@pytest.mark.parametrize("with_files", [False, True])
def test_two_rows_sharing_an_id_both_listed_each_keep_their_own_number(conn, series, with_files):
    a, b = _shared_pair(conn, series)
    if with_files:
        store.add_episode_file(conn, a, "a.mkv", NOW)
        store.add_episode_file(conn, b, "b.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, title="One"), _ep(100, 1, 2)], LATER)
    assert _numbers(conn, a, b) == [(1, 1), (1, 2)]
    assert store.get_episode(conn, a)["title"] == "One"
    assert len(store.list_episodes(conn, series)) == 2


@pytest.mark.parametrize("with_files", [False, True])
def test_two_rows_sharing_an_id_listed_once_are_both_kept_and_the_extra_flagged(
    conn, series, with_files
):
    a, b = _shared_pair(conn, series)
    if with_files:
        store.add_episode_file(conn, a, "a.mkv", NOW)
        store.add_episode_file(conn, b, "b.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 1, 2)], LATER)
    assert _numbers(conn, a, b) == [(1, 1), (1, 2)]
    assert store.get_episode(conn, a)["numbering_review"] == 1
    assert store.get_episode(conn, b)["numbering_review"] == 0


@pytest.mark.parametrize("with_files", [False, True])
def test_two_rows_sharing_an_id_that_match_no_listed_number_are_flagged_not_merged(
    conn, series, with_files
):
    a, b = _shared_pair(conn, series)
    if with_files:
        store.add_episode_file(conn, a, "a.mkv", NOW)
        store.add_episode_file(conn, b, "b.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 3, 3)], LATER)
    assert _numbers(conn, a, b) == [(1, 1), (1, 2)]
    assert [store.get_episode(conn, i)["numbering_review"] for i in (a, b)] == [1, 1]


def test_a_source_listing_one_id_twice_does_not_collapse_one_row_onto_the_other(conn, series):
    ep = store.add_episode(conn, series, 1, 2, tmdb_episode_id=100)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(100, 1, 2)], LATER)
    rows = store.list_episodes(conn, series)
    assert [(r["season_number"], r["episode_number"]) for r in rows] == [(1, 1), (1, 2)]
    assert store.get_episode(conn, ep)["episode_number"] == 2


def test_a_review_flag_a_refresh_set_is_cleared_when_it_resolves(conn, series):
    a, b = _shared_pair(conn, series)
    store.refresh_episodes(conn, series, [_ep(100, 3, 3)], LATER)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(100, 1, 2)], LATER)
    assert [store.get_episode(conn, i)["numbering_review"] for i in (a, b)] == [0, 0]


def test_a_review_flag_a_person_set_is_not_cleared_by_a_refresh(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE id = ?", (ep,))
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], LATER)
    assert store.get_episode(conn, ep)["numbering_review"] == 1


def test_refresh_never_blanks_a_stored_value_with_none(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, tvdb_episode_id=7, title="Pilot")], NOW)
    store.refresh_episodes(
        conn, series, [_ep(100, 1, 1, tvdb_episode_id=None, title=None, air_date_utc=None)], LATER
    )
    row = store.list_episodes(conn, series)[0]
    assert (row["tvdb_episode_id"], row["title"]) == (7, "Pilot")


def test_a_frozen_series_refresh_changes_only_title_and_air_date(conn):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, numbering_source="frozen")
    ep = store.add_episode(
        conn, sid, 1, 1, tmdb_episode_id=100, absolute_number=1, scene_season=1, scene_episode=1
    )
    store.refresh_episodes(
        conn,
        sid,
        [_ep(100, 2, 9, title="New", air_date_utc="2020-05-05", absolute_number=44,
             scene_season=5, scene_episode=6, scene_absolute=7, tvdb_episode_id=8)],
        LATER,
    )  # fmt: skip
    row = store.get_episode(conn, ep)
    assert (row["season_number"], row["episode_number"], row["absolute_number"]) == (1, 1, 1)
    assert (row["scene_season"], row["scene_episode"], row["scene_absolute"]) == (1, 1, None)
    assert (row["title"], row["air_date_utc"]) == ("New", "2020-05-05")
    assert row["numbering_review"] == 0


def test_an_episode_with_a_file_keeps_every_number_on_any_series(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, absolute_number=1, scene_season=1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(
        conn, series, [_ep(100, 1, 1, absolute_number=50, scene_season=9, scene_episode=2)], LATER
    )
    row = store.get_episode(conn, ep)
    assert (row["absolute_number"], row["scene_season"], row["scene_episode"]) == (1, 1, None)


def test_an_episode_with_a_file_is_given_the_numbers_it_never_had_and_only_once(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    first = {"absolute_number": 5, "scene_season": 2, "scene_episode": 3, "scene_absolute": 5}
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, **first)], LATER)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, **dict.fromkeys(first, 9))], LATER)
    row = store.get_episode(conn, ep)
    assert {k: row[k] for k in first} == first


@pytest.mark.parametrize("item", [_ep(100, 1, 1, disputed=True), _ep(100, 2, 5)])
def test_an_episode_with_a_file_is_given_no_number_while_its_place_is_in_doubt(conn, series, item):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [item | {"absolute_number": 5, "scene_season": 2}], LATER)
    row = store.get_episode(conn, ep)
    assert (row["absolute_number"], row["scene_season"]) == (None, None)


def _anime_numbered_2_and_unnumbered(conn):
    series = store.add_series(conn, tmdb_id=7, title="A", now=NOW, series_type="anime")
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, absolute_number=2), _ep(101, 1, 2)], NOW)
    return series, [r["id"] for r in store.list_episodes(conn, series)]


def test_an_episode_with_a_file_is_not_given_an_absolute_number_another_holds(conn):
    series, (first, second) = _anime_numbered_2_and_unnumbered(conn)
    store.add_episode_file(conn, first, "a.mkv", NOW)
    store.add_episode_file(conn, second, "b.mkv", NOW)
    listed = [_ep(100, 1, 1, absolute_number=1), _ep(101, 1, 2, absolute_number=2)]
    store.refresh_episodes(conn, series, listed, LATER)
    rows = store.list_episodes(conn, series)
    assert [(r["absolute_number"], r["numbering_review"]) for r in rows] == [(2, 0), (None, 0)]


def test_an_episode_with_a_file_is_given_the_absolute_number_another_leaves(conn):
    series, (_, second) = _anime_numbered_2_and_unnumbered(conn)
    store.add_episode_file(conn, second, "b.mkv", NOW)
    # The episode that takes the number is listed ahead of the one that leaves it.
    listed = [_ep(101, 1, 2, absolute_number=2), _ep(100, 1, 1, absolute_number=1)]
    store.refresh_episodes(conn, series, listed, LATER)
    assert [r["absolute_number"] for r in store.list_episodes(conn, series)] == [1, 2]


# --- paths, fields, missing titles -------------------------------------------


@pytest.mark.parametrize("bad", ["a\nb", "a\tb", "a\x7fb", "../x", "/abs"])
def test_a_title_path_given_to_add_series_and_add_movie_is_checked(conn, bad):
    root_tv = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    root_mv = store.add_root_folder(conn, "movie", "/media/movies", NOW)
    with pytest.raises(ValueError):
        store.add_series(conn, tmdb_id=1, title="S", now=NOW, root_folder_id=root_tv, path=bad)
    with pytest.raises(ValueError):
        store.add_movie(conn, tmdb_id=1, title="M", now=NOW, root_folder_id=root_mv, path=bad)
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0


def test_add_series_and_add_movie_store_the_path_cleaned(conn):
    root_tv = store.add_root_folder(conn, "anime", "/media/anime", NOW)
    root_mv = store.add_root_folder(conn, "movie", "/media/movies", NOW)
    sid = store.add_series(
        conn, tmdb_id=1, title="S", now=NOW, root_folder_id=root_tv, path="a//b/"
    )
    mid = store.add_movie(conn, tmdb_id=1, title="M", now=NOW, root_folder_id=root_mv, path="./m")
    assert store.get_series(conn, sid)["path"] == "a/b"
    assert store.get_movie(conn, mid)["path"] == "m"


def test_a_title_cannot_use_a_missing_root_or_one_of_the_wrong_kind(conn, series):
    tv = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    movies = store.add_root_folder(conn, "movie", "/media/movies", NOW)
    with pytest.raises(ValueError):
        store.add_series(conn, tmdb_id=2, title="S", now=NOW, root_folder_id=999)
    with pytest.raises(ValueError):
        store.add_series(conn, tmdb_id=2, title="S", now=NOW, root_folder_id=movies)
    with pytest.raises(ValueError):
        store.add_movie(conn, tmdb_id=2, title="M", now=NOW, root_folder_id=tv)
    with pytest.raises(ValueError):
        store.set_title_path(conn, "series", series, movies, "x")
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0


def test_an_escaping_file_path_is_refused_and_leaves_no_file(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    mid = store.add_movie(conn, tmdb_id=9, title="M", now=NOW)
    for bad in ("../x.mkv", "/etc/x.mkv", "a\nb.mkv"):
        with pytest.raises(ValueError):
            store.add_episode_file(conn, ep, bad, NOW)
        with pytest.raises(ValueError):
            store.add_movie_file(conn, mid, bad, NOW)
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM engine_movie_files").fetchone()[0] == 0


@pytest.mark.parametrize("path", ["/media//tv/./shows/", "/media/tv"])
def test_a_root_folder_is_stored_normalised(conn, path):
    rid = store.add_root_folder(conn, "tv", path, NOW)
    stored = conn.execute("SELECT path FROM engine_root_folders WHERE id = ?", (rid,)).fetchone()[0]
    assert stored == ("/media/tv/shows" if "shows" in path else "/media/tv")


@pytest.mark.parametrize("bad", ["/media/a\x00b", "/media/a\nb", "/media/a\tb", "/media/../x"])
def test_a_root_folder_with_control_characters_or_dots_is_refused(conn, bad):
    with pytest.raises(ValueError):
        store.add_root_folder(conn, "tv", bad, NOW)


@pytest.mark.parametrize("second", ["/media/tv/sub", "/media", "/media/tv/", "/"])
def test_a_root_folder_inside_or_around_another_is_refused(conn, second):
    store.add_root_folder(conn, "tv", "/media/tv", NOW)
    with pytest.raises(ValueError):
        store.add_root_folder(conn, "movie", second, NOW)


def test_a_root_folder_beside_another_is_accepted(conn):
    store.add_root_folder(conn, "tv", "/media/tv", NOW)
    store.add_root_folder(conn, "movie", "/media/tv2", NOW)


def test_unknown_field_names_are_refused(conn, series):
    with pytest.raises(ValueError):
        store.add_series(conn, tmdb_id=2, title="S", now=NOW, bogus=1)
    with pytest.raises(ValueError):
        store.add_series(conn, tmdb_id=2, title="S", now=NOW, **{"title) VALUES (1); --": 1})
    with pytest.raises(ValueError):
        store.add_movie(conn, tmdb_id=2, title="M", now=NOW, bogus=1)
    with pytest.raises(ValueError):
        store.add_episode(conn, series, 1, 1, file_id=5)
    assert conn.execute("SELECT COUNT(*) FROM engine_episodes").fetchone()[0] == 0


def test_a_missing_title_raises_lookup_error_everywhere(conn):
    root = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    with pytest.raises(LookupError):
        store.set_title_path(conn, "series", 99, root, "x")
    movies = store.add_root_folder(conn, "movie", "/media/movies", NOW)
    with pytest.raises(LookupError):
        store.set_title_path(conn, "movie", 99, movies, "x")
    with pytest.raises(LookupError):
        store.add_episode(conn, 99, 1, 1)
    with pytest.raises(LookupError):
        store.add_episode_file(conn, 99, "a.mkv", NOW)
    with pytest.raises(LookupError):
        store.add_movie_file(conn, 99, "a.mkv", NOW)
    with pytest.raises(LookupError):
        store.add_alias(conn, "series", 99, "X", "tmdb")
    with pytest.raises(LookupError):
        store.add_alias(conn, "movie", 99, "X", "tmdb")


def test_an_alias_source_must_be_a_known_one(conn, series):
    with pytest.raises(ValueError):
        store.add_alias(conn, "series", series, "X", "somewhere")
    store.add_alias(conn, "series", series, "X", "user")


def test_an_episode_added_directly_is_wanted(conn, series):
    from mediaman.domain.engine.library import wanted

    ep = store.add_episode(conn, series, 4, 1)
    assert ep in [r["id"] for r in wanted.wanted_episodes(conn, lambda f, p: False)]


# --- removing an old file --------------------------------------------------


def test_a_replaced_file_row_stays_until_it_is_removed(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    old = store.add_episode_file(conn, ep, "old.mkv", NOW)
    new = store.add_episode_file(conn, ep, "new.mkv", NOW)
    assert store.get_episode_file(conn, old) is not None
    store.remove_file(conn, "episode", old)
    assert store.get_episode_file(conn, old) is None
    assert store.get_episode(conn, ep)["file_id"] == new


def test_the_current_file_cannot_be_removed(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    mid = store.add_movie(conn, tmdb_id=9, title="M", now=NOW)
    fe = store.add_episode_file(conn, ep, "a.mkv", NOW)
    fm = store.add_movie_file(conn, mid, "m.mkv", NOW)
    with pytest.raises(ValueError):
        store.remove_file(conn, "episode", fe)
    with pytest.raises(ValueError):
        store.remove_file(conn, "movie", fm)
    assert store.get_episode_file(conn, fe) is not None
    assert store.get_movie_file(conn, fm) is not None
    store.add_movie_file(conn, mid, "m2.mkv", NOW)
    store.remove_file(conn, "movie", fm)
    assert store.get_movie_file(conn, fm) is None
    with pytest.raises(ValueError):
        store.remove_file(conn, "series", 1)


# --- frozen series, disputes, settling a numbering -------------------------------


def _wanted_ids(conn):
    from mediaman.domain.engine.library import wanted

    return {r["id"] for r in wanted.wanted_episodes(conn, lambda f, p: False)}


def test_a_frozen_series_refresh_with_unknown_ids_never_adds_or_deletes(conn):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, numbering_source="frozen")
    filed = store.add_episode(conn, sid, 1, 1, tvdb_episode_id=11)
    store.add_episode_file(conn, filed, "a.mkv", NOW)
    unfiled = store.add_episode(conn, sid, 1, 2, tvdb_episode_id=12)
    store.refresh_episodes(conn, sid, [_ep(900, 1, 1), _ep(901, 1, 3)], LATER)
    assert [r["id"] for r in store.list_episodes(conn, sid)] == [filed, unfiled]
    assert store.get_episode(conn, filed)["numbering_review"] == 1
    assert unfiled in _wanted_ids(conn)


def test_a_refresh_of_a_missing_series_raises_lookup_error(conn):
    with pytest.raises(LookupError):
        store.refresh_episodes(conn, 99, [_ep(1, 1, 1)], NOW)
    with pytest.raises(LookupError):
        store.refresh_episodes(conn, 99, [], NOW)


def test_a_new_special_starts_unwanted(conn, series):
    store.refresh_episodes(conn, series, [_ep(1, 0, 1), _ep(2, 1, 1)], NOW)
    assert [r["monitored"] for r in store.list_episodes(conn, series)] == [0, 1]


def test_a_disputed_episode_stays_unwanted_until_the_sources_agree(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, disputed=True)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    assert ep not in _wanted_ids(conn)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, disputed=True)], LATER)
    assert ep not in _wanted_ids(conn)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, disputed=False)], LATER)
    assert ep in _wanted_ids(conn)


def test_a_dispute_a_person_settled_is_not_raised_again_at_the_same_number(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, disputed=True)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.accept_source_numbering(conn, ep)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, disputed=True)], LATER)
    assert ep in _wanted_ids(conn)
    store.refresh_episodes(conn, series, [_ep(100, 1, 4, disputed=True)], LATER)
    assert ep not in _wanted_ids(conn)


def test_a_flag_a_person_set_stays_theirs_when_a_refresh_moves_the_filed_episode(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE id = ?", (ep,))
    conn.commit()
    store.refresh_episodes(conn, series, [_ep(100, 2, 2)], LATER)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], LATER)
    assert store.get_episode(conn, ep)["numbering_review"] == 1


def test_accepting_the_source_numbering_moves_a_filed_episode_and_makes_it_wanted(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    fid = store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 3, 2)], LATER)
    assert [r["id"] for r in store.episodes_for_review(conn)] == [ep]
    store.accept_source_numbering(conn, ep, 3, 2)
    row = store.get_episode(conn, ep)
    assert (row["season_number"], row["episode_number"], row["file_id"]) == (3, 2, fid)
    assert row["numbering_review"] == 0 and store.episodes_for_review(conn) == []
    assert [s["season_number"] for s in store.get_seasons(conn, series)] == [1, 3]


@pytest.mark.parametrize("holder_has_file", [False, True])
def test_accepting_a_number_another_episode_holds_is_refused(conn, series, holder_has_file):
    moving = store.add_episode(conn, series, 1, 1, tmdb_episode_id=100)
    holder = store.add_episode(conn, series, 1, 2, tmdb_episode_id=101)
    if holder_has_file:
        store.add_episode_file(conn, holder, "b.mkv", NOW)
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE id = ?", (moving,))
    conn.commit()
    with pytest.raises(ValueError):
        store.accept_source_numbering(conn, moving, 1, 2)
    row = store.get_episode(conn, moving)
    assert (row["episode_number"], row["numbering_review"]) == (1, 1)


def test_accepting_needs_a_whole_number_and_an_existing_episode(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    with pytest.raises(ValueError):
        store.accept_source_numbering(conn, ep, 2)
    with pytest.raises(LookupError):
        store.accept_source_numbering(conn, 999)


def test_episodes_for_review_lists_flagged_episodes_of_one_series_or_all(conn, series):
    other = store.add_series(conn, tmdb_id=2, title="Other", now=NOW)
    a = store.add_episode(conn, series, 1, 1)
    store.add_episode(conn, series, 1, 2)
    b = store.add_episode(conn, other, 1, 1)
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE id IN (?, ?)", (a, b))
    conn.commit()
    assert [r["id"] for r in store.episodes_for_review(conn, series)] == [a]
    assert [r["id"] for r in store.episodes_for_review(conn)] == [a, b]


def test_an_accepted_episode_stays_settled_through_the_next_refresh(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 2)], NOW)
    gone, moved = (r["id"] for r in store.list_episodes(conn, series))
    store.add_episode_file(conn, gone, "a.mkv", NOW)
    store.add_episode_file(conn, moved, "b.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(101, 2, 1)], LATER)
    store.accept_source_numbering(conn, gone)
    store.accept_source_numbering(conn, moved, 2, 1)
    store.refresh_episodes(conn, series, [_ep(101, 2, 1)], LATER)
    assert store.episodes_for_review(conn, series) == []


def test_an_episode_a_frozen_source_no_longer_lists_is_still_wanted_and_not_asked_about(conn):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, numbering_source="frozen")
    special = store.add_episode(conn, sid, 0, 1, tvdb_episode_id=10, monitored=0)
    listed = store.add_episode(conn, sid, 1, 1, tvdb_episode_id=11)
    lacked = store.add_episode(conn, sid, 1, 2, tvdb_episode_id=12)
    filed = store.add_episode(conn, sid, 1, 3, tvdb_episode_id=13)
    store.add_episode_file(conn, filed, "a.mkv", NOW)
    store.refresh_episodes(conn, sid, [{"tvdb_episode_id": 11, "season_number": 1,
                                        "episode_number": 1}], LATER)  # fmt: skip
    assert store.episodes_for_review(conn, sid) == []
    assert {listed, lacked} <= _wanted_ids(conn) and special not in _wanted_ids(conn)
    assert store.get_episode(conn, filed)["file_id"] is not None


def test_episodes_held_only_for_being_unlisted_are_given_back_once(conn, series):
    ids = [store.add_episode(conn, series, 1, n) for n in range(1, 6)]
    lacked, disputed, person_set, taken, left_out = ids
    taker = store.add_episode(conn, series, 1, 4, title="Another")
    gone = "the source no longer lists this episode"
    conn.execute(
        "UPDATE engine_episodes SET gone_from_source_at = ?, numbering_review = 1,"
        " review_set_by_refresh = 1, review_reason = ? WHERE id IN (?, ?, ?)",
        (NOW, gone, lacked, disputed, taken),
    )
    conn.execute("UPDATE engine_episodes SET source_disputed = 1 WHERE id = ?", (disputed,))
    conn.execute(
        "UPDATE engine_episodes SET numbering_review = 1, review_reason = ?,"
        " review_set_by_refresh = id = ? WHERE id IN (?, ?)",
        ("the picked episode group leaves this episode out", left_out, person_set, left_out),
    )
    conn.commit()

    assert store.release_unlisted_episodes(conn) == 2
    flagged = {r["id"]: r["review_reason"] for r in store.episodes_for_review(conn)}
    assert set(flagged) == {disputed, person_set, taken}
    assert "another episode" in flagged[taken] and "no longer" not in flagged[disputed]
    assert lacked in _wanted_ids(conn) and left_out in _wanted_ids(conn)
    assert store.get_episode(conn, taken)["gone_from_source_at"] == NOW
    assert taker in _wanted_ids(conn)
    assert store.release_unlisted_episodes(conn) == 0


def test_the_review_leaves_out_an_episode_whose_number_changes_nothing(conn, series):
    quiet = store.add_episode(conn, series, 1, 1, monitored=0)
    filed = store.add_episode(conn, series, 1, 2, monitored=0)
    store.add_episode_file(conn, filed, "a.mkv", NOW)
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE id IN (?, ?)",
                 (quiet, filed))  # fmt: skip
    conn.commit()
    assert [r["id"] for r in store.episodes_for_review(conn)] == [filed]


@pytest.mark.parametrize("with_file", [False, True])
def test_an_episode_that_becomes_disputed_without_moving_is_flagged(conn, series, with_file):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    if with_file:
        store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, disputed=True)], LATER)
    assert [r["id"] for r in store.episodes_for_review(conn, series)] == [ep]
    store.accept_source_numbering(conn, ep)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, disputed=True)], LATER)
    assert store.episodes_for_review(conn, series) == []


def test_a_disputed_episode_of_a_frozen_series_is_flagged_until_a_person_settles_it(conn):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, numbering_source="frozen")
    ep = store.add_episode(conn, sid, 1, 1, tvdb_episode_id=11)
    item = {"tvdb_episode_id": 11, "season_number": 1, "episode_number": 1, "disputed": True}
    store.refresh_episodes(conn, sid, [item], LATER)
    assert ep not in _wanted_ids(conn)
    store.accept_source_numbering(conn, ep)
    store.refresh_episodes(conn, sid, [item], LATER)
    assert ep in _wanted_ids(conn)


@pytest.mark.parametrize("listed", [[_ep(100, 3, 3)], [_ep(100, 1, 2)]])
def test_shared_id_rows_a_person_accepted_are_not_flagged_again(conn, series, listed):
    a, b = _shared_pair(conn, series)
    store.refresh_episodes(conn, series, listed, LATER)
    for row in store.episodes_for_review(conn, series):
        store.accept_source_numbering(conn, row["id"])
    store.refresh_episodes(conn, series, listed, LATER)
    assert store.episodes_for_review(conn, series) == []
    assert _numbers(conn, a, b) == [(1, 1), (1, 2)]


def test_a_filed_episode_a_person_kept_at_its_number_is_not_flagged_again(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 3, 2)], LATER)
    store.accept_source_numbering(conn, ep)
    store.refresh_episodes(conn, series, [_ep(100, 3, 2)], LATER)
    assert store.episodes_for_review(conn, series) == []


def test_a_frozen_row_a_person_settled_is_not_flagged_again_by_an_unknown_id_at_its_number(conn):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, numbering_source="frozen")
    ep = store.add_episode(conn, sid, 1, 1, tvdb_episode_id=11)
    listed = [{"tvdb_episode_id": 11, "season_number": 1, "episode_number": 1}, _ep(900, 1, 1)]
    store.refresh_episodes(conn, sid, listed, LATER)
    store.accept_source_numbering(conn, ep)
    store.refresh_episodes(conn, sid, listed, LATER)
    assert store.episodes_for_review(conn, sid) == []


def test_a_frozen_series_adds_a_new_episode_only_where_no_row_holds_its_number(conn):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, numbering_source="frozen")
    held = store.add_episode(conn, sid, 1, 1, tvdb_episode_id=11)
    listed = [
        {"tvdb_episode_id": 11, "season_number": 1, "episode_number": 1},
        _ep(901, 1, 1, frozen_new=True),
        _ep(902, 1, 2, frozen_new=True, title="Next One"),
    ]
    store.refresh_episodes(conn, sid, listed, LATER)
    rows = store.list_episodes(conn, sid)
    assert [(r["episode_number"], r["tmdb_episode_id"]) for r in rows] == [(1, None), (2, 902)]
    assert rows[1]["id"] in _wanted_ids(conn)
    assert store.get_episode(conn, held)["numbering_review"] == 1


@pytest.mark.parametrize("moved_by_person", [False, True])
def test_a_settled_filed_episode_is_flagged_again_when_the_source_moves_it_again(
    conn, series, moved_by_person
):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 3, 2)], LATER)
    store.accept_source_numbering(conn, ep, *((3, 2) if moved_by_person else ()))
    store.refresh_episodes(conn, series, [_ep(100, 4, 1)], LATER)
    assert [r["id"] for r in store.episodes_for_review(conn, series)] == [ep]
    store.refresh_episodes(conn, series, [_ep(100, 4, 1)], LATER)
    assert [r["id"] for r in store.episodes_for_review(conn, series)] == [ep]


def test_a_refresh_that_could_not_cross_check_keeps_flags_and_disputes_nothing_new(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, disputed=True)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 2)], LATER)
    rows = store.list_episodes(conn, series)
    assert [r["numbering_review"] for r in rows] == [1, 0]
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, disputed=False)], LATER)
    assert ep in _wanted_ids(conn)


def test_settled_shared_id_rows_are_flagged_again_when_the_source_moves_the_id(conn, series):
    a = store.add_episode(conn, series, 1, 1, tvdb_episode_id=501)
    b = store.add_episode(conn, series, 1, 2, tvdb_episode_id=501)
    store.refresh_episodes(conn, series, [{"season_number": 1, "episode_number": 5,
                                           "tvdb_episode_id": 501}], NOW)  # fmt: skip
    store.accept_source_numbering(conn, a)
    store.accept_source_numbering(conn, b)
    moved = [{"season_number": 2, "episode_number": 9, "tvdb_episode_id": 501},
             {"season_number": 1, "episode_number": 1, "tvdb_episode_id": 601},
             {"season_number": 1, "episode_number": 2, "tvdb_episode_id": 602}]  # fmt: skip
    store.refresh_episodes(conn, series, moved, LATER)
    from mediaman.domain.engine.library import wanted

    places = [(r["season_number"], r["episode_number"])
              for r in wanted.wanted_episodes(conn, lambda f, p: False)]  # fmt: skip
    assert sorted(places) == [(1, 1), (1, 2)]
    assert {r["id"] for r in store.episodes_for_review(conn, series)} == {a, b}


def test_keeping_a_set_aside_episode_at_a_taken_number_is_refused(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    gone = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, gone, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(101, 1, 1)], LATER)
    with pytest.raises(ValueError):
        store.accept_source_numbering(conn, gone)


def test_a_kept_unlisted_episode_is_asked_about_when_another_takes_its_number(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 2)], NOW)
    kept = store.list_episodes(conn, series)[1]["id"]
    store.add_episode_file(conn, kept, "b.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], LATER)
    store.accept_source_numbering(conn, kept)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(102, 1, 2)], LATER)
    assert [r["id"] for r in store.episodes_for_review(conn, series)] == [kept]


def test_an_episode_a_picked_group_leaves_out_is_kept_and_stays_wanted(conn, series):
    store.refresh_episodes(conn, series, [_ep(101, 1, 1), _ep(102, 1, 2)], NOW)
    lagging = store.list_episodes(conn, series)[1]["id"]
    store.refresh_episodes(conn, series, [_ep(101, 1, 1), _ep(102, 1, 2, unplaced=True)], LATER)
    assert lagging in _wanted_ids(conn) and store.episodes_for_review(conn) == []
    store.refresh_episodes(conn, series, [_ep(101, 1, 1), _ep(102, 1, 2, unplaced=True),
                                          _ep(103, 1, 3, unplaced=True)], LATER)  # fmt: skip
    assert len(store.list_episodes(conn, series)) == 2


def test_each_flag_a_refresh_sets_says_why(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 2)], NOW)
    filed, gone = (r["id"] for r in store.list_episodes(conn, series))
    store.add_episode_file(conn, filed, "a.mkv", NOW)
    store.add_episode_file(conn, gone, "b.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(103, 1, 2)], LATER)
    dispute = "the sources give different air dates (TMDB: S01E01; TVmaze: S01E01 2020-01-01)"
    listed = [_ep(100, 1, 1, disputed=True, dispute=dispute), _ep(103, 1, 2)]
    store.refresh_episodes(conn, series, listed, LATER)
    reasons = {r["id"]: r["review_reason"] for r in store.episodes_for_review(conn, series)}
    assert reasons[filed] == dispute and "another episode" in reasons[gone]
    store.accept_source_numbering(conn, filed)
    assert store.get_episode(conn, filed)["review_reason"] is None


def test_a_dispute_raised_on_a_stored_episode_is_kept_through_a_refresh_that_could_not_compare(
    conn, series
):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, disputed=False)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, disputed=True)], LATER)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], LATER)
    assert store.get_episode(conn, ep)["numbering_review"] == 1
    assert ep not in _wanted_ids(conn)


def test_a_flag_for_a_taken_number_stays_until_a_person_settles_it(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.accept_source_numbering(conn, ep)
    state.begin_grab(
        conn, tracking_id="t1", kind="tv", title_id=series, release_title="Example.S01E01",
        origin="press", now=NOW, episode_ids=[ep],
    )  # fmt: skip
    store.refresh_episodes(conn, series, [_ep(101, 1, 1)], LATER)
    assert store.get_episode(conn, ep)["gone_from_source_at"] == LATER
    assert ep not in _wanted_ids(conn)
    store.refresh_episodes(conn, series, [_ep(101, 1, 2)], LATER)
    assert ep not in _wanted_ids(conn)
    store.accept_source_numbering(conn, ep)
    assert ep in _wanted_ids(conn)


def test_a_gone_episode_a_person_kept_is_never_deleted_by_a_later_refresh(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 2)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE id = ?", (ep,))
    conn.commit()
    store.refresh_episodes(conn, series, [_ep(101, 1, 2)], LATER)
    store.accept_source_numbering(conn, ep)
    conn.execute("UPDATE engine_episodes SET monitored = 1 WHERE id = ?", (ep,))
    conn.commit()
    store.refresh_episodes(conn, series, [_ep(101, 1, 2)], LATER)
    assert ep in _wanted_ids(conn)


# --- recording an imported file --------------------------------------------


def _grab(conn, episodes=(), movie=None, tracking="t1"):
    kind = "movie" if movie is not None else "tv"
    title = movie if movie is not None else store.get_episode(conn, episodes[0])["series_id"]
    return state.begin_grab(
        conn,
        tracking_id=tracking,
        kind=kind,
        title_id=title,
        release_title="Example.Release.1080p.WEB-DL",
        origin="press",
        now=NOW,
        episode_ids=episodes,
        movie_id=movie,
    )


def test_a_multi_episode_file_is_the_current_file_of_each_of_its_episodes(conn, series):
    eps = [store.add_episode(conn, series, 1, n) for n in (1, 2, 3)]
    fid = store.add_episode_file(conn, eps[:2], "Season 1/S01E01-E02.mkv", NOW)
    assert [store.get_episode(conn, e)["file_id"] for e in eps] == [fid, fid, None]


def test_a_file_cannot_hold_episodes_of_two_series(conn, series):
    other = store.add_series(conn, tmdb_id=2, title="Other Show", now=NOW)
    eps = [store.add_episode(conn, series, 1, 1), store.add_episode(conn, other, 1, 1)]
    with pytest.raises(ValueError):
        store.add_episode_file(conn, eps, "x.mkv", NOW)
    with pytest.raises(ValueError):
        store.add_episode_file(conn, [], "x.mkv", NOW)
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 0


def test_a_files_size_is_stored(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    mid = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    fe = store.add_episode_file(conn, ep, "a.mkv", NOW, size_bytes=1234, quality_name="WEBDL-1080p")
    fm = store.record_movie_file(conn, mid, "m.mkv", NOW, size_bytes=5678)
    assert store.get_episode_file(conn, fe)["size_bytes"] == 1234
    assert store.get_movie_file(conn, fm)["size_bytes"] == 5678


def test_recording_a_file_for_an_evicted_season_is_refused_and_writes_nothing(conn, series):
    from mediaman.domain.engine.library import wanted

    kept, gone = store.add_episode(conn, series, 1, 1), store.add_episode(conn, series, 2, 1)
    wanted.mark_evicted(conn, "series", series, 2, NOW)
    with pytest.raises(store.TitleEvicted):
        store.record_episode_file(conn, [kept, gone], "x.mkv", NOW)
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 0
    assert store.get_episode(conn, kept)["file_id"] is None


def test_recording_a_file_for_an_evicted_movie_is_refused(conn):
    from mediaman.domain.engine.library import wanted

    mid = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    wanted.mark_evicted(conn, "movie", mid, None, NOW)
    with pytest.raises(store.TitleEvicted):
        store.record_movie_file(conn, mid, "m.mkv", NOW)
    assert store.get_movie(conn, mid)["file_id"] is None


def test_recording_inside_a_callers_open_transaction_is_refused(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    conn.execute("BEGIN")
    try:
        with pytest.raises(state.OpenTransactionError):
            store.record_episode_file(conn, [ep], "x.mkv", NOW)
    finally:
        conn.rollback()


def test_recording_the_same_import_twice_keeps_one_row(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    gid = _grab(conn, [ep])
    first = store.record_episode_file(conn, [ep], "x.mkv", NOW, imported_from_grab_id=gid)
    again = store.record_episode_file(conn, [ep], "x.mkv", NOW, imported_from_grab_id=gid)
    assert first == again
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 1


def test_a_file_an_open_import_step_replaces_cannot_be_removed(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    old = store.add_episode_file(conn, ep, "old.mkv", NOW)
    gid = _grab(conn, [ep])
    step = state.begin_import_step(conn, gid, "/in/new.mkv", NOW, old_file_id=old)
    store.add_episode_file(conn, ep, "new.mkv", NOW)
    for next_step in ("transferring", "verified", "recorded"):
        state.advance_import_step(conn, step, next_step, NOW)
        with pytest.raises(ValueError):
            store.remove_file(conn, "episode", old)
    state.advance_import_step(conn, step, "old_removed", NOW)
    store.remove_file(conn, "episode", old)
    assert store.get_episode_file(conn, old) is None


def test_an_open_movie_import_step_does_not_hold_an_episode_file_of_the_same_id(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    old = store.add_episode_file(conn, ep, "old.mkv", NOW)
    store.add_episode_file(conn, ep, "new.mkv", NOW)
    mid = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    state.begin_import_step(conn, _grab(conn, movie=mid), "/in/m.mkv", NOW, old_file_id=old)
    store.remove_file(conn, "episode", old)
    assert store.get_episode_file(conn, old) is None


# --- small gaps --------------------------------------------------------------


def test_an_episode_added_to_a_series_that_monitors_nothing_new_has_an_unmonitored_season(conn):
    sid = store.add_series(conn, tmdb_id=3, title="Quiet Show", now=NOW, monitor_new="none")
    store.add_episode(conn, sid, 2, 1)
    assert [r["monitored"] for r in store.get_seasons(conn, sid)] == [0]


def test_a_title_path_without_a_root_folder_is_refused(conn):
    with pytest.raises(ValueError):
        store.add_series(conn, tmdb_id=3, title="S", now=NOW, path="Show")
    with pytest.raises(ValueError):
        store.add_movie(conn, tmdb_id=3, title="M", now=NOW, path="Film")
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0


def test_a_root_folder_with_a_backslash_is_refused(conn):
    with pytest.raises(ValueError):
        store.add_root_folder(conn, "tv", "/media/tv\\shows", NOW)


def test_a_date_only_refresh_keeps_the_air_time_stored_for_that_day(conn, series):
    stamp = "2020-01-06T03:30:00+00:00"
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, air_date_utc=stamp)], NOW)

    store.refresh_episodes(conn, series, [_ep(100, 1, 1, air_date_utc="2020-01-05")], LATER)
    assert store.list_episodes(conn, series)[0]["air_date_utc"] == stamp


def test_the_night_an_episode_aired_is_kept_until_a_source_says_otherwise(conn, series):
    def days(**given):
        store.refresh_episodes(conn, series, [_ep(100, 1, 1, **given)], NOW)
        [row] = store.list_episodes(conn, series)
        return row["air_date_utc"], row["aired_on"]

    stamp, night, after = "2020-01-06T05:35:00+00:00", "2020-01-05", "2020-01-06"
    assert days(air_date_utc=stamp) == (stamp, None)
    assert days(air_date_utc=stamp, aired_on=night) == (stamp, night)
    # The source that knows the night does not answer, or no longer pairs the episode.
    assert days(air_date_utc=after) == (stamp, night)
    assert days(air_date_utc=after, aired_on=None) == (stamp, night)
    assert days(air_date_utc=after, aired_on=after) == (stamp, after)
    # The other source's own day, which is what is now unsure.
    assert days(air_date_utc=after, aired_on=None) == (stamp, None)
    assert days(air_date_utc="2020-02-02", aired_on="2020-02-02") == ("2020-02-02", "2020-02-02")
    # Moved, with nothing to say to which night.
    assert days(air_date_utc="2020-03-03") == ("2020-03-03", None)


def test_a_date_only_refresh_replaces_an_air_time_the_date_no_longer_fits(conn, series):
    store.refresh_episodes(
        conn, series, [_ep(100, 1, 1, air_date_utc="2020-01-06T03:30:00+00:00")], NOW
    )

    store.refresh_episodes(conn, series, [_ep(100, 1, 1, air_date_utc="2020-02-01")], LATER)
    assert store.list_episodes(conn, series)[0]["air_date_utc"] == "2020-02-01"


def test_a_refresh_with_a_new_air_time_replaces_the_old_one(conn, series):
    store.refresh_episodes(
        conn, series, [_ep(100, 1, 1, air_date_utc="2020-01-06T03:30:00+00:00")], NOW
    )
    store.refresh_episodes(
        conn, series, [_ep(100, 1, 1, air_date_utc="2020-01-06T04:00:00+00:00")], LATER
    )
    assert store.list_episodes(conn, series)[0]["air_date_utc"] == "2020-01-06T04:00:00+00:00"


def test_an_episodes_runtime_is_stored_and_never_blanked_by_a_refresh_that_lacks_it(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, runtime_minutes=44)], NOW)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, runtime_minutes=None)], LATER)
    assert store.list_episodes(conn, series)[0]["runtime_minutes"] == 44


def test_a_runtime_that_is_not_positive_is_refused(conn):
    with pytest.raises(Exception, match="CHECK"):
        store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW, runtime_minutes=0)


def test_the_runtime_of_a_grab_is_the_episodes_own_else_the_series_else_the_movies(conn, series):
    store.set_title_runtime(conn, "series", series, 45)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, runtime_minutes=22), _ep(101, 1, 2)], NOW)
    first, second = (r["id"] for r in store.list_episodes(conn, series))
    movie = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW)
    store.set_title_runtime(conn, "movie", movie, 118)

    assert store.runtime_minutes(conn, "series", series, first) == 22
    assert store.runtime_minutes(conn, "series", series, second) == 45
    assert store.runtime_minutes(conn, "series", series) == 45
    assert store.runtime_minutes(conn, "movie", movie) == 118


def test_a_title_with_no_runtime_reads_none_and_none_never_blanks_one(conn, series):
    movie = store.add_movie(conn, tmdb_id=5, title="Example Film", now=NOW)
    assert store.runtime_minutes(conn, "movie", movie) is None
    assert store.runtime_minutes(conn, "series", series) is None
    assert store.runtime_minutes(conn, "series", 9999) is None

    store.set_title_runtime(conn, "movie", movie, 100)
    store.set_title_runtime(conn, "movie", movie, None)
    assert store.runtime_minutes(conn, "movie", movie) == 100


def test_a_movie_keeps_the_release_date_it_is_added_with(conn):
    movie = store.add_movie(
        conn, tmdb_id=9, title="Example Film", now=NOW, release_date="2026-03-05"
    )
    assert store.get_movie(conn, movie)["release_date"] == "2026-03-05"


def _profile(conn):
    return conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality, max_quality)"
        " VALUES ('p', 'movie', 'SDTV', 'WEBDL-1080p', 'WEBDL-1080p')"
    ).lastrowid


def test_a_titles_profile_and_overrides_are_replaced_together(conn):
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    profile = _profile(conn)

    store.set_title_profile(conn, "movie", movie, profile, '{"refused_terms": ["cam"]}')
    row = store.get_movie(conn, movie)
    assert (row["profile_id"], row["profile_overrides"]) == (profile, '{"refused_terms": ["cam"]}')

    store.set_title_profile(conn, "movie", movie, None, None)
    row = store.get_movie(conn, movie)
    assert (row["profile_id"], row["profile_overrides"]) == (None, None)


def test_a_profile_or_overrides_that_do_not_hold_are_refused_and_change_nothing(conn):
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    with pytest.raises(ValueError, match="no quality profile"):
        store.set_title_profile(conn, "movie", movie, 999, None)
    with pytest.raises(ValueError, match="unknown profile override"):
        store.set_title_profile(conn, "movie", movie, None, '{"name": "x"}')
    with pytest.raises(LookupError):
        store.set_title_profile(conn, "movie", movie + 1, None, None)
    assert store.get_movie(conn, movie)["profile_overrides"] is None


def test_episodes_are_wanted_or_not_one_call_at_a_time_inside_a_transaction(conn, series):
    ids = [store.add_episode(conn, series, 1, n) for n in (1, 2, 3)]

    conn.execute("BEGIN")
    store.set_episodes_monitored(conn, ids[:2], False)
    conn.commit()

    assert [store.get_episode(conn, i)["monitored"] for i in ids] == [0, 0, 1]
    store.set_episodes_monitored(conn, ids[:1], True)
    assert store.get_episode(conn, ids[0])["monitored"] == 1


def test_deleting_a_title_takes_its_episodes_and_aliases_and_no_other(conn, series):
    other = store.add_series(conn, tmdb_id=2, title="Other Show", now=NOW)
    store.add_episode(conn, series, 1, 1)
    store.add_episode(conn, other, 1, 1)
    store.add_alias(conn, "series", series, "Example", "tmdb")
    store.add_alias(conn, "series", other, "Other", "tmdb")

    store.delete_title(conn, "series", series)

    assert store.get_series(conn, series) is None
    assert conn.execute("SELECT COUNT(*) FROM engine_episodes").fetchone()[0] == 1
    assert [r["title_id"] for r in conn.execute("SELECT title_id FROM engine_title_aliases")] == [
        other
    ]


def _evicted_show(conn, series):
    store.refresh_episodes(conn, series, [_ep(10, 1, 1), _ep(20, 2, 1)], NOW)
    conn.execute(
        "UPDATE engine_seasons SET evicted_at = ?, monitored = 0 WHERE season_number = 2", (NOW,)
    )


def test_a_season_the_source_adds_to_a_wholly_evicted_show_is_evicted_too(conn, series):
    _evicted_show(conn, series)
    conn.execute("UPDATE engine_series SET monitor_new = 'none', evicted_whole = 1")
    assert store.show_evicted(conn, series)

    store.refresh_episodes(conn, series, [_ep(10, 1, 1), _ep(20, 2, 1), _ep(30, 3, 1)], LATER)

    three = {s["season_number"]: s for s in store.get_seasons(conn, series)}[3]
    assert (three["monitored"], three["evicted_at"]) == (0, LATER)


def test_a_season_added_to_a_show_that_merely_follows_nothing_is_not_evicted(conn, series):
    _evicted_show(conn, series)
    # an evicted season alone, with new seasons still followed, is not a whole-show eviction
    assert not store.show_evicted(conn, series)
    conn.execute("UPDATE engine_series SET monitor_new = 'none'")
    assert not store.show_evicted(conn, series)
    conn.execute("UPDATE engine_seasons SET evicted_at = NULL")
    assert not store.show_evicted(conn, series)

    store.refresh_episodes(conn, series, [_ep(10, 1, 1), _ep(20, 2, 1), _ep(30, 3, 1)], LATER)

    three = {s["season_number"]: s for s in store.get_seasons(conn, series)}[3]
    assert (three["monitored"], three["evicted_at"]) == (0, None)


def test_a_filed_episode_whose_number_a_listed_one_now_has_at_the_source_is_held(conn, series):
    alpha_bravo = [_ep(100, 1, 5, title="Alpha"), _ep(101, 1, 6, title="Bravo")]
    store.refresh_episodes(conn, series, alpha_bravo, NOW)
    alpha, bravo = (r["id"] for r in store.list_episodes(conn, series))
    store.add_episode_file(conn, alpha, "a.mkv", NOW)
    store.add_episode_file(conn, bravo, "b.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(101, 1, 5, title="Bravo")], LATER)
    reasons = {r["id"]: r["review_reason"] for r in store.episodes_for_review(conn, series)}
    assert "another episode" in reasons[alpha] and "S01E05" in reasons[bravo]
    assert alpha not in _wanted_ids(conn)
    conn.execute(
        "UPDATE engine_episodes SET review_reason = 'the source no longer lists this episode'"
        " WHERE id = ?",
        (alpha,),
    )
    conn.commit()
    store.release_unlisted_episodes(conn)
    assert alpha in {r["id"] for r in store.episodes_for_review(conn, series)}


def test_two_filed_episodes_the_source_lacks_never_share_a_number_unasked(conn, series):
    first = store.add_episode(conn, series, 1, 1, tmdb_episode_id=100)
    second = store.add_episode(conn, series, 1, 1, tmdb_episode_id=101)
    store.add_episode_file(conn, first, "a.mkv", NOW)
    store.add_episode_file(conn, second, "b.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(102, 1, 2)], LATER)
    assert [r["id"] for r in store.episodes_for_review(conn, series)] == [first, second]
    with pytest.raises(ValueError):
        store.accept_source_numbering(conn, first)
    store.release_unlisted_episodes(conn)
    assert [r["id"] for r in store.episodes_for_review(conn, series)] == [first, second]


def test_a_filed_episode_reissued_under_a_new_id_is_not_fetched_again(conn, series):
    old = _ep(100, 1, 1, title="Alpha", air_date_utc="2020-01-01")
    store.refresh_episodes(conn, series, [old], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [{**old, "tmdb_episode_id": 900}], LATER)
    rows = store.list_episodes(conn, series)
    assert [(r["id"], r["tmdb_episode_id"]) for r in rows] == [(ep, 900)]
    assert ep not in _wanted_ids(conn) and store.episodes_for_review(conn) == []


def test_the_engine_start_gives_back_the_episodes_held_only_for_being_unlisted(conn, series):
    from mediaman.domain.engine import restart

    ep = store.add_episode(conn, series, 1, 1)
    conn.execute(
        "UPDATE engine_episodes SET gone_from_source_at = ?, numbering_review = 1,"
        " review_set_by_refresh = 1, review_reason = 'the source no longer lists this episode'",
        (NOW,),
    )
    conn.commit()
    restart.reconcile(conn, now=LATER)
    assert ep in _wanted_ids(conn)


@pytest.mark.parametrize("left_out", ["title", "air_date_utc"])
def test_a_filed_episode_reissued_without_its_title_or_date_keeps_its_file(conn, series, left_out):
    old = _ep(100, 1, 1, title="Alpha", air_date_utc="2020-01-01")
    store.refresh_episodes(conn, series, [old], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    new = {k: v for k, v in old.items() if k != left_out} | {"tmdb_episode_id": 900}
    store.refresh_episodes(conn, series, [new], LATER)
    rows = store.list_episodes(conn, series)
    assert [(r["id"], r["tmdb_episode_id"], r["title"]) for r in rows] == [(ep, 900, "Alpha")]
    assert ep not in _wanted_ids(conn)


def test_an_episode_with_no_title_or_date_at_a_filed_episodes_number_is_not_fetched(conn, series):
    old = _ep(100, 1, 1, title="Alpha", air_date_utc="2020-01-01")
    store.refresh_episodes(conn, series, [old], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(900, 1, 1, title="Episode 1")], LATER)
    now = datetime(2026, 6, 1, tzinfo=UTC)
    assert planner.wanted_lists(conn, now).missing == ()
    assert [r["id"] for r in store.episodes_for_review(conn, series)] == [ep]


def _filed_and_a_nameless_newcomer(conn, series):
    """A filed episode the source now lists under another id, with no title or date."""
    old = _ep(100, 1, 1, title="Alpha", air_date_utc="2020-01-01")
    store.refresh_episodes(conn, series, [old], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(900, 1, 1, title="Episode 1")], LATER)
    return ep


def test_a_nameless_newcomer_that_gets_the_filed_episodes_title_and_date_is_that_episode(
    conn, series
):
    ep = _filed_and_a_nameless_newcomer(conn, series)
    named = _ep(900, 1, 1, title="Alpha", air_date_utc="2020-01-01")
    store.refresh_episodes(conn, series, [named], LATER)
    rows = store.list_episodes(conn, series)
    assert [(r["id"], r["tmdb_episode_id"]) for r in rows] == [(ep, 900)]
    assert _wanted_ids(conn) == set() and store.episodes_for_review(conn) == []


@pytest.mark.parametrize("stopped", [False, True], ids=["left-alone", "stopped-by-a-person"])
def test_a_nameless_newcomer_that_gets_its_own_title_is_wanted_as_the_show_says(
    conn, series, stopped
):
    _filed_and_a_nameless_newcomer(conn, series)
    if stopped:
        conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE tmdb_episode_id = 900")
        conn.commit()
    named = _ep(900, 1, 1, title="Beta", air_date_utc="2999-01-01")
    store.refresh_episodes(conn, series, [named], LATER)
    new = next(r for r in store.list_episodes(conn, series) if r["tmdb_episode_id"] == 900)
    assert (new["id"] in _wanted_ids(conn)) is not stopped


@pytest.mark.parametrize(
    "told", [{"title": "Beta"}, {"air_date_utc": "2020-03-01"}], ids=["title", "date"]
)
def test_an_episode_that_differs_from_the_filed_one_at_its_number_is_another_one(
    conn, series, told
):
    old = _ep(100, 1, 1, title="Alpha", air_date_utc="2020-01-01")
    store.refresh_episodes(conn, series, [old], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(900, 1, 1, **told)], LATER)
    assert sorted(r["tmdb_episode_id"] for r in store.list_episodes(conn, series)) == [100, 900]


@pytest.mark.parametrize("numbering", ["source", "frozen"])
def test_a_number_is_no_longer_told_as_taken_once_the_newcomer_is_gone(conn, numbering):
    series = store.add_series(
        conn, tmdb_id=2, title="Example Show", now=NOW,
        numbering_source="frozen" if numbering == "frozen" else "tmdb",
    )  # fmt: skip
    ep = store.add_episode(
        conn, series, 1, 1, tmdb_episode_id=100, title="Alpha", air_date_utc="2020-01-01"
    )
    if numbering == "source":
        store.add_episode_file(conn, ep, "a.mkv", NOW)
    newcomer = _ep(900, 1, 1, title="Beta", air_date_utc="2021-01-01")
    other = _ep(101, 1, 2, frozen_new=True)
    store.refresh_episodes(conn, series, [newcomer, other], LATER)
    assert [r["id"] for r in store.episodes_for_review(conn, series)] == [ep]

    taken = store.get_episode(conn, ep)["review_reason"]
    store.refresh_episodes(conn, series, [other], LATER)

    row = store.get_episode(conn, ep)
    # Still a person's to settle, but it no longer says that another episode has the number.
    assert row["numbering_review"] == 1 and row["review_reason"] != taken


@pytest.mark.parametrize("steps", [1, 2], ids=["named-at-once", "title-before-date"])
@pytest.mark.parametrize(
    ("policy", "date", "wanted_then"),
    [
        ("future", "2999-01-01", True),
        ("future", "2000-01-01", False),
        ("none", "2999-01-01", False),
    ],
)
def test_a_nameless_newcomer_is_decided_again_once_dated_on_a_show_wanting_new_episodes(
    conn, policy, date, wanted_then, steps
):
    series = store.add_series(conn, tmdb_id=2, title="Example Show", now=NOW, monitor_new=policy)
    _filed_and_a_nameless_newcomer(conn, series)
    named = _ep(900, 1, 1, title="Beta", air_date_utc=date)
    if steps == 2:
        store.refresh_episodes(conn, series, [_ep(900, 1, 1, title="Beta")], LATER)
    store.refresh_episodes(conn, series, [named], LATER)
    new = next(r for r in store.list_episodes(conn, series) if r["tmdb_episode_id"] == 900)
    assert bool(new["monitored"]) is wanted_then


@pytest.mark.parametrize("stopped", [False, True], ids=["left-alone", "stopped-by-a-person"])
def test_a_newcomer_a_person_stopped_stays_stopped_as_the_filed_episode(conn, series, stopped):
    ep = _filed_and_a_nameless_newcomer(conn, series)
    if stopped:
        conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE tmdb_episode_id = 900")
        conn.commit()
    named = _ep(900, 1, 1, title="Alpha", air_date_utc="2020-01-01")
    store.refresh_episodes(conn, series, [named], LATER)
    assert bool(store.get_episode(conn, ep)["monitored"]) is not stopped


def test_a_refresh_writes_only_the_episodes_that_changed(conn, series):
    listed = [_ep(100, 1, 1, title="One"), _ep(101, 1, 2, title="Two", disputed=False)]
    for _ in range(2):  # the second notes where the source has each
        store.refresh_episodes(conn, series, listed, NOW)
    conn.execute("CREATE TEMP TABLE written (title TEXT)")
    conn.execute(
        "CREATE TEMP TRIGGER note AFTER UPDATE ON engine_episodes"
        " BEGIN INSERT INTO written VALUES (NEW.title); END"
    )
    conn.commit()
    listed[1] = _ep(101, 1, 2, title="Two, renamed", disputed=False)
    store.refresh_episodes(conn, series, listed, LATER)
    assert [r["title"] for r in conn.execute("SELECT title FROM written")] == ["Two, renamed"]


def test_a_new_title_keeps_clear_of_a_folder_plex_names_its_own_way(conn):
    root = store.add_root_folder(conn, "tv", "/tv", "2026-03-01T12:00:00+00:00")
    config_store.set_library_settings(conn, "1", kind="tv", root_folder_id=root)
    insert_settings(conn, setup_plex_locations='{"1": ["/data/shows"]}')
    insert_media_item(
        conn, id="t", plex_library_id=1, file_path="/data/shows/Harbour Lights/Season 1"
    )

    folder = store.free_folder(conn, "tv", root, "Harbour Lights", year=2020, tmdb_id=5)

    assert folder == "Harbour Lights (2020)"
