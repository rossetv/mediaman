"""A grab that waits while nothing may be sent for the news server's fault."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.clients.base import DownloadNoAnswerError
from mediaman.domain.engine.decide.types import Verdict
from mediaman.domain.engine.grab.grabber import GONE_FOR, WAITING_LIMIT, WaitingFull

from .test_grabber import World, _Target


@pytest.fixture
def world(conn) -> World:  # type: ignore[no-untyped-def]
    return World(conn)


@pytest.fixture
def waiting(world):  # type: ignore[no-untyped-def]
    """A grab the client gave no answer for, and what lets it be sent again."""
    ctx = world.tv()
    may_send = [True]

    def send_to() -> _Target:
        if not may_send[0]:
            raise WaitingFull("the news server gives nothing")
        return _Target(world.client)

    world.client.answers = [DownloadNoAnswerError("read timeout")]
    grabber = world.grabber(send_to=send_to, look_in=lambda: world.client)
    ref = grabber.grab(Verdict(world.release(ctx)), ctx, origin="press")
    may_send[0] = False
    return grabber, ref, may_send


def test_it_is_found_in_the_client_all_the_same(world, waiting):  # type: ignore[no-untyped-def]
    grabber, ref, _ = waiting
    world.client.has(ref, "93")
    grabber.resend_waiting()
    assert (world.grab_row(ref)["state"], world.grab_row(ref)["client_job_id"]) == ("queued", "93")


def test_once_cancelled_it_is_taken_out_of_the_client_all_the_same(world, waiting):  # type: ignore[no-untyped-def]
    grabber, ref, _ = waiting
    world.client.has(ref)
    state.cancel_grab(world.conn, world.grab_row(ref)["id"], world.now.isoformat(), error="x")
    grabber.resend_waiting()
    assert world.client.jobs == []


def test_it_goes_on_waiting_past_the_limit_and_is_sent_once_that_is_over(world, waiting):  # type: ignore[no-untyped-def]
    grabber, ref, may_send = waiting
    world.now += WAITING_LIMIT
    grabber.resend_waiting()
    assert world.grab_row(ref)["state"] == "sending"
    may_send[0] = True
    grabber.resend_waiting()
    assert world.grab_row(ref)["state"] == "queued"


def test_a_release_nzbget_skipped_may_be_taken_again_after_a_week(world):  # type: ignore[no-untyped-def]
    state.add_blocklist(
        world.conn, "movie", world.movie, "Example.Film", world.now.isoformat(), guid="g",
        reason=failures.SKIPPED,
    )  # fmt: skip
    listed = "SELECT COUNT(*) FROM engine_blocklist"
    grabber = world.grabber()
    grabber.resend_waiting()
    assert world.conn.execute(listed).fetchone()[0] == 1
    world.now += GONE_FOR + timedelta(seconds=1)
    grabber.resend_waiting()
    assert world.conn.execute(listed).fetchone()[0] == 0
