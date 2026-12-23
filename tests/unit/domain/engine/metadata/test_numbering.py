"""Numbering a refresh: TVmaze disputes, scene and absolute numbers, frozen series."""

from __future__ import annotations

from dataclasses import replace

import pytest

from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.metadata.anime_lists import AnimeEntry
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
    """The plan's numbered items by place; an episode the group leaves out has none."""
    return {(i["season_number"], i["episode_number"]): i for i in plan.episodes
            if not i.get("unplaced")}  # fmt: skip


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


@pytest.mark.parametrize("tvmaze", [None, (), _seasons(_ep(0, 1))])
def test_without_a_tvmaze_listing_nothing_is_disputed_and_nothing_counts_as_checked(tvmaze):
    plan = plan_refresh(_series(*_two_seasons()), "tmdb", tvmaze=tvmaze)
    assert plan.disputes == ()
    assert {i["disputed"] for i in plan.episodes} == {None}


def test_an_empty_tvmaze_listing_starts_no_running_count():
    plan = plan_refresh(_series(*_two_seasons()), "tmdb", series_type="anime", tvmaze=())
    assert set(_absolutes(plan).values()) == {None}


def test_a_dispute_carries_its_reason_and_both_sources_episodes_to_the_review_list(conn):
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    tmdb = _series(_ep(1, 1, air="2020-01-01", title="The Lake"))
    tvmaze = _seasons(_ep(1, 1, air="2020-03-01", title="The Lake"))
    store.refresh_episodes(conn, sid, plan_refresh(tmdb, "tmdb", tvmaze=tvmaze).episodes, NOW)
    [row] = store.episodes_for_review(conn, sid)
    assert "air dates" in row["review_reason"]
    assert "2020-01-01" in row["review_reason"] and "2020-03-01" in row["review_reason"]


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


def test_a_special_the_group_leaves_out_at_a_number_it_gives_another_is_reported(conn):
    tmdb = _series(_ep(0, 1, tmdb=1), _ep(0, 2, tmdb=2), _ep(1, 1))
    group = _group((2, 0, 0), (101, 1, 0))
    plan = plan_refresh(tmdb, "tmdb_group:abc123", group=group)
    assert [e.tmdb_episode_id for e in plan.unmatched] == [1]
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    store.refresh_episodes(conn, sid, plan_refresh(tmdb, "tmdb").episodes, NOW)
    conn.execute("UPDATE engine_series SET numbering_source = 'tmdb_group:abc123'")
    conn.commit()
    store.refresh_episodes(conn, sid, plan.episodes, NOW)
    at_s00e01 = [r for r in store.list_episodes(conn, sid) if (r["season_number"],
                 r["episode_number"]) == (0, 1) and not r["numbering_review"]]  # fmt: skip
    assert [r["tmdb_episode_id"] for r in at_s00e01] == [2]


def test_a_picked_group_lacking_the_newest_episode_keeps_its_row_without_asking(conn):
    episodes = [_ep(1, 1, air="2020-01-01"), _ep(1, 2, air="2020-01-08"),
                _ep(1, 3, air="2020-01-15")]  # fmt: skip
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    store.refresh_episodes(conn, sid, plan_refresh(_series(*episodes), "tmdb").episodes, NOW)
    conn.execute("UPDATE engine_series SET numbering_source = 'tmdb_group:abc123'")
    conn.commit()
    plan = plan_refresh(_series(*episodes), "tmdb_group:abc123",
                        group=_group((101, 1, 0), (102, 1, 1)))  # fmt: skip
    store.refresh_episodes(conn, sid, plan.episodes, NOW)
    rows = store.list_episodes(conn, sid)
    assert [(r["tmdb_episode_id"], r["numbering_review"]) for r in rows] == [
        (101, 0), (102, 0), (103, 0)
    ]  # fmt: skip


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


def test_anime_absolute_numbers_come_from_one_source_xem_then_the_tmdb_group_then_a_count():
    tvmaze = _seasons(*_two_seasons())
    group = _group((201, 1, 0), (102, 1, 1), (101, 1, 2))
    plan = _anime(tvmaze=tvmaze, xem=[_xem(1, 1, absolute=7)], absolute_group=group)
    assert _absolutes(plan) == {(1, 1): 7, (1, 2): None, (2, 1): None}
    assert _absolutes(_anime(tvmaze=tvmaze, absolute_group=group)) == {
        (1, 1): 3, (1, 2): 2, (2, 1): 1
    }  # fmt: skip
    assert _absolutes(_anime(tvmaze=tvmaze)) == {(1, 1): 1, (1, 2): 2, (2, 1): 3}


def test_an_episode_the_chosen_source_lacks_gets_no_number_from_another_source():
    episodes = [_ep(1, n, air=f"2020-01-0{n}") for n in range(1, 6)]
    group = _group((101, 1, 0), (102, 1, 1), (104, 1, 2))
    plan = plan_refresh(_series(*episodes), "tmdb", series_type="anime",
                        tvmaze=_seasons(*episodes), absolute_group=group)  # fmt: skip
    assert _absolutes(plan) == {(1, 1): 1, (1, 2): 2, (1, 3): None, (1, 4): 3, (1, 5): None}


def _one_season(*numbers):
    return _series(*(_ep(1, n, air=f"2020-01-{n:02d}") for n in numbers))


def _long_runner(entries, **kwargs):
    # Episode 3 is missing, so a running count would refuse the season.
    return plan_refresh(
        _one_season(1, 2, 4), "tmdb", series_type="anime", anime_entries=entries, **kwargs
    )


