"""Library page routes (GET /library, a redirect to All titles on Watch).

The JSON API lives in mediaman.web.routes.library_api.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from starlette.responses import Response

from mediaman.domain.auth.middleware import resolve_admin_page_session
from mediaman.web.routes.watch.list_page import address_of
from mediaman.web.routes.watch.pages import watch_shell

router = APIRouter()


@router.get("/library")
def library_page(request: Request) -> Response:
    """All titles; the old list's filters, named as All titles does not name them, lead to its
    own address."""
    resolved = resolve_admin_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    if request.query_params:
        return RedirectResponse(address_of(request.query_params), status_code=302)
    username, conn = resolved
    return watch_shell(request, username, conn, row_id="library")
