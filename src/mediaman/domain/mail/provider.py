"""Which mail provider sends mediaman's email, and the client for it built from the settings.

An install that never chose a provider sends through Mailgun, as every install did before
there was a choice, so Mailgun settings saved then keep working with no step to take.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping

from mediaman.domain.mail.sending import MailSender
from mediaman.shared.settings_reader import get_string_setting

logger = logging.getLogger(__name__)

MAIL_PROVIDERS = ("mailgun", "ses", "smtp")
DEFAULT_PROVIDER = "mailgun"

#: What each provider must have saved before it can send.
REQUIRED_SETTINGS: dict[str, tuple[str, ...]] = {
    "mailgun": ("mailgun_domain", "mailgun_api_key", "mailgun_from_address"),
    "ses": ("ses_region", "ses_access_key_id", "ses_secret_access_key", "ses_from_address"),
    "smtp": ("smtp_host", "smtp_from_address"),
}

#: What each provider reads besides what it requires.
OPTIONAL_SETTINGS: dict[str, tuple[str, ...]] = {
    "mailgun": (),
    "ses": (),
    "smtp": ("smtp_port", "smtp_security", "smtp_username", "smtp_password"),
}

#: Every setting that decides how mail is sent.
MAIL_SETTING_KEYS: frozenset[str] = frozenset(
    {"mail_provider"}
    | {k for keys in REQUIRED_SETTINGS.values() for k in keys}
    | {k for keys in OPTIONAL_SETTINGS.values() for k in keys}
)


def chosen_provider(value: object) -> str:
    """The provider a stored ``mail_provider`` value names; Mailgun when it names none."""
    return value if isinstance(value, str) and value in MAIL_PROVIDERS else DEFAULT_PROVIDER


def missing_settings(provider: str, values: Mapping[str, object]) -> list[str]:
    return [key for key in REQUIRED_SETTINGS[provider] if not str(values.get(key) or "").strip()]


def build_mailer(provider: str, values: Mapping[str, object]) -> MailSender:
    """The client for *provider* from *values* (settings by key). Raises ValueError when a value
    cannot be used, such as a region that is no AWS region.
    """

    def v(key: str) -> str:
        return str(values.get(key) or "")

    # Each client is looked up on its module when called, where tests replace it.
    if provider == "ses":
        from mediaman.domain.mail import ses

        return ses.SesClient(
            v("ses_region"),
            v("ses_access_key_id"),
            v("ses_secret_access_key"),
            v("ses_from_address"),
        )
    if provider == "smtp":
        from mediaman.domain.mail import smtp

        security = v("smtp_security") or "starttls"
        port_text = v("smtp_port")
        if port_text and not port_text.isdigit():
            raise ValueError("not a port")
        port = int(port_text) if port_text else smtp.DEFAULT_PORTS.get(security, 0)
        return smtp.SmtpClient(
            v("smtp_host"),
            port,
            security,
            v("smtp_username"),
            str(values.get("smtp_password") or ""),
            v("smtp_from_address"),
        )
    from mediaman.domain.mail import mailgun

    return mailgun.MailgunClient(
        v("mailgun_domain"), v("mailgun_api_key"), v("mailgun_from_address")
    )


def read_mail_settings(conn: sqlite3.Connection, secret_key: str) -> tuple[str, dict[str, str]]:
    """The provider in use and its saved settings, secrets decrypted."""
    provider = chosen_provider(get_string_setting(conn, "mail_provider", secret_key=secret_key))
    keys = REQUIRED_SETTINGS[provider] + OPTIONAL_SETTINGS[provider]
    return provider, {k: get_string_setting(conn, k, secret_key=secret_key) for k in keys}


def load_mailer(
    conn: sqlite3.Connection, secret_key: str, *, unusable_level: int = logging.WARNING
) -> MailSender | None:
    """The client for the provider in use, or None when it is not set up or a saved value
    cannot be used, which is logged at *unusable_level*.

    An empty from-address counts as not set up, as most MTAs reject an empty From header.
    """
    provider, values = read_mail_settings(conn, secret_key)
    if missing_settings(provider, values):
        return None
    try:
        return build_mailer(provider, values)
    except ValueError as exc:
        logger.log(unusable_level, "mail.settings_unusable provider=%s reason=%s", provider, exc)
        return None