def test_an_anime_list_that_marks_the_series_absolute_numbers_its_single_season_by_episode():
    plan = _long_runner([AnimeEntry(1, None, 0, absolute=True)])
    assert _absolutes(plan) == {(1, 1): 1, (1, 2): 2, (1, 4): 4}


def test_an_entry_with_no_season_that_is_not_marked_absolute_gives_no_absolute_number():
    assert set(_absolutes(_long_runner([AnimeEntry(1, None, 0)])).values()) == {None}


def test_the_anime_list_gives_no_absolute_number_when_an_entry_names_a_season_or_none_is_listed():
    assert set(
        _absolutes(
            _long_runner([AnimeEntry(1, None, 0, absolute=True), AnimeEntry(2, 1, 0)])
        ).values()
    ) == {None}
    assert set(_absolutes(_long_runner([])).values()) == {None}


def test_the_anime_list_gives_no_absolute_number_to_a_series_with_two_regular_seasons():
    plan = plan_refresh(
        _series(*_two_seasons()),
        "tmdb",
        series_type="anime",
        anime_entries=[AnimeEntry(1, None, 0, absolute=True)],
    )
    assert set(_absolutes(plan).values()) == {None}


def test_xem_absolute_numbers_win_over_the_anime_list():
    plan = _long_runner(
        [AnimeEntry(1, None, 0, absolute=True)],
        xem=[_xem(1, 1, absolute=7)],
        tvmaze=_seasons(*_one_season(1, 2, 4).seasons[0].episodes),
    )
    assert _absolutes(plan)[(1, 1)] == 7


def test_the_anime_list_leaves_a_disputed_episode_without_an_absolute_number():
    tvmaze = _seasons(
        _ep(1, 1, air="2020-01-01"), _ep(1, 2, air="2020-03-03"), _ep(1, 4, air="2020-01-04")
    )
    plan = _long_runner([AnimeEntry(1, None, 0, absolute=True)], tvmaze=tvmaze)
    assert _absolutes(plan) == {(1, 1): 1, (1, 2): None, (1, 4): 4}


def test_an_absolute_number_two_episodes_would_share_is_flagged_not_written():
    xem = [_xem(1, 1, absolute=1), _xem(1, 2, absolute=2), _xem(2, 1, absolute=2)]
    plan = _anime(tvmaze=_seasons(*_two_seasons()), xem=xem)
    items = _by_place(plan)
    assert _absolutes(plan) == {(1, 1): 1, (1, 2): None, (2, 1): None}
    assert [p for p, i in items.items() if i["disputed"]] == [(1, 2), (2, 1)]
    assert {(d.season_number, d.episode_number) for d in plan.disputes} == {(1, 2), (2, 1)}


def test_xem_absolute_numbers_go_only_to_episodes_tvmaze_confirms():
    xem = [_xem(1, 1, absolute=11), _xem(1, 2, absolute=12), _xem(2, 1, absolute=13)]
    plan = _anime(tvmaze=_seasons(*_two_seasons(s1e2="2020-03-08")), xem=xem)
    assert _absolutes(plan) == {(1, 1): 11, (1, 2): None, (2, 1): 13}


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


def test_an_absolute_number_left_from_an_earlier_source_is_flagged_where_it_repeats(conn):
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW, series_type="anime")
    episodes = [*_two_seasons(), _ep(2, 2, air="2021-01-08")]
    tvmaze = _seasons(*episodes)
    counted = plan_refresh(_series(*episodes), "tmdb", series_type="anime", tvmaze=tvmaze)
    store.refresh_episodes(conn, sid, counted.episodes, NOW)
    xem = [_xem(1, 1, absolute=1), _xem(1, 2, absolute=2), _xem(2, 1, absolute=4)]
    lagging = plan_refresh(_series(*episodes), "tmdb", series_type="anime", tvmaze=tvmaze, xem=xem)
    store.refresh_episodes(conn, sid, lagging.episodes, NOW)
    flagged = {(r["season_number"], r["episode_number"]) for r in store.episodes_for_review(conn)}
    assert flagged == {(2, 1), (2, 2)}


def test_a_standard_series_gets_no_absolute_numbers():
    tvmaze = _seasons(*_two_seasons())
    plan = plan_refresh(_series(*_two_seasons()), "tmdb", tvmaze=tvmaze,
                        xem=[_xem(1, 1, absolute=7)])  # fmt: skip
    assert set(_absolutes(plan).values()) == {None}


# --- frozen ---------------------------------------------------------------------


def _row(id_, season, number, *, tvdb=None, tmdb=None, title=None, air=None, absolute=None):
    return {"id": id_, "season_number": season, "episode_number": number,
            "tvdb_episode_id": tvdb, "tmdb_episode_id": tmdb, "title": title,
            "air_date_utc": air, "absolute_number": absolute,
            "source_disputed": None}  # fmt: skip


