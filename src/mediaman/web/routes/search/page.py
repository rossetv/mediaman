"""Search page and TMDB-backed list endpoints (GET /search, GET /api/search, GET
/api/search/discover). The shared fetch, annotation and ratings pipeline lives in
._enrichment.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.responses import Response

from mediaman.domain.acquisition import answer_within
from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_user, resolve_page_session
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.platform.db import get_db
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import respond_err
from mediaman.web.routes.watch.pages import watch_shell

from ._enrichment import (
    _MAX_QUERY_LEN,
    _QUERY_LIMITER,
    _TMDB_TIMEOUT_S,
    _annotate_states,
    _fetch_discover_shelf,
    _normalise_tmdb_item,
    _stamp_omdb_ratings,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _normalise_shelf(raw: Iterable[dict[str, object]], limit: int) -> list[dict[str, object]]:
    """Normalise raw TMDB items and cap the result at limit. The slice applies after filtering
    out unusable items, so the cap counts usable results, not raw API entries.
    """
    normalised = (_normalise_tmdb_item(tmdb_item) for tmdb_item in raw)
    return [item for item in normalised if item is not None][:limit]


@router.get("/search")
def search_page(request: Request, q: str = "") -> Response:
    """The Watch page, searching for *q*."""
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    return watch_shell(request, username, conn, q=q.strip()[:_MAX_QUERY_LEN])


@router.get("/api/search")
@answer_within()
def api_search(q: str, request: Request, username: str = Depends(get_current_user)) -> JSONResponse:
    """Search TMDB for movies and TV shows matching q: pages 1 and 2 in parallel, up to 40
    results, with download state and OMDb ratings.
    """
    if not _QUERY_LIMITER.check(username):
        logger.warning("search.query_throttled user=%s", _sanitise_log_field(username))
        return respond_err(
            "too_many_requests", status=429, message=refusal(_QUERY_LIMITER, username)
        )
    if len(q) < 2:
        return JSONResponse({"results": []})
    q = q[:_MAX_QUERY_LEN]
    conn = get_db()
    client = TmdbClient.from_db(
        conn, request.app.state.config.secret_key, timeout=_TMDB_TIMEOUT_S, retry=False
    )
    if client is None:
        return respond_err("tmdb_not_configured", status=502)

    try:
        with (
            watch_catalog.gate.asking(client.token),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            f1 = pool.submit(client.search_multi_paged, q, 1)
            f2 = pool.submit(client.search_multi_paged, q, 2)
            page1 = f1.result()
            page2 = f2.result()
    except watch_catalog.TmdbBusy:
        return respond_err("too_many_requests", status=429)
    except watch_catalog.TmdbUnavailable:
        return respond_err("tmdb_request_failed", status=502)

    if not page1 and not page2:
        return respond_err("tmdb_request_failed", status=502)

    raw = page1 + page2
    shaped = _normalise_shelf(raw, 40)
    _annotate_states(shaped, request)
    _stamp_omdb_ratings(shaped, request)
    return JSONResponse({"results": shaped})


@router.get("/api/search/discover")
@answer_within()
def api_discover(request: Request, username: str = Depends(get_current_user)) -> JSONResponse:
    """Return trending and popular shelves from TMDB, each capped at 21 items. Shelves are
    fetched in parallel and TTL-cached per shelf key to avoid redundant TMDB calls.
    """
    if not _QUERY_LIMITER.check(username):
        logger.warning("search.discover_throttled user=%s", _sanitise_log_field(username))
        return respond_err(
            "too_many_requests", status=429, message=refusal(_QUERY_LIMITER, username)
        )
    conn = get_db()
    client = TmdbClient.from_db(
        conn, request.app.state.config.secret_key, timeout=_TMDB_TIMEOUT_S, retry=False
    )
    if client is None:
        return respond_err("tmdb_not_configured", status=502)

    with contextlib.ExitStack() as held:
        try:
            held.enter_context(watch_catalog.gate.asking(client.token))
            may_ask = True
        except watch_catalog.TmdbUnavailable:
            may_ask = False
        shelves = (
            ("trending", client.trending, None),
            ("popular_movies", client.popular_movies, "movie"),
            ("popular_tv", client.popular_tv, "tv"),
        )
        with ThreadPoolExecutor(max_workers=6) as pool:
            pages = [
                [
                    pool.submit(_fetch_discover_shelf, key, fetch, media_type, page, may_ask)
                    for page in (1, 2)
                ]
                for key, fetch, media_type in shelves
            ]
            trending_raw, movies_raw, tv_raw = (
                [item for page in shelf for item in page.result()] for shelf in pages
            )

    trending = _normalise_shelf(trending_raw, 21)
    popular_movies = _normalise_shelf(movies_raw, 21)
    popular_tv = _normalise_shelf(tv_raw, 21)

    combined = trending + popular_movies + popular_tv
    _annotate_states(combined, request)
    _stamp_omdb_ratings(combined, request)

    return JSONResponse(
        {
            "trending": trending,
            "popular_movies": popular_movies,
            "popular_tv": popular_tv,
        }
    )
