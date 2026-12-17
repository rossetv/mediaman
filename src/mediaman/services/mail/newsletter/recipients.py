"""Who the weekly email goes to, what each copy holds, and the loop that sends them."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import quote as _url_quote

from requests.exceptions import RequestException

from mediaman.core.format import mask_email
from mediaman.core.title_path import title_path
from mediaman.crypto import generate_download_token, generate_unsubscribe_token
from mediaman.services.infra import SafeHTTPError
from mediaman.services.mail.choices import weekly_recipients
from mediaman.services.mail.sending import MailTransportError, describe_refusal

from ._types import (
    Arrived,
    EvictedNewsletterItem,
    Links,
    NewsletterRecItem,
    Pick,
    Trending,
    UpNext,
    Week,
)
from .personal import (
    LIBRARY_MOST,
    Asked,
    Calendar,
    Library,
    Person,
    asked,
    has_played,
    up_next,
)
from .render import render_week, week_subject

if TYPE_CHECKING:
    from jinja2 import Template as _JinjaTemplate

    from mediaman.services.mail.sending import MailSender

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


def _mint_evicted_tokens(
    items: list[EvictedNewsletterItem],
    *,
    email: str,
    base_url: str,
    secret_key: str,
) -> None:
    """Stamp redownload_url on each evicted item in place, only when tmdb_id is present.
    The title-only fallback could enqueue the wrong title, so the template hides the
    button otherwise.
    """
    for del_item in items:
        item_tmdb = del_item.get("tmdb_id")
        if base_url and item_tmdb:
            token = generate_download_token(
                email=email,
                action="redownload",
                title=del_item["title"],
                media_type=del_item.get("media_type", "movie"),
                tmdb_id=item_tmdb,
                # A season's link names its deletion here, so only that season is fetched.
                recommendation_id=(
                    del_item.get("audit_id") if del_item.get("season_number") is not None else None
                ),
                secret_key=secret_key,
            )
            del_item["redownload_url"] = f"{base_url}/download/{token}"
        else:
            del_item["redownload_url"] = ""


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
    #: The addresses that have had the one mail asking them to the check-in.
    invited: frozenset[str]
    base_url: str
    secret_key: str


def _pick(item: NewsletterRecItem, person: Person | None, base_url: str, secret_key: str) -> Pick:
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
    )


def _links(email: str, person: Person | None, base_url: str, secret_key: str) -> Links:
    unsub_token = generate_unsubscribe_token(email=email, secret_key=secret_key)
    logger.debug("newsletter.unsub_url_minted", extra={"recipient": mask_email(email)})
    if not base_url:
        return Links("", "", "", "", "", "")

    def signed_in(pane: str) -> str:
        return f"{base_url}/login?next={_url_quote('/?you=profile/' + pane, safe='')}"

    return Links(
        home=f"{base_url}/",
        picks=f"{base_url}/recommended",
        asked=f"{base_url}/",
        taste=signed_in("taste") if person else "",
        settings=signed_in("notifications") if person else "",
        # The email is inside the signed token, never a query parameter in server logs.
        unsubscribe=f"{base_url}/unsubscribe?token={_url_quote(unsub_token, safe='')}",
    )


def week_for(email: str, person: Person | None, shared: Shared) -> Week:
    """The mail *email* gets this week; *person* is its account, None for an address of none."""
    base_url, secret_key = shared.base_url, shared.secret_key
    picks = [_pick(i, person, base_url, secret_key) for i in shared.picks.get(email, [])]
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
        invite = not picks and not has_played(shared.conn, person.username)
    theirs = {(a.media_type, a.url) for a in mine.new}
    return Week(
        sent_on=shared.now.date(),
        invite=invite,
        up_next=tuple(up),
        picks=tuple(picks),
        asked=tuple(mine.new),
        asked_earlier=mine.earlier,
        asked_since=mine.earlier_since,
        library=tuple(a for a in shared.library_new if (a.media_type, a.url) not in theirs)[
            :LIBRARY_MOST
        ],
        trending=tuple(shared.trending),
        links=_links(email, person, base_url, secret_key),
    )


def worth_sending(week: Week, *, weekly: bool, invited: bool) -> bool:
    """Whether the mail goes. The weekly one goes when something is new for them: a new episode
    of a show they watch, a new pick, something they asked for or anything new in the library;
    to someone mediaman knows nothing of yet only once, as the check-in's invitation. One an
    admin sends goes unless it would be empty."""
    if not weekly:
        return week.invite or bool(
            week.up_next
            or week.picks
            or week.asked
            or week.asked_earlier
            or week.library
            or week.trending
        )
    if week.invite:
        return not invited
    return bool(week.picks or week.asked or week.library or any(u.new_on for u in week.up_next))


def _send_to_recipients(
    *,
    recipient_emails: list[str],
    shared: Shared,
    persons: Mapping[str, Person],
    template: _JinjaTemplate,
    mailer: MailSender,
    weekly: bool,
) -> tuple[list[str], list[str]]:
    """Build, render and send each recipient's mail. Returns the addresses that got it, and of
    those the ones it asked to the check-in."""
    sent: list[str] = []
    invited: list[str] = []
    for email in recipient_emails:
        person = persons.get(email)
        week = week_for(email, person, shared)
        if not worth_sending(week, weekly=weekly, invited=email.lower() in shared.invited):
            continue
        html = render_week(template, week, site=shared.base_url)
        try:
            mailer.send(
                to=email,
                subject=week_subject(week),
                html=html,
                unsubscribe_url=week.links.unsubscribe or None,
            )
        except (MailTransportError, SafeHTTPError) as exc:
            # No traceback: the provider's reply and smtplib's errors name addresses.
            logger.warning(
                "newsletter.send_failed recipient=%s reply=%s",
                mask_email(email),
                describe_refusal(exc),
                extra={"recipient": mask_email(email)},
            )
            continue
        except (RequestException, ValueError):
            logger.exception("newsletter.send_failed", extra={"recipient": mask_email(email)})
            continue
        sent.append(email)
        if week.invite:
            invited.append(email)
    return sent, invited
