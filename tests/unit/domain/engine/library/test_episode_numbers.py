"""Which episode a file or a download belongs to when the episode guide moves the numbers."""

from __future__ import annotations

import logging
import random
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from mediaman.domain.engine import restart, state
from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.decide import planner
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
            "title": TITLES.get(i, f"Part {i}"),
            "air_date_utc": str(date(2020, 1, 1) + timedelta(days=i)),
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
            {(1, 1): "S01E01", (1, 2): "S01E02"}, {(2, 1)}, id="to another season, its number free",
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
def test_a_file_never_leaves_its_number(conn, before, after, files, missing):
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


def _on_disk(conn, root, show):
    """Give each episode without one a real file, named as an import names it and fetched by a
    download of its own."""
    for (season, number), row in _by_number(conn, show).items():
        if row["file_id"] is None and row["gone_from_source_at"] is None:
            code = f"S{season:02d}E{number:02d}"
            grab = _grab(conn, [row["id"]], release=f"Example.Show.{code}", tracking=code)
            for reached in ("importing", "imported"):
                state.set_grab_state(conn, grab, reached, NOW)
            path = f"Season {season}/Example Show - {code} - {row['title']}.mkv"
            _video(root / "Example Show" / path, code.encode())
            store.add_episode_file(conn, row["id"], path, NOW, imported_from_grab_id=grab)


def _better(conn, job, show, season, number):
    """Import a better copy of that number; what is on the disk then, by the start of each file."""
    code = f"S{season:02d}E{number:02d}"
    release = f"Example.Show.{code}.1080p.WEB-DL.x264-GRP"
    _video(job / f"{release}.mkv", f"better {code}".encode())
    row = _by_number(conn, show)[season, number]
    _grab(conn, [row["id"]], release=release, tracking="better")
    assert _importer(conn).import_job(_job("better"), str(job)).result is Result.IMPORTED
    folder = Path(store.get_title_path(conn, "series", show))
    return {p.read_bytes().decode() for p in folder.rglob("*.mkv")}


MOVES = {
    "two moves": [
        {100: (1, 1), 102: (1, 3), 101: (2, 1)},
        {100: (1, 1), 104: (1, 2), 102: (1, 3), 101: (2, 1)},
    ],
    "a shift read half way": [
        {100: (1, 1), 101: (1, 2), 102: (1, 4)},
        {100: (1, 1), 101: (1, 2), 104: (1, 3), 102: (1, 4)},
    ],
}


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("moves", MOVES.values(), ids=MOVES)
def test_no_better_copy_deletes_another_numbers_file_after_moves_in_a_row(
    conn, lib, show, moves, restarted
):
    root, job = lib
    store.refresh_episodes(conn, show, _guide({100: (1, 1), 101: (1, 2), 102: (1, 3)}), NOW)
    _on_disk(conn, root, show)
    for places in moves:
        store.refresh_episodes(conn, show, _guide(places), LATER)
        if restarted:
            restart.reconcile(conn, now=LATER)
    last, missing = max(moves[-1].values()), _wanted(conn)
    assert _better(conn, job, show, *last) == {
        "S01E01", "S01E02", "S01E03", f"better S{last[0]:02d}E{last[1]:02d}",
    }  # fmt: skip
    assert missing == {last} and _wanted(conn) == set()


def test_a_number_the_guide_drops_keeps_its_file_and_is_not_looked_for(conn):
    series = _stored(conn, {100: (1, 1), 101: (1, 2)})
    store.refresh_episodes(conn, series, _guide({100: (1, 1), 101: (1, 2), 102: (1, 3)}), NOW)
    store.refresh_episodes(conn, series, _guide({100: (1, 1)}), LATER)
    assert _files(conn, series) == {(1, 1): "S01E01.mkv", (1, 2): "S01E02.mkv"}
    # Not for a better copy of the one that is here either.
    conn.execute("UPDATE engine_episode_files SET quality_known = 1")
    conn.commit()
    better = wanted.wanted_episodes(conn, lambda f, p: True)
    assert [r["episode_number"] for r in better] == [1]
    store.refresh_episodes(conn, series, _guide({100: (1, 1), 101: (1, 2), 102: (1, 3)}), LATER)
    assert _wanted(conn) == {(1, 3)}


