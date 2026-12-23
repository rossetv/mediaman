"""The mail that warns each admin 30, 14 and 7 days before a Usenet indexer expires."""

from __future__ import annotations

import logging
import sqlite3
from datetime import date, datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.mail.choices import admin_addresses
from mediaman.domain.mail.email_change import mail_template, send_logged
from mediaman.domain.mail.links import site_of
from mediaman.domain.mail.provider import load_mailer
from mediaman.domain.mail.sending import one_line
from mediaman.shared.format import mask_email
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)


def _settings_page(place: str = "") -> str:
    """Settings' Downloading page, or the *place* in it, through sign-in for an admin signed out.
    Opening it changes nothing."""
    return "/login?next=" + quote(f"/?you=settings/downloading{place}", safe="")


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


def _days(days: int) -> str:
    return {0: "Today", 1: "Tomorrow"}.get(days, f"{days} days")


# The engine is imported where it is used: an app with the engine off loads none of it.
def _sent_key(to: str, indexer_id: int, expires_on: str) -> str:
    from mediaman.domain.engine.config_store import EXPIRY_SENT_PREFIX

    return f"{EXPIRY_SENT_PREFIX}{indexer_id}:{expires_on}:{to.lower()}"


def _had(conn: sqlite3.Connection, to: str, indexer_id: int, expires_on: str, mark: int) -> bool:
    """Whether *to* was mailed this mark, or a nearer one, for this date of the indexer. It
    outlasts the date being cleared or changed, so typing it again mails nothing twice."""
    row = conn.execute(
        "SELECT value FROM engine_meta WHERE key = ?", (_sent_key(to, indexer_id, expires_on),)
    ).fetchone()
    return row is not None and int(row[0]) <= mark


def _write_down(conn: sqlite3.Connection, marks: dict[str, str | None]) -> dict[str, str | None]:
    """Keep each of *marks*, a record's key and its mark, None for no record; returns what was
    there before, which given back undoes it."""
    before: dict[str, str | None] = {}
    with conn:
        for key, mark in marks.items():
            row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (key,)).fetchone()
            before[key] = row[0] if row else None
            if mark is None:
                conn.execute("DELETE FROM engine_meta WHERE key = ?", (key,))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", (key, mark)
                )
    return before


def _drop_old_records(conn: sqlite3.Connection, today: date) -> None:
    """Forget who was mailed about a date more than a year past: it is never mailed again, and
    the record holds an address."""
    from mediaman.domain.engine.config_store import EXPIRY_SENT_PREFIX

    # The date follows the colon after the indexer id.
    start = len(EXPIRY_SENT_PREFIX) + 1
    with conn:
        conn.execute(
            "DELETE FROM engine_meta WHERE key LIKE ?"
            " AND substr(key, ? + instr(substr(key, ?), ':'), 10) < ?",
            (f"{EXPIRY_SENT_PREFIX}%", start, start, (today - timedelta(days=365)).isoformat()),
        )


def mail_expiring_indexers(
    conn: sqlite3.Connection, secret_key: str, today: date | None = None
) -> int:
    """One mail to every admin with an address for the indexers that have reached a mark not yet
    mailed to them; returns how many the provider took. Marks passed while nothing ran are one
    mail. The next check tries again for an admin whose mail was not taken."""
    # With downloads off there is no Downloading page to act on.
    if engine_mode() == "off":
        return 0
    from mediaman.domain.engine.config_store import EXPIRY_MARKS

    today = today or local_today(conn)
    _drop_old_records(conn, today)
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
    site = site_of(get_string_setting(conn, "base_url", secret_key=secret_key))
    sent = 0
    for to in admins:
        theirs = [d for d in due if not _had(conn, to, d[0]["id"], d[0]["expires_on"], d[1])]
        if not theirs:
            continue
        shown = [
            {
                "name": row["name"],
                "date": f"{expires.day} {expires:%B %Y}",
                "when": _when(days),
                "days": _days(days),
                "url": f"{site}{_settings_page(f'/indexer-{row["id"]}')}" if site else "",
            }
            for row, _, expires, days in theirs
        ]
        if len(theirs) == 1:
            row, _, _, days = theirs[0]
            subject = f"{one_line(row['name'])} ends {_when(days)}"
            preview = "Renew it, then enter the new date into mediaman."
            url = shown[0]["url"]
        else:
            subject = f"{len(theirs)} indexers are ending soon"
            preview = ", ".join(f"{row['name']} {_when(days)}" for row, _, _, days in theirs) + "."
            url = f"{site}{_settings_page()}" if site else ""
        html = mail_template("indexer_expiry.html").render(
            subject=subject, preview=preview, indexers=shown, url=url, site=site
        )
        # Written down before it goes, so that a restart in the middle never sends it twice.
        try:
            before = _write_down(
                conn,
                {
                    _sent_key(to, row["id"], row["expires_on"]): str(mark)
                    for row, mark, _, _ in theirs
                },
            )
        except sqlite3.Error:
            logger.exception("mail.indexer_expiry_not_recorded to=%s", mask_email(to))
            continue
        if send_logged(mailer, to, subject, html, "indexer_expiry"):
            sent += 1
            continue
        try:
            _write_down(conn, before)
        except sqlite3.Error:
            logger.exception("mail.indexer_expiry_not_taken_back to=%s", mask_email(to))
    with conn:
        for row, mark, _, _ in due:
            if all(_had(conn, to, row["id"], row["expires_on"], mark) for to in admins):
                # Not for a date that was changed while the mail went out.
                conn.execute(
                    "UPDATE engine_indexers SET expiry_notice = ? WHERE id = ? AND expires_on = ?",
                    (mark, row["id"], row["expires_on"]),
                )
    logger.info("mail.indexer_expiry indexers=%d sent=%d", len(due), sent)
    return sent
