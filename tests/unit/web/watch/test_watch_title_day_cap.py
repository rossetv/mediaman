# ruff: noqa: F811
"""The title route's 429 says which limit it is, and for the day's cap, when lookups return."""

from __future__ import annotations

from mediaman.services.rate_limit import RateLimiter
from mediaman.services.watch_catalog import _discover
from mediaman.web.routes.watch import catalog_api
from tests.unit.web.watch.test_watch_catalog_api import (  # noqa: F401
    DictCache,
    _fresh_memo,
    arr,
    library,
    plex,
    tmdb,
    viewer,
)


class TestTitleDayCap:
    def test_the_days_cap_says_so_and_when_lookups_come_back(self, viewer, tmdb, arr, monkeypatch):
        monkeypatch.setattr(_discover, "_cache", lambda: DictCache())
        monkeypatch.setattr(catalog_api, "_TITLE_DAY_LIMITER", RateLimiter(1, 3600, key="actor"))

        viewer.get("/api/watch/title/tmdb-movie-12")
        resp = viewer.get("/api/watch/title/tmdb-movie-13")

        assert resp.status_code == 429
        body = resp.json()
        assert body["error"] == "title_day_limit"
        assert 3590 <= body["retry_after"] <= 3600
        assert resp.headers["Retry-After"] == str(body["retry_after"])

    def test_a_title_the_library_holds_opens_at_the_days_cap(
        self, viewer, tmdb, arr, plex, monkeypatch
    ):
        monkeypatch.setattr(_discover, "_cache", lambda: DictCache())
        monkeypatch.setattr(catalog_api, "_TITLE_DAY_LIMITER", RateLimiter(1, 3600, key="actor"))

        viewer.get("/api/watch/title/tmdb-movie-12")
        resp = viewer.get("/api/watch/title/tmdb-movie-11")

        assert resp.status_code == 200
        body = resp.json()
        assert (body["in_library"], body["library_ref"]) == (True, "movie-100")
        assert body["title"] == "The Glasshouse"

    def test_a_title_the_library_holds_opens_at_the_query_limit(
        self, viewer, tmdb, arr, plex, monkeypatch
    ):
        monkeypatch.setattr(_discover, "_cache", lambda: DictCache())
        monkeypatch.setattr(catalog_api, "_QUERY_LIMITER", RateLimiter(0, 60, key="actor"))

        resp = viewer.get("/api/watch/title/tmdb-movie-11")

        assert resp.status_code == 200
        assert resp.json()["library_ref"] == "movie-100"

    def test_the_query_limit_keeps_the_plain_answer(self, viewer, tmdb, arr, monkeypatch):
        monkeypatch.setattr(_discover, "_cache", lambda: DictCache())
        monkeypatch.setattr(catalog_api, "_QUERY_LIMITER", RateLimiter(0, 60, key="actor"))

        resp = viewer.get("/api/watch/title/tmdb-movie-13")

        assert resp.status_code == 429
        assert resp.json()["error"] == "too_many_requests"
        assert "Retry-After" not in resp.headers
