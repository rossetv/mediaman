"""The Radarr and Sonarr reads of a cache are made together, not one after another.

A barrier that every read waits at proves it: a read that starts only once another has
finished never reaches it, and the barrier breaks."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from mediaman.domain.acquisition import build, state
from mediaman.platform.http import SafeHTTPError


def _together(parties: int) -> threading.Barrier:
    return threading.Barrier(parties, timeout=5)


def test_a_radarr_cache_reads_the_library_and_the_queue_together():
    barrier = _together(2)

    def movies():
        barrier.wait()
        return [{"tmdbId": 1}]

    def queue():
        barrier.wait()
        return [{"movie": {"tmdbId": 1}, "size": 10, "sizeleft": 5}]

    cache = state.build_radarr_cache(SimpleNamespace(get_movies=movies, get_queue=queue))

    assert set(cache["radarr_movies"]) == {1}
    assert cache["radarr_queue_progress"] == {1: 50}


def test_a_sonarr_cache_reads_the_library_and_the_queue_together():
    barrier = _together(2)

    def series():
        barrier.wait()
        return [{"tmdbId": 2}]

    def queue():
        barrier.wait()
        return [{"series": {"tmdbId": 2}, "size": 10, "sizeleft": 0}]

    cache = state.build_sonarr_cache(SimpleNamespace(get_series=series, get_queue=queue))

    assert set(cache["sonarr_series"]) == {2}
    assert cache["sonarr_queue_progress"] == {2: 100}


def test_a_failed_queue_read_fails_the_cache_as_before():
    def queue():
        raise SafeHTTPError(status_code=500, body_snippet="", url="https://arr.invalid")

    with pytest.raises(SafeHTTPError):
        state.build_radarr_cache(SimpleNamespace(get_movies=lambda: [], get_queue=queue))


def test_a_failed_library_read_fails_the_cache_as_before():
    def series():
        raise SafeHTTPError(status_code=500, body_snippet="", url="https://arr.invalid")

    with pytest.raises(SafeHTTPError):
        state.build_sonarr_cache(SimpleNamespace(get_series=series, get_queue=lambda: []))


def test_annotating_results_asks_radarr_and_sonarr_together(monkeypatch):
    barrier = _together(2)
    monkeypatch.setattr(build, "build_radarr_from_db", lambda *_: object())
    monkeypatch.setattr(build, "build_sonarr_from_db", lambda *_: object())

    def radarr(_client):
        barrier.wait()
        return {"radarr_movies": {1: {"tmdbId": 1, "hasFile": True}}}

    def sonarr(_client):
        barrier.wait()
        return {"sonarr_series": {}}

    monkeypatch.setattr(state, "build_radarr_cache", radarr)
    monkeypatch.setattr(state, "build_sonarr_cache", sonarr)
    results = [{"tmdb_id": 1, "media_type": "movie"}]

    state.annotate_download_states(results, None, "k")

    assert results[0]["download_state"] == "in_library"


def test_annotating_results_goes_on_when_one_service_is_down(monkeypatch):
    monkeypatch.setattr(build, "build_radarr_from_db", lambda *_: object())
    monkeypatch.setattr(build, "build_sonarr_from_db", lambda *_: object())

    def radarr(client):
        if client is None:
            return {"radarr_movies": {}}
        raise SafeHTTPError(status_code=502, body_snippet="", url="https://arr.invalid")

    monkeypatch.setattr(state, "build_radarr_cache", radarr)
    monkeypatch.setattr(
        state, "build_sonarr_cache", lambda _c: {"sonarr_series": {5: {"tmdbId": 5, "hasFile": 1}}}
    )
    results = [{"tmdb_id": 1, "media_type": "movie"}]

    state.annotate_download_states(results, None, "k")

    assert results[0]["download_state"] is None


def test_many_searches_at_once_all_get_their_download_states(monkeypatch):
    """More callers than the read threads must not leave each thread waiting on work queued behind it."""
    pool = ThreadPoolExecutor(max_workers=8)
    monkeypatch.setattr(state, "_READS", pool)

    def slow(answer):
        def read():
            time.sleep(0.02)
            return answer

        return read

    def clients(*_):
        return SimpleNamespace(
            get_movies=slow([{"tmdbId": 1, "hasFile": True}]),
            get_series=slow([]),
            get_queue=slow([]),
        )

    monkeypatch.setattr(build, "build_radarr_from_db", clients)
    monkeypatch.setattr(build, "build_sonarr_from_db", clients)
    results = [[{"tmdb_id": 1, "media_type": "movie"}] for _ in range(12)]
    callers = [
        threading.Thread(target=state.annotate_download_states, args=(r, None, "k"), daemon=True)
        for r in results
    ]
    try:
        for caller in callers:
            caller.start()
        for caller in callers:
            caller.join(timeout=5)
        assert not any(caller.is_alive() for caller in callers)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    assert all(r[0]["download_state"] == "in_library" for r in results)


@pytest.mark.parametrize(
    ("build_cache", "library"),
    [(state.build_radarr_cache, "get_movies"), (state.build_sonarr_cache, "get_series")],
)
def test_a_failed_library_read_leaves_no_queue_read_running(build_cache, library):
    """The queue read must end with the call: one left running reads on after its caller is gone."""
    started, finished = threading.Event(), threading.Event()

    def queue():
        started.set()
        time.sleep(0.05)
        finished.set()
        return []

    def down():
        started.wait(5)
        raise SafeHTTPError(status_code=500, body_snippet="", url="https://arr.invalid")

    with pytest.raises(SafeHTTPError):
        build_cache(SimpleNamespace(**{library: down}, get_queue=queue))

    assert finished.is_set()


def test_an_unhandled_error_from_one_service_leaves_the_other_read_running_for_no_one(monkeypatch):
    """A read left running would go on asking Sonarr after the request that wanted it is gone."""
    monkeypatch.setattr(build, "build_radarr_from_db", lambda *_: object())
    monkeypatch.setattr(build, "build_sonarr_from_db", lambda *_: object())
    started, finished = threading.Event(), threading.Event()

    def radarr(_client):
        started.wait(5)
        raise ValueError("not JSON")

    def sonarr(_client):
        started.set()
        time.sleep(0.1)
        finished.set()
        return {}

    monkeypatch.setattr(state, "build_radarr_cache", radarr)
    monkeypatch.setattr(state, "build_sonarr_cache", sonarr)

    with pytest.raises(ValueError):
        state.annotate_download_states([], None, "k")

    assert finished.is_set()


def test_a_sonarr_client_that_cannot_be_built_leaves_the_radarr_read_running_for_no_one(
    monkeypatch,
):
    started, finished = threading.Event(), threading.Event()
    monkeypatch.setattr(build, "build_radarr_from_db", lambda *_: object())

    def sonarr_client(*_):
        started.wait(5)
        raise ValueError("cannot decrypt")

    monkeypatch.setattr(build, "build_sonarr_from_db", sonarr_client)

    def radarr(_client):
        started.set()
        time.sleep(0.1)
        finished.set()
        return {}

    monkeypatch.setattr(state, "build_radarr_cache", radarr)

    with pytest.raises(ValueError):
        state.annotate_download_states([], None, "k")

    assert finished.is_set()
