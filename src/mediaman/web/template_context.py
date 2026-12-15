"""What every page's template is given about the signed-in person."""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import Literal

from fastapi import Request

from mediaman.db import get_db
from mediaman.services.mail.choices import email_prompt_done
from mediaman.services.mail.provider import load_mailer
from mediaman.web.auth._token_hashing import hash_token
from mediaman.web.auth.email_change import pending_email_of
from mediaman.web.auth.password_hash import get_user_email
from mediaman.web.cookies import read_session_token
from mediaman.web.repository.avatars import avatar_url

logger = logging.getLogger(__name__)

#: Watch and a title's page: never the player, the TV app, sign-in or a page opened from an emailed link.
_PROMPT_PAGES = re.compile(r"/(movie/[^/]+|show/[^/]+(/[^/]+)?)?")
#: The Profile views with an add-email form of their own, which the prompt would only repeat.
_OWN_EMAIL_FORMS = ("profile/email", "profile/notifications")

EmailPrompt = Literal["ask"] | None


def signed_in_avatar(request: Request) -> dict[str, str | None]:
    """The person's picture for the menu, and the add-your-email prompt as `email_prompt`.

    `email_prompt` is "ask" where the page opens the prompt on load, and None where it is not
    drawn (including once this session has answered it).
    """
    username = getattr(request.state, "username", None)
    if username is None:
        return {"avatar_url": None, "email_prompt": None}
    try:
        conn = get_db()
        picture = avatar_url(conn, username)
    except (sqlite3.Error, RuntimeError):
        # rationale: a page must still be drawn, with initials, when the picture cannot be read.
        logger.warning("could not read a person's avatar for the menu", exc_info=True)
        return {"avatar_url": None, "email_prompt": None}
    try:
        prompt = _email_prompt(request, conn, username)
    except sqlite3.Error:
        # rationale: the prompt can wait for another page; this one must still be drawn.
        logger.warning("could not tell whether to ask for an email", exc_info=True)
        prompt = None
    return {"avatar_url": picture, "email_prompt": prompt}


def _email_prompt(request: Request, conn: sqlite3.Connection, username: str) -> EmailPrompt:
    """Drawn for someone with no email, on a server that can send mail, on Watch alone, until the
    session has answered it."""
    if not _PROMPT_PAGES.fullmatch(request.url.path) or get_user_email(conn, username):
        return None
    if pending_email_of(conn, username):
        return None
    if request.query_params.get("you", "").strip("/") in _OWN_EMAIL_FORMS:
        return None
    if load_mailer(conn, request.app.state.config.secret_key) is None:
        return None
    token = read_session_token(request)
    return "ask" if token and not email_prompt_done(conn, hash_token(token)) else None
