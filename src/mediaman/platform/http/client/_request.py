"""Low-level transport and per-request helpers for the outbound HTTP client.

This module owns the request-engine seam that ``_core.SafeHTTPClient``
composes: the single-attempt transport function (``_dispatch``), the
per-call SSRF helper (``_resolve_outbound``), and the module-level timeout / size-cap defaults.

The transport and the SSRF guard are module globals of ``_core``, which
passes them to the helpers here; tests patch them there, as
``monkeypatch.setattr(_core, "_dispatch", ...)``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import requests

#: Default per-call timeouts.  Connect is short — a TCP handshake that hasn't
#: completed in 5 s means the target is unreachable.  Read is generous because
#: OpenAI and TMDB occasionally take 20-30 s.
_DEFAULT_TIMEOUT_SECONDS: tuple[float, float] = (5.0, 30.0)

#: Default response-size cap.  8 MiB is well above any sane JSON API payload
#: but low enough that a pathological upstream cannot pin memory on a worker.
_DEFAULT_MAX_BYTES = 8 * 1024 * 1024


def _build_user_agent() -> str:
    """Return ``mediaman/<version>`` for outbound HTTP attribution.

    Lazy import keeps this module free of an early package-level import.
    Falls back to a fixed string when the version cannot be resolved (e.g.
    running uninstalled from source).
    """
    try:
        from mediaman import __version__ as version

        return f"mediaman/{version}"
    except ImportError:
        return "mediaman/dev"


_USER_AGENT = _build_user_agent()


# rationale: caller / json / data / auth mirror ``requests.Session.request``
# (and ``requests.adapters.HTTPAdapter``), which themselves accept ``Any``
# for these parameters — there is no upstream stub that pins the shape.
# Tightening here would force every caller in the codebase to either cast
# or duplicate the requests library's permissive contract. The same
# applies to ``params: dict[str, Any]``: ``requests`` accepts values of
# any JSON-serialisable type for query parameters. The rationale below
# applies to every ``Any`` site in ``_dispatch`` and the verb methods
# on ``SafeHTTPClient``.


def _dispatch(
    caller: Any,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None,
    params: dict[str, Any] | None,
    json: Any,
    data: Any,
    auth: Any,
    timeout: tuple[float, float],
) -> requests.Response:
    """Issue a single HTTP request via *caller* with safe defaults.

    A separate function so tests can patch the transport at one well-known point
    without caring about the retry / SSRF machinery above it.
    """
    resp: requests.Response = caller.request(
        method,
        url,
        headers=headers,
        params=params,
        json=json,
        data=data,
        auth=auth,
        timeout=timeout,
        allow_redirects=False,
        stream=True,
    )
    return resp


def _resolve_outbound(
    resolve: Callable[..., tuple[bool, str | None, tuple[str, ...] | None]],
    url: str,
    allowed_hosts: frozenset[str] | None,
    strict_egress: bool = False,
) -> tuple[bool, str | None, tuple[str, ...] | None]:
    """Run the SSRF guard *resolve* on *url*, returning ``(safe, hostname, pinned_ips)``.

    ``strict_egress`` is forwarded only when true, for the same reason.
    ``allowed_hosts`` is only forwarded when the caller actually supplied an
    allowlist: a ``None`` allowlist is equivalent to omitting the kwarg from
    the upstream call, which preserves compatibility with monkeypatches that
    accept ``url`` alone (and the older ``url, strict_egress=...`` shape).
    """
    kwargs: dict[str, Any] = {}
    if allowed_hosts is not None:
        kwargs["allowed_hosts"] = allowed_hosts
    if strict_egress:
        kwargs["strict_egress"] = True
    return resolve(url, **kwargs)
