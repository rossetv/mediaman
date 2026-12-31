"""The mails about a disk, to every admin: asked about, counted as gone, safe to unplug."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from datetime import datetime
from typing import Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.mail.choices import admin_addresses
from mediaman.domain.mail.email_change import mail_template, send_logged
from mediaman.domain.mail.links import site_of
from mediaman.domain.mail.provider import load_mailer
from mediaman.domain.mail.sending import one_line
from mediaman.platform.db import write_transaction
from mediaman.shared.format import mask_email
from mediaman.shared.settings_reader import get_string_setting

logger = logging.getLogger(__name__)

#: The key in engine_meta of each mail that went: which, for what, and to whom.
_SENT_PREFIX = "disks:mail:"
# What stays on a disk can be every video of a folder mediaman never looked after.
_NAMED = 10


def send(
    conn: sqlite3.Connection,
    secret_key: str,
    what: Literal["asked", "gone", "unplug"],
    disk_name: str,
    *,
    once: str,
    on: datetime | None = None,
    kept: int = 0,
    partly: int = 0,
    others: int = 0,
    stays: Sequence[tuple[Sequence[str], str]] = (),
    now: datetime,
) -> None:
    """Mail each admin *what* happened to the disk, once for *once*: ``<disk id>:<since when>``,
    the start of the absence or of the emptying. *asked* also needs *on*, when the disk counts as
    gone; *unplug* names what *stays*, where not all could be moved, as names and why. A mail the provider did not
    take goes on the next call."""
    mailer = load_mailer(conn, secret_key)
    admins = admin_addresses(conn)
    if mailer is None or not admins:
        return
    name = one_line(disk_name)
    if what == "asked":
        assert on is not None
        zone = _zone(conn)
        since = datetime.fromisoformat(once.partition(":")[2]).astimezone(zone)
        gone = on.astimezone(zone)
        subject = f"Is {name} coming back?"
        said = (
            f"{name} has been away since {since:%H:%M} on {since.day} {since:%B}. Without an"
            f" answer, mediaman counts it as gone, not before {gone:%A} {gone.day} {gone:%B}."
            " Its titles are back once it is, and nothing is deleted from it."
        )
    elif what == "gone":
        subject = f"{name} counts as gone"
        said = _gone_words(kept, partly, others, evicts=read_eviction_config(conn).mode == "on")
    else:
        subject = f"You can unplug {name} now"
        said = _stays_words(stays) if stays else "It is empty. Its titles are on your other disks."
    site = site_of(get_string_setting(conn, "base_url", secret_key=secret_key))
    ask = what == "asked"
    html = mail_template("disk.html").render(
        subject=subject,
        preview=said,
        ask=ask,
        url=f"{site}/login?next={quote('/?you=storage', safe='')}" if ask and site else "",
        site=site,
    )
    for to in admins:
        key = f"{_SENT_PREFIX}{what}:{once}:{to.lower()}"
        # Written down before it goes, so that a restart in the middle never sends it twice.
        try:
            with write_transaction(conn):
                new = conn.execute(
                    "INSERT OR IGNORE INTO engine_meta (key, value) VALUES (?, ?)",
                    (key, now.isoformat()),
                ).rowcount
        except sqlite3.Error:
            logger.exception("mail.disk_not_recorded to=%s", mask_email(to))
            continue
        if not new or send_logged(mailer, to, subject, html, f"disk_{what}"):
            continue
        try:
            with write_transaction(conn):
                conn.execute("DELETE FROM engine_meta WHERE key = ?", (key,))
        except sqlite3.Error:
            logger.exception("mail.disk_not_taken_back to=%s", mask_email(to))


def forget(conn: sqlite3.Connection) -> None:
    """Drop what is noted of the mails about an absence or an emptying that is over."""
    with write_transaction(conn):
        conn.execute(
            "DELETE FROM engine_meta WHERE key GLOB ? AND NOT EXISTS (SELECT 1 FROM engine_disks d,"
            " json_each(json_array(d.away_since, d.gone_at, d.emptying_at)) since"
            " WHERE engine_meta.key LIKE ? || '%:' || d.id || ':' || since.value || ':%')",
            (f"{_SENT_PREFIX}*", _SENT_PREFIX),
        )


def _zone(conn: sqlite3.Connection) -> ZoneInfo:
    """The time zone of the daily jobs, as Settings has it."""
    try:
        return ZoneInfo(get_string_setting(conn, "scan_timezone", default="UTC").strip())
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _stays_words(stays: Sequence[tuple[Sequence[str], str]]) -> str:
    said = ["The rest has moved to your other disks."]
    for names, why in stays:
        named = [one_line(name) for name in names[:_NAMED]]
        if len(names) > _NAMED:
            named.append(f"{len(names) - _NAMED} more")
        # A season's name has a comma of its own.
        said.append(f"{'; '.join(named)} {why}")
    return " ".join(said)


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _gone_words(kept: int, partly: int, others: int, *, evicts: bool) -> str:
    again = []
    if kept:
        again.append(_count(kept, "kept title", "kept titles"))
    if partly:
        again.append(
            _count(
                partly,
                "season that is partly on other disks",
                "seasons that are partly on other disks",
            )
        )
    parts = []
    if again:
        verb = "is" if kept + partly == 1 else "are"
        parts.append(f"{' and '.join(again)} {verb} downloaded again")
    if others:
        # "others" only means something after the ones that are downloaded again.
        left = _count(others, "other", "others") if again else _count(others, "title", "titles")
        parts.append(f"{left} left until somebody asks")
    done = f"{'; '.join(parts)}. " if parts else ""
    if again:
        what, waits = ("it", "it waits") if kept + partly == 1 else ("them", "they wait")
        then = (
            "the longest untouched titles on your other disks go"
            if evicts
            else f"{waits} until there is"
        )
        done += f"If there is no room for {what}, {then}. "
    return f"{done}If it is plugged in again, its titles come back."
