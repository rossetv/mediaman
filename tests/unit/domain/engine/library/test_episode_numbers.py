"""Which episode a file or a download belongs to when the episode guide moves the numbers."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.importing.run import Result
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.live import reads
from tests.unit.domain.engine.importing.test_run import (
    NOW,
    _grab,
    _importer,
    _job,
    _old_file,
    _video,
    lib,
)

__all__ = ["lib"]

LATER = "2026-02-01T12:00:00+00:00"
TITLES = {100: "Alpha", 101: "Bravo", 102: "Cedar", 103: "Dune", 104: "Ember"}


def _guide(places):
    """The guide's list of the episodes at *places*, by id."""
    return [
        {
            "tmdb_episode_id": i, "season_number": season, "episode_number": number,
            "title": TITLES[i], "air_date_utc": f"2020-01-{i - 90:02d}",
        }
        for i, (season, number) in places.items()
    ]  # fmt: skip


def _by_number(conn, series):
    return {(r["season_number"], r["episode_number"]): r for r in store.list_episodes(conn, series)}


def _files(conn, series):
    """The path of the file at each number that has one."""
    return {
        place: store.get_episode_file(conn, row["file_id"])["relative_path"]
        for place, row in _by_number(conn, series).items()
        if row["file_id"] is not None
    }


def _wanted(conn):
    return {
        (r["season_number"], r["episode_number"])
        for r in wanted.wanted_episodes(conn, lambda f, p: False)
    }


def _stored(conn, places, **fields):
    """A series of the episodes at *places*, each with a file named by its number."""
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW, **fields)
    for season in {season for season, _ in places.values()}:
        store.add_season(conn, series, season)
    store.refresh_episodes(conn, series, _guide(places), NOW)
    for (season, number), row in _by_number(conn, series).items():
        store.add_episode_file(conn, row["id"], f"S{season:02d}E{number:02d}.mkv", NOW)
    return series


