"""When a title was last looked for, and why nothing that was seen was taken."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.search.last_look import LastLook, Seen, last_looks

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def _search(conn, seen, *, season=1, outcome="none_taken", ago=1, kind="tv"):
    """A search that finished *ago* hours before now, and what it refused each release for."""
    at = NOW - timedelta(hours=ago)
    job = search_state.enqueue(conn, Unit(kind, 5, season), "backlog", at.isoformat())
    conn.execute("UPDATE engine_search_jobs SET started_at = ? WHERE id = ?", (at.isoformat(), job))
    conn.commit()
    state.record_candidates(
        conn,
        job,
        [
            {
                "guid": str(n),
                "release_title": f"Harbour.Lights.{n}",
                "rejection": json.dumps([{"kind": "profile", "reason": r, "text": ""} for r in why])
                if why
                else None,
            }
            for n, why in enumerate(seen)
        ],
        (at + timedelta(hours=6)).isoformat(),
    )
    state.finish_search_job(conn, job, outcome, (at + timedelta(seconds=9)).isoformat())
    return at


@pytest.mark.parametrize(
    ("seen", "why"),
    [
        ([["picture"], ["picture", "no_space"], ["failed_before"]], "rules"),
        ([["failed_before"], ["failed_before"], ["picture"]], "refused"),
        ([["dead_group"], ["dead_group"], ["picture"]], "refused"),
        ([["no_space"], ["no_space", "failed_before"]], "room"),
        ([["not_aired"]], "not_aired"),
        ([["sample"], ["unfit"], ["picture"]], "other"),
        ([None], "other"),
    ],
)
def test_the_commonest_refusal_is_the_reason_told(conn, seen, why):
    at = _search(conn, seen)

    assert last_looks(conn, "tv", 5, NOW) == {1: LastLook(at, Seen(len(seen), why))}


def test_releases_of_another_title_or_season_are_not_counted(conn):
    at = _search(conn, [["wrong_title"], ["wrong_season", "picture"], ["no_episode"], ["picture"]])
    assert last_looks(conn, "tv", 5, NOW)[1] == LastLook(at, Seen(1, "rules"))

    at = _search(conn, [["wrong_title"], ["unparsed"]], ago=0)
    assert last_looks(conn, "tv", 5, NOW)[1] == LastLook(at)


def test_after_six_hours_only_the_time_is_left(conn):
    at = _search(conn, [["picture"]], ago=6)

    assert last_looks(conn, "tv", 5, NOW) == {1: LastLook(at)}


@pytest.mark.parametrize("outcome", ["unavailable", "daily_limit", "interrupted", "error"])
def test_a_search_that_heard_from_no_indexer_is_no_look(conn, outcome):
    at = _search(conn, [["picture"]], ago=3)
    _search(conn, [], ago=1, outcome=outcome)

    assert last_looks(conn, "tv", 5, NOW) == {1: LastLook(at, Seen(1, "rules"))}


def test_each_season_has_its_own_and_one_still_running_has_none(conn):
    first = _search(conn, [["picture"]], season=1, ago=2)
    third = _search(conn, [["failed_before"], ["failed_before"]], season=3)
    search_state.enqueue(conn, Unit("tv", 5, 2), "backlog", NOW.isoformat())
    film = _search(conn, [["no_space"]], season=None, kind="movie")

    assert last_looks(conn, "tv", 5, NOW) == {
        1: LastLook(first, Seen(1, "rules")),
        3: LastLook(third, Seen(2, "refused")),
    }
    assert last_looks(conn, "movie", 5, NOW) == {None: LastLook(film, Seen(1, "room"))}
