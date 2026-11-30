"""Tracks, languages, another copy and watched marks over their limits are refused in plain words
that say how long to wait."""

from __future__ import annotations

import pytest

from mediaman.services.rate_limit import RateLimiter
from mediaman.web.routes.watch import another_copy_api, languages_api, marks_api, tracks_api

_SUBTITLE = {"language": "fr", "index": 1}
_WAIT = "That’s a lot at once. Wait a minute, then try again."


@pytest.mark.parametrize(
    ("module", "name", "method", "path", "body"),
    [
        (tracks_api, "_LIMITER", "GET", "/api/watch/tracks/10", None),
        (tracks_api, "_LIMITER", "PUT", "/api/watch/tracks/10", None),
        (tracks_api, "_LIMITER", "DELETE", "/api/watch/tracks/10", None),
        (tracks_api, "_LIMITER", "PUT", "/api/account/playback", None),
        (languages_api, "_LIMITER", "GET", "/api/watch/languages/10", None),
        (languages_api, "_LIMITER", "GET", "/api/watch/languages/10/subtitles?language=fr", None),
        (languages_api, "_LIMITER", "POST", "/api/watch/languages/10/subtitles", _SUBTITLE),
        (
            languages_api,
            "_COPY_SEARCH_LIMITER",
            "GET",
            "/api/watch/languages/10/audio?language=fr&scope=movie",
            None,
        ),
        (another_copy_api, "_SEARCH_LIMITER", "POST", "/api/watch/another-copy/10", None),
        (marks_api, "_MARK_LIMITER", "POST", "/api/watch/watched/movie/10", None),
        (marks_api, "_MARK_LIMITER", "DELETE", "/api/watch/watched/movie/10", None),
        (marks_api, "_MARK_LIMITER", "POST", "/api/watch/dismissed/movie-10", None),
        (marks_api, "_MARK_LIMITER", "DELETE", "/api/watch/dismissed/movie-10", None),
    ],
)
def test_a_request_over_its_limit_says_how_long_to_wait(
    app_factory, authed_client, conn, monkeypatch, module, name, method, path, body
):
    limiter = RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    limiter.check("admin")
    monkeypatch.setattr(module, name, limiter)
    client = authed_client(app_factory(module.router, conn=conn), conn)

    resp = client.request(
        method, path, **({"json": body or {}} if method in ("PUT", "POST") else {})
    )

    assert resp.status_code == 429, resp.text
    assert resp.json()["message"] == _WAIT
