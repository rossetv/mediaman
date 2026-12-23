"""The two mails of a person's own email change: the link to the new address, and the notice to
the old one once the change is made; and the loading and sending that other mails of the app share."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, Template

from mediaman.domain.mail.sending import MailSender, describe_refusal, may_have_gone
from mediaman.shared.format import mask_email

logger = logging.getLogger(__name__)

_MAIL = Path(__file__).parent
_templates: dict[str, Template] = {}
_lock = threading.Lock()


def mail_template(name: str) -> Template:
    with _lock:
        if name not in _templates:
            # The second folder holds what the mails share.
            env = Environment(
                loader=FileSystemLoader([_MAIL / "templates", _MAIL / "newsletter" / "templates"]),
                autoescape=True,
            )
            _templates[name] = env.get_template(name)
        return _templates[name]


def send_logged(mailer: MailSender, to: str, subject: str, html: str, what: str) -> bool:
    """Whether the mail is out, or may be: one that got no answer is not to be sent again."""
    # rationale: these run after the answer has gone, so a failure has no one to tell but the log.
    try:
        mailer.send(to=to, subject=subject, html=html)
    except Exception as exc:
        logger.warning(
            "mail.%s_failed to=%s reason=%s", what, mask_email(to), describe_refusal(exc)
        )
        return may_have_gone(exc)
    logger.info("mail.%s_sent to=%s", what, mask_email(to))
    return True


def send_confirm_link(mailer: MailSender, *, to: str, url: str, site: str) -> None:
    """Mail *to* the link that makes it the account's address."""
    subject = "Is this your address?"
    html = mail_template("email_confirm.html").render(
        subject=subject,
        preview="Someone asked to use it for a mediaman account.",
        email=to,
        url=url,
        site=site,
    )
    send_logged(mailer, to, subject, html, "email_change_link")


def send_changed_notice(mailer: MailSender, *, to: str, email: str, site: str) -> None:
    """Tell the old address *to* that the account's address is now *email*."""
    subject = "Your mediaman address was changed"
    html = mail_template("email_changed.html").render(
        subject=subject,
        preview="Mail goes to the new address from now on.",
        email=email,
        site=site,
    )
    send_logged(mailer, to, subject, html, "email_changed_notice")
