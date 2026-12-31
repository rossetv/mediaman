"""The title store: files and unknown quality, safe paths, and refresh that keeps files."""

from __future__ import annotations

import pytest

from mediaman.domain.engine import config_store, state
from mediaman.domain.engine.library import places, store
from tests.helpers.factories import insert_media_item, insert_settings
from tests.helpers.import_steps import begin_step

NOW = "2026-01-01T12:00:00+00:00"
LATER = "2026-02-01T12:00:00+00:00"


def _ep(tmdb: int, season: int, number: int, **extra):
    return {"tmdb_episode_id": tmdb, "season_number": season, "episode_number": number, **extra}


@pytest.fixture
def series(conn):
    return store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)


def _film_at_home(conn):
    home = store.add_root_folder(conn, "movie", "/disks/media/films", NOW)
    other = store.add_root_folder(conn, "movie", "/disks/garage/films", NOW)
    movie = store.add_movie(
        conn, tmdb_id=9, title="Film", now=NOW, root_folder_id=home, path="Film (2000)"
    )
    return home, other, movie


def test_a_title_whose_home_changes_keeps_the_places_of_its_files_and_download(conn):
    home, other, movie = _film_at_home(conn)
    file = store.record_movie_file(conn, movie, "Film.mkv", NOW)
    conn.execute(
        "INSERT INTO engine_grabs (id, tracking_id, kind, title_id, release_title, origin,"
        " state_since, created_at, updated_at) VALUES (1, 't', 'movie', ?, 'r', 'press', ?, ?, ?)",
        (movie, NOW, NOW, NOW),
    )
    conn.execute("INSERT INTO engine_grab_items (grab_id, movie_id) VALUES (1, ?)", (movie,))
    conn.commit()

    store.set_title_path(conn, "movie", movie, other, "Film")

    assert places.file_path(conn, "movie", file) == "/disks/media/films/Film (2000)/Film.mkv"
    assert places.root_of_grab(conn, 1).id == home
    assert store.get_title_path(conn, "movie", movie) == "/disks/garage/films/Film"


def test_a_folder_a_file_lies_in_is_not_removed(conn):
    _home, other, movie = _film_at_home(conn)
    store.add_movie_file(conn, movie, "Film.mkv", NOW, root_folder_id=other)

    with pytest.raises(store.RootFolderInUse):
        store.remove_root_folder(conn, other)


def test_the_row_of_a_parted_file_stays_when_a_replaced_file_is_dropped(conn):
    _home, _other, movie = _film_at_home(conn)
    file = store.add_movie_file(conn, movie, "Film.mkv", NOW)
    conn.execute("UPDATE engine_movies SET file_id = NULL")
    conn.execute(
        "INSERT INTO engine_parted_files (kind, slot_id, file_id, parted_at, why)"
        " VALUES ('movie', ?, ?, ?, 'gone')",
        (movie, file, NOW),
    )
    conn.commit()

    store.remove_file(conn, "movie", file)

    assert store.get_movie_file(conn, file) is not None


def test_a_folder_taken_on_another_disk_of_the_library_is_not_free(conn):
    home, other, movie = _film_at_home(conn)
    store.set_title_path(conn, "movie", movie, other, "Heist")
    conn.execute(
        "INSERT INTO engine_disks (id, name, path, shared, added_at)"
        " VALUES (1, 'garage', '/disks/garage', 1, ?)",
        (NOW,),
    )
    conn.execute(
        "UPDATE engine_root_folders SET disk_id = 1, plex_library_id = '1' WHERE id = ?", (other,)
    )
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=home)

    assert store.free_folder(conn, "movie", home, "Heist", year=2001, tmdb_id=2) == "Heist (2001)"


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


def test_an_episode_the_source_lacks_keeps_its_number(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 2), _ep(102, 1, 3)], NOW)
    with_file, without, _ = (r["id"] for r in store.list_episodes(conn, series))
    store.add_episode_file(conn, with_file, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(102, 1, 3)], LATER)
    kept = store.get_episode(conn, with_file)
    assert kept["gone_from_source_at"] == LATER
    assert store.get_episode(conn, without)["gone_from_source_at"] == LATER
    assert without not in _wanted_ids(conn)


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


