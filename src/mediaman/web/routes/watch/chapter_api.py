"""Chapter pictures for the Watch player's chapter menu.

Only for the person who started the stream; looking at them does not count as using the stream.
The image path stays here: the browser is given a chapter number and nothing else.
"""

from __future__ import annotations

import threading

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from mediaman.db import get_db
from mediaman.services.infra import allowed_outbound_hosts, disk_cache
from mediaman.services.media_meta.plex_stream import StreamGone, get_stream_manager
from mediaman.services.media_meta.plex_watch import (
    PlexError,
    PlexItemNotFound,
    PlexNotConfigured,
    PlexWatch,
    sized_image_path,
)
from mediaman.services.rate_limit import RateLimiter
from mediaman.web.auth.middleware import get_current_user
from mediaman.web.responses import respond_err
from mediaman.web.routes.watch.stream_api import plex_failure, read_plex_credentials, stream_gone

router = APIRouter()

_FRESH_S = 30 * 86400
_WIDTH = 320
_HEADERS = {"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"}

_LIMITER = RateLimiter(max_attempts=120, window_seconds=60, key="actor")
# Each miss holds a worker thread while Plex answers, and opening the menu asks for many.
_FETCH_SLOTS = threading.BoundedSemaphore(4)


@router.get("/api/watch/stream/{stream_id}/chapter/{n}.jpg")
def stream_chapter(
    request: Request, stream_id: str, n: str, username: str = Depends(get_current_user)
) -> Response:
    """The picture of chapter ``n`` (counting from 0) of the stream's title."""
    try:
        stream = get_stream_manager().peek(stream_id, username)
    except StreamGone:
        return stream_gone()
    if not (n.isascii() and n.isdigit() and len(n) <= 3):
        return respond_err("not_found", status=404)
    number = int(n)

    has_slot = False

    def allow_fetch() -> bool:
        nonlocal has_slot
        has_slot = _FETCH_SLOTS.acquire(blocking=False)
        return has_slot and _LIMITER.check(username)

    try:
        conn = get_db()
        creds = read_plex_credentials(conn, request.app.state.config.secret_key)
        if creds is None:
            raise PlexNotConfigured("Plex is not set up")
        plex = PlexWatch(*creds, allowed_hosts=allowed_outbound_hosts(conn))

        def fetch() -> disk_cache.Image:
            thumbs = plex.get_item(stream.rating_key, marks=True).chapter_thumbs
            if number >= len(thumbs) or not thumbs[number]:
                raise PlexItemNotFound("no picture for this chapter")
            content, mime = plex.fetch_image(sized_image_path(thumbs[number], _WIDTH))
            return content, {"mime": mime}

        content, info = disk_cache.img().get_or_fetch(
            f"img:chapter:{stream.rating_key}:{number}",
            _FRESH_S,
            _FRESH_S,
            fetch,
            allow_fetch=allow_fetch,
        )
    except disk_cache.Refused:
        return respond_err("rate_limited", status=429)
    except PlexError as exc:
        return plex_failure(exc)
    finally:
        if has_slot:
            _FETCH_SLOTS.release()
    return Response(content, media_type=info.get("mime", "image/jpeg"), headers=_HEADERS)
