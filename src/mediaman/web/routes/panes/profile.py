"""The Profile pane: the signed-in person's own page and the pages behind it."""

from __future__ import annotations

from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.domain.auth.middleware import resolve_page_session
from mediaman.domain.auth.password_hash import get_user_email, get_user_role
from mediaman.domain.auth.reauth import reauth_seconds_left
from mediaman.domain.library.plex_link import sync
from mediaman.domain.mail.choices import user_choices
from mediaman.web.cookies import read_session_token
from mediaman.web.repository import avatars, track_choices
from mediaman.web.repository import search_assist as assist_repo
from mediaman.web.routes import account
from mediaman.web.routes.users.email_change import link_sender

router = APIRouter()


@router.get("/pane/profile", response_class=HTMLResponse)
def profile_pane(request: Request) -> Response:
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    sync.read_when_opened(conn, request.app.state, username)

    email = get_user_email(conn, username)
    sender = link_sender(conn, request.app.state.config.secret_key)
    choices = user_choices(conn, username) or {"weekly": False, "ready": False, "updates": False}
    # Mail is set up, but no link that confirms an address could be opened.
    no_address = sender is not None and not sender[1]
    templates = cast(Jinja2Templates, request.app.state.templates)
    response = templates.TemplateResponse(
        request,
        "panes/_p_profile.html",
        {
            "username": username,
            "role": get_user_role(conn, username),
            "email": email,
            "pending_email": account._pending_email(conn, username, sender),
            "choices": choices,
            "notify_summary": account._notify_summary(email, choices, no_address=no_address),
            "mail_ready": sender is not None,
            "no_address": no_address,
            "password_changed": account._password_changed(conn, username),
            "picture": account._picture(conn, username),
            "auto_ask": assist_repo.asks_on_its_own(
                conn, avatars.find_user_id(conn, username) or 0
            ),
            "auto_skip": track_choices.skips_on_tv(conn, username),
            "password_good_for": reauth_seconds_left(conn, read_session_token(request), username),
        },
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response
