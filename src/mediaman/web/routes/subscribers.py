"""Subscriber management API endpoints (admin only). There is no separate page; subscribers are
managed from the Settings page.
"""

from __future__ import annotations

import logging
import re
import secrets
import sqlite3
import threading
from typing import cast

import requests
from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from mediaman.core.audit import security_event, security_event_or_raise
from mediaman.core.format import mask_email
from mediaman.core.time import now_iso
from mediaman.crypto import validate_unsubscribe_token
from mediaman.db import get_db, open_thread_connection
from mediaman.services.infra import SafeHTTPError, get_string_setting
from mediaman.services.mail.choices import apply_choices, user_choices, weekly_recipients
from mediaman.services.mail.newsletter import NewsletterConfigError
from mediaman.services.mail.provider import load_mailer
from mediaman.services.rate_limit import RateLimiter, get_client_ip
from mediaman.services.rate_limit.instances import (
    NEWSLETTER_LIMITER as _NEWSLETTER_LIMITER,
)
from mediaman.services.rate_limit.instances import (
    SUBSCRIBER_WRITE_LIMITER as _SUBSCRIBER_WRITE_LIMITER,
)
from mediaman.web.auth._password_hash_helpers import _sanitise_log_field
from mediaman.web.auth.middleware import get_current_admin
from mediaman.web.repository.subscribers import (
    AddSubscriberOutcome,
    deactivate_subscriber,
    delete_subscriber,
    find_subscriber_by_id,
    find_subscriber_status_by_email,
    find_user_by_email,
    list_subscribers,
    list_turned_off_users,
    try_add_subscriber,
)
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes._ids import RowId
from mediaman.web.routes.users.rate_limits import too_many


class _SendNewsletterBody(BaseModel):
    recipients: list[str] = []


logger = logging.getLogger(__name__)

router = APIRouter()

#: Uniform confirmation message returned for both the "present and active",
#: "already inactive", and "not found" cases, so the endpoint cannot be used
#: as a subscriber-membership oracle.
_UNSUB_CONFIRMATION_MSG = "If that address was subscribed, it has now been removed."
_UNSUB_ALREADY_MSG = "This address is already unsubscribed."

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

# Rate-limiter is process-scoped: per-IP attempt counters must persist across
# requests in the same worker to enforce the unsubscribe rate window correctly.
_UNSUB_LIMITER = RateLimiter(max_attempts=20, window_seconds=60)


def _validate_email(email: str) -> bool:
    return bool(_EMAIL_RE.match(email.strip()))


def _resolve_newsletter_recipients(
    conn: sqlite3.Connection, raw_recipients: list[str]
) -> tuple[list[str], int]:
    """Resolve the requested recipient list to deliverable addresses.

    The raw list is normalised, intersected with who gets the weekly email (users who have it
    on, and guests) so the endpoint can only mail an opted-in address, then filtered for CRLF injection and email format.
    Returns (recipients, rejected); rejected counts candidates that passed the intersection
    but failed that check, and feeds the newsletter.sent audit detail.
    """
    requested = {str(r).lower().strip() for r in raw_recipients if isinstance(r, str)}
    if not requested:
        return [], 0

    allowed_emails = [r.address for r in weekly_recipients(conn) if r.address.lower() in requested]

    recipients: list[str] = []
    rejected = 0
    for candidate in allowed_emails:
        if "\r" in candidate or "\n" in candidate:
            rejected += 1
            continue
        if not _validate_email(candidate):
            rejected += 1
            continue
        recipients.append(candidate)
    return recipients, rejected


