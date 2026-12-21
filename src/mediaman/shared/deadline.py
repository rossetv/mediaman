"""A time budget for a request: the deadline every outbound call made inside it must end by."""

from __future__ import annotations

import math
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

#: When every Radarr and Sonarr call made here must have ended by; None for no such time.
_deadline: ContextVar[float | None] = ContextVar("arr_deadline", default=None)


@contextmanager
def _due(deadline: float) -> Iterator[None]:
    token = _deadline.set(deadline)
    try:
        yield
    finally:
        _deadline.reset(token)


#: How long a page waits for Radarr and Sonarr in all before it answers without them.
PAGE_SECONDS = 4.0


@contextmanager
def answer_within(seconds: float | None = None) -> Iterator[None]:
    """*seconds*, by default ``PAGE_SECONDS``, for every Radarr and Sonarr call made here inside,
    for somebody who waits for them: one begun later gets no answer, and none is tried again
    past it. A thread started inside keeps the usual times unless it is given this context.

    Also a decorator, timing each call of the function from its start.
    """
    deadline = monotonic() + (PAGE_SECONDS if seconds is None else seconds)
    outer = _deadline.get()
    with _due(deadline if outer is None else min(outer, deadline)):
        yield


def _time_left() -> float:
    deadline = _deadline.get()
    return math.inf if deadline is None else deadline - monotonic()


def time_left() -> float | None:
    """The seconds left of the time set by ``answer_within``, or None where none is set."""
    deadline = _deadline.get()
    return None if deadline is None else max(0.0, deadline - monotonic())