def test_a_frozen_series_without_fetched_tvdb_ids_adds_no_new_episode(conn):
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW,
                           numbering_source="frozen")  # fmt: skip
    store.add_episode(conn, sid, 1, 1, tvdb_episode_id=501, title="One", air_date_utc="2020-01-01")
    store.add_episode(conn, sid, 1, 2, tvdb_episode_id=502, title="Two", air_date_utc="2020-01-08")
    tmdb = _series(_ep(1, 1, title="Pilot", air="2020-01-01"),
                   _ep(1, 2, title="Two", air="2020-01-08"),
                   _ep(1, 3, title="Three", air="2020-01-15"))  # fmt: skip
    tvmaze = _seasons(_ep(1, 1, air="2020-01-01"), _ep(1, 2, air="2020-01-08"),
                      _ep(1, 3, air="2020-01-15"))  # fmt: skip
    plan = plan_refresh(tmdb, "frozen", tvmaze=tvmaze, stored=store.list_episodes(conn, sid))
    assert not any(i.get("frozen_new") for i in plan.episodes)
    assert {e.episode_number for e in plan.unmatched} == {1, 3}
    fetched = {(1, 1): 501, (1, 2): 502, (1, 3): 503}
    plan = plan_refresh(tmdb, "frozen", tvmaze=tvmaze, stored=store.list_episodes(conn, sid),
                        tvdb_ids=fetched)  # fmt: skip
    store.refresh_episodes(conn, sid, plan.episodes, NOW)
    assert [r["tmdb_episode_id"] for r in store.list_episodes(conn, sid)] == [101, 102, 103]
    again = plan_refresh(tmdb, "frozen", tvmaze=tvmaze, stored=store.list_episodes(conn, sid))
    assert again.unmatched == () and len(again.episodes) == 3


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


def test_a_frozen_episode_is_matched_by_title_with_a_stored_utc_date_a_day_later():
    stored = [_row(1, 1, 1, tvdb=501, title="One", air="2020-01-02T02:00:00Z"),
              _row(2, 1, 2, tvdb=502, title="Two", air="2020-01-09T02:00:00Z")]  # fmt: skip
    tmdb = _series(_ep(1, 1, title="One", air="2020-01-01"),
                   _ep(1, 2, title="Two", air="2020-01-08"))  # fmt: skip
    plan = plan_refresh(tmdb, "frozen", stored=stored)
    tied = {p: i["tmdb_episode_id"] for p, i in _by_place(plan).items()}
    assert tied == {(1, 1): 101, (1, 2): 102}
    assert plan.unmatched == ()


@pytest.mark.parametrize(
    ("stored", "listed"),
    [
        ([_row(1, 1, 1, tvdb=1, title="Same", air="2020-01-01"),
          _row(2, 1, 2, tvdb=2, title="Same", air="2020-01-01")],
         [_ep(1, 1, tvdb_episode_id=9, title="Same", air="2020-01-01")]),
        ([_row(1, 1, 1, tvdb=1, title="Same", air="2020-01-01"),
          _row(2, 1, 2, tvdb=2, title="Same", air="2020-01-03")],
         [_ep(1, 1, tvdb_episode_id=9, title="Same", air="2020-01-02")]),
        ([_row(1, 1, 1, tvdb=1, title="Same", air="2020-01-01")],
         [_ep(1, 1, tvdb_episode_id=8, title="Same", air="2020-01-01"),
          _ep(1, 2, tvdb_episode_id=9, title="Same", air="2020-01-02")]),
        # Nor is it added as a new episode, though it would follow the stored ones.
        ([_row(1, 1, 1, tvdb=501, title="One", air="2020-01-01"),
          _row(2, 1, 2, tvdb=502, title="Same", air="2020-01-08"),
          _row(3, 1, 3, tvdb=503, title="Same", air="2020-01-08")],
         [_ep(1, 1, tvdb_episode_id=501, title="One", air="2020-01-01"),
          _ep(1, 4, tvdb_episode_id=999, title="Same", air="2020-01-08")]),
    ],
)  # fmt: skip
def test_a_title_and_air_date_that_fit_more_than_one_episode_match_none(stored, listed):
    plan = plan_refresh(_series(*listed), "frozen", stored=stored)
    same = {e for e in listed if e.title == "Same"}
    assert same <= set(plan.unmatched)
    assert not any(i.get("title") == "Same" or i.get("frozen_new") for i in plan.episodes)


_FILED = [(1, n, 100 + n, f"Part {n}", f"2020-01-{n:02d}") for n in (1, 2, 3)]


@pytest.mark.parametrize(
    ("wanted_rows", "listed", "tvdb_ids", "stays"),
    [
        # The source no longer has a fourth part: all it lists is tied.
        ([(1, 4, 104, "Part 4", "2020-01-04")], [], {}, False),
        # A special of another year is no doubt, dated or not.
        ([(1, 4, 104, "Part 4", "2020-01-04")], [_ep(0, 1, air="2024-01-01", title="Extra"),
                                                 _ep(0, 2, title="Extra 2")], {}, False),
        # Another id and title, at its number, aired with it, a few days off, or not dated.
        ([(1, 4, 104, "Part 4", "2020-01-04")], [_ep(1, 4, air="2020-01-04", title="New")], {}, True),
        ([(1, 4, 104, "Part 4", "2020-01-04")], [_ep(1, 4, air="2020-01-08", title="New")], {}, True),
        ([(1, 4, 104, "Part 4", None)], [_ep(1, 4, title="New")], {}, True),
        # Two seasons here that the source has as one.
        ([(2, 1, 104, "Part 4", "2021-01-04"), (2, 2, 105, "Part 5", "2021-01-05")],
         [_ep(1, 4, tmdb=94, air="2021-01-04", title="Four"),
          _ep(1, 5, tmdb=95, air="2021-01-05", title="Five")], {(1, 4): 104}, True),
        # Under its old name, years off.
        ([(1, 4, 104, "The Tide", "2020-01-04")],
         [_ep(3, 1, air="2023-01-01", title="The Tide")], {}, True),
        # One whose TVDB id is not read yet may be any.
        ([(1, 4, 104, "Part 4", "2020-01-04")], [_ep(0, 1, air="2024-01-01", title="Extra")],
         None, True),
    ],
)  # fmt: skip
def test_a_frozen_episode_is_dropped_only_where_nothing_the_source_lists_may_be_it(
    conn, wanted_rows, listed, tvdb_ids, stays
):
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW,
                           numbering_source="frozen")  # fmt: skip
    ids = [
        store.add_episode(conn, sid, s, n, tvdb_episode_id=tvdb, title=title, air_date_utc=air)
        for s, n, tvdb, title, air in [*_FILED, *wanted_rows]
    ]
    source = _series(*(_ep(s, n, title=t, air=air) for s, n, _, t, air in _FILED), *listed)
    fetched = {(s, n): tvdb for s, n, tvdb, _, _ in _FILED}
    if tvdb_ids is not None:
        fetched |= {(e.season_number, e.episode_number): None for e in listed} | tvdb_ids
    for day in (1, 2, 3):
        plan = plan_refresh(
            source, "frozen", stored=store.list_episodes(conn, sid), tvdb_ids=fetched
        )
        store.refresh_episodes(
            conn, sid, plan.episodes, f"2026-01-0{day}T12:00:00+00:00", untied=plan.untied
        )

    looked_for = {r["id"] for r in wanted.wanted_episodes(conn, lambda f, p: False)}
    missing = set(ids[len(_FILED) :])
    assert missing & looked_for == (missing if stays else set())


