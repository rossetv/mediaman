"""The monthly spending cap: what the month has cost against what an admin allows."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime

from mediaman.services.ai.usage import month_usage
from mediaman.services.infra import get_int_setting
from mediaman.services.openai.client import OpenAIUnavailable

SETTING = "ai_monthly_budget"
#: Whole US dollars a month. 0 takes the cap away.
DEFAULT = 200
HIGHEST = 100_000
#: The share of the cap at which admins are warned.
WARN_AT = 0.8


class AIPaused(OpenAIUnavailable):
    """The month's cap is spent: no new AI work until *until*."""

    def __init__(self, until: date) -> None:
        super().__init__()
        self.until = until


def monthly_budget(conn: sqlite3.Connection) -> int:
    """The cap in force in dollars, held to its bounds; 0 for none."""
    return max(0, min(HIGHEST, get_int_setting(conn, SETTING, default=DEFAULT)))


def spent(conn: sqlite3.Connection, now: datetime) -> float:
    """The estimated cost of the month of *now* (UTC) on every provider together."""
    return sum(u["cost_usd"] for u in month_usage(conn, now.astimezone(UTC)).values())


def share(conn: sqlite3.Connection, now: datetime) -> float | None:
    """How much of the cap the month has spent, 1.0 being all of it; None with no cap."""
    cap = monthly_budget(conn)
    return spent(conn, now) / cap if cap else None


def next_month(now: datetime) -> date:
    """The first day of the month after the one of *now* (UTC)."""
    now = now.astimezone(UTC)
    return date(now.year + (now.month == 12), now.month % 12 + 1, 1)


def paused_until(conn: sqlite3.Connection, now: datetime) -> date | None:
    """The day new AI work may start again, or None while the cap is not spent."""
    used = share(conn, now)
    return next_month(now) if used is not None and used >= 1 else None


def warns(conn: sqlite3.Connection, now: datetime) -> bool:
    """Whether the month has spent enough of the cap to tell admins."""
    used = share(conn, now)
    return used is not None and used >= WARN_AT


def until_text(day: date) -> str:
    """A day as people say it: "1 January"."""
    return f"{day.day} {day.strftime('%B')}"


def resumes(conn: sqlite3.Connection, now: datetime) -> str | None:
    """When new AI work starts again, as people say it, while it is paused; else None."""
    day = paused_until(conn, now)
    return None if day is None else until_text(day)