@pytest.fixture
def show(conn, lib, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    root_id = store.add_root_folder(conn, "tv", str(lib[0]), NOW)
    return store.add_series(
        conn, tmdb_id=1, title="Example Show", now=NOW, root_folder_id=root_id, path="Example Show"
    )


def test_a_download_is_for_the_number_it_was_asked_for_after_the_guide_swaps_two(conn, lib, show):
    _, job = lib
    store.refresh_episodes(conn, show, _guide({100: (1, 1), 101: (1, 2)}), NOW)
    _grab(conn, [_by_number(conn, show)[1, 1]["id"]])
    _video(job / "Example.Show.S01E01.1080p.WEB-DL.x264-GRP.mkv")

    store.refresh_episodes(conn, show, _guide({101: (1, 1), 100: (1, 2)}), LATER)
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    store.refresh_episodes(conn, show, _guide({101: (1, 1), 100: (1, 2)}), LATER)

    [(place, path)] = _files(conn, show).items()
    assert place == (1, 1) and "S01E01" in path
    assert _wanted(conn) == {(1, 2)}
    assert [r["title"] for r in _by_number(conn, show).values()] == ["Bravo", "Alpha"]


def test_a_better_copy_after_the_guide_swaps_two_replaces_only_its_own_numbers_file(
    conn, lib, show
):
    root, job = lib
    folder = root / "Example Show"
    before = {100: (1, 1), 101: (1, 2), 102: (1, 3), 103: (1, 4)}
    after = {**before, 102: (1, 4), 103: (1, 3)}
    store.refresh_episodes(conn, show, _guide(before), NOW)
    for (season, number), row in _by_number(conn, show).items():
        name = f"Season 1/Example Show - S{season:02d}E{number:02d}.mkv"
        _old_file(conn, root, [row["id"]], name, f"video {number}".encode())
    store.refresh_episodes(conn, show, _guide(after), LATER)

    def told():
        """What the show's list calls the episode of each file, and what Plex does, which goes by
        the number in the file's name."""
        key, now = TitleKey("tv", 1), datetime(2026, 2, 1, tzinfo=UTC)
        ours = {e.episode: e.title for e in reads.episodes(conn, key, now) if e.has_file}
        guide = {EpisodeRef(*after[i]): TITLES[i] for i in after}
        pairs = []
        for file in reads.files_by_id(conn, key).values():
            [numbers] = re.findall(r"S(\d+)E(\d+)", file.path)
            pairs.append((ours[file.episodes[0]], guide[EpisodeRef(*map(int, numbers))]))
        return sorted(pairs)

    names = told()

    _video(job / "Example.Show.S01E03.1080p.WEB-DL.x264-GRP.mkv", b"better")
    _grab(
        conn, [_by_number(conn, show)[1, 3]["id"]],
        release="Example.Show.S01E03.1080p.WEB-DL.x264-GRP",
    )  # fmt: skip
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED

    on_disk = sorted(p.read_bytes() for p in Path(folder).rglob("*.mkv"))
    assert on_disk == [b"better", b"video 1", b"video 2", b"video 4"]
    held = {place: (folder / path).read_bytes() for place, path in _files(conn, show).items()}
    assert held == {
        (1, 1): b"video 1", (1, 2): b"video 2", (1, 3): b"better", (1, 4): b"video 4",
    }  # fmt: skip
    assert names == told() == [(t, t) for t in ("Alpha", "Bravo", "Cedar", "Dune")]
    assert _wanted(conn) == set()


@pytest.mark.parametrize("policy", ["all", "future", "none"])
def test_a_season_that_shifts_by_one_keeps_its_files_and_looks_for_the_last(conn, policy):
    series = _stored(conn, {100: (1, 1), 101: (1, 2), 102: (1, 3)}, monitor_new="all")
    conn.execute("UPDATE engine_series SET monitor_new = ?", (policy,))
    conn.commit()
    files = _files(conn, series)
    after = _guide({104: (1, 1), 100: (1, 2), 101: (1, 3), 102: (1, 4)})
    for _ in range(2):
        store.refresh_episodes(conn, series, after, LATER)
        assert _files(conn, series) == files
        assert _wanted(conn) == {(1, 4)}
    titles = [r["title"] for r in _by_number(conn, series).values()]
    assert titles == ["Ember", "Alpha", "Bravo", "Cedar"]


def test_a_number_that_moves_to_and_fro_fetches_nothing_again(conn):
    one, other = {100: (1, 1), 101: (1, 2)}, {101: (1, 1), 100: (1, 2)}
    series = _stored(conn, one)
    files = _files(conn, series)
    for listed in (other, one, other, one):
        store.refresh_episodes(conn, series, _guide(listed), LATER)
        assert (_files(conn, series), _wanted(conn)) == (files, set())
        rows = _by_number(conn, series)
        assert {r["tmdb_episode_id"]: place for place, r in rows.items()} == listed


@pytest.mark.parametrize(
    ("before", "after", "files", "missing"),
    [
        pytest.param(
            {100: (1, 1), 101: (1, 2), 102: (1, 3)}, {101: (1, 1), 102: (1, 2)},
            {(1, 1): "S01E01", (1, 2): "S01E02", (1, 3): "S01E03"}, set(), id="one is dropped",
        ),
        pytest.param(
            {100: (1, 1)}, {104: (1, 1)}, {(1, 1): "S01E01"}, set(), id="given to another",
        ),
        pytest.param(
            {100: (1, 1), 101: (1, 2)}, {100: (1, 1), 101: (2, 1)},
            {(1, 1): "S01E01", (2, 1): "S01E02"}, set(), id="to another season, its number free",
        ),
        pytest.param(
            {100: (1, 1), 101: (1, 2)}, {100: (1, 1), 104: (1, 2), 101: (2, 1)},
            {(1, 1): "S01E01", (1, 2): "S01E02"}, {(2, 1)}, id="to another season, its number taken",
        ),
        pytest.param(
            {100: (1, 1), 102: (2, 1), 103: (2, 2)}, {100: (2, 1), 102: (2, 2), 103: (2, 3)},
            {(1, 1): "S01E01", (2, 1): "S02E01", (2, 2): "S02E02"}, {(2, 3)},
            id="into the front of another season",
        ),
    ],
)  # fmt: skip
def test_a_file_moves_only_where_no_episode_has_its_number(conn, before, after, files, missing):
    series = _stored(conn, before)
    for _ in range(2):
        store.refresh_episodes(conn, series, _guide(after), LATER)
        assert _files(conn, series) == {place: f"{name}.mkv" for place, name in files.items()}
        assert _wanted(conn) == missing


def test_an_episode_not_here_yet_changes_places_with_one_that_is(conn):
    series = _stored(conn, {100: (1, 1)})
    store.refresh_episodes(conn, series, _guide({100: (1, 1), 101: (1, 2)}), NOW)
    ids = {place: r["id"] for place, r in _by_number(conn, series).items()}
    store.refresh_episodes(conn, series, _guide({101: (1, 1), 100: (1, 2)}), LATER)
    rows = _by_number(conn, series)
    assert {place: r["id"] for place, r in rows.items()} == ids
    assert [r["title"] for r in rows.values()] == ["Bravo", "Alpha"]
    assert _files(conn, series) == {(1, 1): "S01E01.mkv"} and _wanted(conn) == {(1, 2)}


def test_a_file_of_two_episodes_stays_whole_when_the_guide_swaps_one_of_them(conn):
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    store.refresh_episodes(conn, series, _guide({100: (1, 1), 101: (1, 2), 102: (1, 3)}), NOW)
    rows = _by_number(conn, series)
    file = store.add_episode_file(conn, [rows[1, 1]["id"], rows[1, 2]["id"]], "S01E01-E02.mkv", NOW)
    store.refresh_episodes(conn, series, _guide({100: (1, 1), 102: (1, 2), 101: (1, 3)}), LATER)
    held = {place: r["file_id"] for place, r in _by_number(conn, series).items()}
    assert held == {(1, 1): file, (1, 2): file, (1, 3): None}


def test_the_absolute_number_of_an_anime_is_the_one_of_the_episode_now_at_the_files_number(conn):
    series = _stored(conn, {100: (1, 1), 101: (1, 2)}, series_type="anime")

    def listed(places):
        return [{**e, "absolute_number": e["tmdb_episode_id"] - 90} for e in _guide(places)]

    store.refresh_episodes(conn, series, listed({100: (1, 1), 101: (1, 2)}), NOW)
    files = _files(conn, series)
    # The source has no count for one of them this time: what it was given before stands.
    swapped = listed({101: (1, 1), 100: (1, 2)})
    swapped[0]["absolute_number"] = None
    store.refresh_episodes(conn, series, swapped, LATER)
    assert _files(conn, series) == files
    assert [r["absolute_number"] for r in _by_number(conn, series).values()] == [11, 10]
