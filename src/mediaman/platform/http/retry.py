"""Retry / backoff orchestration for outbound HTTP calls.

Responsibility
--------------
Wrap a single-attempt HTTP dispatch function in a retry loop that handles
two classes of transient failure:

* **Transport errors** — ``requests.Timeout``, ``requests.ConnectionError``,
  and a handful of related exceptions that indicate the remote end went away
  or the connection was reset.  These are retried with a fixed backoff
  schedule on any method when the caller opts in.

* **Retryable status codes** — 429, 502, 503, 504.  On 429/503 we honour a
  server-supplied ``Retry-After`` header (both delta-seconds and HTTP-date
  forms) capped to ``_RETRY_AFTER_MAX_SECONDS`` so a pathological
  upstream cannot pin a worker indefinitely.

Invariants
----------
- POST/PUT/DELETE never retry unless the caller explicitly passes
  ``retry=True``.  GET retries by default.  The retry flag is set in
  ``SafeHTTPClient``, not here.
- The retry schedule is fixed at two extra attempts (three total) — the
  ``_RETRY_BACKOFFS`` tuple drives the sleep between attempts.
- ``_dispatch_loop`` is pure — it calls the supplied *dispatch_fn* and
  *read_fn* and does not touch the session or SSRF state directly.
"""

# rationale: this file is one cohesive concept — the outbound-retry engine — and does
# not decompose along a clean seam. Every name is part of that one engine:
# the retry constants, the ``Retry-After`` parser, the body-snippet / safe-
# path log helpers, ``_compute_delay``, the cross-iteration ``_LoopState``,
# the three per-step handlers (``_handle_transport_error``,
# ``_handle_retryable_status``, ``_finalise_response``), and ``dispatch_loop``
# itself. ``dispatch_loop`` is already split into the step handlers and the
# carry-over state; splitting further (e.g. lifting the
# ``Retry-After`` parser into a sibling module) would be a sibling-dump that
# fragments one tightly-coupled engine across files for no navigational gain.
# The public surface is a single function, ``dispatch_loop``; everything else
# is its private machinery and is exhaustively covered by ``test_retry.py``.

from __future__ import annotations

import contextlib
import email.utils
import logging
import math
import random
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC
from typing import Literal
from urllib.parse import quote, unquote, urlparse

import requests

from mediaman.platform.http.streaming import (
    _ContentTypeMismatch,
    _SizeCapExceeded,
)
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

#: HTTP status codes treated as transient on idempotent requests.
_RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})

#: Statuses for which a server-supplied ``Retry-After`` header is honoured.
_RETRY_AFTER_STATUSES = frozenset({429, 503})

#: Sleep durations between consecutive attempts (seconds).
_RETRY_BACKOFFS: tuple[float, ...] = (0.5, 1.0)

#: Hard cap on a server-supplied ``Retry-After`` delay.
_RETRY_AFTER_MAX_SECONDS = 60.0

#: Transport-layer exceptions that trigger the retry loop.
_RETRYABLE_EXCEPTIONS: tuple[type[Exception], ...] = (
    requests.Timeout,
    requests.ConnectionError,
    requests.exceptions.SSLError,
    requests.exceptions.ChunkedEncodingError,
    requests.exceptions.ContentDecodingError,
    requests.exceptions.TooManyRedirects,
)

#: Bytes of the response body to include in a ``SafeHTTPError`` for debugging.
_BODY_SNIPPET_BYTES = 512

# What ``failures_expected`` set on this thread.
_expected = threading.local()


@contextlib.contextmanager
def failures_expected(when: Callable[[], bool]) -> Iterator[None]:
    """Requests this thread makes inside log a transport error at debug level while *when*
    says so: their caller cut them short on purpose and tells of it itself."""
    before = getattr(_expected, "when", None)
    _expected.when = when
    try:
        yield
    finally:
        _expected.when = before


def _retry_after_seconds(
    value: str | None, cap: float | None = _RETRY_AFTER_MAX_SECONDS
) -> float | None:
    """Parse a ``Retry-After`` header value into a delay in seconds.

    Accepts both the integer-seconds form (``"30"``) and the HTTP-date form
    (RFC 7231 §7.1.1.1).  Returns the delay capped to
    *cap* (``_RETRY_AFTER_MAX_SECONDS`` by default).  With ``cap=None`` nothing is capped,
    so ``inf`` comes back as ``inf``: the caller must bound it.  Returns ``None`` for
    missing or unparseable values, including ``nan``.
    """
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    # Integer-seconds form first — it's the common case.
    try:
        seconds = float(raw)
        if math.isnan(seconds):
            return None
        if seconds < 0:
            return 0.0
        return seconds if cap is None else min(seconds, cap)
    except (TypeError, ValueError):
        pass  # not a delta-seconds value — fall through to the HTTP-date form
    # HTTP-date form.
    try:
        target = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    # ``parsedate_to_datetime`` returns naive on missing offsets — normalise.
    now = now_utc()
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    delta = (target - now).total_seconds()
    if delta <= 0:
        return 0.0
    return delta if cap is None else min(delta, cap)


