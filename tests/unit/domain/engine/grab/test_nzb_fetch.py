"""Fetching a release's NZB: the pace per host, and what each indexer failure means."""

from __future__ import annotations

import threading
import time
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine.api import EngineUnavailable, ReleaseGone
from mediaman.domain.engine.decide.types import Candidate
from mediaman.domain.engine.grab.nzb_fetch import FETCH_BUDGET_S, HostPacer, fetch_first
from mediaman.domain.engine.indexers.newznab import (
    NewznabIndexerError,
    NewznabItem,
    NewznabNotNzbError,
    NewznabRateLimitedError,
    NewznabRedirectRefusedError,
)
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.platform.http.client import SafeHTTPRateLimited
from tests.helpers.status_store import InMemoryStatusStore

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
NZB = b"<nzb></nzb>"


class _Source:
    def __init__(self, *answers: bytes | Exception) -> None:
        self.answers = list(answers)
        self.links: list[str] = []

    def fetch_nzb(self, url: str) -> bytes:
        self.links.append(url)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _candidate(indexer_id: int, host: str = "a.example.invalid") -> Candidate:
    name = "Example.Film.2014.1080p.BluRay-GRP"
    item = NewznabItem(
        title=name,
        guid=f"guid-{indexer_id}",
        link=f"https://{host}/getnzb/{indexer_id}?apikey=k",
        size=1,
        pubdate=NOW,
        indexer_id=indexer_id,
        categories=(),
        grabs=None,
        tvdbid=None,
        imdbid=None,
        tmdbid=None,
        tvmazeid=None,
    )
    return Candidate(item=item, indexer_priority=25, parsed=parse_release(name, "movie"))


def _slots(**sources: _Source) -> dict[int, IndexerSlot]:
    ids = {"a": 1, "b": 2}
    return {
        ids[k]: IndexerSlot(id=ids[k], name=k.upper(), client=s)  # type: ignore[arg-type]
        for k, s in sources.items()
    }


class _Pacer(HostPacer):
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []
        super().__init__(clock=lambda: self.now, sleep=self.slept.append)


def _status() -> IndexerStatusService:
    return IndexerStatusService(InMemoryStatusStore(), clock=lambda: NOW)


def test_one_host_is_fetched_from_once_every_two_seconds_and_other_hosts_are_not_held() -> None:
    pacer = _Pacer()
    pacer.wait("a.example.invalid")
    pacer.wait("b.example.invalid")
    pacer.now = 0.5
    pacer.wait("a.example.invalid")
    pacer.wait("a.example.invalid")
    assert pacer.slept == [1.5, 3.5]


class _Line:
    """Fetches from one host that arrive one during another's sleep, the clock standing still
    unless a test moves it, so each one's turn is all it slept."""

    def __init__(self) -> None:
        self.now = 0.0
        self.turns: dict[str, float] = {}
        self.arriving: list[str] = []
        self.on_sleep = self._arrive
        self.pacer = HostPacer(clock=lambda: self.now, sleep=self._sleep)
        self._who = ""

    def fetch(self, *names: str) -> None:
        """A name that starts with "press" is pressed for."""
        self.pacer.wait("a.example.invalid")
        self.arriving = list(names)
        self._arrive()

    def _arrive(self) -> None:
        if not self.arriving:
            return
        before, self._who = self._who, self.arriving.pop(0)
        self.turns[self._who] = self.now
        self.pacer.wait("a.example.invalid", pressed=self._who.startswith("press"))
        self._who = before

    def _sleep(self, seconds: float) -> None:
        self.turns[self._who] += seconds
        assert self.turns[self._who] < 60, "a fetch sleeps for ever while the clock stands still"
        self.on_sleep()


def test_a_press_takes_the_next_turn_and_those_waiting_each_move_back_one() -> None:
    line = _Line()
    line.fetch("first", "second", "third", "press")
    assert line.turns == {"press": 2.0, "first": 4.0, "second": 6.0, "third": 8.0}
    assert not line.pacer._waiting


def test_presses_keep_their_own_order_ahead_of_the_automatic_ones() -> None:
    line = _Line()
    line.fetch("first", "second", "press one", "press two")
    assert line.turns == {"press one": 2.0, "press two": 4.0, "first": 6.0, "second": 8.0}


def test_a_turn_that_has_begun_is_not_taken_from_the_fetch_that_has_it() -> None:
    line = _Line()

    def arrive_as_the_first_falls_due() -> None:
        if line.now == 0.0:
            line.now = 2.0
            line._arrive()

    line.on_sleep = arrive_as_the_first_falls_due
    line.pacer.wait("a.example.invalid")
    line.arriving = ["first", "press"]
    line._arrive()
    assert line.turns == {"first": 2.0, "press": 4.0}


