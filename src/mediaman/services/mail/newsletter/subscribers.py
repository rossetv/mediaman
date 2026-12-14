"""Subscriber resolution and per-subscriber delivery loop."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping
from typing import TYPE_CHECKING, cast
from urllib.parse import quote as _url_quote

from requests.exceptions import RequestException

from mediaman.core.format import mask_email
from mediaman.crypto import generate_download_token, generate_unsubscribe_token
from mediaman.services.infra import SafeHTTPError
from mediaman.services.mail.choices import weekly_recipients
from mediaman.services.mail.sending import MailTransportError, describe_refusal
from mediaman.services.watch_catalog import SeenTitles

from ._types import (
    ComingItem,
    EvictedNewsletterItem,
    NewsletterRecItem,
    NewTitleItem,
    StorageLine,
)
from .render import render_to_fit

if TYPE_CHECKING:
    from jinja2 import Template as _JinjaTemplate

    from mediaman.services.mail.sending import MailSender

logger = logging.getLogger(__name__)


def _load_subscribers(conn: sqlite3.Connection, recipients: list[str] | None) -> list[str] | None:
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
        logger.debug("newsletter.skipped", extra={"reason": "no_active_subscribers"})
        return None
    return addresses


def _account_addresses(conn: sqlite3.Connection) -> dict[str, bool]:
    """The addresses, lowercased, that belong to an account, each with whether it is an admin's.

    An account's copy links to its settings; only an admin's shows the storage line.
    """
    rows = conn.execute(
        "SELECT email, role FROM admin_users WHERE email IS NOT NULL AND email != '' ORDER BY id"
    )
    accounts: dict[str, bool] = {}
    for row in rows:
        key = row["email"].lower()
        accounts[key] = accounts.get(key, False) or row["role"] == "admin"
    return accounts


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


def _mint_rec_tokens(
    items: list[NewsletterRecItem],
    *,
    email: str,
    base_url: str,
    secret_key: str,
) -> None:
    for rec_item in items:
        if base_url:
            token = generate_download_token(
                email=email,
                action="download",
                title=rec_item["title"],
                media_type=rec_item["media_type"],
                tmdb_id=rec_item.get("tmdb_id"),
                recommendation_id=rec_item.get("id"),
                secret_key=secret_key,
            )
            rec_item["download_url"] = f"{base_url}/download/{token}"
        else:
            rec_item["download_url"] = ""


def _render_for_subscriber(
    *,
    email: str,
    evicted_items: list[EvictedNewsletterItem],
    this_week_items: list[NewsletterRecItem],
    new_items: list[NewTitleItem],
    coming_items: list[ComingItem],
    more_new: int,
    storage: StorageLine | None,
    preheader: str,
    report_date: str,
    base_url: str,
    secret_key: str,
    template: _JinjaTemplate,
    member: bool = False,
    admin: bool = True,
) -> tuple[str, str]:
    """Mint per-subscriber tokens on shallow copies of the items (so URLs do not bleed
    between subscribers) and render the HTML. Returns the HTML and the unsubscribe URL
    in it ("" without a base URL). A *member* (an address with an account) also gets a link
    to their notification settings; the storage line goes only to an *admin*, as in the app,
    and to a guest. No side effects, no DB access.
    """
    unsub_token = generate_unsubscribe_token(email=email, secret_key=secret_key)
    # The email is encoded inside the signed token — no need to expose it
    # as a query parameter, which would leak PII into server logs.
    unsub_url = (
        f"{base_url}/unsubscribe?token={_url_quote(unsub_token, safe='')}" if base_url else ""
    )
    logger.debug("newsletter.unsub_url_minted", extra={"subscriber": mask_email(email)})

    # Build per-subscriber shallow copies so token URLs don't bleed between subscribers.
    # Without this, subscriber N's tokens overwrite subscriber N-1's in the shared dicts.
    subscriber_evicted: list[EvictedNewsletterItem] = [
        cast(EvictedNewsletterItem, dict(item)) for item in evicted_items
    ]
    subscriber_this_week: list[NewsletterRecItem] = [
        cast(NewsletterRecItem, dict(item)) for item in this_week_items
    ]

    _mint_evicted_tokens(subscriber_evicted, email=email, base_url=base_url, secret_key=secret_key)
    _mint_rec_tokens(subscriber_this_week, email=email, base_url=base_url, secret_key=secret_key)

    html = render_to_fit(
        template,
        report_date=report_date,
        preheader=preheader,
        storage=storage if admin else None,
        new_items=new_items,
        more_new=more_new,
        coming_items=coming_items,
        evicted_items=subscriber_evicted,
        this_week_items=subscriber_this_week,
        dashboard_url=base_url,
        base_url=base_url,
        unsubscribe_url=unsub_url,
        member=member,
    )
    return html, unsub_url


def _send_to_subscribers(
    *,
    recipient_emails: list[str],
    new_items: list[NewTitleItem],
    more_new: int,
    coming_items: list[ComingItem],
    evicted_items: list[EvictedNewsletterItem],
    this_week_items: list[NewsletterRecItem],
    storage: StorageLine | None,
    subject: str,
    preheader: str,
    base_url: str,
    secret_key: str,
    template: _JinjaTemplate,
    mailer: MailSender,
    report_date: str,
    own_picks: Mapping[str, list[NewsletterRecItem]] | None = None,
    members: Mapping[str, bool] | None = None,
) -> list[str]:
    """Render and send to each subscriber, returning the addresses that succeeded.

    *members* maps each lowercased address that belongs to an account to whether it is an
    admin's; an address not in it is a guest's.

    A subscriber's copy holds their own picks (*own_picks*, by address) beside the shared
    ones, and is skipped when that leaves nothing to report.
    """
    accounts = members or {}
    successfully_sent: list[str] = []
    for email in recipient_emails:
        own = (own_picks or {}).get(email, [])
        seen = SeenTitles()
        for i in own:
            seen.add(i["media_type"], i["tmdb_id"], i["title"], None)
        recs = [
            *(
                i
                for i in this_week_items
                if seen.add(i["media_type"], i["tmdb_id"], i["title"], None)
            ),
            *own,
        ]
        if not (new_items or coming_items or evicted_items or recs):
            continue  # only others have picks: nothing is worth an email
        html, unsub_url = _render_for_subscriber(
            email=email,
            evicted_items=evicted_items,
            this_week_items=recs,
            new_items=new_items,
            coming_items=coming_items,
            more_new=more_new,
            storage=storage,
            preheader=preheader,
            report_date=report_date,
            base_url=base_url,
            secret_key=secret_key,
            template=template,
            member=email.lower() in accounts,
            admin=accounts.get(email.lower(), True),
        )
        try:
            mailer.send(to=email, subject=subject, html=html, unsubscribe_url=unsub_url or None)
            successfully_sent.append(email)
        except (MailTransportError, SafeHTTPError) as exc:
            # No traceback: the provider's reply and smtplib's errors name addresses.
            logger.warning(
                "newsletter.send_failed subscriber=%s reply=%s",
                mask_email(email),
                describe_refusal(exc),
                extra={"subscriber": mask_email(email)},
            )
        except (RequestException, ValueError):
            logger.exception("newsletter.send_failed", extra={"subscriber": mask_email(email)})
    return successfully_sent
