from __future__ import annotations

import json

from fastapi import Request

from mediaman.services.rate_limit.limiters import RateLimiter
from mediaman.web.middleware.rate_limit import rate_limit


def _refusal(limiter: RateLimiter) -> tuple[int, dict]:
    @rate_limit(limiter)
    def handler(admin: str, request: Request):
        return "ok"

    handler(admin="ann", request=None)
    resp = handler(admin="ann", request=None)
    return resp.status_code, json.loads(resp.body)


def test_a_refusal_says_how_long_to_wait_in_the_same_shape():
    status, body = _refusal(RateLimiter(max_attempts=1, window_seconds=60, key="actor"))

    assert status == 429
    assert body == {
        "ok": False,
        "error": "too_many_requests",
        "message": "That’s a lot at once. Wait a minute, then try again.",
    }


def test_a_refusal_over_the_daily_cap_says_it_is_the_days_limit():
    limiter = RateLimiter(max_attempts=10, window_seconds=60, max_per_day=1, key="actor")

    assert _refusal(limiter)[1]["message"] == (
        "That’s the most for one day. Try again in 24 hours."
    )


def test_a_long_burst_window_is_not_called_the_days_limit():
    limiter = RateLimiter(max_attempts=1, window_seconds=7200, key="actor")

    assert _refusal(limiter)[1]["message"] == (
        "That’s a lot at once. Wait 2 hours, then try again."
    )


def test_a_wait_of_exactly_an_hour_reads_an_hour():
    limiter = RateLimiter(max_attempts=1, window_seconds=3600, key="actor")

    assert _refusal(limiter)[1]["message"] == (
        "That’s a lot at once. Wait an hour, then try again."
    )


def test_actor_key_refuses_a_handler_with_both_username_and_admin():
    import pytest

    with pytest.raises(ValueError, match="both"):

        @rate_limit(RateLimiter(max_attempts=1, window_seconds=60, key="actor"))
        def handler(username: str, admin: str, request: Request):
            return "ok"
