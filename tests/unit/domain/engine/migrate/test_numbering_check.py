"""Comparing Sonarr's numbering of adopted series with the engine's own, from invented data."""

from __future__ import annotations

from mediaman.domain.engine.library import store
from mediaman.domain.engine.metadata.tmdb import TmdbError, TmdbRateLimitedError
from mediaman.domain.engine.metadata.types import EpisodeInfo, SeasonInfo, SeriesInfo
from mediaman.domain.engine.migrate import id_map, numbering_check
from mediaman.domain.engine.migrate.numbering_check import compare_numbering

NOW = "2026-03-01T12:00:00+00:00"


class FakeReport:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.notes: list[str] = []

    def numbering_difference(self, line: str) -> None:
        self.lines.append(line)

    def note(self, line: str) -> None:
        self.notes.append(line)


def _ep(season, number, day, title=None, tmdb_id=None):
    return EpisodeInfo(
        season_number=season,
        episode_number=number,
        title=title,
        air_date_utc=f"2020-01-{day:02d}",
        tmdb_episode_id=tmdb_id or season * 100 + number,
    )


def _seasons(*episodes):
    return tuple(
        SeasonInfo(n, tuple(e for e in episodes if e.season_number == n))
        for n in sorted({e.season_number for e in episodes})
    )


class FakeTmdb:
    """TMDB's seasons for each series by TMDB id; an exception in place of seasons is raised."""

    def __init__(self, by_id):
        self.by_id = by_id
        self.asked: list[int] = []

    def series(self, tmdb_id):
        self.asked.append(tmdb_id)
        answer = self.by_id[tmdb_id]
        if isinstance(answer, Exception):
            raise answer
        return SeriesInfo(tmdb_id=tmdb_id, title="Example", seasons=_seasons(*answer))


class FakeTvmaze:
    def __init__(self, episodes):
        self._episodes = episodes

    def episodes(self, tvmaze_id):
        return _seasons(*self._episodes)


def _sonarr_ep(season, number, day, absolute=None, scene=None, title=None):
    ep = {
        "seasonNumber": season,
        "episodeNumber": number,
        "airDate": f"2020-01-{day:02d}",
        "absoluteEpisodeNumber": absolute,
        "title": title,
    }
    if scene is not None:
        ep["sceneSeasonNumber"], ep["sceneEpisodeNumber"] = scene
    return ep


def _adopted(conn, arr_id, title, series_type="anime", tvmaze_id=None):
    """An engine series adopted from Sonarr series *arr_id*, with TMDB id arr_id + 1000."""
    fields = {"tvmaze_id": tvmaze_id} if tvmaze_id else {}
    engine_id = store.add_series(
        conn,
        tmdb_id=arr_id + 1000,
        title=title,
        now=NOW,
        series_type=series_type,
        numbering_source="frozen",
        **fields,
    )
    id_map.record(conn, "sonarr", "series", arr_id, engine_id)
    return {"id": arr_id, "title": title, "seriesType": series_type}


def _data(*series_and_episodes):
    return {
        "sonarr_series": [s for s, _ in series_and_episodes],
        "sonarr_episodes": {s["id"]: eps for s, eps in series_and_episodes},
    }


def test_episodes_placed_apart_are_listed_under_their_series(conn):
    series = _adopted(conn, 1, "Example Anime")
    sonarr = [_sonarr_ep(1, 1, 1), _sonarr_ep(1, 2, 8), _sonarr_ep(1, 3, 15)]
    tmdb = FakeTmdb({1001: [_ep(1, 1, 1), _ep(1, 2, 8), _ep(2, 1, 15)]})
    report = FakeReport()

    compare_numbering(conn, _data((series, sonarr)), report, tmdb, None)

    assert report.lines == [
        "Example Anime: S01E03 2020-01-15: only the series app has it",
        "Example Anime: S02E01 2020-01-15: only the engine's numbering has it",
    ]


def test_an_absolute_number_the_engine_gives_otherwise_is_listed(conn):
    series = _adopted(conn, 1, "Example Anime", tvmaze_id=501)
    sonarr = [_sonarr_ep(1, 1, 1, absolute=1), _sonarr_ep(1, 2, 8, absolute=5)]
    episodes = [_ep(1, 1, 1), _ep(1, 2, 8)]
    report = FakeReport()

    compare_numbering(
        conn, _data((series, sonarr)), report, FakeTmdb({1001: episodes}), FakeTvmaze(episodes)
    )

    assert report.lines == [
        "Example Anime: S01E02 is absolute 5 in the series app, 2 in the engine"
    ]


