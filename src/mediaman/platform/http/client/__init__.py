"""``SafeHTTPClient`` — SSRF- and size-aware outbound HTTP wrapper.

Responsibility
--------------
Compose ``dns_pinning``, ``streaming``, and ``retry`` into a
single class that every outbound service call (Radarr, Sonarr, Plex, TMDB,
OMDb, Mailgun, Amazon SES, NZBGet, OpenAI) passes through.

The six safety properties it enforces, in order:

1. **SSRF re-validation** — ``resolve_safe_outbound_url``
   is called on every request, re-resolving DNS so a one-off whitelist check
   cannot be bypassed by a DNS rebind attack.
2. **DNS pinning** — the IP returned by the SSRF guard is pinned via
   ``pin`` for the duration of the request, closing the
   window between the safety check and the actual ``socket.getaddrinfo`` call.
3. **No redirects** — ``allow_redirects=False`` ensures the final response
   comes from the host we validated, not from a redirect target.
4. **Split timeout** — ``(connect=5, read=30)`` so a slow-loris read cannot
   pin a worker for the full minute a single-value timeout would allow.
5. **Size cap** — response bodies are streamed and aborted at ``max_bytes``
   (default 8 MiB), preventing a compromised upstream from exhausting memory.
6. **Retry only on idempotent methods** — GET retries 429/5xx by default;
   POST/PUT/DELETE never retry unless the caller passes ``retry=True``.

Errors are raised as ``SafeHTTPError``, which carries the final status
code, a truncated body snippet, and the URL so callers can log or surface the
failure without digging into a ``requests.Response``.

Package layout
--------------
This package decomposes the former single ``client.py`` along the seam the
``services-infra`` audit named:

* ``_errors`` — the ``SafeHTTPError`` exception type.
* ``_request`` — the single-attempt transport (``_dispatch``), the
  SSRF helper, and the timeout / size-cap defaults.
* ``_core`` — the ``SafeHTTPClient`` class, its verb methods, and the
  ``_request`` orchestration.

This module is the public barrel for ``SafeHTTPClient`` and
``SafeHTTPError``.

Test seams
----------
``SafeHTTPClient`` reads ``_dispatch`` and ``resolve_safe_outbound_url`` from
``_core``'s globals on every call, so tests patch them on ``_core``.
``time`` is re-exported because tests patch ``http_client.time.sleep`` and
the retry loop sleeps on the shared module.
"""

from __future__ import annotations

import logging
import time  # noqa: F401 — tests patch http.client.time.sleep via monkeypatch

from mediaman.platform.http.client._core import SafeHTTPClient
from mediaman.platform.http.client._errors import (
    SafeHTTPError,
    SafeHTTPRateLimited,
    no_answer,
    scrub_urls,
)
from mediaman.platform.http.client._request import (
    _DEFAULT_MAX_BYTES,
    _DEFAULT_TIMEOUT_SECONDS,
    _USER_AGENT,
    _build_user_agent,
)

logger = logging.getLogger(__name__)

__all__ = [
    "_DEFAULT_MAX_BYTES",
    "_DEFAULT_TIMEOUT_SECONDS",
    "_USER_AGENT",
    "SafeHTTPClient",
    "SafeHTTPError",
    "SafeHTTPRateLimited",
    "_build_user_agent",
    "no_answer",
    "scrub_urls",
]
