"""TMDB images for Watch, served from the disk cache so the browser never calls TMDB.

Only a known size and a plain TMDB file name are accepted, and the upstream fetch goes to
image.tmdb.org alone, capped in size, and must answer with an allowed image type. Anyone
signed in may load them; the per-person limit counts only fetches from TMDB, since a
browse page shows a hundred posters or more from the cache.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import requests
from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_user
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import disk_cache
from mediaman.shared.format import log_snippet
from mediaman.web.routes.poster.cache import ALLOWED_IMAGE_MIMES

logger = logging.getLogger(__name__)

router = APIRouter()

_SIZES = frozenset({"w92", "w185", "w342", "w500", "w780", "w1280"})
_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\.(jpg|jpeg|png|webp)")

# TMDB never changes the image behind a path.
_FRESH_S = 90 * 86400
_STALE_S = 365 * 86400
_CACHE_CONTROL = "private, max-age=2592000, immutable"
# Nor does it put one behind a path it has none at; a day, in case it was TMDB's own mistake.
_MISSING_CACHE_CONTROL = "private, max-age=86400"

_TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"
_TMDB_HTTP = SafeHTTPClient(
    default_timeout=(3.0, 5.0),
    default_max_bytes=4 * 1024 * 1024,
    allowed_hosts=frozenset({"image.tmdb.org"}),
)

# Apart from the server's worker threads, which an image host that hangs must not hold; each fetch
# is capped at a few seconds, so eight clear a scrolling grid.
_FETCHES = ThreadPoolExecutor(max_workers=8, thread_name_prefix="tmdb-image")
_FETCH_WAIT_S = 10.0

# Scrolling a genre grid quickly asks for some 360 posters never fetched before in a minute.
_IMG_LIMITER = RateLimiter(max_attempts=600, window_seconds=60, key="actor")


def _failed(status_code: int) -> Response:
    """A failure the browser keeps nowhere, so the next ask for the address reaches the server."""
    return Response(status_code=status_code, headers={"Cache-Control": "no-store"})


def _unavailable() -> Response:
    """TMDB failed: asked again no sooner than the disk cache would ask TMDB again."""
    response = _failed(503)
    response.headers["Retry-After"] = str(max(1, math.ceil(disk_cache.BACKOFF_S)))
    return response


def _fetch_tmdb_image(size: str, name: str) -> tuple[bytes, str]:
    """Fetch one TMDB image; raises SafeHTTPError when it fails or is not an allowed image."""
    url = f"{_TMDB_IMAGE_BASE}/{size}/{name}"
    response = _TMDB_HTTP.get(url, expected_content_type="image/")
    mime = (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if mime not in ALLOWED_IMAGE_MIMES:
        raise SafeHTTPError(415, f"unexpected content type {mime[:40]}", url)
    return response.content, mime


def is_tmdb_image(size: str, name: str) -> bool:
    """Whether *size* and *name* are a known size and a plain TMDB file name."""
    return size in _SIZES and _NAME_RE.fullmatch(name) is not None


async def tmdb_image_response(size: str, name: str, may_fetch: Callable[[], bool]) -> Response:
    """Answer one TMDB image from the disk cache, fetching it from TMDB on a miss only when
    *may_fetch* says so; *size* and *name* are already checked.
    """

    def fetch() -> disk_cache.Image:
        content, mime = _fetch_tmdb_image(size, name)
        return content, {"mime": mime}

    def load(may_fetch: bool) -> disk_cache.Image:
        return disk_cache.img().get_or_fetch(
            f"img:tmdb:{size}:{name}", _FRESH_S, _STALE_S, fetch, allow_fetch=lambda: may_fetch
        )

    try:
        try:
            content, info = await run_in_threadpool(load, False)
        except disk_cache.Refused:
            if not may_fetch():
                raise
            fetched = asyncio.wrap_future(_FETCHES.submit(load, True))
            content, info = await asyncio.wait_for(fetched, _FETCH_WAIT_S)
    except disk_cache.Refused:
        return _failed(429)
    except TimeoutError:
        logger.warning("TMDB image fetch takes too long")
        return _unavailable()
    except SafeHTTPError as exc:
        if exc.status_code == 404:
            return Response(status_code=404, headers={"Cache-Control": _MISSING_CACHE_CONTROL})
        logger.warning(
            "TMDB image fetch failed (%s): %s", exc.status_code, log_snippet(exc.body_snippet, 200)
        )
        return _unavailable()
    except requests.RequestException:
        logger.warning("TMDB image fetch failed", exc_info=True)
        return _unavailable()
    mime = info.get("mime", "")
    return Response(
        content=content,
        media_type=mime if mime in ALLOWED_IMAGE_MIMES else "image/jpeg",
        headers={"Cache-Control": _CACHE_CONTROL},
    )


@router.get("/api/watch/img/tmdb/{size}/{name}")
async def api_watch_tmdb_image(
    size: str, name: str, username: str = Depends(get_current_user)
) -> Response:
    if not is_tmdb_image(size, name):
        return Response(status_code=404)
    response = await tmdb_image_response(size, name, lambda: _IMG_LIMITER.check(username))
    if response.status_code == 429:
        response.headers["Retry-After"] = str(_IMG_LIMITER.retry_after(username))
    return response


__all__ = ["router"]
