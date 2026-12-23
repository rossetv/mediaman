"""A show whose guide moves many episodes away from their files at once: they are looked for as any
other gaps are, a few at a time."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import ticker

from .everyday_home import Home, post

COUNT = 12


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _name(season, number, group="ALPHA"):
    return f"Example.Show.S{season:02d}E{number:02d}.1080p.WEB-DL.x264-{group}"


def _moved(home, place):
    """A show with a file for each of its episodes, all of which one refresh moves from the first
    season to *place* of their number, and what the engine then looks for by itself."""
    show = home.show(
        episodes=tuple((1, n) for n in range(1, COUNT + 1)),
        have={n: _name(1, n, "OLD") for n in range(1, COUNT + 1)},
    )
    for to in (lambda n: (1, n), place):
        listed = [
            {"tmdb_episode_id": n, "season_number": to(n)[0], "episode_number": to(n)[1],
             "air_date_utc": "2024-01-01T00:00:00+00:00"}
            for n in range(1, COUNT + 1)
        ]  # fmt: skip
        store.refresh_episodes(home.conn, show, listed, home.now.isoformat())
    ticker.queue_due(home.conn, home.now)
    home.run_waiting()


def _under_way(home):
    return home.conn.execute(
        "SELECT COUNT(*) FROM engine_grabs WHERE state IN ('sending', 'queued', 'downloading')"
    ).fetchone()[0]


def _all_arrive(home):
    """The most that were under way until all had come."""
    most = _under_way(home)
    while home.arrive():
        most = max(most, _under_way(home))
    return most


def _files(home, *seasons):
    marks = ", ".join("?" for _ in seasons)
    return home.conn.execute(
        f"SELECT COUNT(file_id) FROM engine_episodes WHERE season_number IN ({marks})", seasons
    ).fetchone()[0]


@pytest.mark.parametrize("restarted", [False, True])
def test_episodes_moved_at_once_come_four_at_a_time_and_their_old_files_stay(home, restarted):
    home.indexer(*(post(_name(2, n), hours=300) for n in range(1, COUNT + 1)))
    _moved(home, lambda n: (2, n))
    assert _under_way(home) == 4

    home.arrive()
    assert (_under_way(home), len(home.client.sent)) == (4, 5)
    if restarted:
        home.close()
        home._parts = None
        home.run_waiting()

    assert _all_arrive(home) == 4
    assert sorted(home.client.sent) == [_name(2, n) for n in range(1, COUNT + 1)]
    assert (_files(home, 1), _files(home, 2)) == (COUNT, COUNT)


def test_a_pack_of_episodes_moved_at_once_counts_as_one(home):
    pack = "Example.Show.S02.1080p.WEB-DL.x264-ALPHA"
    home.indexer(post(pack, gb=9, hours=300), *(post(_name(3, n), hours=300) for n in range(1, 7)))
    _moved(home, lambda n: (2, n) if n <= 6 else (3, n - 6))
    assert _under_way(home) == 4 and pack in home.client.sent

    assert _all_arrive(home) == 4
    assert len(home.client.sent) == 7 and _files(home, 2, 3) == COUNT


def test_the_next_copy_of_a_moved_episode_that_failed_brings_no_other_out_of_its_turn(home):
    home.indexer(
        *(post(_name(2, n, g), hours=300) for n in range(1, COUNT + 1) for g in ("ALPHA", "BETA"))
    )
    _moved(home, lambda n: (2, n))
    failed = home.client.sent[-1]
    home.fail()

    assert _under_way(home) == 4
    assert home.client.sent[-1] != failed
    assert home.client.sent[-1].split(".")[2] == failed.split(".")[2]
    assert _all_arrive(home) == 4
    assert (len(home.client.sent), _files(home, 2)) == (COUNT + 1, COUNT)
