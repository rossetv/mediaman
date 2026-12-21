"""Setting the engine's shadow picks beside what the arrs grabbed."""

from __future__ import annotations

from datetime import UTC, datetime

from mediaman.domain.engine import shadow
from mediaman.domain.engine.shadow import Pick, arr_picks, compare, counts

SINCE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
AT = "2026-03-02T12:00:00+00:00"


def _pick(
    release="Show.S01E01.1080p.WEB-DL-GRP",
    *,
    kind="tv",
    outside_id=100,
    episodes=((1, 1),),
    quality="WEBDL-1080p",
    group="GRP",
    title="Show",
):
    return Pick(
        kind=kind,
        outside_id=outside_id,
        title=title,
        year=None,
        season=1 if kind == "tv" else None,
        episodes=frozenset(episodes) if kind == "tv" else frozenset(),
        release_title=release,
        quality=quality,
        release_group=group,
        indexer="Example",
        size_bytes=1,
        at=AT,
    )


def _movie(release, quality="Bluray-1080p", group="GRP", outside_id=500):
    return _pick(release, kind="movie", outside_id=outside_id, quality=quality, group=group)


def test_the_same_release_named_a_little_differently_agrees():
    mine = _movie("Film.2020.1080p.BluRay-GRP", group=None)
    rows = compare([mine], [_movie("Film 2020 1080p BluRay GRP", group=None)])
    assert [r.verdict for r in rows] == ["agree"]


def test_another_release_of_the_same_quality_from_the_same_group_agrees():
    rows = compare([_movie("Film.2020.1080p.BluRay-GRP")], [_movie("Film.2020.REPACK.BluRay-grp")])
    assert rows[0].verdict == "agree"


def test_a_release_from_another_group_differs_and_shows_both():
    mine, theirs = (
        _movie("Film.2020.1080p.BluRay-AAA", group="AAA"),
        _movie("Film-BBB", group="BBB"),
    )
    (row,) = compare([mine], [theirs])
    assert row.verdict == "differ"
    assert row.engine == (mine,) and row.arr == (theirs,)


def test_the_same_quality_without_a_known_group_on_either_side_differs():
    rows = compare([_movie("One", group=None)], [_movie("Two", group=None)])
    assert rows[0].verdict == "differ"


def test_a_title_only_one_side_took_is_engine_only_or_arr_only():
    rows = compare([_movie("Film-GRP", outside_id=1)], [_movie("Other-GRP", outside_id=2)])
    assert sorted(r.verdict for r in rows) == ["arr_only", "engine_only"]


def test_a_season_differs_when_any_episode_both_took_differs():
    mine = [
        _pick("S01E01-GRP", episodes=[(1, 1)]),
        _pick("S01E02-AAA", group="AAA", episodes=[(1, 2)]),
    ]
    theirs = [
        _pick("S01E01-GRP", episodes=[(1, 1)]),
        _pick("S01E02-BBB", group="BBB", episodes=[(1, 2)]),
    ]
    (row,) = compare(mine, theirs)
    assert row.verdict == "differ" and len(row.engine) == 2 and len(row.arr) == 2


def test_a_pack_agrees_with_singles_of_the_same_quality_and_group():
    pack = _pick("Show.S01.1080p.WEB-DL-GRP", episodes=[(1, 1), (1, 2)])
    singles = [_pick(f"Show.S01E0{n}.1080p.WEB-DL-GRP", episodes=[(1, n)]) for n in (1, 2)]
    assert compare([pack], singles)[0].verdict == "agree"


def test_a_season_where_the_sides_took_other_episodes_differs():
    rows = compare([_pick("E05-GRP", episodes=[(1, 5)])], [_pick("E01-GRP", episodes=[(1, 1)])])
    assert rows[0].verdict == "differ"


def test_seasons_of_one_show_are_judged_apart():
    rows = compare([_pick(episodes=[(1, 1)]), _pick(episodes=[(2, 1)])], [_pick(episodes=[(1, 1)])])
    assert sorted((r.season, r.verdict) for r in rows) == [(1, "agree"), (2, "engine_only")]


def test_disagreements_come_first_and_every_verdict_is_counted():
    rows = compare(
        [_movie("A-GRP", outside_id=1), _movie("B-AAA", group="AAA", outside_id=2)],
        [_movie("A-GRP", outside_id=1), _movie("B-BBB", group="BBB", outside_id=2)],
    )
    assert [r.verdict for r in rows] == ["differ", "agree"]
    assert counts(rows) == {"differ": 1, "engine_only": 0, "arr_only": 0, "agree": 1}


