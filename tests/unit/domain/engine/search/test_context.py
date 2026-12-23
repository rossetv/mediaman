"""What the store knows of a title, read as the context its releases are judged in."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import TitleKey, UnknownTitle
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.search import context
from mediaman.domain.engine.search.context import (
    NoProfile,
    aired_ids,
    holds_unaired,
    load_context,
    still_wanted,
    unit_for,
)

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
ISO = NOW.isoformat()


def _profile(conn, kind="tv", name="Example HD", cutoff="WEBDL-1080p"):
    cur = conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES (?, ?, 'HDTV-720p', ?, 'Bluray-1080p')",
        (name, kind, cutoff),
    )
    conn.commit()
    return cur.lastrowid


def _library(conn, profile_id, library="7", kind="tv"):
    conn.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, profile_id) VALUES (?, ?, ?)",
        (library, kind, profile_id),
    )
    conn.commit()


def _show(conn, **fields):
    sid = store.add_series(conn, tmdb_id=901, title="Example Show", now=ISO, tvdb_id=4242, **fields)
    aired, later = (NOW - timedelta(days=3)).isoformat(), (NOW + timedelta(days=9)).isoformat()
    places = [(1, 1, aired), (1, 2, aired), (1, 3, later), (2, 1, aired), (2, 2, aired)]
    store.refresh_episodes(
        conn,
        sid,
        [
            {"tmdb_episode_id": 90 + n, "season_number": s, "episode_number": e, "air_date_utc": a}
            for n, (s, e, a) in enumerate(places)
        ],
        ISO,
    )
    ids = {
        (r["season_number"], r["episode_number"]): r["id"] for r in store.list_episodes(conn, sid)
    }
    return sid, ids


def test_a_show_reads_as_wanted_evicted_filed_and_downloading_episodes(conn):
    profile = _profile(conn)
    sid, ep = _show(conn, profile_id=profile)
    store.add_episode_file(conn, ep[1, 2], "s01e02.mkv", ISO, quality_name="HDTV-720p")
    store.add_alias(conn, "series", sid, "Example Show Alt", "tmdb")
    store.add_alias(conn, "series", sid, "Example Show Part Two", "tmdb", season_number=2)
    wanted.mark_evicted(conn, "series", sid, 2, ISO)
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE id = ?", (ep[1, 3],))
    conn.commit()
    state.begin_grab(
        conn, tracking_id="track-1", kind="tv", title_id=sid, release_title="Example.Show.S01E01",
        origin="backlog", now=ISO, episode_ids=[ep[1, 1]],
    )  # fmt: skip

    ctx = load_context(conn, Unit("tv", sid, 1), NOW)

    assert ctx.names == ("Example Show",)
    assert ctx.aliases == ("Example Show Alt",)
    assert ctx.tvdb_id == 4242
    assert ctx.wanted == {ep[1, 1], ep[1, 2]}
    assert ctx.evicted == {ep[2, 1], ep[2, 2]}
    assert ctx.active == {ep[1, 1]}
    assert ctx.standings[ep[1, 2]].quality == q.HDTV_720P
    assert set(ctx.standings) == {ep[1, 2]}
    assert {e.id for e in ctx.episodes if not e.aired} == {ep[1, 3]}


def test_whether_a_release_is_still_wanted_is_told_without_reading_the_library_s_names(
    conn, monkeypatch
):
    sid, ep = _show(conn, profile_id=_profile(conn))
    ctx = load_context(conn, Unit("tv", sid, 1), NOW)
    monkeypatch.setattr(context, "titles_known_by", lambda *_: pytest.fail("every name was read"))

    assert still_wanted(conn, ctx, [ep[1, 1]], NOW)


def test_an_episode_airing_later_today_is_not_aired_though_a_season_pack_may_hold_it(conn):
    sid, ep = _show(conn, profile_id=_profile(conn))
    soon = (NOW + timedelta(hours=12)).isoformat()
    conn.execute("UPDATE engine_episodes SET air_date_utc = ? WHERE id = ?", (soon, ep[1, 3]))
    conn.commit()

    ctx = load_context(conn, Unit("tv", sid, 1), NOW)

    assert all(e.aired for e in ctx.episodes)
    assert aired_ids(conn, Unit("tv", sid, 1), NOW) == set(ep.values()) - {ep[1, 3]}


def test_the_library_profile_is_the_base_and_the_titles_own_with_overrides_the_merged(conn):
    _library(conn, _profile(conn))
    own = _profile(conn, name="Example Own", cutoff="Bluray-1080p")
    sid, _ = _show(
        conn,
        plex_library_id="7",
        profile_id=own,
        profile_overrides=json.dumps({"refused_terms": ["cam"]}),
    )

    ctx = load_context(conn, Unit("tv", sid, 1), NOW)

    assert (ctx.profile.cutoff, ctx.profile.refused_terms) == (q.WEBDL_1080P, ())
    assert (ctx.merged.cutoff, ctx.merged.refused_terms) == (q.BLURAY_1080P, ("cam",))


def test_a_title_with_no_profile_cannot_be_judged(conn):
    sid, _ = _show(conn)

    with pytest.raises(NoProfile):
        load_context(conn, Unit("tv", sid, 1), NOW)


def test_a_movie_with_a_file_and_an_eviction_reads_as_evicted_and_unwanted(conn):
    mid = store.add_movie(
        conn, tmdb_id=77, title="Example Film", now=ISO, profile_id=_profile(conn, "movie")
    )
    store.add_movie_file(conn, mid, "film.mkv", ISO, quality_name="Bluray-1080p")
    wanted.mark_evicted(conn, "movie", mid, None, ISO)

    ctx = load_context(conn, Unit("movie", mid), NOW)

    assert (ctx.wanted, ctx.evicted) == (frozenset(), {mid})


def test_a_title_is_found_by_its_tmdb_id_and_an_unknown_season_is_refused(conn):
    sid, _ = _show(conn, profile_id=_profile(conn))

    assert unit_for(conn, TitleKey("tv", 901), 2) == Unit("tv", sid, 2)
    with pytest.raises(ValueError):
        unit_for(conn, TitleKey("tv", 901), 5)
    with pytest.raises(UnknownTitle):
        unit_for(conn, TitleKey("tv", 902))


def test_only_an_episode_release_holding_an_unaired_episode_is_unaired():
    ep = SimpleNamespace(season_pack=False, episode_ids=(1, 2))
    pack = SimpleNamespace(season_pack=True, episode_ids=(1, 2))
    tv, movie = Unit("tv", 1, 1), Unit("movie", 1)
    assert holds_unaired(tv, ep, frozenset({1}))
    assert not holds_unaired(tv, ep, frozenset({1, 2}))
    assert not holds_unaired(tv, pack, frozenset())
    assert not holds_unaired(movie, SimpleNamespace(season_pack=False, episode_ids=()), frozenset())


def test_a_movie_and_a_show_load_their_runtime_into_the_context(conn):
    profile = _profile(conn, "movie", name="Example Film HD")
    mid = store.add_movie(conn, tmdb_id=77, title="Example Film", now=ISO, profile_id=profile)
    store.set_title_runtime(conn, "movie", mid, 118)
    sid, _ = _show(conn, profile_id=_profile(conn))
    store.set_title_runtime(conn, "series", sid, 45)

    assert load_context(conn, Unit("movie", mid), NOW).runtime_minutes == 118
    assert load_context(conn, Unit("tv", sid, 1), NOW).runtime_minutes == 45


def test_a_title_with_no_runtime_loads_none(conn):
    sid, _ = _show(conn, profile_id=_profile(conn))
    assert load_context(conn, Unit("tv", sid, 1), NOW).runtime_minutes is None


def test_an_episode_has_aired_from_its_air_time_not_the_end_of_its_day(conn):
    sid, ep = _show(conn, profile_id=_profile(conn))
    later = {ep[1, 1]: NOW + timedelta(minutes=5), ep[1, 2]: NOW - timedelta(minutes=5)}
    for episode_id, when in later.items():
        conn.execute(
            "UPDATE engine_episodes SET air_date_utc = ? WHERE id = ?",
            (when.astimezone(timezone(timedelta(hours=-5))).isoformat(), episode_id),
        )
    conn.execute(
        "UPDATE engine_episodes SET air_date_utc = ? WHERE id = ?",
        (NOW.date().isoformat(), ep[2, 1]),
    )
    conn.commit()

    aired = aired_ids(conn, Unit("tv", sid, 1), NOW)

    assert ep[1, 2] in aired and ep[1, 1] not in aired
    assert ep[2, 1] in aired  # a bare date counts from the start of its day


def test_an_unlisted_episode_nobody_has_or_wants_holds_no_season_pack_back(conn):
    sid, ep = _show(conn, profile_id=_profile(conn))
    store.add_episode_file(conn, ep[1, 2], "s01e02.mkv", ISO, quality_name="HDTV-720p")
    conn.execute(
        "UPDATE engine_episodes SET monitored = 0 WHERE id IN (?, ?)", (ep[1, 2], ep[1, 3])
    )
    conn.commit()
    # Only S01E01 of season 1 is still listed; a frozen series keeps every row.
    conn.execute("UPDATE engine_series SET numbering_source = 'frozen'")
    conn.commit()
    listed = [{"tmdb_episode_id": 90 + n, "season_number": s, "episode_number": e}
              for n, s, e in ((0, 1, 1), (3, 2, 1))]  # fmt: skip
    store.refresh_episodes(conn, sid, listed, ISO)
    ctx = load_context(conn, unit_for(conn, TitleKey("tv", 901), 1), NOW)
    there = {e.id for e in ctx.episodes}
    # The filed one and the wanted one stay; the unwanted one with no file does not.
    assert {ep[1, 1], ep[1, 2], ep[2, 2]} <= there and ep[1, 3] not in there


def test_an_unlisted_episode_with_no_air_date_does_not_count_a_season_as_unaired(conn):
    sid, ep = _show(conn, profile_id=_profile(conn))
    conn.execute("UPDATE engine_series SET numbering_source = 'frozen'")
    conn.execute(
        "UPDATE engine_episodes SET air_date_utc = NULL, gone_from_source_at = ? WHERE id = ?",
        (ISO, ep[1, 3]),
    )
    conn.commit()

    ctx = load_context(conn, Unit("tv", sid, 1), NOW)

    assert ep[1, 3] in ctx.wanted and all(e.aired for e in ctx.episodes if e.season == 1)
    assert ep[1, 3] not in aired_ids(conn, ctx.unit, NOW)


@pytest.mark.parametrize(
    ("day", "has_aired"), [("2026-03-01", True), ("2026-03-02", False)], ids=["today", "tomorrow"]
)
def test_a_bare_air_date_has_aired_once_that_day_has_begun_in_utc(conn, day, has_aired):
    sid, ep = _show(conn, profile_id=_profile(conn))
    conn.execute("UPDATE engine_episodes SET air_date_utc = ? WHERE id = ?", (day, ep[1, 3]))
    conn.commit()

    ctx = load_context(conn, Unit("tv", sid, 1), NOW)

    assert (ep[1, 3] in aired_ids(conn, ctx.unit, NOW)) is has_aired
    assert next(e for e in ctx.episodes if e.id == ep[1, 3]).aired is has_aired


def _aired_every(conn, *gaps, series_type="standard"):
    """A show whose episodes aired *gaps* days apart in turn, and whether its episodes are asked
    for by the day they aired."""
    sid = store.add_series(
        conn, tmdb_id=950, title="Made Up Tonight", now=ISO, series_type=series_type,
        profile_id=_profile(conn, name="Example Daily"),
    )  # fmt: skip
    day = NOW - timedelta(days=200)
    for number in range(1, 13):
        store.add_episode(conn, sid, 1, number, air_date_utc=day.date().isoformat())
        day += timedelta(days=gaps[number % len(gaps)])
    return sid


def _asked_days(conn, sid):
    return [e.asked_days for e in load_context(conn, Unit("tv", sid, 1), NOW).episodes]


@pytest.mark.parametrize(
    ("gaps", "daily"),
    [((1, 1, 1, 4), True), ((1, 6), False), ((7,), False), ((0,), False), ((3, 4), False)],
    ids=["four nights a week", "twice a week", "weekly", "all at once", "every few days"],
)
def test_only_a_show_on_most_days_is_asked_for_by_date_by_its_air_dates_alone(conn, gaps, daily):
    sid = _aired_every(conn, *gaps)
    asked = _asked_days(conn, sid)
    assert all(asked) if daily else not any(asked)
    assert load_context(conn, Unit("tv", sid, 1), NOW).daily is daily


def test_an_anime_is_never_asked_for_by_date(conn):
    assert not any(_asked_days(conn, _aired_every(conn, 1, series_type="anime")))


@pytest.mark.parametrize(
    "day", ["2025.08.20", "20th.August.2025"], ids=["in numbers", "with the month's name"]
)
def test_a_weekly_show_is_asked_for_by_date_once_a_post_named_by_date_was_taken(conn, day):
    sid = _aired_every(conn, 7)
    [first, second, *_] = store.list_episodes(conn, sid)
    numbered = "Made.Up.Tonight.S01E01.2025.08.13.1080p.WEB-GRP"
    store.add_episode_file(conn, first["id"], "one.mkv", ISO, release_title=numbered)
    assert not any(_asked_days(conn, sid))

    dated = f"Made.Up.Tonight.{day}.1080p.WEB-GRP"
    store.add_episode_file(conn, second["id"], "two.mkv", ISO, release_title=dated)
    assert all(_asked_days(conn, sid))
    assert not load_context(conn, Unit("tv", sid, 1), NOW).daily


def test_an_episode_is_asked_for_by_its_night_or_both_days_it_may_be(conn):
    sid = _aired_every(conn, 1)
    [first, *_] = store.list_episodes(conn, sid)
    conn.execute("UPDATE engine_episodes SET air_date_utc = air_date_utc || 'T04:35:00+00:00'")
    conn.execute("UPDATE engine_episodes SET aired_on = '2025-08-12' WHERE id = ?", (first["id"],))
    conn.commit()
    assert _asked_days(conn, sid)[:2] == [
        (date(2025, 8, 12),),
        (date(2025, 8, 13), date(2025, 8, 14)),
    ]


def test_a_movie_knows_its_release_years_and_the_years_of_its_namesakes(conn):
    profile = _profile(conn, "movie")

    def film(tmdb_id, title, year):
        return store.add_movie(
            conn, tmdb_id=tmdb_id, title=title, now=ISO, year=year, profile_id=profile
        )

    def known():
        ctx = load_context(conn, Unit("movie", ours), NOW)
        return ctx.release_years, ctx.namesake_years

    ours = film(1, "Example Film", 2014)
    conn.execute("UPDATE engine_movies SET release_years = '2014,2015'")
    film(2, "Unrelated Film", 2015)
    assert known() == ({2014, 2015}, set())
    other = film(3, "Another Name", 2015)
    store.add_alias(conn, "movie", other, "Example Film", "tmdb", None)
    assert known() == ({2014, 2015}, {2015})
    film(4, "Example Film", None)
    assert known() == ({2014, 2015}, None)


def test_a_film_with_a_file_is_not_judged_a_year_off(conn):
    film = store.add_movie(
        conn,
        tmdb_id=1,
        title="Example Film",
        now=ISO,
        year=2014,
        profile_id=_profile(conn, "movie"),
    )
    conn.execute("UPDATE engine_movies SET release_years = '2014,2015'")
    store.add_movie_file(conn, film, "film.mkv", ISO, quality_name="HDTV-720p")
    assert load_context(conn, Unit("movie", film), NOW).release_years == frozenset()


@pytest.mark.parametrize("tag", ["", " {tvdb-77}", " {tmdb-88} {imdb-tt0000099}", " [tvdbid-77]"])
@pytest.mark.parametrize("kind", ["series", "movie"])
def test_the_names_releases_most_likely_carry_are_the_scenes_and_the_folders(conn, kind, tag):
    now, tv = ISO, kind == "series"
    root = store.add_root_folder(conn, "tv" if tv else "movie", "/library", now)
    added = store.add_series if tv else store.add_movie
    title = added(
        conn, tmdb_id=801, title="Example Title", now=now, year=2019, root_folder_id=root,
        path=("Former Title" if tv else "Former Title (2019)") + tag,
        profile_id=_profile(conn, "tv" if tv else "movie"),
    )  # fmt: skip
    for alias, source in (("Foreign", "tmdb"), ("Former: Title", "tmdb"), ("Scene", "xem")):
        store.add_alias(conn, kind, title, alias, source)

    ctx = load_context(conn, Unit("tv" if tv else "movie", title), NOW)

    assert ctx.known_as == ("Scene", "Former: Title")


@pytest.mark.parametrize(
    ("theirs", "year", "shared"),
    [
        ("Former Title (US)", 2005, True),
        ("Former Title 1988", 1988, True),
        ("Former Title (1988)", None, True),
        ("Former Title (1988) (US)", 1988, True),
        # Its year is a word of its name: it came out in another.
        ("Former Title 1988", 2015, False),
        ("Former Titles", 2005, False),
    ],
)
def test_a_name_is_shared_with_a_title_that_only_adds_its_year_or_country(
    conn, theirs, year, shared
):
    profile = _profile(conn)
    ours = store.add_series(
        conn, tmdb_id=801, title="Example Title", now=ISO, year=2019, profile_id=profile
    )
    store.add_alias(conn, "series", ours, "Former Title", "xem")
    store.add_series(conn, tmdb_id=802, title=theirs, now=ISO, year=year)

    ctx = load_context(conn, Unit("tv", ours), NOW)

    assert ctx.known_as == (() if shared else ("Former Title",))
    assert set(ctx.shared) == ({"Former Title"} if shared else set())


def test_the_original_name_is_asked_by_after_the_folders_and_a_country_mark_never(conn):
    root = store.add_root_folder(conn, "tv", "/library", ISO)
    title = store.add_series(
        conn, tmdb_id=801, title="Example Title", now=ISO, year=2019, root_folder_id=root,
        path="Example Title (UK)", profile_id=_profile(conn),
    )  # fmt: skip
    for alias, source in (
        ("Titre Exemple", "original"),
        ("Example Title (UK)", "country"),
        ("Foreign", "tmdb"),
    ):
        store.add_alias(conn, "series", title, alias, source)

    assert load_context(conn, Unit("tv", title), NOW).known_as == ("Titre Exemple",)


@pytest.mark.parametrize(
    ("series_type", "quality"), [("anime", q.WEBDL_1080P), ("standard", q.HDTV_1080P)]
)
def test_an_anime_file_stored_as_a_tv_recording_from_an_untagged_name_counts_as_web(
    conn, series_type, quality
):
    sid, ep = _show(conn, profile_id=_profile(conn), series_type=series_type)
    store.add_episode_file(
        conn, ep[1, 1], "01.mkv", ISO, quality_name="HDTV-1080p",
        release_title="[Grp] Example Show - 01 (1080p)",
    )  # fmt: skip

    ctx = load_context(conn, Unit("tv", sid, 1), NOW)

    assert ctx.standings[ep[1, 1]].quality == quality


@pytest.mark.parametrize(("grab", "gives_way"), [(1, True), (None, False)])
def test_only_a_file_the_engine_fetched_gives_up_an_unknown_quality(conn, grab, gives_way):
    sid, ep = _show(conn, profile_id=_profile(conn))
    if grab:
        state.begin_grab(
            conn, tracking_id="track-1", kind="tv", title_id=sid, origin="backlog", now=ISO,
            release_title="Example.Show.S01E01-GRP", episode_ids=[ep[1, 1]],
        )  # fmt: skip
    store.add_episode_file(conn, ep[1, 1], "01.mkv", ISO, imported_from_grab_id=grab)

    ctx = load_context(conn, Unit("tv", sid, 1), NOW)

    assert ctx.standings[ep[1, 1]].unknown_gives_way is gives_way