def test_an_answer_that_is_not_whole_is_certain_of_nothing():
    whole = _series(_ep(1, 1))
    for source, stored in (("tmdb", ()), ("frozen", [_row(1, 1, 1, tmdb=101)])):
        assert plan_refresh(whole, source, stored=stored).untied == ()
        assert plan_refresh(replace(whole, whole=False), source, stored=stored).untied is None


def test_a_title_ties_nothing_without_both_air_dates():
    stored = [_row(1, 1, 1, tvdb=501, title="One")]
    plan = plan_refresh(_series(_ep(1, 1, title="One", air="2020-01-01")), "frozen", stored=stored)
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
        _ep(1, 3, air="2020-01-15", title="Third", tvdb_episode_id=503),
        _ep(1, 3, air="2020-01-08", title="Second, part two", tvdb_episode_id=503),
        _ep(2, 1, air="2021-01-01", tvdb_episode_id=601),
        _ep(0, 2, air="2020-06-01", tvdb_episode_id=802),
    ],
)
def test_a_frozen_series_adds_a_new_episode_that_follows_its_stored_ones(new):
    tvmaze = _seasons(_ep(new.season_number, new.episode_number, air=new.air_date_utc))
    plan = plan_refresh(_series(*_known(), new), "frozen", stored=_stored(), tvmaze=tvmaze)
    item = _by_place(plan)[(new.season_number, new.episode_number)]
    assert item["frozen_new"] and item["tmdb_episode_id"] == new.tmdb_episode_id
    assert not item["disputed"]
    assert plan.unmatched == ()


def _tvdb_order(known):
    """TVmaze, which numbers as TVDB: the first *known* of One, Two, Three a week apart."""
    return _seasons(*(e for e in (_ep(1, 1, air="2020-01-01", title="One"),
                                  _ep(1, 2, air="2020-01-08", title="Two"),
                                  _ep(1, 3, air="2020-01-15", title="Three"))
                      if e.episode_number <= known))  # fmt: skip


@pytest.mark.parametrize("consulted", [True, False])
def test_a_frozen_series_never_shifts_new_episodes_after_tmdb_splits_a_double_bill(conn, consulted):
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW,
                           numbering_source="frozen")  # fmt: skip
    store.add_episode(conn, sid, 1, 1, tvdb_episode_id=501, title="One", air_date_utc="2020-01-01")
    store.add_episode(conn, sid, 1, 2, tvdb_episode_id=502, title="Two", air_date_utc="2020-01-08")
    split = [_ep(1, 1, tvdb_episode_id=501, title="One", air="2020-01-01"),
             _ep(1, 2, tvdb_episode_id=502, title="Two (1)", air="2020-01-08"),
             _ep(1, 3, title="Two (2)", air="2020-01-08")]  # fmt: skip
    three = _ep(1, 4, tvdb_episode_id=503, title="Three", air="2020-01-15")
    for listed, known in ((split, 2), ([*split, three], 3)):
        tvmaze = _tvdb_order(known) if consulted else None
        # TMDB holds no TVDB id for the second part of the split.
        plan = plan_refresh(_series(*listed), "frozen", tvmaze=tvmaze, tvdb_ids={(1, 3): None},
                            stored=store.list_episodes(conn, sid))  # fmt: skip
        store.refresh_episodes(conn, sid, plan.episodes, NOW)
    wanted_titles = {r["title"] for r in wanted.wanted_episodes(conn, lambda f, p: False)}
    assert wanted_titles == {"One", "Two (1)"}
    flagged = {r["title"] for r in store.episodes_for_review(conn, sid)}
    assert flagged == {"Two (2)", "Three"}


@pytest.mark.parametrize(("xem", "expected"), [([_xem(1, 2, absolute=2)], 2), ([], None)])
def test_a_new_frozen_anime_episode_tvmaze_cannot_confirm_gets_an_xem_number_never_a_guess(
    xem, expected
):
    stored = [_row(1, 1, 1, tvdb=501, title="One", air="2020-01-01", absolute=1)]
    new = _ep(1, 2, tvdb_episode_id=502, title="Two", air="2020-01-08")
    plan = plan_refresh(_series(_ep(1, 1, tvdb_episode_id=501), new), "frozen",
                        series_type="anime", xem=xem, stored=stored)  # fmt: skip
    item = _by_place(plan)[(1, 2)]
    assert item["disputed"] and item["absolute_number"] == expected


