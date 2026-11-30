"""Watch next asks TMDB for the lists of different kinds behind a page together, and gives the
page it gave when it asked one after another."""

from __future__ import annotations

import threading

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
