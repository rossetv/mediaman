"""Settings URL-field validation: the _URL_FIELDS set, _scrub_url_for_log (strips credentials
and query strings before logging) and validate_url_fields. Kept narrow so the URL handling
does not inflate the package __init__.
"""

from __future__ import annotations

import concurrent.futures
import ipaddress
import logging
import socket
from collections.abc import Mapping
from urllib.parse import urlparse as _urlparse

from fastapi.responses import JSONResponse

from mediaman.services.infra import is_safe_outbound_url
from mediaman.web.responses import respond_err

logger = logging.getLogger(__name__)

#: Each URL field, by the name the page gives it.
_URL_LABELS: dict[str, str] = {
    "base_url": "Base URL",
    "plex_url": "Plex URL",
    "plex_public_url": "Plex Public URL",
    "sonarr_url": "Sonarr URL",
    "sonarr_public_url": "Sonarr Public URL",
    "radarr_url": "Radarr URL",
    "radarr_public_url": "Radarr Public URL",
    "nzbget_url": "NZBGet URL",
    "nzbget_public_url": "NZBGet Public URL",
    "docker_proxy_url": "Docker proxy URL",
}

_URL_FIELDS: frozenset[str] = frozenset(_URL_LABELS)


def _scrub_url_for_log(candidate: str) -> str:
    """Return a log-safe form of candidate: scheme://host[:port]/<path truncated to 32 chars>.

    The candidate is user-supplied and may carry a password (http://admin:pw@host), an API
    key in the query string or attacker-tagged content for the log viewer, so userinfo,
    query and fragment are dropped. If the URL fails to parse, a length-only marker is
    returned.
    """
    try:
        parsed = _urlparse(candidate)
        port_number = parsed.port
    except (ValueError, TypeError):
        return f"<unparseable len={len(candidate)}>"
    scheme = (parsed.scheme or "").lower() or "?"
    host = parsed.hostname or "?"
    port = f":{port_number}" if port_number is not None else ""
    path = parsed.path or ""
    if len(path) > 32:
        path = path[:32] + "…"
    return f"{scheme}://{host}{port}{path}"


def _refusal(netloc: str) -> str:
    if "@" in netloc:
        return "must not hold a user name or password."
    return "can’t be used: its server can’t be found, or mediaman may not connect to it."


#: How long the lookup that tells a mistyped name apart may take before the plain refusal is given.
_LOOKUP_TIMEOUT_SECONDS = 2.0

#: One bounded pool for those lookups: a refused host must not start a thread per attempt.
_LOOKUP_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="settings-url-lookup"
)


def _not_found(host: str | None) -> bool:
    """Whether *host* is a name no address is found for; never for an address typed as one."""
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    # getaddrinfo has no time limit of its own; a refused save must not wait on a slow resolver.
    future = _LOOKUP_POOL.submit(socket.getaddrinfo, host, None)
    try:
        future.result(timeout=_LOOKUP_TIMEOUT_SECONDS)
    except concurrent.futures.TimeoutError:
        future.cancel()
        return False
    except (socket.gaierror, UnicodeError):
        # A malformed name (an empty label, one over 63 characters) fails its IDNA encoding.
        return True
    except OSError:
        return False
    return False


#: A refusal: its error code, its message, and ``not_found`` when the name has no address.
_Refusal = tuple[str, str, str | None]


def _url_refusal(url_key: str, label: str, candidate: str) -> _Refusal | None:
    """The refusal of one URL field, or None when it may be saved."""
    if len(candidate) > 2048:
        return "url_too_long", f"{label} is too long.", None
    try:
        parsed = _urlparse(candidate)
    except ValueError:
        parsed = None
    if not parsed or parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "invalid_url", f"{label} must be an http:// or https:// address.", None
    try:
        _ = parsed.port
    except ValueError:
        return "invalid_url", f"{label} has a port that can’t be used.", None
    # Its requests are built on this address: nothing may follow the path.
    if url_key == "docker_proxy_url" and ("?" in candidate or "#" in candidate):
        return "invalid_url", f"{label} must not end in a query (?) or a fragment (#).", None
    # mediaman never connects to the base URL, it only builds links others open with it.
    if url_key == "base_url":
        if "@" in parsed.netloc:
            return "invalid_url", f"{label} {_refusal(parsed.netloc)}", None
        return None
    # URL is validated pre-save against admin-typed input; no conn-derived allowlist applies here.
    if not is_safe_outbound_url(candidate):
        logger.warning(
            "settings.ssrf_blocked key=%s value=%s",
            url_key,
            _scrub_url_for_log(candidate),
        )
        # A mistyped name reads apart from an address mediaman may not use.
        if "@" not in parsed.netloc and _not_found(parsed.hostname):
            return (
                "ssrf_blocked",
                f"{label} can’t be used: its server can’t be found.",
                "not_found",
            )
        return "ssrf_blocked", f"{label} {_refusal(parsed.netloc)}", None
    return None


def validate_url_fields(body: Mapping[str, object]) -> JSONResponse | None:
    """Validate all URL fields in body. Returns a JSONResponse error if any is invalid (too
    long, wrong scheme or blocked by the SSRF guard), else None.

    The error and message are the first refused field's; ``detail`` lists every refused field,
    so the page can mark each one and save the rest without them.
    """
    refused: list[tuple[str, str, str, str | None]] = []
    for url_key, label in _URL_LABELS.items():
        if body.get(url_key):
            refusal = _url_refusal(url_key, label, str(body[url_key]).strip())
            if refusal is not None:
                refused.append((url_key, *refusal))
    if not refused:
        return None
    _key, error, message, _why = refused[0]
    return respond_err(
        error,
        status=400,
        message=message,
        detail=[
            {"loc": ["body", key], "msg": text, "text": text, **({"why": why} if why else {})}
            for key, _code, text, why in refused
        ],
    )
