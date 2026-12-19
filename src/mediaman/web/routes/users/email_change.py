"""A person's own email change by link: the link mailed to the new address, and the page it opens.

The page answers without a session: the signed link is what lets it in. Opening it changes
nothing, since mail scanners open links; the change is made by the form the page holds.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Literal, cast
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from mediaman.domain.auth.email_change import PendingChange, confirm_email_change, link_waiting
from mediaman.domain.mail.email_change import send_changed_notice, send_confirm_link
from mediaman.domain.mail.provider import load_mailer
from mediaman.domain.mail.sending import MailSender
from mediaman.platform.crypto import (
    EmailChangeTokenPayload,
    generate_email_change_token,
    validate_email_change_token,
)
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.shared.settings_reader import get_string_setting

logger = logging.getLogger(__name__)

router = APIRouter()

#: Per IP address: how often the link's page may be opened or its form sent.
_CONFIRM_LIMITER = RateLimiter(max_attempts=20, window_seconds=60)


def link_sender(conn: sqlite3.Connection, secret_key: str) -> tuple[MailSender, str] | None:
    """The mailer, and the site's address a link is made with: "" when that is not set, so no
    link could be opened. ``None`` when no mail is set up."""
    mailer = load_mailer(conn, secret_key)
    if mailer is None:
        return None
    site = get_string_setting(conn, "base_url", secret_key=secret_key).strip().rstrip("/")
    return mailer, site if site.lower().startswith(("http://", "https://")) else ""


def mail_link(
    background: BackgroundTasks,
    sender: tuple[MailSender, str],
    change: PendingChange,
    secret_key: str,
) -> None:
    """Mail the link for *change* after the answer has gone, and only to an address no other
    account holds; the token is made either way, so the two take the same time."""
    mailer, site = sender
    token = generate_email_change_token(
        user_id=change.user_id,
        new_email=change.email,
        current_email=change.current,
        nonce=change.nonce,
        secret_key=secret_key,
    )
    if change.free:
        url = f"{site}/email/confirm?token={quote(token, safe='')}"
        background.add_task(send_confirm_link, mailer, to=change.email, url=url, site=site)


_Page = Literal["ask", "changed", "taken", "gone", "limited"]


def _page(
    request: Request, state: _Page, *, email: str = "", token: str = "", status: int = 200
) -> HTMLResponse:
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(
        request,
        "email_confirm.html",
        {"state": state, "email": email, "token": token},
        status_code=status,
        headers={"Retry-After": "60"} if state == "limited" else None,
    )


def _open(request: Request, token: str) -> HTMLResponse | EmailChangeTokenPayload:
    """The link's payload, or the page that says why it cannot be used."""
    if not _CONFIRM_LIMITER.check(get_client_ip(request)):
        return _page(request, "limited", status=429)
    payload = validate_email_change_token(token, request.app.state.config.secret_key)
    return _page(request, "gone") if payload is None else payload


@router.get("/email/confirm", response_class=HTMLResponse)
def email_confirm_page(request: Request, token: str = "") -> HTMLResponse:
    """Ask to confirm the new address the link was made for."""
    link = _open(request, token)
    if isinstance(link, HTMLResponse):
        return link
    if not link_waiting(get_db(), link, request.app.state.config.secret_key):
        return _page(request, "gone")
    return _page(request, "ask", email=link["new"], token=token)


@router.post("/email/confirm", response_class=HTMLResponse)
def email_confirm(
    request: Request, background: BackgroundTasks, token: str = Form(default="")
) -> HTMLResponse:
    """Make the change the link was made for. CSRF-exempt: the signed token in the form is what
    authorises it, and the form may be sent from a page opened out of any mail client."""
    link = _open(request, token)
    if isinstance(link, HTMLResponse):
        return link
    config = request.app.state.config
    conn = get_db()
    result = confirm_email_change(conn, link, config.secret_key, audit_ip=get_client_ip(request))
    if result.outcome != "changed":
        logger.info("user.email_confirm outcome=%s", result.outcome)
        return _page(request, result.outcome, email=result.email)
    logger.info("user.email_updated by_link=true")
    sender = link_sender(conn, config.secret_key)
    if result.previous and sender is not None:
        mailer, site = sender
        background.add_task(
            send_changed_notice, mailer, to=result.previous, email=result.email, site=site
        )
    return _page(request, "changed", email=result.email)
