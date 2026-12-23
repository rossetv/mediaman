"""Watch JSON endpoints: title search, episode thumbnails, and the old Keep and its Undo,
which now refuse in words since nothing leaves on a date.

Search reads only items in the scanned libraries; a thumbnail is served
only for a Plex item in one of them. Plex addresses and tokens never reach the
response.
"""

from __future__ import annotations

import hashlib
import heapq
import logging
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.library.metadata.plex_watch import (
    PlexError,
    PlexItemNotFound,
    PlexNotConfigured,
    PlexUnavailable,
    PlexWatch,
    is_in_libraries,
    sized_image_path,
)
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import disk_cache
from mediaman.shared.time import now_utc
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.library_query import FORGIVEN, TitleSearch, title_distance
from mediaman.web.responses import respond_err
from mediaman.web.routes.poster import is_not_modified
from mediaman.web.routes.poster.fetch import (
    ART_WIDTHS,
    POSTER_WIDTHS,
    snap_width,
    unreachable_response,
)
from mediaman.web.routes.watch import all_titles
from mediaman.web.routes.watch.pages import (
    is_valid_key,
    open_plex,
    title_cards,
)

logger = logging.getLogger(__name__)

router = APIRouter()

SEARCH_LIMIT = 60
_THUMB_CACHE = "private, max-age=86400"
# A wider copy stands in for a width until Plex has sized it: asked again, the sized one replaces it.
_STAND_IN_CACHE = "private, no-cache"
_THUMB_FRESH_S = 7 * 86400
_THUMB_STALE_S = 30 * 86400
_THUMB_OUTAGE_HOLD_S = 10.0
# A show page asks a whole season's stills at once; Plex times out reading them all together,
# so the misses queue for a few reads at a time. Plex sizes a cold still in a few hundredths of
# a second; the wait stays under disk_cache.WAIT_S, so a second ask of the same still gets the
# first one's answer.
_PLEX_READS = threading.BoundedSemaphore(4)
_PLEX_READ_WAIT_S = 5.0
# Once this many wait and no read has begun or ended for a while, Plex has stalled: a further
# miss is answered at once rather than hold one more request thread for the whole wait.
_PLEX_QUEUE_MAX = 8
_PLEX_STALL_S = 1.0
_plex_lock = threading.Lock()
_plex_waiting = 0
_plex_moved = 0.0

# Per-person cap on thumbnails fetched from Plex (a cached one is not counted), each of
# which costs two Plex calls; sized for a page that shows a season of them at once.
_THUMB_LIMITER = RateLimiter(max_attempts=240, window_seconds=60, key="actor")


class _PlexBusy(PlexUnavailable):
    """No Plex read came free, which says nothing of whether Plex can be reached."""


class _KeepBody(BaseModel):
    # Loosely typed: the body is read only to be refused, whatever it holds.
    media_item_id: Any = None
    days: Any = None


class _UnkeepBody(BaseModel):
    media_item_id: Any = None


@router.get("/api/watch/search")
def api_watch_search(q: str = "", username: str = Depends(get_current_user)) -> JSONResponse:
    term = q.strip()
    if not term:
        return JSONResponse({"items": [], "total": 0})
    conn = get_db()
    libraries = lib.scanned_library_ids(conn)
    admin = get_user_role(conn, username) == "admin"
    # An admin's search has every title it finds, to tell those Watch cannot open from the rest.
    found, total = lib.search_library(conn, libraries, term, sys.maxsize if admin else SEARCH_LIMIT)
    items = library_items(conn, username, libraries, found[:SEARCH_LIMIT])
    if admin:
        search = TitleSearch(conn, term, forgiving=True)
        unheld = all_titles.in_one_read(
            conn, lambda: all_titles.unheld(conn, libraries, term, found)
        )

        def rank(item: dict[str, Any]) -> tuple[int, str]:
            near = search.distance(item["title"])
            return FORGIVEN if near is None else near, lib.sort_title(item["title"])

        # Merged, not sorted: the held keep search_library's order, a typed year's titles first.
        others = sorted(({**card, "ref": None} for card in unheld), key=rank)
        # Nothing that cannot be opened stands above the very title asked for.
        asked = [at for at, title in enumerate(found[: len(items)]) if _is_asked_for(term, title)]
        first = asked[-1] + 1 if asked else 0
        items = [*items[:first], *heapq.merge(items[first:], others, key=rank)]
        total += len(unheld)
    return JSONResponse({"items": items[:SEARCH_LIMIT], "total": total})


