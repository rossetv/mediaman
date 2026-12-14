"""What each call to a model used, and an estimate of what it cost, in one log line."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from mediaman.core.time import now_utc
from mediaman.db import write_transaction
from mediaman.services.ai.models import CACHE_WRITE_FACTOR, find

logger = logging.getLogger(__name__)

# What each web search costs, in US dollars: OpenAI and Anthropic both charge $10 for 1,000.
WEB_SEARCH_FEE = 10 / 1000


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


def cost(model_id: str, used: Usage) -> float | None:
    """The estimated cost in US dollars at the model's standard prices; None for a model with
    a price not known."""
    model = find(model_id)
    if model is None or model.input is None or model.output is None or model.cache_read is None:
        return None
    return (
        used.input * model.input
        + used.output * model.output
        + used.cache_read * model.cache_read
        + used.cache_write * model.input * CACHE_WRITE_FACTOR
    ) / 1_000_000 + used.web_searches * WEB_SEARCH_FEE


def log_usage(
    job: str,
    provider: str,
    model_id: str,
    seconds: float,
    used: Usage | None,
    conn: sqlite3.Connection | None = None,
    *,
    requested: str | None = None,
) -> None:
    """One line for each call, answered or not; a call that used nothing known logs zeros.
    With *conn*, a call that used tokens is added to its month's count and cost.

    *model_id* is the model that answered and *requested* the one asked, when they can
    differ: a fallback model with no price of its own is priced as the one asked."""
    requested = requested or model_id

    def estimate_of(used: Usage) -> float | None:
        priced = cost(model_id, used)
        return cost(requested, used) if priced is None else priced

    if conn is not None and used is not None:
        _record(conn, provider, estimate_of(used) or 0.0, now_utc())
    used = used or Usage()
    estimate = estimate_of(used)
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