def test_a_fetch_that_wakes_while_a_press_is_taking_its_turn_waits_for_the_next() -> None:
    now = [0.0]
    woken = threading.Event()
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        if threading.current_thread() is automatic:
            slept.append(seconds)
            woken.wait(timeout=5)

    def clock() -> float:
        if slept and threading.current_thread() is not automatic:
            # The press has read the time and not yet moved the turn about to fall due.
            woken.set()
            automatic.join(timeout=0.1)
            return 1.9
        return now[0]

    pacer = HostPacer(clock=clock, sleep=sleep)
    pacer.wait("a.example.invalid")
    automatic = threading.Thread(target=pacer.wait, args=("a.example.invalid",))
    automatic.start()
    while not slept:
        time.sleep(0.001)
    pacer.wait("a.example.invalid", pressed=True)
    automatic.join(timeout=5)

    assert slept == [2.0, 2.0]


def test_no_two_fetches_from_one_host_share_a_turn_while_presses_come_in_across_threads() -> None:
    interval = 0.04
    pacer = HostPacer(interval)
    went: list[float] = []

    def fetch(pressed: bool) -> None:
        pacer.wait("a.example.invalid", pressed=pressed)
        went.append(time.monotonic())

    threads = [threading.Thread(target=fetch, args=(n > 3,)) for n in range(8)]
    began = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    # A busy machine only makes a fetch later, so the n-th to go is never before the n-th turn.
    assert len(went) == len(threads)
    assert all(at - began >= n * interval - 0.005 for n, at in enumerate(sorted(went)))


def test_a_fetch_a_person_waits_for_takes_its_turn_as_a_press() -> None:
    asked: list[bool] = []

    class _Asked(HostPacer):
        def wait(self, host: str, *, pressed: bool = False) -> None:
            asked.append(pressed)

    for waited_for in (False, True):
        sources = _slots(a=_Source(NZB))
        fetch_first(_candidate(1), sources, _status(), _Asked(), waited_for=waited_for)

    assert asked == [False, True]


def test_a_fallback_is_fetched_when_the_first_indexer_says_the_release_is_gone() -> None:
    first, second = _Source(NewznabIndexerError("gone", 410)), _Source(NZB)
    release = replace(_candidate(1), fallbacks=(_candidate(2),))
    fetched = fetch_first(release, _slots(a=first, b=second), _status(), _Pacer())
    assert (fetched.candidate.indexer_id, fetched.nzb) == (2, NZB)


@pytest.mark.parametrize(
    "failure",
    [
        NewznabRedirectRefusedError("elsewhere.example.invalid"),
        NewznabIndexerError("HTTP 502 from the indexer", 502),
        SafeHTTPRateLimited(429, "", "https://a.example.invalid/getnzb", 60.0),
    ],
)
def test_an_indexer_that_cannot_serve_it_now_is_unavailable_not_gone(failure: Exception) -> None:
    release = replace(_candidate(1), fallbacks=(_candidate(2),))
    sources = _slots(a=_Source(failure), b=_Source(NewznabIndexerError("no such item", 300)))
    with pytest.raises(EngineUnavailable):
        fetch_first(release, sources, _status(), _Pacer())


def test_a_refused_redirect_names_the_host_it_went_to() -> None:
    sources = _slots(a=_Source(NewznabRedirectRefusedError("elsewhere.example.invalid")))
    with pytest.raises(EngineUnavailable, match="elsewhere.example.invalid"):
        fetch_first(_candidate(1), sources, _status(), _Pacer())


def test_a_rate_limited_indexer_is_held_back_for_what_it_asked() -> None:
    status = _status()
    limited = SafeHTTPRateLimited(429, "", "https://a.example.invalid/getnzb", 600.0)
    with pytest.raises(EngineUnavailable):
        fetch_first(_candidate(1), _slots(a=_Source(limited)), status, _Pacer())
    assert status.is_blocked(1)


@pytest.mark.parametrize("code", [300, 404, 410])
def test_every_indexer_saying_gone_is_release_gone(code: int) -> None:
    release = replace(_candidate(1), fallbacks=(_candidate(2),))
    sources = _slots(
        a=_Source(NewznabIndexerError("x", code)), b=_Source(NewznabNotNzbError("not an NZB"))
    )
    with pytest.raises(ReleaseGone):
        fetch_first(release, sources, _status(), _Pacer())


def test_a_refused_redirect_holds_that_indexer_back_past_the_next_few_searches() -> None:
    now = [NOW]
    status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: now[0])
    sources = _slots(a=_Source(NewznabRedirectRefusedError("elsewhere.example.invalid")))
    with pytest.raises(EngineUnavailable):
        fetch_first(_candidate(1), sources, status, _Pacer())
    now[0] += timedelta(minutes=30)
    assert status.get(1).failure_count == 1
    assert status.is_blocked(1)


