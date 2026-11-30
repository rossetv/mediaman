"""A request over its limit is refused in plain words that say how long to wait."""

# ruff: noqa: F811

from __future__ import annotations

import pytest

from mediaman.services.rate_limit import RateLimiter
from mediaman.web.routes.search import detail, page
from tests.unit.web.test_search_api import app, authed_client  # noqa: F401 - fixtures

_WAIT = "That’s a lot at once. Wait a minute, then try again."


@pytest.mark.parametrize(
    "path", ["/api/search?q=salt", "/api/search/discover", "/api/search/detail/movie/1"]
)
def test_a_search_over_its_limit_says_how_long_to_wait(authed_client, monkeypatch, path):
    limiter = RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    limiter.check("admin")
    monkeypatch.setattr(page, "_QUERY_LIMITER", limiter)
    monkeypatch.setattr(detail, "_QUERY_LIMITER", limiter)

    resp = authed_client.get(path)

    assert resp.status_code == 429
    assert resp.json()["message"] == _WAIT
