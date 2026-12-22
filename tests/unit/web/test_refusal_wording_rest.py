"""Deletes, recommendations, keep links and download polls over their limits, and a title TMDB
is too busy to answer, are refused in plain words that say how long to wait."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library import browse
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.media_actions import deletion
from mediaman.domain.media_actions import requests as media_requests
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.routes import keep, library_api
from mediaman.web.routes.download import status, submit
from mediaman.web.routes.library_api import delete, redownload
from mediaman.web.routes.recommended import api as recommended
from mediaman.web.routes.search import detail
from mediaman.web.routes.search import download as search_download

_WAIT = "That’s a lot at once. Wait a minute, then try again."


_FILM = {"media_type": "movie", "tmdb_id": 1, "title": "Salt"}


@pytest.mark.parametrize(
    ("module", "name", "key", "method", "path", "sent"),
    [
        (delete, "_DELETE_LIMITER", "actor", "POST", "/api/media/m1/delete", {}),
        (
            recommended,
            "_DOWNLOAD_ACTION_LIMITER",
            "actor",
            "POST",
            "/api/recommended/1/download",
            {},
        ),
        (
            recommended,
            "_DOWNLOAD_ACTION_LIMITER",
            "actor",
            "POST",
            "/api/watch/picks/1/download",
            {},
        ),
        (keep, "_KEEP_POST_LIMITER", "ip", "POST", "/api/keep/tok/forever", {}),
        (
            status,
            "_DOWNLOAD_STATUS_LIMITER",
            "ip",
            "GET",
            "/api/download/status?service=radarr&tmdb_id=1",
            {},
        ),
        (
            library_api,
            "_KEEP_LIMITER",
            "actor",
            "POST",
            "/api/media/m1/keep",
            {"data": {"duration": "7 days"}},
        ),
        (
            search_download,
            "_DOWNLOAD_ADMIN_LIMITER",
            "actor",
            "POST",
            "/api/search/download",
            {"json": _FILM},
        ),
        (
            search_download,
            "_DOWNLOAD_IP_LIMITER",
            "ip",
            "POST",
            "/api/search/download",
            {"json": _FILM},
        ),
        (
            redownload,
            "_REDOWNLOAD_LIMITER",
            "actor",
            "POST",
            "/api/media/redownload",
            {"json": {"title": "Salt", "tmdb_id": 1}},
        ),
        (submit, "_DOWNLOAD_LIMITER_POST", "ip", "POST", "/download/tok", {}),
    ],
)
def test_a_request_over_its_limit_says_how_long_to_wait(
    app_factory, authed_client, conn, monkeypatch, module, name, key, method, path, sent
):
    limiter = RateLimiter(max_attempts=1, window_seconds=60, key=key)
    limiter.check("admin" if key == "actor" else "testclient")
    # The delete limiter lives with the delete itself, not the route.
    home = deletion if name == "_DELETE_LIMITER" else module
    # The download limiters are checked by the shared service, which holds them.
    if name in ("_DOWNLOAD_ADMIN_LIMITER", "_DOWNLOAD_IP_LIMITER", "_REDOWNLOAD_LIMITER"):
        home, name = media_requests, name.removeprefix("_")
    monkeypatch.setattr(home, name, limiter)
    # With downloads off a delete is refused before its limit is looked at.
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [FakeEngine(now=datetime(2026, 3, 10, tzinfo=UTC))])
    client = authed_client(app_factory(module.router, conn=conn), conn)

    resp = client.request(method, path, **sent)

    assert resp.status_code == 429, resp.text
    assert resp.json()["message"] == _WAIT


class _BusyTmdb:
    token = "t"

    def details(self, *_a):
        raise watch_catalog.TmdbBusy("busy")


def test_a_search_title_tmdb_is_too_busy_for_says_so(app_factory, authed_client, conn):
    client = authed_client(app_factory(detail.router, conn=conn), conn)

    with patch.object(browse.TmdbClient, "from_db", return_value=_BusyTmdb()):
        resp = client.get("/api/search/detail/movie/1")

    assert resp.status_code == 429, resp.text
    assert resp.json()["message"] == "TMDB is busy. Try again in a minute."
