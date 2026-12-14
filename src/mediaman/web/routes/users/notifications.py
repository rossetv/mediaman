"""The signed-in person's own email choices, and the add-your-email prompt of their session.

Each person sets only their own; an admin sees others' read-only in the user list.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictBool
from starlette.responses import Response

from mediaman.db import get_db
from mediaman.services.mail.choices import mark_email_prompt_done, set_choices, user_choices
from mediaman.web.auth._token_hashing import hash_token
from mediaman.web.auth.middleware import get_current_user
from mediaman.web.auth.password_hash import get_user_email
from mediaman.web.cookies import require_session_token
from mediaman.web.responses import not_found, respond_ok

router = APIRouter()


class _ChoicesBody(BaseModel):
    """Any of the three switches; one left out stays as it is."""

    model_config = ConfigDict(extra="forbid")
    weekly: StrictBool | None = None
    ready: StrictBool | None = None
    updates: StrictBool | None = None


def _answer(username: str) -> Response:
    conn = get_db()
    choices = user_choices(conn, username)
    if choices is None:
        return not_found()
    return respond_ok({**choices, "email": get_user_email(conn, username)})


@router.get("/api/users/me/notifications")
def api_my_notifications(username: str = Depends(get_current_user)) -> Response:
    return _answer(username)


@router.patch("/api/users/me/notifications")
def api_set_my_notifications(
    body: _ChoicesBody, username: str = Depends(get_current_user)
) -> Response:
    if not set_choices(get_db(), username, **body.model_dump(exclude_none=True)):
        return not_found()
    return _answer(username)


@router.post("/api/users/me/email-prompt")
def api_email_prompt_done(
    username: str = Depends(get_current_user),
    session_token: str = Depends(require_session_token),
) -> Response:
    """Mark the add-your-email prompt answered, Saved or Not now, so this session asks no more."""
    mark_email_prompt_done(get_db(), hash_token(session_token))
    return respond_ok()
