"""What a person stopped is not fetched at all until somebody asks again."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts

from .test_runner import FAST, ISO, NOW, _Grabber, _Indexer, world  # noqa: F401

SHOW = TitleKey("tv", 901)
OTHER = "Example.Show.S01.720p.HDTV.x264-OTHER"


def _live(world, runner) -> LiveEngine:  # noqa: F811
    parts = RuntimeParts(
        mode="on", connect=lambda: world.conn, runner=runner, grabber=None, watcher=None,
        workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    return LiveEngine(parts, clock=lambda: NOW)


def _sent(world, name: str, episodes, **fields) -> int:  # noqa: F811
    return state.begin_grab(
        world.conn, tracking_id="ref-1", kind="tv", title_id=world.series, guid=f"sent-{name}",
        release_title=name, now=ISO, episode_ids=episodes, **fields,
    )  # fmt: skip


def _names(grabber) -> list[str]:
    return [c.name for c, _, _ in grabber.calls]


@pytest.mark.parametrize("here", [False, True], ids=["nothing is here", "a file is here"])
def test_after_a_stop_nothing_queued_or_new_fetches_until_somebody_asks_again(world, here):  # noqa: F811
    grabber = _Grabber()
    runner = world.runner(world.slots(_Indexer(OTHER)), grabber, **FAST)
    live = _live(world, runner)
    if here:
        for n, episode in enumerate(world.episodes):
            store.add_episode_file(
                world.conn, episode, f"e{n}.mkv", (NOW - timedelta(days=2)).isoformat(),
                quality_name="HDTV-720p",
            )  # fmt: skip
    _sent(world, OTHER, world.episodes, origin="upgrade" if here else "press", asked=1)
    # Queued for what the download was to replace, and not yet begun when the Stop comes.
    replacing = frozenset(world.episodes if here else ())
    runner._queue_retry(Unit("tv", world.series, 1), NOW, replacing, asked=True)

    if here:
        live.retry("ref-1", fetch_next=False)
    else:
        live.set_wanted(SHOW, False)
    runner.run_next()
    world.queue("backlog")
    runner.run_next()
    assert _names(grabber) == []

    if not here:
        job = world.conn.execute("SELECT MAX(id) FROM engine_search_jobs").fetchone()[0]
        live.set_wanted(SHOW, True)
        assert world.finished(job + 1)
        assert _names(grabber) == [OTHER]