@pytest.mark.parametrize(
    ("stored_absolute", "xem", "group", "expected"),
    [
        (1, [_xem(1, 2, absolute=2)], None, 2),
        (5, [], _group((101, 1, 0), (102, 1, 1), group_id="abs1"), 2),
        (1, [], None, 2),
        (None, [], None, None),
        (1, [_xem(1, 2, absolute=1)], None, None),
    ],
)
def test_a_new_episode_of_a_frozen_anime_series_gets_an_absolute_number_or_a_flag(
    stored_absolute, xem, group, expected
):
    stored = [_row(1, 1, 1, tvdb=501, title="One", air="2020-01-01", absolute=stored_absolute)]
    new = _ep(1, 2, tvdb_episode_id=502, title="Two", air="2020-01-08")
    plan = plan_refresh(
        _series(_ep(1, 1, tvdb_episode_id=501), new), "frozen", series_type="anime",
        tvmaze=_seasons(_ep(1, 1, air="2020-01-01"), _ep(1, 2, air="2020-01-08")),
        xem=xem, absolute_group=group, stored=stored,
    )  # fmt: skip
    item = _by_place(plan)[(1, 2)]
    assert item["frozen_new"] and item.get("absolute_number") == expected
    assert bool(item["disputed"]) == (expected is None)


@pytest.mark.parametrize(
    ("known", "new"),
    [
        (_known(), _ep(1, 2, tvdb_episode_id=999, air="2020-01-20")),
        (_known(), _ep(1, 3, air="2020-01-05", tvdb_episode_id=503)),
        (_known(), _ep(1, 3, tvdb_episode_id=503)),
        (_known(), _ep(3, 1, air="2022-01-01", tvdb_episode_id=701)),
        ([_ep(1, 1, tvdb_episode_id=501), _ep(1, 5, tvdb_episode_id=502)],
         _ep(1, 6, air="2020-01-15", tvdb_episode_id=506)),
        ([_ep(1, 1, tvdb_episode_id=501), _ep(2, 1, tvdb_episode_id=502)],
         _ep(2, 2, air="2020-01-15", tvdb_episode_id=602)),
    ],
)  # fmt: skip
def test_a_frozen_series_leaves_out_and_reports_a_new_episode_it_cannot_place(known, new):
    plan = plan_refresh(_series(*known, new), "frozen", stored=_stored())
    assert not any(i.get("frozen_new") for i in plan.episodes)
    assert new in plan.unmatched


def _frozen_series(conn, **extra):
    """A frozen series holding _stored()'s episodes, as migration leaves them."""
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW,
                           numbering_source="frozen", **extra)  # fmt: skip
    for row in _stored():
        store.add_episode(conn, sid, row["season_number"], row["episode_number"],
                          tvdb_episode_id=row["tvdb_episode_id"], title=row["title"],
                          air_date_utc=row["air_date_utc"])  # fmt: skip
    return sid


def test_a_new_frozen_episode_is_stored_once_and_stays_matched_when_renamed(conn):
    sid = _frozen_series(conn)
    for title, air in (("TBA", "2026-02-01"), ("The Third", "2026-02-03")):
        new = _ep(1, 3, title=title, air=air, tvdb_episode_id=503)
        plan = plan_refresh(
            _series(*_known(), new),
            "frozen",
            stored=store.list_episodes(conn, sid),
            tvmaze=_seasons(_ep(1, 3, air=air)),
        )
        store.refresh_episodes(conn, sid, plan.episodes, NOW)
    rows = [r for r in store.list_episodes(conn, sid) if r["episode_number"] == 3]
    assert [(r["title"], r["numbering_review"], r["monitored"]) for r in rows] == [
        ("The Third", 0, 1)
    ]


def _refresh_frozen(conn, sid, listed, tvmaze, **extra):
    """Refresh a frozen series; the titles then flagged for review."""
    plan = plan_refresh(_series(*listed), "frozen", tvmaze=tvmaze,
                        stored=store.list_episodes(conn, sid), **extra)  # fmt: skip
    store.refresh_episodes(conn, sid, plan.episodes, NOW)
    return {r["title"] for r in store.episodes_for_review(conn, sid)}


_THIRD = _ep(1, 3, tvdb_episode_id=503, title="Third", air="2020-01-15")
_LACKING = _seasons(_ep(1, 1, air="2020-01-01"), _ep(1, 2, air="2020-01-08"))
_CONFIRMING = _seasons(_ep(1, 1, air="2020-01-01"), _ep(1, 2, air="2020-01-08"),
                       _ep(1, 3, air="2020-01-16T01:00:00+00:00"))  # fmt: skip


@pytest.mark.parametrize("first", [_LACKING, None], ids=["tvmaze lacks it", "tvmaze down"])
def test_a_new_frozen_episode_stays_flagged_through_an_outage_until_tvmaze_confirms_it(conn, first):
    sid = _frozen_series(conn)
    assert _refresh_frozen(conn, sid, [*_known(), _THIRD], first) == {"Third"}
    assert _refresh_frozen(conn, sid, [*_known(), _THIRD], None) == {"Third"}
    assert _refresh_frozen(conn, sid, [*_known(), _THIRD], _CONFIRMING) == set()
    wanted_titles = {r["title"] for r in wanted.wanted_episodes(conn, lambda f, p: False)}
    assert "Third" in wanted_titles


