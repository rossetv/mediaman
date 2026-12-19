"""What each call to a model used, and an estimate of what it cost, in one log line."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from mediaman.domain.ai.models import CACHE_WRITE_FACTOR, find
from mediaman.platform.db import write_transaction
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

# What each web search costs, in US dollars: OpenAI and Anthropic both charge $10 for 1,000.
WEB_SEARCH_FEE = 10 / 1000

# Models Anthropic may fall back to that the settings do not offer, with their input and
# output prices; a cache read costs a tenth of the input price on each.
_FALLBACK_PRICES = {
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-sonnet-5": (2.00, 10.00),
}
_FALLBACK_CACHE_READ = 0.1


@dataclass(frozen=True)
class Usage:
    """The tokens of one call. *input* is what was read fresh, without the cached tokens."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    # Already counted in *output*; None where the provider does not report it.
    reasoning: int | None = None
    web_searches: int = 0

    def __add__(self, other: Usage) -> Usage:
        reasoning = (
            None
            if self.reasoning is None and other.reasoning is None
            else (self.reasoning or 0) + (other.reasoning or 0)
        )
        return Usage(
            input=self.input + other.input,
            output=self.output + other.output,
            cache_read=self.cache_read + other.cache_read,
            cache_write=self.cache_write + other.cache_write,
            reasoning=reasoning,
            web_searches=self.web_searches + other.web_searches,
        )


def cost(model_id: str, used: Usage) -> float | None:
    """The estimated cost in US dollars at the model's standard prices; None for a model with
    a price not known."""
    prices = _prices(model_id)
    if prices is None:
        return None
    input_price, output_price, cache_read_price = prices
    return (
        used.input * input_price
        + used.output * output_price
        + used.cache_read * cache_read_price
        + used.cache_write * input_price * CACHE_WRITE_FACTOR
    ) / 1_000_000 + used.web_searches * WEB_SEARCH_FEE


def _prices(model_id: str) -> tuple[float, float, float] | None:
    """The input, output and cache-read prices of *model_id*; None where one is not known."""
    model = find(model_id)
    if model is not None:
        if model.input is None or model.output is None or model.cache_read is None:
            return None
        return model.input, model.output, model.cache_read
    if model_id in _FALLBACK_PRICES:
        input_price, output_price = _FALLBACK_PRICES[model_id]
        return input_price, output_price, input_price * _FALLBACK_CACHE_READ
    return None


def log_usage(
    job: str,
    provider: str,
    model_id: str,
    seconds: float,
    used: Usage | dict[str, Usage] | None,
    conn: sqlite3.Connection | None = None,
    *,
    requested: str | None = None,
) -> None:
    """One line for each call, answered or not; a call that used nothing known logs zeros.
    With *conn*, a call that used tokens is added to its month's count and cost.

    *model_id* is the model that answered and *requested* the one asked, when they can
    differ. *used* may be split by the model that spent each part, each priced at its own
    rate; a model with no price of its own is priced as the one asked."""
    requested = requested or model_id
    if used is None:
        parts: dict[str, Usage] = {}
    elif isinstance(used, Usage):
        parts = {model_id: used}
    else:
        parts = used

    def estimate_of(model: str, used: Usage) -> float | None:
        priced = cost(model, used)
        return cost(requested, used) if priced is None else priced

    estimates = [estimate_of(model, part) for model, part in (parts or {model_id: Usage()}).items()]
    estimate = None if None in estimates else sum(e for e in estimates if e is not None)
    if conn is not None and parts:
        _record(conn, provider, estimate or 0.0, now_utc())
    used = sum(parts.values(), Usage())
    logger.info(
        "AI usage job=%s provider=%s model=%s requested=%s seconds=%.1f input=%d output=%d "
        "cache_read=%d cache_write=%d reasoning=%s web_searches=%d cost_usd=%s",
        job,
        provider,
        model_id,
        requested,
        seconds,
        used.input,
        used.output,
        used.cache_read,
        used.cache_write,
        "-" if used.reasoning is None else used.reasoning,
        used.web_searches,
        "-" if estimate is None else f"{estimate:.6f}",
    )


def _month(now: datetime) -> str:
    return now.strftime("%Y-%m")


def _record(conn: sqlite3.Connection, provider: str, estimate: float, now: datetime) -> None:
    try:
        with write_transaction(conn):
            conn.execute(
                "INSERT INTO ai_usage (month, provider, calls, cost_usd) VALUES (?, ?, 1, ?) "
                "ON CONFLICT (month, provider) DO UPDATE SET calls = calls + 1, "
                "cost_usd = cost_usd + excluded.cost_usd",
                (_month(now), provider, estimate),
            )
    # rationale: the count is for the settings page; a call that was answered stays answered.
    except sqlite3.Error:
        logger.warning("AI usage not counted", exc_info=True)


def month_usage(conn: sqlite3.Connection, now: datetime) -> dict[str, dict[str, float]]:
    """The calls and estimated cost in US dollars of each provider in the month of *now*
    (UTC), for the providers called in it."""
    rows = conn.execute(
        "SELECT provider, calls, cost_usd FROM ai_usage WHERE month = ?", (_month(now),)
    ).fetchall()
    return {row[0]: {"calls": row[1], "cost_usd": row[2]} for row in rows}
