"""Weekly newsletter for subscribers — public entry point.

Builds the weekly digest (what is new, what the AI recommends, what is coming, what was
evicted to make room, and the storage line) and sends it via Mailgun. Called automatically at
the end of every scan and on-demand from the admin UI.

This package is a thin aggregator. The heavy lifting is split into focused
submodules:

* render      — Jinja2 env, size fitting, subject-line formatting.
* weekly      — new titles, coming titles, evicted titles, the storage line.
* summary     — the shared suggestions and a person's own picks.
* enrich      — per-card Arr download-state annotation.
* subscribers — subscriber resolution, per-subscriber render/send loop.

Callers keep importing ``send_newsletter`` and ``NewsletterConfigError``
from mediaman.services.newsletter.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from mediaman.core.audit import security_event
from mediaman.core.format import format_day_month as _format_day_month
from mediaman.core.time import now_utc
from mediaman.services.eviction.config import read_eviction_config

from ._types import EvictedNewsletterItem, NewsletterRecItem, NewTitleItem
from .enrich import _annotate_rec_download_states
from .render import _TEMPLATE_DIR, _build_subject, _get_jinja_env
from .sent import WEEK, Sent, this_week, write_sent
from .subscribers import _load_subscribers, _send_to_subscribers
from .summary import _load_recommendations, load_own_picks
from .weekly import (
    count_evictions,
    load_coming_up,
    load_evicted_items,
    load_new_titles,
    load_storage_line,
)

if TYPE_CHECKING:
    from jinja2 import Template as _JinjaTemplate

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MailgunSettings:
    domain: str
    api_key: str
    from_address: str
    base_url: str


class NewsletterConfigError(Exception):
    """Raised when required configuration is missing. Not transient: callers should not
    retry; the administrator must fix the settings.
    """


@dataclass(frozen=True, slots=True)
class SendResult:
    """What a send did. *attempted* is 0 when there was nothing to send or Mailgun is unset."""

    sent: int = 0
    attempted: int = 0
    configured: bool = True


def _load_mailgun_settings(conn: sqlite3.Connection, secret_key: str) -> MailgunSettings:
    """Read and validate the four required Mailgun settings. All fields are empty when all
    four are missing (the caller returns quietly); raises NewsletterConfigError when
    only some are missing.
    """
    from mediaman.services.infra import get_string_setting

    domain = get_string_setting(conn, "mailgun_domain", secret_key=secret_key)
    api_key = get_string_setting(conn, "mailgun_api_key", secret_key=secret_key)
    from_address = get_string_setting(conn, "mailgun_from_address", secret_key=secret_key)
    base_url = get_string_setting(conn, "base_url", secret_key=secret_key).rstrip("/")

    # Reject non-HTTP(S) base_url schemes so email links can never use
    # javascript:, data:, or other dangerous schemes.
    if base_url and not base_url.lower().startswith(("http://", "https://")):
        logger.error(
            "newsletter.aborted",
            extra={"reason": "invalid_base_url_scheme", "base_url": base_url},
        )
        raise NewsletterConfigError(
            f"Newsletter cannot be sent: base_url must use http:// or https://, got: {base_url!r}"
        )

    missing = [
        k
        for k, v in (
            ("mailgun_domain", domain),
            ("mailgun_api_key", api_key),
            ("mailgun_from_address", from_address),
            ("base_url", base_url),
        )
        if not v
    ]

    if missing:
        if set(missing) == {
            "mailgun_domain",
            "mailgun_api_key",
            "mailgun_from_address",
            "base_url",
        }:
            logger.debug("newsletter.skipped", extra={"reason": "mailgun_not_configured"})
            return MailgunSettings(domain="", api_key="", from_address="", base_url="")
        logger.error(
            "newsletter.aborted",
            extra={"reason": "missing_settings", "missing": ", ".join(missing)},
        )
        raise NewsletterConfigError(
            f"Newsletter cannot be sent: missing required setting(s): {', '.join(missing)}"
        )

    return MailgunSettings(
        domain=domain, api_key=api_key, from_address=from_address, base_url=base_url
    )


def _template() -> _JinjaTemplate:
    """The mail's template. Raises jinja2.TemplateNotFound if newsletter.html is missing."""
    env = _get_jinja_env()
    if env is None:  # pragma: no cover
        from jinja2 import Environment, FileSystemLoader

        env = Environment(loader=FileSystemLoader(str(_TEMPLATE_DIR)), autoescape=True)
    return env.get_template("newsletter.html")


