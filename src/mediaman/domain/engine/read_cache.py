"""A short memory for reads of other services that a page asks for again and again.

A value is kept for ``TTL_S`` seconds under the key of the question it answers. Only a read
that returned is kept: one that raised is asked again at the next call.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Hashable
from typing import Any

TTL_S = 60.0

_lock = threading.Lock()
_kept: dict[Hashable, tuple[float, Any]] = {}


def _now() -> float:
    return time.monotonic()


def remembered[T](key: Hashable, read: Callable[[], T]) -> T:
    """The value kept under *key* if it is under ``TTL_S`` old, else what *read* returns,
    which is kept."""
    now = _now()
    with _lock:
        hit = _kept.get(key)
        if hit is not None and hit[0] > now:
            value: T = hit[1]
            return value
    value = read()
    with _lock:
        for stale in [k for k, (ends, _) in _kept.items() if ends <= now]:
            del _kept[stale]
        _kept[key] = (now + TTL_S, value)
    return value


def forget_all() -> None:
    with _lock:
        _kept.clear()
