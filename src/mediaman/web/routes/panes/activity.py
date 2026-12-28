"""The Activity pane."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.responses import Response

from mediaman.web.routes.panes._render import render_pane

router = APIRouter()


@router.get("/pane/activity", response_class=HTMLResponse)
def activity_pane(request: Request) -> Response:
    return render_pane(request, "activity", viewers=True)
