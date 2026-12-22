"""A copy a person asked for in place of a file, looked for by a search that was only queued: what
is replaced is told by the download it follows, not by the process that queued it."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine import failures, news_server, restart, state
from mediaman.domain.engine.grab.grabber import FOLLOW_UP_PRIORITY, LOW_PRIORITY, PRESS_PRIORITY
from mediaman.domain.engine.library import store

from .test_runner import E01, E02, FAST, ISO, NOW, _Grabber, _Indexer, world  # noqa: F401

OTHER = "Example.Show.S01.720p.HDTV.x264-OTHER"
PAST = (NOW - timedelta(hours=1)).isoformat()
LATER = (NOW + timedelta(minutes=5)).isoformat()


def _swap(world, *, asked: bool) -> int:  # noqa: F811
    """A download sent in place of the season's files, for a person when *asked*."""
    for n, episode in enumerate(world.episodes):
        store.add_episode_file(
            world.conn, episode, f"e{n}.mkv", (NOW - timedelta(days=2)).isoformat(),
            quality_name="HDTV-720p",
        )  # fmt: skip
    if asked:
        # They pressed for another copy of an earlier download; this is what followed.
        state.cancel_grab(world.conn, _grab(world, "dropped"), PAST, error=state.TRIED_ANOTHER)
    return _grab(
        world, "swap", asked=int(asked), priority=FOLLOW_UP_PRIORITY if asked else LOW_PRIORITY
    )


def _grab(world, name: str, **fields) -> int:  # noqa: F811
    return state.begin_grab(
        world.conn, tracking_id=name, kind="tv", title_id=world.series, guid=name,
        release_title=f"Example.Show.S01.720p.HDTV.x264-{name}", origin="upgrade", now=PAST,
        episode_ids=world.episodes, **fields,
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


@pytest.mark.parametrize("ends", [_lost_in_a_restart, _set_aside, _failed])
def test_a_copy_a_person_picked_is_followed_by_no_equal_one(world, ends):  # noqa: F811
    _swap(world, asked=False)
    world.conn.execute("DELETE FROM engine_grabs")
    world.conn.commit()
    # It may have been picked for its language: any other of its quality is not what they want.
    ends(world, _grab(world, "picked", asked=1, priority=PRESS_PRIORITY))
    grabber = _Grabber()
    world.runner(world.slots(_Indexer(OTHER)), grabber, **FAST).run_next()
    assert grabber.calls == []


@pytest.mark.parametrize("told", [True, False], ids=["the job says so", "the job forgot"])
def test_no_other_copy_is_fetched_once_one_was_imported(world, told):  # noqa: F811
    _set_aside(world, _swap(world, asked=True))
    second = _grab(world, "second", asked=1, priority=FOLLOW_UP_PRIORITY)
    grabber = _Grabber()
    runner = world.runner(world.slots(_Indexer(OTHER)), grabber, **FAST)
    if told:
        runner._replacing_jobs[1] = frozenset(world.episodes)
    for to in ("queued", "downloading", "completed", "importing", "imported"):
        state.set_grab_state(world.conn, second, to, (NOW + timedelta(minutes=6)).isoformat())
    runner.run_next()
    assert grabber.calls == []
