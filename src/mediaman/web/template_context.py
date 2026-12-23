"""What every page's template is given about the signed-in person."""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import Literal

from fastapi import Request

from mediaman.domain.ai.budget import level, notice_for
from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.email_change import pending_email_of
from mediaman.domain.auth.password_hash import get_user_email
from mediaman.domain.mail.choices import email_prompt_done
from mediaman.domain.mail.links import site_of
from mediaman.domain.mail.provider import load_mailer
from mediaman.platform.db import get_db
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_utc
from mediaman.web.cookies import read_session_token
from mediaman.web.repository.avatars import avatar_url

logger = logging.getLogger(__name__)

#: Watch and a title's page: never the player, the TV app, sign-in or a page opened from an emailed link.
_PROMPT_PAGES = re.compile(r"/(movie/[^/]+|show/[^/]+(/[^/]+)?)?")
#: The Profile views with an add-email form of their own, which the prompt would only repeat.
_OWN_EMAIL_FORMS = ("profile/email", "profile/notifications")

EmailPrompt = Literal["ask"] | None


def signed_in_avatar(request: Request) -> dict[str, object]:
    """The person's picture for the menu, the add-your-email prompt as `email_prompt`, and for an
    admin the AI budget's warning as `ai_budget_alert`.

    `email_prompt` is "ask" where the page opens the prompt on load, and None where it is not
    drawn (including once this session has answered it). `ai_budget_alert` is None, or not given,
    while the month's AI spending is under the warning; otherwise `{"level": ..., "notice": ...}`: the level reached ("warn" or "cap"), and the pop-up
    this admin is due (its level and line), or None once they dismissed it.
    """
    username = getattr(request.state, "username", None)
    nobody: dict[str, object] = {"avatar_url": None, "email_prompt": None}
    if username is None:
        return nobody
    try:
        conn = get_db()
        picture = avatar_url(conn, username)
    except (sqlite3.Error, RuntimeError):
        # rationale: a page must still be drawn, with initials, when the picture cannot be read.
        logger.warning("could not read a person's avatar for the menu", exc_info=True)
        return nobody
    try:
        prompt = _email_prompt(request, conn, username)
    except sqlite3.Error:
        # rationale: the prompt can wait for another page; this one must still be drawn.
        logger.warning("could not tell whether to ask for an email", exc_info=True)
        prompt = None
    return {
        "avatar_url": picture,
        "email_prompt": prompt,
        "ai_budget_alert": _ai_budget(request, conn),
    }


def _ai_budget(request: Request, conn: sqlite3.Connection) -> dict[str, object] | None:
    """The AI budget's warning, for an admin alone, while the month has reached it."""
    if getattr(request.state, "user_role", None) != "admin":
        return None
    now = now_utc()
    try:
        at = level(conn, now)
        if at is None:
            return None
        return {"level": at, "notice": notice_for(conn, request.state.username, now)}
    except sqlite3.Error:
        # rationale: the warning is in Settings too; the page must still be drawn.
        logger.warning("could not read the AI budget for the menu", exc_info=True)
        return None


def _email_prompt(request: Request, conn: sqlite3.Connection, username: str) -> EmailPrompt:
    """Drawn for someone with no email, on a server that can send mail and knows its web address,
    on Watch alone, until the session has answered it."""
    if not _PROMPT_PAGES.fullmatch(request.url.path) or get_user_email(conn, username):
        return None
    if pending_email_of(conn, username):
        return None
    if request.query_params.get("you", "").strip("/") in _OWN_EMAIL_FORMS:
        return None
    secret_key = request.app.state.config.secret_key
    if load_mailer(conn, secret_key) is None:
        return None
    if not site_of(get_string_setting(conn, "base_url", secret_key=secret_key)):
        return None
    token = read_session_token(request)
    return "ask" if token and not email_prompt_done(conn, hash_token(token)) else None
