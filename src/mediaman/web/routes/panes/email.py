"""The Email pane."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.responses import Response

from mediaman.web.routes.panes._render import render_pane
from mediaman.web.routes.settings import _timezones

router = APIRouter()


@router.get("/pane/email", response_class=HTMLResponse)
def email_pane(request: Request) -> Response:
    request.state.timezones = _timezones()
    return render_pane(request, "email")
