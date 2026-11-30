"""Search results, a search title and the newsletter say a queued download Radarr will not
import needs attention, as the Watch pages do, not that it is downloading."""

# ruff: noqa: F811

from __future__ import annotations

import re
from unittest.mock import MagicMock, patch

from mediaman.services.arr import build
from mediaman.services.arr.state import annotate_download_states
from mediaman.services.mail.newsletter import enrich
from tests.unit.services.mail.test_newsletter_template import _full_context, env  # noqa: F401
from tests.unit.web.test_search_api import (  # noqa: F401 - fixtures
    _reset_search_limiter,
    _tmdb_movie_payload,
    app,
    authed_client,
)

_BLOCKED = {
    "movie": {"tmdbId": 438631},
    "size": 100,
    "sizeleft": 0,
    "status": "completed",
    "trackedDownloadState": "importBlocked",
    "trackedDownloadStatus": "warning",
}


def _radarr(*_a):
    client = MagicMock()
    client.get_movies.return_value = [{"tmdbId": 438631, "monitored": True}]
    client.get_queue.return_value = [_BLOCKED]
    return client


def test_a_search_result_whose_download_will_not_import_needs_attention(monkeypatch):
    monkeypatch.setattr(build, "build_radarr_from_db", _radarr)
    monkeypatch.setattr(build, "build_sonarr_from_db", lambda *_a: None)
    results: list[dict[str, object]] = [{"tmdb_id": 438631, "media_type": "movie"}]

    annotate_download_states(results, MagicMock(), "k")

    assert results == [
        {"tmdb_id": 438631, "media_type": "movie", "download_state": "needs_attention"}
    ]


@patch("mediaman.web.routes.search.detail.fetch_ratings", return_value={})
def test_a_search_title_whose_download_will_not_import_needs_attention(
    _ratings, authed_client, fake_http, fake_response, monkeypatch
):
    from mediaman.web.routes.search import detail

    monkeypatch.setattr(detail, "build_radarr_from_db", _radarr)
    fake_http.default(fake_response(json_data=_tmdb_movie_payload()))

    data = authed_client.get("/api/search/detail/movie/438631").json()

    assert data["download_state"] == "needs_attention"


def test_a_newsletter_pick_whose_download_will_not_import_says_it_needs_attention(monkeypatch, env):
    monkeypatch.setattr(enrich, "build_radarr_from_db", _radarr)
    monkeypatch.setattr(enrich, "build_sonarr_from_db", lambda *_a: None)
    items = [{"tmdb_id": 438631, "media_type": "movie", "download_url": "https://example/d/x"}]

    enrich._annotate_rec_download_states(items, MagicMock(), "k")

    assert items[0]["download_state"] == "needs_attention"
    context = _full_context()
    card = context["this_week_items"][0] | items[0]
    html = env.get_template("newsletter.html").render(**(context | {"this_week_items": [card]}))
    dot = r"background:(#[0-9a-f]{6})[^>]*></span>"
    (colour,) = re.findall(dot + "Needs attention<", html)
    on_its_way = env.get_template("newsletter.html").render(
        **(context | {"this_week_items": [card | {"download_state": "queued"}]})
    )
    (queued,) = re.findall(dot + "On its way<", on_its_way)
    assert colour != queued
    assert 'href="https://example/d/x"' not in html
