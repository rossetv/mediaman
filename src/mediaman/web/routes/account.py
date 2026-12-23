"""Profile pane of any signed-in user: who they are, their email, password, sign-ins and Plex account."""

from __future__ import annotations

import sqlite3
from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.domain.auth.email_change import cancel_email_change, pending_email_of
from mediaman.domain.auth.middleware import resolve_page_session
from mediaman.domain.auth.password_hash import get_user_email
from mediaman.domain.auth.password_hash._change_password import password_changed_at
from mediaman.domain.auth.reauth import reauth_seconds_left
from mediaman.domain.avatars import drawn
from mediaman.domain.library.plex_link import sync
from mediaman.domain.mail.choices import Choices, user_choices
from mediaman.shared.format import format_day_month
from mediaman.web.cookies import read_session_token
from mediaman.web.repository import avatars, track_choices
from mediaman.web.repository import search_assist as assist_repo
from mediaman.web.routes.users.email_change import link_sender
from mediaman.web.routes.watch.pages import watch_shell

router = APIRouter()

#: What each drawn avatar is called for those who cannot see it, in order.
_FACES = (
    "Curly dark hair, teal jumper",
    "White beard, round glasses",
    "Teal headscarf",
    "Dark beard, red jumper",
    "Silver hair, plum glasses",
    "Black hair, cream hoodie",
    "Long red hair",
    "Orange head wrap",
    "Short fair hair",
    "Grey curls, dark glasses",
)


def _picture(conn: sqlite3.Connection, username: str) -> dict[str, object]:
    user_id = avatars.find_user_id(conn, username) or 0
    avatar = avatars.get_avatar(conn, user_id)
    return {
        "url": avatar.url,
        "choice": avatar.choice,
        "photo": avatar.file_name is not None,
        "default": drawn.default_choice(user_id),
        "drawn": [(drawn.url(n), face) for n, face in enumerate(_FACES, 1)],
    }


def _password_changed(conn: sqlite3.Connection, username: str) -> dict[str, str] | None:
    at = password_changed_at(conn, username)
    if at is None:
        return None
    return {"at": at.isoformat(), "text": format_day_month(at, long_month=True)}


def _notify_summary(email: str | None, choices: Choices, *, no_address: bool) -> str:
    if not email:
        return "No email" if no_address else "Add an email"
    on = choices["weekly"] + choices["ready"] + choices["updates"]
    return "All on" if on == 3 else "All off" if on == 0 else f"{on} of 3 on"


def _pending_email(
    conn: sqlite3.Connection, username: str, sender: tuple[object, str] | None
) -> str | None:
    """The address waiting for its link; a change no link could now be sent for or opened is
    dropped, so the panel offers no Resend that cannot work."""
    pending = pending_email_of(conn, username)
    if pending is not None and (sender is None or not sender[1]):
        cancel_email_change(conn, username)
        return None
    return pending


@router.get("/account", response_class=HTMLResponse)
def account_page(request: Request) -> Response:
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    if (
        request.query_params.get("pane") != "1"
        or request.headers.get("sec-fetch-mode") == "navigate"
    ):
        return watch_shell(request, username, conn)
    sync.read_when_opened(conn, request.app.state, username)

    email = get_user_email(conn, username)
    sender = link_sender(conn, request.app.state.config.secret_key)
    choices = user_choices(conn, username) or {"weekly": False, "ready": False, "updates": False}
    # Mail is set up, but no link that confirms an address could be opened.
    no_address = sender is not None and not sender[1]
    templates = cast(Jinja2Templates, request.app.state.templates)
    response = templates.TemplateResponse(
        request,
        "panes/_profile.html",
        {
            "username": username,
            "email": email,
            "pending_email": _pending_email(conn, username, sender),
            "choices": choices,
            "notify_summary": _notify_summary(email, choices, no_address=no_address),
            "mail_ready": sender is not None,
            "no_address": no_address,
            "password_changed": _password_changed(conn, username),
            "picture": _picture(conn, username),
            "auto_ask": assist_repo.asks_on_its_own(
                conn, avatars.find_user_id(conn, username) or 0
            ),
            "auto_skip": track_choices.skips_on_tv(conn, username),
            "role": getattr(request.state, "user_role", "admin"),
            "password_good_for": reauth_seconds_left(conn, read_session_token(request), username),
        },
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response
