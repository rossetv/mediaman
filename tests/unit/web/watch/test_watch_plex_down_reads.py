# ruff: noqa: F811
"""Once Plex fails, the Continue watching reads still waiting their turn are not made."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from mediaman.domain.library.metadata.plex_watch import PlexUnavailable
from mediaman.web.routes.watch import pages
from tests.unit.web.watch.test_watch_pages import (  # noqa: F401
    get,
    library,
    plex,
)
from tests.unit.web.watch.test_watch_plex_calls import RESUMES, four_resumes  # noqa: F401


def test_reads_not_yet_begun_are_dropped_once_plex_fails(get, four_resumes, monkeypatch):
    # One thread: the first read fails, the second holds the thread, the rest wait their turn.
    pool = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(pages, "_EPISODE_READS", pool)
    held = threading.Event()
    asked = []

    def get_item(key):
        asked.append(key)
        if len(asked) > 1:
            held.wait(timeout=5)
        raise PlexUnavailable("Plex could not be reached")

    monkeypatch.setattr(four_resumes, "get_item", get_item)

    ctx = get("/").json()
    held.set()
    pool.shutdown(wait=True)

    assert ctx["plex_unreachable"] is True
    assert not {episode for _, _, episode, _ in RESUMES[2:]} & set(asked)
