"""Fan-out search: deadlines, outcomes, skipping and status recording."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from mediaman.domain.engine.indexers import search
from mediaman.domain.engine.indexers.newznab import (
    NewznabCredentialsError,
    NewznabIndexerError,
    NewznabItem,
    NewznabPage,
    NewznabRateLimitedError,
    NewznabUnsupportedSearchError,
    SearchKind,
)
from mediaman.domain.engine.indexers.search import IndexerSlot, SearchRequest, search_all
from mediaman.domain.engine.indexers.status import (
    IndexerStatus,
    IndexerStatusService,
    InMemoryStatusStore,
)
from mediaman.platform.http.client import SafeHTTPRateLimited

NOON = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
REQ = SearchRequest(kind=SearchKind.TV, query="show", season=1)


def _item(title: str, indexer_id: int) -> NewznabItem:
    return NewznabItem(
        title=title, guid=title, link="https://example.invalid/" + title, size=1,
        pubdate=None, indexer_id=indexer_id, categories=(), grabs=None, tvdbid=None,
        imdbid=None, tmdbid=None, tvmazeid=None,
    )  # fmt: skip


def _one_call_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """A limit of the test's own, so a call another test left sleeping holds none of it."""
    monkeypatch.setattr(search, "_calls", threading.BoundedSemaphore(1))


class Fake:
    def __init__(self, result: Any = (), delay: float = 0.0) -> None:
        self.result, self.delay, self.calls = result, delay, 0
        self.threads: list[threading.Thread] = []

    def search(self, kind: SearchKind, **kwargs: Any) -> list[NewznabItem]:
        self.calls += 1
        self.threads.append(threading.current_thread())
        self.kwargs = kwargs
        if self.delay:
            time.sleep(self.delay)
        if isinstance(self.result, Exception):
            raise self.result
        return list(self.result)


def _slot(i: int, fake: Fake, **kw: Any) -> IndexerSlot:
    return IndexerSlot(id=i, name=f"idx{i}", client=fake, **kw)


def _status() -> IndexerStatusService:
    return IndexerStatusService(InMemoryStatusStore(), lambda: NOON)


def test_results_and_outcomes_are_returned_with_priority() -> None:
    a = Fake([_item("a1", 1), _item("a2", 1)])
    b = Fake([_item("b1", 2)])
    res = search_all([_slot(1, a, priority=10), _slot(2, b, priority=30)], REQ)
    assert [(h.item.title, h.priority) for h in res.hits] == [("a1", 10), ("a2", 10), ("b1", 30)]
    assert [(o.indexer_id, o.status, o.count) for o in res.outcomes] == [
        (1, "ok", 2),
        (2, "ok", 1),
    ]
    assert all(o.elapsed_s >= 0 for o in res.outcomes)


def test_a_slow_indexer_is_cut_off_at_the_deadline_and_its_late_answer_dropped() -> None:
    fast = Fake([_item("f", 1)])
    slow = Fake([_item("s", 2)], delay=1.5)
    t0 = time.monotonic()
    res = search_all([_slot(1, fast), _slot(2, slow)], REQ, deadline_s=0.2, per_indexer_s=0.2)
    assert time.monotonic() - t0 < 1.0
    assert [h.item.title for h in res.hits] == ["f"]
    by_id = {o.indexer_id: o for o in res.outcomes}
    assert by_id[1].status == "ok"
    assert by_id[2].status == "timeout"
    assert by_id[2].elapsed_s >= 0.2 - 0.02


def test_the_per_indexer_limit_applies_when_shorter_than_the_deadline() -> None:
    t0 = time.monotonic()
    res = search_all([_slot(1, Fake(delay=1.5))], REQ, deadline_s=5.0, per_indexer_s=0.2)
    assert time.monotonic() - t0 < 1.0
    assert res.outcomes[0].status == "timeout"


def test_each_failure_kind_has_its_own_outcome_and_the_others_still_answer() -> None:
    slots = [
        _slot(1, Fake(SafeHTTPRateLimited(429, "", "https://example.invalid/api", 7200.0))),
        _slot(2, Fake(NewznabCredentialsError("bad key"))),
        _slot(3, Fake(NewznabIndexerError("down", 500))),
        _slot(4, Fake(RuntimeError("weird"))),
        _slot(5, Fake([_item("ok", 5)])),
    ]
    res = search_all(slots, REQ)
    by_id = {o.indexer_id: o for o in res.outcomes}
    assert by_id[1].status == "rate_limited" and by_id[1].retry_after == 7200.0
    assert by_id[2].status == "credentials"
    assert by_id[3].status == "error" and "down" in (by_id[3].error or "")
    assert by_id[4].status == "error"
    assert by_id[5].status == "ok"
    assert [h.item.title for h in res.hits] == ["ok"]


def test_disabled_and_backing_off_indexers_are_skipped_without_a_call() -> None:
    status = _status()
    status.record_failure(2, "x")
    off, backing, search_off, live = Fake(), Fake(), Fake(), Fake([_item("l", 4)])
    slots = [
        _slot(1, off, enabled=False),
        _slot(2, backing),
        _slot(3, search_off, search_enabled=False),
        _slot(4, live),
    ]
    res = search_all(slots, REQ, status=status)
    assert (off.calls, backing.calls, search_off.calls, live.calls) == (0, 0, 0, 1)
    assert [o.status for o in res.outcomes] == ["skipped", "skipped", "skipped", "ok"]


