"""Numbering a refresh: TVmaze disputes, scene and absolute numbers, frozen series."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.metadata.numbering import plan_refresh
from mediaman.domain.engine.metadata.tmdb import EpisodeGroup, GroupedEpisode
from mediaman.domain.engine.metadata.types import EpisodeInfo, SeasonInfo, SeriesInfo

NOW = "2026-01-01T12:00:00+00:00"


def _ep(season, number, *, tmdb=None, air=None, **extra):
    tmdb = tmdb if tmdb is not None else season * 100 + number
    return EpisodeInfo(season, number, tmdb_episode_id=tmdb, air_date_utc=air, **extra)


def _series(*episodes, tmdb_id=1):
    seasons = {}
    for ep in episodes:
        seasons.setdefault(ep.season_number, []).append(ep)
    return SeriesInfo(
        tmdb_id=tmdb_id,
        title="Example Show",
        seasons=tuple(SeasonInfo(n, tuple(eps)) for n, eps in sorted(seasons.items())),
    )


def _seasons(*episodes):
    """Seasons as the TVmaze client returns them."""
    return _series(*episodes).seasons


def _group(*entries, group_id="abc123"):
    """A TMDB episode group; each entry is (tmdb episode id, group order, episode order)."""
    episodes = tuple(GroupedEpisode(t, g, o, 1, 1) for t, g, o in entries)
    return EpisodeGroup(group_id, "Example order", 3, episodes)


def _by_place(plan):
    return {(i["season_number"], i["episode_number"]): i for i in plan.episodes}


def _two_seasons(**dates):
    """Season 1 of two episodes and season 2 of one, a week apart."""
    return [
        _ep(1, 1, air=dates.get("s1e1", "2020-01-01")),
        _ep(1, 2, air=dates.get("s1e2", "2020-01-08")),
        _ep(2, 1, air=dates.get("s2e1", "2021-01-01")),
    ]


# --- TVmaze cross-check -------------------------------------------------------


def test_sources_that_agree_within_a_day_raise_no_dispute():
    tmdb = _series(*_two_seasons())
    tvmaze = _seasons(*_two_seasons(s1e2="2020-01-09T02:00:00+00:00"))
    plan = plan_refresh(tmdb, "tmdb", tvmaze=tvmaze)
    assert plan.disputes == ()
    assert not any(i["disputed"] for i in plan.episodes)


def test_an_air_date_more_than_a_day_off_disputes_that_episode_only():
    plan = plan_refresh(
        _series(*_two_seasons()), "tmdb", tvmaze=_seasons(*_two_seasons(s1e2="2020-01-15"))
    )
    assert [(d.season_number, d.episode_number) for d in plan.disputes] == [(1, 2)]
    disputed = {p for p, i in _by_place(plan).items() if i["disputed"]}
    assert disputed == {(1, 2)}


def test_an_episode_tvmaze_lacks_is_disputed_and_one_only_tvmaze_has_is_reported():
    tmdb = _series(*_two_seasons())
    tvmaze = _seasons(_ep(1, 1, air="2020-01-01"), _ep(2, 1, air="2021-01-01"),
                     _ep(2, 2, air="2021-01-08"))  # fmt: skip
    plan = plan_refresh(tmdb, "tmdb", tvmaze=tvmaze)
    assert {(d.season_number, d.episode_number) for d in plan.disputes} == {(1, 2), (2, 2)}
    assert {p for p, i in _by_place(plan).items() if i["disputed"]} == {(1, 2)}


def test_a_split_season_disputes_every_episode_that_moved():
    tmdb = _series(_ep(1, 1, air="2020-01-01"), _ep(1, 2, air="2020-01-08"))
    tvmaze = _seasons(_ep(1, 1, air="2020-01-01"), _ep(2, 1, air="2020-01-08"))
    plan = plan_refresh(tmdb, "tmdb", tvmaze=tvmaze)
    assert _by_place(plan)[(1, 2)]["disputed"] and not _by_place(plan)[(1, 1)]["disputed"]


def test_two_episodes_swapped_on_one_day_are_both_disputed():
    tmdb = _series(_ep(1, 1, air="2020-01-01", title="The Lake"),
                   _ep(1, 2, air="2020-01-01", title="The Tower"))  # fmt: skip
    tvmaze = _seasons(_ep(1, 1, air="2020-01-01", title="The Tower"),
                      _ep(1, 2, air="2020-01-01", title="The Lake"))  # fmt: skip
    plan = plan_refresh(tmdb, "tmdb", tvmaze=tvmaze)
    assert {(d.season_number, d.episode_number) for d in plan.disputes} == {(1, 1), (1, 2)}


def test_titles_that_differ_harmlessly_raise_no_dispute():
    titles = [("The Lake!", "the lake"), (None, "The Tower"), ("Episode 3", "The Bridge"),
              ("Night Falls", "When Night Comes"), ("Exodus (1)", "Exodus, Part 1"),
              ("TBA", "TBA"), ("TBA", "The Reveal")]  # fmt: skip
    tmdb = _series(*(_ep(1, n, air="2020-01-01", title=a) for n, (a, _) in enumerate(titles, 1)))
    tvmaze = _seasons(*(_ep(1, n, air="2020-01-01", title=b) for n, (_, b) in enumerate(titles, 1)))
    assert plan_refresh(tmdb, "tmdb", tvmaze=tvmaze).disputes == ()


def test_specials_are_never_cross_checked():
    tmdb = _series(_ep(0, 1, air="2019-01-01"), _ep(0, 2), _ep(1, 1, air="2020-01-01"))
    tvmaze = _seasons(_ep(0, 1, air="2015-05-05"), _ep(1, 1, air="2020-01-01"))
    plan = plan_refresh(tmdb, "tmdb", tvmaze=tvmaze)
    assert plan.disputes == ()


def test_an_admin_picked_group_is_cross_checked_too():
    plan = plan_refresh(
        _series(*_two_seasons()),
        "tmdb_group:abc123",
        group=_group((101, 1, 0), (102, 1, 1), (201, 2, 0)),
        tvmaze=_seasons(_ep(1, 1, air="2020-01-01")),
    )
    assert {(d.season_number, d.episode_number) for d in plan.disputes} == {(1, 2), (2, 1)}


@pytest.mark.parametrize("bad", ["tvdb", "tmdb_group:", "tmdb_group:a b", ""])
def test_an_unknown_numbering_source_is_refused(bad):
    with pytest.raises(ValueError):
        plan_refresh(_series(_ep(1, 1)), bad)


def test_an_admin_picked_group_numbers_the_episodes_by_its_order():
    tmdb = _series(
        _ep(0, 1, tmdb=1),
        _ep(1, 1, tvdb_episode_id=9001, title="One", air="2020-01-01"),
        _ep(1, 2),
        _ep(2, 1),
        _ep(2, 2),
    )
    group = _group((1, 0, 0), (201, 1, 0), (102, 2, 1), (101, 2, 0))
    plan = plan_refresh(tmdb, "tmdb_group:abc123", group=group)
    items = _by_place(plan)
    assert {p: i["tmdb_episode_id"] for p, i in items.items()} == {
        (0, 1): 1, (1, 1): 201, (2, 1): 101, (2, 2): 102,
    }  # fmt: skip
    assert (items[(2, 1)]["tvdb_episode_id"], items[(2, 1)]["title"]) == (9001, "One")
    assert [e.tmdb_episode_id for e in plan.unmatched] == [202]


@pytest.mark.parametrize("group", [None, _group((101, 1, 0), group_id="other1")])
def test_a_group_source_needs_that_groups_order(group):
    with pytest.raises(ValueError):
        plan_refresh(_series(_ep(1, 1)), "tmdb_group:abc123", group=group)


def test_an_episode_with_no_id_is_left_out():
    tmdb = _series(_ep(1, 1), EpisodeInfo(1, 2))
    assert list(_by_place(plan_refresh(tmdb, "tmdb"))) == [(1, 1)]


# --- scene and absolute numbers -------------------------------------------------


def _xem(season, number, *, absolute=None, scene=(None, None, None)):
    s, e, a = scene
    return EpisodeInfo(season, number, absolute_number=absolute,
                       scene_season=s, scene_episode=e, scene_absolute=a)  # fmt: skip


def test_xem_scene_numbers_apply_only_where_tvmaze_confirms_the_number():
    tmdb = _series(*_two_seasons())
    tvmaze = _seasons(*_two_seasons(s1e2="2020-03-03"))
    xem = [_xem(1, 1, scene=(3, 1, 30)), _xem(1, 2, scene=(3, 2, 31))]
    items = _by_place(plan_refresh(tmdb, "tmdb", tvmaze=tvmaze, xem=xem))
    assert (items[(1, 1)]["scene_season"], items[(1, 1)]["scene_episode"]) == (3, 1)
    assert "scene_season" not in items[(1, 2)]
    unchecked = _by_place(plan_refresh(tmdb, "tmdb", xem=xem))
    assert "scene_season" not in unchecked[(1, 1)]


def test_xem_scene_numbers_never_land_on_a_special():
    tmdb = _series(_ep(0, 1), _ep(1, 1, air="2020-01-01"))
    tvmaze = _seasons(_ep(0, 1), _ep(1, 1, air="2020-01-01"))
    items = _by_place(plan_refresh(tmdb, "tmdb", tvmaze=tvmaze, xem=[_xem(0, 1, scene=(1, 9, 9))]))
    assert "scene_season" not in items[(0, 1)]


def _anime(**kwargs):
    return plan_refresh(_series(*_two_seasons()), "tmdb", series_type="anime", **kwargs)


def _absolutes(plan):
    return {p: i["absolute_number"] for p, i in _by_place(plan).items()}


def test_anime_absolute_numbers_follow_xem_then_the_tmdb_group_then_a_running_count():
    tvmaze = _seasons(*_two_seasons())
    group = _group((201, 1, 0), (102, 1, 1), (101, 1, 2))
    plan = _anime(tvmaze=tvmaze, xem=[_xem(1, 1, absolute=7)], absolute_group=group)
    assert _absolutes(plan) == {(1, 1): 7, (1, 2): 2, (2, 1): 1}
    assert _absolutes(_anime(tvmaze=tvmaze)) == {(1, 1): 1, (1, 2): 2, (2, 1): 3}


def test_the_tmdb_group_skips_specials_when_counting():
    tmdb = _series(_ep(0, 1), _ep(1, 1), _ep(1, 2))
    group = _group((1, 1, 0), (101, 1, 1), (102, 1, 2))
    plan = plan_refresh(tmdb, "tmdb", series_type="anime", absolute_group=group)
    assert _absolutes(plan) == {(0, 1): None, (1, 1): 1, (1, 2): 2}


def test_no_running_count_without_a_matching_tvmaze_structure_or_with_a_gap():
    assert set(_absolutes(_anime()).values()) == {None}
    disputed = _seasons(*_two_seasons(s2e1="2022-01-01"))
    assert set(_absolutes(_anime(tvmaze=disputed)).values()) == {None}
    gap = [_ep(1, 1, air="2020-01-01"), _ep(1, 3, air="2020-01-15")]
    plan = plan_refresh(_series(*gap), "tmdb", series_type="anime", tvmaze=_seasons(*gap))
    assert set(_absolutes(plan).values()) == {None}


def test_a_standard_series_gets_no_absolute_numbers():
    tvmaze = _seasons(*_two_seasons())
    plan = plan_refresh(_series(*_two_seasons()), "tmdb", tvmaze=tvmaze,
                        xem=[_xem(1, 1, absolute=7)])  # fmt: skip
    assert set(_absolutes(plan).values()) == {None}


# --- frozen ---------------------------------------------------------------------


def _row(id_, season, number, *, tvdb=None, tmdb=None, title=None, air=None):
    return {"id": id_, "season_number": season, "episode_number": number,
            "tvdb_episode_id": tvdb, "tmdb_episode_id": tmdb, "title": title,
            "air_date_utc": air}  # fmt: skip


def test_a_frozen_series_keeps_its_numbers_matching_by_tvdb_id_then_air_date_and_title():
    stored = [
        _row(1, 1, 1, tvdb=501, title="Old Name"),
        _row(2, 2, 1, tvdb=777, title="The Second", air="2020-02-02"),
    ]
    tmdb = _series(
        _ep(1, 5, tvdb_episode_id=501, title="New Name"),
        _ep(3, 3, tvdb_episode_id=999, title="the second!", air="2020-02-02T00:00:00Z"),
        _ep(4, 1, tvdb_episode_id=1234, title="Brand New", air="2027-01-01"),
    )
    plan = plan_refresh(tmdb, "frozen", stored=stored)
    items = _by_place(plan)
    assert set(items) == {(1, 1), (2, 1)}
    assert (items[(1, 1)]["tvdb_episode_id"], items[(1, 1)]["title"]) == (501, "New Name")
    assert items[(2, 1)]["tvdb_episode_id"] == 777
    assert [(e.season_number, e.episode_number) for e in plan.unmatched] == [(4, 1)]
    assert plan.disputes == ()


def test_a_frozen_split_keeps_both_rows_and_names_neither():
    stored = [_row(1, 1, 1, tvdb=501, title="Part 1"), _row(2, 1, 2, tvdb=501, title="Part 2")]
    plan = plan_refresh(_series(_ep(1, 1, tvdb_episode_id=501, title="Whole")), "frozen",
                        stored=stored)  # fmt: skip
    items = _by_place(plan)
    assert set(items) == {(1, 1), (1, 2)}
    assert not any("title" in i for i in items.values())
    assert plan.unmatched == ()


def test_two_stored_rows_with_one_title_and_date_are_not_guessed_between():
    stored = [_row(1, 1, 1, tvdb=1, title="Same", air="2020-01-01"),
              _row(2, 1, 2, tvdb=2, title="Same", air="2020-01-01")]  # fmt: skip
    plan = plan_refresh(_series(_ep(1, 1, tvdb_episode_id=9, title="Same", air="2020-01-01")),
                        "frozen", stored=stored)  # fmt: skip
    assert plan.episodes == () and len(plan.unmatched) == 1


# --- through the store ------------------------------------------------------------


def test_a_disputed_episode_is_stored_flagged_and_not_wanted(conn):
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    plan = plan_refresh(
        _series(*_two_seasons()), "tmdb", tvmaze=_seasons(*_two_seasons(s1e2="2020-05-05"))
    )
    store.refresh_episodes(conn, sid, plan.episodes, NOW)
    wanted_places = {
        (r["season_number"], r["episode_number"])
        for r in wanted.wanted_episodes(conn, lambda f, p: False)
    }
    assert wanted_places == {(1, 1), (2, 1)}


# --- frozen: new episodes -----------------------------------------------------------


def _stored():
    return [_row(1, 1, 1, tvdb=501, title="First", air="2020-01-01"),
            _row(2, 1, 2, tvdb=502, title="Second", air="2020-01-08"),
            _row(3, 0, 1, tvdb=801, title="Extra", air="2019-06-01")]  # fmt: skip


def _known():
    return [_ep(1, 1, tvdb_episode_id=501), _ep(1, 2, tvdb_episode_id=502),
            _ep(0, 1, tvdb_episode_id=801)]  # fmt: skip


@pytest.mark.parametrize(
    "new",
    [
        _ep(1, 3, air="2020-01-15", title="Third"),
        _ep(1, 3, air="2020-01-08", title="Second, part two"),
        _ep(2, 1, air="2021-01-01"),
        _ep(0, 2, air="2020-06-01"),
    ],
)
def test_a_frozen_series_adds_a_new_episode_that_follows_its_stored_ones(new):
    plan = plan_refresh(_series(*_known(), new), "frozen", stored=_stored())
    item = _by_place(plan)[(new.season_number, new.episode_number)]
    assert item["frozen_new"] and item["tmdb_episode_id"] == new.tmdb_episode_id
    assert plan.unmatched == ()


@pytest.mark.parametrize(
    ("known", "new"),
    [
        (_known(), _ep(1, 2, tvdb_episode_id=999, air="2020-01-20")),
        (_known(), _ep(1, 3, air="2020-01-05")),
        (_known(), _ep(1, 3)),
        (_known(), _ep(3, 1, air="2022-01-01")),
        ([_ep(1, 1, tvdb_episode_id=501), _ep(1, 5, tvdb_episode_id=502)],
         _ep(1, 6, air="2020-01-15")),
        ([_ep(1, 1, tvdb_episode_id=501), _ep(2, 1, tvdb_episode_id=502)],
         _ep(2, 2, air="2020-01-15")),
    ],
)  # fmt: skip
def test_a_frozen_series_leaves_out_and_reports_a_new_episode_it_cannot_place(known, new):
    plan = plan_refresh(_series(*known, new), "frozen", stored=_stored())
    assert not any(i.get("frozen_new") for i in plan.episodes)
    assert new in plan.unmatched


def test_a_new_frozen_episode_is_stored_once_and_stays_matched_when_renamed(conn):
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW,
                           numbering_source="frozen")  # fmt: skip
    for row in _stored():
        store.add_episode(conn, sid, row["season_number"], row["episode_number"],
                          tvdb_episode_id=row["tvdb_episode_id"], title=row["title"],
                          air_date_utc=row["air_date_utc"])  # fmt: skip
    for title, air in (("TBA", "2026-02-01"), ("The Third", "2026-02-03")):
        new = _ep(1, 3, title=title, air=air)
        plan = plan_refresh(
            _series(*_known(), new), "frozen", stored=store.list_episodes(conn, sid)
        )
        store.refresh_episodes(conn, sid, plan.episodes, NOW)
    rows = [r for r in store.list_episodes(conn, sid) if r["episode_number"] == 3]
    assert [(r["title"], r["numbering_review"], r["monitored"]) for r in rows] == [
        ("The Third", 0, 1)
    ]