def _is_asked_for(term: str, title: lib.LibraryMovie | lib.LibraryShow) -> bool:
    """Whether *term* names *title*, by its whole title or by that with its year after it."""
    name, _, year = term.rpartition(" ")
    ways = [term, *([name] if year == str(title.year) else [])]
    # 0 is the title as typed, 1 but for a leading article.
    return any(title_distance(way, title.title) in (0, 1) for way in ways)


def library_items(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    titles: Sequence[lib.LibraryMovie | lib.LibraryShow],
) -> list[dict[str, Any]]:
    """The cards of library *titles*, in their order, each with its title ref."""
    cards = title_cards(conn, username, libraries, titles, now_utc())
    return [
        {**card, "ref": f"{'movie' if isinstance(title, lib.LibraryMovie) else 'show'}-{title.key}"}
        for title, card in zip(titles, cards, strict=True)
    ]


def _nothing_to_keep(username: str) -> JSONResponse:
    """The answer to a Keep or its Undo from Watch, which keep nothing now that nothing leaves
    on a date: a viewer is told only an admin keeps, an admin that there is nothing to keep."""
    if get_user_role(get_db(), username) != "admin":
        return respond_err("admins_only", status=403, message="Only an admin can keep a title.")
    return respond_err(
        "keep_retired",
        status=410,
        message="Nothing leaves on a date any more, so there is nothing here to keep.",
    )


