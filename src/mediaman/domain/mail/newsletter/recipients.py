"""Who the weekly email goes to, what each copy holds, and the loop that sends them."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

from mediaman.domain.library.pictures import library_band
from mediaman.domain.mail.choices import weekly_recipients
from mediaman.domain.mail.links import settings_url, signed_in_url, stop_url
from mediaman.domain.mail.sending import describe_refusal, may_have_gone
from mediaman.platform.crypto import generate_download_token
from mediaman.shared.format import mask_email
from mediaman.shared.title_path import title_path

from ._types import (
    Arrived,
    Links,
    NewsletterRecItem,
    Pick,
    Trending,
    UpNext,
    Week,
)
from .personal import (
    Asked,
    Calendar,
    Library,
    Person,
    asked,
    knows_taste,
    up_next,
)
from .render import cover_of, render_week, week_subject

if TYPE_CHECKING:
    from jinja2 import Template as _JinjaTemplate

    from mediaman.domain.mail.sending import MailSender

logger = logging.getLogger(__name__)


def _load_recipients(conn: sqlite3.Connection, recipients: list[str] | None) -> list[str] | None:
    """Return the addresses to mail, or None to mean skip (nobody gets the weekly email).

    *recipients*, when not None, is returned as-is even if empty: an explicit empty list
    means send to nobody.
    """
    # Use ``is not None`` so an explicit empty list is honoured and
    # does not fall through to the full recipient query.
    if recipients is not None:
        return recipients
    addresses = [r.address for r in weekly_recipients(conn)]
    if not addresses:
        logger.debug("newsletter.skipped", extra={"reason": "no_recipients"})
        return None
    return addresses


@dataclass(frozen=True, slots=True)
class Shared:
    """What every copy of this week's mail is built from."""

    conn: sqlite3.Connection
    now: datetime
    since: datetime
    library: Library
    library_new: list[Arrived]
    trending: list[Trending]
    calendar: Calendar
    picks: Mapping[str, list[NewsletterRecItem]]
    #: Whether picks can be made, so that the check-in leads to some.
    can_invite: bool
    #: The addresses that have had the one mail asking them to the check-in.
    invited: frozenset[str]
    base_url: str
    secret_key: str


def _pick(item: NewsletterRecItem, person: Person | None, shared: Shared) -> Pick:
    base_url, secret_key = shared.base_url, shared.secret_key
    kind = "movie" if item["media_type"] == "movie" else "tv"
    tmdb_id, year = item.get("tmdb_id"), item.get("year")
    download_url = ""
    if base_url and tmdb_id:
        token = generate_download_token(
            user_id=person.user_id if person else None,
            action="download",
            title=item["title"],
            media_type=item["media_type"],
            tmdb_id=tmdb_id,
            recommendation_id=None,
            secret_key=secret_key,
        )
        download_url = f"{base_url}/download/{token}"
    page = title_path(f"tmdb-{kind}-{tmdb_id}", item["title"], year=year) if tmdb_id else ""
    return Pick(
        title=item["title"],
        year=year,
        media_type=kind,
        url=f"{base_url}{page}" if base_url and page else "",
        poster_url=item["poster_url"] or "",
        reason=item["reason"],
        download_url=download_url,
        download_state=item.get("download_state"),
        play_url=shared.library.play_url(kind, tmdb_id, base_url),
        runtime=item.get("runtime"),
    )


def _links(email: str, person: Person | None, base_url: str, secret_key: str) -> Links:
    if not base_url:
        return Links("", "", "", "", "")
    return Links(
        home=f"{base_url}/",
        picks=f"{base_url}/recommended",
        taste=signed_in_url(base_url, "taste") if person else "",
        settings=settings_url(base_url) if person else "",
        unsubscribe=stop_url(email, "weekly", base_url, secret_key),
    )


