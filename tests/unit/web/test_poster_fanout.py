"""The poster look-ups of the storage page against a TMDB that does not answer."""

from __future__ import annotations

import sys
import threading
from unittest.mock import MagicMock, patch

from mediaman.web.routes.dashboard import _poster_fanout


def _run(search, titles, budget, *, fresh=True):
    if fresh:
        _poster_fanout._poster_cache.clear()
    items: list[dict[str, object]] = [{} for _ in titles]
    client = MagicMock()
    client.search_multi.side_effect = search
    with (
        patch(
            "mediaman.domain.library.metadata.tmdb.TmdbClient.from_db", return_value=client
        ) as from_db,
        patch.object(_poster_fanout, "_POSTER_FANOUT_BUDGET_SECONDS", budget),
    ):
        _poster_fanout._get_poster_executor.cache_clear()
        _poster_fanout._fill_tmdb_posters(None, items, list(enumerate(titles)), "k")  # type: ignore[arg-type]
    return items, from_db


def test_a_lookup_is_short_and_not_retried():
    _, from_db = _run(lambda _t: None, ["a"], 1.0)

    assert from_db.call_args.kwargs["retry"] is False
    assert from_db.call_args.kwargs["timeout"] <= 3.0


def test_titles_not_started_when_the_budget_ends_are_never_asked():
    release = threading.Event()
    all_asked = threading.Event()
    asked: list[str] = []

    def hang(title):
        asked.append(title)
        if len(asked) == _poster_fanout._POSTER_FANOUT_WORKERS:
            all_asked.set()
        release.wait(5)

    # The pool starts its threads one by one: hold the budget's clock back until every worker
    # has taken a title, so a slow machine cannot end the budget before the last one starts.
    real_as_completed = _poster_fanout.as_completed

    def as_completed_once_all_asked(futures, timeout):
        assert all_asked.wait(5)
        return real_as_completed(futures, timeout=timeout)

    titles = [f"t{i}" for i in range(12)]
    try:
        with patch.object(_poster_fanout, "as_completed", as_completed_once_all_asked):
            _run(hang, titles, 0.2)
        # Four workers are busy; what waits behind them must not start once they are free.
        release.set()
        _poster_fanout._get_poster_executor().submit(lambda: None).result(5)
    finally:
        release.set()
        _poster_fanout._get_poster_executor.cache_clear()

    assert len(asked) == _poster_fanout._POSTER_FANOUT_WORKERS


def test_a_poster_is_the_apps_own_picture_route_at_a_size_it_serves():
    items, _ = _run(lambda _t: {"poster_path": "/p.jpg"}, ["a"], 1.0)

    assert items[0]["poster_url"] == "/api/watch/img/tmdb/w92/p.jpg"


def test_a_poster_path_that_is_not_a_tmdb_file_leaves_no_poster():
    items, _ = _run(lambda _t: {"poster_path": "https://evil.example/p.jpg"}, ["a"], 1.0)

    assert "poster_url" not in items[0]


def test_a_title_looked_up_once_is_not_asked_of_tmdb_again():
    asked: list[str] = []

    def found(title):
        asked.append(title)
        return {"poster_path": "/p.jpg"}

    first, _ = _run(found, ["a"], 1.0)
    second, _ = _run(found, ["a"], 1.0, fresh=False)

    assert asked == ["a"]
    assert second[0]["poster_url"] == first[0]["poster_url"]


def test_a_title_tmdb_has_no_poster_for_is_not_asked_again_either():
    asked: list[str] = []

    def none(title):
        asked.append(title)

    _run(none, ["a"], 1.0)
    items, _ = _run(none, ["a"], 1.0, fresh=False)

    assert asked == ["a"]
    assert "poster_url" not in items[0]


def test_a_failed_lookup_is_tried_again_next_time():
    asked: list[str] = []

    def down(title):
        asked.append(title)
        raise ValueError("bad reply")

    _run(down, ["a"], 1.0)
    _run(down, ["a"], 1.0, fresh=False)

    assert asked == ["a", "a"]


def test_a_full_cache_takes_titles_from_many_requests_at_once():
    _poster_fanout._poster_cache.clear()
    errors: list[BaseException] = []
    start = threading.Barrier(8)

    def remember(n):
        start.wait()
        try:
            for i in range(3000):
                _poster_fanout._remember(f"{n}-{i}", "")
        except Exception as exc:
            errors.append(exc)

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=remember, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(interval)

    assert errors == []
    assert len(_poster_fanout._poster_cache) <= _poster_fanout._POSTER_CACHE_MAX


def test_remembering_a_title_again_in_a_full_cache_forgets_no_other():
    for i in range(_poster_fanout._POSTER_CACHE_MAX):
        _poster_fanout._remember(f"t{i}", "")

    _poster_fanout._remember("t5", "/poster.jpg")

    assert len(_poster_fanout._poster_cache) == _poster_fanout._POSTER_CACHE_MAX
    assert "t0" in _poster_fanout._poster_cache
    assert _poster_fanout._poster_cache["t5"][1] == "/poster.jpg"
