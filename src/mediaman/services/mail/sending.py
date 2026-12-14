"""What every mail provider's client offers, and the checks they share."""

from __future__ import annotations

from typing import Protocol

import requests
from urllib3.exceptions import NewConnectionError


class MailSender(Protocol):
    def send(
        self, *, to: str, subject: str, html: str, unsubscribe_url: str | None = None
    ) -> None: ...

    def check_reachable(self) -> None: ...


class MailTransportError(Exception):
    """A send or check through a mail server that is not an HTTP API failed; a later try may work."""


# Characters that must never appear in RFC 2822 header values (subject,
# from, to) — a newline would allow header injection.
_HEADER_INJECT_CHARS = frozenset("\r\n\0")


def validate_header_value(value: str, field: str) -> None:
    """Raise ValueError if *value* contains CR, LF, or NUL (header injection guard)."""
    if any(c in value for c in _HEADER_INJECT_CHARS):
        raise ValueError(f"Header field '{field}' contains illegal characters")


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
