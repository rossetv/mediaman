"""The address of the signed-in person's Profile."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.responses import Response

from mediaman.domain.auth.middleware import resolve_page_session
from mediaman.web.routes.watch.pages import watch_shell

router = APIRouter()


@router.get("/account", response_class=HTMLResponse)
def account_page(request: Request) -> Response:
    """The Watch page, open at Profile."""
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    return watch_shell(request, username, conn)