@router.get("/api/subscribers")
def api_list_subscribers(username: str = Depends(get_current_admin)) -> JSONResponse:
    """The guest subscribers, with who the weekly email goes to and the users who turned it off."""
    conn = get_db()
    subs = list_subscribers(conn)
    return JSONResponse(
        {
            "recipients": [
                {"email": r.address, "username": r.username} for r in weekly_recipients(conn)
            ],
            "turned_off": [
                {"username": name, "email": address}
                for name, address in list_turned_off_users(conn)
            ],
            "subscribers": [
                {
                    "id": s.id,
                    "email": s.email,
                    "active": s.active,
                    "created_at": s.created_at,
                }
                for s in subs
            ],
        }
    )


@router.post("/api/subscribers")
def api_add_subscriber(
    request: Request,
    email: str = Form(default=""),
    username: str = Depends(get_current_admin),
) -> JSONResponse:
    """Add a new subscriber. The SELECT-then-INSERT race is closed in the repository's
    try_add_subscriber (BEGIN IMMEDIATE plus unique-index fallback); the route only maps
    outcomes to HTTP responses.
    """
    reserved = _SUBSCRIBER_WRITE_LIMITER.reserve(username)
    if reserved is None:
        logger.warning("subscriber.add_throttled user=%s", _sanitise_log_field(username))
        return too_many(_SUBSCRIBER_WRITE_LIMITER, username)
    email = email.strip().lower()
    if not _validate_email(email):
        _SUBSCRIBER_WRITE_LIMITER.release(username, reserved)
        return respond_err("invalid_email", status=422, message="Invalid email address")

    conn = get_db()
    if find_user_by_email(conn, email) is not None:
        _SUBSCRIBER_WRITE_LIMITER.release(username, reserved)
        return respond_err(
            "is_user",
            status=409,
            message="That address belongs to a user, who already gets it unless they turned it off.",
        )
    now = now_iso()
    try:
        outcome = try_add_subscriber(conn, email=email, now=now)
    except sqlite3.Error:
        logger.exception("subscriber.add failed user=%s", _sanitise_log_field(username))
        return respond_err("internal_error", status=500, message="Couldn’t add subscriber.")

    if outcome is not AddSubscriberOutcome.ADDED:
        _SUBSCRIBER_WRITE_LIMITER.release(username, reserved)
    if outcome is AddSubscriberOutcome.ALREADY_SUBSCRIBED:
        return respond_err("already_subscribed", status=409, message="Email already subscribed")
    if outcome is AddSubscriberOutcome.OPTED_OUT:
        return respond_err(
            "opted_out",
            status=409,
            message="This address has unsubscribed.",
        )

    logger.info("Subscriber added: %s by %s", mask_email(email), _sanitise_log_field(username))
    security_event(
        conn,
        event="subscriber.added",
        actor=username,
        ip=get_client_ip(request),
        detail={"email": email},
    )
    return respond_ok({"email": email}, status=201)


@router.delete("/api/subscribers/{subscriber_id}")
def api_remove_subscriber(
    request: Request,
    subscriber_id: RowId,
    username: str = Depends(get_current_admin),
) -> JSONResponse:
    reserved = _SUBSCRIBER_WRITE_LIMITER.reserve(username)
    if reserved is None:
        logger.warning("subscriber.remove_throttled user=%s", _sanitise_log_field(username))
        return too_many(_SUBSCRIBER_WRITE_LIMITER, username)
    conn = get_db()
    email = find_subscriber_by_id(conn, subscriber_id)
    if email is None:
        _SUBSCRIBER_WRITE_LIMITER.release(username, reserved)
        return respond_err("not_found", status=404, message="Subscriber not found")

    with conn:
        delete_subscriber(conn, subscriber_id)
        security_event_or_raise(
            conn,
            event="subscriber.removed",
            actor=username,
            ip=get_client_ip(request),
            detail={"id": subscriber_id, "email": email},
        )

    logger.info("Subscriber removed: %s by %s", mask_email(email), _sanitise_log_field(username))
    return respond_ok()


