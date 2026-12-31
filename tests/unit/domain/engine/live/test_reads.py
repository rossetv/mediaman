"""The engine's read side over real tables."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import (
    EpisodeRef,
    Overrides,
    TitleKey,
    TitleStatus,
    UnknownTitle,
)
from mediaman.domain.engine.decide import planner
from mediaman.domain.engine.library import presence, store, wanted
from mediaman.domain.engine.live import reads
from mediaman.domain.library import catalog

STAMP = "2026-03-01T12:00:00+00:00"
NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
SHOW = TitleKey("tv", 11)
FILM = TitleKey("movie", 21)


@pytest.fixture
def tv_root(conn):
    return store.add_root_folder(conn, "tv", "/media/tv", STAMP)


@pytest.fixture
def show(conn, tv_root):
    """Season 1: ep1 aired with a file, ep2 aired no file, ep3 airs later."""
    sid = store.add_series(conn, tmdb_id=11, title="Example Show", now=STAMP, tvdb_id=99)
    store.set_title_path(conn, "series", sid, tv_root, "Example Show")
    e1 = store.add_episode(conn, sid, 1, 1, air_date_utc="2026-03-01")
    store.add_episode(conn, sid, 1, 2, air_date_utc="2026-03-08T20:00:00+00:00")
    store.add_episode(conn, sid, 1, 3, air_date_utc="2026-03-20")
    store.add_episode_file(conn, e1, "S01E01.mkv", STAMP, size_bytes=5, quality_name="WEB 1080p")
    return sid


def _grab(conn, kind, title_id, tracking, st, size=100, **ids):
    gid = state.begin_grab(
        conn, tracking_id=tracking, kind=kind, title_id=title_id, release_title="r",
        origin="press", now=STAMP, size_bytes=size, **ids,
    )  # fmt: skip
    conn.execute("UPDATE engine_grabs SET state = ? WHERE id = ?", (st, gid))
    conn.commit()


def test_a_partly_filled_show_is_partial_with_its_season_counts(conn, show):
    got = reads.states(conn, [SHOW, FILM], NOW)
    assert list(got) == [SHOW]
    st = got[SHOW]
    assert st.status is TitleStatus.PARTIAL and st.progress is None and not st.evicted
    season = st.seasons[0]
    assert (season.episodes, season.aired, season.with_file, season.missing) == (3, 2, 1, 1)
    assert season.next_airing == date(2026, 3, 20)


def test_an_episode_with_an_air_time_counts_as_aired_from_that_moment(conn, show):
    for number, stamp in enumerate(
        ("2026-03-10T11:00:00Z", "2026-03-10T13:00:00+00:00", "2026-03-10T08:00:00-05:00"), 1
    ):
        store.add_episode(conn, show, 2, number, air_date_utc=stamp)

    two = reads.states(conn, [SHOW], NOW)[SHOW].seasons[1]

    assert (two.number, two.aired, two.next_airing) == (2, 1, date(2026, 3, 10))


def test_download_progress_uses_the_bytes_the_client_has_left(conn, show):
    eps = [r["id"] for r in store.list_episodes(conn, show) if r["episode_number"] == 2]
    _grab(conn, "tv", show, "t1", "downloading", size=200, episode_ids=eps)
    st = reads.states(conn, [SHOW], NOW, {"t1": 50})[SHOW]
    assert st.progress == 75
    # Partial wins over downloading, as for a show with some files.
    assert st.status is TitleStatus.PARTIAL


def test_a_movie_is_queued_then_in_library_and_evicted_is_reported(conn):
    mid = store.add_movie(conn, tmdb_id=21, title="Example Film", now=STAMP)
    assert reads.states(conn, [FILM], NOW)[FILM].status is TitleStatus.QUEUED
    _grab(conn, "movie", mid, "m1", "held", movie_id=mid)
    assert reads.states(conn, [FILM], NOW)[FILM].status is TitleStatus.NEEDS_ATTENTION
    conn.execute("UPDATE engine_grabs SET state = 'cancelled'")
    store.add_movie_file(conn, mid, "film.mkv", STAMP)
    assert reads.states(conn, [FILM], NOW)[FILM].status is TitleStatus.IN_LIBRARY
    conn.execute("UPDATE engine_movies SET monitored = 0, evicted_at = ?", (STAMP,))
    got = reads.states(conn, [FILM], NOW)[FILM]
    assert got.evicted and got.status is TitleStatus.IN_LIBRARY


def test_nothing_wanted_and_nothing_there_is_not_wanted(conn):
    store.add_movie(conn, tmdb_id=21, title="Example Film", now=STAMP, monitored=0)
    assert reads.states(conn, [FILM], NOW)[FILM].status is TitleStatus.NOT_WANTED


def test_title_for_prefers_the_folder_that_holds_the_path_over_the_id(conn, tv_root, show):
    other = store.add_series(conn, tmdb_id=12, title="Other", now=STAMP)
    store.set_title_path(conn, "series", other, tv_root, "Other")
    got = reads.title_for(conn, "tv", tmdb_id=12, path="/media/tv/Example Show/Season 1/a.mkv")
    assert got is not None and got.key == SHOW
    assert got.folder == "/media/tv/Example Show" and got.tvdb_id == 99 and not got.anime
    assert reads.title_for(conn, "tv", path="/media/tv/Example Showtime/a.mkv") is None
    assert reads.title_for(conn, "tv", tvdb_id=99).key == SHOW  # type: ignore[union-attr]
    assert reads.title_for(conn, "movie", tmdb_id=11) is None


def test_title_for_tells_two_titles_in_one_folder_apart_by_their_ids(conn, tv_root, show):
    other = store.add_series(conn, tmdb_id=12, title="Example Show", now=STAMP, tvdb_id=98)
    store.set_title_path(conn, "series", other, tv_root, "Example Show")
    path = "/media/tv/Example Show/Season 1/a.mkv"

    assert reads.title_for(conn, "tv", tmdb_id=12, path=path).key == TitleKey("tv", 12)  # type: ignore[union-attr]
    assert reads.title_for(conn, "tv", tvdb_id=98, path=path).key == TitleKey("tv", 12)  # type: ignore[union-attr]
    assert reads.title_for(conn, "tv", tvdb_id=99, path=path).key == SHOW  # type: ignore[union-attr]


def test_titles_for_answers_as_title_for_does_one_at_a_time(conn, tv_root, show):
    anime = store.add_root_folder(conn, "anime", "/media/anime", STAMP)
    films = store.add_root_folder(conn, "movie", "/media/films", STAMP)
    for tmdb_id, tvdb_id, root, path in (
        (12, 98, tv_root, "Example Show"),  # one folder, two shows
        (13, 98, tv_root, "Kids"),  # one TVDB id, two shows
        (14, None, anime, "Cartoon"),
        (15, 97, tv_root, "Kids/Cartoon"),  # a folder inside another
        (16, 96, anime, None),
        (17, None, tv_root, "Loose"),
        (18, None, tv_root, "Rootless"),
    ):
        sid = store.add_series(conn, tmdb_id=tmdb_id, title="T", now=STAMP, tvdb_id=tvdb_id)
        if path is not None:
            store.set_title_path(conn, "series", sid, root, path)
    for tmdb_id, path in ((21, "Film"), (22, "Film/Extra"), (23, None)):
        mid = store.add_movie(conn, tmdb_id=tmdb_id, title="F", now=STAMP)
        if path is not None:
            store.set_title_path(conn, "movie", mid, films, path)
    conn.execute("UPDATE engine_series SET root_folder_id = NULL WHERE path = 'Rootless'")
    paths = [None, "/media/tv/Rootless/a.mkv", "/media/tv/Example Show/Season 1/a.mkv", "/media/tv/Kids/Cartoon/a.mkv",
             "/media/tv/Kids/x/../Cartoon", "/media/tv/Loose/a.mkv", "/media/anime/Cartoon/a.mkv",
             "/media/films/Film/Extra/a.mkv",
             "/media/films/Film/a.mkv", "/media/films/film", "/elsewhere/Example Show"]  # fmt: skip
    asks = [
        (kind, tmdb_id, tvdb_id, path)
        for kind in ("tv", "movie")
        for tmdb_id in (None, 11, 12, 15, 16, 22, 23, 404)
        for tvdb_id in (None, 99, 98, 96, 404)
        for path in paths
    ]

    one_by_one = tuple(
        reads.title_for(conn, kind, tmdb_id=tmdb_id, tvdb_id=tvdb_id, path=path)
        for kind, tmdb_id, tvdb_id, path in asks
    )

    assert reads.titles_for(conn, asks) == one_by_one
    assert len({t.key for t in one_by_one if t}) == 10


def test_title_for_reads_overrides(conn, tv_root):
    store.add_series(
        conn, tmdb_id=12, title="Other", now=STAMP, series_type="anime",
        profile_overrides='{"refused_terms": ["cam"], "dolby_vision_allowed": 0}',
    )  # fmt: skip
    got = reads.title_for(conn, "tv", tmdb_id=12)
    assert got is not None and got.anime
    assert got.overrides == Overrides(None, ("cam",), False)


def test_the_calendar_lists_wanted_episodes_in_range_by_date(conn, show):
    got = reads.calendar(conn, date(2026, 3, 5), date(2026, 3, 20))
    assert [(e.date, e.episode) for e in got] == [
        (date(2026, 3, 8), EpisodeRef(1, 2)),
        (date(2026, 3, 20), EpisodeRef(1, 3)),
    ]
    conn.execute("UPDATE engine_seasons SET monitored = 0")
    assert reads.calendar(conn, date(2026, 3, 1), date(2026, 3, 31)) == ()


def test_landing_counts_active_downloads_by_root_and_skips_finished(conn, show):
    ep = [r["id"] for r in store.list_episodes(conn, show) if r["episode_number"] == 2]
    _grab(conn, "tv", show, "t1", "downloading", size=300, episode_ids=ep)
    ep3 = [r["id"] for r in store.list_episodes(conn, show) if r["episode_number"] == 3]
    _grab(conn, "tv", show, "t2", "failed", size=900, episode_ids=ep3)
    got = reads.landing_by_disk(conn)
    assert list(got) == ["/media/tv"]
    (landing,) = got["/media/tv"]
    assert (landing.ref, landing.bytes, landing.folder) == ("t1", 300, "/media/tv/Example Show")


def test_files_of_gives_paths_with_their_episodes_and_checks_the_season(conn, tv_root, show):
    eps = {r["episode_number"]: r["id"] for r in store.list_episodes(conn, show)}
    store.add_episode_file(conn, [eps[2], eps[3]], "S01E02-03.mkv", STAMP)
    files = reads.files_of(conn, SHOW)
    assert [f.path for f in files] == [
        "/media/tv/Example Show/S01E01.mkv",
        "/media/tv/Example Show/S01E02-03.mkv",
    ]
    assert files[0].quality == "WEB 1080p" and files[1].episodes == (
        EpisodeRef(1, 2),
        EpisodeRef(1, 3),
    )
    assert reads.files_of(conn, SHOW, 1) == files
    with pytest.raises(ValueError):
        reads.files_of(conn, SHOW, 7)
    with pytest.raises(UnknownTitle):
        reads.files_of(conn, TitleKey("tv", 404))


def test_a_file_names_the_release_it_was_imported_from_and_one_without_names_none(
    conn, tv_root, show
):
    eps = {r["episode_number"]: r["id"] for r in store.list_episodes(conn, show)}
    store.add_episode_file(
        conn, eps[2], "S01E02.mkv", STAMP, release_title="Example.Show.S01E02.1080p-GRP"
    )

    files = {f.path.rsplit("/", 1)[1]: f for f in reads.files_of(conn, SHOW)}

    assert files["S01E02.mkv"].release_name == "Example.Show.S01E02.1080p-GRP"
    assert files["S01E01.mkv"].release_name == ""


def test_a_file_says_whether_the_engine_downloaded_it_and_from_where(conn, tv_root, show):
    eps = {r["episode_number"]: r["id"] for r in store.list_episodes(conn, show)}
    conn.execute(
        "INSERT INTO engine_indexers (id, name, base_url, api_key, added_at)"
        " VALUES (3, 'Example Index', 'https://indexer.example', 'k', ?)",
        (STAMP,),
    )
    conn.commit()
    _grab(conn, "tv", show, "t1", "imported", episode_ids=[eps[2]], indexer_id=3)
    grab_id = conn.execute("SELECT id FROM engine_grabs").fetchone()[0]
    store.add_episode_file(conn, eps[2], "S01E02.mkv", STAMP, imported_from_grab_id=grab_id)

    taken_over, downloaded = reads.files_of(conn, SHOW)

    assert (taken_over.grabbed, taken_over.indexer) == (False, "")
    assert (downloaded.grabbed, downloaded.indexer) == (True, "Example Index")
    conn.execute("DELETE FROM engine_indexers")
    assert [(f.grabbed, f.indexer) for f in reads.files_of(conn, SHOW)] == [(False, ""), (True, "")]


def test_movie_files_and_imported_at_cover_every_tracked_file(conn, show):
    root = store.add_root_folder(conn, "movie", "/media/film", STAMP)
    mid = store.add_movie(conn, tmdb_id=21, title="Example Film", now=STAMP)
    store.set_title_path(conn, "movie", mid, root, "Example Film")
    store.add_movie_file(conn, mid, "film.mkv", "2026-03-02T10:00:00+00:00", size_bytes=9)
    (file,) = reads.files_of(conn, FILM)
    assert file.path == "/media/film/Example Film/film.mkv" and file.size_bytes == 9
    with pytest.raises(ValueError):
        reads.files_of(conn, FILM, 1)
    got = reads.imported_at(conn)
    assert got == {
        "/media/film/Example Film/film.mkv": datetime(2026, 3, 2, 10, tzinfo=UTC),
        "/media/tv/Example Show/S01E01.mkv": datetime(2026, 3, 1, 12, tzinfo=UTC),
    }


def test_the_calendar_lists_wanted_films_with_or_without_a_file_among_episodes(conn, show):
    def film(tmdb_id, day, **fields):
        fid = store.add_movie(conn, tmdb_id=tmdb_id, title=f"Film {tmdb_id}", now=STAMP, **fields)
        conn.execute("UPDATE engine_movies SET release_date = ? WHERE id = ?", (day, fid))
        return fid

    film(21, "2026-03-08T00:00:00.000Z")
    film(22, "2026-03-09")
    film(23, "2026-04-01")  # out of range
    film(24, "2026-03-09", monitored=0)
    filed = film(25, "2026-03-09")
    conn.execute(
        "UPDATE engine_movies SET file_id = ? WHERE id = ?",
        (store.add_movie_file(conn, filed, "f.mkv", STAMP), filed),
    )
    got = reads.calendar(conn, date(2026, 3, 5), date(2026, 3, 20))
    assert [(e.key, e.date, e.episode) for e in got] == [
        (TitleKey("tv", 11), date(2026, 3, 8), EpisodeRef(1, 2)),
        (FILM, date(2026, 3, 8), None),
        (TitleKey("movie", 22), date(2026, 3, 9), None),
        (TitleKey("movie", 25), date(2026, 3, 9), None),
        (TitleKey("tv", 11), date(2026, 3, 20), EpisodeRef(1, 3)),
    ]


def test_the_calendar_keeps_every_time_of_the_first_and_last_day_and_nothing_beyond(conn, show):
    for number, stamp in enumerate(
        (
            "2026-03-31T23:59:59+00:00",  # the day before
            "2026-04-01",
            "2026-04-01T00:00:00+00:00",
            "2026-04-03T23:59:59+00:00",
            "2026-04-03",
            "2026-04-04",  # the day after
            "2026-04-04T00:00:00+00:00",
        ),
        start=10,
    ):
        store.add_episode(conn, show, 2, number, air_date_utc=stamp)

    got = reads.calendar(conn, date(2026, 4, 1), date(2026, 4, 3))

    assert [e.episode.number for e in got] == [11, 12, 13, 14]


def test_the_calendar_reads_episodes_through_the_air_date_index(conn, show):
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    reads.calendar(conn, date(2026, 3, 5), date(2026, 3, 20))
    conn.set_trace_callback(None)

    query = next(s for s in seen if "FROM engine_episodes" in s)
    plan = " ".join(str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + query))
    assert "idx_engine_episodes_air_date" in plan


def _unlisted(conn, show, *numbers, season=1):
    marks = ", ".join("?" for _ in numbers)
    conn.execute(
        "UPDATE engine_episodes SET gone_from_source_at = ? WHERE series_id = ?"
        f" AND season_number = ? AND episode_number IN ({marks})",
        (STAMP, show, season, *numbers),
    )
    conn.commit()


@pytest.mark.parametrize("guide_lists_season", [True, False])
@pytest.mark.parametrize("settled", [True, False])
@pytest.mark.parametrize("own_numbers", [True, False])
@pytest.mark.parametrize("air", ["2025-01-08", "2026-03-05", "2999-01-01"])
def test_what_is_told_as_looked_for_is_what_is_searched_for(
    conn, tv_root, air, own_numbers, settled, guide_lists_season
):
    sid = store.add_series(conn, tmdb_id=11, title="Example Show", now=STAMP)
    store.set_title_path(conn, "series", sid, tv_root, "Example Show")
    listed = store.add_episode(conn, sid, 1, 1, air_date_utc="2025-01-01")
    dropped = store.add_episode(conn, sid, 1, 2, air_date_utc=air)
    if own_numbers:
        conn.execute("UPDATE engine_series SET numbering_source = 'frozen'")
    conn.execute(
        "UPDATE engine_episodes SET gone_from_source_at = ?, numbering_settled = ? WHERE id = ?",
        (STAMP, settled, dropped),
    )
    if not guide_lists_season:
        conn.execute(
            "UPDATE engine_episodes SET gone_from_source_at = ? WHERE id = ?", (STAMP, listed)
        )

    def on_calendar():
        return reads.calendar(conn, date(2000, 1, 1), date(2999, 1, 1))

    def both():
        searched = wanted.wanted_episodes(conn, lambda file_row, profile: False)
        return [r["id"] for r in searched], reads.states(conn, [SHOW], NOW)[SHOW].seasons[0]

    searched, season = both()
    aired = [i for i in searched if i == listed or air != "2999-01-01"]
    assert season.missing + season.sought == len(aired)
    # Nothing is counted as out that is neither here nor missing.
    assert season.aired == season.missing
    assert len(on_calendar()) == len(searched)

    conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE id = ?", (listed,))
    searched, season = both()
    assert (season.active or season.sought > 0) == bool(searched)

    # One that is here stays on the calendar, looked for or not.
    store.add_episode_file(conn, dropped, "S01E02.mkv", STAMP)
    assert EpisodeRef(1, 2) in [e.episode for e in on_calendar()]


def test_a_season_is_judged_by_what_the_source_lists_and_the_rest_is_told_apart(conn, show):
    old = store.add_episode(conn, show, 1, 4, air_date_utc="2025-06-01")
    unwanted = store.add_episode(conn, show, 1, 5, air_date_utc="2025-06-08", monitored=0)
    undated = store.add_episode(conn, show, 1, 6)
    conn.execute("DELETE FROM engine_episodes WHERE episode_number IN (2, 3)")
    # One with its own numbers, which the source need not list.
    conn.execute("UPDATE engine_series SET numbering_source = 'frozen'")
    _unlisted(conn, show, 4, 5, 6)

    state = reads.states(conn, [SHOW], NOW)[SHOW]
    [season] = state.seasons

    assert (state.status, season.episodes, season.missing) == (TitleStatus.IN_LIBRARY, 1, 0)
    assert catalog.season_held(season)
    assert (season.unlisted, season.sought) == (3, 1)
    assert [e.episode.number for e in reads.episodes(conn, SHOW, NOW, 1)] == [1]
    # The search for it goes on all the same.
    assert planner.wanted_lists(conn, NOW).missing[0].slots == (old,)
    assert {old, undated, unwanted} <= {r["id"] for r in store.list_episodes(conn, show)}


@pytest.mark.parametrize(
    ("air", "missing", "unlisted"),
    [
        ("2026-01-15", 1, 0),  # within 60 days: the source may only be behind
        ("2026-01-08", 0, 1),
        ("2026-04-01", 0, 0),  # still to air
    ],
)
def test_an_unlisted_episode_of_late_of_a_show_with_its_own_numbers_counts_as_any_other(
    conn, show, air, missing, unlisted
):
    conn.execute("UPDATE engine_series SET numbering_source = 'frozen'")
    conn.execute("UPDATE engine_episodes SET air_date_utc = ? WHERE episode_number = 2", (air,))
    _unlisted(conn, show, 2)
    season = reads.states(conn, [SHOW], NOW)[SHOW].seasons[0]
    assert (season.missing, season.unlisted) == (missing, unlisted)


def test_a_season_the_source_lists_nothing_of_is_told_whole(conn, show):
    conn.execute("UPDATE engine_episodes SET air_date_utc = '2025-01-01' WHERE episode_number = 2")
    _unlisted(conn, show, 1, 2, 3)
    season = reads.states(conn, [SHOW], NOW)[SHOW].seasons[0]
    assert (season.episodes, season.missing, season.unlisted) == (3, 1, 0)


@pytest.mark.parametrize(
    ("other_special", "of_the_specials"),
    [
        ("monitored = 0", "1 of 2 episodes is ready"),
        ("monitored = 1", None),
    ],
)
def test_specials_count_towards_ready_only_where_they_are_what_was_asked_for(
    conn, show, other_special, of_the_specials
):
    second = store.add_episode(conn, show, 1, 4, air_date_utc="2026-03-09")
    store.add_episode_file(conn, second, "S01E04.mkv", STAMP)
    conn.execute("DELETE FROM engine_episodes WHERE season_number = 1 AND episode_number = 2")
    special = store.add_episode(conn, show, 0, 1, air_date_utc="2026-02-01")
    store.add_episode_file(conn, special, "S00E01.mkv", STAMP)
    store.add_episode(conn, show, 0, 2, air_date_utc="2026-02-02")
    conn.execute("UPDATE engine_seasons SET monitored = 1")
    conn.execute(
        f"UPDATE engine_episodes SET {other_special} WHERE season_number = 0 AND episode_number = 2"
    )
    conn.commit()

    got = reads.states(conn, [SHOW], NOW)[SHOW]

    assert catalog.ready_note(got, None) == ""
    assert catalog.ready_note(got, 0) == of_the_specials


def _season_elsewhere(conn, show, root_path):
    """A second season whose one file is on another library folder."""
    other = store.add_root_folder(conn, "tv", root_path, STAMP)
    episode = store.add_episode(conn, show, 2, 1, air_date_utc="2026-03-01")
    file_id = store.add_episode_file(conn, episode, "S02E01.mkv", STAMP, size_bytes=5)
    conn.execute(
        "UPDATE engine_episode_files SET root_folder_id = ? WHERE id = ?", (other, file_id)
    )
    conn.commit()
    return other


def test_a_file_on_another_disk_is_told_by_its_own_place(conn, show):
    _season_elsewhere(conn, show, "/disks/garage/tv")
    moved = "/disks/garage/tv/Example Show/S02E01.mkv"

    assert [f.path for f in reads.files_of(conn, SHOW, 2)] == [moved]
    assert moved in reads.imported_at(conn)


def test_a_title_is_found_by_any_folder_it_has_files_in(conn, show):
    _season_elsewhere(conn, show, "/disks/garage/tv")
    path = "/disks/garage/tv/Example Show/S02E01.mkv"

    one = reads.title_for(conn, "tv", path=path)
    many = reads.titles_for(conn, [("tv", None, None, path)])[0]

    assert one == many
    assert one.folder == "/media/tv/Example Show"
    assert one.folders == ("/media/tv/Example Show", "/disks/garage/tv/Example Show")


def test_a_download_is_told_under_the_disk_it_lands_on(conn, show):
    other = _season_elsewhere(conn, show, "/disks/garage/tv")
    eps = [r["id"] for r in store.list_episodes(conn, show) if r["episode_number"] == 2]
    _grab(conn, "tv", show, "t1", "downloading", episode_ids=eps)
    conn.execute("UPDATE engine_grabs SET root_folder_id = ?", (other,))

    landed = reads.landing_by_disk(conn)

    assert [(root, items[0].folder) for root, items in landed.items()] == [
        ("/disks/garage/tv", "/disks/garage/tv/Example Show")
    ]


def test_what_is_on_a_disk_that_is_away_is_told_and_the_disks_are_read_once(
    conn, tmp_path, monkeypatch
):
    here, gone = tmp_path / "media", tmp_path / "garage"
    (here / "Example Show").mkdir(parents=True)
    home = store.add_root_folder(conn, "tv", str(here), STAMP)
    sid = store.add_series(conn, tmdb_id=11, title="Example Show", now=STAMP)
    store.set_title_path(conn, "series", sid, home, "Example Show")
    first = store.add_episode(conn, sid, 1, 1, air_date_utc="2026-03-01")
    store.add_episode_file(conn, first, "S01E01.mkv", STAMP)
    _season_elsewhere(conn, sid, str(gone))
    film = store.add_movie(conn, tmdb_id=21, title="Glass Harbour", now=STAMP)
    films = store.add_root_folder(conn, "movie", str(tmp_path / "films"), STAMP)
    (tmp_path / "films" / "Glass Harbour").mkdir(parents=True)
    store.set_title_path(conn, "movie", film, films, "Glass Harbour")
    store.add_movie_file(conn, film, "film.mkv", STAMP)
    calls = []
    real = presence.files_away
    monkeypatch.setattr(presence, "files_away", lambda c: calls.append(1) or real(c))

    got = reads.states(conn, [SHOW, FILM], NOW)

    assert len(calls) == 1
    assert [s.away for s in got[SHOW].seasons] == [0, 1]
    assert got[SHOW].away and not got[FILM].away
    # Listing files says nothing of what is away, so it reads no disk however many titles ask.
    assert len(reads.files_of(conn, SHOW)) == 2 and reads.files_of(conn, FILM)
    assert len(calls) == 1
