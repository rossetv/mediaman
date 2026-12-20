"""The per-window count a limiter was built with can be read back."""

from __future__ import annotations

from mediaman.platform.rate_limit import RateLimiter


def test_max_attempts_is_the_count_the_limiter_was_built_with():
    assert RateLimiter(max_attempts=7, window_seconds=60).max_attempts == 7
