"""A season nobody pressed is searched a few times a day in all, however its searches come about."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.indexers.newznab import NewznabIndexerError

from .everyday_home import NOW, Home, post

HOUR = timedelta(hours=1)
QUARTER = timedelta(minutes=15)
EPISODE = "Example.Show.S01E01.1080p.WEB-DL.H.264-GRP"


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _searches(home) -> int:
    """The searches made: one may ask an indexer more than one question."""
    [(made,)] = home.conn.execute(
        "SELECT COUNT(*) FROM engine_search_jobs WHERE started_at IS NOT NULL"
    ).fetchall()
    return made


def test_a_season_with_nothing_on_offer_is_searched_three_times_a_day(home):
    home.show()
    home.indexer()
    home.pass_time(timedelta(hours=23), step=QUARTER)
    assert _searches(home) == 3
    home.pass_time(timedelta(days=1), step=QUARTER)
    assert _searches(home) == 6


def test_a_press_is_neither_held_nor_counted(home):
    series = home.show()
    home.indexer()
    unit = Unit("tv", series, 1)
    for _ in range(3):
        home.press(unit)
    home.pass_time(10 * HOUR, step=QUARTER)
    assert _searches(home) == 6
    home.press(unit)
    assert _searches(home) == 7


def test_the_search_after_a_failed_download_is_held_with_the_rest(home):
    home.show()
    indexer = home.indexer()
    home.pass_time(5 * HOUR, step=QUARTER)
    indexer.posts.append(post(EPISODE, hours=-5))
    home.poll()
    home.fail()
    assert _searches(home) == 3


def test_a_season_whose_downloads_come_in_is_not_held(home):
    home.show(episodes=tuple((1, n) for n in range(1, 7)))
    indexer = home.indexer()
    names = [EPISODE.replace("E01", f"E{n:02d}") for n in range(1, 7)]
    for name in names:
        indexer.posts.append(post(name))
        home.pass_time(HOUR, step=QUARTER)
        home.arrive()
    assert home.client.sent == names


def test_a_search_no_indexer_answered_does_not_count(home):
    home.show()
    indexer = home.indexer(post(EPISODE))
    indexer.error = NewznabIndexerError("down")
    home.pass_time(5 * HOUR, step=QUARTER)
    assert _searches(home) > 3
    indexer.error = None
    home.pass_time(8 * HOUR, step=QUARTER)
    assert home.client.sent == [EPISODE]


def test_a_new_episode_is_searched_for_as_often_as_ever(home):
    home.show(aired=NOW)
    home.indexer()
    home.pass_time(timedelta(hours=13), step=QUARTER)
    assert _searches(home) > 6
