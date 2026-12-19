"""Human-readable display formatters for ``scheduled_actions`` values.

Pure functions that convert stored DB values to display strings — no DB
access, no side effects.  Kept in a dedicated module so the keep-page
templates can import only the display layer without pulling in the DB
and token machinery.
"""

from __future__ import annotations

from mediaman.shared.format import relative_day_label
from mediaman.shared.scheduled_action_kinds import ACTION_PROTECTED_FOREVER
from mediaman.shared.time import now_utc, parse_iso_strict_utc


def format_expiry(action: str | None, execute_at: str | None) -> str:
    """Return a human-readable expiry string for a protected item.

    * ``"Forever"`` for ``protected_forever``.
    * ``"Expires today"`` / ``"Expires tomorrow"`` / ``"Expires in N days"``
      for snoozed items with a parseable future deadline.
    * ``"Unknown"`` for missing or unparseable deadlines.
    """
    if action == ACTION_PROTECTED_FOREVER:
        return "Forever"
    dt = parse_iso_strict_utc(execute_at)
    if dt is None:
        return "Unknown"
    return relative_day_label(
        dt,
        now=now_utc(),
        today="Expires today",
        tomorrow="Expires tomorrow",
        future=lambda days: f"Expires in {days} days",
    )
