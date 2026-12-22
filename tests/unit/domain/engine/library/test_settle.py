"""Many answers to a show's numbers in doubt, judged by where every episode ends up."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.library import settle, store

NOW = "2026-01-01T12:00:00+00:00"


@pytest.fixture
def series(conn):
    return store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)


def _episode(conn, series, season, number, *, flagged=True, file=True, **columns):
    ep = store.add_episode(conn, series, season, number)
    if file:
        store.add_episode_file(conn, ep, f"S{season:02d}E{number:02d}.{ep}.mkv", NOW)
    columns["numbering_review"] = int(flagged)
    sets = ", ".join(f"{c} = ?" for c in columns)
    conn.execute(f"UPDATE engine_episodes SET {sets} WHERE id = ?", (*columns.values(), ep))
    conn.commit()
    return ep


def _numbers(conn, *ids):
    """Each episode's season, number and whether it still waits for an answer."""
    out = []
    for ep in ids:
        row = store.get_episode(conn, ep)
        out.append((row["season_number"], row["episode_number"], row["numbering_review"]))
    return out


@pytest.mark.parametrize("step", [1, -1])
def test_episodes_that_each_move_along_by_one_move_together(conn, series, step):
    chain = [_episode(conn, series, 1, n) for n in (5, 6, 7)]
    files = [store.get_episode(conn, ep)["file_id"] for ep in chain]
    answers = {ep: (1, n + step) for ep, n in zip(chain, (5, 6, 7), strict=True)}

    assert settle.settle(conn, series, answers) == (3, [])

    assert _numbers(conn, *chain) == [(1, 5 + step, 0), (1, 6 + step, 0), (1, 7 + step, 0)]
    assert [store.get_episode(conn, ep)["file_id"] for ep in chain] == files


def test_a_move_onto_a_number_that_stays_taken_leaves_the_whole_show_as_it_was(conn, series):
    moved = _episode(conn, series, 1, 1)
    kept = _episode(conn, series, 1, 2)
    clashing = _episode(conn, series, 1, 3)
    _episode(conn, series, 2, 7, flagged=False, file=False, title="Slack Tide")

    got = settle.settle(conn, series, {moved: (3, 1), kept: None, clashing: (2, 7)})

    assert got == (
        0,
        [{"series_id": series, "episode_id": clashing, "error": "taken",
          "number": [2, 7], "by": "Slack Tide"}],
    )  # fmt: skip
    assert _numbers(conn, moved, kept, clashing) == [(1, 1, 1), (1, 2, 1), (1, 3, 1)]
    assert [s["season_number"] for s in store.get_seasons(conn, series)] == [1, 2]


def test_two_answers_for_one_number_are_both_refused(conn, series):
    first = _episode(conn, series, 1, 1)
    second = _episode(conn, series, 1, 2)

    settled, left = settle.settle(conn, series, {first: (1, 9), second: (1, 9)})

    assert settled == 0
    assert [entry["episode_id"] for entry in left] == [first, second]
    assert _numbers(conn, first, second) == [(1, 1, 1), (1, 2, 1)]


def test_a_move_beside_an_episode_kept_on_that_number_is_refused(conn, series):
    mover = _episode(conn, series, 1, 1)
    keeper = _episode(conn, series, 1, 2)

    settled, left = settle.settle(conn, series, {mover: (1, 2), keeper: None})

    assert (settled, [e["episode_id"] for e in left]) == (0, [mover])
    assert _numbers(conn, mover, keeper) == [(1, 1, 1), (1, 2, 1)]


def test_an_unlisted_episode_whose_number_is_anothers_is_left_and_the_rest_settled(conn, series):
    gone = _episode(conn, series, 1, 4, gone_from_source_at=NOW)
    _episode(conn, series, 1, 8, flagged=False, source_season=1, source_episode=4)
    other = _episode(conn, series, 1, 5)

    settled, left = settle.settle(conn, series, {gone: None, other: None})

    assert settled == 1
    assert left == [
        {"series_id": series, "episode_id": gone, "error": "taken",
         "number": [1, 4], "by": "another episode"}
    ]  # fmt: skip
    assert _numbers(conn, gone, other) == [(1, 4, 1), (1, 5, 0)]


def test_an_unlisted_episode_can_be_kept_once_the_one_on_its_number_moves(conn, series):
    gone = _episode(conn, series, 1, 4, gone_from_source_at=NOW)
    holder = _episode(conn, series, 1, 4)

    assert settle.settle(conn, series, {gone: None, holder: (1, 5)}) == (2, [])
    assert _numbers(conn, gone, holder) == [(1, 4, 0), (1, 5, 0)]


def test_an_answer_to_an_episode_no_longer_asked_about_changes_nothing(conn, series):
    settled_meanwhile = _episode(conn, series, 1, 1, flagged=False)
    elsewhere = store.add_series(conn, tmdb_id=2, title="Other Show", now=NOW)
    foreign = _episode(conn, elsewhere, 1, 1)

    got = settle.settle(conn, series, {settled_meanwhile: (1, 9), foreign: (1, 3), 999: None})

    assert got == (0, [])
    assert _numbers(conn, settled_meanwhile, foreign) == [(1, 1, 0), (1, 1, 1)]


@pytest.mark.parametrize("number", [(2, 1), (1, 2)], ids=["free", "taken"])
def test_a_check_says_what_would_happen_and_writes_nothing(conn, series, number):
    ep = _episode(conn, series, 1, 1)
    _episode(conn, series, 1, 2, flagged=False)

    settled, left = settle.settle(conn, series, {ep: number}, check=True)

    assert (settled, len(left)) == ((1, 0) if number == (2, 1) else (0, 1))
    assert _numbers(conn, ep) == [(1, 1, 1)]
    assert [s["season_number"] for s in store.get_seasons(conn, series)] == [1]
    assert not conn.in_transaction
