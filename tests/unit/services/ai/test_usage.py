"""Tests for the estimated cost of a call, and the count of each month's calls."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mediaman.services.ai import usage
from mediaman.services.ai.usage import Usage, cost


@pytest.mark.parametrize(
    ("model", "used", "dollars"),
    [
        # A million of each kind, priced alone.
        ("claude-opus-5-5", Usage(input=1_000_000), 4.00),
        ("claude-opus-5-5", Usage(output=1_000_000), 20.00),
        ("claude-opus-5-5", Usage(cache_read=1_000_000), 0.20),
        # A cache write costs a quarter more than the same tokens read fresh.
        ("claude-opus-5-5", Usage(cache_write=1_000_000), 5.00),
        ("gpt-6.1-terra", Usage(input=500_000, output=100_000, cache_read=2_000_000), 1.10),
    ],
)
def test_cost_prices_each_kind_of_token_at_the_models_rate(model, used, dollars):
    assert cost(model, used) == pytest.approx(dollars)


def test_a_model_with_no_known_price_has_no_estimate():
    assert cost("claude-future-9", Usage(input=1_000)) is None


@pytest.mark.parametrize(
    ("model", "dollars"),
    [
        # A million fresh, a million read from the cache at a tenth, a million written at 1.25x.
        ("claude-opus-5", 5.00 + 25.00 + 0.50 + 6.25),
        ("claude-opus-4-8", 5.00 + 25.00 + 0.50 + 6.25),
        ("claude-sonnet-5", 2.00 + 10.00 + 0.20 + 2.50),
    ],
)
def test_a_model_anthropic_may_fall_back_to_is_priced_at_its_own_rate(model, dollars):
    used = Usage(input=1_000_000, output=1_000_000, cache_read=1_000_000, cache_write=1_000_000)
    assert cost(model, used) == pytest.approx(dollars)


def test_each_web_search_adds_its_fee_of_ten_dollars_a_thousand():
    assert cost("claude-opus-5-5", Usage(input=1_000_000, web_searches=3)) == pytest.approx(4.03)


NOON = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


@pytest.fixture
def at_noon(monkeypatch):
    monkeypatch.setattr(usage, "now_utc", lambda: NOON)


def test_each_call_with_usage_adds_to_its_providers_count_and_cost_this_month(conn, at_noon):
    usage.log_usage("picks", "anthropic", "claude-opus-5-5", 1.0, Usage(input=1_000_000), conn)
    usage.log_usage("answer", "anthropic", "claude-opus-5-5", 1.0, Usage(output=100_000), conn)
    usage.log_usage("picks", "openai", "gpt-6.1-terra", 1.0, Usage(input=1_000_000), conn)

    month = usage.month_usage(conn, NOON)
    assert month["anthropic"]["calls"] == 2
    assert month["anthropic"]["cost_usd"] == pytest.approx(6.00)
    assert month["openai"] == {"calls": 1, "cost_usd": pytest.approx(1.00)}


def test_a_call_that_used_nothing_known_is_not_counted(conn, at_noon):
    usage.log_usage("picks", "openai", "gpt-6.1-terra", 1.0, None, conn)
    assert usage.month_usage(conn, NOON) == {}


def test_last_months_calls_are_not_this_months(conn, at_noon):
    usage.log_usage("picks", "openai", "gpt-6.1-terra", 1.0, Usage(input=10), conn)
    assert usage.month_usage(conn, datetime(2027, 1, 1, 0, 0, tzinfo=UTC)) == {}


def test_a_count_that_cannot_be_written_does_not_fail_the_call(conn, at_noon):
    conn.execute("DROP TABLE ai_usage")
    usage.log_usage("picks", "openai", "gpt-6.1-terra", 1.0, Usage(input=10), conn)
