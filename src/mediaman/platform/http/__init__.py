"""SSRF-aware outbound HTTP layer for mediaman.

Four focused modules make up the layer:

* ``dns_pinning`` — monkey-patch and per-thread pin context manager.
* ``streaming`` — size-capped, content-type-validated body reader.
* ``retry`` — Retry-After parsing and backoff orchestration.
* ``client`` — ``SafeHTTPClient`` and ``SafeHTTPError``.

Only the legitimate public surface is re-exported here; callers that need
implementation-detail names import them from the canonical sub-module.
"""

from __future__ import annotations

from mediaman.platform.http.client import SafeHTTPClient, SafeHTTPError, no_answer
from mediaman.platform.http.dns_pinning import (
    ensure_hook_installed,
    pin,
)
from mediaman.platform.http.url_safety import (
    PINNED_EXTERNAL_HOSTS,
    SSRFRefused,
    allowed_outbound_hosts,
    is_safe_outbound_url,
    resolve_safe_outbound_url,
)

__all__ = [
    "PINNED_EXTERNAL_HOSTS",
    "SSRFRefused",
    "SafeHTTPClient",
    "SafeHTTPError",
    "allowed_outbound_hosts",
    "ensure_hook_installed",
    "is_safe_outbound_url",
    "no_answer",
    "pin",
    "resolve_safe_outbound_url",
]
