"""The monthly spending cap: what the month has cost against what an admin allows."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from mediaman.domain.ai.client import OpenAIUnavailable
from mediaman.domain.ai.usage import month_usage
from mediaman.platform.db import write_transaction
from mediaman.shared.settings_reader import get_int_setting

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


#: How far the month has gone towards the cap, as admins are told of it: "warn" at WARN_AT of
#: it, "cap" once it is all spent.
Level = Literal["warn", "cap"]
LEVELS: tuple[Level, ...] = ("warn", "cap")


def level(conn: sqlite3.Connection, now: datetime) -> Level | None:
    """The level the month of *now* has reached; None under the warning or with no cap."""
    used = share(conn, now)
    if used is None or used < WARN_AT:
        return None
    return "cap" if used >= 1 else "warn"


def month_of(now: datetime) -> str:
    """The month of *now* (UTC) as YYYY-MM, as the budget's tables key it."""
    return now.astimezone(UTC).strftime("%Y-%m")


def dollars(amount: float) -> str:
    """An amount as the AI card says it: cents under $10, whole dollars above."""
    return f"${amount:.2f}" if amount < 10 else f"${round(amount)}"


def notice_line(at: Level, used: float, cap: int, resume: date) -> str:
    """The one line an admin is told when the month reaches *at*."""
    if at == "cap":
        return (
            f"This month’s {dollars(cap)} AI budget is spent. "
            f"New AI work is paused until {until_text(resume)}."
        )
    return (
        f"{dollars(used)} of this month’s {dollars(cap)} AI budget is spent. "
        f"New AI work pauses at {dollars(cap)}, until {until_text(resume)}."
    )


def notice_for(conn: sqlite3.Connection, username: str, now: datetime) -> dict[str, str] | None:
    """The pop-up *username* is due: its level and line, while the month has reached a level they
    have not dismissed; else None. Only ever asked for an admin."""
    at = level(conn, now)
    if at is None:
        return None
    seen = conn.execute(
        "SELECT 1 FROM ai_budget_seen s JOIN admin_users u ON u.id = s.user_id"
        " WHERE u.username = ? AND s.month = ? AND s.level = ?",
        (username, month_of(now), at),
    ).fetchone()
    if seen:
        return None
    line = notice_line(at, spent(conn, now), monthly_budget(conn), next_month(now))
    return {"level": at, "line": line}


def dismiss_notice(conn: sqlite3.Connection, username: str, at: Level, now: datetime) -> None:
    """Remember that *username* dismissed the pop-up of level *at* this month."""
    with write_transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO ai_budget_seen (user_id, month, level)"
            " SELECT id, ?, ? FROM admin_users WHERE username = ?",
            (month_of(now), at, username),
        )


#: How many times a month's mail is tried while the provider refuses it for every admin, and how
#: long apart.
MAIL_TRIES = 3
MAIL_RETRY_AFTER = timedelta(hours=1)


def claim_mail(conn: sqlite3.Connection, at: Level, now: datetime) -> bool:
    """Claim an attempt at the month's mail of level *at*: True for the one caller that may send
    it. A mail no admin has taken is claimed again an hour after its last attempt, up to
    MAIL_TRIES attempts."""
    stamp = now.astimezone(UTC)
    with write_transaction(conn):
        claimed = conn.execute(
            "INSERT OR IGNORE INTO ai_budget_mails (month, level, sent_at, tries)"
            " VALUES (?, ?, ?, 1)",
            (month_of(now), at, stamp.isoformat()),
        ).rowcount
        if not claimed:
            claimed = conn.execute(
                "UPDATE ai_budget_mails SET tries = tries + 1, sent_at = ?"
                " WHERE month = ? AND level = ? AND tries BETWEEN 1 AND ? AND sent_at <= ?",
                (
                    stamp.isoformat(),
                    month_of(now),
                    at,
                    MAIL_TRIES - 1,
                    (stamp - MAIL_RETRY_AFTER).isoformat(),
                ),
            ).rowcount
    return claimed == 1


@dataclass(frozen=True, slots=True)
class Settled:
    """How the month's mail stood before settle_mail, for unsettle_mail to put back."""

    tries: int
    warned: bool  # whether settling the cap's mail settled the warning too


def settle_mail(conn: sqlite3.Connection, at: Level, now: datetime) -> Settled:
    """Write down that admins have the month's claimed mail of level *at*, just before it goes:
    a restart in the middle then never sends it twice."""
    month, stamp = month_of(now), now.astimezone(UTC).isoformat()
    with write_transaction(conn):
        tries = conn.execute(
            "SELECT tries FROM ai_budget_mails WHERE month = ? AND level = ?", (month, at)
        ).fetchone()[0]
        conn.execute(
            "UPDATE ai_budget_mails SET tries = 0 WHERE month = ? AND level = ?", (month, at)
        )
        # The cap's mail says all the warning would: a warning is never sent after it.
        warned = at == "cap" and bool(
            conn.execute(
                "INSERT OR IGNORE INTO ai_budget_mails (month, level, sent_at)"
                " VALUES (?, 'warn', ?)",
                (month, stamp),
            ).rowcount
        )
    return Settled(tries, warned)


def unsettle_mail(conn: sqlite3.Connection, at: Level, now: datetime, was: Settled) -> None:
    """Undo settle_mail: every admin's mail was surely refused, so it is claimed again later."""
    month = month_of(now)
    with write_transaction(conn):
        conn.execute(
            "UPDATE ai_budget_mails SET tries = ? WHERE month = ? AND level = ?",
            (was.tries, month, at),
        )
        if was.warned:
            conn.execute("DELETE FROM ai_budget_mails WHERE month = ? AND level = 'warn'", (month,))
