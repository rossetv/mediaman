"""Indexer status: escalating backoff, rate-limit holds, daily limits, store."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine.indexers.status import (
    BACKOFF_PERIODS,
    IndexerStatus,
    IndexerStatusService,
)
from tests.helpers.status_store import InMemoryStatusStore

NOON = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = NOON

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw: float) -> None:
        self.now += timedelta(**kw)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def svc(clock: Clock) -> IndexerStatusService:
    # Past the startup grace period so escalation rules apply.
    s = IndexerStatusService(InMemoryStatusStore(), clock)
    clock.advance(hours=1)
    return s


def test_backoff_levels_match_the_ladder() -> None:
    assert BACKOFF_PERIODS == (0, 60, 300, 900, 1800, 3600, 10800, 21600, 43200, 86400)


def test_unknown_indexer_is_not_blocked(svc: IndexerStatusService) -> None:
    assert not svc.is_blocked(1)


def test_first_failure_backs_off_one_minute_then_each_failure_escalates(
    svc: IndexerStatusService, clock: Clock
) -> None:
    svc.record_failure(1, "boom")
    t0 = clock()
    assert svc.get(1).disabled_until == t0 + timedelta(seconds=60)
    assert svc.is_blocked(1)
    svc.record_failure(1, "boom")
    assert svc.get(1).disabled_until == t0 + timedelta(seconds=300)
    svc.record_failure(1, "boom")
    assert svc.get(1).disabled_until == t0 + timedelta(seconds=900)
    assert svc.get(1).failure_count == 3
    assert svc.get(1).last_failure_reason == "boom"


def test_backoff_is_capped_at_24_hours(svc: IndexerStatusService, clock: Clock) -> None:
    for _ in range(30):
        svc.record_failure(1, "x")
    assert svc.get(1).disabled_until == clock() + timedelta(hours=24)


def test_block_lifts_when_the_time_passes(svc: IndexerStatusService, clock: Clock) -> None:
    svc.record_failure(1, "x")
    clock.advance(seconds=61)
    assert not svc.is_blocked(1)


def test_success_steps_down_one_level_and_clears_the_block(
    svc: IndexerStatusService, clock: Clock
) -> None:
    for _ in range(3):
        svc.record_failure(1, "x")
    svc.record_success(1)
    st = svc.get(1)
    assert st.disabled_until is None
    assert st.escalation_level == 2
    assert st.failure_count == 0
    svc.record_failure(1, "x")
    assert svc.get(1).disabled_until == clock() + timedelta(seconds=900)


def test_failures_in_the_startup_window_do_not_escalate(clock: Clock) -> None:
    s = IndexerStatusService(InMemoryStatusStore(), clock)
    for _ in range(6):
        s.record_failure(1, "x")
    assert s.get(1).disabled_until == clock() + timedelta(seconds=60)
    assert s.get(1).escalation_level == 1  # no escalation during startup


def test_rate_limit_hold_honours_a_retry_after_of_hours(
    svc: IndexerStatusService, clock: Clock
) -> None:
    svc.record_rate_limited(1, 4 * 3600)
    assert svc.get(1).disabled_until >= clock() + timedelta(hours=4)
    # The ladder rounds a 4 h ask up to its next step, 6 h; never down.
    assert svc.get(1).disabled_until <= clock() + timedelta(hours=6)
    clock.advance(hours=3, minutes=59)
    assert svc.is_blocked(1)
    clock.advance(hours=2, minutes=2)
    assert not svc.is_blocked(1)


def test_rate_limit_hold_applies_even_in_the_startup_window(clock: Clock) -> None:
    s = IndexerStatusService(InMemoryStatusStore(), clock)
    s.record_rate_limited(1, 2 * 3600)
    assert s.get(1).disabled_until >= clock() + timedelta(hours=2)


@pytest.mark.parametrize("retry_after", [None, 0.0, -5.0])
def test_rate_limit_without_a_usable_retry_after_holds_for_an_hour(
    svc: IndexerStatusService, clock: Clock, retry_after: float | None
) -> None:
    svc.record_rate_limited(1, retry_after)
    assert svc.get(1).disabled_until == clock() + timedelta(hours=1)


def test_a_short_retry_after_never_shortens_an_existing_hold(
    svc: IndexerStatusService, clock: Clock
) -> None:
    svc.record_rate_limited(1, 7200)
    svc.record_rate_limited(1, 5)
    assert svc.get(1).disabled_until >= clock() + timedelta(hours=2)


def test_daily_query_limit_blocks_until_the_next_day(
    svc: IndexerStatusService, clock: Clock
) -> None:
    svc.record_query(1)
    svc.record_query(1)
    assert svc.is_blocked(1, query_limit=2)
    assert not svc.is_blocked(1, query_limit=3)
    assert not svc.is_blocked(1)  # None means unlimited
    clock.now = datetime(2026, 3, 11, 0, 0, 1, tzinfo=UTC)
    assert not svc.is_blocked(1, query_limit=2)
    svc.record_query(1)
    assert svc.get(1).query_count == 1


def test_daily_grab_limit_is_separate_from_the_query_limit(svc: IndexerStatusService) -> None:
    svc.record_grab(1)
    assert svc.is_blocked(1, grab_limit=1)
    assert not svc.is_blocked(1, query_limit=1)


def test_search_and_rss_times_are_recorded(svc: IndexerStatusService, clock: Clock) -> None:
    svc.record_query(1)
    svc.record_rss(1)
    st = svc.get(1)
    assert st.last_search_at == clock()
    assert st.last_rss_at == clock()


def test_statuses_are_per_indexer(svc: IndexerStatusService) -> None:
    svc.record_failure(1, "x")
    assert svc.is_blocked(1)
    assert not svc.is_blocked(2)


def test_a_high_stored_level_is_held_to_five_minutes_just_after_start(clock: Clock) -> None:
    store = InMemoryStatusStore()
    store.put(1, IndexerStatus(escalation_level=7, failure_count=4, initial_failure=NOON))
    s = IndexerStatusService(store, clock)
    s.record_failure(1, "x")
    assert s.get(1).disabled_until == clock() + timedelta(seconds=300)


@pytest.mark.parametrize("retry_after", [float("inf"), 1e12])
def test_an_absurd_retry_after_holds_for_24_hours_and_does_not_raise(
    svc: IndexerStatusService, clock: Clock, retry_after: float
) -> None:
    svc.record_rate_limited(1, retry_after)
    assert svc.get(1).disabled_until == clock() + timedelta(hours=24)


def test_a_minimum_backoff_longer_than_the_ladder_is_still_honoured(
    svc: IndexerStatusService, clock: Clock
) -> None:
    svc.record_failure(1, "x", minimum_backoff=timedelta(hours=30))
    assert svc.get(1).disabled_until == clock() + timedelta(hours=30)


def test_a_minimum_backoff_lifts_the_level_to_the_next_ladder_step(
    svc: IndexerStatusService,
) -> None:
    svc.record_failure(1, "x", minimum_backoff=timedelta(hours=4))
    assert BACKOFF_PERIODS[svc.get(1).escalation_level] == 6 * 3600


def test_a_hold_in_place_is_not_shortened_by_a_later_failure(clock: Clock) -> None:
    # In the start-up window a plain failure is held to five minutes; the rate-limit hold stays.
    s = IndexerStatusService(InMemoryStatusStore(), clock)
    s.record_rate_limited(1, 2 * 3600)
    s.record_failure(1, "again")
    assert s.get(1).disabled_until >= clock() + timedelta(hours=2)


def test_a_passed_check_ends_every_failure_and_rest_and_keeps_the_days_counts(
    svc: IndexerStatusService,
) -> None:
    svc.record_query(1)
    svc.record_failure(1, "timeout")
    svc.record_failure(1, "timeout")

    svc.answered(1)

    st = svc.get(1)
    assert (st.escalation_level, st.failure_count, st.initial_failure) == (0, 0, None)
    assert (st.disabled_until, st.last_failure_reason, st.query_count) == (None, None, 2)


def test_a_failed_check_is_kept_as_a_search_keeps_it_with_the_wait_asked_for(
    svc: IndexerStatusService, clock: Clock
) -> None:
    svc.answered(1, "rate limited", 7200)

    st = svc.get(1)
    assert (st.last_failure_reason, st.query_count) == ("rate limited", 1)
    assert st.disabled_until >= clock() + timedelta(seconds=7200)


def test_a_new_outage_does_not_take_the_start_of_one_long_over(
    svc: IndexerStatusService, clock: Clock
) -> None:
    for _ in range(3):
        svc.record_failure(1, "timeout")
    clock.advance(days=1)
    svc.record_success(1)  # the level steps down and stays above none
    clock.advance(days=5)

    svc.record_failure(1, "timeout")

    assert svc.get(1).initial_failure == clock()


def test_checks_pressed_while_an_indexer_rests_do_not_lengthen_the_rest(
    svc: IndexerStatusService, clock: Clock
) -> None:
    svc.answered(1, "timeout")
    rest = svc.get(1).disabled_until

    for _ in range(4):
        clock.advance(seconds=10)
        svc.answered(1, "timeout")

    assert svc.get(1).disabled_until == rest
    assert svc.get(1).query_count == 5


def test_a_rate_limit_met_while_it_rests_holds_it_as_long_as_the_site_asks(
    svc: IndexerStatusService, clock: Clock
) -> None:
    svc.answered(1, "timeout")

    svc.answered(1, "rate limited", 7200)

    assert svc.get(1).disabled_until == clock() + timedelta(seconds=7200)
    svc.answered(1, "rate limited", 60)
    assert svc.get(1).disabled_until == clock() + timedelta(seconds=7200)


class _SlowStore(InMemoryStatusStore):
    """Reads take a moment, so two unsynchronised searches overlap between check and count."""

    def get(self, indexer_id: int) -> IndexerStatus | None:
        time.sleep(0.005)
        return super().get(indexer_id)


def test_concurrent_searches_never_exceed_the_daily_query_limit() -> None:
    s = IndexerStatusService(_SlowStore())
    start = threading.Barrier(10)
    sent: list[bool] = []

    def run() -> None:
        start.wait()
        sent.append(s.begin_query(1, query_limit=3))

    threads = [threading.Thread(target=run) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sent.count(True) == 3
    assert s.get(1).query_count == 3
