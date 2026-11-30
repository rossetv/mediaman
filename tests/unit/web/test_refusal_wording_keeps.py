"""Keeps and ratings over their limits are refused in plain words that say how long to wait."""

from __future__ import annotations

import pytest

from mediaman.services.rate_limit import RateLimiter
from mediaman.web.routes import kept, kept_show, ratings

_WAIT = "That’s a lot at once. Wait a minute, then try again."


def _spent() -> RateLimiter:
    limiter = RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    limiter.check("admin")
    return limiter


@pytest.mark.parametrize(
    ("module", "name", "method", "path"),
    [
        (kept, "_UNPROTECT_LIMITER", "post", "/api/media/m1/unprotect"),
        (kept_show, "_KEEP_SHOW_LIMITER", "post", "/api/show/rk1/keep"),
        (kept_show, "_REMOVE_SHOW_KEEP_LIMITER", "post", "/api/show/rk1/remove"),
        (ratings, "_READ_LIMITER", "get", "/api/watch/ratings?refs=movie-1"),
        (ratings, "_CHANGE_LIMITER", "delete", "/api/watch/ratings/movie-1"),
    ],
)
def test_a_request_over_its_limit_says_how_long_to_wait(
    app_factory, authed_client, conn, monkeypatch, module, name, method, path
):
    monkeypatch.setattr(module, name, _spent())
    client = authed_client(app_factory(module.router, conn=conn), conn)

    resp = client.request(method.upper(), path, **({"json": {}} if method == "post" else {}))

    assert resp.status_code == 429
    assert resp.json()["message"] == _WAIT
