"""Weekly newsletter — public entry point.

Builds the weekly digest (what is new, what the AI recommends, what is coming, what was
evicted to make room, and the storage line) and sends it through the mail provider. Called automatically at
the end of every scan and on-demand from the admin UI.

This package is a thin aggregator. The heavy lifting is split into focused
submodules:

* render      — Jinja2 env, size fitting, subject-line formatting.
* weekly      — new titles, coming titles, evicted titles, the storage line.
* summary     — the shared suggestions and a person's own picks.
* enrich      — per-card Arr download-state annotation.
* recipients  — who gets it, per-recipient render/send loop.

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
from mediaman.services.mail.provider import (
    REQUIRED_SETTINGS,
    build_mailer,
    missing_settings,
    read_mail_settings,
)

from ._types import EvictedNewsletterItem, NewsletterRecItem, NewTitleItem
from .enrich import _annotate_rec_download_states
from .recipients import _account_addresses, _load_recipients, _send_to_recipients
from .render import _TEMPLATE_DIR, _build_subject, _get_jinja_env
from .sent import WEEK, Sent, read_mailed_picks, this_week, write_mailed_picks, write_sent
from .summary import _load_recommendations, load_own_intros, load_own_picks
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
class MailSettings:
    provider: str
    values: dict[str, str]
    base_url: str


class NewsletterConfigError(Exception):
    """Raised when required configuration is missing. Not transient: callers should not
    retry; the administrator must fix the settings.
    """


@dataclass(frozen=True, slots=True)
class SendResult:
    """What a send did. *attempted* is 0 when there was nothing to send or email is unset."""

    sent: int = 0
    attempted: int = 0
    configured: bool = True


def _load_mail_settings(conn: sqlite3.Connection, secret_key: str) -> MailSettings | None:
    """Read and validate the mail provider's required settings and the base URL. None when
    all of them are missing (the caller returns quietly); raises NewsletterConfigError when
    only some are missing.
    """
    from mediaman.services.infra import get_string_setting

    provider, values = read_mail_settings(conn, secret_key)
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

    missing = missing_settings(provider, values) + ([] if base_url else ["base_url"])

    if missing:
        if set(missing) == {*REQUIRED_SETTINGS[provider], "base_url"}:
            logger.debug("newsletter.skipped", extra={"reason": "mail_not_configured"})
            return None
        logger.error(
            "newsletter.aborted",
            extra={"reason": "missing_settings", "missing": ", ".join(missing)},
        )
        raise NewsletterConfigError(
            f"Newsletter cannot be sent: missing required setting(s): {', '.join(missing)}"
        )

    return MailSettings(provider=provider, values=values, base_url=base_url)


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
    """Send the newsletter to whoever gets the weekly email, or to specific recipients.

    The weekly email goes to every user with an email who has it on (``weekly_recipients``).

    Nothing is sent when there is nothing to say: no new title, no pick, no title coming and
    no eviction in the window. The evictions listed are those that really happened, whatever
    the mode is now.

    With *mark_notified* this is the weekly mail: its window runs from when the last one went,
    and once this week's has gone a later one before the next slot goes only to those it
    missed. Without it (an admin's send to chosen recipients) it covers the last 7 days and
    goes to everyone named, leaving the weekly record alone.

    Returns how many addresses were mailed out of how many were tried, and whether email
    is configured at all.
    """
    mail_settings = _load_mail_settings(conn, secret_key)
    if mail_settings is None:
        # Everything missing — already logged at DEBUG; skip silently.
        return SendResult(configured=False)
    base_url = mail_settings.base_url

    recipient_emails = _load_recipients(conn, recipients)
    if recipient_emails is None:
        return SendResult()

    # Compute now once so all sections share the same reference time
    # and cannot straddle midnight.
    now = now_utc()
    week = this_week(conn, now) if mark_notified else Sent(now - WEEK, now, frozenset())
    # Capitals aside: an address may have been mailed written another way.
    mailed = {address.lower() for address in week.to}
    recipient_emails = [e for e in recipient_emails if e.lower() not in mailed]
    if not recipient_emails:
        logger.debug("newsletter.skipped", extra={"reason": "sent_this_week"})
        return SendResult()
    since = week.since

    from mediaman.services.infra import get_bool_setting

    this_week_items: list[NewsletterRecItem] = []
    own_picks: dict[str, list[NewsletterRecItem]] = {}
    own_intros: dict[str, str] = {}
    if get_bool_setting(conn, "suggestions_enabled", default=True):
        this_week_items = _load_recommendations(
            conn, check_enabled=False, base_url=base_url, secret_key=secret_key
        )
        own_picks = load_own_picks(
            conn,
            recipient_emails,
            now,
            base_url=base_url,
            secret_key=secret_key,
            mailed=read_mailed_picks(conn),
        )
        own_intros = load_own_intros(conn, recipient_emails)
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

    successfully_sent = _send_to_recipients(
        recipient_emails=recipient_emails,
        new_items=new_items,
        more_new=more_new,
        coming_items=coming_items,
        evicted_items=evicted_items,
        this_week_items=this_week_items,
        own_picks=own_picks,
        own_intros=own_intros,
        members=_account_addresses(conn),
        storage=load_storage_line(conn, count_evictions(conn, since)),
        subject=_build_subject(new_items, more_new),
        preheader=_preheader(
            new_items, more_new, bool(coming_items), evicted_items, has_recommendations
        ),
        base_url=base_url,
        secret_key=secret_key,
        template=_template(),
        mailer=build_mailer(mail_settings.provider, mail_settings.values),
        report_date=_format_day_month(now, long_month=True),
    )

    if mark_notified and successfully_sent:
        write_sent(conn, Sent(since, week.at, week.to | set(successfully_sent)))
        write_mailed_picks(
            conn,
            {
                e: [(p["media_type"], p["tmdb_id"]) for p in own_picks.get(e, []) if p["tmdb_id"]]
                for e in successfully_sent
            },
        )
        # An admin's send is recorded by the route that asked for it.
        security_event(conn, event="newsletter.sent", detail={"sent_to": len(successfully_sent)})

    logger.info(
        "newsletter.sent",
        extra={
            "sent": len(successfully_sent),
            "total": len(recipient_emails),
            "new": len(new_items) + more_new,
            "evicted": len(evicted_items),
        },
    )
    return SendResult(sent=len(successfully_sent), attempted=len(recipient_emails))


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
