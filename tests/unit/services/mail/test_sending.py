"""What a provider answered, as the logs say it: one line, every address masked."""

from __future__ import annotations

import smtplib

import pytest

from mediaman.services.infra import SafeHTTPError
from mediaman.services.mail.sending import MailTransportError, describe_refusal


def _wrapped(cause: BaseException) -> MailTransportError:
    try:
        raise MailTransportError(type(cause).__name__) from cause
    except MailTransportError as exc:
        return exc


@pytest.mark.parametrize(
    ("refusal", "said"),
    [
        (
            SafeHTTPError(
                400,
                '{"message":"Email address is not verified: Media@Example.com"}',
                "https://email.eu-west-1.amazonaws.com/v2/email/outbound-emails",
            ),
            'HTTP 400 {"message":"Email address is not verified: M***@Example.com"}',
        ),
        (
            _wrapped(
                smtplib.SMTPRecipientsRefused(
                    {"user@example.com": (550, b"5.1.1 <user@example.com>\r\n unknown user")}
                )
            ),
            "550 5.1.1 <u***@example.com> unknown user",
        ),
        (
            _wrapped(smtplib.SMTPSenderRefused(553, b"not yours", "media@example.com")),
            "553 not yours",
        ),
        (_wrapped(smtplib.SMTPAuthenticationError(535, b"5.7.8 bad login")), "535 5.7.8 bad login"),
        (_wrapped(TimeoutError("timed out")), "TimeoutError"),
        (MailTransportError("refused by SSRF guard"), "refused by SSRF guard"),
    ],
    ids=["ses", "smtp-recipient", "smtp-sender", "smtp-login", "no-reply", "no-cause"],
)
def test_each_provider_s_answer_is_one_masked_line(refusal, said):
    assert describe_refusal(refusal) == said


def test_a_long_reply_is_cut_after_the_addresses_are_masked():
    reply = "x" * 180 + " user@example.com " + "y" * 300
    said = describe_refusal(SafeHTTPError(400, reply, "https://x/"))
    assert len(said) == 200
    assert "user@" not in said
    assert said.endswith(" u***@examp")
