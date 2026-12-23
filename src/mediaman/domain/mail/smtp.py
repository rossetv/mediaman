"""SMTP client over STARTTLS or implicit TLS, never in the clear.

SMTP needs a direct connection to the server: it cannot go through an HTTPS proxy.
"""

from __future__ import annotations

import os
import re
import smtplib
import socket
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from email import policy
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from typing import Any

from requests.utils import DEFAULT_CA_BUNDLE_PATH

from mediaman.domain.mail.plaintext import html_to_text
from mediaman.domain.mail.sending import (
    MailTransportError,
    fold_subject,
    validate_header_value,
)
from mediaman.platform.http import resolve_safe_outbound_url
from mediaman.platform.http._url_safety_blocks import _host_is_metadata
from mediaman.shared.email_validation import validate_email_address as _validate_recipient

#: How the connection is made safe: STARTTLS on a plain port, or TLS from the first byte.
SMTP_SECURITY = ("starttls", "tls")
DEFAULT_PORTS = {"starttls": 587, "tls": 465}

#: A host name or an IP address, nothing that could carry a path, a user or a scheme.
SMTP_HOST_RE = re.compile(r"[A-Za-z0-9.-]{1,253}|\[?[0-9A-Fa-f:.]{2,45}\]?")

_TIMEOUT_SECONDS = 15.0

# RFC 5322's line limit, so a long List-Unsubscribe link goes out whole, never as encoded-words.
# 7bit: a body outside ASCII is encoded, so a server without 8BITMIME takes it.
_POLICY = policy.default.clone(max_line_length=998, cte_type="7bit")


def _tls_context() -> ssl.SSLContext:
    """The CAs the HTTPS client trusts: ``REQUESTS_CA_BUNDLE`` (or ``CURL_CA_BUNDLE``) when
    set, else the bundle shipped with requests. The host name is checked.
    """
    bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")
    if bundle and os.path.isdir(bundle):
        return ssl.create_default_context(capath=bundle)
    return ssl.create_default_context(cafile=bundle or DEFAULT_CA_BUNDLE_PATH)


class _NotesTheMessage(smtplib.SMTP):
    """Knows whether it began to give the server a message."""

    message_given = False

    def data(self, msg: Any) -> tuple[int, bytes]:
        self.message_given = True
        return super().data(msg)


class _PinnedSMTP(_NotesTheMessage):
    """Connects to the address the SSRF guard checked, not to a fresh DNS answer, and verifies
    the certificate STARTTLS brings against the host name.
    """

    def __init__(self, address: str, server_hostname: str, timeout: float) -> None:
        self._address = address
        super().__init__(timeout=timeout)
        self._host = server_hostname

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        return socket.create_connection((self._address, port), timeout, self.source_address)


class _PinnedSMTPSSL(_NotesTheMessage, smtplib.SMTP_SSL):
    """Connects to the checked address, and verifies the certificate against the host name."""

    def __init__(
        self, address: str, server_hostname: str, timeout: float, context: ssl.SSLContext
    ) -> None:
        self._address = address
        super().__init__(timeout=timeout, context=context)
        self._host = server_hostname

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        sock = socket.create_connection((self._address, port), timeout, self.source_address)
        return self.context.wrap_socket(sock, server_hostname=self._host)


