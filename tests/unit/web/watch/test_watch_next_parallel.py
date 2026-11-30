"""Watch next asks TMDB for the lists behind a page together, and gives the page it gave when
it asked one after another."""

from __future__ import annotations

import threading

from tests.unit.web.watch.test_watch_next_api import (  # noqa: F401
    NEXT,
    _fresh_state,
    _no_openai,
    _played,
    _reasons,
    _titles,
    app,
    tmdb,
    viewer,
)


def test_the_lists_of_the_titles_played_are_asked_together(viewer, conn, tmdb):  # noqa: F811
    _played(conn, 71, 72, 73)
    barrier = threading.Barrier(3, timeout=5)

    def together(base):
        def answer(_params):
            barrier.wait()
            return {"results": _titles(base), "total_pages": 1}

        return answer

    for n, played in enumerate((71, 72, 73)):
        tmdb[f"/movie/{played}/recommendations"] = together(100_000 + n * 1000)

    body = viewer.get(NEXT).json()

    assert body["failed"] is False
    assert {i["reason"]["text"] for i in body["items"] if i["reason"]["kind"] == "watched"} == {
        f"Because you watched Played {n}" for n in (71, 72, 73)
    }
    assert "trending" in _reasons(body)
