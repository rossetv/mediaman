"""Search every indexer at once and return what came back by the deadline.

A call that has not answered by then is left to finish on its own thread and its
late answer is dropped; the search never waits for it.
"""

from __future__ import annotations

import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Protocol

from mediaman.domain.engine.indexers.newznab import (
    NewznabCredentialsError,
    NewznabItem,
    NewznabUnsupportedSearchError,
    SearchKind,
)
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.platform.http.client import SafeHTTPRateLimited


class Searchable(Protocol):
    """What ``NewznabClient`` offers; anything with this method will do."""

    def search(
        self,
        kind: SearchKind,
        *,
        ids: dict[str, int | str] | None = None,
        season: int | None = None,
        episode: int | None = None,
        query: str | None = None,
        categories: list[int] | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> list[NewznabItem]: ...


@dataclass(frozen=True)
class IndexerSlot:
    """One configured indexer. A lower ``priority`` number is preferred."""

    id: int
    name: str
    client: Searchable
    priority: int = 25
    enabled: bool = True
    search_enabled: bool = True
    rss_enabled: bool = True
    daily_query_limit: int | None = None
    daily_grab_limit: int | None = None


@dataclass(frozen=True)
class SearchRequest:
    kind: SearchKind
    ids: dict[str, int | str] | None = None
    season: int | None = None
    episode: int | None = None
    query: str | None = None
    categories: list[int] | None = None
    limit: int = 100


@dataclass(frozen=True)
class SearchHit:
    item: NewznabItem
    indexer_id: int
    priority: int  # tie-break: the lower number wins


@dataclass(frozen=True)
class IndexerOutcome:
    indexer_id: int
    name: str
    #: ok, skipped, timeout, rate_limited, credentials or error
    status: str
    elapsed_s: float = 0.0
    count: int = 0
    retry_after: float | None = None
    error: str | None = None  # a reason for skipped and error; never holds the api key


@dataclass(frozen=True)
class SearchResult:
    hits: list[SearchHit] = field(default_factory=list)
    outcomes: list[IndexerOutcome] = field(default_factory=list)


def _skip_reason(slot: IndexerSlot, status: IndexerStatusService | None) -> str | None:
    """Why the slot is not searched, counting the search against its daily limit if it is."""
    if not slot.enabled:
        return "disabled"
    if not slot.search_enabled:
        return "search disabled"
    if status is not None and not status.begin_query(
        slot.id, query_limit=slot.daily_query_limit, grab_limit=slot.daily_grab_limit
    ):
        return "backing off or over a daily limit"
    return None


def _call(slot: IndexerSlot, request: SearchRequest) -> list[NewznabItem]:
    return slot.client.search(
        request.kind,
        ids=request.ids,
        season=request.season,
        episode=request.episode,
        query=request.query,
        categories=request.categories,
        limit=request.limit,
    )


def search_all(
    indexers: list[IndexerSlot],
    request: SearchRequest,
    *,
    status: IndexerStatusService | None = None,
    deadline_s: float = 10.0,
    per_indexer_s: float = 8.0,
) -> SearchResult:
    """Run the search on every usable indexer at once.

    All calls start together, so the shorter of ``deadline_s`` and
    ``per_indexer_s`` is the longest this waits. With ``status`` given, blocked
    indexers are skipped and each outcome is recorded against it.
    """
    outcomes: dict[int, IndexerOutcome] = {}
    runnable: list[IndexerSlot] = []
    for slot in indexers:
        reason = _skip_reason(slot, status)
        if reason is None:
            runnable.append(slot)
        else:
            outcomes[slot.id] = IndexerOutcome(slot.id, slot.name, "skipped", error=reason)

    hits: dict[int, list[SearchHit]] = {}
    if runnable:
        started = time.monotonic()
        pool = ThreadPoolExecutor(max_workers=len(runnable), thread_name_prefix="indexer-search")
        try:
            futures: dict[Future[tuple[list[NewznabItem], float]], IndexerSlot] = {}
            for slot in runnable:
                futures[pool.submit(_timed, slot, request)] = slot
            done, _ = wait(futures, timeout=min(deadline_s, per_indexer_s))
            for fut, slot in futures.items():
                if fut in done:
                    outcomes[slot.id] = _settle(slot, fut, hits, status)
                else:
                    waited = time.monotonic() - started
                    outcomes[slot.id] = IndexerOutcome(
                        slot.id, slot.name, "timeout", elapsed_s=waited
                    )
                    if status is not None:
                        status.record_failure(slot.id, "timeout")
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    return SearchResult(
        hits=[h for slot in runnable for h in hits.get(slot.id, [])],
        outcomes=[outcomes[s.id] for s in indexers],
    )


def _timed(slot: IndexerSlot, request: SearchRequest) -> tuple[list[NewznabItem], float]:
    t0 = time.monotonic()
    items = _call(slot, request)
    return items, time.monotonic() - t0


def _settle(
    slot: IndexerSlot,
    fut: Future[tuple[list[NewznabItem], float]],
    hits: dict[int, list[SearchHit]],
    status: IndexerStatusService | None,
) -> IndexerOutcome:
    try:
        items, elapsed = fut.result()
    except SafeHTTPRateLimited as exc:
        if status is not None:
            status.record_rate_limited(slot.id, exc.retry_after)
        return IndexerOutcome(
            slot.id, slot.name, "rate_limited", retry_after=exc.retry_after, error="rate limited"
        )
    except NewznabUnsupportedSearchError:
        # The indexer cannot run this search at all; that is no fault of its own.
        return IndexerOutcome(
            slot.id, slot.name, "skipped", error="search not supported by this indexer"
        )
    except NewznabCredentialsError as exc:
        if status is not None:
            status.record_failure(slot.id, "credentials refused")
        return IndexerOutcome(slot.id, slot.name, "credentials", error=str(exc)[:200])
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"[:200]
        if status is not None:
            status.record_failure(slot.id, reason)
        return IndexerOutcome(slot.id, slot.name, "error", error=reason)
    if status is not None:
        status.record_success(slot.id)
    hits[slot.id] = [SearchHit(item, slot.id, slot.priority) for item in items]
    return IndexerOutcome(slot.id, slot.name, "ok", elapsed_s=elapsed, count=len(items))
