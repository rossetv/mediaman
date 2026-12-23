"""When the weekly mail last went, and to whom, so that each week's mail picks up where the last
one ended and goes to each recipient once."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from mediaman.shared.time import now_iso, parse_iso_utc

logger = logging.getLogger(__name__)

SENT_KEY = "newsletter_sent"
MAILED_PICKS_KEY = "newsletter_picks_sent"
INVITED_KEY = "newsletter_invited"
LAST_KEY = "newsletter_last"
_KEPT_PICKS = 60
WEEK = timedelta(days=7)
#: A mail that has not gone for weeks covers no more than this.
_LONGEST = 2 * WEEK


@dataclass(frozen=True, slots=True)
class Sent:
    """This week's mail: what it covers from, when it first went, and who has had it."""

    since: datetime
    at: datetime
    to: frozenset[str]


def read_sent(conn: sqlite3.Connection) -> Sent | None:
    """The last weekly mail, or None when none is recorded or the record cannot be read."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (SENT_KEY,)).fetchone()
    if row is None:
        return None
    try:
        held = json.loads(row["value"])
        since, at = parse_iso_utc(held["since"]), parse_iso_utc(held["at"])
        to = frozenset(str(email) for email in held["to"])
    except (ValueError, TypeError, KeyError):
        logger.warning("newsletter.sent_unreadable")
        return None
    if since is None or at is None:
        return None
    return Sent(since, at, to)


def _put(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    """Keep *value* under *key*, or nothing for None. Does not commit."""
    if value is None:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        return
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
        " updated_at = excluded.updated_at",
        (key, value, now_iso()),
    )


def write_sent(conn: sqlite3.Connection, sent: Sent | None) -> None:
    """Record the weekly mail, or with None that none has gone. Does not commit."""
    value = sent and json.dumps(
        {"since": sent.since.isoformat(), "at": sent.at.isoformat(), "to": sorted(sent.to)}
    )
    _put(conn, SENT_KEY, value or None)


def read_last(conn: sqlite3.Connection) -> tuple[datetime, int] | None:
    """When a weekly mail, sent by hand or planned, last went and to how many; None when none
    is recorded or the record cannot be read."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (LAST_KEY,)).fetchone()
    if row is None:
        return None
    try:
        held = json.loads(row["value"])
        at, to = parse_iso_utc(held["at"]), int(held["to"])
    except (ValueError, TypeError, KeyError):
        logger.warning("newsletter.last_unreadable")
        return None
    return None if at is None else (at, to)


def write_last(conn: sqlite3.Connection, last: tuple[datetime, int] | None) -> None:
    """Record when the latest send went and to how many. Does not commit."""
    _put(conn, LAST_KEY, last and json.dumps({"at": last[0].isoformat(), "to": last[1]}))


def read_mailed_picks(conn: sqlite3.Connection) -> dict[str, list[tuple[str, int]]]:
    """The picks each address has had in a weekly mail, newest first, as (media type, TMDB id),
    by lowercase address; empty when none is recorded or it cannot be read."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (MAILED_PICKS_KEY,)).fetchone()
    if row is None:
        return {}
    try:
        held = json.loads(row["value"])
        return {str(e): [(str(t), int(i)) for t, i in keys] for e, keys in held.items()}
    except (ValueError, TypeError, AttributeError):
        logger.warning("newsletter.mailed_picks_unreadable")
        return {}


def write_mailed_picks(
    conn: sqlite3.Connection, sent: Mapping[str, Iterable[tuple[str, int]]]
) -> None:
    """Put what went in this mail first in each address's record, which keeps the latest few.
    Does not commit."""
    held = read_mailed_picks(conn)
    for email, keys in sent.items():
        fresh = list(dict.fromkeys(keys))
        held[email.lower()] = (fresh + [k for k in held.get(email.lower(), []) if k not in fresh])[
            :_KEPT_PICKS
        ]
    _put(conn, MAILED_PICKS_KEY, json.dumps(held))


def put_back_mailed_picks(
    conn: sqlite3.Connection, email: str, keys: list[tuple[str, int]]
) -> None:
    """Make *keys* the whole record of *email* again. Does not commit."""
    held = read_mailed_picks(conn)
    held[email.lower()] = keys
    held = {address: theirs for address, theirs in held.items() if theirs}
    _put(conn, MAILED_PICKS_KEY, json.dumps(held) if held else None)


def last_slot(conn: sqlite3.Connection, now: datetime) -> datetime:
    """The latest moment at or before *now* that the weekly mail is due, by its day and time in
    Settings; a week before *now* when they cannot be read."""
    from mediaman.bootstrap.scan_jobs import _read_scheduler_config
    from mediaman.domain.library.scanner.scheduler import _weekly_scan_trigger

    try:
        schedule = _read_scheduler_config(conn)
    except ValueError:
        return now - WEEK
    trigger = _weekly_scan_trigger(
        schedule.scan_day, schedule.hour, schedule.minute, schedule.scan_tz
    )
    slot, due = None, trigger.get_next_fire_time(None, now - WEEK)
    while due is not None and due <= now:
        slot, due = due, trigger.get_next_fire_time(due, due + timedelta(seconds=1))
    return slot or now - WEEK


def this_week(conn: sqlite3.Connection, now: datetime) -> Sent:
    """What the weekly mail sent at *now* covers, and who has had it already.

    Once this week's mail has gone, a later send before the next slot keeps its window and goes
    only to those it missed. Otherwise the window runs from when the last mail went, so that
    titles fall in one mail whenever the scan that sends it ends.
    """
    prior = read_sent(conn)
    if prior is None:
        return Sent(now - WEEK, now, frozenset())
    if prior.at >= last_slot(conn, now):
        return prior
    return Sent(max(prior.at, now - _LONGEST), now, frozenset())


def read_invited(conn: sqlite3.Connection) -> frozenset[str]:
    """The lowercase addresses that have had the mail asking them to the check-in."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (INVITED_KEY,)).fetchone()
    if row is None:
        return frozenset()
    try:
        return frozenset(str(e) for e in json.loads(row["value"]))
    except (ValueError, TypeError):
        logger.warning("newsletter.invited_unreadable")
        return frozenset()


def write_invited(conn: sqlite3.Connection, email: str, invited: bool) -> None:
    """Record that *email* has had the mail asking them to the check-in, or has not after all.
    Does not commit."""
    held = read_invited(conn) - {email.lower()} | ({email.lower()} if invited else set())
    _put(conn, INVITED_KEY, json.dumps(sorted(held)) if held else None)
