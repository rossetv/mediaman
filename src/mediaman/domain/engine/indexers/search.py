"""Search every indexer at once and return what came back by the deadline.

Each search gives every call a thread of its own, made as the call is sent and gone once it
ends, and at most ``MAX_CALLS`` calls of all searches run at once. A call's own time starts
when it is sent. A call still running when the search ends is left to finish on its thread and
its late answer is dropped; the search never waits for it. One still waiting for its turn then
is not sent at all. A search told what is enough may end before every call has had its time.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, wait
from dataclasses import dataclass, field
from typing import Protocol

from mediaman.domain.engine.daemon_pool import DaemonPool
from mediaman.domain.engine.indexers.newznab import (
    NewznabCredentialsError,
    NewznabItem,
    NewznabPage,
    NewznabRateLimitedError,
    NewznabUnsupportedSearchError,
    SearchKind,
)
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.platform.http.client import SafeHTTPRateLimited, scrub_urls

logger = logging.getLogger(__name__)

#: Indexer calls running at once, across every search; past it a call waits for its turn.
#: Enough for a search of a dozen queries on five indexers to send all of its calls at once.
MAX_CALLS = 64

_calls = threading.BoundedSemaphore(MAX_CALLS)

#: The reason of a call skipped because it was not sent by the deadline.
UNSENT = "not sent before the deadline"
#: The reason of a call skipped because ``may_send`` refused it.
REFUSED = "backing off or over a daily limit"
#: The reason of a call still unanswered when what was heard was enough: no fault of the indexer's.
NOT_WAITED = "not waited for"
#: How long a search told what is enough waits for every answer before it asks that.
SOON_S = 1.5


class Searchable(Protocol):
    """What ``NewznabClient`` offers; anything with this method will do."""

    def search(
        self,
        kind: SearchKind,
        *,
        ids: dict[str, int | str] | None = None,
        season: int | None = None,
        episode: int | str | None = None,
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
    #: The season and number; for a show posted by date, the year and the day ("12/01").
    season: int | None = None
    episode: int | str | None = None
    query: str | None = None
    categories: list[int] | None = None
    limit: int = 100
    offset: int = 0

    @property
    def way(self) -> str:
        """What is asked, whichever page of it: the same for every search that asks it again."""
        ids = sorted((self.ids or {}).items())
        return json.dumps([self.kind.value, ids, self.season, self.episode, self.query])

    @classmethod
    def asking(cls, way: str) -> SearchRequest:
        """The request whose ``way`` this is, for its first page."""
        kind, ids, season, episode, query = json.loads(way)
        return cls(SearchKind(kind), dict(ids) or None, season, episode, query)


#: A query, and the indexer it is for.
type SearchCall = tuple[SearchRequest, IndexerSlot]


@dataclass(frozen=True)
class SearchHit:
    item: NewznabItem
    indexer_id: int
    priority: int  # tie-break: the lower number wins
    #: ``SearchRequest.way`` of the query that brought it.
    way: str = ""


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
    #: Where the query's next page starts; None when this one was the last.
    next_offset: int | None = None
    #: Whether the indexer was asked by one of the title's ids, not by its name.
    by_id: bool = False
    #: ``SearchRequest.way`` of the query, where it was answered.
    way: str = ""
    #: It says there are posts there and gives none: that tells nothing.
    hollow: bool = False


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


def _skip_reason(slot: IndexerSlot) -> str | None:
    if not slot.enabled:
        return "disabled"
    if not slot.search_enabled:
        return "search disabled"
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
        offset=request.offset,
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
    """Run the search on every usable indexer at once; see ``search_many``.

    With ``status`` given, an indexer backing off or over its daily limit is skipped, each
    call sent is counted against that limit, and each outcome is recorded against it. A
    failing status store is logged and the search carries on.
    """

    def may_send(slot: IndexerSlot) -> bool:
        # With the store unreadable, search rather than skip every indexer.
        return status is None or _guarded(
            status.begin_query,
            True,
            slot.id,
            query_limit=slot.daily_query_limit,
            grab_limit=slot.daily_grab_limit,
        )

    return search_many(
        indexers,
        [request],
        may_send=may_send,
        status=status,
        deadline_s=deadline_s,
        per_indexer_s=per_indexer_s,
    )


def search_many(
    indexers: list[IndexerSlot],
    requests: list[SearchRequest],
    *,
    may_send: Callable[[IndexerSlot], bool],
    status: IndexerStatusService | None = None,
    deadline_s: float,
    per_indexer_s: float,
) -> SearchResult:
    """Run every request on every enabled indexer, the earlier requests first; see
    ``search_calls``. Outcomes come request by request, each in the order of ``indexers``."""
    return search_calls(
        [(request, slot) for request in requests for slot in indexers],
        may_send=may_send,
        status=status,
        deadline_s=deadline_s,
        per_indexer_s=per_indexer_s,
    )


def search_calls(
    calls: Sequence[SearchCall],
    *,
    may_send: Callable[[IndexerSlot], bool],
    status: IndexerStatusService | None = None,
    deadline_s: float,
    per_indexer_s: float,
    enough: Callable[[list[SearchHit], list[IndexerSlot]], bool] | None = None,
    late_answer: Callable[[list[SearchHit]], None] | None = None,
) -> SearchResult:
    """Run every call on an enabled indexer, all sent at once while ``MAX_CALLS`` allows.

    ``may_send`` is asked just before each call is sent; a call it refuses is skipped. Each
    call has ``per_indexer_s`` from when it is sent, also given to it as its HTTP timeout,
    which limits each wait for bytes, not the whole call: a server that keeps dripping can
    still hold its thread. The search returns once every call has answered or had its time,
    and by ``deadline_s`` at the latest; a call not sent by then is skipped. With ``status``
    given, each outcome is recorded against it. Outcomes come in the order of *calls*.

    With ``enough`` given it is asked, after ``SOON_S`` and then at each later answer, whether
    what was heard will do, with the indexers still silent; where it says so the rest are skipped,
    and ``late_answer`` is given what each of them brings after all, on its own thread.
    """
    started = time.monotonic()
    ends = started + deadline_s
    outcomes: dict[int, IndexerOutcome] = {}
    hits: dict[int, list[SearchHit]] = {}
    futures: dict[Future[tuple[list[NewznabItem], float]], tuple[int, float, bool]] = {}
    calls_cap = _calls
    # Once one call has waited its turn, every call after it is sent late.
    late = False
    # A thread per call, so a call submitted is a call sent; daemons, so a call still waiting
    # on an indexer never holds the process at exit.
    pool = DaemonPool(min(len(calls), MAX_CALLS) or 1, "indexer-search")
    try:
        for n, (request, slot) in enumerate(calls):
            reason = _skip_reason(slot)
            if reason is not None:
                outcomes[n] = IndexerOutcome(slot.id, slot.name, "skipped", error=reason)
                continue
            left = ends - time.monotonic()
            if not (left > 0 and not late and calls_cap.acquire(blocking=False)):
                if left <= 0 or not calls_cap.acquire(timeout=left):
                    # Never sent, so neither an answer nor a failure of the indexer's.
                    outcomes[n] = IndexerOutcome(slot.id, slot.name, "skipped", error=UNSENT)
                    continue
                late = True
            if not may_send(slot):
                calls_cap.release()
                outcomes[n] = IndexerOutcome(slot.id, slot.name, "skipped", error=REFUSED)
                continue
            sent = time.monotonic()
            future = pool.submit(_timed, slot, request, per_indexer_s)
            future.add_done_callback(lambda _future: calls_cap.release())
            futures[future] = (n, sent, late)
        last_sent = max((sent for _, sent, _ in futures.values()), default=started)
        cut = min(ends, last_sent + per_indexer_s)
        first = cut if enough is None else min(cut, started + SOON_S)
        done, pending = wait(futures, timeout=max(0.0, first - time.monotonic()))
        cut_short = False
        while enough is not None and pending and (left := cut - time.monotonic()) > 0:
            silent = [calls[futures[f][0]][1] for f in pending]
            if cut_short := enough(_heard(calls, futures, done), silent):
                break
            answered, pending = wait(pending, timeout=left, return_when=FIRST_COMPLETED)
            done |= answered
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    stopped = time.monotonic()
    for future, (n, sent, late) in futures.items():
        slot = calls[n][1]
        if future in done:
            outcomes[n] = _settle(slot, future, hits, n, calls[n][0], status)
        elif cut_short:
            outcomes[n] = IndexerOutcome(slot.id, slot.name, "skipped", error=NOT_WAITED)
            if late_answer is not None:
                future.add_done_callback(lambda f: late_answer(_heard(calls, futures, {f})))
        elif late and cut - sent < per_indexer_s:
            # Sent late, after waiting its turn, and cut off before its own time was up.
            outcomes[n] = IndexerOutcome(
                slot.id, slot.name, "skipped", error="cut off by the search's deadline"
            )
        else:
            outcomes[n] = IndexerOutcome(slot.id, slot.name, "timeout", elapsed_s=stopped - sent)
            if status is not None:
                _guarded(status.record_failure, None, slot.id, "timeout")

    return SearchResult(
        hits=[h for n in range(len(calls)) for h in hits.get(n, [])],
        outcomes=[outcomes[n] for n in range(len(calls))],
    )


def _heard(
    calls: Sequence[SearchCall],
    futures: dict[Future[tuple[list[NewznabItem], float]], tuple[int, float, bool]],
    done: set[Future[tuple[list[NewznabItem], float]]],
) -> list[SearchHit]:
    """What the calls of *done* that did not fail brought, in the order of *calls*."""
    return [
        SearchHit(item, slot.id, slot.priority, request.way)
        for future in sorted(done, key=lambda f: futures[f][0])
        if future.exception() is None
        for request, slot in [calls[futures[future][0]]]
        for item in future.result()[0]
    ]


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
    call: int,
    request: SearchRequest,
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
    hits[call] = [SearchHit(item, slot.id, slot.priority, request.way) for item in items]
    if isinstance(items, NewznabPage):
        next_offset, by_id, hollow = items.next_offset, items.by_id, items.hollow
        if status is not None and items.grab_max is not None:
            _guarded(status.note_stated_grab_limit, None, slot.id, items.grab_max)
    else:
        hollow = False
        full = len(items) >= request.limit
        next_offset, by_id = request.offset + len(items) if full else None, bool(request.ids)
    return IndexerOutcome(
        slot.id,
        slot.name,
        "ok",
        elapsed_s=elapsed,
        count=len(items),
        next_offset=next_offset,
        by_id=by_id,
        way=request.way,
        hollow=hollow,
    )
