"""Sliding-window rate limiter.

Canonical home is ``mediaman.platform.rate_limit``.

``RateLimiter`` counts tries per key in a short window, with an optional
rolling 24h cap. ``key="ip"`` (the default) folds an address into its
network (IPv4 /24, IPv6 /64); ``key="actor"`` counts the key as given,
such as a username.

Test-support globals
--------------------
``_LIMITER_REGISTRY`` is a ``weakref.WeakSet`` that every ``RateLimiter``
instance self-registers with at construction time.  ``reset_all_limiters``
calls ``.reset()`` on every live instance so test fixtures can guarantee a
clean slate in one call, regardless of how many module-level limiters
exist.  The registry has no effect on production behaviour — it does not
hold a strong reference, so limiters are garbage-collected as normal.
"""

from __future__ import annotations

import collections
import ipaddress
import math
import threading
import time
import weakref
from typing import Literal

from mediaman.platform.rate_limit.ip_resolver import unmap_ipv4

# Cap the per-key dict to prevent unbounded memory growth under
# a distributed attack. Oldest entries are evicted when the cap is hit.
# Tuned for a small/medium-sized self-hosted deployment: 10k unique
# /24 buckets is roughly 10k legitimate end-user subnets, well above any
# realistic concurrent load. Above this we aggressively evict the
# least-recently-used bucket. Move to a setting if larger deployments
# materialise — for now this is a safety net, not a tunable.
_MAX_BUCKETS = 10_000

# WeakSet so the registry never keeps a limiter alive beyond its natural
# lifetime.  Populated by RateLimiter.__init__.
_LIMITER_REGISTRY: weakref.WeakSet[RateLimiter] = weakref.WeakSet()


def reset_all_limiters() -> None:
    """Call ``.reset()`` on every live ``RateLimiter``.

    Intended for test fixtures only — call this (e.g. via an autouse fixture
    in ``conftest.py``) to guarantee that no rate-limit state leaks between
    tests, regardless of which module-level limiters exist.  Safe to call at
    any time; has no effect on production behaviour.
    """
    for limiter in list(_LIMITER_REGISTRY):
        limiter.reset()


# Length of the rolling window used by the daily cap: 24 hours, in seconds.
_ONE_DAY_SECONDS = 86_400.0


