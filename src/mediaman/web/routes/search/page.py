"""The search page (GET /search)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from starlette.responses import Response

from mediaman.domain.auth.middleware import resolve_page_session
from mediaman.web.routes.watch.pages import watch_shell

from ._enrichment import _MAX_QUERY_LEN

router = APIRouter()


@router.get("/search")
def search_page(request: Request, q: str = "") -> Response:
    """The Watch page, searching for *q*."""
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    return watch_shell(request, username, conn, q=q.strip()[:_MAX_QUERY_LEN])
