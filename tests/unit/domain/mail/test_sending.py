"""What a provider answered, as the logs say it: one line, every address masked."""

from __future__ import annotations

import smtplib
import ssl

import pytest

from mediaman.domain.mail.sending import MailTransportError, describe_refusal, may_have_gone
from mediaman.platform.http import SafeHTTPError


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
        (_wrapped(TimeoutError("timed out")), "TimeoutError: timed out"),
        (_wrapped(TimeoutError()), "TimeoutError"),
        (MailTransportError("refused by SSRF guard"), "refused by SSRF guard"),
    ],
    ids=["ses", "smtp-recipient", "smtp-sender", "smtp-login", "no-reply", "bare", "no-cause"],
)
def test_each_provider_s_answer_is_one_masked_line(refusal, said):
    assert describe_refusal(refusal) == said


def test_a_long_reply_is_cut_after_the_addresses_are_masked():
    reply = "x" * 180 + " user@example.com " + "y" * 300
    said = describe_refusal(SafeHTTPError(400, reply, "https://x/"))
    assert len(said) == 200
    assert "user@" not in said
    assert said.endswith(" u***@examp")


@pytest.mark.parametrize(
    ("cause", "said"),
    [
        (
            ssl.SSLCertVerificationError(
                1, "certificate verify failed: Hostname mismatch, not valid for 'mx.example.com'"
            ),
            "smtp.example.com:587 SSLCertVerificationError: certificate verify failed: "
            "Hostname mismatch, not valid for 'mx.example.com'",
        ),
        (
            FileNotFoundError(2, "No such file or directory"),
            "smtp.example.com:587 FileNotFoundError: [Errno 2] No such file or directory",
        ),
        (
            ConnectionRefusedError("refused by postmaster@example.com"),
            "smtp.example.com:587 ConnectionRefusedError: refused by p***@example.com",
        ),
    ],
    ids=["hostname-mismatch", "missing-bundle", "refused"],
)
def test_a_failure_without_a_reply_keeps_its_words_and_names_the_server(cause, said):
    exc = MailTransportError(type(cause).__name__, server="smtp.example.com:587")
    exc.__cause__ = cause
    assert describe_refusal(exc) == said


@pytest.mark.parametrize(
    ("status", "maybe"),
    [(400, False), (429, False), (500, False), (502, True), (503, False), (504, True)],
)
def test_a_gateway_that_lost_the_answer_leaves_a_mail_that_may_be_out(status, maybe):
    """A 500 or 503 is the provider's own refusal: were it taken for sent, an outage would lose
    every mail."""
    assert may_have_gone(SafeHTTPError(status, "", "https://x/")) is maybe


def test_a_failure_nobody_foresaw_says_nothing_of_the_mail():
    assert may_have_gone(RuntimeError("cut off"))
    assert not may_have_gone(ValueError("no address"))