def test_a_series_with_its_own_numbers_is_looked_for_where_the_guide_lacks_them(conn):
    series = store.add_series(
        conn, tmdb_id=1, title="Example Show", now=NOW, numbering_source="frozen"
    )
    for i, place in {100: (2026, 1), 101: (2026, 2)}.items():
        store.add_episode(conn, series, *place, tmdb_episode_id=i)
    for _ in range(2):
        store.refresh_episodes(conn, series, _guide({100: (2026, 1)}), LATER)
        assert _wanted(conn) == {(2026, 1), (2026, 2)}


def test_an_episode_moved_to_where_nobody_wants_any_is_not_looked_for(conn):
    series = _stored(conn, {100: (1, 1), 101: (1, 2)}, monitor_new="all")
    conn.execute("UPDATE engine_series SET monitor_new = 'none'")
    conn.commit()
    store.refresh_episodes(conn, series, _guide({100: (0, 1), 101: (2, 1)}), LATER)
    assert _wanted(conn) == set()


def test_of_two_files_for_one_number_the_better_one_stays(conn):
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    for i, height in {100: 1080, 101: 720}.items():
        row = store.add_episode(conn, series, 1, 1, tmdb_episode_id=i)
        store.add_episode_file(conn, row, f"S01E01 {height}.mkv", NOW, quality_resolution=height)
    store.refresh_episodes(conn, series, _guide({101: (1, 1)}), LATER)
    [row] = store.list_episodes(conn, series)
    assert row["tmdb_episode_id"] == 101 and _wanted(conn) == set()
    assert _files(conn, series) == {(1, 1): "S01E01 1080.mkv"}


def test_what_an_earlier_version_left_at_other_numbers_is_put_right_by_one_refresh(conn, lib, show):
    """The files of E2 and E3 went along to S2E1 and E4, and an episode has no row."""
    root, job = lib
    store.refresh_episodes(conn, show, _guide({100: (1, 1), 101: (1, 2), 102: (1, 3)}), NOW)
    _on_disk(conn, root, show)
    ids = {place: r["id"] for place, r in _by_number(conn, show).items()}
    conn.execute("UPDATE engine_episodes SET season_number = 2, episode_number = 1 WHERE id = ?",
                 (ids[1, 2],))  # fmt: skip
    conn.execute("UPDATE engine_episodes SET episode_number = 4 WHERE id = ?", (ids[1, 3],))
    conn.commit()
    store.add_season(conn, show, 2)
    store.add_episode(conn, show, 1, 3, tmdb_episode_id=104)
    adopted = store.add_episode(conn, show, 3, 1, tmdb_episode_id=103)
    store.add_episode_file(conn, adopted, "Season 3/Example Show - S09E09 - Dune.mkv", NOW)

    guide = {100: (1, 1), 104: (1, 3), 102: (1, 4), 101: (2, 1), 103: (3, 1)}
    store.refresh_episodes(conn, show, _guide(guide), LATER)

    numbers = {place: re.findall(r"S\d+E\d+", path) for place, path in _files(conn, show).items()}
    assert numbers == {
        (1, 1): ["S01E01"], (1, 2): ["S01E02"], (1, 3): ["S01E03"],
        # Here before mediaman, and named by another count: nothing says it is not that episode.
        (3, 1): ["S09E09"],
    }  # fmt: skip
    assert _wanted(conn) == {(1, 4), (2, 1)}
    rows = store.list_episodes(conn, show)
    assert len(rows) == len(guide) + 1
    assert {"S01E02", "S01E03"} < _better(conn, job, show, 1, 4)


def test_a_change_of_the_guide_is_told_in_one_line(conn, caplog):
    series = _stored(conn, {100: (1, 1), 101: (1, 2), 102: (1, 3)})
    caplog.set_level(logging.INFO, "mediaman.domain.engine.library.store")
    for _ in range(3):
        store.refresh_episodes(
            conn, series, _guide({104: (1, 1), 100: (1, 2), 101: (1, 3), 102: (1, 4)}), LATER
        )
    assert len(caplog.records) == 1


