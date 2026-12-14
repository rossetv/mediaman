"""Which provider sends email, and the client built for it from the saved settings."""

from __future__ import annotations

import logging

import pytest

from mediaman.services.mail.mailgun import MailgunClient
from mediaman.services.mail.provider import (
    build_mailer,
    chosen_provider,
    load_mailer,
    missing_settings,
)
from mediaman.services.mail.ses import SesClient
from mediaman.services.mail.smtp import SmtpClient
from mediaman.web.repository.settings import write_settings
from mediaman.web.routes.settings.secrets import ALL_KEYS

MAILGUN = {
    "mailgun_domain": "mg.example.com",
    "mailgun_api_key": "key-test",
    "mailgun_from_address": "media@example.com",
}
SES = {
    "ses_region": "eu-west-1",
    "ses_access_key_id": "AKIAIOSFODNN7EXAMPLE",
    "ses_secret_access_key": "ses-secret-test",
    "ses_from_address": "media@example.com",
}
SMTP = {
    "smtp_host": "smtp.example.com",
    "smtp_from_address": "media@example.com",
    "smtp_username": "media",
    "smtp_password": "smtp-secret-test",
}


@pytest.fixture
def save(conn, secret_key):
    """Save settings as the Settings page does: secrets encrypted."""

    def _save(**values: object) -> None:
        write_settings(
            conn, body_dict=values, allowed_keys=ALL_KEYS, secret_key=secret_key, now="now"
        )

    return _save


class TestTheDefault:
    def test_mailgun_settings_saved_before_there_was_a_choice_still_send(
        self, conn, secret_key, save
    ):
        save(**MAILGUN)
        assert conn.execute("SELECT 1 FROM settings WHERE key='mail_provider'").fetchone() is None
        mailer = load_mailer(conn, secret_key)
        assert isinstance(mailer, MailgunClient)
        assert mailer._domain == "mg.example.com"
        assert mailer._api_key == "key-test"
        assert mailer._from == "media@example.com"

    def test_nothing_saved_is_nothing_set_up(self, conn, secret_key):
        assert load_mailer(conn, secret_key) is None

    @pytest.mark.parametrize("stored", [None, "", "postfix", 3])
    def test_a_value_naming_no_provider_is_mailgun(self, stored):
        assert chosen_provider(stored) == "mailgun"

    def test_mailgun_without_a_from_address_is_not_set_up(self, conn, secret_key, save):
        save(**{**MAILGUN, "mailgun_from_address": ""})
        assert load_mailer(conn, secret_key) is None


class TestAChoice:
    def test_amazon_ses_once_chosen(self, conn, secret_key, save):
        save(**MAILGUN, **SES, mail_provider="ses")
        mailer = load_mailer(conn, secret_key)
        assert isinstance(mailer, SesClient)
        # The secret was stored encrypted and is read back decrypted.
        row = conn.execute(
            "SELECT value, encrypted FROM settings WHERE key='ses_secret_access_key'"
        ).fetchone()
        assert row["encrypted"] == 1 and "ses-secret-test" not in row["value"]
        assert mailer._secret_access_key == "ses-secret-test"

    def test_smtp_once_chosen(self, conn, secret_key, save):
        save(**SMTP, mail_provider="smtp")
        mailer = load_mailer(conn, secret_key)
        assert isinstance(mailer, SmtpClient)
        assert (mailer._port, mailer._security) == (587, "starttls")
        assert mailer._password == "smtp-secret-test"

    def test_a_chosen_provider_not_yet_set_up_does_not_fall_back_to_mailgun(
        self, conn, secret_key, save
    ):
        save(**MAILGUN, **{**SES, "ses_secret_access_key": ""}, mail_provider="ses")
        assert load_mailer(conn, secret_key) is None

    def test_back_to_mailgun_keeps_the_others_saved(self, conn, secret_key, save):
        save(**MAILGUN, **SES, mail_provider="ses")
        save(mail_provider="mailgun")
        assert isinstance(load_mailer(conn, secret_key), MailgunClient)

    def test_a_saved_value_that_cannot_be_used_is_not_set_up(self, conn, secret_key, save, caplog):
        save(**{**SES, "ses_region": "nowhere"}, mail_provider="ses")
        with caplog.at_level(logging.WARNING):
            assert load_mailer(conn, secret_key) is None
        assert "mail.settings_unusable provider=ses" in caplog.text
        assert "ses-secret-test" not in caplog.text


class TestSmtpPorts:
    @pytest.mark.parametrize(
        ("security", "port", "expected"),
        [("", "", 587), ("starttls", "", 587), ("tls", "", 465), ("tls", "2465", 2465)],
    )
    def test_an_empty_port_is_the_one_its_security_uses(self, security, port, expected):
        mailer = build_mailer("smtp", {**SMTP, "smtp_security": security, "smtp_port": port})
        assert mailer._port == expected

    def test_a_port_that_is_no_number_is_refused(self):
        with pytest.raises(ValueError):
            build_mailer("smtp", {**SMTP, "smtp_port": "25a"})


def test_each_provider_names_what_it_still_needs():
    assert missing_settings("mailgun", {}) == list(MAILGUN)
    assert missing_settings("ses", {**SES, "ses_region": " "}) == ["ses_region"]
    assert missing_settings("smtp", {"smtp_host": "smtp.example.com"}) == ["smtp_from_address"]
