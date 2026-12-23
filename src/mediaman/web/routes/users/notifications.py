"""The signed-in person's own email choices, and the add-your-email prompt of their session.

Each person sets only their own; an admin sees others' read-only in the user list.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, StrictBool
from starlette.responses import Response

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import get_user_email
from mediaman.domain.mail.choices import mark_email_prompt_done, set_choices, user_choices
from mediaman.domain.mail.provider import load_mailer
from mediaman.platform.db import get_db
from mediaman.web.cookies import require_session_token
from mediaman.web.responses import not_found, respond_ok
from mediaman.web.routes.watch.catalog_api import mail_of

router = APIRouter()


class _ChoicesBody(BaseModel):
    """Any of the three switches; one left out stays as it is."""

    model_config = ConfigDict(extra="forbid")
    weekly: StrictBool | None = None
    ready: StrictBool | None = None
    updates: StrictBool | None = None


def _answer(request: Request, username: str) -> Response:
    conn = get_db()
    choices = user_choices(conn, username)
    if choices is None:
        return not_found()
    secret = request.app.state.config.secret_key
    email = get_user_email(conn, username)
    return respond_ok(
        {
            **choices,
            "email": email,
            "mail_ready": load_mailer(conn, secret) is not None,
            "mail": mail_of(conn, secret, username, email),
        }
    )


@router.get("/api/users/me/notifications")
def api_my_notifications(request: Request, username: str = Depends(get_current_user)) -> Response:
    return _answer(request, username)


@router.patch("/api/users/me/notifications")
def api_set_my_notifications(
    request: Request, body: _ChoicesBody, username: str = Depends(get_current_user)
) -> Response:
    if not set_choices(get_db(), username, **body.model_dump(exclude_none=True)):
        return not_found()
    return _answer(request, username)


@router.post("/api/users/me/email-prompt")
def api_email_prompt_done(
    username: str = Depends(get_current_user),
    session_token: str = Depends(require_session_token),
) -> Response:
    """Mark the add-your-email prompt answered, Saved or Not now, so this session asks no more."""
    mark_email_prompt_done(get_db(), hash_token(session_token))
    return respond_ok()
