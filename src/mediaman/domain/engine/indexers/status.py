"""Per-indexer health: escalating backoff, rate-limit holds and daily limits.

Adapted from Prowlarr (https://github.com/Prowlarr/Prowlarr), Copyright (c)
Team Sonarr / Prowlarr contributors, GPL-3.0: ``EscalationBackOff.cs`` (the
backoff ladder) and ``ProviderStatusServiceBase.cs`` (when a failure escalates,
when a success steps back down, the startup grace period and the minimum
back-off a rate limit imposes). Deliberate differences: the status lives behind
a small store interface (in memory here), time is injected, and daily query and
grab limits are added.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

#: Seconds an indexer is left alone at each escalation level.
BACKOFF_PERIODS = (0, 60, 5 * 60, 15 * 60, 30 * 60, 3600, 3 * 3600, 6 * 3600, 12 * 3600, 86400)

_MAX_LEVEL = len(BACKOFF_PERIODS) - 1
#: Failures this soon after start-up are held to a short back-off, as the
#: network may simply not be up yet.
_STARTUP_GRACE = timedelta(minutes=15)
_STARTUP_MAX_BACKOFF = timedelta(seconds=BACKOFF_PERIODS[2])
#: The longest a server's ``Retry-After`` can hold an indexer: the top of the ladder.
_MAX_RATE_LIMIT_HOLD = timedelta(seconds=BACKOFF_PERIODS[-1])
#: The hold for a rate limit that gave no usable time.
_DEFAULT_RATE_LIMIT_HOLD = timedelta(hours=1)
#: The downloads a day an indexer with no limit set is taken to give, only to share them out.
_UNKNOWN_GRAB_LIMIT = 100


@dataclass(frozen=True)
class IndexerStatus:
    escalation_level: int = 0
    failure_count: int = 0  # failures since the last success
    initial_failure: datetime | None = None
    most_recent_failure: datetime | None = None
    disabled_until: datetime | None = None
    last_failure_reason: str | None = None
    last_rss_at: datetime | None = None
    last_search_at: datetime | None = None
    count_day: date | None = None  # the day query_count and grab_count belong to
    query_count: int = 0
    grab_count: int = 0


class StatusStore(Protocol):
    def get(self, indexer_id: int) -> IndexerStatus | None: ...

    def put(self, indexer_id: int, status: IndexerStatus) -> None: ...


class InMemoryStatusStore:
    def __init__(self) -> None:
        self._data: dict[int, IndexerStatus] = {}

    def get(self, indexer_id: int) -> IndexerStatus | None:
        return self._data.get(indexer_id)

    def put(self, indexer_id: int, status: IndexerStatus) -> None:
        self._data[indexer_id] = status


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _hold(retry_after: float | None) -> timedelta:
    """How long a rate limit that asked for *retry_after* seconds holds an indexer."""
    if retry_after is None or retry_after <= 0:
        return _DEFAULT_RATE_LIMIT_HOLD
    if retry_after < _MAX_RATE_LIMIT_HOLD.total_seconds():
        return timedelta(seconds=retry_after)
    return _MAX_RATE_LIMIT_HOLD  # also inf and nan


class IndexerStatusService:
    def __init__(self, store: StatusStore, clock: Callable[[], datetime] = _utcnow) -> None:
        self._store = store
        self._clock = clock
        self._started = clock()
        self._lock = threading.Lock()
        # What indexers say of themselves; asked again after a restart, so not stored.
        self._stated_grab_limits: dict[int, int] = {}

    def note_stated_grab_limit(self, indexer_id: int, limit: int) -> None:
        self._stated_grab_limits[indexer_id] = limit

    def get(self, indexer_id: int) -> IndexerStatus:
        return self._store.get(indexer_id) or IndexerStatus()

    def is_blocked(
        self,
        indexer_id: int,
        *,
        query_limit: int | None = None,
        grab_limit: int | None = None,
    ) -> bool:
        """True while backing off, or once a daily limit is used up today."""
        return self._blocked(indexer_id, query_limit, grab_limit)

    def begin_query(
        self,
        indexer_id: int,
        *,
        query_limit: int | None = None,
        grab_limit: int | None = None,
    ) -> bool:
        """Count a search against today's limit, unless the indexer is blocked.

        The check and the count are one locked step, so concurrent searches cannot
        overshoot a daily limit. Returns False, counting nothing, when blocked.
        """
        with self._lock:
            if self._blocked(indexer_id, query_limit, grab_limit):
                return False
            self._count_query(indexer_id)
            return True

    def _blocked(self, indexer_id: int, query_limit: int | None, grab_limit: int | None) -> bool:
        now = self._clock()
        st = self.get(indexer_id)
        if st.disabled_until is not None and st.disabled_until > now:
            return True
        return self.used_up(indexer_id, query_limit=query_limit, grab_limit=grab_limit) is not None

    def today(self) -> date:
        """The day the counts are of."""
        return self._clock().date()

    def share_taken(self, indexer_id: int, grab_limit: int | None) -> float:
        """The part of today's downloads that would be taken after one more. Without a
        *grab_limit* it is of what the indexer states itself, which never blocks."""
        st = self._today(indexer_id, self._clock())
        limit = grab_limit or self._stated_grab_limits.get(indexer_id, _UNKNOWN_GRAB_LIMIT)
        return (st.grab_count + 1) / limit

    def used_up(
        self, indexer_id: int, *, query_limit: int | None, grab_limit: int | None
    ) -> str | None:
        """Which daily limit is used up today, "searches" or "downloads"; None for neither.
        A day is a UTC one."""
        st = self.get(indexer_id)
        if st.count_day != self._clock().date():
            return None
        if query_limit is not None and st.query_count >= query_limit:
            return "searches"
        if grab_limit is not None and st.grab_count >= grab_limit:
            return "downloads"
        return None

    def record_success(self, indexer_id: int) -> None:
        with self._lock:
            st = self.get(indexer_id)
            if st.escalation_level == 0:
                return
            self._store.put(
                indexer_id,
                replace(
                    st,
                    escalation_level=st.escalation_level - 1,
                    failure_count=0,
                    disabled_until=None,
                ),
            )

    def record_failure(
        self, indexer_id: int, reason: str, *, minimum_backoff: timedelta = timedelta(0)
    ) -> None:
        with self._lock:
            now = self._clock()
            st = self.get(indexer_id)
            level = st.escalation_level
            initial = st.initial_failure
            escalate = True
            if level == 0 or st.failure_count == 0:
                initial = now  # the first failure of this outage
            if level == 0:
                level, escalate = 1, False
            in_startup = self._started + _STARTUP_GRACE > now
            if escalate and not in_startup:
                level = min(_MAX_LEVEL, level + 1)
            while (
                level < _MAX_LEVEL and timedelta(seconds=BACKOFF_PERIODS[level]) < minimum_backoff
            ):
                level += 1
            until = now + timedelta(seconds=BACKOFF_PERIODS[level])
            if in_startup and not minimum_backoff:
                until = min(until, now + _STARTUP_MAX_BACKOFF)
            if minimum_backoff:
                until = max(until, now + minimum_backoff)
            if st.disabled_until is not None and st.disabled_until > until:
                until = st.disabled_until  # a hold already in place is never shortened
            self._store.put(
                indexer_id,
                replace(
                    st,
                    escalation_level=level,
                    failure_count=st.failure_count + 1,
                    initial_failure=initial,
                    most_recent_failure=now,
                    disabled_until=until,
                    last_failure_reason=reason,
                ),
            )

    def record_rate_limited(self, indexer_id: int, retry_after: float | None) -> None:
        """Hold the indexer for at least the server's ``retry_after``, up to 24 hours.

        An infinite or absurdly long ask is held for the 24 hours. A missing, zero or
        negative one is held for an hour, as Prowlarr does, since a server that gave no
        time is not to be asked again at once.
        """
        self.record_failure(indexer_id, "rate limited", minimum_backoff=_hold(retry_after))

    def answered(
        self, indexer_id: int, reason: str | None = None, retry_after: float | None = None
    ) -> None:
        """Count the query a check asked and keep how it went: *reason* is why it failed, as
        a search keeps it, and None for a pass, which ends every failure and rest. A check of
        an indexer already resting keeps what it said without making the rest longer, unless
        the site itself asks for longer."""
        self.record_query(indexer_id)
        if reason is None:
            self.clear(indexer_id)
            return
        limited = reason == "rate limited"
        with self._lock:
            now = self._clock()
            st = self.get(indexer_id)
            until = st.disabled_until
            resting = until is not None and until > now
            if until is not None and resting:
                if limited:
                    until = max(until, now + _hold(retry_after))
                self._store.put(
                    indexer_id,
                    replace(
                        st,
                        most_recent_failure=now,
                        last_failure_reason=reason,
                        disabled_until=until,
                    ),
                )
        if resting:
            return
        if limited:
            self.record_rate_limited(indexer_id, retry_after)
        else:
            self.record_failure(indexer_id, reason)

    def clear(self, indexer_id: int) -> None:
        """Forget every failure and rest; the day's counts stay."""
        with self._lock:
            st = self.get(indexer_id)
            self._store.put(
                indexer_id,
                replace(
                    st,
                    escalation_level=0,
                    failure_count=0,
                    initial_failure=None,
                    most_recent_failure=None,
                    disabled_until=None,
                    last_failure_reason=None,
                ),
            )

    def record_query(self, indexer_id: int) -> None:
        with self._lock:
            self._count_query(indexer_id)

    def _count_query(self, indexer_id: int) -> None:
        now = self._clock()
        st = self._today(indexer_id, now)
        self._store.put(indexer_id, replace(st, query_count=st.query_count + 1, last_search_at=now))

    def record_grab(self, indexer_id: int) -> None:
        with self._lock:
            now = self._clock()
            st = self._today(indexer_id, now)
            self._store.put(indexer_id, replace(st, grab_count=st.grab_count + 1))

    def record_rss(self, indexer_id: int) -> None:
        with self._lock:
            now = self._clock()
            self._store.put(indexer_id, replace(self.get(indexer_id), last_rss_at=now))

    def _today(self, indexer_id: int, now: datetime) -> IndexerStatus:
        st = self.get(indexer_id)
        if st.count_day != now.date():
            st = replace(st, count_day=now.date(), query_count=0, grab_count=0)
        return st