def week_for(email: str, person: Person | None, shared: Shared) -> Week:
    """The mail *email* gets this week; *person* is its account, None for an address of none."""
    base_url, secret_key = shared.base_url, shared.secret_key
    picks = [_pick(i, person, shared) for i in shared.picks.get(email, [])]
    up: list[UpNext] = []
    mine = Asked([], 0, None)
    invite = False
    if person is not None:
        up = up_next(
            shared.conn,
            person.username,
            shared.now,
            shared.since,
            shared.calendar,
            base_url=base_url,
            secret_key=secret_key,
        )
        mine = asked(shared.conn, person, shared.library, base_url=base_url, secret_key=secret_key)
        invite = (
            shared.can_invite
            and email.lower() not in shared.invited
            and not knows_taste(shared.conn, person)
        )
    theirs = {a.key for a in mine.new}
    week = Week(
        sent_on=shared.now.date(),
        since=shared.since.date(),
        invite=invite,
        up_next=tuple(up),
        picks=tuple(picks),
        new=tuple(
            replace(a, asked=a.key in theirs, told=a.key in mine.told)
            for a in (*mine.new, *(a for a in shared.library_new if a.key not in theirs))
        ),
        asked_earlier=mine.earlier,
        asked_since=mine.earlier_since,
        trending=tuple(shared.trending),
        links=_links(email, person, base_url, secret_key),
    )
    cover = cover_of(week)
    return replace(week, band=library_band(shared.conn, cover.key)) if cover else week


def worth_sending(week: Week, *, weekly: bool) -> bool:
    """Whether the mail goes. One asking them to the check-in always goes. Otherwise the weekly
    one goes when something is new for them: a new episode of a show they watch, a new pick, or
    anything new in the library that no ready mail told them of; one an admin sends goes unless it
    would be empty."""
    if week.invite:
        return True
    if not weekly:
        return bool(week.up_next or week.picks or week.new or week.asked_earlier or week.trending)
    return bool(
        week.picks or any(not a.told for a in week.new) or any(u.new_on for u in week.up_next)
    )


def _send_to_recipients(
    *,
    recipient_emails: list[str],
    shared: Shared,
    persons: Mapping[str, Person],
    template: _JinjaTemplate,
    mailer: MailSender,
    weekly: bool,
    write_down: Callable[[str, bool, int], None],
    take_back: Callable[[str, bool], None],
) -> tuple[int, int]:
    """Build, render and send each recipient's mail. Returns how many got it and how many it
    tried to mail. A fault in one person's mail leaves the others theirs.

    Each mail is written down as sent before it goes, by *write_down* with the address, whether
    the mail asks them to the check-in and how many of their picks it draws. *take_back* undoes
    that only when the provider surely did not take it: a send cut part-way then never has one go
    twice."""
    sent = attempted = 0
    for email in recipient_emails:
        try:
            week = week_for(email, persons.get(email), shared)
            if not worth_sending(week, weekly=weekly):
                continue
            attempted += 1
            html, drawn = render_week(template, week, site=shared.base_url)
            write_down(email, week.invite, drawn)
        # rationale: one person's mail must not stop the others'; nothing of it has gone out.
        except Exception:
            logger.exception("newsletter.not_made recipient=%s", mask_email(email))
            continue
        try:
            mailer.send(
                to=email,
                subject=week_subject(week),
                html=html,
                unsubscribe_url=week.links.unsubscribe or None,
            )
        # rationale: whatever a send fails with, may_have_gone says whether it may be out
        except Exception as exc:
            # No traceback: the provider's reply and smtplib's errors name addresses.
            logger.warning(
                "newsletter.send_failed recipient=%s reply=%s",
                mask_email(email),
                describe_refusal(exc),
                extra={"recipient": mask_email(email)},
            )
            if not may_have_gone(exc):
                try:
                    take_back(email, week.invite)
                except sqlite3.Error:
                    logger.exception("newsletter.not_taken_back recipient=%s", mask_email(email))
                continue
        sent += 1
    return sent, attempted
