"""The TVs pane."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.responses import Response

from mediaman.web.routes.panes._render import render_pane
from mediaman.web.routes.tv_page import _base_url

router = APIRouter()


@router.get("/pane/tvs", response_class=HTMLResponse)
def tvs_pane(request: Request) -> Response:
    # The address a TV is to open, as the pairing page gives it.
    base = _base_url() or str(request.base_url).rstrip("/")
    request.state.tv_address = base.split("://", 1)[1] + "/tv"
    return render_pane(request, "tvs", viewers=True)
