"""A long show that is asked for: what is judged again after a failure, how many of it are fetched
at a time, and what becomes of a release group whose posts fail."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.search import runner

from .everyday_home import Home, post


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _copy(season: int, episode: int, group: str, *, gb: float = 1.5, hours: float = 300):
    name = f"Example.Show.S{season:02d}E{episode:02d}.1080p.WEB-DL.x264-{group}"
    return post(name, gb=gb, hours=hours)


def _judged(monkeypatch) -> list[str]:
    """The names judged from here on."""
    names: list[str] = []
    build = runner.build_candidate

    def counting(item, ctx, **kwargs):
        names.append(item.title)
        return build(item, ctx, **kwargs)

    monkeypatch.setattr(runner, "build_candidate", counting)
    return names


# --- After a failure ---------------------------------------------------------


def test_a_failed_download_has_only_its_own_season_judged_again(home, monkeypatch):
    posts = [
        _copy(s, e, group, gb=gb)
        for s in (1, 2, 3)
        for e in (1, 2)
        for group, gb in (("ALPHA", 2.0), ("BRAVO", 1.8))
    ]
    home.indexer(*posts)
    show = home.show(episodes=tuple((s, e) for s in (1, 2, 3) for e in (1, 2)))
    home.press(Unit("tv", show, 1))
    judged = _judged(monkeypatch)

    failed = home.client.sent[-1]
    home.fail()

    assert sorted(judged) == sorted(p.name for p in posts if ".S01E" in p.name)
    assert home.client.sent[-1] == failed.replace("ALPHA", "BRAVO")


def test_a_release_that_numbers_the_season_as_the_scene_does_is_still_judged(home):
    indexer = home.indexer(_copy(2, 1, "ALPHA", gb=2.0), _copy(2, 1, "BRAVO", gb=1.8))
    show = home.show(episodes=((1, 1),), episode={"scene_season": 2, "scene_episode": 1})
    home.press(Unit("tv", show, 1))

    home.fail()

    assert [n.rsplit("-", 1)[-1] for n in home.client.sent] == ["ALPHA", "BRAVO"]
    # From what was kept: left out of that, only another search would have found it.
    assert indexer.searched == 1
