"""Search every indexer at once and return what came back by the deadline.

The calls of every search share one pool of threads. A call that has not answered by the
deadline is left to finish on its thread and its late answer is dropped; the search never
waits for it. One still waiting for a thread then is not sent at all.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Protocol

from mediaman.domain.engine.indexers.newznab import (
    NewznabCredentialsError,
    NewznabItem,
    NewznabRateLimitedError,
    NewznabUnsupportedSearchError,
    SearchKind,
)
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.platform.http.client import SafeHTTPRateLimited, scrub_urls

logger = logging.getLogger(__name__)

#: Threads the calls of all searches share. Searches run side by side, each sending its
#: queries all at once to every indexer, so this is more than one query's calls need.
SEARCH_WORKERS = 16

_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()


def _shared_pool() -> ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(SEARCH_WORKERS, thread_name_prefix="indexer-search")
        return _pool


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
        timeout: float | None = None,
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


def _guarded[T](fn: Callable[..., T], default: T, *args: object, **kwargs: object) -> T:
    """Call a status-store method; if the store fails, log it and return *default*, so one
    broken store does not cost every indexer's results."""
    try:
        return fn(*args, **kwargs)
    except Exception:
        logger.warning("indexer status store failed in %s", fn.__name__, exc_info=True)
        return default


def _skip_reason(slot: IndexerSlot, status: IndexerStatusService | None) -> str | None:
    """Why the slot is not searched, counting the search against its daily limit if it is."""
    if not slot.enabled:
        return "disabled"
    if not slot.search_enabled:
        return "search disabled"
    # With the store unreadable, search rather than skip every indexer.
    if status is not None and not _guarded(
        status.begin_query,
        True,
        slot.id,
        query_limit=slot.daily_query_limit,
        grab_limit=slot.daily_grab_limit,
    ):
        return "backing off or over a daily limit"
    return None


def _call(
    slot: IndexerSlot, request: SearchRequest, timeout: float | None = None
) -> list[NewznabItem]:
    return slot.client.search(
        request.kind,
        ids=request.ids,
        season=request.season,
        episode=request.episode,
        query=request.query,
        categories=request.categories,
        limit=request.limit,
        timeout=timeout,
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
    ``per_indexer_s`` is also given to each call as its HTTP timeout, which limits each wait
    for bytes, not the whole call: a server that keeps dripping can still hold its thread.
    A failing status store is logged and the search carries on.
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
        pool = _shared_pool()
        futures: dict[Future[tuple[list[NewznabItem], float]], IndexerSlot] = {}
        try:
            for slot in runnable:
                futures[pool.submit(_timed, slot, request, per_indexer_s)] = slot
            done, _ = wait(futures, timeout=min(deadline_s, per_indexer_s))
        finally:
            for fut in futures:
                fut.cancel()
        for fut, slot in futures.items():
            if fut in done:
                outcomes[slot.id] = _settle(slot, fut, hits, status)
                continue
            waited = time.monotonic() - started
            if fut.cancelled():
                # Never sent, so neither an answer nor a failure of the indexer's.
                outcomes[slot.id] = IndexerOutcome(
                    slot.id, slot.name, "skipped", error="not sent before the deadline"
                )
                continue
            outcomes[slot.id] = IndexerOutcome(slot.id, slot.name, "timeout", elapsed_s=waited)
            if status is not None:
                _guarded(status.record_failure, None, slot.id, "timeout")

    return SearchResult(
        hits=[h for slot in runnable for h in hits.get(slot.id, [])],
        outcomes=[outcomes[s.id] for s in indexers],
    )


def _timed(
    slot: IndexerSlot, request: SearchRequest, timeout: float
) -> tuple[list[NewznabItem], float]:
    t0 = time.monotonic()
    items = _call(slot, request, timeout)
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
            _guarded(status.record_rate_limited, None, slot.id, exc.retry_after)
        return IndexerOutcome(
            slot.id, slot.name, "rate_limited", retry_after=exc.retry_after, error="rate limited"
        )
    except NewznabRateLimitedError:
        if status is not None:
            _guarded(status.record_rate_limited, None, slot.id, None)
        return IndexerOutcome(slot.id, slot.name, "rate_limited", error="request limit reached")
    except NewznabUnsupportedSearchError:
        # The indexer cannot run this search at all; that is no fault of its own.
        return IndexerOutcome(
            slot.id, slot.name, "skipped", error="search not supported by this indexer"
        )
    except NewznabCredentialsError as exc:
        if status is not None:
            _guarded(status.record_failure, None, slot.id, "credentials refused")
        return IndexerOutcome(slot.id, slot.name, "credentials", error=scrub_urls(str(exc))[:200])
    except Exception as exc:
        reason = scrub_urls(f"{type(exc).__name__}: {exc}")[:200]
        if status is not None:
            _guarded(status.record_failure, None, slot.id, reason)
        return IndexerOutcome(slot.id, slot.name, "error", error=reason)
    if status is not None:
        _guarded(status.record_success, None, slot.id)
    hits[slot.id] = [SearchHit(item, slot.id, slot.priority) for item in items]
    return IndexerOutcome(slot.id, slot.name, "ok", elapsed_s=elapsed, count=len(items))
