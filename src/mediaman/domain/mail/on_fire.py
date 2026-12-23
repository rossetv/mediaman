"""The one mail each fire sends the admins, once the banner has stood for an hour."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote

from mediaman.domain.engine import on_fire
from mediaman.domain.engine.health_check import kept_json
from mediaman.domain.engine.problems import Problem
from mediaman.domain.mail.choices import admin_addresses
from mediaman.domain.mail.email_change import mail_template, send_logged
from mediaman.domain.mail.links import site_of
from mediaman.domain.mail.provider import load_mailer
from mediaman.platform.db import write_transaction
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import parse_iso_utc

#: The key in engine_meta: by the banner's sentence, since when it has stood, when it was last
#: seen, who has its mail and how often each address was tried.
_KEY = "on_fire_mail"
# An hour, less what the job's ticks are out by.
_WAIT = timedelta(minutes=59)
_SAME_FIRE = timedelta(hours=24)
# An address the server refuses would else be tried as long as the fire lasts.
_TRIES = 3


def mail_on_fire(
    conn: sqlite3.Connection, secret_key: str, found: Iterable[Problem] | None, now: datetime
) -> None:
    """Mail the admins what the banner says once it has stood long enough, by health's *found*."""
    fire = on_fire.call(conn, found, now)
    # With health unread only Plex's fire can be known to be out: it is asked apart.
    unread = fire is None and found is None
    mailer = load_mailer(conn, secret_key) if fire else None
    cause = fire.text if fire else ""
    due: list[str] = []
    # Who gets it is written down before it goes, so that it never goes twice.
    with write_transaction(conn):
        kept = kept_json(conn, _KEY)
        recent = {
            text
            for text, f in kept.items()
            if (seen := parse_iso_utc(f["seen"])) and now - seen < _SAME_FIRE
        }
        fires: dict[str, dict[str, Any]]
        fires = {t: {**kept[t], "since": None} for t in recent if t != cause and kept[t]["tries"]}
        if unread:
            plex = on_fire.worst((), {"plex"})
            out = (
                {plex.text} if plex and "plex" not in kept_json(conn, on_fire.SILENT_KEY) else set()
            )
            fires = {t: f for t, f in kept.items() if t not in out} | {
                t: f for t, f in fires.items() if t in out
            }
        if fire:
            was = kept.get(cause)
            if was and not was["since"] and cause not in recent:
                was = None
            to, tries = (was["to"], was["tries"]) if was else ([], {})
            since = (was and was["since"]) or now.isoformat()
            began = parse_iso_utc(since)
            if mailer and began and now - began >= _WAIT:
                admins = dict.fromkeys(admin_addresses(conn))
                due = [a for a in admins if a not in to and tries.get(a, 0) < _TRIES]
            tries = tries | {a: tries.get(a, 0) + 1 for a in due}
            fires[cause] = {"since": since, "seen": now.isoformat(), "to": to + due, "tries": tries}
        _keep(conn, fires)
    if not (fire and mailer and due):
        return
    site = site_of(get_string_setting(conn, "base_url", secret_key=secret_key))
    subject = "mediaman needs you"
    html = mail_template("on_fire.html").render(
        subject=subject,
        preview=fire.text,
        url=f"{site}/login?next={quote('/?you=' + fire.href[1:], safe='')}" if site else "",
        site=site,
    )
    failed = [to for to in due if not send_logged(mailer, to, subject, html, "on_fire")]
    if failed:
        with write_transaction(conn):
            fires = kept_json(conn, _KEY)
            if cause in fires:
                fires[cause]["to"] = [a for a in fires[cause]["to"] if a not in failed]
                _keep(conn, fires)


def _keep(conn: sqlite3.Connection, fires: dict[str, Any]) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", (_KEY, json.dumps(fires))
    )