def _bucket_key(ip: str) -> str:
    """Collapse an IP into a network-prefix bucket key (IPv4 /24, IPv6 /64)."""
    try:
        addr = unmap_ipv4(ipaddress.ip_address(ip))
    except ValueError:
        return ip
    if isinstance(addr, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{addr}/64", strict=False).network_address) + "/64"
    return str(ipaddress.ip_network(f"{addr}/24", strict=False).network_address) + "/24"


class RateLimiter:
    """Thread-safe in-memory sliding-window rate limiter.

    Eviction is O(1) per call: buckets are stored in an
    ``collections.OrderedDict`` ordered by most-recent access, and
    the least-recently-used bucket is popped when the cap is hit.

    Sliding 24h window
    ------------------
    With ``max_per_day > 0`` the daily cap is a *sliding* 24h window
    (timestamps of every counted try within the last 24h are retained,
    and anything older is dropped). A calendar-day cap would let a key
    spend its budget twice across midnight. Memory is
    ``O(max_per_day)`` per key.
    """

    _PRUNE_EVERY = 256

    def __init__(
        self,
        max_attempts: int = 5,
        window_seconds: float = 60,
        *,
        max_per_day: int = 0,
        key: Literal["ip", "actor"] = "ip",
    ):
        self._max_attempts = max_attempts
        self._window = window_seconds
        self._max_per_day = max_per_day
        self._by_network = key == "ip"
        # OrderedDict so we can move buckets to the end on access and
        # popitem(last=False) to evict the least-recently-used in O(1).
        self._attempts: collections.OrderedDict[str, list[float]] = collections.OrderedDict()
        # Only populated when ``max_per_day > 0``; a deque so old entries
        # pop from the left in O(1).
        self._daily: dict[str, collections.deque[float]] = {}
        self._lock = threading.Lock()
        self._calls_since_prune = 0
        _LIMITER_REGISTRY.add(self)

    @property
    def max_attempts(self) -> int:
        """How many tries one key may make in a window."""
        return self._max_attempts

    def _bucket(self, key: str) -> str:
        return _bucket_key(key) if self._by_network else key

    def check(self, key: str) -> bool:
        return self.reserve(key) is not None

    def reserve(self, key: str) -> float | None:
        """Count one try for *key*; the time it is counted at, or None over a limit."""
        bucket = self._bucket(key)
        now = time.monotonic()
        with self._lock:
            self._maybe_prune(now)
            if self._max_per_day > 0:
                day_log = self._daily.get(bucket)
                if day_log is not None:
                    cutoff = now - _ONE_DAY_SECONDS
                    while day_log and day_log[0] < cutoff:
                        day_log.popleft()
                if day_log and len(day_log) >= self._max_per_day:
                    return None

            attempts = [t for t in self._attempts.get(bucket, []) if now - t < self._window]
            if len(attempts) >= self._max_attempts:
                self._attempts[bucket] = attempts
                self._attempts.move_to_end(bucket)
                return None
            # Evict before inserting so ``_attempts`` never exceeds
            # ``_MAX_BUCKETS`` — the cap is inclusive, not a soft limit.
            if bucket not in self._attempts and len(self._attempts) >= _MAX_BUCKETS:
                self._attempts.popitem(last=False)
            attempts.append(now)
            self._attempts[bucket] = attempts
            self._attempts.move_to_end(bucket)
            if self._max_per_day > 0:
                self._daily.setdefault(bucket, collections.deque()).append(now)
            return now

    def release(self, key: str, reserved_at: float) -> None:
        """Take back the one try counted by `reserve`, and no other."""
        bucket = self._bucket(key)
        with self._lock:
            for log in (self._attempts.get(bucket), self._daily.get(bucket)):
                if log and reserved_at in log:
                    log.remove(reserved_at)

    def remaining(self, key: str) -> int:
        """How many more tries *key* may make now; counts them and changes nothing."""
        bucket = self._bucket(key)
        now = time.monotonic()
        with self._lock:
            left = self._max_attempts - sum(
                1 for t in self._attempts.get(bucket, []) if now - t < self._window
            )
            if self._max_per_day > 0:
                cutoff = now - _ONE_DAY_SECONDS
                spent = sum(1 for t in self._daily.get(bucket, ()) if t >= cutoff)
                left = min(left, self._max_per_day - spent)
            return max(0, left)

    def retry_after(self, key: str) -> int:
        """Whole seconds until *key* may try again, at least 1."""
        bucket = self._bucket(key)
        with self._lock:
            now = time.monotonic()
            free_at = now
            attempts = self._attempts.get(bucket, [])
            if len(attempts) >= self._max_attempts:
                free_at = attempts[-self._max_attempts] + self._window
            day_log = self._daily.get(bucket)
            if day_log and len(day_log) >= self._max_per_day:
                free_at = max(free_at, day_log[0] + _ONE_DAY_SECONDS)
            return max(1, math.ceil(free_at - now))

    def day_spent(self, key: str) -> bool:
        """Whether the daily cap, not the window, is what refuses *key*."""
        bucket = self._bucket(key)
        with self._lock:
            day_log = self._daily.get(bucket)
            if self._max_per_day <= 0 or not day_log:
                return False
            cutoff = time.monotonic() - _ONE_DAY_SECONDS
            return sum(1 for at in day_log if at >= cutoff) >= self._max_per_day

    def _maybe_prune(self, now: float) -> None:
        """Every so often, drop the keys that have nothing left in their windows."""
        self._calls_since_prune += 1
        if self._calls_since_prune < self._PRUNE_EVERY:
            return
        self._calls_since_prune = 0
        stale = [
            bucket
            for bucket, times in self._attempts.items()
            if not times or now - max(times) >= self._window
        ]
        for bucket in stale:
            del self._attempts[bucket]
        cutoff = now - _ONE_DAY_SECONDS
        for bucket, log in list(self._daily.items()):
            while log and log[0] < cutoff:
                log.popleft()
            if not log:
                del self._daily[bucket]

    def reset(self) -> None:
        """Test-helper for clearing all bucket state.

        Drops every key's burst-window history and rolling 24h log so
        suites that share a module-level limiter can guarantee a clean
        slate between cases. Not for production use.
        """
        with self._lock:
            self._attempts.clear()
            self._daily.clear()
            self._calls_since_prune = 0
