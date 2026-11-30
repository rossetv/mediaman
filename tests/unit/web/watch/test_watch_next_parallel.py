"""Watch next asks TMDB for the lists of different kinds behind a page together, and gives the
page it gave when it asked one after another."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from mediaman.web.routes.watch import next_api
from tests.unit.web.watch.test_watch_next_api import (  # noqa: F401
    NEXT,
    _fresh_state,
    _no_openai,
    _played,
    _reasons,
    _searched,
    _titles,
    app,
    tmdb,
    viewer,
)


def test_the_lists_of_different_kinds_are_asked_together(viewer, conn, tmdb):  # noqa: F811
    _played(conn, 71)
    _searched(conn, "quiet anime")
    barrier = threading.Barrier(2, timeout=5)

    def together(base):
        def answer(_params):
            barrier.wait()
            return {"results": _titles(base), "total_pages": 1}

        return answer

    tmdb["/movie/71/recommendations"] = together(100_000)
    tmdb["/search/multi"] = together(80_000)

    body = viewer.get(NEXT).json()

    assert body["failed"] is False
    assert {"watched", "search", "trending"} <= set(_reasons(body))


def test_a_page_that_fails_leaves_none_of_its_reads_running(viewer, conn, tmdb):  # noqa: F811
    """A read left running would go on asking TMDB after the page that wanted it is gone."""
    _played(conn, 71)
    _searched(conn, "quiet anime")
    lock, started, finished = threading.Lock(), [], []

    def breaks(after):
        def answer(_params):
            with lock:
                started.append(1)
            threading.Event().wait(after)
            with lock:
                finished.append(1)
            raise RuntimeError("TMDB answered nonsense")

        return answer

    # The page fails on the first list it takes; the others are still being read then.
    for path in ("/movie/71/recommendations", "/search/multi", "/trending/all/week"):
        tmdb[path] = breaks(0.2)
    tmdb["/movie/71/recommendations"] = breaks(0)

    with pytest.raises(RuntimeError):
        viewer.get(NEXT)
    with lock:
        ended_by_then = len(finished)

    threading.Event().wait(0.4)
    assert len(started) == ended_by_then


def test_a_page_does_not_wait_for_a_read_it_did_not_use(viewer, conn, tmdb, monkeypatch):  # noqa: F811
    release, finished = threading.Event(), threading.Event()
    slow_started = threading.Event()
    readers = ThreadPoolExecutor(max_workers=1)
    started = next_api._started

    def blocked():
        slow_started.set()
        release.wait(3)
        finished.set()
        return [], None

    def with_a_slow_read(sources, state):
        sources, early = started(sources, state)
        read = readers.submit(blocked)
        slow_started.wait(5)
        return sources, [*early, read]

    monkeypatch.setattr(next_api, "_started", with_a_slow_read)
    try:
        body = viewer.get(NEXT).json()
        answered_first = not finished.is_set()
    finally:
        release.set()
        readers.shutdown(wait=True)

    assert body["items"]
    assert answered_first