def test_a_daily_query_limit_skips_the_indexer_once_used_up() -> None:
    status = _status()
    fake = Fake([_item("x", 1)])
    slot = _slot(1, fake, daily_query_limit=1)
    assert search_all([slot], REQ, status=status).outcomes[0].status == "ok"
    assert search_all([slot], REQ, status=status).outcomes[0].status == "skipped"
    assert fake.calls == 1


def test_outcomes_feed_the_status_service() -> None:
    status = _status()
    slots = [
        _slot(1, Fake(SafeHTTPRateLimited(429, "", "https://example.invalid/api", 7200.0))),
        _slot(2, Fake(NewznabIndexerError("down"))),
        _slot(3, Fake([])),
    ]
    search_all(slots, REQ, status=status)
    assert status.get(1).disabled_until is not None
    assert (status.get(1).disabled_until - NOON).total_seconds() >= 7200
    assert status.is_blocked(2)
    assert not status.is_blocked(3)
    assert status.get(3).query_count == 1


def test_a_timed_out_indexer_is_recorded_as_a_failure() -> None:
    status = _status()
    search_all([_slot(1, Fake(delay=1.0))], REQ, status=status, deadline_s=0.1, per_indexer_s=0.1)
    assert status.is_blocked(1)


def test_a_call_still_waiting_for_its_turn_at_the_deadline_is_not_sent_nor_blamed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _one_call_at_a_time(monkeypatch)
    status = _status()
    slow, waiting = Fake(delay=0.5), Fake([_item("w", 2)])
    res = search_all(
        [_slot(1, slow), _slot(2, waiting)], REQ, status=status, deadline_s=0.1, per_indexer_s=0.1
    )
    assert [o.status for o in res.outcomes] == ["timeout", "skipped"]
    assert waiting.calls == 0
    assert status.is_blocked(1) and not status.is_blocked(2)


def test_no_indexers_returns_at_once() -> None:
    res = search_all([], REQ)
    assert res.hits == [] and res.outcomes == []


@pytest.mark.parametrize("n", [1, 12])
def test_all_indexers_run_in_parallel(n: int) -> None:
    slots = [_slot(i, Fake([], delay=0.3)) for i in range(n)]
    t0 = time.monotonic()
    search_all(slots, REQ)
    assert time.monotonic() - t0 < 1.0


@pytest.mark.parametrize("retry_after", [float("inf"), 1e12])
def test_an_absurd_retry_after_keeps_the_other_indexers_results(retry_after: float) -> None:
    status = _status()
    limited = Fake(SafeHTTPRateLimited(429, "", "https://example.invalid/api", retry_after))
    res = search_all([_slot(1, limited), _slot(2, Fake([_item("ok", 2)]))], REQ, status=status)
    assert [h.item.title for h in res.hits] == ["ok"]
    assert [o.status for o in res.outcomes] == ["rate_limited", "ok"]
    assert status.get(1).disabled_until == NOON + timedelta(hours=24)


def test_an_unsupported_search_is_skipped_and_leaves_the_indexer_status_alone() -> None:
    status = _status()
    unsupported = Fake(NewznabUnsupportedSearchError("Idx: no usable id and no query"))
    res = search_all([_slot(1, unsupported), _slot(2, Fake([_item("ok", 2)]))], REQ, status=status)
    assert [o.status for o in res.outcomes] == ["skipped", "ok"]
    assert "not support" in (res.outcomes[0].error or "")
    st = status.get(1)
    assert (st.escalation_level, st.failure_count, st.disabled_until) == (0, 0, None)
    assert not status.is_blocked(1)


def test_a_good_answer_steps_the_indexer_back_down_the_backoff_ladder() -> None:
    now = [NOON]
    status = IndexerStatusService(InMemoryStatusStore(), lambda: now[0])
    status.record_failure(1, "boom")
    now[0] += timedelta(minutes=2)
    search_all([_slot(1, Fake([_item("a", 1)]))], REQ, status=status)
    st = status.get(1)
    assert (st.escalation_level, st.failure_count) == (0, 0)


class _SlowStore(InMemoryStatusStore):
    """Reads take a moment, so two unsynchronised searches overlap between check and count."""

    def get(self, indexer_id: int) -> IndexerStatus | None:
        time.sleep(0.005)
        return super().get(indexer_id)


