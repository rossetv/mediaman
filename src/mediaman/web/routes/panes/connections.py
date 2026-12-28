"""The Connections pane, and what its page shows that the settings do not hold."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.setup import plex_server
from mediaman.platform.db import get_db
from mediaman.web.responses import respond_ok
from mediaman.web.routes.panes._render import render_pane
from mediaman.web.routes.settings.api import service_answers
from mediaman.web.routes.settings.testers import asked_at

router = APIRouter()

_HERE = ("plex", "tmdb", "omdb")
#: Services set up on pages of their own, which this one only says are failing.
_ELSEWHERE = ("email", "openai", "anthropic")


@router.get("/pane/connections", response_class=HTMLResponse)
def connections_pane(request: Request) -> Response:
    return render_pane(request, "connections")


@router.get("/api/panel/connections")
def api_connections(request: Request, admin: str = Depends(get_current_admin)) -> Response:
    """When the services here were last asked and Plex last answered, why nothing is deleted
    from Plex's libraries, and which services set up elsewhere failed their last test."""
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    asked = [at for s in _HERE if (at := asked_at(conn, s, secret_key))]
    reached = plex_server.last_answered(conn)
    failing = {
        service: "refused" if str(answer.get("error", "")).startswith("auth_failed") else "down"
        for service, answer in service_answers(conn, secret_key).items()
        if service in _ELSEWHERE and not answer["ok"]
    }
    response = respond_ok(
        {
            "checked_at": max(asked, default=None),
            "plex_reached_at": reached.isoformat() if reached else None,
            "trouble": plex_server.trouble(conn),
            "failing": failing,
        }
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response