@pytest.mark.parametrize("asked_for", [(1, 2), (2,)])
def test_an_episode_nobody_wants_stays_so_at_the_number_of_a_wanted_one_the_source_drops(
    conn, asked_for
):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, monitor_new="none")
    store.add_season(conn, sid, 1)
    ids = [
        store.add_episode(conn, sid, 1, n, tmdb_episode_id=n, monitored=int(n in asked_for))
        for n in (1, 2, 3)
    ]
    store.refresh_episodes(conn, sid, [_ep(1, 1, 1), _ep(3, 1, 2)], LATER)
    assert _wanted_ids(conn) == ({ids[0]} if 1 in asked_for else set())
    assert len(store.list_episodes(conn, sid)) == 2


def test_a_wanted_episode_that_shifts_onto_another_wanted_ones_number_leaves_one_of_them(conn):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW)
    ids = [store.add_episode(conn, sid, 1, n, tmdb_episode_id=n) for n in (1, 2, 3)]
    store.refresh_episodes(conn, sid, [_ep(1, 1, 1), _ep(3, 1, 2)], LATER)
    assert [r["id"] for r in store.list_episodes(conn, sid)] == ids[:2]
    assert _wanted_ids(conn) == set(ids[:2])


def test_two_downloads_under_way_for_episodes_the_source_makes_one_stay_as_they_are(conn, series):
    listed = [_ep(n, 1, n, title="The Tide", air_date_utc="2020-01-01") for n in (1, 2)]
    store.refresh_episodes(conn, series, listed, NOW)
    first, second = (r["id"] for r in store.list_episodes(conn, series))
    _grab(conn, [first], tracking="t1")
    _grab(conn, [second], tracking="t2")
    store.refresh_episodes(conn, series, [{**listed[1], "episode_number": 1}], LATER)
    assert store.held_episodes(conn, series) == {first, second}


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
    conn.execute("UPDATE engine_series SET numbering_source = 'frozen'")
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
def test_two_rows_sharing_an_id_listed_once_are_both_kept(conn, series, with_files):
    a, b = _shared_pair(conn, series)
    if with_files:
        store.add_episode_file(conn, a, "a.mkv", NOW)
        store.add_episode_file(conn, b, "b.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 1, 2)], LATER)
    assert _numbers(conn, a, b) == [(1, 1), (1, 2)]


@pytest.mark.parametrize("with_files", [False, True])
def test_two_rows_sharing_an_id_that_match_no_listed_number_keep_theirs(conn, series, with_files):
    a, b = _shared_pair(conn, series)
    if with_files:
        store.add_episode_file(conn, a, "a.mkv", NOW)
        store.add_episode_file(conn, b, "b.mkv", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 3, 3)], LATER)
    assert _numbers(conn, a, b) == [(1, 1), (1, 2)]
    assert _wanted_ids(conn) == (set() if with_files else {a, b})


def test_a_source_listing_one_id_twice_does_not_collapse_one_row_onto_the_other(conn, series):
    ep = store.add_episode(conn, series, 1, 2, tmdb_episode_id=100)
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(100, 1, 2)], LATER)
    rows = store.list_episodes(conn, series)
    assert [(r["season_number"], r["episode_number"]) for r in rows] == [(1, 1), (1, 2)]
    assert store.get_episode(conn, ep)["episode_number"] == 2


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


def _anime_numbered_2_and_unnumbered(conn):
    series = store.add_series(conn, tmdb_id=7, title="A", now=NOW, series_type="anime")
    store.refresh_episodes(conn, series, [_ep(100, 1, 1, absolute_number=2), _ep(101, 1, 2)], NOW)
    return series, [r["id"] for r in store.list_episodes(conn, series)]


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


# --- the source's number stands -------------------------------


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
    assert unfiled in _wanted_ids(conn)


def _filed(conn, series, *listed):
    """The rows of *listed*, by TMDB id, each with a file of its own."""
    store.refresh_episodes(conn, series, listed, NOW)
    ids = {r["tmdb_episode_id"]: r["id"] for r in store.list_episodes(conn, series)}
    files = {t: store.add_episode_file(conn, i, f"{t}.mkv", NOW) for t, i in ids.items()}
    return ids, files


@pytest.mark.parametrize("source", ["tmdb", "frozen"])
def test_an_episode_the_sources_disagree_on_is_wanted(conn, source):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, numbering_source=source)
    listed = [_ep(100, 1, 1, disputed=True, frozen_new=True), _ep(101, 1, 2, frozen_new=True)]
    for _ in range(2):
        store.refresh_episodes(conn, sid, listed, LATER)
    assert _wanted_ids(conn) == {r["id"] for r in store.list_episodes(conn, sid)}