def test_concurrent_searches_never_exceed_the_daily_query_limit() -> None:
    status = IndexerStatusService(_SlowStore(), lambda: NOON)
    fake = Fake([])
    slot = _slot(1, fake, daily_query_limit=3)
    start = threading.Barrier(10)

    def run() -> None:
        start.wait()
        search_all([slot], REQ, status=status)

    threads = [threading.Thread(target=run) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert fake.calls == 3
    assert status.get(1).query_count == 3


def test_an_error_message_quoting_a_key_in_a_url_is_scrubbed_before_it_is_kept() -> None:
    status = _status()
    boom = RuntimeError("bad header on http://10.0.0.5/api?apikey=FAKEKEY123&t=caps r=FAKEKEY123")
    res = search_all([_slot(1, Fake(boom))], REQ, status=status)
    assert res.outcomes[0].status == "error"
    assert "FAKEKEY123" not in (res.outcomes[0].error or "")
    assert "FAKEKEY123" not in (status.get(1).last_failure_reason or "")


def test_a_credentials_error_text_is_scrubbed_too() -> None:
    res = search_all(
        [_slot(1, Fake(NewznabCredentialsError("refused http://10.0.0.5/a&r=FAKEKEY123")))], REQ
    )
    assert "FAKEKEY123" not in (res.outcomes[0].error or "")


def test_the_per_indexer_limit_is_given_to_the_call_as_its_timeout() -> None:
    fake = Fake([])
    search_all([_slot(1, fake)], REQ, deadline_s=10.0, per_indexer_s=3.0)
    assert fake.kwargs["timeout"] == 3.0


def test_a_request_limit_reached_error_holds_the_indexer_for_an_hour() -> None:
    status = _status()
    res = search_all(
        [_slot(1, Fake(NewznabRateLimitedError("idx: indexer error 500: Request limit reached")))],
        REQ,
        status=status,
    )
    assert res.outcomes[0].status == "rate_limited"
    assert status.get(1).disabled_until == NOON + timedelta(hours=1)


class _BrokenStore(InMemoryStatusStore):
    def get(self, indexer_id: int) -> IndexerStatus | None:
        raise OSError("disk gone")

    def put(self, indexer_id: int, status: IndexerStatus) -> None:
        raise OSError("disk gone")


def test_a_failing_status_store_does_not_lose_the_hits() -> None:
    status = IndexerStatusService(_BrokenStore(), lambda: NOON)
    slots = [
        _slot(1, Fake([_item("a", 1)])),
        _slot(2, Fake(NewznabIndexerError("down"))),
        _slot(3, Fake(delay=1.0)),
    ]
    res = search_all(slots, REQ, status=status, deadline_s=0.3, per_indexer_s=0.3)
    assert [h.item.title for h in res.hits] == ["a"]
    assert [o.status for o in res.outcomes] == ["ok", "error", "timeout"]


def test_a_call_that_waited_for_its_turn_gets_its_full_time_once_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _one_call_at_a_time(monkeypatch)
    first, second = Fake([_item("a", 1)], delay=0.15), Fake([_item("b", 2)], delay=0.15)
    res = search_all([_slot(1, first), _slot(2, second)], REQ, deadline_s=1.0, per_indexer_s=0.25)
    assert [o.status for o in res.outcomes] == ["ok", "ok"]


def test_a_call_sent_late_and_cut_off_by_the_deadline_is_not_blamed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _one_call_at_a_time(monkeypatch)
    status = _status()
    first, late = Fake([_item("a", 1)], delay=0.2), Fake(delay=1.0)
    res = search_all(
        [_slot(1, first), _slot(2, late)], REQ, status=status, deadline_s=0.3, per_indexer_s=0.3
    )
    assert [o.status for o in res.outcomes] == ["ok", "skipped"]
    assert late.calls == 1
    assert status.get(2).failure_count == 0


def test_the_threads_of_a_search_end_once_its_calls_are_done() -> None:
    fakes = [Fake([_item("a", i)], delay=0.05) for i in range(3)]
    search_all([_slot(i, f) for i, f in enumerate(fakes)], REQ)
    threads = [t for f in fakes for t in f.threads]
    for t in threads:
        t.join(timeout=2)
    assert not any(t.is_alive() for t in threads)


def test_a_call_sent_late_without_waiting_itself_is_not_blamed_when_cut_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _one_call_at_a_time(monkeypatch)
    status = _status()
    for _ in range(3):
        status.record_failure(2, "timeout")
    first, backing_off, late = Fake([_item("a", 1)], delay=0.2), Fake(), Fake(delay=1.0)
    res = search_all(
        [_slot(1, first), _slot(2, backing_off), _slot(3, late)],
        REQ,
        status=status,
        deadline_s=0.3,
        per_indexer_s=0.3,
    )
    assert [o.status for o in res.outcomes] == ["ok", "skipped", "skipped"]
    assert late.calls == 1
    assert status.get(3).failure_count == 0


def test_a_limit_an_indexer_states_shares_out_its_downloads_and_never_blocks_it() -> None:
    class Stating(Fake):
        def search(self, kind: SearchKind, **kwargs: Any) -> NewznabPage:
            page = NewznabPage()
            page.grab_max = self.result
            return page

    status = _status()
    for stated in (2, None):  # silent later: the last figure stands
        search_all([_slot(1, Stating(stated))], REQ, status=status)
    status.record_grab(1)
    status.record_grab(1)

    assert status.share_taken(1, None) == 1.5
    assert status.share_taken(1, 10) == 0.3  # the limit a person set wins
    assert not status.is_blocked(1)
