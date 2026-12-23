"""What every mail provider's client offers, and the checks they share."""

from __future__ import annotations

import re
import smtplib
from typing import Protocol

import requests
from urllib3.exceptions import NewConnectionError

from mediaman.platform.http import SafeHTTPError
from mediaman.shared.format import log_snippet, mask_addresses


class MailSender(Protocol):
    def send(
        self, *, to: str, subject: str, html: str, unsubscribe_url: str | None = None
    ) -> None: ...

    def check_reachable(self) -> None: ...


class MailTransportError(Exception):
    """A send or check through a mail server failed; a later try may work. *server* is the
    host and port it was sent to, when that is not an HTTP API. *maybe_sent* is for a message
    given whole to a server that then said nothing.
    """

    def __init__(
        self, message: str = "", *, server: str | None = None, maybe_sent: bool = False
    ) -> None:
        super().__init__(message)
        self.server = server
        self.maybe_sent = maybe_sent


def _said(reply: bytes | str) -> str:
    return reply.decode("utf-8", "replace") if isinstance(reply, bytes) else reply


def describe_refusal(exc: BaseException) -> str:
    """What the provider answered, as one line for a log, with every address in it masked."""
    server = exc.server if isinstance(exc, MailTransportError) else None
    if isinstance(exc, MailTransportError) and exc.__cause__ is not None:
        exc = exc.__cause__
    if isinstance(exc, SafeHTTPError):
        answer = f"{exc.status_words} {exc.body_snippet}"
    elif isinstance(exc, smtplib.SMTPRecipientsRefused):
        answer = "; ".join(f"{code} {_said(reply)}" for code, reply in exc.recipients.values())
    elif isinstance(exc, smtplib.SMTPResponseException):
        answer = f"{exc.smtp_code} {_said(exc.smtp_error)}"
    elif isinstance(exc, MailTransportError):
        answer = str(exc)
    else:
        answer = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    if server:
        answer = f"{server} {answer}"
    return log_snippet(mask_addresses(answer), 200)


# Characters that must never appear in RFC 2822 header values (subject,
# from, to) — a newline would allow header injection.
_HEADER_INJECT_CHARS = frozenset("\r\n\0")


def validate_header_value(value: str, field: str) -> None:
    """Raise ValueError if *value* contains CR, LF, or NUL (header injection guard)."""
    if any(c in value for c in _HEADER_INJECT_CHARS):
        raise ValueError(f"Header field '{field}' contains illegal characters")


# Line separators beyond CR and LF that Python's email package refuses in a header value.
_SUBJECT_SEPARATORS = str.maketrans(dict.fromkeys("\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029", " "))


def fold_subject(subject: str) -> str:
    """*subject* with the line separators other than CR and LF turned into spaces, so a title
    that holds one still goes out. CR and LF are left for ``validate_header_value`` to refuse.
    """
    return subject.translate(_SUBJECT_SEPARATORS)


_CONTROL_RUN = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


def one_line(text: str) -> str:
    """*text* with each run of control characters, line breaks included, turned into a space
    and the spaces tidied, so a title can sit in a subject without making it unsendable.
    """
    return " ".join(_CONTROL_RUN.sub(" ", text).split())


def request_never_left(exc: Exception) -> bool:
    """True when the failure happened before the request was sent, so a retry cannot duplicate it.

    That is a connect timeout, or a connection that could not be opened (refused, no route,
    DNS failure). A read timeout or a reset after the request went out may mean the provider
    accepted the message, so it is not retried.
    """
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    if isinstance(exc, requests.exceptions.ConnectionError) and exc.args:
        reason = getattr(exc.args[0], "reason", None)
        return isinstance(reason, NewConnectionError)
    return False


def may_have_gone(exc: BaseException) -> bool:
    """True when a send failed with no word on the message, which the provider may have taken: it
    left and no answer came, or a gateway lost the answer (502, 504), or nobody foresaw the
    failure. Another try could deliver it twice. A 500 or 503 is the provider's own refusal, to
    be tried again: were it taken for sent, an outage would lose every mail."""
    if isinstance(exc, MailTransportError):
        return exc.maybe_sent
    if isinstance(exc, SafeHTTPError):
        if exc.status_code == 0:
            return exc.__cause__ is not None and may_have_gone(exc.__cause__)
        return exc.status_code in (502, 504) or 200 <= exc.status_code < 300
    if not isinstance(exc, requests.RequestException):
        # The clients turn down an address or a header with a ValueError, before anything goes.
        return not isinstance(exc, ValueError)
    if isinstance(exc, requests.exceptions.SSLError | requests.exceptions.ProxyError):
        return False
    return isinstance(
        exc,
        requests.exceptions.ConnectionError
        | requests.exceptions.Timeout
        | requests.exceptions.ChunkedEncodingError,
    ) and not request_never_left(exc)