def test_the_row_of_a_number_the_source_drops_goes_once_its_download_is_over(conn, series):
    store.refresh_episodes(conn, series, [_ep(100, 1, 1)], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    grab = _grab(conn, [ep])
    store.refresh_episodes(conn, series, [_ep(100, 1, 2)], LATER)
    assert store.held_episodes(conn, series) == {ep} and _numbers(conn, ep) == [(1, 1)]
    state.set_grab_state(conn, grab, "failed", NOW)
    store.refresh_episodes(conn, series, [_ep(100, 1, 2)], LATER)
    assert [r["episode_number"] for r in store.list_episodes(conn, series)] == [2]


@pytest.mark.parametrize("stored", [True, False])
def test_of_two_episodes_the_source_gives_one_number_one_is_wanted_there(conn, series, stored):
    if stored:
        ids, files = _filed(conn, series, _ep(101, 1, 1))
    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 1)], LATER)
    [row] = store.list_episodes(conn, series)
    assert row["tmdb_episode_id"] == (101 if stored else 100)
    assert _wanted_ids(conn) == (set() if stored else {row["id"]})


def test_an_absolute_number_two_episodes_have_stays_with_the_one_the_source_gives_it(conn):
    sid = store.add_series(conn, tmdb_id=7, title="A", now=NOW, series_type="anime")
    store.refresh_episodes(conn, sid, [_ep(100, 1, 1, absolute_number=2), _ep(101, 1, 2)], NOW)
    store.refresh_episodes(conn, sid, [_ep(100, 1, 1), _ep(101, 1, 2, absolute_number=2)], LATER)
    rows = store.list_episodes(conn, sid)
    assert [r["absolute_number"] for r in rows] == [None, 2]
    assert _wanted_ids(conn) == {r["id"] for r in rows}


@pytest.mark.parametrize("taken", [False, True])
def test_a_new_episode_a_frozen_series_cannot_place_is_wanted_at_the_sources_number(conn, taken):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, numbering_source="frozen")
    if taken:
        store.add_episode(conn, sid, 2, 9, monitored=0)
    store.show_unplaced(conn, sid, 2, 9, NOW, tmdb_episode_id=100)
    assert [_numbers(conn, i) for i in _wanted_ids(conn)] == ([] if taken else [[(2, 9)]])


def test_a_refresh_of_a_missing_series_raises_lookup_error(conn):
    with pytest.raises(LookupError):
        store.refresh_episodes(conn, 99, [_ep(1, 1, 1)], NOW)
    with pytest.raises(LookupError):
        store.refresh_episodes(conn, 99, [], NOW)


def test_a_new_special_starts_unwanted(conn, series):
    store.refresh_episodes(conn, series, [_ep(1, 0, 1), _ep(2, 1, 1)], NOW)
    assert [r["monitored"] for r in store.list_episodes(conn, series)] == [0, 1]


def test_an_episode_a_frozen_source_no_longer_lists_is_still_wanted(conn):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, numbering_source="frozen")
    special = store.add_episode(conn, sid, 0, 1, tvdb_episode_id=10, monitored=0)
    listed = store.add_episode(conn, sid, 1, 1, tvdb_episode_id=11)
    lacked = store.add_episode(conn, sid, 1, 2, tvdb_episode_id=12)
    filed = store.add_episode(conn, sid, 1, 3, tvdb_episode_id=13)
    store.add_episode_file(conn, filed, "a.mkv", NOW)
    store.refresh_episodes(conn, sid, [{"tvdb_episode_id": 11, "season_number": 1,
                                        "episode_number": 1}], LATER)  # fmt: skip
    assert {listed, lacked} <= _wanted_ids(conn) and special not in _wanted_ids(conn)
    assert store.get_episode(conn, filed)["file_id"] is not None


