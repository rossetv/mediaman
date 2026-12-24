"""Fetch a release's NZB from its indexer, or from the same post on another indexer.

A download link carries the indexer's api key, so nothing here logs a link or puts one in
a message: only the indexer's name and the link's host.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from itertools import groupby
from typing import Protocol, cast, runtime_checkable
from urllib.parse import urlsplit

from mediaman.domain.engine.api import DAILY_LIMIT, EngineUnavailable, PickNotServed, ReleaseGone
from mediaman.domain.engine.decide.types import Candidate
from mediaman.domain.engine.indexers.newznab import (
    NewznabError,
    NewznabIndexerError,
    NewznabNotNzbError,
    NewznabRateLimitedError,
    NewznabRedirectRefusedError,
    plain_failure,
)
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.platform.http.client import SafeHTTPRateLimited, scrub_urls

logger = logging.getLogger(__name__)

#: Seconds between two fetches from one host.
FETCH_INTERVAL_S = 2.0
#: No other copy of a release is tried once this long has gone on fetching it.
FETCH_BUDGET_S = 4.0
#: An indexer whose link redirects off its own domain is held back this long: its other links
#: most likely do the same, and a shorter hold is cleared by its next good search.
REDIRECT_HOLD = timedelta(hours=1)
#: Answers that say the indexer no longer has the release; 300 is Newznab's "no such item".
_GONE_CODES = frozenset({300, 404, 410})


@runtime_checkable
class NzbSource(Protocol):
    def fetch_nzb(self, url: str) -> bytes: ...


class HostPacer:
    """At most one fetch per host every *interval* seconds, across threads."""

    def __init__(
        self,
        interval: float = FETCH_INTERVAL_S,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._interval = interval
        self._clock = clock
        self._sleep = sleep
        self._next: dict[str, float] = {}
        #: The turns of the automatic fetches still waiting, earliest first, for a press to move.
        self._waiting: dict[str, list[list[float]]] = {}
        self._lock = threading.Lock()

    def wait(self, host: str, *, pressed: bool = False) -> None:
        """Return when *host* may be fetched from. A fetch a person *pressed* for takes the
        next turn not yet begun, and each automatic one still waiting moves back by one."""
        with self._lock:
            now = self._clock()
            last = max(now, self._next.get(host, now))
            self._next[host] = last + self._interval
            waiting = self._waiting.get(host, [])
            ahead = [other for other in waiting if other[0] > now] if pressed else []
            mine = [ahead[0][0] if ahead else last]
            for other in ahead:
                other[0] += self._interval
            queued = not pressed and last > now
            if queued:
                self._waiting.setdefault(host, []).append(mine)

        def leave() -> None:
            """Take *mine* off the waiting list; the caller holds the lock."""
            nonlocal queued
            if queued:
                queued = False
                self._waiting[host].remove(mine)
                if not self._waiting[host]:
                    del self._waiting[host]

        slept_to = now
        try:
            while True:
                # Read and leave in one locked step: a press half way through moving it is
                # waited out, and none can move a turn that has been gone by.
                with self._lock:
                    turn = mine[0]
                    # Against what was slept to, not the clock, which a test may hold still.
                    if turn <= slept_to:
                        leave()
                        return
                self._sleep(turn - slept_to)
                slept_to = turn
        finally:
            with self._lock:
                leave()


@dataclass(frozen=True)
class Fetched:
    #: The copy that was fetched: the release itself or one of its fallbacks.
    candidate: Candidate
    nzb: bytes = field(repr=False)


def fetch_first(
    candidate: Candidate,
    indexers: Mapping[int, IndexerSlot],
    status: IndexerStatusService,
    pacer: HostPacer,
    *,
    clock: Callable[[], float] = time.monotonic,
    on_gone: Callable[[Candidate], object] = lambda _copy: None,
    pressed: bool = False,
    waited_for: bool = False,
) -> Fetched:
    """The NZB of the first copy of *candidate*, itself or a fallback, that serves one, the
    copies taken as ``_in_turn`` puts them.

    The indexer that serves it has the grab counted against its daily limit. Raises
    ``ReleaseGone`` when every indexer said the release is gone or is no longer
    configured, and ``EngineUnavailable`` when any could not be asked or did not answer,
    or ``FETCH_BUDGET_S`` ran out before the copies left were tried. *on_gone* is told of each
    copy whose indexer said it no longer has it, however the fetch ends.

    A release a person *pressed* for is asked for from an indexer that is backing off too, whose rest
    neither ends nor grows by the answer; what keeps it from them is told as ``PickNotServed``.
    One *waited_for* by a person goes ahead of the automatic fetches waiting for the same host.
    """
    gone: list[str] = []
    unavailable: list[str] = []
    ends = clock() + FETCH_BUDGET_S
    for n, copy in enumerate(_in_turn((candidate, *candidate.fallbacks), indexers, status)):
        if n and clock() >= ends:
            unavailable.append(f"no time left to try {len(candidate.fallbacks) + 1 - n} more")
            break
        slot = _slot(copy.indexer_id, indexers)
        if slot is None:
            gone.append(f"indexer {copy.indexer_id} is not configured")
            continue
        resting = _blocked(slot, status)
        if resting and pressed and _over_limit(slot, status):
            unavailable.append(DAILY_LIMIT.format(name=slot.name, what="downloads"))
            continue
        if resting and not pressed:
            unavailable.append(f"{slot.name} is backing off or over its daily grab limit")
            continue
        host = _host(copy.item.link)
        pacer.wait(host, pressed=waited_for)
        try:
            nzb = cast(NzbSource, slot.client).fetch_nzb(copy.item.link)
        except (NewznabError, SafeHTTPRateLimited) as exc:
            is_gone, why = _failure(exc, slot, None if resting else status)
            said = f"{slot.name}: {why}"
            if pressed and not is_gone:
                said = f"{slot.name} did not hand over that copy: {plain_failure(why.removeprefix('failed: '))}."
            (gone if is_gone else unavailable).append(said)
            # A page that is not an NZB may be a passing fault of the indexer's: only its own
            # word that the release is not there is one to remember.
            if is_gone and isinstance(exc, NewznabIndexerError):
                on_gone(copy)
            logger.info("no NZB of %s from %s (%s): %s", copy.name, slot.name, host, why)
            continue
        if not resting:
            status.record_success(slot.id)
        status.record_grab(slot.id)
        logger.info("fetched the NZB of %s from %s (%s)", copy.name, slot.name, host)
        return Fetched(copy, nzb)
    if unavailable and pressed:
        raise PickNotServed(" ".join(unavailable))
    if unavailable:
        raise EngineUnavailable("; ".join(unavailable + gone))
    raise ReleaseGone("; ".join(gone))


def _in_turn(
    copies: tuple[Candidate, ...],
    indexers: Mapping[int, IndexerSlot],
    status: IndexerStatusService,
) -> list[Candidate]:
    """The copies of one post in the order to ask for them: a resting or used-up indexer's
    last, then by priority, then by the smallest share of its day taken, and among those still
    level a turn that moves on each day."""
    if len(copies) < 2:
        return list(copies)

    def standing(copy: Candidate) -> tuple[bool, int, float]:
        slot = _slot(copy.indexer_id, indexers)
        if slot is None:
            return True, 0, 0.0
        share = status.share_taken(slot.id, slot.daily_grab_limit)
        return _blocked(slot, status), slot.priority, share

    day = status.today().toordinal()
    ranked = sorted(((standing(c), c) for c in copies), key=lambda r: (r[0], r[1].indexer_id))
    ordered: list[Candidate] = []
    for _, level in groupby(ranked, key=lambda r: r[0]):
        tied = [copy for _, copy in level]
        turn = day % len(tied)
        ordered += tied[turn:] + tied[:turn]
    return ordered


def blocked_everywhere(
    candidate: Candidate, indexers: Mapping[int, IndexerSlot], status: IndexerStatusService
) -> bool:
    """Whether every configured indexer that offers *candidate* is backing off or over its
    daily grab limit, so a fetch now cannot succeed."""
    offered = [c.indexer_id for c in (candidate, *candidate.fallbacks)]
    configured = any(_slot(indexer_id, indexers) for indexer_id in offered)
    return configured and none_may_serve(offered, indexers, status)


def none_may_serve(
    offered: Iterable[int], indexers: Mapping[int, IndexerSlot], status: IndexerStatusService
) -> bool:
    """Whether each of the indexers *offered* is backing off, over its daily grab limit, switched
    off or no longer configured."""
    slots = [s for indexer_id in offered if (s := _slot(indexer_id, indexers))]
    return all(_blocked(s, status) for s in slots)


def _slot(indexer_id: int, indexers: Mapping[int, IndexerSlot]) -> IndexerSlot | None:
    slot = indexers.get(indexer_id)
    if slot is None or not slot.enabled or not isinstance(slot.client, NzbSource):
        return None
    return slot


def _blocked(slot: IndexerSlot, status: IndexerStatusService) -> bool:
    return status.is_blocked(slot.id, grab_limit=slot.daily_grab_limit)


def _over_limit(slot: IndexerSlot, status: IndexerStatusService) -> bool:
    return bool(status.used_up(slot.id, query_limit=None, grab_limit=slot.daily_grab_limit))


def _failure(
    exc: NewznabError | SafeHTTPRateLimited, slot: IndexerSlot, status: IndexerStatusService | None
) -> tuple[bool, str]:
    """Whether the failure says the release is gone, and why, in words that hold no link. It is
    held against the indexer in *status*, where given."""
    if isinstance(exc, NewznabRedirectRefusedError):
        why = f"redirected to {exc.host or 'no host'}, outside its own domain"
        if status is not None:
            status.record_failure(slot.id, f"NZB fetch {why}", minimum_backoff=REDIRECT_HOLD)
        return False, why
    if isinstance(exc, SafeHTTPRateLimited):
        if status is not None:
            status.record_rate_limited(slot.id, exc.retry_after)
        return False, "rate limited"
    if isinstance(exc, NewznabRateLimitedError):
        if status is not None:
            status.record_rate_limited(slot.id, None)
        return False, "request limit reached"
    if isinstance(exc, NewznabNotNzbError):
        return True, "it did not serve an NZB"
    if isinstance(exc, NewznabIndexerError) and exc.code in _GONE_CODES:
        return True, f"the release is gone ({exc.code})"
    why = f"failed: {scrub_urls(str(exc))[:200]}"
    if status is not None:
        status.record_failure(slot.id, f"NZB fetch {why}")
    return False, why


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