def test_a_frozen_episode_is_checked_against_tvmaze_at_its_stored_number(conn):
    sid = _frozen_series(conn)
    assert _refresh_frozen(conn, sid, [*_known(), _THIRD], _CONFIRMING) == set()
    # TMDB now numbers it S01E04; TVmaze, like the stored numbering, keeps S01E03.
    moved = _ep(1, 4, tmdb=103, tvdb_episode_id=503, title="Third", air="2020-01-15")
    assert _refresh_frozen(conn, sid, [*_known(), moved], _CONFIRMING) == set()
    late = _seasons(_ep(1, 1, air="2020-01-01"), _ep(1, 2, air="2020-01-08"),
                    _ep(1, 3, air="2020-02-20"))  # fmt: skip
    assert _refresh_frozen(conn, sid, [*_known(), moved], late) == {"Third"}
    assert "2020-02-20" in store.episodes_for_review(conn, sid)[0]["review_reason"]


def test_a_migrated_frozen_episode_is_not_flagged_when_tvmaze_numbers_it_differently(conn):
    sid = _frozen_series(conn)
    elsewhere = _seasons(_ep(1, 1, air="2020-03-01"), _ep(1, 2, air="2020-03-08"))
    known = [_ep(1, 1, tvdb_episode_id=501, air="2020-01-01"),
             _ep(1, 2, tvdb_episode_id=502, air="2020-01-08"), _ep(0, 1, tvdb_episode_id=801)]  # fmt: skip
    assert _refresh_frozen(conn, sid, known, elsewhere) == set()


def test_a_new_frozen_episode_a_person_accepted_stays_settled_while_tvmaze_disagrees(conn):
    sid = _frozen_series(conn)
    assert _refresh_frozen(conn, sid, [*_known(), _THIRD], _LACKING) == {"Third"}
    third = next(r["id"] for r in store.list_episodes(conn, sid) if r["title"] == "Third")
    store.accept_source_numbering(conn, third)
    assert _refresh_frozen(conn, sid, [*_known(), _THIRD], _LACKING) == set()


def test_a_new_frozen_anime_episode_without_an_absolute_number_stays_flagged(conn):
    sid = _frozen_series(conn, series_type="anime")
    listed = [*_known(), _THIRD]
    assert _refresh_frozen(conn, sid, listed, _CONFIRMING, series_type="anime") == {"Third"}
    assert _refresh_frozen(conn, sid, listed, _CONFIRMING, series_type="anime") == {"Third"}


# --- Air times and runtimes from TVmaze ---------------------------------------


def test_a_bare_tmdb_date_takes_the_time_tvmaze_gives_for_the_same_episode():
    tmdb = _series(_ep(1, 1, air="2020-01-05"), _ep(1, 2, air="2020-01-12"))
    tvmaze = _seasons(
        _ep(1, 1, air="2020-01-06T03:30:00+00:00"), _ep(1, 2, air="2020-01-12T20:00:00+00:00")
    )
    items = _by_place(plan_refresh(tmdb, "tmdb", tvmaze=tvmaze))
    assert items[(1, 1)]["air_date_utc"] == "2020-01-06T03:30:00+00:00"
    assert items[(1, 2)]["air_date_utc"] == "2020-01-12T20:00:00+00:00"


def test_a_date_stays_a_date_without_tvmaze_or_where_the_sources_dispute_the_day():
    tmdb = _series(_ep(1, 1, air="2020-01-05"), _ep(1, 2, air="2020-01-12"))
    assert _by_place(plan_refresh(tmdb, "tmdb"))[(1, 1)]["air_date_utc"] == "2020-01-05"
    apart = _seasons(
        _ep(1, 1, air="2020-01-05T03:30:00+00:00"), _ep(1, 2, air="2020-01-19T20:00:00+00:00")
    )
    plan = plan_refresh(tmdb, "tmdb", tvmaze=apart)
    assert [d.episode_number for d in plan.disputes] == [2]
    items = _by_place(plan)
    assert items[(1, 1)]["air_date_utc"] == "2020-01-05T03:30:00+00:00"
    assert items[(1, 2)]["air_date_utc"] == "2020-01-12"


def test_a_time_tmdb_already_gives_is_kept_and_a_bare_tvmaze_date_adds_nothing():
    tmdb = _series(_ep(1, 1, air="2020-01-05T22:00:00+00:00"), _ep(1, 2, air="2020-01-12"))
    tvmaze = _seasons(_ep(1, 1, air="2020-01-05T23:00:00+00:00"), _ep(1, 2, air="2020-01-12"))
    items = _by_place(plan_refresh(tmdb, "tmdb", tvmaze=tvmaze))
    assert items[(1, 1)]["air_date_utc"] == "2020-01-05T22:00:00+00:00"
    assert items[(1, 2)]["air_date_utc"] == "2020-01-12"


def test_an_episode_without_a_runtime_takes_tvmazes_and_the_series_gets_the_median():
    tmdb = _series(
        _ep(1, 1, air="2020-01-05", runtime_minutes=40),
        _ep(1, 2, air="2020-01-12"),
        _ep(1, 3, air="2020-01-19"),
    )
    tvmaze = _seasons(
        _ep(1, 1, air="2020-01-05", runtime_minutes=60),
        _ep(1, 2, air="2020-01-12", runtime_minutes=44),
        _ep(1, 3, air="2020-01-19"),
    )
    plan = plan_refresh(tmdb, "tmdb", tvmaze=tvmaze)
    runtimes = {p: i.get("runtime_minutes") for p, i in _by_place(plan).items()}
    assert runtimes == {(1, 1): 40, (1, 2): 44, (1, 3): None}
    assert plan.runtime_minutes == 40


