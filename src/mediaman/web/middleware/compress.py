"""Compress a page, a JSON answer or other text with brotli or gzip, as the browser takes it.

Pure ASGI. Only an answer sent whole, in one body message, of at least ``_MIN_BYTES`` and of a
text type is compressed: a stream (an event stream, a file sent in parts), a range, video,
a playlist or segment, and a picture go as they are, and so does an answer that already
names its coding, such as a bundle compressed at startup.
"""

from __future__ import annotations

import gzip

import brotli
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mediaman.web.encoding import best_coding

#: Under about one packet, compressing saves no round trip.
_MIN_BYTES = 1024

_TEXT_TYPES = frozenset(
    {
        "text/html",
        "text/plain",
        "text/css",
        "text/javascript",
        "application/javascript",
        "application/json",
        "application/manifest+json",
    }
)


def _compress(body: bytes, coding: str) -> bytes:
    if coding == "br":
        compressed: bytes = brotli.compress(body, quality=4)
        return compressed
    return gzip.compress(body, 6, mtime=0)


def _text_answer(start: Message) -> bool:
    """Whether *start* opens a text answer with a body and no coding of its own."""
    headers = Headers(raw=start["headers"])
    return (
        start["status"] >= 200
        and start["status"] not in (204, 206, 304)
        and "content-encoding" not in headers
        and headers.get("content-type", "").split(";")[0].strip().lower() in _TEXT_TYPES
    )


def _whole_and_big_enough(body: Message) -> bool:
    return (
        body["type"] == "http.response.body"
        and not body.get("more_body", False)
        and len(body.get("body", b"")) >= _MIN_BYTES
    )


def _keep_weak_tag(start: Message, if_none_match: str) -> None:
    """Say a 304's ETag weak, as the compressed answer the browser holds said it."""
    headers = MutableHeaders(raw=start["headers"])
    etag = headers.get("etag")
    if etag and not etag.startswith("W/") and f"W/{etag}" in if_none_match:
        headers["ETag"] = f"W/{etag}"


class CompressMiddleware:
    """Compress each text answer sent whole, as the request's Accept-Encoding asks."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] == "HEAD":
            await self.app(scope, receive, send)
            return
        request = Headers(scope=scope)
        coding = None if "range" in request else best_coding(request.get("accept-encoding", ""))
        held: Message | None = None

        async def send_compressed(message: Message) -> None:
            nonlocal held
            if message["type"] == "http.response.start":
                if message["status"] == 304:
                    _keep_weak_tag(message, request.get("if-none-match", ""))
                if _text_answer(message):
                    # Held until the body shows whether the answer comes whole.
                    held = message
                    return
            start, held = held, None
            if start is None:
                await send(message)
                return
            if _whole_and_big_enough(message):
                headers = MutableHeaders(raw=start["headers"])
                vary = headers.get("vary", "")
                if "accept-encoding" not in vary.lower():
                    headers["Vary"] = f"{vary}, Accept-Encoding" if vary else "Accept-Encoding"
                if coding is not None:
                    body = _compress(message["body"], coding)
                    message = {**message, "body": body}
                    headers["Content-Encoding"] = coding
                    headers["Content-Length"] = str(len(body))
                    etag = headers.get("etag")
                    # The bytes differ from the plain answer's, though they mean the same.
                    if etag and not etag.startswith("W/"):
                        headers["ETag"] = f"W/{etag}"
            await send(start)
            await send(message)

        await self.app(scope, receive, send_compressed)
