"""A press does not wait for a slow indexer once a copy is in that its answer could hardly
better."""

from __future__ import annotations

import threading
import time

import pytest

from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.indexers import search
from mediaman.domain.engine.indexers.newznab import NewznabIndexerError
from mediaman.domain.engine.search import runner

from .everyday_home import Home, post

FILM = "Example.Film.2019.1080p.WEB-DL.x264-GRP"
BETTER = "Example.Film.2019.1080p.BluRay.x264-GRP"
LESSER = "Example.Film.2019.720p.WEB-DL.x264-GRP"


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(search, "SOON_S", 0.02, raising=False)
    # A search due at once runs with the waiting ones, on the thread that owns the database.
    monkeypatch.setattr(runner.SearchRunner, "_start_now", lambda self, job_id: None)
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


@pytest.fixture
def slow():
    """What a slow indexer waits for before it answers; set at the end so no thread is left."""
    event = threading.Event()
    yield event
    event.set()


def _slow_indexer(home, slow, *posts, answers_after: float | None = None, **slot):
    indexer = home.indexer(*posts, **slot)
    indexer.hang = slow
    if answers_after is not None:
        threading.Timer(answers_after, slow.set).start()
    home.parts[0]._per_indexer_s = 1.0
    return indexer


def test_a_good_copy_goes_without_waiting_for_a_slow_indexer(home, slow):
    film = home.film()
    home.indexer(post(FILM))
    indexer = _slow_indexer(home, slow, post(BETTER))

    home.press(film)

    assert home.client.sent == [FILM]
    # Not waited for is not failed: nothing is held against it.
    assert home.status.get(indexer.id).failure_count == 0


def test_a_good_copy_is_not_held_for_the_better_one_a_slow_indexer_has(home, slow):
    film = home.film()
    home.indexer(post(FILM))
    _slow_indexer(home, slow, post(BETTER), answers_after=0.3)

    home.press(film)

    assert home.client.sent == [FILM]


def test_a_copy_still_to_be_upgraded_waits_for_the_slow_indexer(home, slow):
    # A new home's rules upgrade as far as a disc copy, so a web copy is not yet the one to keep.
    film = home.film(profile_id=home.profile("movie", "Bluray-1080p"))
    home.indexer(post(FILM))
    _slow_indexer(home, slow, post(BETTER), answers_after=0.1)

    home.press(film)

    assert home.client.sent == [BETTER]


@pytest.mark.parametrize("episodes", [1, 2])
def test_a_copy_the_quick_indexer_cannot_hand_over_is_taken_from_the_slow_one_at_once(
    home, slow, episodes
):
    show = home.show(episodes=tuple((1, n) for n in range(1, episodes + 1)))
    wanted = [f"Example.Show.S01E0{n}.1080p.WEB-DL.x264-GRP" for n in range(1, episodes + 1)]
    spare = wanted[0].replace("GRP", "TWO")
    quick = home.indexer(*(post(name) for name in wanted))
    _slow_indexer(home, slow, post(spare), answers_after=0.1)
    fetch, failed = quick.fetch_nzb, []

    def once(url):
        if not failed:
            failed.append(url)
            raise NewznabIndexerError("no such item", 300)
        return fetch(url)

    quick.fetch_nzb = once

    home.press(Unit("tv", show, 1))

    assert sorted(home.client.sent) == sorted([spare, *wanted[1:]])


def test_what_a_slow_indexer_says_late_is_there_for_the_next_copy(home, slow):
    film = home.film()
    home.indexer(post(FILM), post(LESSER))
    _slow_indexer(home, slow, post(BETTER))
    home.press(film)
    runner_ = home.parts[0]
    slow.set()
    for _ in range(200):
        if any(h.item.title == BETTER for h in runner_._kept_hits(film, home.now)):
            break
        time.sleep(0.005)

    home.fail()

    assert home.client.sent == [FILM, BETTER]


def test_a_lesser_copy_waits_for_the_slow_indexer(home, slow):
    film = home.film()
    home.indexer(post(LESSER))
    _slow_indexer(home, slow, post(FILM), answers_after=0.1)

    home.press(film)

    assert home.client.sent == [FILM]


def test_a_copy_from_a_lesser_indexer_waits_for_the_preferred_one(home, slow):
    film = home.film()
    home.indexer(post(FILM), priority=30)
    _slow_indexer(home, slow, post(BETTER), answers_after=0.1, priority=10)

    home.press(film)

    assert home.client.sent == [BETTER]


def test_a_season_waits_while_an_episode_asked_for_has_no_good_copy(home, slow):
    show = home.show(episodes=((1, 1), (1, 2)))
    first, second = (f"Example.Show.S01E0{n}.1080p.WEB-DL.x264-GRP" for n in (1, 2))
    quick = home.indexer(post(first))
    _slow_indexer(home, slow, post(second), answers_after=0.1)

    home.press(Unit("tv", show, 1))

    assert sorted(home.client.sent) == [first, second]
    # The season and each of its episodes: nothing is asked again for want of an answer.
    assert quick.searched == 3


def test_a_pack_of_several_seasons_waits_for_a_single_season_a_slow_indexer_has(home, slow):
    several, one = (f"Example.Show.{s}.1080p.WEB-DL.x264-GRP" for s in ("S01-S02", "S01"))
    show = home.show(episodes=((1, 1), (1, 2), (2, 1), (2, 2)), original_language="en")
    home.indexer(post(several, gb=16))
    _slow_indexer(home, slow, post(one, gb=8), answers_after=0.1)

    home.press(Unit("tv", show, 1))

    assert home.client.sent == [one]


def test_the_engines_own_search_hears_every_indexer(home, slow):
    home.film()
    home.indexer(post(FILM))
    _slow_indexer(home, slow, post(BETTER), answers_after=0.1)

    home.search_due()

    assert home.client.sent == [BETTER]