def _setup_fault(conn: sqlite3.Connection, secret_key: str) -> tuple[str, str] | None:
    """(code, message) naming everything a send is waiting for in settings, or None.

    The newsletter panel words the same needs the same way, so what it says before a send
    and what the answer says after one agree.
    """
    base_url = get_string_setting(conn, "base_url", secret_key=secret_key)
    needs = []
    mail_missing = load_mailer(conn, secret_key) is None
    if mail_missing:
        needs.append("set up Email under Integrations")
    if not base_url:
        needs.append("set Base URL under General & Schedule")
    elif not base_url.lower().startswith(("http://", "https://")):
        needs.append("make Base URL start with http:// or https://")
    if not needs:
        return None
    text = " and ".join(needs)
    if mail_missing:
        code = "mail_not_configured"
    else:
        code = "base_url_missing" if not base_url else "base_url_invalid"
    return code, f"{text[0].upper()}{text[1:]} first"


_SEND_FAILED: dict[str, object] = {
    "ok": False,
    "error": "send_failed",
    "message": "Couldn’t send the newsletter. Try again.",
}

# Mediaman runs one worker process, so the send under way and the outcomes of the last few
# live here, by send id; all are read and written under the lock so a status read never sees
# them torn.
_send_lock = threading.Lock()
_send_thread: threading.Thread | None = None
_send_id: str | None = None
_send_results: dict[str, dict[str, object]] = {}
# A page that polls every second or two finds its send long before this many newer ones start.
_KEPT_RESULTS = 8


def _send_outcome(
    conn: sqlite3.Connection,
    secret_key: str,
    recipients: list[str],
    rejected: int,
    admin: str,
    ip: str,
    reserved: float,
) -> dict[str, object]:
    """Send the newsletter and say how it went, in the envelope the status read returns."""
    from mediaman.services.mail.newsletter import send_newsletter

    try:
        result = send_newsletter(
            conn=conn, secret_key=secret_key, recipients=recipients, mark_notified=False
        )
    except NewsletterConfigError:
        _NEWSLETTER_LIMITER.release(admin, reserved)
        fault = _setup_fault(conn, secret_key)
        if fault is None:
            logger.exception("Manual newsletter send failed")
            return _SEND_FAILED
        return {"ok": False, "error": fault[0], "message": fault[1]}
    except (SafeHTTPError, requests.RequestException, ValueError, sqlite3.Error):
        logger.exception("Manual newsletter send failed")
        return _SEND_FAILED

    if not result.configured:
        _NEWSLETTER_LIMITER.release(admin, reserved)
        code, message = _setup_fault(conn, secret_key) or (
            "mail_not_configured",
            "Set up Email first",
        )
        return {"ok": False, "error": code, "message": message}
    if result.attempted == 0:
        return {"ok": True, "sent_to": 0, "message": "Nothing to send right now"}
    if result.sent == 0:
        logger.error("Manual newsletter send failed for all %d recipients", result.attempted)
        return _SEND_FAILED

    logger.info(
        "Manual newsletter sent to %d of %d recipients by %s (rejected=%d)",
        result.sent,
        result.attempted,
        _sanitise_log_field(admin),
        rejected,
    )
    security_event(
        conn,
        event="newsletter.sent",
        actor=admin,
        ip=ip,
        detail={"sent_to": result.sent, "rejected": rejected},
    )
    outcome: dict[str, object] = {"ok": True, "sent_to": result.sent}
    if result.sent < result.attempted:
        outcome["failed"] = result.attempted - result.sent
    return outcome


def _run_send(
    db_path: str,
    secret_key: str,
    recipients: list[str],
    rejected: int,
    admin: str,
    ip: str,
    reserved: float,
    send_id: str,
) -> None:
    """Run one send on its own thread and connection, and keep its outcome for the status read."""
    outcome = _SEND_FAILED
    try:
        conn = open_thread_connection(db_path)
        try:
            outcome = _send_outcome(conn, secret_key, recipients, rejected, admin, ip, reserved)
        finally:
            conn.close()
    except (
        Exception
    ):  # rationale: background job runner; the page must hear an answer whatever went wrong.
        logger.exception("Manual newsletter send failed")
    finally:
        with _send_lock:
            _send_results[send_id] = outcome
            while len(_send_results) > _KEPT_RESULTS:
                del _send_results[next(iter(_send_results))]


