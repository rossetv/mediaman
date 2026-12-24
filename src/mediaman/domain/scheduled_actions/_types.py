"""What a choice of keep duration comes to."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from mediaman.shared.scheduled_action_kinds import (
    ACTION_PROTECTED_FOREVER,
    ACTION_SNOOZED,
)


@dataclass(frozen=True, slots=True)
class KeepDecision:
    """Resolved outcome of a keep-duration choice.

    ``action`` is one of ``ACTION_PROTECTED_FOREVER`` /
    ``ACTION_SNOOZED``.  ``execute_at`` is the ISO UTC deadline for
    a finite snooze, ``None`` for forever.
    """

    action: str
    execute_at: str | None


def resolve_keep_decision(duration: str, *, days: int | None, now: datetime) -> KeepDecision:
    """Resolve the keep-duration ladder once.

    ``duration`` must be a
    value already validated against ``VALID_KEEP_DURATIONS``;
    ``days`` is the integer day count from the same lookup
    (``VALID_KEEP_DURATIONS[duration]``) — ``None`` only when
    ``duration == "forever"``.  Passing them separately rather than
    importing ``VALID_KEEP_DURATIONS`` here keeps Ring-2 services
    free of any Ring-3 ``web.models`` dependency.
    """
    if duration == "forever":
        return KeepDecision(ACTION_PROTECTED_FOREVER, None)
    if days is None:
        raise ValueError(
            f"resolve_keep_decision: duration={duration!r} is not 'forever' "
            "but days is None — caller must supply the day count"
        )
    execute_at = (now + timedelta(days=days)).isoformat()
    return KeepDecision(ACTION_SNOOZED, execute_at)
