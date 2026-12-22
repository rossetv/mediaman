"""Capped exponential backoff delays.

Stdlib only, no I/O, no imports from other mediaman modules.
"""

from __future__ import annotations

import math


class ExponentialBackoff:
    """Compute capped exponential backoff delays.

    Args:
        base_seconds: The delay after the first failure (attempts == 1).
        max_seconds: The hard ceiling on any returned delay.

    Example::

        backoff = ExponentialBackoff(60.0, 1800.0)
        backoff.delay(1)  # 60.0
        backoff.delay(2)  # 120.0
        backoff.delay(6)  # 1800.0 (capped)
    """

    def __init__(self, base_seconds: float, max_seconds: float) -> None:
        # Reject NaN/inf and negatives on the delay floats. A NaN base
        # poisons every ``min()`` (NaN comparisons are False), silently
        # corrupting the scheduler's sleep math; an inf ceiling defeats the
        # cap. Validate at construction so the failure surfaces at the call
        # site rather than as a mystery sleep much later.
        if not math.isfinite(base_seconds) or base_seconds < 0.0:
            raise ValueError(f"base_seconds must be finite and >= 0, got {base_seconds!r}")
        if not math.isfinite(max_seconds) or max_seconds < 0.0:
            raise ValueError(f"max_seconds must be finite and >= 0, got {max_seconds!r}")
        if max_seconds < base_seconds:
            raise ValueError(
                f"max_seconds ({max_seconds!r}) must be >= base_seconds ({base_seconds!r})"
            )
        self._base = base_seconds
        self._max = max_seconds

    def delay(self, attempts: int) -> float:
        """Return the delay in seconds after *attempts* failures: ``base_seconds`` for the
        first (and for any count below it), doubled by each one after, up to ``max_seconds``."""
        return min(self._base * 2.0 ** max(attempts - 1, 0), self._max)