class SmtpClient:
    """Sends the same message the Mailgun client does: HTML, a text alternative made from it,
    and List-Unsubscribe when given. Failures of the server or the connection are raised as
    MailTransportError, the smtplib or socket error as its cause.
    """

    def __init__(
        self,
        host: str,
        port: int,
        security: str,
        username: str,
        password: str,
        from_address: str,
    ) -> None:
        host = host.strip()
        if not SMTP_HOST_RE.fullmatch(host):
            raise ValueError("not an SMTP host name")
        if not 1 <= port <= 65535:
            raise ValueError("not a port")
        if security not in SMTP_SECURITY:
            raise ValueError("SMTP must use STARTTLS or TLS")
        if bool(username) != bool(password):
            raise ValueError("an SMTP login needs a user name and a password")
        if not (username.isascii() and password.isascii()):
            raise ValueError("smtplib logs in only with an ASCII user name and password")
        for value, field in ((username, "username"), (password, "password")):
            validate_header_value(value, field)
        validate_header_value(from_address, "from")
        envelope = parseaddr(from_address)[1]
        _validate_recipient(envelope)
        self._host = host.strip("[]")
        self._port = port
        self._server = f"{host}:{port}"
        self._security = security
        self._username = username
        self._password = password
        self._from = from_address
        self._envelope_from = envelope

    def _addresses(self) -> tuple[str, ...]:
        """Every address the SSRF guard checked, in the resolver's order."""
        literal = f"[{self._host}]" if ":" in self._host else self._host
        safe, host, pinned = resolve_safe_outbound_url(f"https://{literal}:{self._port}")
        if not safe:
            # The guard refuses a name it cannot look up like one it refuses by policy, so a
            # name it did not refuse before DNS is looked up again to tell the two apart.
            if host is not None and not _host_is_metadata(host):
                try:
                    socket.getaddrinfo(self._host, self._port)
                except socket.gaierror as exc:
                    if exc.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", None)):
                        raise MailTransportError("host not found", server=self._server) from exc
                    raise MailTransportError("host lookup failed", server=self._server) from exc
                except UnicodeError as exc:
                    # A name the resolver cannot even encode (an empty or over-long label).
                    raise MailTransportError("host not found", server=self._server) from exc
                except OSError:
                    pass
            raise MailTransportError("refused by SSRF guard", server=self._server)
        return pinned or (self._host,)

    def _connect(self, context: ssl.SSLContext) -> _NotesTheMessage:
        """Connected to the first checked address that answers; the last failure if none does."""
        failure: OSError = ConnectionError("no address to connect to")
        for address in self._addresses():
            smtp: _NotesTheMessage
            if self._security == "tls":
                smtp = _PinnedSMTPSSL(address, self._host, _TIMEOUT_SECONDS, context)
            else:
                smtp = _PinnedSMTP(address, self._host, _TIMEOUT_SECONDS)
            try:
                smtp.connect(self._host, self._port)
            except OSError as exc:
                smtp.close()
                failure = exc
                continue
            return smtp
        raise failure

    @contextmanager
    def _session(self) -> Iterator[_NotesTheMessage]:
        try:
            context = _tls_context()
            smtp = self._connect(context)
            try:
                if self._security == "starttls":
                    smtp.starttls(context=context)
                    smtp.ehlo()
                if self._username:
                    smtp.login(self._username, self._password)
                yield smtp
            finally:
                try:
                    smtp.quit()
                except (smtplib.SMTPException, OSError):
                    smtp.close()
        # A UnicodeError is a ValueError, which callers take for a bad recipient.
        except (smtplib.SMTPException, OSError, UnicodeError) as exc:
            raise MailTransportError(type(exc).__name__, server=self._server) from exc

    def message(
        self, *, to: str, subject: str, html: str, unsubscribe_url: str | None = None
    ) -> EmailMessage:
        _validate_recipient(to)
        subject = fold_subject(subject)
        validate_header_value(subject, "subject")
        msg = EmailMessage(policy=_POLICY)
        msg["From"] = self._from
        msg["To"] = to
        msg["Subject"] = subject
        msg["Date"] = formatdate(usegmt=True)
        msg["Message-ID"] = make_msgid(domain=self._envelope_from.rpartition("@")[2])
        if unsubscribe_url:
            validate_header_value(unsubscribe_url, "List-Unsubscribe")
            msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
            msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        msg.set_content(html_to_text(html))
        msg.add_alternative(html, subtype="html")
        return msg

    def send(self, *, to: str, subject: str, html: str, unsubscribe_url: str | None = None) -> None:
        msg = self.message(to=to, subject=subject, html=html, unsubscribe_url=unsubscribe_url)
        with self._session() as smtp:
            try:
                smtp.send_message(msg, from_addr=self._envelope_from, to_addrs=[to])
            except OSError as exc:
                # smtplib's refusals are OSErrors too: those are an answer.
                answered = isinstance(
                    exc, smtplib.SMTPResponseException | smtplib.SMTPRecipientsRefused
                )
                if answered or not smtp.message_given:
                    raise
                raise MailTransportError(
                    type(exc).__name__, server=self._server, maybe_sent=True
                ) from exc

    def check_reachable(self) -> None:
        """Connect, secure the connection, log in when a user is set, and leave; nothing is sent."""
        with self._session() as smtp:
            code, _ = smtp.noop()
            if code != 250:
                raise MailTransportError(f"NOOP answered {code}", server=self._server)
