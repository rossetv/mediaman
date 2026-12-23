"""A show tracked as any other, though it is an anime: when a refresh makes it one, and that
nothing of what the library holds or wants changes with it."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import config_store, state
from mediaman.domain.engine.decide import planner
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import store
from mediaman.domain.engine.metadata import refresh
from mediaman.domain.engine.metadata.refresh import RefreshSources, refresh_title
from mediaman.domain.engine.metadata.types import EpisodeInfo, SeasonInfo, SeriesInfo
from mediaman.domain.engine.metadata.xem import XemError
from mediaman.domain.engine.search import queries
from mediaman.domain.engine.search.context import load_context

NOW = datetime.fromisoformat("2026-03-01T12:00:00+00:00")
BEFORE = "2025-01-01T00:00:00+00:00"
SHOW = "Lantern Tide"


def _seasons(*counts: int, specials: int = 0) -> tuple[SeasonInfo, ...]:
    """Regular seasons of so many episodes each, a week apart, and so many specials."""
    listed = [(0, n) for n in range(1, specials + 1)]
    listed += [(s, n) for s, count in enumerate(counts, 1) for n in range(1, count + 1)]
    first = datetime(2020, 1, 1)
    return tuple(
        SeasonInfo(
            season,
            tuple(
                EpisodeInfo(
                    s, n, title=f"Tale {s} {n}", tmdb_episode_id=1000 * (s + 1) + n,
                    air_date_utc=(first + timedelta(weeks=52 * s + n)).date().isoformat(),
                )
                for s, n in listed
                if s == season
            ),
        )
        for season in sorted({s for s, _ in listed})
    )  # fmt: skip


class Sources:
    """The sources of one show; TVmaze lists what TMDB does unless told otherwise."""

    def __init__(self, seasons, *, anime=True, xem=(), tvmaze=None):
        self.info = SeriesInfo(tmdb_id=1, title=SHOW, tvdb_id=9, seasons=seasons, anime=anime)
        self.listing = seasons if tvmaze is None else tvmaze
        self.scene = xem

    def series(self, _tmdb_id):
        return self.info

    def named(self, _name):
        return ()

    def episode_groups(self, _tmdb_id):
        return ()

    def tvdb_episode_ids(self, _tmdb_id, episodes):
        return dict.fromkeys(episodes)

    def lookup(self, **_ids):
        return SimpleNamespace(tvmaze_id=77)

    def episodes(self, _tvmaze_id):
        return self.listing

    def mapping(self, _tvdb_id):
        if isinstance(self.scene, Exception):
            raise self.scene
        return self.scene

    def all_names(self):
        return {}

    def given(self) -> RefreshSources:
        return RefreshSources(tmdb=self, tvmaze=self, xem=self)


@pytest.fixture
def track(conn):
    """Track a show as before, as any other, with *files* held as the episodes given."""
    root = store.add_root_folder(conn, "tv", "/media/tv", BEFORE)
    profile = conn.execute("SELECT id FROM engine_quality_profiles WHERE kind = 'tv'").fetchone()
    config_store.set_library_settings(
        conn, "2", kind="tv", root_folder_id=root, profile_id=profile["id"]
    )

    def make(sources: Sources, files=(), **fields) -> int:
        series = store.add_series(
            conn, tmdb_id=1, title=SHOW, now=BEFORE, tvdb_id=9, root_folder_id=root, path=SHOW,
            plex_library_id="2", profile_id=profile["id"], **fields,
        )  # fmt: skip
        items = [
            {"season_number": e.season_number, "episode_number": e.episode_number, "title": e.title,
             "tmdb_episode_id": e.tmdb_episode_id, "air_date_utc": e.air_date_utc,
             "frozen_new": True}
            for s in sources.info.seasons for e in s.episodes
        ]  # fmt: skip
        store.refresh_episodes(conn, series, items, BEFORE)
        ids = {
            (e["season_number"], e["episode_number"]): e["id"]
            for e in store.list_episodes(conn, series)
        }
        for (season, number), name, *release in files:
            store.add_episode_file(
                conn, ids[season, number], f"Season {season:02d}/{name}", BEFORE, size_bytes=500,
                quality_name="Bluray-1080p", release_title=release[0] if release else None,
            )  # fmt: skip
        return series

    return make


def _type(conn, series: int) -> str:
    return store.get_series(conn, series)["series_type"]


def _held(conn, series: int) -> tuple:
    """All a person has of the show: its folder, its files, what is wanted and what is searched."""
    show = store.get_series(conn, series)
    return (
        (show["root_folder_id"], show["path"], show["monitored"], show["monitor_new"]),
        [tuple(r) for r in conn.execute("SELECT * FROM engine_episode_files ORDER BY id")],
        [
            (e["id"], e["season_number"], e["episode_number"], e["file_id"], e["monitored"])
            for e in store.list_episodes(conn, series)
        ],
        planner.wanted_lists(conn, NOW),
    )


def _absolute(conn, series: int) -> dict[tuple[int, int], int | None]:
    return {
        (e["season_number"], e["episode_number"]): e["absolute_number"]
        for e in store.list_episodes(conn, series)
    }


# --- Shows whose files fit ------------------------------------------------------------------


def test_a_show_whose_files_fit_is_searched_for_as_anime_and_nothing_else_of_it_changes(
    conn, track
):
    sources = Sources(_seasons(3, 3))
    series = track(sources, [
        ((1, 1), "[Kite] Lantern Tide - 01 [1080p].mkv"),
        ((1, 2), "Lantern.Tide.S01E02.1080p.WEB-DL.mkv", "Lantern.Tide.S01.1080p.WEB-DL-KITE"),
        ((1, 3), "Lantern Tide - S01E03 - 003 - Tale [WEBDL-1080p].mkv"),
        ((2, 1), "[Kite] Lantern Tide - 04 [1080p].mkv"),
    ])  # fmt: skip
    before = _held(conn, series)

    assert refresh_title(conn, "series", series, NOW, sources.given()) is not None

    assert _type(conn, series) == "anime"
    assert _held(conn, series) == before
    assert _absolute(conn, series)[2, 2] == 5
    ctx = load_context(conn, Unit("tv", series, 2), NOW)
    asked = queries.searched_episodes(ctx, {e.id for e in ctx.episodes})
    assert [(e.season, e.number) for e in asked] == [(2, 2), (2, 3)]
    assert f"{SHOW} 05" in {q.query for q in queries.episode_queries(ctx, asked)}


def test_a_show_with_no_file_yet_becomes_an_anime(conn, track):
    sources = Sources(_seasons(3))
    series = track(sources)
    before = _held(conn, series)
    refresh_title(conn, "series", series, NOW, sources.given())
    assert (_type(conn, series), _held(conn, series)) == ("anime", before)


def test_specials_hold_nothing_back_where_their_names_say_no_other_episode(conn, track):
    sources = Sources(_seasons(3, specials=2))
    series = track(sources, [
        ((0, 1), "Lantern Tide - OVA [1080p].mkv"),
        ((0, 2), "Lantern.Tide.S00E02.1080p.mkv"),
        ((1, 1), "[Kite] Lantern Tide - 01 [1080p].mkv"),
    ])  # fmt: skip
    refresh_title(conn, "series", series, NOW, sources.given())
    assert _type(conn, series) == "anime"
    assert _absolute(conn, series)[0, 1] is None


def _split_in_two() -> tuple[EpisodeInfo, ...]:
    """XEM's numbers for one season of six that releases number as two of three."""
    return tuple(
        EpisodeInfo(1, n, absolute_number=n, scene_season=1 + (n > 3), scene_episode=(n - 1) % 3 + 1)
        for n in range(1, 7)
    )  # fmt: skip


