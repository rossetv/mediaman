"""resolve_keep_decision raises ValueError, not AssertionError, for a duration with no days."""

from __future__ import annotations

import pytest


class TestResolveKeepDecisionValidation:
    """Domain validation must use ValueError, not assert."""

    def test_raises_value_error_when_days_none_for_non_forever(self):
        from datetime import UTC, datetime

        from mediaman.domain.scheduled_actions._types import resolve_keep_decision

        with pytest.raises(ValueError, match="days is None"):
            resolve_keep_decision(
                "30 days",
                days=None,
                now=datetime.now(UTC),
            )

    def test_does_not_raise_for_forever_with_days_none(self):
        """forever + days=None is the normal path — must not raise."""
        from datetime import UTC, datetime

        from mediaman.domain.scheduled_actions._types import resolve_keep_decision

        decision = resolve_keep_decision("forever", days=None, now=datetime.now(UTC))
        assert decision.execute_at is None

    def test_raises_not_assertion_error(self):
        """The exception must be ValueError, not AssertionError, so -O builds are safe."""
        from datetime import UTC, datetime

        from mediaman.domain.scheduled_actions._types import resolve_keep_decision

        with pytest.raises(ValueError):
            resolve_keep_decision("7 days", days=None, now=datetime.now(UTC))

        # Explicitly confirm it is NOT an AssertionError
        try:
            resolve_keep_decision("7 days", days=None, now=datetime.now(UTC))
        except ValueError:
            pass
        except AssertionError:
            pytest.fail("resolve_keep_decision raised AssertionError; must raise ValueError")
