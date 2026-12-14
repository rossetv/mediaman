"""Amazon SES client: the v2 HTTPS API, signed with SigV4, so it can go through an HTTPS proxy."""

from __future__ import annotations

import json
import re
from email.utils import formataddr, parseaddr

import requests

from mediaman.core.email_validation import validate_email_address as _validate_recipient
from mediaman.core.time import now_utc
from mediaman.services.infra import SafeHTTPClient, SafeHTTPError
from mediaman.services.infra.url_safety import AWS_REGION_PATTERN
from mediaman.services.mail import sigv4
from mediaman.services.mail.plaintext import html_to_text
from mediaman.services.mail.sending import request_never_left, validate_header_value

AWS_REGION_RE = re.compile(AWS_REGION_PATTERN)

#: An access key id: AKIA (long-term) or ASIA (temporary) and the rest in capitals and digits.
ACCESS_KEY_ID_RE = re.compile(r"[A-Z0-9]{16,128}")

_PATH = "/v2/email/outbound-emails"
_CONTENT_TYPE = "application/json"

# Only a 429 is retried: SES refused the message outright. A 5xx can follow a message SES
# already accepted, and a send has no idempotency key, so repeating it could deliver twice.
_RETRYABLE_POST_STATUSES = frozenset({429})

# SES takes a header's value only as printable ASCII, at most this long.
_HEADER_VALUE_MAX = 995
_PRINTABLE_ASCII = re.compile(r"[ -~]*")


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
            if len(value) <= _HEADER_VALUE_MAX and _PRINTABLE_ASCII.fullmatch(value):
                simple["Headers"] = [{"Name": "List-Unsubscribe", "Value": value}]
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
        """Sign a ``SendEmail`` that holds no message, so nothing can be sent.

        SES checks the signature before the request: a refused key answers 403, while a
        key it takes gets a 400 for the empty request.
        """
        try:
            self._post(b"{}", retry=False)
        except SafeHTTPError as exc:
            if exc.status_code != 400:
                raise
