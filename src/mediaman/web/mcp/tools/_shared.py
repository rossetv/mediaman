"""What every tool module needs: the app's config, and how an action is marked as Claude's."""

from __future__ import annotations

import functools

from mcp_types import CallToolResult

from mediaman.config import Config, load_config
from mediaman.platform.rate_limit.limiters import RateLimiter
from mediaman.web.mcp import audit
from mediaman.web.mcp.caller import current_caller
from mediaman.web.mcp.registry import refusal
from mediaman.web.middleware.rate_limit import refusal as wait_words


@functools.cache
def config() -> Config:
    """The app's config. It holds the environment and the key file, which do not change while
    the app runs, so it is read once."""
    return load_config()


def via() -> str:
    """How the caller's client is named in a history line's detail: ``via_claude`` without "via "."""
    return audit.via_claude(current_caller()).removeprefix("via ")


def over_limit(limiter: RateLimiter) -> CallToolResult | None:
    """Count one try for the caller against a limit the web uses too, keyed as the web keys it,
    so the web and Claude share one budget; the refusal when the budget is spent."""
    name = current_caller().username
    return None if limiter.check(name) else refusal(wait_words(limiter, name))