def test_a_frozen_series_adds_a_new_episode_only_where_no_row_holds_its_number(conn):
    sid = store.add_series(conn, tmdb_id=3, title="F", now=NOW, numbering_source="frozen")
    store.add_episode(conn, sid, 1, 1, tvdb_episode_id=11)
    listed = [
        {"tvdb_episode_id": 11, "season_number": 1, "episode_number": 1},
        _ep(901, 1, 1, frozen_new=True),
        _ep(902, 1, 2, frozen_new=True, title="Next One"),
    ]
    store.refresh_episodes(conn, sid, listed, LATER)
    rows = store.list_episodes(conn, sid)
    assert [(r["episode_number"], r["tmdb_episode_id"]) for r in rows] == [(1, None), (2, 902)]
    assert rows[1]["id"] in _wanted_ids(conn)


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
    step = begin_step(conn, gid, "/in/new.mkv", NOW, old_file_id=old)
    store.add_episode_file(conn, ep, "new.mkv", NOW)
    for next_step in ("transferring", "verified"):
        state.advance_import_step(conn, step, next_step, NOW)
        with pytest.raises(ValueError):
            store.remove_file(conn, "episode", old)
    state.advance_import_step(conn, step, "done", NOW)
    store.remove_file(conn, "episode", old)
    assert store.get_episode_file(conn, old) is None


def _waits_for(conn, file_id):
    return store.get_episode_file(conn, file_id)["replaced_by"]


def test_the_record_says_what_replaced_each_old_file_that_nothing_has_any_more(conn, series):
    one, two = (store.add_episode(conn, series, 1, n) for n in (1, 2))
    both = store.add_episode_file(conn, [one, two], "both.mkv", NOW)
    first = store.record_episode_file(conn, [one], "one.mkv", NOW, old=[both])
    assert _waits_for(conn, both) is None  # the second episode still has it

    second = store.record_episode_file(conn, [two], "two.mkv", NOW, old=[both])

    assert _waits_for(conn, both) == second
    assert _waits_for(conn, first) is _waits_for(conn, second) is None


def test_a_file_that_waits_is_handed_on_as_the_one_that_replaced_it_goes(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    oldest = store.add_episode_file(conn, ep, "1.mkv", NOW)
    older = store.record_episode_file(conn, [ep], "2.mkv", NOW, old=[oldest])
    new = store.record_episode_file(conn, [ep], "3.mkv", NOW, old=[older])

    store.remove_file(conn, "episode", older)
    assert _waits_for(conn, oldest) == new

    conn.execute("UPDATE engine_episodes SET file_id = NULL")
    conn.commit()
    store.remove_file(conn, "episode", new)
    assert _waits_for(conn, oldest) == 0


@pytest.mark.parametrize("under_way", [True, False])
def test_a_file_of_two_episodes_made_one_stays_on_record_while_an_import_is_under_way(
    conn, series, under_way
):
    one, two = (store.add_episode(conn, series, 1, n) for n in (1, 2))
    first = store.add_episode_file(conn, one, "1.mkv", NOW)
    second = store.add_episode_file(conn, two, "2.mkv", NOW, size_bytes=1)
    twin = store.add_episode(conn, series, 1, 3)
    store.add_episode_file(conn, twin, "better.mkv", NOW, size_bytes=2)
    # The import replaces both files, and its step names the first alone.
    step = begin_step(conn, _grab(conn, [one, two]), "/in/both.mkv", NOW, old_file_id=first)
    if not under_way:
        state.advance_import_step(conn, step, "failed", NOW)
    conn.execute("UPDATE engine_episodes SET episode_number = 2 WHERE id = ?", (twin,))
    conn.commit()

    store.refresh_episodes(conn, series, [_ep(100, 1, 1), _ep(101, 1, 2)], LATER)

    assert store.get_episode(conn, two) is None
    assert (store.get_episode_file(conn, second) is not None) is under_way


def test_an_open_movie_import_step_does_not_hold_an_episode_file_of_the_same_id(conn, series):
    ep = store.add_episode(conn, series, 1, 1)
    old = store.add_episode_file(conn, ep, "old.mkv", NOW)
    store.add_episode_file(conn, ep, "new.mkv", NOW)
    mid = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    begin_step(conn, _grab(conn, movie=mid), "/in/m.mkv", NOW, old_file_id=old)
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


def test_a_filed_episode_reissued_under_a_new_id_is_not_fetched_again(conn, series):
    old = _ep(100, 1, 1, title="Alpha", air_date_utc="2020-01-01")
    store.refresh_episodes(conn, series, [old], NOW)
    ep = store.list_episodes(conn, series)[0]["id"]
    store.add_episode_file(conn, ep, "a.mkv", NOW)
    store.refresh_episodes(conn, series, [{**old, "tmdb_episode_id": 900}], LATER)
    rows = store.list_episodes(conn, series)
    assert [(r["id"], r["tmdb_episode_id"]) for r in rows] == [(ep, 900)]
    assert ep not in _wanted_ids(conn)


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