def test_the_series_runtime_tmdb_gives_wins_and_none_is_none():
    tmdb = _series(_ep(1, 1, air="2020-01-05"))
    assert plan_refresh(replace(tmdb, runtime_minutes=47), "tmdb").runtime_minutes == 47
    assert plan_refresh(tmdb, "tmdb").runtime_minutes is None


def test_a_frozen_series_takes_the_air_time_for_an_episode_tvmaze_confirms(conn):
    sid = store.add_series(
        conn, tmdb_id=1, title="Example Show", now=NOW, numbering_source="frozen"
    )
    store.add_episode(conn, sid, 1, 1, tvdb_episode_id=501, air_date_utc="2020-01-05")
    tmdb = _series(_ep(1, 1, tvdb_episode_id=501, air="2020-01-05"))
    tvmaze = _seasons(_ep(1, 1, air="2020-01-06T03:30:00+00:00", runtime_minutes=44))
    plan = plan_refresh(tmdb, "frozen", tvmaze=tvmaze, stored=store.list_episodes(conn, sid))
    store.refresh_episodes(conn, sid, plan.episodes, NOW)
    row = store.list_episodes(conn, sid)[0]
    assert (row["air_date_utc"], row["runtime_minutes"]) == ("2020-01-06T03:30:00+00:00", 44)


# --- The night an episode aired -------------------------------------------------


def _night(season, number, night, late=True):
    """An episode as TVmaze gives it, by the night, with its time in UTC on the next day."""
    day = int(night[-2:]) + 1
    return _ep(season, number, air=f"{night[:-2]}{day:02d}T05:35:00+00:00", aired_on=night,
               after_midnight=late)  # fmt: skip


def _days(plan):
    return {place: item.get("aired_on", "not said") for place, item in _by_place(plan).items()}


def test_an_episode_is_dated_by_its_night_however_tvmaze_numbers_it():
    tmdb = _series(_ep(5, 1, air="2020-01-07"), _ep(5, 2, air="2020-01-08"))
    nights = [_night(2020, 3, "2020-01-06"), _night(2020, 4, "2020-01-07")]
    assert _days(plan_refresh(tmdb, "tmdb", tvmaze=_seasons(*nights))) == {
        (5, 1): "2020-01-06",
        (5, 2): "2020-01-07",
    }


def test_tmdbs_day_stands_where_tvmaze_has_none_and_nothing_is_said_where_it_was_not_asked():
    tmdb = _series(_ep(5, 1, air="2020-01-06"))
    assert _days(plan_refresh(tmdb, "tmdb", tvmaze=())) == {(5, 1): "2020-01-06"}
    assert _days(plan_refresh(tmdb, "tmdb")) == {(5, 1): "not said"}


def test_a_night_is_unsure_where_both_days_fit_as_well_as_each_other():
    """One of TVmaze's nights is both the day and the day before, for all anyone can tell."""
    tmdb = _series(_ep(1, 1, air="2020-03-03"))
    far = _seasons(_night(2020, 1, "2020-01-06"))
    assert _days(plan_refresh(tmdb, "tmdb", tvmaze=far)) == {(1, 1): None}


def _by_year(count):
    """A show TMDB numbers by the season and TVmaze by the year."""
    nights = [f"2020-01-{n:02d}" for n in range(6, 6 + count)]
    ours = _series(*(_ep(5, n, air=night) for n, night in enumerate(nights, 1)))
    return ours, _seasons(*(_night(2020, n, day, late=False) for n, day in enumerate(nights, 1)))


def test_sources_that_share_no_season_dispute_no_number_and_pair_by_the_night():
    tmdb, tvmaze = _by_year(3)
    plan = plan_refresh(tmdb, "tmdb", tvmaze=tvmaze)
    assert plan.disputes == ()
    assert [i["disputed"] for i in plan.episodes] == [False] * 3
    assert _by_place(plan)[5, 1]["air_date_utc"] == "2020-01-07T05:35:00+00:00"


def test_sources_that_share_one_season_still_dispute_the_rest():
    tmdb, tvmaze = _by_year(3)
    shared = replace(_night(5, 1, "2020-01-06"), after_midnight=False)
    plan = plan_refresh(tmdb, "tmdb", tvmaze=(*_seasons(shared), *tvmaze))
    assert {(d.season_number, d.episode_number) for d in plan.disputes} >= {(5, 2), (5, 3)}


@pytest.mark.parametrize("series_type", ["standard", "anime"])
@pytest.mark.parametrize(
    ("season", "first", "year"),
    [(2, 1, 2020), (2, 2, 2020), (5, 1, 2010), (2021, 1, 2021)],
    ids=["the same nights", "an episode off", "ten years apart", "both by the year"],
)
def test_a_season_the_sources_number_otherwise_is_disputed_unless_one_goes_by_the_year(
    conn, series_type, season, first, year
):
    """A revival is one source's first season and the other's fifth: which is meant, nobody says."""
    ours = 2020 if season > 1900 else 1
    tmdb = _series(*(_ep(ours, n, air=f"2020-01-{5 + n:02d}") for n in (1, 2, 3)))
    tvmaze = _seasons(
        *(_night(season, n, f"{year}-01-{6 + at:02d}", late=False)
          for at, n in enumerate(range(first, first + 3)))
    )  # fmt: skip
    plan = plan_refresh(tmdb, "tmdb", tvmaze=tvmaze, series_type=series_type)
    assert {(d.season_number, d.episode_number) for d in plan.disputes} >= {
        (ours, 1), (ours, 2), (ours, 3)
    }  # fmt: skip
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW, series_type=series_type)
    store.refresh_episodes(conn, sid, plan.episodes, NOW)
    assert [r["numbering_review"] for r in store.list_episodes(conn, sid)] == [1, 1, 1]


