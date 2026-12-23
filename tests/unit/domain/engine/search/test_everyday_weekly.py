"""What is missing is searched for daily for a week, then weekly, run over a whole home."""

from __future__ import annotations

from datetime import timedelta
from itertools import pairwise

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.indexers.newznab import NewznabIndexerError
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search import rss

from .everyday_home import NOW, Home, Indexer, post

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _engine(home, monkeypatch) -> LiveEngine:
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
    return engine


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
    engine = _engine(home, monkeypatch)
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


def _old_film(home):
    """A film asked for long ago, so on the weekly rhythm."""
    film = home.film()
    home.conn.execute("UPDATE engine_movies SET added_at = ?", ((NOW - 400 * DAY).isoformat(),))
    home.conn.commit()
    return film


@pytest.mark.parametrize(
    ("old", "hours", "searches"),
    [(True, 25, 0), (False, 25, 1), (True, 50, 1)],
    ids=["old film", "film asked for this week", "old film after a day without the feed"],
)
def test_a_gap_in_the_feed_searches_only_what_it_may_have_missed(
    home, monkeypatch, old, hours, searches
):
    monkeypatch.setattr(rss, "PAGE_SIZE", 2)
    noise = [post(f"Noise.{n}.2001.1080p", hours=1 - hours) for n in range(40)]
    indexer = home.indexer(post("Noise.First.2001.1080p", hours=-22), *noise)
    _old_film(home) if old else home.film()
    home.search_due()
    home.now = NOW + 23 * HOUR
    home.poll()
    indexer.searched = 0

    home.now = NOW + hours * HOUR
    home.poll()

    assert min(indexer.searched, 1) == searches


def test_a_search_no_indexer_answered_is_tried_again_soon_and_the_page_says_so(home, monkeypatch):
    _old_film(home)
    home.indexer().error = NewznabIndexerError("down")
    engine = _engine(home, monkeypatch)

    home.search_due()
    (item,) = engine.queue()

    assert item.next_search_at == NOW + timedelta(minutes=15)
    assert planner.due_searches(home.conn, item.next_search_at) != []


def test_a_release_that_could_not_be_fetched_is_tried_again_soon_and_then_less_often(
    home, monkeypatch
):
    _old_film(home)
    home.indexer(post("Example.Film.2019.1080p.WEB-DL.H264-GRP")).nzb_error = NewznabIndexerError(
        "down"
    )
    engine = _engine(home, monkeypatch)

    home.search_due()
    (item,) = engine.queue()

    assert item.next_search_at == NOW + timedelta(minutes=15)
    gaps = _gaps(_searched(home, 6))
    assert gaps == sorted(gaps) and gaps[0] <= 2 * HOUR and gaps[-1] == DAY


def test_a_press_that_takes_over_a_waiting_search_starts_a_new_daily_week(home):
    film = _old_film(home)
    home.indexer()
    search_state.enqueue(home.conn, film, "backlog", home.now.isoformat())
    home.now += 10 * DAY

    home.press(film)

    assert planner.due_searches(home.conn, home.now + DAY) != []


def _a_week_daily_then_weekly(times, start):
    """The times of *times*, searches from *start* on, keep to that rhythm."""
    week = [t for t in times if t < start + 7 * DAY]
    assert max(_gaps([start, *week])) <= DAY and week[-1] > start + 5 * DAY
    assert set(_gaps([t for t in times if t >= start + 9 * DAY])) == {7 * DAY}


def _sent_long_after_it_was_asked_for(home):
    """An old film that only now has a copy posted, sent by its weekly search."""
    _old_film(home)
    indexer = home.indexer(post("Example.Film.2019.1080p.BluRay.x264-ALPHA", hours=-240))
    _searched(home, 18)
    assert home.client.sent
    indexer.posts.clear()


def test_an_old_film_whose_download_fails_is_searched_daily_for_a_week_again(home):
    _sent_long_after_it_was_asked_for(home)
    failed = home.now - NOW

    home.fail()

    _a_week_daily_then_weekly(_searched(home, 30), failed)


def test_an_old_film_another_copy_is_asked_of_is_searched_daily_for_a_week(home, monkeypatch):
    _sent_long_after_it_was_asked_for(home)
    engine = _engine(home, monkeypatch)
    # The download is days old by now, so its own week is over.
    home.now += 10 * DAY
    (item,) = engine.queue()
    asked = home.now - NOW
    # Its own thread would share this test's one connection; the search runs here instead.
    monkeypatch.setattr(home.parts[0], "_start_now", lambda _job: None)

    engine.retry(item.ref)
    home.run_waiting()

    _a_week_daily_then_weekly(_searched(home, 30), asked)


@pytest.mark.parametrize("copies", [3, 12], ids=["runs out of copies", "gives up"])
def test_a_film_whose_every_copy_fails_is_in_the_end_searched_weekly(home, copies):
    _old_film(home)
    indexer = home.indexer(
        *(post(f"Example.Film.2019.1080p.BluRay.x264-GROUP{n}") for n in range(copies))
    )
    home.search_due()
    sent = 0
    while len(home.client.sent) > sent:
        sent = len(home.client.sent)
        home.fail()
    indexer.posts.clear()

    times = _searched(home, 40)

    assert set(_gaps([t for t in times if t >= 9 * DAY])) == {7 * DAY}
