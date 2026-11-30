"""Watched marks and the search assistant, over a day's limit, say it is the day's limit and how
long is left, not that it was a lot at once."""

# ruff: noqa: F811

from __future__ import annotations

import pytest

from mediaman.services.rate_limit import RateLimiter
from mediaman.web.routes import seen
from mediaman.web.routes.search import assist
from tests.unit.web.test_search_assist import (  # noqa: F401 - fixtures
    BASE,
    Q,
    amy,
    model,
    people,
    tmdb,
)

_DAY = "That’s the most for one day. Try again in 24 hours."


def _day_spent(key: str) -> RateLimiter:
    limiter = RateLimiter(max_attempts=100, window_seconds=60, max_per_day=1, key="actor")
    limiter.check(key)
    return limiter


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_a_watched_mark_over_the_days_limit_says_so(
    app_factory, authed_client, conn, monkeypatch, method
):
    monkeypatch.setattr(seen, "_CHANGE_LIMITER", _day_spent("admin"))
    client = authed_client(app_factory(seen.router, conn=conn), conn)

    resp = client.request(method, "/api/watch/seen/movie-1")

    assert resp.status_code == 429
    assert resp.json()["message"] == _DAY


@pytest.mark.parametrize(
    ("name", "method", "path", "body"),
    [
        ("_WRITE_LIMITER", "POST", "/searches", {"q": Q}),
        ("_ASK_LIMITER", "POST", "/ask", {"q": Q}),
        ("_TONIGHT_LIMITER", "GET", "/tonight?minutes=120", None),
        ("_ELSEWHERE_LIMITER", "GET", "/tonight/elsewhere?minutes=120", None),
    ],
)
def test_the_assistant_over_the_days_limit_says_so(amy, monkeypatch, name, method, path, body):
    monkeypatch.setattr(assist, name, _day_spent("amy-secret"))

    resp = amy.request(method, BASE + path, **({"json": body} if body else {}))

    assert resp.status_code == 429
    assert resp.json()["message"] == _DAY