def test_a_frozen_series_new_episode_is_not_confirmed_by_a_night_of_another_season(conn):
    tmdb, _ = _by_year(3)
    sid = store.add_series(
        conn, tmdb_id=1, title="Example Show", now=NOW, numbering_source="frozen"
    )
    for ep in tmdb.seasons[0].episodes[:2]:
        store.add_episode(conn, sid, 5, ep.episode_number, tmdb_episode_id=ep.tmdb_episode_id,
                          air_date_utc=ep.air_date_utc, tvdb_episode_id=ep.tmdb_episode_id)  # fmt: skip
    tvmaze = _seasons(*(_night(2, n, f"2020-01-{5 + n:02d}", late=False) for n in (1, 2, 3)))
    plan = plan_refresh(tmdb, "frozen", tvmaze=tvmaze, stored=store.list_episodes(conn, sid),
                        tvdb_ids={(5, n): 500 + n for n in (1, 2, 3)})  # fmt: skip
    store.refresh_episodes(conn, sid, plan.episodes, NOW)
    assert store.list_episodes(conn, sid)[2]["numbering_review"] == 1


def test_an_anime_gets_no_running_count_from_a_source_it_shares_no_season_with():
    tmdb, tvmaze = _by_year(3)
    plan = plan_refresh(tmdb, "tmdb", tvmaze=tvmaze, series_type="anime")
    assert [i["absolute_number"] for i in plan.episodes] == [None] * 3


def test_a_review_raised_for_the_numbering_alone_ends_with_the_next_refresh(conn):
    """A person's own flag, and what one settled, stay."""
    tmdb, tvmaze = _by_year(3)
    sid = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    plan = plan_refresh(tmdb, "tmdb", tvmaze=tvmaze)
    store.refresh_episodes(conn, sid, [{**i, "disputed": True} for i in plan.episodes], NOW)
    first, second, third = (r["id"] for r in store.list_episodes(conn, sid))
    conn.execute("UPDATE engine_episodes SET review_set_by_refresh = 0 WHERE id = ?", (second,))
    conn.execute(
        "UPDATE engine_episodes SET numbering_review = 0, numbering_settled = 1 WHERE id = ?",
        (third,),
    )
    conn.commit()

    store.refresh_episodes(conn, sid, plan.episodes, NOW)

    rows = {r["id"]: r for r in store.list_episodes(conn, sid)}
    assert [rows[i]["numbering_review"] for i in (first, second, third)] == [0, 1, 0]
    assert rows[third]["numbering_settled"] == 1


@pytest.mark.parametrize(("listed", "disputed"), [(3, 0), (2, 1)])
def test_a_frozen_series_new_episode_is_confirmed_by_its_night(conn, listed, disputed):
    """TVmaze numbers by the year, so only that it has an episode that night can confirm one."""
    tmdb, _ = _by_year(3)
    sid = store.add_series(
        conn, tmdb_id=1, title="Example Show", now=NOW, numbering_source="frozen"
    )
    for ep in tmdb.seasons[0].episodes[:2]:
        store.add_episode(conn, sid, 5, ep.episode_number, tmdb_episode_id=ep.tmdb_episode_id,
                          air_date_utc=ep.air_date_utc, tvdb_episode_id=ep.tmdb_episode_id)  # fmt: skip
    plan = plan_refresh(tmdb, "frozen", tvmaze=_by_year(listed)[1],
                        stored=store.list_episodes(conn, sid),
                        tvdb_ids={(5, n): 500 + n for n in (1, 2, 3)})  # fmt: skip
    store.refresh_episodes(conn, sid, plan.episodes, NOW)
    [new] = store.list_episodes(conn, sid)[2:]
    assert (new["episode_number"], new["numbering_review"]) == (3, disputed)


def test_a_special_goes_by_the_nights_around_it():
    tmdb = _series(_ep(0, 1, air="2020-01-08"), _ep(1, 1, air="2020-01-07"),
                   _ep(1, 2, air="2020-01-09"))  # fmt: skip
    nights = [_night(2020, 1, "2020-01-06"), _night(2020, 2, "2020-01-08")]
    assert _days(plan_refresh(tmdb, "tmdb", tvmaze=_seasons(*nights)))[0, 1] == "2020-01-07"


def test_a_frozen_series_is_dated_by_the_night_too(conn):
    sid = store.add_series(
        conn, tmdb_id=1, title="Example Show", now=NOW, numbering_source="frozen"
    )
    store.add_episode(conn, sid, 1, 1, tvdb_episode_id=501, air_date_utc="2020-01-06")
    tmdb = _series(_ep(1, 1, tvdb_episode_id=501, air="2020-01-06"))
    tvmaze = _seasons(_night(2020, 1, "2020-01-05"))
    plan = plan_refresh(tmdb, "frozen", tvmaze=tvmaze, stored=store.list_episodes(conn, sid))
    store.refresh_episodes(conn, sid, plan.episodes, NOW)
    assert store.list_episodes(conn, sid)[0]["aired_on"] == "2020-01-05"
