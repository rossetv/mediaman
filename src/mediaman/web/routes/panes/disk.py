"""The Disk space pane."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.responses import Response

from mediaman.web.routes.panes._render import render_pane

router = APIRouter()


@router.get("/pane/disk", response_class=HTMLResponse)
def disk_pane(request: Request) -> Response:
    return render_pane(request, "disk")
