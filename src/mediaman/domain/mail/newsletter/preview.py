"""The next weekly mail as one person would get it now, to look at on a page of the app.

Looking sends nothing and records nothing.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from mediaman.domain.mail.email_change import mail_template
from mediaman.shared.time import now_utc

from . import gather
from .personal import Person
from .recipients import week_for, worth_sending
from .render import render_week, week_subject
from .sent import read_mailed_picks, this_week

# Stands for the site's address, so that the mail's pictures are all this site's own, whatever
# address is saved or none. Taken out again, which leaves them relative.
_SITE = "http://preview.invalid"

_HREF = re.compile(r'(<a\b[^>]*?)\shref="[^"]*"')


@dataclass(frozen=True, slots=True)
class Letter:
    subject: str
    html: str


def next_letter(conn: sqlite3.Connection, person: Person, secret_key: str) -> Letter | None:
    """*person*'s weekly mail as it would be if it went now, or None when it would not go. Its
    links lead nowhere. *person*'s email may be "", for an account with none."""
    now = now_utc()
    week = this_week(conn, now)
    # One who has had this week's mail gets the next one, from where that ended.
    had_it = not person.email or person.email.lower() in {a.lower() for a in week.to}
    since = week.at if had_it and week.at != now else week.since
    shared = gather(
        conn,
        secret_key,
        [person.email],
        now=now,
        since=since,
        base_url=_SITE,
        mailed=read_mailed_picks(conn),
        username="" if person.email else person.username,
    )
    mail = week_for(person.email, person, shared)
    if not worth_sending(mail, weekly=True):
        return None
    html, _drawn = render_week(mail_template("newsletter.html"), mail, site=_SITE)
    return Letter(week_subject(mail), _HREF.sub(r"\1", html).replace(_SITE, ""))
