"""What every pane's route shares: who may read it, and how it is answered."""

from __future__ import annotations

from typing import cast

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.domain.auth.middleware import resolve_page_session
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.web.routes.watch.pages import engine_settings_shown


def render_pane(request: Request, name: str, *, viewers: bool = False) -> Response:
    """The fragment of pane *name*, for an admin, or for anybody signed in with *viewers*."""
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    is_admin = get_user_role(conn, username) == "admin"
    if not (is_admin or viewers):
        raise HTTPException(status_code=403, detail="Forbidden")
    templates = cast(Jinja2Templates, request.app.state.templates)
    response = templates.TemplateResponse(
        request,
        f"panes/_p_{name}.html",
        {"username": username, "is_admin": is_admin, "engine_settings": engine_settings_shown()},
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response
