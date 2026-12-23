"""Activity: what was done over the last 30 days, as a page over Watch."""

from __future__ import annotations

from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.domain.auth.middleware import resolve_page_session
from mediaman.domain.eviction.line import scan_zone
from mediaman.domain.library.plex_link import sync
from mediaman.shared.time import now_utc
from mediaman.web.repository import activity
from mediaman.web.repository.history import viewer_for
from mediaman.web.routes.watch.pages import watch_shell

router = APIRouter()


@router.get("/history", response_class=HTMLResponse)
def activity_page(request: Request) -> Response:
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    viewer = viewer_for(conn, username)
    if viewer is None:
        return RedirectResponse("/login", status_code=302)
    if (
        request.query_params.get("pane") != "1"
        or request.headers.get("sec-fetch-mode") == "navigate"
    ):
        return watch_shell(request, username, conn)
    sync.read_when_opened(conn, request.app.state, username)
    templates = cast(Jinja2Templates, request.app.state.templates)
    response = templates.TemplateResponse(
        request,
        "panes/_activity.html",
        {
            "is_admin": viewer.is_admin,
            "days": activity.days(conn, viewer, now_utc(), scan_zone(conn)),
        },
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response
