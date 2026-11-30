"""Deletes, recommendations, keep links and download polls over their limits, and a title TMDB
is too busy to answer, are refused in plain words that say how long to wait."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from mediaman.services import watch_catalog
from mediaman.services.rate_limit import RateLimiter
from mediaman.web.routes import keep
from mediaman.web.routes.download import status
from mediaman.web.routes.library_api import delete
from mediaman.web.routes.recommended import api as recommended
from mediaman.web.routes.search import detail

_WAIT = "That’s a lot at once. Wait a minute, then try again."


@pytest.mark.parametrize(
    ("module", "name", "key", "path"),
    [
        (delete, "_DELETE_LIMITER", "actor", "/api/media/m1/delete"),
        (recommended, "_SHARE_TOKEN_LIMITER", "actor", "/api/recommended/1/share-token"),
        (recommended, "_DOWNLOAD_ACTION_LIMITER", "actor", "/api/recommended/1/download"),
        (recommended, "_DOWNLOAD_ACTION_LIMITER", "actor", "/api/watch/picks/1/download"),
        (keep, "_KEEP_POST_LIMITER", "ip", "/api/keep/tok/forever"),
        (status, "_DOWNLOAD_STATUS_LIMITER", "ip", "/api/download/status?service=radarr&tmdb_id=1"),
    ],
)
def test_a_request_over_its_limit_says_how_long_to_wait(
    app_factory, authed_client, conn, monkeypatch, module, name, key, path
):
    limiter = RateLimiter(max_attempts=1, window_seconds=60, key=key)
    limiter.check("admin" if key == "actor" else "testclient")
    monkeypatch.setattr(module, name, limiter)
    client = authed_client(app_factory(module.router, conn=conn), conn)

    method = "GET" if "status" in path else "POST"
    resp = client.request(method, path)

    assert resp.status_code == 429, resp.text
    assert resp.json()["message"] == _WAIT


class _BusyTmdb:
    token = "t"

    def details(self, *_a):
        raise watch_catalog.TmdbBusy("busy")


def test_a_search_title_tmdb_is_too_busy_for_says_so(app_factory, authed_client, conn):
    client = authed_client(app_factory(detail.router, conn=conn), conn)

    with patch.object(detail.TmdbClient, "from_db", return_value=_BusyTmdb()):
        resp = client.get("/api/search/detail/movie/1")

    assert resp.status_code == 429, resp.text
    assert resp.json()["message"] == "TMDB is busy. Try again in a minute."