def _snippet(body: bytes) -> str:
    if not body:
        return ""
    return body[:_BODY_SNIPPET_BYTES].decode("utf-8", errors="replace")


# A path segment long enough to be a token or a hash (an indexer proxy's links can be
# ``/fetch/<32 hex>/<32 hex key>``) is never worth logging.
_TOKEN_SEGMENT = re.compile(r"[0-9A-Za-z]{32,}")


def redact_secrets(text: str, secrets: Iterable[str]) -> str:
    """Return *text* with each of *secrets*, plain or percent-encoded, replaced by ``***``."""
    for secret in secrets:
        if not secret:
            continue
        for form in {secret, quote(secret), quote(secret, safe="")}:
            text = text.replace(form, "***")
    return text


def _safe_path(url: str, secrets: Iterable[str] = ()) -> str:
    """Return ``host/path`` of *url* for log messages and errors, never a credential.

    Query strings on outbound URLs often contain API keys. So do Newznab download links,
    which put the key in the path after an ``&`` (``/getnzb/<guid>.nzb&i=1&r=<key>``), with
    no ``?``, and an indexer proxy's links, which make it a path segment. The path is percent-decoded,
    cut at the first ``&``, ``;`` or ``?``, and every long token-like segment is blanked.
    Each of *secrets* is also redacted from the decoded path, since decoding can spell out a
    key that was only partly (or lowercase) percent-encoded in the URL.
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return "?"
    path = re.split(r"[&;?]", unquote(parsed.path), maxsplit=1)[0]
    path = "/".join(
        "***" if _TOKEN_SEGMENT.fullmatch(segment) else segment for segment in path.split("/")
    )
    return redact_secrets(f"{parsed.hostname or '?'}{path or '/'}", secrets)


def _compute_delay(
    attempt: int,
    *,
    jitter_strategy: Literal["fixed", "full"],
) -> float:
    """Return the sleep delay for *attempt* (0-indexed) under the chosen jitter strategy.

    ``"fixed"`` indexes into ``_RETRY_BACKOFFS`` (0.5s, 1.0s) — the
    schedule used by the mediaman outbound callers.
    ``"full"`` returns ``random.uniform(0, 2**attempt)`` — full-jitter
    exponential backoff used by the mail POST paths (Mailgun, SES) so a thundering
    herd of failed sends doesn't synchronise on the retry window.  The
    expected sleep is ``E[uniform(0, 2**attempt)] = 2**(attempt-1)``
    seconds, starting at 0.5s for the first retry.
    """
    if jitter_strategy == "full":
        return random.uniform(0, 2**attempt)
    if attempt < len(_RETRY_BACKOFFS):
        return _RETRY_BACKOFFS[attempt]
    return _RETRY_BACKOFFS[-1]


@dataclass
class _LoopState:
    """Carry-over state mutated across ``dispatch_loop`` iterations.

    These three fields are the only state that survives between attempts and
    therefore must be threaded through the per-step helpers verbatim:

    * ``last_exc`` — the most recent transport exception, re-raised if every
      attempt failed at the transport layer.
    * ``last_status`` / ``last_snippet`` — the status code and body snippet of
      the most recent *retryable* response, used to build the final error
      once the attempt budget is exhausted on a retryable status.
    """

    last_exc: Exception | None = None
    last_status: int | None = None
    last_snippet: str = ""


def _handle_transport_error(
    exc: Exception,
    *,
    method: str,
    url: str,
    attempt: int,
    attempts: int,
    jitter_strategy: Literal["fixed", "full"],
    retry_transport_error: Callable[[Exception], bool] | None,
    make_error: Callable[..., Exception],
    state: _LoopState,
    secrets: Iterable[str] = (),
) -> None:
    """Handle a transport-layer exception raised by ``dispatch_fn``.

    Records the exception on *state*, then either sleeps and returns — so the
    caller's loop ``continue``s to the next attempt — or, when the attempt
    budget is exhausted or *retry_transport_error* rejects the exception,
    raises the ``make_error`` exception.
    """
    retry = attempt + 1 < attempts and (retry_transport_error is None or retry_transport_error(exc))
    expected: Callable[[], bool] | None = getattr(_expected, "when", None)
    logger.log(
        logging.DEBUG if expected is not None and expected() else logging.WARNING,
        "HTTP %s %s transport error: %s — %s",
        method,
        _safe_path(url, secrets),
        type(exc).__name__,
        "retrying" if retry else f"giving up on attempt {attempt + 1}",
    )
    state.last_exc = exc
    if retry:
        time.sleep(_compute_delay(attempt, jitter_strategy=jitter_strategy))
        return
    raise make_error(
        status_code=0,
        body_snippet=f"transport error: {type(exc).__name__}",
        url=url,
    ) from exc


def _handle_retryable_status(
    response: requests.Response,
    body: bytes,
    *,
    method: str,
    url: str,
    attempt: int,
    attempts: int,
    jitter_strategy: Literal["fixed", "full"],
    state: _LoopState,
    secrets: Iterable[str] = (),
) -> None:
    """Handle a retryable status code (429/5xx) when more attempts remain.

    Honours a ``Retry-After`` header on 429/503, sleeps for the resulting delay,
    and records ``last_status`` / ``last_snippet`` on *state* so the post-loop
    branch can build the final error. On return the caller's loop ``continue``s
    to the next attempt.

    Only called when ``response.status_code`` is in the retryable set *and*
    ``attempt + 1 < attempts``.
    """
    logger.warning(
        "HTTP %s %s returned %s — retrying",
        method,
        _safe_path(url, secrets),
        response.status_code,
    )
    response.close()
    # Honour ``Retry-After`` on 429/503; fall back to the schedule.
    delay = _compute_delay(attempt, jitter_strategy=jitter_strategy)
    if response.status_code in _RETRY_AFTER_STATUSES:
        advised = _retry_after_seconds(response.headers.get("Retry-After"))
        if advised is not None:
            delay = advised
    time.sleep(delay)
    state.last_status = response.status_code
    state.last_snippet = _snippet(body)


def _finalise_response(
    response: requests.Response,
    body: bytes,
    *,
    url: str,
    make_error: Callable[..., Exception],
) -> requests.Response:
    """Return *response* on a 2xx status, or raise ``make_error`` otherwise.

    Reached once a response is neither a transport error nor a retryable
    status with attempts left (either it is a 2xx, a non-retryable status, or
    a retryable status on the final attempt).
    """
    if not (200 <= response.status_code < 300):
        snippet = _snippet(body)
        response.close()
        raise make_error(
            status_code=response.status_code,
            body_snippet=snippet,
            url=url,
        )
    return response


def dispatch_loop(
    *,
    dispatch_fn: Callable[[], requests.Response],
    read_fn: Callable[[requests.Response], bytes],
    method: str,
    url: str,
    attempts: int,
    make_error: Callable[..., Exception],
    jitter_strategy: Literal["fixed", "full"] = "fixed",
    retryable_statuses: frozenset[int] | None = None,
    retry_transport_error: Callable[[Exception], bool] | None = None,
    secrets: Iterable[str] = (),
) -> requests.Response:
    """Issue an HTTP request with transient-failure retry and backoff.

    Retries transport errors and 429/502/503/504, up to ``attempts`` total, with
    backoff set by *jitter_strategy*. ``Retry-After`` on 429/503 is honoured
    (seconds or HTTP-date, capped at 60 seconds).

    Args:
        dispatch_fn: Zero-arg callable that issues a single HTTP request and
            returns a ``requests.Response`` (streaming mode).
        read_fn: Callable that reads the capped body from the response,
            raising ``_SizeCapExceeded`` or ``_ContentTypeMismatch``
            on violations.
        method: HTTP verb for log messages.
        url: Full URL for log messages and error attribution.
        attempts: Total number of attempts (``1 + len(_RETRY_BACKOFFS)`` when
            retrying, ``1`` otherwise).
        make_error: Factory that produces a ``SafeHTTPError``-style exception
            given ``(status_code, body_snippet, url)`` keyword args.  Kept as
            a callable to avoid a circular import with ``client``.
        jitter_strategy: ``"fixed"`` (default) uses ``_RETRY_BACKOFFS``;
            ``"full"`` uses full-jitter exponential backoff
            ``uniform(0, 2**attempt)`` for callers (e.g. the mail clients) that want a
            wider sleep envelope so retries don't synchronise.
        retryable_statuses: Override ``_RETRYABLE_STATUSES`` for callers
            with a different transient-set (the mail clients use only ``429``).  ``None``
            uses the default set.
        retry_transport_error: Decides, for each transport exception, whether
            it is worth another attempt.  ``None`` (default) retries every
            transport exception, as before.  A caller whose request must not
            be repeated once it may have been sent (a mail send) passes a
            predicate that accepts only failures before the request left.

    Returns:
        The final ``requests.Response`` on success (2xx status code).

    Raises:
        Exception: Produced by *make_error* on non-2xx final status or transport error.
    """
    # A caller-supplied 0 would skip the loop and raise a None exception; raise a
    # typed error (not an assert, which -O strips).
    if attempts < 1:
        raise make_error(
            status_code=0,
            body_snippet=f"invalid attempt budget: attempts={attempts}",
            url=url,
        )

    retryable = _RETRYABLE_STATUSES if retryable_statuses is None else retryable_statuses
    state = _LoopState()

    for attempt in range(attempts):
        try:
            response = dispatch_fn()
        except _RETRYABLE_EXCEPTIONS as exc:
            _handle_transport_error(
                exc,
                method=method,
                url=url,
                attempt=attempt,
                attempts=attempts,
                jitter_strategy=jitter_strategy,
                retry_transport_error=retry_transport_error,
                make_error=make_error,
                state=state,
                secrets=secrets,
            )
            continue

        try:
            body = read_fn(response)
        except _SizeCapExceeded as exc:
            response.close()
            raise make_error(
                status_code=response.status_code,
                body_snippet=str(exc),
                url=url,
            ) from None
        except _ContentTypeMismatch as exc:
            response.close()
            raise make_error(
                status_code=response.status_code,
                body_snippet=str(exc),
                url=url,
            ) from None
        except _RETRYABLE_EXCEPTIONS as exc:
            response.close()
            _handle_transport_error(
                exc,
                method=method,
                url=url,
                attempt=attempt,
                attempts=attempts,
                jitter_strategy=jitter_strategy,
                retry_transport_error=retry_transport_error,
                make_error=make_error,
                state=state,
                secrets=secrets,
            )
            continue
        except UnicodeDecodeError as exc:
            response.close()
            raise make_error(
                status_code=response.status_code,
                body_snippet=str(exc),
                url=url,
            ) from None
        except Exception:
            response.close()
            raise

        # Re-attach the buffered body so the caller can use .json(), .text,
        # etc. after our capped streamed read consumed the socket.
        #
        # DELIBERATE DEPENDENCY ON ``requests`` INTERNALS: ``_content`` and
        # ``_content_consumed`` are private attributes of
        # ``requests.models.Response``. We set them so ``.json()``/``.text``
        # serve the bytes we already buffered instead of trying to re-read the
        # now-exhausted stream. ``_content_consumed`` has changed shape across
        # ``requests`` history, so the dependency is pinned: ``requests~=2.34``
        # in ``pyproject.toml`` (``>=2.34,<3``). If that range is widened,
        # re-verify these two attributes still exist with this meaning. The
        # ``test_json_after_capped_read`` regression test guards the contract.
        response._content = body
        response._content_consumed = True  # type: ignore[attr-defined]

        if response.status_code in retryable and attempt + 1 < attempts:
            _handle_retryable_status(
                response,
                body,
                method=method,
                url=url,
                attempt=attempt,
                attempts=attempts,
                jitter_strategy=jitter_strategy,
                state=state,
                secrets=secrets,
            )
            continue

        if attempt:
            if 200 <= response.status_code < 300:
                logger.info(
                    "HTTP %s %s succeeded on attempt %d",
                    method,
                    _safe_path(url, secrets),
                    attempt + 1,
                )
            else:
                logger.warning(
                    "HTTP %s %s returned %s on attempt %d — giving up",
                    method,
                    _safe_path(url, secrets),
                    response.status_code,
                    attempt + 1,
                )
        return _finalise_response(response, body, url=url, make_error=make_error)

    # All retries exhausted on a retryable status.
    if state.last_status is not None:
        raise make_error(
            status_code=state.last_status,
            body_snippet=state.last_snippet,
            url=url,
        )
    # Reached only if every attempt failed at the transport layer (so
    # ``last_exc`` is set) — the entry guard above rules out a zero-attempt
    # fall-through. Re-raise the last transport exception if present; if some
    # future code path leaves both ``last_status`` and ``last_exc`` unset,
    # fail closed with a typed error rather than ``assert`` (stripped under
    # ``python -O``, which would turn this into a ``None`` raise → ``TypeError``).
    if state.last_exc is not None:
        raise state.last_exc
    raise make_error(
        status_code=0,
        body_snippet="retry loop exhausted with no recorded result",
        url=url,
    )


# Re-export for callers that import constants directly.
__all__ = [
    "_RETRYABLE_EXCEPTIONS",
    "_RETRYABLE_STATUSES",
    "_RETRY_AFTER_MAX_SECONDS",
    "_RETRY_AFTER_STATUSES",
    "_RETRY_BACKOFFS",
    "_retry_after_seconds",
    "dispatch_loop",
]