@router.post("/api/newsletter/send")
def api_send_newsletter(
    request: Request,
    body: _SendNewsletterBody,
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Start a send in the background and answer at once; the page follows it through
    GET /api/newsletter/send/status. A press while a send runs is refused.
    """
    global _send_thread, _send_id
    conn = get_db()

    if not body.recipients:
        return respond_err("no_recipients", status=400, message="No recipients selected")

    config = request.app.state.config

    recipients, rejected = _resolve_newsletter_recipients(conn, body.recipients)

    if not recipients:
        logger.warning(
            "newsletter.send_no_valid_recipients user=%s rejected=%d",
            _sanitise_log_field(admin),
            rejected,
        )
        return respond_err(
            "no_valid_recipients", status=400, message="No matching active subscribers"
        )

    with _send_lock:
        if _send_thread is not None and _send_thread.is_alive():
            return respond_err(
                "send_running",
                status=409,
                message="A newsletter is already being sent. Wait for it to finish.",
            )

        reserved = _NEWSLETTER_LIMITER.reserve(admin)
        if reserved is None:
            logger.warning("newsletter.send_throttled user=%s", _sanitise_log_field(admin))
            return too_many(_NEWSLETTER_LIMITER, admin, "Too many sends.")

        fault = _setup_fault(conn, config.secret_key)
        if fault is not None:
            _NEWSLETTER_LIMITER.release(admin, reserved)
            return respond_err(fault[0], status=400, message=fault[1])

        ip = get_client_ip(request)
        # In History from the start: a restart mid-send never leaves it blank to be sent again.
        security_event(
            conn,
            event="newsletter.started",
            actor=admin,
            ip=ip,
            detail={"recipients": len(recipients)},
        )
        _send_id = started_id = secrets.token_urlsafe(12)
        # Not a daemon, as the request's worker thread is: a graceful shutdown waits for the send.
        _send_thread = threading.Thread(
            target=_run_send,
            args=(
                request.app.state.db_path,
                config.secret_key,
                recipients,
                rejected,
                admin,
                ip,
                reserved,
                _send_id,
            ),
            name="newsletter-send",
            daemon=False,
        )
        _send_thread.start()
    return respond_ok({"status": "started", "send_id": started_id}, status=202)


@router.get("/api/newsletter/send/status")
def api_send_newsletter_status(
    admin: str = Depends(get_current_admin), send_id: str | None = None
) -> JSONResponse:
    """Whether a send is under way, and once it is over, how it went.

    With ``send_id``, the send the start answer named; without, the latest one.
    """
    with _send_lock:
        wanted = _send_id if send_id is None else send_id
        if wanted == _send_id and _send_thread is not None and _send_thread.is_alive():
            return JSONResponse({"status": "running"})
        result = _send_results.get(wanted) if wanted is not None else None
        if result is not None:
            return JSONResponse({"status": "done", "result": result})
    return JSONResponse({"status": "idle"})


def _render_result(
    request: Request, message: str, *, success: bool, status_code: int = 200
) -> HTMLResponse:
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(
        request,
        "subscribers/unsubscribe_result.html",
        {"message": message, "success": success, "limited": status_code == 429},
        status_code=status_code,
        headers={"Retry-After": "60"} if status_code == 429 else None,
    )


def _generic_invalid_response(request: Request) -> HTMLResponse:
    return _render_result(request, "This unsubscribe link is no longer valid.", success=False)


@router.get("/unsubscribe", response_class=HTMLResponse)
def unsubscribe_page(request: Request, token: str = "") -> HTMLResponse:
    """Show the unsubscribe confirmation page. Accepts token= only; the email address is
    derived from the validated token payload.
    """
    config = request.app.state.config

    if not _UNSUB_LIMITER.check(get_client_ip(request)):
        return _render_result(
            request, "Too many requests. Try again later.", success=False, status_code=429
        )

    if not token or len(token) > 4096:
        return _generic_invalid_response(request)

    payload = validate_unsubscribe_token(token, config.secret_key)
    if payload is None:
        return _generic_invalid_response(request)

    email_from_token = payload.get("email", "").lower()
    if not email_from_token:
        return _generic_invalid_response(request)

    conn = get_db()
    owner = find_user_by_email(conn, email_from_token)
    choices = user_choices(conn, owner) if owner is not None else None
    sub_status = find_subscriber_status_by_email(conn, email_from_token)
    # Anything still sending to this address counts, as the POST turns off both.
    still_on = (choices is not None and choices["weekly"]) or (
        sub_status is not None and sub_status[1]
    )
    # An unknown address gets the same page, so the link is no oracle for who is listed.
    if not still_on:
        return _render_result(request, _UNSUB_ALREADY_MSG, success=True)

    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(
        request,
        "subscribers/unsubscribe_confirm.html",
        {"email": email_from_token, "token": token},
    )


@router.post("/unsubscribe", response_class=HTMLResponse)
def unsubscribe_confirm(
    request: Request,
    token: str = Form(default=""),
    one_click: str = Form(default="", alias="List-Unsubscribe"),
    query_token: str = Query(default="", alias="token"),
) -> HTMLResponse:
    """Process the unsubscribe after confirmation. CSRF-exempt: the route is
    HMAC-token-authenticated (the token rides in the form body) and submitted from email
    clients whose Origin is whichever webmail host the recipient uses.

    A mail client's one-click unsubscribe posts ``List-Unsubscribe=One-Click`` to the link in
    the header, where the token is in the query string, so only then is the query token read.
    """
    config = request.app.state.config
    if not token and one_click == "One-Click":
        token = query_token

    if not _UNSUB_LIMITER.check(get_client_ip(request)):
        return _render_result(
            request, "Too many requests. Try again later.", success=False, status_code=429
        )

    if not token or len(token) > 4096:
        return _generic_invalid_response(request)

    payload = validate_unsubscribe_token(token, config.secret_key)
    if payload is None:
        return _generic_invalid_response(request)

    email_from_token = payload.get("email", "").lower()
    if not email_from_token:
        return _generic_invalid_response(request)

    conn = get_db()
    owner = find_user_by_email(conn, email_from_token)
    sub_status = find_subscriber_status_by_email(conn, email_from_token)

    if owner is not None:
        # A user's weekly email follows their own choice, so it is that which goes off.
        with conn:
            apply_choices(conn, owner, weekly=False)
            if sub_status is not None and sub_status[1]:
                deactivate_subscriber(conn, sub_status[0])
            security_event_or_raise(
                conn,
                event="subscriber.opted_out",
                actor=email_from_token,
                ip=get_client_ip(request),
                detail={"user": owner},
            )
        logger.info("Unsubscribed via link: %s", mask_email(email_from_token))
        return _render_result(request, _UNSUB_CONFIRMATION_MSG, success=True)

    if sub_status is None:
        logger.info("Unsubscribe link used for unknown email: %s", mask_email(email_from_token))
        return _render_result(
            request,
            _UNSUB_CONFIRMATION_MSG,
            success=True,
        )

    sub_id, is_active = sub_status
    if is_active:
        with conn:
            deactivate_subscriber(conn, sub_id)
            security_event_or_raise(
                conn,
                event="subscriber.opted_out",
                actor=email_from_token,
                ip=get_client_ip(request),
                detail={"id": sub_id},
            )
        logger.info("Unsubscribed via link: %s", mask_email(email_from_token))

    return _render_result(
        request,
        _UNSUB_CONFIRMATION_MSG,
        success=True,
    )
