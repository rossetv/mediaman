"""Amazon SES client: the v2 HTTPS API, signed with SigV4, so it can go through an HTTPS proxy."""

from __future__ import annotations

import json
import re
from email.utils import formataddr, parseaddr

import requests

from mediaman.domain.mail import sigv4
from mediaman.domain.mail.plaintext import html_to_text
from mediaman.domain.mail.sending import (
    MailTransportError,
    fold_subject,
    request_never_left,
    validate_header_value,
)
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError
from mediaman.platform.http.url_safety import AWS_REGION_PATTERN
from mediaman.shared.email_validation import validate_email_address as _validate_recipient
from mediaman.shared.time import now_utc

AWS_REGION_RE = re.compile(AWS_REGION_PATTERN)

#: An access key id: AKIA (long-term) or ASIA (temporary) and the rest in capitals and digits.
ACCESS_KEY_ID_RE = re.compile(r"[A-Z0-9]{16,128}")

_PATH = "/v2/email/outbound-emails"
_CONTENT_TYPE = "application/json"

# Only a 429 is retried at once. After a 502 or 504 a gateway may have lost the answer to a message
# SES took, and a send has no idempotency key, so repeating it could deliver twice. A 500 or 503
# is SES's own refusal: whoever sends tries again later, not within the outage.
_RETRYABLE_POST_STATUSES = frozenset({429})

# SES takes a header's value only as printable ASCII: at most 995 characters, and name and
# value together at most 996.
_HEADER_VALUE_MAX = 995
_HEADER_MAX = 996
_PRINTABLE_ASCII = re.compile(r"[ -~]*")

# What SES answers a SendEmail without Content: it checks a request's shape before the key's
# permission or the from address, so this answer proves the key and its region, nothing more.
_NO_CONTENT = re.compile(r"at 'content' failed to satisfy", re.IGNORECASE)


class SesCheckError(MailTransportError):
    """The check's refusal: *code* for the machine, the message for a person."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _ses_message(body: str) -> str:
    try:
        parsed = json.loads(body)
    except ValueError:
        return body
    return str(parsed.get("message") or "") if isinstance(parsed, dict) else body


def _check_failure(exc: SafeHTTPError) -> SesCheckError:
    message = _ses_message(exc.body_snippet)
    text = message.lower()
    if exc.status_code == 403:
        if "security token" in text:
            return SesCheckError("auth_failed", "Amazon SES doesn’t know this access key ID.")
        if "signature expired" in text or "not yet current" in text:
            return SesCheckError(
                "clock_skew", "This server’s clock is off, so Amazon SES refused the signature."
            )
        if "signature" in text:
            return SesCheckError(
                "auth_failed", "The secret access key doesn’t match the access key ID."
            )
        return SesCheckError("auth_failed", "Amazon SES refused the key.")
    said = f": {message}" if message else ""
    return SesCheckError(
        f"other: HTTP {exc.status_code}", f"Amazon SES answered HTTP {exc.status_code}{said}"
    )


def ses_host(region: str) -> str:
    if not AWS_REGION_RE.fullmatch(region):
        raise ValueError("not an AWS region name")
    return f"email.{region}.amazonaws.com"


def _from_header(from_address: str) -> str:
    """The From address as SES takes it: a display name outside ASCII is RFC 2047 encoded."""
    name, address = parseaddr(from_address)
    _validate_recipient(address)
    return formataddr((name, address)) if name else address


class SesClient:
    """Sends email through Amazon SES's ``SendEmail`` call, as a Simple message.

    Needs only the ``ses:SendEmail`` permission, for sending and for its check alike. No
    configuration set is named, so the sending identity's default applies.
    """

    def __init__(
        self, region: str, access_key_id: str, secret_access_key: str, from_address: str
    ) -> None:
        validate_header_value(from_address, "from")
        if not ACCESS_KEY_ID_RE.fullmatch(access_key_id):
            raise ValueError("not an AWS access key id")
        if not secret_access_key or not secret_access_key.isascii():
            raise ValueError("not an AWS secret access key")
        self._region = region
        self._host = ses_host(region)
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._from = _from_header(from_address)
        self._http = SafeHTTPClient(session=requests.Session())

    def _post(self, body: bytes, *, retry: bool) -> None:
        amz_date = sigv4.amz_date(now_utc())
        headers = {"host": self._host, "content-type": _CONTENT_TYPE, "x-amz-date": amz_date}
        signed = sigv4.sign(
            method="POST",
            path=_PATH,
            headers=headers,
            body=body,
            access_key_id=self._access_key_id,
            secret_access_key=self._secret_access_key,
            region=self._region,
            service="ses",
            amz_date=amz_date,
        )
        self._http.post(
            f"https://{self._host}{_PATH}",
            data=body,
            headers={
                "Content-Type": _CONTENT_TYPE,
                "X-Amz-Date": amz_date,
                "Authorization": signed.authorization,
            },
            timeout=(5.0, 30.0),
            retry=retry,
            jitter_strategy="full",
            retryable_statuses=_RETRYABLE_POST_STATUSES,
            retry_transport_error=request_never_left,
        )

    def message(
        self, *, to: str, subject: str, html: str, unsubscribe_url: str | None = None
    ) -> dict[str, object]:
        """The ``SendEmail`` request body for one message."""
        _validate_recipient(to)
        subject = fold_subject(subject)
        validate_header_value(subject, "subject")
        simple: dict[str, object] = {
            "Subject": {"Data": subject, "Charset": "UTF-8"},
            "Body": {
                "Html": {"Data": html, "Charset": "UTF-8"},
                "Text": {"Data": html_to_text(html), "Charset": "UTF-8"},
            },
        }
        if unsubscribe_url:
            validate_header_value(unsubscribe_url, "List-Unsubscribe")
            value = f"<{unsubscribe_url}>"
            # The link is in the mail's body too; a header SES would refuse is left out.
            name = "List-Unsubscribe"
            if (
                len(value) <= _HEADER_VALUE_MAX
                and len(name) + len(value) <= _HEADER_MAX
                and _PRINTABLE_ASCII.fullmatch(value)
            ):
                simple["Headers"] = [
                    {"Name": name, "Value": value},
                    {"Name": "List-Unsubscribe-Post", "Value": "List-Unsubscribe=One-Click"},
                ]
        return {
            "FromEmailAddress": self._from,
            "Destination": {"ToAddresses": [to]},
            "Content": {"Simple": simple},
        }

    def send(self, *, to: str, subject: str, html: str, unsubscribe_url: str | None = None) -> None:
        """Send *html* with a plain-text alternative made from it, as the Mailgun client does."""
        body = self.message(to=to, subject=subject, html=html, unsubscribe_url=unsubscribe_url)
        self._post(json.dumps(body).encode("utf-8"), retry=True)

    def check_reachable(self) -> None:
        """Confirm the keys and the region, and nothing else; nothing can be sent.

        It signs a ``SendEmail`` with no content. SES refuses an unknown key or a wrong secret
        with a 403, then refuses the missing content with a 400, and only after that would it
        weigh the key's permission and the from address. So whether this key may send from
        that address, and whether it is verified, shows only when a real email is sent.
        """
        try:
            self._post(b"{}", retry=False)
        except SafeHTTPError as exc:
            if exc.status_code == 400 and _NO_CONTENT.search(_ses_message(exc.body_snippet)):
                return
            if exc.status_code in (400, 403, 404):
                raise _check_failure(exc) from exc
            raise
        raise SesCheckError("other: unexpected answer", "Amazon SES took a request with no email.")