class _Arr:
    """Serves pages of grab history and remembers what was asked."""

    def __init__(self, *pages, total=None):
        self.pages = pages
        self.total = total if total is not None else sum(len(p) for p in pages)
        self.asked: list[str] = []

    def _get_page(self, path, *, quick=False):
        self.asked.append(path)
        page = int(path.split("page=")[1].split("&")[0])
        return (list(self.pages[page - 1]) if page <= len(self.pages) else []), self.total


def _sonarr_row(episode, *, download="abc", date=AT, title="Show.S01.1080p.WEB-DL-GRP"):
    return {
        "eventType": "grabbed",
        "date": date,
        "downloadId": download,
        "sourceTitle": title,
        "quality": {"quality": {"name": "WEBDL-1080p"}},
        "data": {"indexer": "Example", "releaseGroup": "GRP", "size": "123456"},
        "series": {"title": "Show", "tvdbId": 100},
        "episode": {"seasonNumber": 1, "episodeNumber": episode},
    }


def test_sonarr_rows_of_one_grab_become_one_pick_with_every_episode():
    arr = _Arr([_sonarr_row(1), _sonarr_row(2)])
    (pick,), complete = arr_picks(arr, "tv", SINCE)
    assert pick.episodes == {(1, 1), (1, 2)}
    assert (pick.outside_id, pick.quality, pick.release_group, pick.size_bytes) == (
        100,
        "WEBDL-1080p",
        "GRP",
        123456,
    )
    assert "eventType=1" in arr.asked[0]
    assert complete == SINCE


def test_reading_stops_at_the_edge_of_the_window():
    old = "2026-02-01T12:00:00Z"
    arr = _Arr(
        [_sonarr_row(1, download="new"), _sonarr_row(2, download="old", date=old)],
        [_sonarr_row(3, download="older", date=old)],
        total=500,
    )
    picks, _ = arr_picks(arr, "tv", SINCE)
    assert [p.episodes for p in picks] == [{(1, 1)}]
    assert len(arr.asked) == 1


def test_an_arr_date_with_no_zone_is_read_as_utc_and_does_not_break_the_window():
    arr = _Arr(
        [
            _sonarr_row(1, date="2026-03-02T12:00:00"),
            _sonarr_row(2, download="old", date="2026-02-01T12:00:00"),
        ]
    )
    (pick,), complete = arr_picks(arr, "tv", SINCE)
    assert pick.episodes == {(1, 1)}
    assert complete == SINCE


def test_a_radarr_grab_is_read_by_its_tmdb_id():
    row = {
        "eventType": "grabbed",
        "date": "2026-03-02T12:00:00Z",
        "downloadId": "x",
        "sourceTitle": "Film.2020.1080p.BluRay-GRP",
        "quality": {"quality": {"name": "Bluray-1080p"}},
        "data": {"releaseGroup": "GRP"},
        "movie": {"title": "Film", "year": 2020, "tmdbId": 500},
    }
    (pick,), _ = arr_picks(_Arr([row]), "movie", SINCE)
    assert compare([_movie("Film.2020.1080p.BluRay-GRP")], [pick])[0].verdict == "agree"


def test_a_window_with_more_grabs_than_are_read_says_from_when_it_is_whole(monkeypatch):
    monkeypatch.setattr(shadow, "MAX_PAGES", 1)
    late, early = "2026-03-05T12:00:00+00:00", "2026-03-03T12:00:00+00:00"
    arr = _Arr(
        [_sonarr_row(1, download="a", date=late), _sonarr_row(2, download="b", date=early)],
        total=500,
    )
    _, complete = arr_picks(arr, "tv", SINCE)
    assert complete == datetime.fromisoformat(early)


def test_a_sonarr_remux_is_named_as_the_engine_names_it():
    row = _sonarr_row(1, title="Show.S01E01.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-GRP")
    row["quality"] = {"quality": {"name": "Bluray-1080p Remux"}}
    (pick,), _ = arr_picks(_Arr([row]), "tv", SINCE)
    assert pick.quality == "Remux-1080p"


def test_a_show_the_engine_knows_no_tvdb_id_for_is_matched_by_name():
    rows = compare([_pick("S01E01-GRP", outside_id=None)], [_pick("Other.S01E01-GRP")])
    assert [r.verdict for r in rows] == ["agree"]
