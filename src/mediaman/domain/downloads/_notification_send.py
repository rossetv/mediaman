"""Whom a mail about a request goes to, and what became of it once handed to the provider."""

from __future__ import annotations

import logging
import re
import smtplib
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

import requests

from mediaman.domain.downloads._notification_claims import ClaimedNotificationRow
from mediaman.domain.downloads._notification_email import News
from mediaman.domain.mail.choices import choices_at, goes_to
from mediaman.domain.mail.sending import (
    MailSender,
    MailTransportError,
    describe_refusal,
    may_have_gone,
)
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.format import mask_email

logger = logging.getLogger(__name__)

#: What to do with the rows of a mail: it is out, or may be; it is to be tried again; or no try
#: could ever send it.
Outcome = Literal["sent", "again", "never"]


@dataclass(frozen=True, slots=True)
class Addressee:
    email: str  # "" while they have none
    #: Whether they want mails of the kind asked about.
    wanted: bool
    #: Their account; None for an address that is no account's, or several's.
    username: str | None


def addressee(
    conn: sqlite3.Connection, row: ClaimedNotificationRow, kind: Literal["ready", "updates"]
) -> Addressee:
    """Where *row*'s mail of *kind* goes now: to the current address of the user who asked, as
    they chose. A row that names nobody, or a user no longer there, keeps the address it was
    stored with, and follows the choice of the account that has that address."""
    if row.username is not None:
        found = conn.execute(
            f"SELECT email, notify_{kind} AS wanted FROM admin_users WHERE username = ?",
            (row.username,),
        ).fetchone()
        if found is not None:
            return Addressee(found["email"] or "", bool(found["wanted"]), row.username)
    held = list(choices_at(conn, row.email))
    return Addressee(row.email, goes_to(conn, row.email, kind), held[0] if len(held) == 1 else None)


@dataclass(slots=True)
class PersonMail:
    """What one person is to hear in one mail."""

    to: Addressee
    news: list[News] = field(default_factory=list)


def by_person(said: Iterable[tuple[Addressee, News]]) -> list[PersonMail]:
    """One mail for each person of *said*: by account, or by address where there is none."""
    found: dict[tuple[bool, str], PersonMail] = {}
    for to, news in said:
        key = (True, to.username) if to.username else (False, to.email.lower())
        found.setdefault(key, PersonMail(to)).news.append(news)
    return list(found.values())


# Mailgun's 400 for a recipient it cannot parse. Every other refusal (the from-address, the
# domain, the key) is about the setup, so it is retried rather than lose every waiting email.
# Amazon SES gives no answer that is surely about the recipient alone, so its are all retried.
_MAILGUN_BAD_RECIPIENT = "'to' parameter is not a valid address"

# An SMTP server's enhanced status code. Only 5.1.x (bad mailbox, address or domain) says the
# address itself is the trouble; a bare 550, a full mailbox (5.2.x), a block or a policy
# refusal (5.7.x) may pass on a later try.
_ENHANCED_CODE = re.compile(r"\b5\.(\d)\.\d+\b")


def _refuses_address(code: int, reply: bytes | str) -> bool:
    """True for a 5xx reply that carries an explicit 5.1.x code: the address will not be taken."""
    text = reply.decode("utf-8", "replace") if isinstance(reply, bytes) else reply
    found = _ENHANCED_CODE.search(text)
    return 500 <= code <= 599 and found is not None and found.group(1) == "1"


def refused_for_good(exc: BaseException) -> bool:
    """True when the provider turned the recipient address down in a way no later try would
    change: Mailgun's bad-address 400, or an SMTP server's permanent refusal of the recipient.
    """
    if isinstance(exc, SafeHTTPError):
        return exc.status_code == 400 and _MAILGUN_BAD_RECIPIENT in exc.body_snippet.lower()
    cause = exc.__cause__ if isinstance(exc, MailTransportError) else None
    if isinstance(cause, smtplib.SMTPRecipientsRefused):
        return all(_refuses_address(code, reply) for code, reply in cause.recipients.values())
    if isinstance(cause, smtplib.SMTPDataError):
        return _refuses_address(cause.smtp_code, cause.smtp_error)
    return False


def send_request_mail(
    mailer: MailSender, *, to: str, subject: str, html: str, stop_url: str, ids: list[int]
) -> Outcome:
    """Hand one mail to the provider and say what became of it, for the rows *ids*.

    One that got no answer may be out, so it counts as sent: a mail lost is better than one sent
    twice. A failure is logged as one line with every address in it masked, as the provider's
    reply and smtplib's errors name them.
    """
    what = f"Request mail to {mask_email(to)} for notification(s) {', '.join(map(str, ids))}"
    try:
        mailer.send(to=to, subject=subject, html=html, unsubscribe_url=stop_url or None)
    except (SafeHTTPError, MailTransportError, requests.RequestException) as exc:
        if may_have_gone(exc):
            logger.warning(
                "%s got no answer and may be out, so it is not sent again: %s",
                what,
                describe_refusal(exc),
            )
            return "sent"
        if refused_for_good(exc):
            logger.warning("%s cannot be sent — giving it up: %s", what, describe_refusal(exc))
            return "never"
        logger.warning("%s failed, to be tried again: %s", what, describe_refusal(exc))
        return "again"
    except ValueError:
        # The client turns down an address or subject no try would change.
        logger.warning("%s cannot be sent — giving it up", what)
        return "never"
    except Exception:  # rationale: whether it went out is not known, so it is not sent again
        logger.exception("%s failed in an unknown way, so it is not sent again", what)
        return "sent"
    logger.info("%s sent", what)
    return "sent"
