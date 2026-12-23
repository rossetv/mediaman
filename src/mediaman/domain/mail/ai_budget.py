"""The mail each admin is sent once a month when AI spending reaches 80% of its cap, and once
more when it reaches the cap."""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from urllib.parse import quote

from mediaman.domain.ai.budget import (
    claim_mail,
    dollars,
    level,
    month_of,
    monthly_budget,
    next_month,
    settle_mail,
    spent,
    unsettle_mail,
    until_text,
)
from mediaman.domain.mail.choices import admin_addresses
from mediaman.domain.mail.email_change import mail_template, send_logged
from mediaman.domain.mail.links import site_of
from mediaman.domain.mail.provider import load_mailer
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

#: Settings' AI card, through sign-in for an admin signed out.
_AI_SETTINGS = "/login?next=" + quote("/?you=settings/integrations/ai", safe="")

#: The months and levels whose unusable mail settings were already warned of, so a check every
#: few minutes does not repeat it.
_unusable_told: set[tuple[str, str]] = set()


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
    admins = admin_addresses(conn)
    if not admins or not claim_mail(conn, at, now):
        return 0
    sent = 0
    site = site_of(get_string_setting(conn, "base_url", secret_key=secret_key))
    used, budget = spent(conn, now), monthly_budget(conn)
    cap, until = dollars(budget), until_text(next_month(now))
    if at == "cap":
        subject = f"AI is paused until {until}"
        preview = f"It has spent its {cap} for this month."
        if site:
            preview += " Raise the limit to turn it back on."
    else:
        subject = "AI is close to its monthly limit"
        preview = (
            f"{dollars(used)} of {cap} is used. New picks and answers in search pause at the limit."
        )
    html = mail_template("ai_budget.html").render(
        subject=subject,
        preview=preview,
        level=at,
        spent=dollars(used),
        cap=cap,
        percent=min(100, round(100 * used / budget)) if budget else 100,
        until=until,
        url=f"{site}{_AI_SETTINGS}" if site else "",
        site=site,
    )
    before = settle_mail(conn, at, now)
    for to in admins:
        sent += send_logged(mailer, to, subject, html, f"ai_budget_{at}")
    # One refused for every admin stays claimed: the next try is an hour on, the last the third.
    if not sent:
        unsettle_mail(conn, at, now, before)
    logger.info("mail.ai_budget level=%s admins=%d sent=%d", at, len(admins), sent)
    return sent
