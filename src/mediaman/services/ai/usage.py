"""What each call to a model used, and an estimate of what it cost, in one log line."""

from __future__ import annotations

import logging
from dataclasses import dataclass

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


def log_usage(job: str, provider: str, model_id: str, seconds: float, used: Usage | None) -> None:
    """One line for each call, answered or not; a call that used nothing known logs zeros."""
    used = used or Usage()
    estimate = cost(model_id, used)
    logger.info(
        "AI usage job=%s provider=%s model=%s seconds=%.1f input=%d output=%d "
        "cache_read=%d cache_write=%d reasoning=%s web_searches=%d cost_usd=%s",
        job,
        provider,
        model_id,
        seconds,
        used.input,
        used.output,
        used.cache_read,
        used.cache_write,
        "-" if used.reasoning is None else used.reasoning,
        used.web_searches,
        "-" if estimate is None else f"{estimate:.6f}",
    )
