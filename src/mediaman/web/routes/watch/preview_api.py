"""Frame previews for the Watch player's play bar.

Only frames Plex has already made, for the person who started the stream; looking at them does
not count as using the stream. Kept apart from the stream routes, whose answers are never stored.
"""

from __future__ import annotations

import threading

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.library.metadata.plex_stream import StreamGone, get_stream_manager
from mediaman.domain.library.metadata.plex_watch import (
    PREVIEW_INTERVAL_S,
    PlexError,
)
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import disk_cache
from mediaman.web.responses import respond_err
from mediaman.web.routes.watch.pages import open_plex
from mediaman.web.routes.watch.stream_api import plex_failure, stream_gone

router = APIRouter()

_FRESH_S = 30 * 86400
_HEADERS = {"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"}

_LIMITER = RateLimiter(max_attempts=120, window_seconds=60, key="actor")
# Each miss holds a worker thread while Plex answers, and a drag along the bar makes many.
_FETCH_SLOTS = threading.BoundedSemaphore(4)
# Hovering several cards asks for more frames at once than there are slots; a short wait
# outlasts the others' reads, and a hover that waits longer is no longer wanted.
_SLOT_WAIT_S = 1.5
# Each waiter holds a threadpool thread, so only a few may wait; the rest are told at once.
_WAITERS = threading.BoundedSemaphore(8)


@router.get("/api/watch/stream/{stream_id}/preview/{n}")
def stream_preview(
    request: Request, stream_id: str, n: str, username: str = Depends(get_current_user)
) -> Response:
    """The frame at ``n`` times the preview interval."""
    try:
        stream = get_stream_manager().peek(stream_id, username)
    except StreamGone:
        return stream_gone()
    preview = stream.info.get("preview")
    if preview is None or not (n.isascii() and n.isdigit() and len(n) <= 5):
        return respond_err("not_found", status=404)
    number = int(n)
    if number >= preview["count"]:
        return respond_err("not_found", status=404)

    has_slot = False

    def allow_fetch() -> bool:
        nonlocal has_slot
        reserved = _LIMITER.reserve(username)
        if reserved is None:
            return False
        if _FETCH_SLOTS.acquire(blocking=False):
            has_slot = True
        elif _WAITERS.acquire(blocking=False):
            try:
                has_slot = _FETCH_SLOTS.acquire(timeout=_SLOT_WAIT_S)
            finally:
                _WAITERS.release()
        if not has_slot:
            # A busy moment is not the person's doing, so it costs them nothing.
            _LIMITER.release(username, reserved)
        return has_slot

    part_id, part_size = preview["part_id"], preview["part_size"]
    try:
        conn = get_db()
        plex = open_plex(request, conn)

        def fetch() -> disk_cache.Image:
            return plex.fetch_preview(part_id, number * PREVIEW_INTERVAL_S * 1000), {}

        content, _ = disk_cache.img().get_or_fetch(
            f"img:preview:{stream.rating_key}:{part_id}:{part_size}:{number}",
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
    return Response(content, media_type="image/jpeg", headers=_HEADERS)
