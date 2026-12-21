"""Streaming response helpers — size-capping and content-type validation.

Responsibility
--------------
Read a ``requests.Response`` body in chunks and enforce two safety
properties before returning the buffered bytes:

1. **Size cap** — abort if the accumulated body would exceed ``max_bytes``.
   A fast-fail on ``Content-Length`` avoids reading anything at all when
   the server advertises an oversize payload; the chunk loop catches servers
   that omit or lie about ``Content-Length``.

2. **Content-type validation** — when the caller supplies
   ``expected_content_type``, the response ``Content-Type`` header (stripped
   of parameters, lowercased) must start with that value.  A mismatch raises
   ``_ContentTypeMismatch`` before any body is read, preventing a
   misconfigured upstream from smuggling HTML or binary data into a JSON
   path.

``_read_events`` reads a ``text/event-stream`` body under the same cap and
encoding rule, handing over each event's data as soon as the event ends.

Both errors are signalled via private exception classes
(``_SizeCapExceeded``, ``_ContentTypeMismatch``) so the caller
(the retry loop in ``retry``) can map them
to ``SafeHTTPError`` with the
appropriate status code and URL context.

Invariants
----------
- ``_read_capped`` never returns partial data — it raises or returns the
  complete buffered body.
- The cap applies to *decoded* bytes as seen by Python (i.e., after any
  transfer-encoding the transport handles).  Any ``Content-Encoding`` other
  than ``identity`` is rejected **unconditionally** — on every read, whether
  or not a content-type was pinned — because urllib3/requests inflates the
  body before ``_read_capped`` ever sees it. A 1 KB gzip bomb that expands
  1000:1 would otherwise sail past the compressed ``Content-Length`` fast-fail
  and force the decompressor to allocate gigabytes before the byte cap fires.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator

import requests
from urllib3 import exceptions as urllib3_exc


class _SizeCapExceeded(Exception):
    pass


class _ContentTypeMismatch(Exception):
    pass


def _check_headers(response: requests.Response, expected_content_type: str | None) -> None:
    """Refuse a compressed body, and one not of *expected_content_type* when it is given."""
    # ``identity`` (or absent) is the only safe encoding. Any other value
    # means urllib3/requests inflates the body for us before we can cap it,
    # so a tiny compressed payload can decompress to gigabytes (a
    # decompression-bomb DoS). This check runs on EVERY read — not only when
    # a content-type is pinned — because the common poster/JSON fetch path
    # passes no ``expected_content_type`` and is exactly where the bomb lands.
    encoding = (response.headers.get("Content-Encoding", "") or "").strip().lower()
    if encoding and encoding != "identity":
        raise _ContentTypeMismatch(f"unexpected Content-Encoding {encoding!r}; expected identity")

    if expected_content_type:
        ctype_raw = response.headers.get("Content-Type", "") or ""
        # Strip parameters such as charset / boundary.
        ctype = ctype_raw.split(";", 1)[0].strip().lower()
        expected = expected_content_type.split(";", 1)[0].strip().lower()
        if not ctype.startswith(expected):
            raise _ContentTypeMismatch(
                f"unexpected Content-Type {ctype_raw!r}; expected {expected_content_type!r}"
            )


def _chunks(response: requests.Response, *, timed: bool) -> Iterator[bytes]:
    """The body in pieces. When *timed*, a piece is whatever one socket read brought: a
    chunk of ``iter_content`` blocks until it is full, so a trickle could hold it for ever."""
    if not timed:
        yield from response.iter_content(chunk_size=65536)
        return
    # read1 bypasses iter_content, so map urllib3's errors to requests' the way it does;
    # the retry loop only knows requests' exceptions.
    try:
        while piece := response.raw.read1(65536):
            yield piece
    except urllib3_exc.ReadTimeoutError as exc:
        raise requests.exceptions.ReadTimeout(exc) from exc
    except urllib3_exc.ProtocolError as exc:
        raise requests.exceptions.ChunkedEncodingError(exc) from exc
    except urllib3_exc.DecodeError as exc:
        raise requests.exceptions.ContentDecodingError(exc) from exc
    except urllib3_exc.SSLError as exc:
        raise requests.exceptions.SSLError(exc) from exc


def _read_capped(
    response: requests.Response,
    max_bytes: int,
    *,
    expected_content_type: str | None = None,
    total_timeout: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> bytes:
    """Read *response* body up to *max_bytes*, raising if the cap is hit.

    With *total_timeout*, the deadline is checked after every socket read: once it has
    passed, ``requests.ReadTimeout`` is raised when the next bytes arrive, so a server that
    trickles bytes is cut off at most one per-read socket timeout past the deadline.

    Honours an advertised ``Content-Length`` as a fast-fail before reading
    anything, then streams chunks to catch servers that omit or lie about
    ``Content-Length``.

    When *expected_content_type* is non-``None``, the response's
    ``Content-Type`` header (case-insensitive, parameter-stripped) is
    matched against it before any body is read.  A mismatch raises
    ``_ContentTypeMismatch``.  The match is a prefix on the
    ``type/subtype`` portion so ``"application/json"`` matches both
    ``"application/json"`` and ``"application/json; charset=utf-8"``.
    A response advertising ``Content-Encoding`` other than ``identity``
    is rejected unconditionally — see module docstring.
    """
    _check_headers(response, expected_content_type)

    declared = response.headers.get("Content-Length")
    if declared is not None:
        try:
            if int(declared) > max_bytes:
                raise _SizeCapExceeded(
                    f"response body too large: declared {declared} > cap {max_bytes}"
                )
        except ValueError:
            # Malformed header — fall through to streaming enforcement.
            pass

    deadline = None if total_timeout is None else clock() + total_timeout
    buf = bytearray()
    for chunk in _chunks(response, timed=deadline is not None):
        if deadline is not None and clock() > deadline:
            raise requests.ReadTimeout("response not read within the total deadline")
        if not chunk:
            continue
        # Check *before* extending so the buffer never exceeds the cap even
        # momentarily — the previous extend-then-check left a peak of
        # ``max_bytes + chunk_size``.
        if len(buf) + len(chunk) > max_bytes:
            raise _SizeCapExceeded(f"response body exceeded cap of {max_bytes} bytes")
        buf.extend(chunk)
    return bytes(buf)


def _read_events(
    response: requests.Response, max_bytes: int, on_data: Callable[[str], None]
) -> bytes:
    """Read *response* as server-sent events, giving *on_data* the data of each event as soon
    as its blank line arrives, and the response closed at the end, whatever ends it. The cap
    is on the whole stream; anything other than ``text/event-stream`` is refused unread.
    Returns no bytes: the body was given away as it came."""
    _check_headers(response, "text/event-stream")
    read = 0
    pending = b""
    data: list[str] = []
    try:
        # Small reads, so an event is given as its chunk arrives, not when a buffer fills.
        for chunk in response.iter_content(chunk_size=8192):
            read += len(chunk)
            if read > max_bytes:
                raise _SizeCapExceeded(f"event stream exceeded cap of {max_bytes} bytes")
            pending += chunk
            if b"\n" not in chunk:
                continue
            *lines, pending = pending.split(b"\n")
            for raw in lines:
                line = raw.removesuffix(b"\r").decode("utf-8")
                if not line:
                    if data:
                        on_data("\n".join(data))
                        data = []
                elif line.startswith("data:"):
                    data.append(line[5:].removeprefix(" "))
        # A last event the server closed on without its blank line is still an event.
        last = pending.removesuffix(b"\r").decode("utf-8")
        if last.startswith("data:"):
            data.append(last[5:].removeprefix(" "))
        if data:
            on_data("\n".join(data))
    finally:
        response.close()
    return b""
