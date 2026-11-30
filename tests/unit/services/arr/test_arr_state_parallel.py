"""The Radarr and Sonarr reads of a cache are made together, not one after another.

A barrier that every read waits at proves it: a read that starts only once another has
finished never reaches it, and the barrier breaks."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from mediaman.services.arr import build, state
from mediaman.services.infra import SafeHTTPError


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