def _changed(rng, places):
    """*places* after one change a guide may make."""
    places = dict(places)
    what = rng.choice(["swap", "insert", "drop", "season", "new"])
    here = rng.choice(list(places))
    season, number = places[here]
    if what == "swap":
        other = rng.choice(list(places))
        places[here], places[other] = places[other], places[here]
    elif what == "drop":
        del places[here]
    elif what == "season":
        taken = {n for s, n in places.values() if s == 3 - season}
        places[here] = (3 - season, next(n for n in range(1, 60) if n not in taken))
    else:
        if what == "insert":
            places = {i: (s, n + (s == season and n >= number)) for i, (s, n) in places.items()}
        taken = set(places.values())
        free = next(n for n in range(1, 60) if (season, n) not in taken)
        places[rng.choice([i for i in range(100, 160) if i not in places])] = (season, free)
    return places


def test_whatever_the_guide_does_files_keep_their_numbers_and_wishes_their_episodes(conn):
    rng = random.Random(7)
    first = {100 + n: (1 + n // 13, 1 + n % 13) for n in range(26)}
    for show in range(25):
        series = store.add_series(conn, tmdb_id=show + 1, title=f"Example {show}", now=NOW)
        places, fetched = first, set()
        for _ in range(8):
            stored = store.list_episodes(conn, series)
            numbers = {(r["season_number"], r["episode_number"]): r for r in stored}
            # The row of a number the guide has comes last, and so counts.
            told = sorted(stored, key=lambda r: r["gone_from_source_at"] is None)
            wishes = {r["tmdb_episode_id"]: bool(r["monitored"]) for r in told}
            store.refresh_episodes(conn, series, _guide(places), LATER)

            rows, at = store.list_episodes(conn, series), _by_number(conn, series)
            assert len(at) == len(rows)
            assert {at[p]["tmdb_episode_id"]: p for p in places.values()} == places
            assert _files(conn, series) == {(s, n): f"S{s}E{n}.mkv" for s, n in fetched}
            missing = set()
            for episode, place in places.items():
                there = numbers.get(place)
                if episode in wishes:
                    wish = wishes[episode]
                elif there is not None and there["tmdb_episode_id"] not in places:
                    wish = bool(there["monitored"])  # its number's episode, listed anew
                else:
                    wish = True
                if wish and place not in fetched:
                    missing.add(place)
            looked_for = {
                (r["season_number"], r["episode_number"])
                for r in wanted.wanted_episodes(conn, lambda f, p: False)
                if r["series_id"] == series
            }
            assert looked_for == missing

            for season, number in sorted(looked_for):
                if rng.random() < 0.4:
                    path = f"S{season}E{number}.mkv"
                    store.add_episode_file(conn, at[season, number]["id"], path, NOW)
                    fetched.add((season, number))
            off = [p for p in sorted(places.values()) if rng.random() < 0.05]
            store.set_episodes_monitored(conn, [at[p]["id"] for p in off], False)
            places = _changed(rng, places)


def _long_guide(count, season=1):
    return _guide({100 + n: (season, n) for n in range(1, count + 1)})


def test_a_show_renumbered_at_once_is_wanted_whole_at_its_new_numbers(conn):
    series = _stored(conn, {100 + n: (1, n) for n in range(1, 13)})
    for _ in range(2):
        store.refresh_episodes(conn, series, _long_guide(12, season=2), LATER)
        assert _wanted(conn) == {(2, n) for n in range(1, 13)}
    assert len(_files(conn, series)) == 12


@pytest.mark.parametrize("policy", ["future", "none"])
@pytest.mark.parametrize("asked", [(4, 5, 6), (4,)])
def test_what_is_still_to_be_fetched_stays_wanted_when_the_season_shifts(conn, policy, asked):
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    store.refresh_episodes(conn, series, _long_guide(6), NOW)
    ids = [r["id"] for (_, n), r in _by_number(conn, series).items() if n not in asked]
    store.set_episodes_monitored(conn, ids, False)
    conn.execute("UPDATE engine_series SET monitor_new = ?", (policy,))
    conn.commit()
    shifted = {100 + n: (1, n + (n >= 4)) for n in range(1, 7)}
    for _ in range(2):
        store.refresh_episodes(conn, series, _guide({**shifted, 150: (1, 4)}), LATER)
        assert _wanted(conn) == {(1, n + 1) for n in asked}


@pytest.mark.parametrize("off", ["the show", "its season", "its season, evicted", "the episodes"])
def test_a_move_turns_nothing_on_that_was_off(conn, off):
    series = _stored(conn, {**{100 + n: (1, n) for n in range(1, 7)}, 107: (2, 7)})
    if off == "the show":
        wanted.unmonitor(conn, "series", series, None, NOW)
    elif off == "its season":
        wanted.unmonitor(conn, "series", series, [1], NOW)
    elif off == "the episodes":
        wanted.set_episodes_wanted(conn, series, [(1, n) for n in range(1, 7)], False)
    else:
        wanted.mark_evicted(conn, "series", series, 1, NOW)
    for _ in range(3):
        store.refresh_episodes(conn, series, _long_guide(7, season=2), LATER)
        assert _wanted(conn) == set()


def test_a_file_put_back_at_its_number_is_turned_on_only_where_it_was(conn, lib, show):
    store.refresh_episodes(conn, show, _guide({100: (1, 1), 101: (1, 2)}), NOW)
    _on_disk(conn, lib[0], show)
    travelled = _by_number(conn, show)[1, 2]["id"]
    conn.execute(
        "UPDATE engine_episodes SET episode_number = 3, monitored = 0 WHERE id = ?", (travelled,)
    )
    conn.commit()
    store.refresh_episodes(conn, show, _guide({100: (1, 1), 104: (1, 2), 101: (1, 3)}), LATER)
    on = {n: r["monitored"] for (_, n), r in _by_number(conn, show).items()}
    assert on == {1: 1, 2: 0, 3: 0} and (1, 2) in _files(conn, show)


@pytest.mark.parametrize("policy", ["all", "future", "none"])
@pytest.mark.parametrize("off", ["the specials", "a season that is off"])
def test_a_wanted_episode_put_back_from_a_season_that_is_off_is_wanted_again(conn, off, policy):
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    here = {100 + n: (1, n) for n in range(1, 7)}
    store.refresh_episodes(conn, series, _guide({**here, 120: (2, 1)}), NOW)
    rows = _by_number(conn, series)
    store.set_episodes_monitored(conn, [rows[1, 5]["id"]], False)
    wanted.unmonitor(conn, "series", series, [2], NOW)
    conn.execute("UPDATE engine_series SET monitor_new = ?", (policy,))
    conn.commit()
    before = _wanted(conn)
    assert before == {(1, 1), (1, 2), (1, 3), (1, 4), (1, 6)}

    season = 0 if off == "the specials" else 2
    away = {**here, 105: (season, 3), 106: (season, 2), 120: (2, 1)}
    for _ in range(2):
        store.refresh_episodes(conn, series, _guide(away), LATER)
        # The season holds it back: nothing says that it is missing or looked for.
        assert _wanted(conn) == before - {(1, 6)}
        now = datetime(2026, 2, 1, tzinfo=UTC)
        assert all(u.unit.season == 1 for u in planner.wanted_lists(conn, now).missing)
        key = TitleKey("tv", 1)
        [told] = [s for s in reads.states(conn, [key], now)[key].seasons if s.number == season]
        assert (told.wanted, told.missing, told.sought) == (False, 0, 0)
        assert not any(e.wanted for e in reads.episodes(conn, key, now, season))

    store.refresh_episodes(conn, series, _guide({**here, 120: (2, 1)}), LATER)
    assert _wanted(conn) == before


def test_a_new_episode_of_a_season_that_is_off_is_not_wanted_where_it_moves(conn):
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    here = {100: (1, 1), 101: (2, 1)}
    store.refresh_episodes(conn, series, _guide(here), NOW)
    wanted.unmonitor(conn, "series", series, [1], NOW)
    store.refresh_episodes(conn, series, _guide({**here, 102: (1, 2)}), LATER)
    store.refresh_episodes(conn, series, _guide({**here, 102: (2, 2)}), LATER)
    assert _wanted(conn) == {(2, 1)}
