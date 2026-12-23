"""Fetching a release's NZB: the pace per host, and what each indexer failure means."""

from __future__ import annotations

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
from mediaman.domain.engine.indexers.status import IndexerStatusService, InMemoryStatusStore
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.platform.http.client import SafeHTTPRateLimited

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