def send_newsletter(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    recipients: list[str] | None = None,
    mark_notified: bool = True,
) -> SendResult:
    """Send the newsletter to subscribers or specific recipients.

    Nothing is sent when there is nothing to say: no new title, no pick, no title coming and
    no eviction in the window. The evictions listed are those that really happened, whatever
    the mode is now; in trial run mode the mail carries its banner beside them.

    With *mark_notified* this is the weekly mail: its window runs from when the last one went,
    and once this week's has gone a later one before the next slot goes only to those it
    missed. Without it (an admin's send to chosen subscribers) it covers the last 7 days and
    goes to everyone named, leaving the weekly record alone.

    Returns how many addresses were mailed out of how many were tried, and whether Mailgun
    is configured at all.
    """
    from mediaman.services.mail.mailgun import MailgunClient

    mg_settings = _load_mailgun_settings(conn, secret_key)
    if not mg_settings.domain:
        # All four missing — already logged at DEBUG; skip silently.
        return SendResult(configured=False)
    base_url = mg_settings.base_url

    subscriber_emails = _load_subscribers(conn, recipients)
    if subscriber_emails is None:
        return SendResult()

    # Compute now once so all sections share the same reference time
    # and cannot straddle midnight.
    now = now_utc()
    week = this_week(conn, now) if mark_notified else Sent(now - WEEK, now, frozenset())
    subscriber_emails = [e for e in subscriber_emails if e not in week.to]
    if not subscriber_emails:
        logger.debug("newsletter.skipped", extra={"reason": "sent_this_week"})
        return SendResult()
    since = week.since
    mode = read_eviction_config(conn).mode

    from mediaman.services.infra import get_bool_setting

    this_week_items: list[NewsletterRecItem] = []
    own_picks: dict[str, list[NewsletterRecItem]] = {}
    if get_bool_setting(conn, "suggestions_enabled", default=True):
        this_week_items = _load_recommendations(
            conn, check_enabled=False, base_url=base_url, secret_key=secret_key
        )
        own_picks = load_own_picks(
            conn, subscriber_emails, now, base_url=base_url, secret_key=secret_key
        )
    new_items, more_new = load_new_titles(conn, secret_key, base_url, now, since)
    coming_items = load_coming_up(conn, secret_key, base_url, now)
    evicted_items = load_evicted_items(conn, secret_key, base_url, now, since)
    has_recommendations = bool(this_week_items) or any(own_picks.values())
    if not (new_items or coming_items or evicted_items or has_recommendations):
        logger.debug("newsletter.skipped", extra={"reason": "no_content"})
        return SendResult()

    rec_items = [*this_week_items, *(pick for picks in own_picks.values() for pick in picks)]
    if rec_items:
        _annotate_rec_download_states(rec_items, conn, secret_key)

    trial = mode == "trial"
    successfully_sent = _send_to_subscribers(
        recipient_emails=subscriber_emails,
        new_items=new_items,
        more_new=more_new,
        coming_items=coming_items,
        evicted_items=evicted_items,
        this_week_items=this_week_items,
        own_picks=own_picks,
        storage=load_storage_line(
            conn,
            count_evictions(conn, since),
            count_evictions(conn, since, trial=True) if trial else 0,
        ),
        subject=_build_subject(new_items, more_new, trial),
        preheader=_preheader(
            new_items, more_new, bool(coming_items), evicted_items, has_recommendations
        ),
        base_url=base_url,
        secret_key=secret_key,
        trial=trial,
        template=_template(),
        mailgun=MailgunClient(mg_settings.domain, mg_settings.api_key, mg_settings.from_address),
        report_date=_format_day_month(now, long_month=True),
    )

    if mark_notified and successfully_sent:
        write_sent(conn, Sent(since, week.at, week.to | set(successfully_sent)))
        # An admin's send is recorded by the route that asked for it.
        security_event(conn, event="newsletter.sent", detail={"sent_to": len(successfully_sent)})

    logger.info(
        "newsletter.sent",
        extra={
            "sent": len(successfully_sent),
            "total": len(subscriber_emails),
            "new": len(new_items) + more_new,
            "evicted": len(evicted_items),
        },
    )
    return SendResult(sent=len(successfully_sent), attempted=len(subscriber_emails))


def _preheader(
    new_items: list[NewTitleItem],
    more_new: int,
    coming: bool,
    evicted_items: list[EvictedNewsletterItem],
    picks: bool,
) -> str:
    """The line a mail app shows beside the subject: what is in this week's mail."""
    said = []
    if new_items:
        count = len(new_items) + more_new
        said.append(f"{count} new title{'s' if count != 1 else ''}")
    if picks:
        said.append("picks for you")
    if coming:
        said.append("what comes next")
    if evicted_items:
        said.append("what was evicted to make room")
    if not said:
        return ""
    head = ", ".join(said[:-1])
    return (f"{head} and {said[-1]}" if head else said[0]).capitalize() + "."


__all__ = ["NewsletterConfigError", "SendResult", "send_newsletter"]
