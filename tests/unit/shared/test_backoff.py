"""Unit tests for ``mediaman.shared.backoff``: plain growth, capped growth and the refusal of
delays that would poison a schedule."""

from __future__ import annotations

import pytest

from mediaman.shared.backoff import ExponentialBackoff


class TestPlainBackoff:
    """Plain exponential backoff."""

    @pytest.fixture(autouse=True)
    def _setup(self, request):
        request.instance.b = ExponentialBackoff(base_seconds=60.0, max_seconds=1800.0)

    def test_first_attempt_returns_base(self):
        assert self.b.delay(1) == 60.0

    def test_second_attempt_doubles(self):
        assert self.b.delay(2) == 120.0

    def test_third_attempt_doubles_again(self):
        assert self.b.delay(3) == 240.0

    def test_growth_is_capped(self):
        # 60 * 2^5 = 1920 > 1800 — must be clamped.
        assert self.b.delay(6) == 1800.0

    def test_very_high_attempt_stays_at_cap(self):
        assert self.b.delay(100) == 1800.0

    def test_zero_attempts_returns_base(self):
        # n=0 → 2^max(0-1,0) = 2^0 = 1 → base * 1 = base.
        assert self.b.delay(0) == 60.0


class TestCappedGrowth:
    """Verify the cap applies at various base/max combinations."""

    def test_cap_at_one_step(self):
        b = ExponentialBackoff(base_seconds=100.0, max_seconds=100.0)
        for n in range(1, 10):
            assert b.delay(n) == 100.0

    def test_cap_matches_exact_power(self):
        # base=10, max=80: 10*2^3=80 — should hit cap at attempt 4.
        b = ExponentialBackoff(base_seconds=10.0, max_seconds=80.0)
        assert b.delay(4) == 80.0
        assert b.delay(5) == 80.0


class TestDelayFloatValidation:
    """NaN/inf/negative delay floats must be rejected at construction so
    they cannot poison the scheduler's ``min()`` sleep math later.
    """

    def test_nan_base_raises(self):
        with pytest.raises(ValueError, match="base_seconds must be finite"):
            ExponentialBackoff(float("nan"), 3600.0)

    def test_inf_base_raises(self):
        with pytest.raises(ValueError, match="base_seconds must be finite"):
            ExponentialBackoff(float("inf"), 3600.0)

    def test_negative_base_raises(self):
        with pytest.raises(ValueError, match="base_seconds must be finite"):
            ExponentialBackoff(-1.0, 3600.0)

    def test_inf_max_raises(self):
        with pytest.raises(ValueError, match="max_seconds must be finite"):
            ExponentialBackoff(60.0, float("inf"))

    def test_nan_max_raises(self):
        with pytest.raises(ValueError, match="max_seconds must be finite"):
            ExponentialBackoff(60.0, float("nan"))

    def test_max_below_base_raises(self):
        with pytest.raises(ValueError, match="must be >= base_seconds"):
            ExponentialBackoff(3600.0, 60.0)

    def test_negative_attempts_returns_base(self):
        # ``max(attempts - 1, 0)`` floors a negative attempt count.
        b = ExponentialBackoff(60.0, 3600.0)
        assert b.delay(-5) == 60.0
