"""Dead posts, whose articles are gone, count nothing towards giving up: the next one is fetched
until the posts run out, and then the title waits for a search to find a new one."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.decide.types import Unit

from .search.everyday_home import Home, post


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _name(group: str, quality: str = "1080p") -> str:
    return f"Example.Show.S01E01.{quality}.WEB-DL.x264-{group}"


def _dies(home: Home) -> None:
    (grab,) = home.conn.execute("SELECT MAX(id) FROM engine_grabs").fetchone()
    state.set_grab_state(home.conn, grab, "downloading", home.now.isoformat())
    failures.release_failed(
        home.conn,
        grab,
        "deleted HEALTH",
        now=home.now.isoformat(),
        next_release=lambda unit: home.parts[0].retry_next(unit, asked=False),
        dead=True,
    )
    home.run_waiting()


def _gave_up(home: Home) -> int:
    sql = "SELECT COUNT(*) FROM engine_wanted_attempts WHERE gave_up_at IS NOT NULL"
    return home.conn.execute(sql).fetchone()[0]


def test_after_eight_dead_posts_a_good_one_of_another_group_is_still_fetched(home):
    dead = [post(_name(f"DEAD{n}"), gb=1.5 + n / 10) for n in range(state.FAILURE_CAP)]
    home.indexer(*dead, post(_name("GOOD", "720p")))
    home.press(Unit("tv", home.show(), 1))

    for _ in range(state.FAILURE_CAP):
        _dies(home)

    assert home.client.sent[-1] == _name("GOOD", "720p")
    assert _gave_up(home) == 0


def test_a_title_with_only_dead_posts_waits_for_the_next_search(home):
    posts = [post(_name(f"DEAD{n}"), gb=1.5 + n / 10) for n in range(state.FAILURE_CAP + 2)]
    home.indexer(*posts)
    home.press(Unit("tv", home.show(), 1))

    for _ in posts:
        _dies(home)

    assert len(set(home.client.sent)) == len(posts)
    searches = home.pass_time(timedelta(days=2))
    assert 0 < searches < 10 and len(home.client.sent) == len(posts)
    assert _gave_up(home) == 0
