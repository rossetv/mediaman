"""Search page and TMDB-backed list endpoints (GET /search, GET /api/search, GET
/api/search/discover). The shared fetch, annotation and ratings pipeline lives in
._enrichment.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.responses import Response

from mediaman.domain.acquisition import answer_within
from mediaman.domain.auth.middleware import get_current_user, resolve_page_session
from mediaman.domain.library import browse
from mediaman.platform.db import get_db
from mediaman.web.responses import respond_err
from mediaman.web.routes.watch.pages import watch_shell

from ._enrichment import _MAX_QUERY_LEN

router = APIRouter()

_REFUSAL_STATUS = {
    "too_many_requests": 429,
    "tmdb_not_configured": 502,
    "tmdb_request_failed": 502,
    "not_found": 404,
    "bad_kind": 400,
    "bad_request": 400,
}


def respond_browse_error(exc: browse.BrowseError) -> JSONResponse:
    """The JSON refusal for a lookup the browse services could not answer."""
    return respond_err(exc.code, status=_REFUSAL_STATUS[exc.code], message=exc.message)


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
    try:
        results = browse.search(get_db(), request.app.state.config, q, user=username)
    except browse.BrowseError as exc:
        return respond_browse_error(exc)
    return JSONResponse({"results": results})


@router.get("/api/search/discover")
@answer_within()
def api_discover(request: Request, username: str = Depends(get_current_user)) -> JSONResponse:
    """Return trending and popular shelves from TMDB, each capped at 21 items. Shelves are
    fetched in parallel and TTL-cached per shelf key to avoid redundant TMDB calls.
    """
    try:
        shelves = browse.discover(get_db(), request.app.state.config, user=username)
    except browse.BrowseError as exc:
        return respond_browse_error(exc)
    return JSONResponse(shelves)
