"""The mail each admin is sent once a month when AI spending reaches 80% of its cap, and once
more when it reaches the cap."""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from urllib.parse import quote

from mediaman.core.time import now_utc
from mediaman.services.ai.budget import (
    claim_mail,
    dollars,
    level,
    month_of,
    monthly_budget,
    next_month,
    release_mail,
    spent,
    until_text,
)
from mediaman.services.infra import get_string_setting
from mediaman.services.mail.email_change import mail_template, send_logged
from mediaman.services.mail.provider import load_mailer

logger = logging.getLogger(__name__)

#: Settings' AI card, through sign-in for an admin signed out.
_AI_SETTINGS = "/login?next=" + quote("/?you=settings/integrations/ai", safe="")

#: The months and levels whose unusable mail settings were already warned of, so a check every
#: few minutes does not repeat it.
_unusable_told: set[tuple[str, str]] = set()

_SUBJECTS = {
    "warn": "mediaman’s AI spending is near this month’s limit",
    "cap": "mediaman’s AI spending has reached this month’s limit",
}


def mail_budget_levels(
    conn: sqlite3.Connection, secret_key: str, now: datetime | None = None
) -> int:
    """Mail every admin with an address once the month reaches a level not yet mailed: how many
    mails the provider took. Nothing is claimed while there is no one to send to, so
    the mail still goes once mail is set up or an admin adds an address."""
    now = now or now_utc()
    at = level(conn, now)
    if at is None:
        return 0
    told = (month_of(now), at)
    quiet = told in _unusable_told
    mailer = load_mailer(
        conn, secret_key, unusable_level=logging.DEBUG if quiet else logging.WARNING
    )
    if mailer is None:
        _unusable_told.add(told)
        return 0
    admins = [
        row[0]
        for row in conn.execute(
            "SELECT email FROM admin_users WHERE role = 'admin' AND TRIM(COALESCE(email, '')) != ''"
        )
    ]
    if not admins or not claim_mail(conn, at, now):
        return 0
    sent = 0
    try:
        site = get_string_setting(conn, "base_url", secret_key=secret_key).strip().rstrip("/")
        if not site.lower().startswith(("http://", "https://")):
            site = ""
        html = mail_template("ai_budget.html").render(
            level=at,
            spent=dollars(spent(conn, now)),
            cap=dollars(monthly_budget(conn)),
            until=until_text(next_month(now)),
            url=f"{site}{_AI_SETTINGS}" if site else "",
            site=site,
        )
        for to in admins:
            sent += send_logged(mailer, to, _SUBJECTS[at], html, f"ai_budget_{at}")
    finally:
        # Once any admin has it, the month's mail of this level is never sent again.
        if not sent:
            release_mail(conn, at, now)
    logger.info("mail.ai_budget level=%s admins=%d sent=%d", at, len(admins), sent)
    return sent
