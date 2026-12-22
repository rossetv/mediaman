"""A copy a person asked for in place of a file, looked for by a search that was only queued: what
is replaced is told by the download it follows, not by the process that queued it."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine import failures, news_server, restart, state
from mediaman.domain.engine.library import store

from .test_runner import E01, E02, FAST, ISO, NOW, _Grabber, _Indexer, world  # noqa: F401

OTHER = "Example.Show.S01.720p.HDTV.x264-OTHER"
LATER = (NOW + timedelta(minutes=5)).isoformat()


def _swap(world, *, asked: bool) -> int:  # noqa: F811
    """A download sent in place of the season's files, for a person when *asked*."""
    for n, episode in enumerate(world.episodes):
        store.add_episode_file(
            world.conn, episode, f"e{n}.mkv", (NOW - timedelta(days=2)).isoformat(),
            quality_name="HDTV-720p",
        )  # fmt: skip
    return state.begin_grab(
        world.conn, tracking_id="swap", kind="tv", title_id=world.series, guid="first",
        release_title="Example.Show.S01.720p.HDTV.x264-FIRST", origin="upgrade", asked=int(asked),
        now=(NOW - timedelta(hours=1)).isoformat(), episode_ids=world.episodes,
    )  # fmt: skip


def _by_a_person(world, grab: int) -> None:  # noqa: F811
    state.cancel_grab(world.conn, grab, ISO, error=state.TRIED_ANOTHER)
    news_server.stalled(world.conn, now=ISO)
    job = world.queue("retry")
    world.conn.execute(
        "UPDATE engine_search_jobs SET started_at = ?, finished_at = ?, outcome = ? WHERE id = ?",
        (ISO, ISO, news_server.NOT_SENT, job),
    )
    world.conn.commit()
    news_server.got_through(world.conn, now=LATER)


def _lost_in_a_restart(world, grab: int) -> None:  # noqa: F811
    restart.lost_send(world.conn, grab, now=ISO)
    failures.grab_next(world.conn, grab, now=ISO, next_release=None)


def _set_aside(world, grab: int) -> None:  # noqa: F811
    state.set_grab_state(world.conn, grab, "queued", ISO, client_job_id="5")
    news_server.stalled(world.conn, now=ISO)
    news_server.at_fault(world.conn, grab, now=ISO, server_fails=lambda _since: True)
    failures.set_aside(world.conn, grab, news_server.SET_ASIDE, now=ISO)
    news_server.got_through(world.conn, now=LATER)


def _failed(world, grab: int) -> None:  # noqa: F811
    state.set_grab_state(world.conn, grab, "queued", ISO, client_job_id="5")
    failures.release_failed(world.conn, grab, "par FAILURE", now=ISO)


@pytest.mark.parametrize("ends", [_by_a_person, _lost_in_a_restart, _set_aside, _failed])
def test_the_next_copy_replaces_the_files_the_person_wanted_another_copy_of(world, ends):  # noqa: F811
    ends(world, _swap(world, asked=True))
    grabber = _Grabber()
    assert world.runner(world.slots(_Indexer(OTHER)), grabber, **FAST).run_next() == "grabbed"
    assert [(c.name, replacing) for c, _, replacing in grabber.calls] == [(OTHER, True)]


@pytest.mark.parametrize("ends", [_lost_in_a_restart, _set_aside, _failed])
def test_a_copy_nobody_asked_for_is_followed_by_no_equal_one(world, ends):  # noqa: F811
    ends(world, _swap(world, asked=False))
    grabber = _Grabber()
    world.runner(world.slots(_Indexer(OTHER)), grabber, **FAST).run_next()
    assert grabber.calls == []


def test_a_search_that_could_send_only_some_of_its_picks_is_queued_again(world):  # noqa: F811
    grabber = _Grabber(full=(E02,))
    runner = world.runner(world.slots(_Indexer(E01, E02)), grabber, **FAST)
    world.queue("backlog")
    assert runner.run_next() == "grabbed"
    rows = world.conn.execute(
        "SELECT reason FROM engine_search_jobs WHERE started_at IS NULL"
    ).fetchall()
    assert [row["reason"] for row in rows] == ["backlog"]
