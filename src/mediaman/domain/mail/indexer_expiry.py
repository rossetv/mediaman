"""The mail that warns each admin 30, 14 and 7 days before a Usenet indexer expires."""

from __future__ import annotations

import logging
import sqlite3
from datetime import date, datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mediaman.domain.engine.config_store import EXPIRY_MARKS
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.mail.choices import admin_addresses
from mediaman.domain.mail.email_change import mail_template, send_logged
from mediaman.domain.mail.provider import load_mailer
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

#: Settings' Indexers section, through sign-in for an admin signed out.
_INDEXER_SETTINGS = "/login?next=" + quote("/?you=settings/indexers", safe="")


def local_today(conn: sqlite3.Connection, now: datetime | None = None) -> date:
    """Today in the time zone of the daily jobs, as Settings has it."""
    name = get_string_setting(conn, "scan_timezone", default="UTC").strip()
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    return (now or now_utc()).astimezone(zone).date()


def _when(days: int) -> str:
    return {0: "today", 1: "tomorrow"}.get(days, f"in {days} days")


def mail_expiring_indexers(
    conn: sqlite3.Connection, secret_key: str, today: date | None = None
) -> int:
    """One mail to every admin with an address for the indexers that have reached a mark not yet
    mailed; returns how many the provider took. Marks passed while nothing ran are one mail.
    Unless one is taken, the next check tries again."""
    # With downloads off there is no Indexers section to act on.
    if engine_mode() == "off":
        return 0
    today = today or local_today(conn)
    due = []
    for row in conn.execute(
        "SELECT id, name, expires_on, expiry_notice FROM engine_indexers"
        " WHERE enabled = 1 AND expires_on IS NOT NULL ORDER BY expires_on, name"
    ).fetchall():
        expires = date.fromisoformat(row["expires_on"])
        days = (expires - today).days
        mark = min((m for m in EXPIRY_MARKS if days <= m), default=None)
        mailed = row["expiry_notice"]
        if days >= 0 and mark is not None and (mailed is None or mark < mailed):
            due.append((row, mark, expires, days))
    if not due:
        return 0
    mailer = load_mailer(conn, secret_key)
    admins = admin_addresses(conn)
    if mailer is None or not admins:
        return 0
    site = get_string_setting(conn, "base_url", secret_key=secret_key).strip().rstrip("/")
    if not site.lower().startswith(("http://", "https://")):
        site = ""
    html = mail_template("indexer_expiry.html").render(
        indexers=[
            {"name": row["name"], "date": f"{expires.day} {expires:%b %Y}", "when": _when(days)}
            for row, _, expires, days in due
        ],
        url=f"{site}{_INDEXER_SETTINGS}" if site else "",
        site=site,
    )
    subject = (
        "A mediaman indexer expires soon"
        if len(due) == 1
        else f"{len(due)} mediaman indexers expire soon"
    )
    sent = sum(send_logged(mailer, to, subject, html, "indexer_expiry") for to in admins)
    if sent:
        with conn:
            # Not one whose date was changed while the mail went out.
            conn.executemany(
                "UPDATE engine_indexers SET expiry_notice = ? WHERE id = ? AND expires_on = ?",
                [(mark, row["id"], row["expires_on"]) for row, mark, _, _ in due],
            )
    logger.info("mail.indexer_expiry indexers=%d sent=%d", len(due), sent)
    return sent