def test_no_other_copy_is_tried_once_the_fetch_has_run_out_of_time() -> None:
    now = [0.0]

    class _Hung(_Source):
        def fetch_nzb(self, url: str) -> bytes:
            now[0] += FETCH_BUDGET_S
            return super().fetch_nzb(url)

    second = _Source(NZB)
    release = replace(_candidate(1), fallbacks=(_candidate(2),))
    sources = _slots(a=_Hung(NewznabIndexerError("HTTP 504 from the indexer", 504)), b=second)
    with pytest.raises(EngineUnavailable, match="no time left"):
        fetch_first(release, sources, _status(), _Pacer(), clock=lambda: now[0])
    assert second.links == []


def _resting() -> IndexerStatusService:
    status = _status()
    status.record_rate_limited(1, None)
    return status


def test_a_release_a_person_picked_is_fetched_from_a_resting_indexer_which_goes_on_resting() -> (
    None
):
    status, source = _resting(), _Source(NZB, NZB)
    with pytest.raises(EngineUnavailable):
        fetch_first(_candidate(1), _slots(a=source), status, _Pacer())
    assert source.links == []

    fetched = fetch_first(_candidate(1), _slots(a=source), status, _Pacer(), pressed=True)

    assert fetched.nzb == NZB
    # Its searches may still be refused.
    assert status.is_blocked(1) and status.get(1).grab_count == 1


def test_a_picked_release_a_resting_indexer_refuses_is_told_and_rests_it_no_longer() -> None:
    status = _resting()
    before = status.get(1)
    refusal = NewznabRateLimitedError("request limit reached")

    with pytest.raises(EngineUnavailable, match="A did not hand over .* request limit is used up"):
        fetch_first(_candidate(1), _slots(a=_Source(refusal)), status, _Pacer(), pressed=True)

    assert status.get(1) == before


def test_a_picked_release_keeps_to_the_daily_limit_of_downloads_set_for_the_indexer() -> None:
    status, source = _status(), _Source(NZB)
    status.record_grab(1)
    slots = {1: replace(_slots(a=source)[1], daily_grab_limit=1)}

    with pytest.raises(EngineUnavailable, match="A has used up its daily limit of downloads"):
        fetch_first(_candidate(1), slots, status, _Pacer(), pressed=True)

    assert source.links == []


class _Home:
    """Indexers 1 to n, each with a copy of every post, fetched as the days go."""

    def __init__(self, *limits: int | None, levels: tuple[int, ...] = ()) -> None:
        self.now = NOW
        self.status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: self.now)
        self.slots = {
            i: IndexerSlot(
                id=i,
                name=str(i),
                client=_Source(*[NZB] * 1000),  # type: ignore[arg-type]
                priority=levels[i - 1] if levels else 25,
                daily_grab_limit=limit,
            )
            for i, limit in enumerate(limits, 1)
        }

    def fetch(self) -> int:
        first, *rest = (_candidate(i) for i in self.slots)
        release = replace(first, fallbacks=tuple(rest))
        return fetch_first(release, self.slots, self.status, _Pacer()).candidate.indexer_id


def test_indexers_on_one_level_share_a_days_downloads_evenly() -> None:
    home = _Home(None, None, None, None, None)
    assert Counter(home.fetch() for _ in range(20)) == dict.fromkeys(range(1, 6), 4)


def test_one_download_a_day_moves_on_to_the_next_indexer_each_day() -> None:
    home = _Home(None, None, None)
    served = []
    for day in range(4):
        home.now = NOW + timedelta(days=day)
        served.append(home.fetch())
    assert sorted(served[:3]) == [1, 2, 3]
    assert served[3] == served[0]


@pytest.mark.parametrize(
    ("limits", "fetches", "served"),
    [
        ((5, 500), 50, {2: 50}),
        # One with no limit set is shared with as if it gave 100 a day.
        ((5, None), 63, {1: 3, 2: 60}),
    ],
)
def test_a_small_daily_limit_is_spared_beside_a_large_one(
    limits: tuple[int | None, ...], fetches: int, served: dict[int, int]
) -> None:
    home = _Home(*limits)
    assert Counter(home.fetch() for _ in range(fetches)) == served


def test_an_indexer_on_a_higher_level_hands_over_every_time() -> None:
    home = _Home(None, None, levels=(2, 1))
    assert [home.fetch() for _ in range(3)] == [2, 2, 2]


def test_an_indexer_at_its_limit_or_resting_is_asked_after_every_other() -> None:
    home = _Home(1, None, None, levels=(1, 1, 2))
    home.status.record_grab(1)
    home.status.record_rate_limited(2, 600.0)
    release = replace(_candidate(1), fallbacks=(_candidate(2), _candidate(3)))
    fetched = fetch_first(release, home.slots, home.status, _Pacer(), pressed=True)
    assert fetched.candidate.indexer_id == 3
    assert not home.slots[2].client.links  # type: ignore[attr-defined]
