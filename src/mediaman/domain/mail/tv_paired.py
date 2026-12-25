"""The mail a person is sent when a TV is paired with their account."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mediaman.domain.auth.password_hash import get_user_email
from mediaman.domain.mail.email_change import mail_template, send_logged
from mediaman.domain.mail.links import signed_in_url, site_of
from mediaman.domain.mail.provider import load_mailer
from mediaman.platform.db import close_db, get_db
from mediaman.platform.rate_limit.ip_resolver import Seen
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

_SUBJECT = "A TV was paired with your account"
# A new TV is named only after it is paired: the mail waits about a minute for that.
_LOOKS = 20
_EVERY_S = 3
_sleep = time.sleep


def mail_tv_paired(
    username: str,
    *,
    name: Callable[[], str | None],
    came_from: Seen | None,
    elsewhere: bool,
    secret_key: str,
) -> None:
    """Tell *username* of the TV, in a thread of its own: the pairing neither waits for the mail
    nor fails with it.

    *name* is asked until it gives one, then, or after about a minute, the mail goes.
    """
    threading.Thread(
        target=_send,
        args=(username, name, came_from, elsewhere, secret_key, now_utc()),
        name="tv-paired-mail",
        daemon=True,
    ).start()


def _send(
    username: str,
    name: Callable[[], str | None],
    came_from: Seen | None,
    elsewhere: bool,
    secret_key: str,
    paired_at: datetime,
) -> None:
    try:
        conn = get_db()
        to = (get_user_email(conn, username) or "").strip()
        if not to:
            logger.info("mail.tv_paired not sent: the person has no address")
            return
        mailer = load_mailer(conn, secret_key)
        if mailer is None:
            logger.info("mail.tv_paired not sent: no mail is set up")
            return
        base_url = get_string_setting(conn, "base_url", secret_key=secret_key)
        called = _awaited(name) or "not named yet"
        where = str(came_from.address) if came_from else "an unknown network"
        said = f"You paired a TV, {called}, on {_when(conn, paired_at)}, from {where}."
        html = mail_template("tv_paired.html").render(
            subject=_SUBJECT,
            preview=said,
            said=said,
            elsewhere=elsewhere,
            url=signed_in_url(base_url, "devices"),
            site=site_of(base_url),
        )
        send_logged(mailer, to, _SUBJECT, html, "tv_paired")
    except Exception:  # rationale: the pairing stands, and nobody is left to tell but the log.
        logger.exception("mail.tv_paired failed")
    finally:
        close_db()


def _awaited(name: Callable[[], str | None]) -> str | None:
    for _ in range(_LOOKS):
        if called := name():
            return called
        _sleep(_EVERY_S)
    return name()


def _when(conn: sqlite3.Connection, at: datetime) -> str:
    """*at* as people say it, in the time zone of the daily jobs, with the zone."""
    try:
        zone = ZoneInfo(get_string_setting(conn, "scan_timezone", default="UTC").strip())
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    local = at.astimezone(zone)
    return f"{local.day} {local:%B %Y} at {local:%H:%M %Z}"