def test_a_season_releases_split_in_two_fits_by_the_numbers_they_go_by(conn, track):
    sources = Sources(_seasons(6), xem=_split_in_two())
    series = track(sources, [
        ((1, 2), "Lantern.Tide.S01E02.1080p.mkv"),
        ((1, 5), "Lantern.Tide.S02E02.1080p.mkv"),
        ((1, 6), "[Kite] Lantern Tide - 06 [1080p].mkv"),
    ])  # fmt: skip
    refresh_title(conn, "series", series, NOW, sources.given())
    assert _type(conn, series) == "anime"


def test_an_anime_library_makes_its_shows_anime(conn, track):
    sources = Sources(_seasons(3), anime=False)
    series = track(sources)
    refresh_title(conn, "series", series, NOW, sources.given())
    assert _type(conn, series) == "standard"

    settings = config_store.get_library_settings(conn, "2")
    config_store.set_library_settings(
        conn, "2", kind="tv", series_type_default="anime",
        root_folder_id=settings["root_folder_id"], profile_id=settings["profile_id"],
    )  # fmt: skip
    refresh_title(conn, "series", series, NOW + timedelta(days=1), sources.given())
    assert _type(conn, series) == "anime"


# --- Shows that cannot be proven ------------------------------------------------------------


def _stays(conn, series: int, sources: Sources) -> None:
    """A refresh leaves the show as it was, and is a refresh all the same."""
    before, numbers = _held(conn, series), _absolute(conn, series)
    assert refresh_title(conn, "series", series, NOW, sources.given()) is not None
    assert _type(conn, series) == "standard"
    assert (_held(conn, series), _absolute(conn, series)) == (before, numbers)
    assert not any(e["numbering_review"] for e in store.list_episodes(conn, series))
    assert store.get_series(conn, series)["last_refreshed_at"] == NOW.isoformat()


