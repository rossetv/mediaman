"""The ``SafeHTTPClient`` class — the public outbound HTTP surface.

This module owns the client class and its near-identical
``get``/``post``/``put``/``delete`` verb methods plus the ``_request``
orchestration that threads each call through the safety machinery. The
low-level transport, the per-call SSRF / dispatch indirection helpers, and
the timeout / size-cap defaults live in ``_request``; the error type
lives in ``_errors``.

``_dispatch`` and ``resolve_safe_outbound_url`` are read from this module's
globals on every call, so tests patch them here.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterable
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit

import requests

from mediaman.platform.http.client._errors import SafeHTTPError, SafeHTTPRateLimited
from mediaman.platform.http.client._request import (
    _DEFAULT_MAX_BYTES,
    _DEFAULT_TIMEOUT_SECONDS,
    _USER_AGENT,
    _dispatch,
    _resolve_outbound,
)
from mediaman.platform.http.dns_pinning import ensure_hook_installed, pin
from mediaman.platform.http.retry import (
    _RETRY_BACKOFFS,
    _retry_after_seconds,
    dispatch_loop,
    redact_secrets,
)
from mediaman.platform.http.streaming import _read_capped, _read_events
from mediaman.platform.http.url_safety import resolve_safe_outbound_url

#: Redirects ``follow_redirects`` will follow before refusing.
_MAX_REDIRECTS = 3

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


class _Redirect(Exception):
    """Internal: a redirect response the caller asked to follow."""

    def __init__(self, status_code: int, location: str) -> None:
        self.status_code = status_code
        self.location = location


class SafeHTTPClient:
    """SSRF- and size-aware wrapper around ``requests``.

    Instantiate one per logical outbound target so the connection pool
    (``session``) can be reused.  Every call re-validates the target URL via
    ``resolve_safe_outbound_url``,
    which re-resolves DNS — this is the DNS-rebind defence.

    When *allowed_hosts* is non-``None``, the URL's IDN-normalised hostname
    must additionally appear in that set (or in
    ``PINNED_EXTERNAL_HOSTS``) for
    the call to proceed. The deny-list still applies on top — an
    allowlisted host that resolves to a metadata IP is still refused. When
    ``None`` (the default), only the deny-list is consulted. Callers
    typically derive the set once at the boundary via
    ``allowed_outbound_hosts``.
    """

    def __init__(
        self,
        base_url: str = "",
        *,
        session: requests.Session | None = None,
        default_timeout: tuple[float, float] = _DEFAULT_TIMEOUT_SECONDS,
        default_max_bytes: int = _DEFAULT_MAX_BYTES,
        allowed_hosts: frozenset[str] | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/") if base_url else ""
        # If the caller didn't supply a Session, create a private one so the
        # connection pool is reused across calls.
        self._session = session or requests.Session()
        # Stamp every outbound request with our own User-Agent so server
        # operators can identify mediaman in their logs.  The previous default
        # ``python-requests/x.y.z`` gets aggressive rate-limit treatment on a
        # few upstreams (TMDB, OMDb).
        existing_ua = self._session.headers.get("User-Agent")
        # Only override the absent default or the bare ``python-requests/x.y``
        # UA. A caller that pre-seeded a *different* custom UA on the shared
        # session keeps it (deliberate — we respect an explicit choice), so
        # such a session never gets mediaman branding.
        if existing_ua is None or str(existing_ua).startswith("python-requests/"):
            self._session.headers["User-Agent"] = _USER_AGENT
        # Ask compliant servers not to compress the response. The streaming
        # guard in ``http.streaming._read_capped`` rejects any non-identity
        # ``Content-Encoding`` unconditionally (urllib3 inflates the body
        # before the size cap can apply, so a gzip bomb would otherwise pin
        # memory). Without this header ``requests`` advertises its default
        # ``gzip, deflate`` and upstreams (Plex confirmed) gzip the reply,
        # making every such call fail the guard. Requesting identity keeps
        # the size cap operating on wire bytes; the guard is then
        # belt-and-braces rather than a blanket failure.
        self._session.headers["Accept-Encoding"] = "identity"
        self._default_timeout = default_timeout
        self._default_max_bytes = default_max_bytes
        self._allowed_hosts = allowed_hosts

    def get(
        self,
        path_or_url: str,
        *,
        retry: bool = True,
        timeout: tuple[float, float] | None = None,
        max_bytes: int | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json: Any = None,
        data: Any = None,
        auth: Any = None,
        expected_content_type: str | None = None,
        follow_redirects: bool = False,
        strict_egress: bool = False,
        redact: Iterable[str] = (),
        total_timeout: float | None = None,
    ) -> requests.Response:
        """Perform an SSRF-checked GET; retries 429/5xx by default.

        With *follow_redirects*, up to ``_MAX_REDIRECTS`` redirects are followed, each
        re-checked by the SSRF guard. A 429 that outlasts the retries raises
        ``SafeHTTPRateLimited``. With *strict_egress*, the first URL and every
        redirect hop also refuse loopback, LAN and link-local targets. Each string in
        *redact* is kept out of every log line and error the call produces, wherever it
        sits in the URL. *total_timeout* bounds the whole call in seconds, every redirect hop included.
        """
        return self._request(
            "GET",
            path_or_url,
            retry=retry,
            timeout=timeout,
            max_bytes=max_bytes,
            headers=headers,
            params=params,
            json=json,
            data=data,
            auth=auth,
            expected_content_type=expected_content_type,
            follow_redirects=follow_redirects,
            strict_egress=strict_egress,
            redact=redact,
            total_timeout=total_timeout,
        )

    def post(
        self,
        path_or_url: str,
        *,
        retry: bool = False,
        timeout: tuple[float, float] | None = None,
        max_bytes: int | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json: Any = None,
        data: Any = None,
        auth: Any = None,
        expected_content_type: str | None = None,
        jitter_strategy: Literal["fixed", "full"] = "fixed",
        retryable_statuses: frozenset[int] | None = None,
        retry_transport_error: Callable[[Exception], bool] | None = None,
        on_event: Callable[[str], None] | None = None,
        strict_egress: bool = False,
    ) -> requests.Response:
        """Perform an SSRF-checked POST; no retries unless ``retry=True``.

        ``jitter_strategy``, ``retryable_statuses``, and ``retry_transport_error``
        thread through to ``dispatch_loop`` so retry-heavy callers (e.g. the
        mail POST paths) can opt into full-jitter backoff and a narrower
        retry policy without rolling their own retry primitive.

        With *on_event*, a successful answer must be a server-sent event stream:
        *on_event* is given each event's data as it arrives, and the response
        returned holds no body.
        """
        return self._request(
            "POST",
            path_or_url,
            retry=retry,
            timeout=timeout,
            max_bytes=max_bytes,
            headers=headers,
            params=params,
            json=json,
            data=data,
            auth=auth,
            expected_content_type=expected_content_type,
            jitter_strategy=jitter_strategy,
            retryable_statuses=retryable_statuses,
            retry_transport_error=retry_transport_error,
            on_event=on_event,
            strict_egress=strict_egress,
        )

    def put(
        self,
        path_or_url: str,
        *,
        retry: bool = False,
        timeout: tuple[float, float] | None = None,
        max_bytes: int | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json: Any = None,
        data: Any = None,
        auth: Any = None,
        expected_content_type: str | None = None,
    ) -> requests.Response:
        """Perform an SSRF-checked PUT; no retries unless ``retry=True``."""
        return self._request(
            "PUT",
            path_or_url,
            retry=retry,
            timeout=timeout,
            max_bytes=max_bytes,
            headers=headers,
            params=params,
            json=json,
            data=data,
            auth=auth,
            expected_content_type=expected_content_type,
        )

    def delete(
        self,
        path_or_url: str,
        *,
        retry: bool = False,
        timeout: tuple[float, float] | None = None,
        max_bytes: int | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json: Any = None,
        data: Any = None,
        auth: Any = None,
        expected_content_type: str | None = None,
    ) -> requests.Response:
        """Perform an SSRF-checked DELETE; no retries unless ``retry=True``."""
        return self._request(
            "DELETE",
            path_or_url,
            retry=retry,
            timeout=timeout,
            max_bytes=max_bytes,
            headers=headers,
            params=params,
            json=json,
            data=data,
            auth=auth,
            expected_content_type=expected_content_type,
        )

    def _resolve_url(self, path_or_url: str) -> str:
        if path_or_url.startswith(("http://", "https://")):
            return path_or_url
        if not self._base_url:
            return path_or_url
        if path_or_url.startswith("/"):
            return f"{self._base_url}{path_or_url}"
        return f"{self._base_url}/{path_or_url}"

    def _request(
        self,
        method: str,
        path_or_url: str,
        *,
        retry: bool = False,
        timeout: tuple[float, float] | None = None,
        max_bytes: int | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json: Any = None,
        data: Any = None,
        auth: Any = None,
        expected_content_type: str | None = None,
        jitter_strategy: Literal["fixed", "full"] = "fixed",
        retryable_statuses: frozenset[int] | None = None,
        retry_transport_error: Callable[[Exception], bool] | None = None,
        on_event: Callable[[str], None] | None = None,
        follow_redirects: bool = False,
        strict_egress: bool = False,
        redact: Iterable[str] = (),
        total_timeout: float | None = None,
    ) -> requests.Response:
        """Dispatch a single HTTP call with all the safety machinery.

        Args:
            method: HTTP verb (``"GET"``, ``"POST"``, …).
            path_or_url: Absolute URL or a path resolved against ``base_url``.
            retry: When ``True``, retry transient transport errors and 429/5xx
                responses.  Honoured automatically for GETs.
            timeout: ``(connect, read)`` tuple, defaulting to ``(5.0, 30.0)``.
            max_bytes: Hard cap on the response body.
            headers, params, json, data, auth: Forwarded to the underlying
                ``requests`` call.
            expected_content_type: When set, the response's ``Content-Type``
                header must start with this value (case-insensitive,
                parameter-stripped).  A mismatch raises ``SafeHTTPError``.
            on_event: When set, a 2xx body is read as server-sent events, each
                event's data given to it as it arrives.
            follow_redirects: When ``True``, follow up to ``_MAX_REDIRECTS``
                redirects to http(s) URLs that pass the SSRF guard, never
                from https down to http. Credentials and caller headers are
                sent only to the origin they were meant for.
            strict_egress: When ``True``, the first URL and every redirect hop
                must also pass the guard's strict mode (no loopback, LAN or
                link-local targets).
            redact: Strings (an api key) kept out of logs and errors for this call.
            total_timeout: Seconds the whole call may take, redirects included: each hop gets what is left.
        """
        ensure_hook_installed()
        secrets = tuple(redact)
        url = self._resolve_url(path_or_url)
        try:
            origin = urlsplit(url)[:2]
        except ValueError:
            raise SafeHTTPError(
                status_code=0, body_snippet="malformed URL", url=redact_secrets(url, secrets)
            ) from None
        deadline = None if total_timeout is None else time.monotonic() + total_timeout
        for hops in range(_MAX_REDIRECTS + 1):
            try:
                return self._send(
                    method,
                    url,
                    retry=retry,
                    timeout=timeout,
                    max_bytes=max_bytes,
                    headers=headers,
                    params=params,
                    json=json,
                    data=data,
                    auth=auth,
                    expected_content_type=expected_content_type,
                    jitter_strategy=jitter_strategy,
                    retryable_statuses=retryable_statuses,
                    retry_transport_error=retry_transport_error,
                    on_event=on_event,
                    follow_redirects=follow_redirects,
                    strict_egress=strict_egress,
                    secrets=secrets,
                    deadline=deadline,
                )
            except _Redirect as redirect:
                if hops == _MAX_REDIRECTS:
                    raise SafeHTTPError(
                        status_code=redirect.status_code,
                        body_snippet="too many redirects",
                        url=redact_secrets(url, secrets),
                    ) from None
                try:
                    target = urljoin(url, redirect.location)
                    scheme = urlsplit(target).scheme
                    target_origin = urlsplit(target)[:2]
                except ValueError:
                    raise SafeHTTPError(
                        status_code=redirect.status_code,
                        body_snippet="redirect refused: malformed location",
                        url=redact_secrets(url, secrets),
                    ) from None
                if scheme not in ("http", "https") or (
                    urlsplit(url).scheme == "https" and scheme == "http"
                ):
                    raise SafeHTTPError(
                        status_code=redirect.status_code,
                        body_snippet="redirect refused: unsupported or downgraded scheme",
                        url=redact_secrets(url, secrets),
                    ) from None
                url = target
                # The query is already in the redirect target; credentials stay with their origin.
                params = None
                if target_origin != origin:
                    headers, auth = None, None
        raise AssertionError("unreachable")  # pragma: no cover

    def _send(
        self,
        method: str,
        url: str,
        *,
        retry: bool,
        timeout: tuple[float, float] | None,
        max_bytes: int | None,
        headers: dict[str, str] | None,
        params: dict[str, Any] | None,
        json: Any,
        data: Any,
        auth: Any,
        expected_content_type: str | None,
        jitter_strategy: Literal["fixed", "full"],
        retryable_statuses: frozenset[int] | None,
        retry_transport_error: Callable[[Exception], bool] | None,
        on_event: Callable[[str], None] | None,
        follow_redirects: bool,
        strict_egress: bool,
        secrets: tuple[str, ...] = (),
        deadline: float | None = None,
    ) -> requests.Response:
        """One hop of ``_request``: SSRF check, dispatch with retries, capped read, all within
        *deadline* (a ``time.monotonic`` instant) when it is given."""
        # SSRF re-validation on every call (re-resolves DNS — the rebind defence).
        safe, hostname, pinned_ips = _resolve_outbound(
            resolve_safe_outbound_url, url, self._allowed_hosts, strict_egress
        )
        shown = redact_secrets(url, secrets)
        if not safe:
            raise SafeHTTPError(
                status_code=0,
                body_snippet="refused by SSRF guard",
                url=shown,
            )

        timeout = timeout or self._default_timeout
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise SafeHTTPError(status_code=0, body_snippet="total deadline passed", url=shown)
            timeout = (min(timeout[0], left), min(timeout[1], left))
        cap = max_bytes if max_bytes is not None else self._default_max_bytes
        caller = self._session
        attempts = 1 + (len(_RETRY_BACKOFFS) if retry else 0)
        last_retry_after: list[str | None] = [None]

        def _dispatch_fn() -> requests.Response:
            response = _dispatch(
                caller,
                method,
                url,
                headers=headers,
                params=params,
                json=json,
                data=data,
                auth=auth,
                timeout=timeout,
            )
            if response.status_code == 429:
                last_retry_after[0] = response.headers.get("Retry-After")
            location = response.headers.get("Location")
            if follow_redirects and response.status_code in _REDIRECT_STATUSES and location:
                response.close()
                raise _Redirect(response.status_code, location)
            return response

        def _make_error(*, status_code: int, body_snippet: str, url: str) -> SafeHTTPError:
            body_snippet = redact_secrets(body_snippet, secrets)
            if status_code == 429:
                return SafeHTTPRateLimited(
                    status_code,
                    body_snippet,
                    url,
                    _retry_after_seconds(last_retry_after[0], cap=None),
                    secrets,
                )
            return SafeHTTPError(status_code, body_snippet, url, secrets)

        def _read_fn(response: requests.Response) -> bytes:
            if on_event is not None and 200 <= response.status_code < 300:
                return _read_events(response, cap, on_event)
            return _read_capped(
                response,
                cap,
                expected_content_type=expected_content_type,
                total_timeout=None if deadline is None else max(0.0, deadline - time.monotonic()),
            )

        ctx = pin(hostname, pinned_ips) if (hostname and pinned_ips) else contextlib.nullcontext()
        with ctx:
            return dispatch_loop(
                dispatch_fn=_dispatch_fn,
                read_fn=_read_fn,
                method=method,
                url=shown,
                attempts=attempts,
                make_error=_make_error,
                jitter_strategy=jitter_strategy,
                retryable_statuses=retryable_statuses,
                retry_transport_error=retry_transport_error,
                secrets=secrets,
            )
