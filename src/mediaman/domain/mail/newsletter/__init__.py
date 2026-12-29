"""Weekly newsletter — public entry point.

Builds each person's weekly mail (their next episodes, their own new picks, what they asked
for that came and they have not watched, what is new in the library and what is trending on
TMDB) and sends it through the mail provider. Called automatically at the end of every scan
and on-demand from the admin UI.

This package is a thin aggregator. The heavy lifting is split into focused
submodules:

* personal    — what one person's mail holds.
* preview     — one person's next mail, to look at in the app.
* summary     — a person's own picks.
* enrich      — per-card download-state annotation.
* recipients  — who gets it, each copy, and the send loop.
* render      — size fitting, subject line.

Callers keep importing ``send_newsletter`` and ``NewsletterConfigError``
from mediaman.domain.mail.newsletter.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable
from mediaman.domain.mail.email_change import mail_template
from mediaman.domain.mail.provider import (
    REQUIRED_SETTINGS,
    build_mailer,
    missing_settings,
    read_mail_settings,
)
from mediaman.shared.audit import security_event
from mediaman.shared.format import mask_email
from mediaman.shared.time import now_utc

from ._types import NewsletterRecItem
from .enrich import _annotate_rec_download_states
from .personal import (
    Calendar,
    people,
    read_engine_calendar,
    read_library,
    read_trending,
    trending,
)
from .recipients import Shared, _load_recipients, _send_to_recipients
from .sent import (
    WEEK,
    Sent,
    put_back_mailed_picks,
    read_invited,
    read_last,
    read_mailed_picks,
    read_sent,
    this_week,
    write_invited,
    write_last,
    write_mailed_picks,
    write_sent,
)
from .summary import load_own_picks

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
    from mediaman.shared.settings_reader import get_string_setting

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


def _calendar(since: datetime, now: datetime) -> Calendar:
    """The episodes that came out from *since* to *now*; none while the engine cannot be asked."""
    try:
        engine = current.engine()
    except EngineUnavailable:
        return {}
    return read_engine_calendar(engine, since, now)


def gather(
    conn: sqlite3.Connection,
    secret_key: str,
    emails: list[str],
    *,
    now: datetime,
    since: datetime,
    base_url: str,
    mailed: Mapping[str, Collection[tuple[str, int]]],
    username: str = "",
) -> Shared:
    """What the mails of *emails* are built from: what came after *since*, and each one's own
    picks less those *mailed* to them; *username* names the account of an empty address. Only
    reads."""
    from mediaman.domain.ai.call import key_state
    from mediaman.domain.library.metadata.tmdb import TmdbClient
    from mediaman.shared.settings_reader import get_bool_setting

    own_picks: dict[str, list[NewsletterRecItem]] = {}
    picks_on = get_bool_setting(conn, "suggestions_enabled", default=True)
    if picks_on:
        for email in emails:
            try:
                own_picks |= load_own_picks(
                    conn,
                    [email],
                    now,
                    base_url=base_url,
                    secret_key=secret_key,
                    mailed=mailed,
                    username=username,
                )
            # rationale: one person's picks must not cost the others their mail, nor them theirs
            except Exception:
                logger.exception("newsletter.picks_failed recipient=%s", mask_email(email))
    rec_items = [pick for picks in own_picks.values() for pick in picks]
    if rec_items:
        _annotate_rec_download_states(rec_items)

    answers = read_trending(TmdbClient.from_db(conn, secret_key))
    library = read_library(conn, since, answers)
    return Shared(
        conn=conn,
        now=now,
        since=since,
        library=library,
        library_new=library.new(base_url=base_url, secret_key=secret_key),
        trending=trending(answers, library, base_url=base_url, secret_key=secret_key),
        calendar=_calendar(since, now),
        picks=own_picks,
        can_invite=picks_on and key_state(conn, secret_key) == "ok",
        invited=read_invited(conn),
        base_url=base_url,
        secret_key=secret_key,
    )


def send_newsletter(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    recipients: list[str] | None = None,
    mark_notified: bool = True,
) -> SendResult:
    """Send each person's weekly mail, to whoever gets the weekly email or to specific recipients.

    The weekly email goes to every user with an email who has it on (``weekly_recipients``).

    With *mark_notified* this is the weekly mail: its window runs from when the last one went,
    and once this week's has gone a later one before the next slot goes only to those it
    missed, also when the send was cut part-way. A person's goes only when something in it is
    new for them (see ``worth_sending``); someone mediaman knows nothing of yet, while picks can
    be made, is asked to the check-in once, by whichever send reaches them first. Without it (an
    admin's send to chosen recipients) it covers the last 7 days and goes to everyone named
    whose mail would not be empty, leaving the weekly record alone.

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

    # Read with picks off too: a refused mail puts this back.
    had_picks = read_mailed_picks(conn)
    shared = gather(
        conn,
        secret_key,
        recipient_emails,
        now=now,
        since=since,
        base_url=base_url,
        mailed=had_picks,
    )
    own_picks = shared.picks
    before = read_sent(conn)
    had_it = set(week.to)
    last_before = read_last(conn)
    this_send: set[str] = set()

    def write_down(email: str, invited: bool, drawn: int) -> None:
        with conn:
            write_last(conn, (now, len(this_send | {email})))
            if invited:
                write_invited(conn, email, True)
            if mark_notified:
                write_sent(conn, Sent(since, week.at, frozenset(had_it | {email})))
                # A pick only counted in "See 9 more" is one they have not had.
                picked = [(p["media_type"], p["tmdb_id"]) for p in own_picks.get(email, [])[:drawn]]
                write_mailed_picks(conn, {email: [(t, i) for t, i in picked if i]})
        had_it.add(email)
        this_send.add(email)

    def take_back(email: str, invited: bool) -> None:
        had_it.discard(email)
        this_send.discard(email)
        with conn:
            write_last(conn, (now, len(this_send)) if this_send else last_before)
            if invited:
                write_invited(conn, email, False)
            if mark_notified:
                # A week whose mail reached nobody is told of in the next one.
                write_sent(conn, Sent(since, week.at, frozenset(had_it)) if had_it else before)
                put_back_mailed_picks(conn, email, had_picks.get(email.lower(), []))

    sent, attempted = _send_to_recipients(
        recipient_emails=recipient_emails,
        shared=shared,
        persons=people(conn, recipient_emails),
        template=mail_template("newsletter.html"),
        mailer=build_mailer(mail_settings.provider, mail_settings.values),
        weekly=mark_notified,
        write_down=write_down,
        take_back=take_back,
    )

    if mark_notified and sent:
        # An admin's send is recorded by the route that asked for it.
        security_event(conn, event="newsletter.sent", detail={"sent_to": sent})

    logger.info("newsletter.sent", extra={"sent": sent, "total": len(recipient_emails)})
    return SendResult(sent=sent, attempted=attempted)


__all__ = ["NewsletterConfigError", "SendResult", "gather", "send_newsletter"]
