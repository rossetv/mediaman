"""A Radarr, Sonarr or TMDB that takes the connection and never answers keeps no page waiting."""

from __future__ import annotations

import socket
import time
from datetime import UTC, datetime

import pytest

from mediaman.services.arr import _transport
from mediaman.services.watch_catalog import _arr as held_arr
from mediaman.web.repository.asked import Request

# Each call is held to these; without them a stalled service held a page for 90 s and more.
_BUDGET_S = 0.5
_TMDB_TIMEOUT_S = 3.0
# The next-to-watch row may ask TMDB twice in turn.
_ANSWERED_WITHIN_S = 2 * _TMDB_TIMEOUT_S + 2.0


@pytest.fixture
def stalled():
    """An address that takes connections and never answers them."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    sock.close()


@pytest.fixture
def client(conn, stalled, monkeypatch, app_factory, authed_client):
    from mediaman.web.routes.download import router as download
    from mediaman.web.routes.downloads import router as downloads
    from mediaman.web.routes.search import router as search
    from mediaman.web.routes.watch.asked_api import router as asked
    from mediaman.web.routes.watch.next_api import router as next_

    for key, value in (
        ("radarr_url", stalled),
        ("radarr_api_key", "k"),
        ("sonarr_url", stalled),
        ("sonarr_api_key", "k"),
        ("tmdb_read_token", "t"),
    ):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, 'now')",
            (key, value),
        )
    conn.commit()
    monkeypatch.setattr("mediaman.services.media_meta.tmdb._BASE", f"{stalled}/3")
    monkeypatch.setattr(_transport, "PAGE_SECONDS", _BUDGET_S)
    monkeypatch.setattr("mediaman.web.routes.search.download.ASK_SECONDS", _BUDGET_S)
    film = Request("movie", "Fight Club", 550, None, None, datetime(2026, 1, 1, tzinfo=UTC), False)
    monkeypatch.setattr("mediaman.web.routes.watch.asked_api.asked.requests_of", lambda *_a: [film])
    monkeypatch.setattr(held_arr, "_memo", {})
    return authed_client(app_factory(download, downloads, search, asked, next_, conn=conn), conn)


def _timed(client, method, path, body=None):
    started = time.monotonic()
    resp = client.request(method, path, json=body)
    return resp, time.monotonic() - started


@pytest.mark.parametrize(
    "path",
    [
        "/api/watch/next",
        "/api/download/status?service=radarr&tmdb_id=550",
        "/api/downloads/coming-up",
        "/api/search/discover",
    ],
)
def test_a_page_answers_in_seconds_when_the_services_hang(client, path):
    resp, took = _timed(client, "GET", path)
    assert resp.status_code == 200
    assert took < _ANSWERED_WITHIN_S


def test_a_search_answers_in_seconds_when_radarr_and_sonarr_hang(client, monkeypatch):
    found = [{"id": 550, "media_type": "movie", "title": "Fight Club"}]
    monkeypatch.setattr(
        "mediaman.services.media_meta.tmdb.TmdbClient.search_multi_paged",
        lambda _self, _q, page: found if page == 1 else [],
    )
    resp, took = _timed(client, "GET", "/api/search?q=fight")
    assert resp.status_code == 200
    assert took < _ANSWERED_WITHIN_S


def test_what_was_asked_for_says_it_may_be_incomplete_when_radarr_hangs(client):
    resp, took = _timed(client, "GET", "/api/watch/asked")
    assert took < _ANSWERED_WITHIN_S
    assert resp.json()["complete"] is False


@pytest.mark.parametrize("kind", ["movie", "tv"])
def test_an_ask_says_the_service_is_not_answering_when_it_hangs(client, kind):
    body = {"media_type": kind, "tmdb_id": 550, "title": "Fight Club"}
    resp, took = _timed(client, "POST", "/api/search/download", body)
    assert took < _ANSWERED_WITHIN_S
    assert resp.status_code in (502, 503)
    assert "answering" in resp.json()["message"]