@pytest.mark.parametrize(
    ("place", "file"),
    [
        ((2, 2), ("[Kite] Lantern Tide - 02 [1080p].mkv",)),
        ((2, 2), ("Lantern Tide - S02E02 - 009 - Tale.mkv",)),
        ((2, 2), ("[Kite] Lantern Tide - 009 (S02E02) [1080p].mkv",)),
        ((2, 2), ("Tale of the second night.mkv",)),
        ((1, 2), ("Lantern.Tide.S01E02.mkv", "[Kite] Lantern Tide - 03 [1080p]")),
        ((0, 1), ("[Kite] Lantern Tide - 03 [1080p].mkv",)),
    ],
    ids=[
        "numbered from one again in each season",
        "two numbers that disagree",
        "two numbers that disagree, the show's first",
        "no number",
        "the release it came from says another episode",
        "a special named as a regular episode",
    ],
)
def test_a_show_with_a_file_that_does_not_fit_stays_as_it_is(conn, track, place, file):
    sources = Sources(_seasons(3, 3, specials=1))
    series = track(sources, [((1, 1), "Lantern.Tide.S01E01.mkv"), (place, *file)])
    _stays(conn, series, sources)


def test_a_split_season_whose_files_go_by_the_guides_numbers_stays_as_it_is(conn, track):
    scene = tuple(
        EpisodeInfo(s, n, absolute_number=3 * (s - 1) + n, scene_season=1, scene_episode=3 * (s - 1) + n)
        if s == 1
        else EpisodeInfo(s, n, absolute_number=3 * (s - 1) + n, scene_season=s + 1, scene_episode=n)
        for s in (1, 2, 3)
        for n in (1, 2, 3)
    )  # fmt: skip
    sources = Sources(_seasons(3, 3, 3), xem=scene)
    # Releases call the guide's second season their third, so this name is another's to them.
    series = track(sources, [((3, 1), "Lantern.Tide.S03E01.mkv")])
    _stays(conn, series, sources)


def test_a_show_whose_filed_episodes_no_source_counts_stays_as_it_is(conn, track):
    # TVmaze splits the season otherwise, so no running count is sure.
    sources = Sources(_seasons(3, 3), tvmaze=_seasons(3, 3, 1))
    series = track(sources, [((1, 1), "Lantern.Tide.S01E01.mkv")])
    _stays(conn, series, sources)


def test_a_show_another_type_would_put_an_episode_of_in_doubt_stays_as_it_is(conn, track):
    twice = tuple(EpisodeInfo(1, n, absolute_number=min(n, 2)) for n in (1, 2, 3))
    sources = Sources(_seasons(3), xem=twice)
    series = track(sources, [((1, 1), "Lantern.Tide.S01E01.mkv")])
    _stays(conn, series, sources)


def test_a_show_waits_for_xem_to_answer(conn, track):
    sources = Sources(_seasons(3), xem=XemError("down"))
    series = track(sources)
    _stays(conn, series, sources)

    sources.scene = ()
    refresh_title(conn, "series", series, NOW + timedelta(days=1), sources.given())
    assert _type(conn, series) == "anime"


def test_a_show_waits_for_its_download_to_land(conn, track):
    sources = Sources(_seasons(3))
    series = track(sources)
    episode = store.list_episodes(conn, series)[0]["id"]
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="tv", title_id=series, release_title="R", origin="press",
        now=BEFORE, episode_ids=[episode],
    )  # fmt: skip
    state.set_grab_state(conn, grab, "downloading", BEFORE)
    _stays(conn, series, sources)

    state.set_grab_state(conn, grab, "failed", BEFORE)
    refresh_title(conn, "series", series, NOW + timedelta(days=1), sources.given())
    assert _type(conn, series) == "anime"


@pytest.mark.parametrize("numbered", [False, True])
def test_a_show_moved_in_with_its_numbers_needs_an_absolute_one_for_each(conn, track, numbered):
    """Each new episode of one is counted on from the one before, so it would be held back."""
    sources = Sources(_seasons(3))
    series = track(sources, numbering_source="frozen")
    if numbered:
        conn.execute("UPDATE engine_episodes SET absolute_number = episode_number")
        conn.commit()
        refresh_title(conn, "series", series, NOW, sources.given())
        assert _type(conn, series) == "anime"
    else:
        _stays(conn, series, sources)


def test_a_show_moved_in_with_one_number_on_two_episodes_stays_as_it_is(conn, track):
    sources = Sources(_seasons(3))
    series = track(sources, numbering_source="frozen")
    conn.execute("UPDATE engine_episodes SET absolute_number = MIN(episode_number, 2)")
    conn.commit()
    _stays(conn, series, sources)


# --- Cut short ------------------------------------------------------------------------------


def test_a_change_cut_short_leaves_all_as_it_was_and_is_made_the_next_time(
    conn, track, monkeypatch
):
    sources = Sources(_seasons(3))
    series = track(sources, [((1, 1), "[Kite] Lantern Tide - 01 [1080p].mkv")])
    before, numbers = _held(conn, series), _absolute(conn, series)
    with monkeypatch.context() as cut:

        def stop(*_a):
            raise sqlite3.OperationalError("disk I/O error")

        cut.setattr(refresh.anime_fit, "misfit", stop)
        assert refresh_title(conn, "series", series, NOW, sources.given()) is None
    assert _type(conn, series) == "standard" and not conn.in_transaction
    assert (_held(conn, series), _absolute(conn, series)) == (before, numbers)

    later = NOW + timedelta(days=1)
    assert refresh_title(conn, "series", series, later, sources.given()) is not None
    assert _type(conn, series) == "anime"
