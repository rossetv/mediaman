"""The TVs pane."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.responses import Response

from mediaman.web.routes.panes._render import render_pane

router = APIRouter()


@router.get("/pane/tvs", response_class=HTMLResponse)
def tvs_pane(request: Request) -> Response:
    return render_pane(request, "tvs", viewers=True)
