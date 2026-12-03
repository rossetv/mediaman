"""Watch JSON endpoints: title search, Keep for a set number of days or, for an admin,
forever (and its Undo), episode thumbnails.

Search and Keep read only items in the scanned libraries; a thumbnail is served
only for a Plex item in one of them. Plex addresses and tokens never reach the
response.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.responses import Response

from mediaman.core.audit import log_audit
from mediaman.core.scheduled_action_kinds import ACTION_PROTECTED_FOREVER, ACTION_SNOOZED
from mediaman.core.time import now_utc
from mediaman.db import get_db
from mediaman.services.infra import disk_cache
from mediaman.services.media_meta.plex_watch import (
    PlexError,
    PlexItemNotFound,
    PlexNotConfigured,
    PlexUnavailable,
    PlexWatch,
    is_in_libraries,
    sized_image_path,
)
from mediaman.services.rate_limit import RateLimiter
from mediaman.services.scheduled_actions import (
    apply_keep_forever,
    apply_keep_snooze,
    parse_execute_at,
    revert_keep_snooze,
)
from mediaman.web.auth._password_hash_helpers import _sanitise_log_field
from mediaman.web.auth.middleware import get_current_user
from mediaman.web.auth.password_hash import get_user_role
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.models import VALID_KEEP_DURATIONS
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.kept import fetch_keeps
from mediaman.web.repository.library_query import TitleSearch
from mediaman.web.responses import respond_err, respond_ok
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

# The timed keeps, under the same labels the newsletter keep uses; forever is an admin's.
_FOREVER = "forever"
_KEEP_LABELS: dict[int, str] = {
    days: label for label, days in VALID_KEEP_DURATIONS.items() if days is not None
}

# Per-person cap on keeps; cheap DB writes, so the same burst the Library keep allows.
_KEEP_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, max_per_day=500, key="actor")

# Per-person cap on thumbnails fetched from Plex (a cached one is not counted), each of
# which costs two Plex calls; sized for a page that shows a season of them at once.
_THUMB_LIMITER = RateLimiter(max_attempts=240, window_seconds=60, key="actor")

# How long after a Keep its Undo still works. The keep overwrites the deletion date, so the
# old one is held here, in memory, for that long; after a restart the keep simply stays.
UNDO_WINDOW = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class _Undo:
    action_id: int
    kept_action: str
    kept_until: str  # the execute_at the keep wrote
    kept_at: str  # and its snoozed_at
    execute_at: str
    snoozed_at: str | None
    snooze_duration: str | None
    expires: datetime


_UNDO: dict[tuple[str, str], _Undo] = {}
_UNDO_LOCK = threading.Lock()


class _KeepBody(BaseModel):
    # Loosely typed on purpose: the handler checks both and answers a bad value with 400.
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
        # As search_library ranked them: a title it forgave among them is put after the rest.
        search = TitleSearch(conn, term, forgiving=True)
        unheld = all_titles.in_one_read(
            conn, lambda: all_titles.unheld(conn, libraries, term, found)
        )
        items += [{**card, "ref": None} for card in unheld]
        items.sort(key=lambda i: (search.distance(i["title"]), lib.sort_title(i["title"])))
        total += len(unheld)
    return JSONResponse({"items": items[:SEARCH_LIMIT], "total": total})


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


@router.post("/api/watch/keep")
def api_watch_keep(
    body: _KeepBody,
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """Keep a scheduled movie or season for 7, 30 or 90 days, as the newsletter keep does,
    or, for an admin, forever (``days`` is ``"forever"``).

    An admin, who may change it, is told the keep; a viewer only that it was made. ``undo``
    is whether the keep can be undone: not past the old date, which would then be due.
    """
    if not _KEEP_LIMITER.check(username):
        return respond_err(
            "too_many_requests", status=429, message=refusal(_KEEP_LIMITER, username)
        )
    media_item_id = body.media_item_id
    days = body.days
    forever = days == _FOREVER
    if (
        not isinstance(media_item_id, str)
        or not is_valid_key(media_item_id)
        or not (
            forever
            or (not isinstance(days, bool) and isinstance(days, int) and days in _KEEP_LABELS)
        )
    ):
        return respond_err("invalid_request", status=400)

    conn = get_db()
    admin = get_user_role(conn, username) == "admin"
    if forever and not admin:
        return respond_err("invalid_request", status=400)
    now = now_utc()
    pending = lib.pending_deletion(conn, lib.scanned_library_ids(conn), media_item_id)
    if pending is None:
        return respond_err("not_found", status=404)

    duration = _FOREVER if forever else _KEEP_LABELS[days]
    reply: dict[str, object] = {}
    with conn:
        before = conn.execute(
            "SELECT execute_at, snoozed_at, snooze_duration FROM scheduled_actions WHERE id = ?",
            (pending.action_id,),
        ).fetchone()
        if before is None:
            applied = 0
        elif forever:
            applied = apply_keep_forever(
                conn, pending.action_id, now, expected_execute_at=before["execute_at"]
            )
        else:
            applied = apply_keep_snooze(
                conn,
                action_id=pending.action_id,
                duration=duration,
                days=days,
                now=now,
                expected_execute_at=before["execute_at"],
            )
        if applied:
            undo = parse_execute_at(before["execute_at"], default=now) > now
            reply["undo"] = undo
            if undo:
                _remember_undo(
                    username,
                    media_item_id,
                    _Undo(
                        action_id=pending.action_id,
                        kept_action=ACTION_PROTECTED_FOREVER if forever else ACTION_SNOOZED,
                        kept_until=before["execute_at"]
                        if forever
                        else (now + timedelta(days=days)).isoformat(),
                        kept_at=now.isoformat(),
                        execute_at=before["execute_at"],
                        snoozed_at=before["snoozed_at"],
                        snooze_duration=before["snooze_duration"],
                        expires=now + UNDO_WINDOW,
                    ),
                    now,
                )
            log_audit(
                conn,
                media_item_id,
                "kept" if forever else "snoozed",
                f"Kept {'forever' if forever else 'for ' + duration} by {username}",
                actor=username,
            )
            if admin:
                keep = fetch_keeps(conn, [media_item_id], now.isoformat()).get(media_item_id)
                reply["keep"] = asdict(keep) if keep else None
    if not applied:
        return respond_err("already_processed", status=409)
    logger.info(
        "watch.keep media_item=%s duration=%s user=%s",
        media_item_id,
        duration,
        _sanitise_log_field(username),
    )
    return respond_ok(reply)


def _remember_undo(username: str, media_item_id: str, undo: _Undo, now: datetime) -> None:
    with _UNDO_LOCK:
        for key in [k for k, v in _UNDO.items() if v.expires <= now]:
            del _UNDO[key]
        _UNDO[(username, media_item_id)] = undo


@router.post("/api/watch/unkeep")
def api_watch_unkeep(
    body: _UnkeepBody,
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """Undo this person's Keep from the last few minutes: the deletion date it replaced
    comes back, and so does the emailed keep link."""
    if not _KEEP_LIMITER.check(username):
        return respond_err(
            "too_many_requests", status=429, message=refusal(_KEEP_LIMITER, username)
        )
    media_item_id = body.media_item_id
    if not isinstance(media_item_id, str) or not is_valid_key(media_item_id):
        return respond_err("invalid_request", status=400)

    now = now_utc()
    with _UNDO_LOCK:
        undo = _UNDO.pop((username, media_item_id), None)
    if undo is None or undo.expires <= now:
        return respond_err("too_late", status=409, message="This can no longer be undone.")

    conn = get_db()
    with conn:
        restored = revert_keep_snooze(
            conn,
            undo.action_id,
            kept_until=undo.kept_until,
            kept_at=undo.kept_at,
            execute_at=undo.execute_at,
            snoozed_at=undo.snoozed_at,
            snooze_duration=undo.snooze_duration,
            now=now,
            kept_action=undo.kept_action,
        )
        if restored:
            log_audit(
                conn,
                media_item_id,
                "unprotected",
                f"Keep undone by {username}",
                actor=username,
            )
    if not restored:
        return respond_err("too_late", status=409, message="This can no longer be undone.")
    logger.info("watch.unkeep media_item=%s user=%s", media_item_id, _sanitise_log_field(username))
    return respond_ok()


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
    or on another ask's fetch of the same picture, is answered 503 the same way. A miss with a wider copy of the picture cached is answered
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
    except PlexUnavailable:
        found = _thumb_at_another_width(plex, rating_key, width, libraries)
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
            raise PlexUnavailable("Plex is busy with other thumbnails")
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
    plex: PlexWatch, rating_key: str, width: int | None, libraries: set[str]
) -> disk_cache.Image | None:
    """A cached copy of the item's picture wider than *width*, in a scanned library: the
    narrowest such, else the original; None when none is. A narrower one would draw blurred."""
    if width is None:
        return None
    wider = sorted(w for w in set(POSTER_WIDTHS + ART_WIDTHS) if w > width)
    others: list[int | None] = [*wider, None]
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
