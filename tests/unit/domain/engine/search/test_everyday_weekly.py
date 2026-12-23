"""What is missing is searched for daily for a week, then weekly, run over a whole home."""

from __future__ import annotations

from datetime import timedelta
from itertools import pairwise

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import planner
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts

from .everyday_home import NOW, Home, Indexer

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _searched(home, days: int) -> list[timedelta]:
    """Let *days* go by and say how long after the start each search was made."""
    made = []
    for _ in range(days * 24):
        if home.search_due():
            made.append(home.now - NOW)
        home.now += HOUR
    return made


def _gaps(times):
    return [b - a for a, b in pairwise(times)]


def test_a_missing_film_is_searched_daily_for_a_week_then_weekly_and_a_press_starts_again(home):
    film = home.film()
    home.indexer()

    times = _searched(home, 30)

    first = [t for t in times if t < 7 * DAY]
    assert len(first) >= 8 and max(_gaps(first)) <= DAY
    later = [t for t in times if t >= 8 * DAY]
    assert len(later) in (3, 4) and set(_gaps(later)) == {7 * DAY}

    home.press(film)
    pressed = home.now - NOW
    again = _searched(home, 30)

    week = [t for t in again if t < pressed + 7 * DAY]
    assert max(_gaps([pressed, *week])) <= DAY and week[-1] > pressed + 5 * DAY
    assert set(_gaps([t for t in again if t >= pressed + 9 * DAY])) == {7 * DAY}


def test_the_page_shows_the_time_a_weekly_search_really_comes(home, monkeypatch):
    home.film()
    home.indexer()
    runner, _, grabber = home.parts
    engine = LiveEngine(
        RuntimeParts(
            mode="on", connect=lambda: home.conn, runner=runner, grabber=grabber,
            watcher=None, workers=None, client_for=lambda: None,
            mapper=PathMapper([]), slots=home.slots, indexer_status=home.status,
        ),
        clock=home.clock,
    )  # fmt: skip
    monkeypatch.setattr(current, "engine", lambda: engine)
    # The last search of the first week is the one whose next is a week off, not a day.
    for days in (6, 7):
        _searched(home, days - (home.now - NOW).days)
        (item,) = engine.queue()
        assert planner.due_searches(home.conn, item.next_search_at - timedelta(seconds=1)) == []
        assert planner.due_searches(home.conn, item.next_search_at) != []
    assert item.next_search_at - home.now > DAY


def test_a_long_missing_film_with_one_name_is_still_asked_for_by_it(home):
    home.film()

    class _Noting(Indexer):
        def search(self, *_args, **kwargs):
            if not kwargs.get("ids"):
                named.append(self.home.now - NOW)
            return super().search()

    named: list[timedelta] = []
    home.indexer().__class__ = _Noting

    _searched(home, 100)

    assert [t for t in named if t > 40 * DAY]
