"""Watch next asks TMDB for the lists of different kinds behind a page together, and gives the
page it gave when it asked one after another."""

from __future__ import annotations

import threading

import pytest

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