def test_a_plain_series_without_scene_numbers_of_its_own_is_not_compared(conn):
    plain = _adopted(conn, 1, "Example Drama", series_type="standard")
    scened = _adopted(conn, 2, "Example Comedy", series_type="standard")
    tmdb = FakeTmdb({1001: [], 1002: [_ep(1, 1, 1)]})

    compare_numbering(
        conn,
        _data(
            (plain, [_sonarr_ep(1, 1, 1, scene=(1, 1))]),
            (scened, [_sonarr_ep(1, 1, 1, scene=(2, 1))]),
        ),
        FakeReport(),
        tmdb,
        None,
    )

    assert tmdb.asked == [1002]


def test_without_a_tmdb_key_nothing_is_compared_and_one_note_says_why(conn):
    series = _adopted(conn, 1, "Example Anime")
    report = FakeReport()

    compare_numbering(conn, _data((series, [_sonarr_ep(1, 1, 1)])), report, None, None)

    assert report.lines == []
    assert len(report.notes) == 1 and "no TMDB key" in report.notes[0]


def test_a_series_that_cannot_be_read_is_one_line_and_the_next_is_still_compared(conn):
    broken = _adopted(conn, 1, "Example Broken")
    fine = _adopted(conn, 2, "Example Fine")
    tmdb = FakeTmdb({1001: TmdbError("TMDB could not be reached"), 1002: [_ep(1, 1, 1)]})
    report = FakeReport()

    compare_numbering(
        conn,
        _data((broken, [_sonarr_ep(1, 1, 1)]), (fine, [_sonarr_ep(1, 2, 1)])),
        report,
        tmdb,
        None,
    )

    assert report.lines[0] == "Example Broken: could not be compared (TMDB could not be reached)"
    assert [line for line in report.lines if line.startswith("Example Fine")]


def test_a_rate_limit_stops_the_comparison_and_counts_the_series_left(conn):
    first = _adopted(conn, 1, "Example One")
    second = _adopted(conn, 2, "Example Two")
    tmdb = FakeTmdb({1001: TmdbRateLimitedError("TMDB's request limit is reached"), 1002: []})
    report = FakeReport()

    compare_numbering(
        conn,
        _data((first, [_sonarr_ep(1, 1, 1)]), (second, [_sonarr_ep(1, 1, 1)])),
        report,
        tmdb,
        None,
    )

    assert tmdb.asked == [1001]
    assert report.lines == []
    assert "2 series was not compared" in report.notes[0]


def test_the_work_is_bounded_in_time_and_in_lines_per_series(conn, monkeypatch):
    monkeypatch.setattr(numbering_check, "MAX_LINES_PER_SERIES", 1)
    series = [_adopted(conn, n, f"Example {n}") for n in range(1, 41)]
    sonarr = [_sonarr_ep(1, 1, 1), _sonarr_ep(1, 2, 8), _sonarr_ep(1, 3, 15)]
    tmdb = FakeTmdb({1000 + n: [] for n in range(1, 41)})
    report = FakeReport()
    # Each series compared takes 20 s of the 600 s budget.
    ticks = iter(range(0, 10_000, 20))

    compare_numbering(
        conn,
        _data(*((s, sonarr) for s in series)),
        report,
        tmdb,
        None,
        clock=lambda: next(ticks),
    )

    assert len(tmdb.asked) == 29
    assert report.lines[:2] == [
        "Example 1: S01E01 2020-01-01: only the series app has it",
        "Example 1: ... and 2 more",
    ]
    assert len(report.notes) == 1 and "11 more series was not compared" in report.notes[0]


def test_a_series_not_adopted_is_not_compared(conn):
    tmdb = FakeTmdb({})

    compare_numbering(
        conn,
        _data(({"id": 9, "title": "Example Left Out", "seriesType": "anime"}, [])),
        FakeReport(),
        tmdb,
        None,
    )

    assert tmdb.asked == []
