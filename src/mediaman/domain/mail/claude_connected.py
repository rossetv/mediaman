"""The mail a person is sent when a Claude is connected to their account, and the sending of it,
which the other mails about their sign-in share."""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mediaman.domain.auth.password_hash import get_user_email
from mediaman.domain.mail.email_change import mail_template, send_logged
from mediaman.domain.mail.links import site_of
from mediaman.domain.mail.provider import load_mailer
from mediaman.platform.db import close_db, get_db
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)


def mail_claude_connected(username: str, *, name: str, secret_key: str) -> None:
    """Tell *username* that the Claude called *name* was connected to their account."""
    mail_about_sign_in(
        username,
        what="claude_connected",
        subject="Claude was connected to your account",
        happened=f"{name} was connected to your account",
        page="profile",
        secret_key=secret_key,
    )


def mail_about_sign_in(
    username: str, *, what: str, subject: str, happened: str, page: str, secret_key: str
) -> None:
    """Send *username* the mail of the template *what*, in a thread of its own: what caused it
    neither waits for the mail nor fails with it.

    The mail says *happened* and when, and links to *page*, an address of the person's own pane.
    """
    threading.Thread(
        target=_send,
        args=(username, what, subject, happened, page, secret_key, now_utc()),
        name=f"{what}-mail",
        daemon=True,
    ).start()


def _send(
    username: str,
    what: str,
    subject: str,
    happened: str,
    page: str,
    secret_key: str,
    at: datetime,
) -> None:
    try:
        conn = get_db()
        to = (get_user_email(conn, username) or "").strip()
        if not to:
            logger.info("mail.%s not sent: the person has no address", what)
            return
        mailer = load_mailer(conn, secret_key)
        if mailer is None:
            logger.info("mail.%s not sent: no mail is set up", what)
            return
        site = site_of(get_string_setting(conn, "base_url", secret_key=secret_key))
        try:
            zone = ZoneInfo(get_string_setting(conn, "scan_timezone", default="UTC").strip())
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("UTC")
        local = at.astimezone(zone)
        said = f"{happened} on {local.day} {local:%B %Y} at {local:%H:%M %Z}."
        html = mail_template(f"{what}.html").render(
            subject=subject,
            preview=said,
            said=said,
            url=f"{site}/login?next={quote('/?you=' + page, safe='')}" if site else "",
            site=site,
        )
        send_logged(mailer, to, subject, html, what)
    except Exception:  # rationale: what it tells of stands, and only the log is left to tell.
        logger.exception("mail.%s failed", what)
    finally:
        close_db()
