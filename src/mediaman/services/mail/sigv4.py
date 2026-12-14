"""AWS Signature Version 4 for a request whose body is sent exactly as signed.

Only what the Amazon SES call needs: a path with no characters to escape, an optional query,
and the headers named in *headers*, which are the ones signed. Every other header the HTTP
session adds (length, user agent) is left out of the signature, as AWS allows.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote

ALGORITHM = "AWS4-HMAC-SHA256"


@dataclass(frozen=True, slots=True)
class Signed:
    """The steps of a signature, kept apart so each can be checked against AWS's examples."""

    canonical_request: str
    string_to_sign: str
    authorization: str


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def signing_key(secret_access_key: str, date: str, region: str, service: str) -> bytes:
    """The key derived for one day, region and service, from which every signature is made."""
    k_date = _hmac(("AWS4" + secret_access_key).encode("utf-8"), date)
    return _hmac(_hmac(_hmac(k_date, region), service), "aws4_request")


def _canonical_query(query: Mapping[str, str]) -> str:
    pairs = sorted((quote(k, safe="-_.~"), quote(v, safe="-_.~")) for k, v in query.items())
    return "&".join(f"{k}={v}" for k, v in pairs)


def sign(
    *,
    method: str,
    path: str,
    headers: Mapping[str, str],
    body: bytes,
    access_key_id: str,
    secret_access_key: str,
    region: str,
    service: str,
    amz_date: str,
    query: Mapping[str, str] | None = None,
) -> Signed:
    """Sign the request. *headers* must hold ``host`` and ``x-amz-date`` (equal to *amz_date*,
    ``YYYYMMDDTHHMMSSZ``); every header in it is signed.
    """
    canonical = {name.lower(): " ".join(value.strip().split()) for name, value in headers.items()}
    if "host" not in canonical or canonical.get("x-amz-date") != amz_date:
        raise ValueError("a SigV4 request signs its host and its x-amz-date")
    names = sorted(canonical)
    signed_headers = ";".join(names)
    canonical_request = "\n".join(
        [
            method.upper(),
            quote(path or "/", safe="/-_.~"),
            _canonical_query(query or {}),
            "".join(f"{name}:{canonical[name]}\n" for name in names),
            signed_headers,
            hashlib.sha256(body).hexdigest(),
        ]
    )
    date = amz_date[:8]
    scope = f"{date}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            ALGORITHM,
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    signature = hmac.new(
        signing_key(secret_access_key, date, region, service),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    authorization = (
        f"{ALGORITHM} Credential={access_key_id}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return Signed(canonical_request, string_to_sign, authorization)


def amz_date(now: datetime) -> str:
    """*now*, which must be in UTC, as SigV4 writes a time."""
    return now.strftime("%Y%m%dT%H%M%SZ")