@router.post("/api/watch/keep")
def api_watch_keep(
    body: _KeepBody,
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """Refuse a Keep in words: nothing is scheduled to leave, so nothing can be kept here."""
    del body
    return _nothing_to_keep(username)


@router.post("/api/watch/unkeep")
def api_watch_unkeep(
    body: _UnkeepBody,
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """Refuse the Undo of a Keep in words, as a Keep is refused."""
    del body
    return _nothing_to_keep(username)


@router.get("/api/watch/thumb/{rating_key}")
def api_watch_thumb(
    request: Request,
    rating_key: str,
    username: str = Depends(get_current_user),
    w: str | None = None,
) -> Response:
    """An item's Plex picture: at the narrowest poster or backdrop width that covers ?w=, as
    for /api/poster, or the original without one. An episode's still is drawn as wide as a
    backdrop."""
    return thumb_response(
        request, rating_key, username, snap_width(w, POSTER_WIDTHS + ART_WIDTHS, None)
    )


def thumb_response(request: Request, rating_key: str, username: str, width: int | None) -> Response:
    """An item's Plex picture, sized by Plex to *width*, or the original for None.

    Fetches from Plex count against *username*'s thumbnail limit. The picture carries an ETag,
    and a browser that sends it back is answered 304. While Plex cannot be reached the answer
    is a 503 to ask again shortly, held only for a few seconds, so an ask soon after it is
    back is answered. A miss that waits too long for one of the few Plex reads allowed at once,
    or on another ask's fetch of the same picture, is answered 503 the same way. While Plex cannot
    be reached, a cached copy at another width, the widest of the narrower ones if need be, is
    served instead, uncached. A miss with a wider copy of the picture cached is answered
    with that copy, without Plex, uncached so that the next ask gets the sized one, and sized by
    Plex in the background.
    """
    if not is_valid_key(rating_key):
        return Response(status_code=404)
    conn = get_db()
    libraries = {str(s) for s in lib.scanned_library_ids(conn)}
    try:
        plex = open_plex(request, conn)
    except PlexNotConfigured:
        return Response(status_code=404)

    store = disk_cache.img()
    spare: disk_cache.Image | None = None
    stand_in = False

    def allow_fetch() -> bool:
        nonlocal spare
        spare = _thumb_at_another_width(plex, rating_key, width, libraries)
        return spare is None and _THUMB_LIMITER.check(username)

    try:
        content, info = store.get_or_fetch(
            _thumb_key(rating_key, width),
            _THUMB_FRESH_S,
            _THUMB_STALE_S,
            _thumb_fetch(plex, rating_key, width, libraries),
            allow_fetch=allow_fetch,
            hold_s=_thumb_hold,
        )
    except disk_cache.StillFetching:
        return unreachable_response()
    except disk_cache.Refused:
        if spare is None:
            return Response(status_code=429)
        content, info = spare
        stand_in = True
        # Served now, and sized by Plex in the background from the path the copy came by.
        ref = (info["thumb"], info["section"]) if info.get("thumb") else None
        store.peek(
            _thumb_key(rating_key, width),
            _THUMB_FRESH_S,
            _THUMB_STALE_S,
            _thumb_fetch(plex, rating_key, width, libraries, ref),
        )
    except (PlexItemNotFound, PlexNotConfigured):
        return Response(status_code=404)
    except PlexUnavailable as exc:
        found = _thumb_at_another_width(
            plex, rating_key, width, libraries, narrower=not isinstance(exc, _PlexBusy)
        )
        if found is None:
            return unreachable_response()
        content, info = found
        stand_in = True
    # A cached thumb stays hidden once its library is no longer scanned.
    if info.get("section") not in libraries:
        return Response(status_code=404)
    # A thumb cached before thumbs carried an ETag is given one from its bytes.
    etag = info.get("etag") or _etag(content)
    headers = {"Cache-Control": _STAND_IN_CACHE if stand_in else _THUMB_CACHE, "ETag": etag}
    if is_not_modified(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=content, media_type=info.get("mime", "image/jpeg"), headers=headers)


def _thumb_key(rating_key: str, width: int | None) -> str:
    return f"img:plexthumb:{rating_key}" + ("" if width is None else f":w{width}")


def _thumb_fetch(
    plex: PlexWatch,
    rating_key: str,
    width: int | None,
    libraries: set[str],
    ref: tuple[str, str] | None = None,
) -> Callable[[], disk_cache.Image]:
    """The fetch of an item's picture at *width*. With *ref*, the (thumb path, library) a
    cached copy of it was fetched by, the item is not read again."""

    def fetch() -> disk_cache.Image:
        if not _take_plex_read():
            raise _PlexBusy("Plex is busy with other thumbnails")
        try:
            if ref is not None and ref[1] in libraries:
                thumb, section = ref
            else:
                item = plex.get_item(rating_key)
                if not is_in_libraries(item, libraries) or not item.thumb:
                    raise PlexItemNotFound("Thumbnail not in the scanned libraries")
                thumb, section = item.thumb, str(item.library_section_id)
            path = thumb if width is None else sized_image_path(thumb, width)
            content, content_type = plex.fetch_image(path)
        finally:
            _PLEX_READS.release()
            _plex_moving()
        return content, {
            "mime": content_type,
            "section": section,
            "thumb": thumb,
            "etag": _etag(content),
        }

    return fetch


def _take_plex_read() -> bool:
    """Take one of the few Plex reads allowed at once, waiting up to ``_PLEX_READ_WAIT_S``;
    False when none came free in time, or at once when Plex has stalled with a queue."""
    global _plex_waiting
    if _PLEX_READS.acquire(blocking=False):
        _plex_moving()
        return True
    with _plex_lock:
        if _plex_waiting >= _PLEX_QUEUE_MAX and time.monotonic() - _plex_moved > _PLEX_STALL_S:
            return False
        _plex_waiting += 1
    taken = False
    try:
        taken = _PLEX_READS.acquire(timeout=_PLEX_READ_WAIT_S)
    finally:
        with _plex_lock:
            _plex_waiting -= 1
    if taken:
        _plex_moving()
    return taken


def _plex_moving() -> None:
    global _plex_moved
    with _plex_lock:
        _plex_moved = time.monotonic()


def _thumb_at_another_width(
    plex: PlexWatch,
    rating_key: str,
    width: int | None,
    libraries: set[str],
    *,
    narrower: bool = False,
) -> disk_cache.Image | None:
    """A cached copy of the item's picture wider than *width*, in a scanned library: the
    narrowest such, else the original; None when none is. A narrower one would draw blurred,
    so the widest of those is given only when *narrower* is asked."""
    widths = set(POSTER_WIDTHS + ART_WIDTHS)
    others: list[int | None] = []
    if width is not None:
        others = [*sorted(w for w in widths if w > width), None]
    if narrower:
        others += sorted((w for w in widths if width is None or w < width), reverse=True)
    for other in others:
        try:
            # Taken as fresh until stale, so a copy only looked at is not fetched again.
            image = disk_cache.img().get_or_fetch(
                _thumb_key(rating_key, other),
                _THUMB_STALE_S,
                _THUMB_STALE_S,
                _thumb_fetch(plex, rating_key, other, libraries),
                allow_fetch=lambda: False,
                hold_s=_thumb_hold,
            )
        except (disk_cache.Refused, PlexError):
            continue
        if image[1].get("section") in libraries:
            return image
    return None


def _thumb_hold(failure: Exception) -> float:
    """A moment for an outage, so a page of thumbnails does not wait on Plex once for each;
    none for a missing thumbnail."""
    return _THUMB_OUTAGE_HOLD_S if isinstance(failure, PlexUnavailable) else 0.0


def _etag(content: bytes) -> str:
    return f'"{hashlib.blake2b(content, digest_size=16).hexdigest()}"'


__all__ = ["library_items", "router", "thumb_response"]
