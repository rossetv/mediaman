"""Chapter pictures for the Watch player's chapter menu, and the phone remote's (routes/tv.py).

Here only for the person who started the stream; looking at them does not count as using the stream.
The image path stays here: the browser is given a chapter number and nothing else.
"""

from __future__ import annotations

import threading

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.library.metadata.plex_stream import StreamGone, get_stream_manager
from mediaman.domain.library.metadata.plex_watch import (
    PlexError,
    PlexItemNotFound,
    PlexUnavailable,
    sized_image_path,
)
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import disk_cache
from mediaman.web.responses import respond_err
from mediaman.web.routes.poster.fetch import unreachable_response
from mediaman.web.routes.watch.pages import open_plex
from mediaman.web.routes.watch.stream_api import plex_failure, stream_gone

router = APIRouter()

_FRESH_S = 30 * 86400
# How long the title's chapter pictures are taken as read: long enough for one menu to open.
_ITEM_FRESH_S = 60.0
_WIDTH = 320
_HEADERS = {"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"}

_LIMITER = RateLimiter(max_attempts=120, window_seconds=60, key="actor")
# Each miss holds a worker thread while Plex answers, and opening the menu asks for many.
_FETCH_SLOTS = threading.BoundedSemaphore(4)
# A menu asks for more pictures at once than there are slots, so a request waits for one.
_SLOT_WAIT_S = 5.0


@router.get("/api/watch/stream/{stream_id}/chapter/{n}.jpg")
def stream_chapter(
    request: Request, stream_id: str, n: str, username: str = Depends(get_current_user)
) -> Response:
    """The picture of chapter ``n`` (counting from 0) of the stream's title."""
    try:
        stream = get_stream_manager().peek(stream_id, username)
    except StreamGone:
        return stream_gone()
    return chapter_picture(request, stream.rating_key, n, username)


def chapter_picture(request: Request, rating_key: str, n: str, username: str) -> Response:
    """The picture of chapter ``n`` (counting from 0) of the title *rating_key*, its Plex reads
    counted against *username*; the caller has checked that they may see it."""
    if not (n.isascii() and n.isdigit() and len(n) <= 3):
        return respond_err("not_found", status=404)
    number = int(n)

    has_slot = False

    def allow_fetch() -> bool:
        nonlocal has_slot
        if has_slot:
            return True
        has_slot = _FETCH_SLOTS.acquire(timeout=_SLOT_WAIT_S)
        return has_slot and _LIMITER.check(username)

    try:
        conn = get_db()
        plex = open_plex(request, conn)

        def read_item() -> dict[str, object]:
            item = plex.get_item(rating_key, marks=True)
            media = item.media
            part = f"{media.part_id}:{media.part_size}" if media is not None else ":"
            return {"part": part, "thumbs": list(item.chapter_thumbs)}

        chapters = disk_cache.meta().get_or_fetch(
            f"plex:chapters:{rating_key}",
            _ITEM_FRESH_S,
            _ITEM_FRESH_S,
            read_item,
            allow_fetch=allow_fetch,
        )
        thumbs = chapters["thumbs"]
        if number >= len(thumbs) or not thumbs[number]:
            raise PlexItemNotFound("no picture for this chapter")

        def fetch() -> disk_cache.Image:
            content, mime = plex.fetch_image(sized_image_path(thumbs[number], _WIDTH))
            return content, {"mime": mime}

        content, info = disk_cache.img().get_or_fetch(
            f"img:chapter:{rating_key}:{chapters['part']}:{number}",
            _FRESH_S,
            _FRESH_S,
            fetch,
            allow_fetch=allow_fetch,
        )
    except disk_cache.Refused:
        return respond_err("rate_limited", status=429)
    except PlexUnavailable:
        # As the library's pictures: asked again shortly, and the menu's tile stands in meanwhile.
        return unreachable_response()
    except PlexError as exc:
        return plex_failure(exc)
    finally:
        if has_slot:
            _FETCH_SLOTS.release()
    return Response(content, media_type=info.get("mime", "image/jpeg"), headers=_HEADERS)
