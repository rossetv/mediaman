"""Tests for the estimated cost of a call."""

from __future__ import annotations

import pytest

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
    assert cost("claude-opus-4-8", Usage(input=1_000)) is None


def test_each_web_search_adds_its_fee_of_ten_dollars_a_thousand():
    assert cost("claude-opus-5-5", Usage(input=1_000_000, web_searches=3)) == pytest.approx(4.03)
