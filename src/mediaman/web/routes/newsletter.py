"""The newsletter: who gets it, what it would say and Send now for the Settings page (admin
only), and the page that stops it, or the mails about what a person asked for, opened from the
mail itself.
"""

from __future__ import annotations

import logging
import re
import secrets
import sqlite3
import threading
from collections.abc import Mapping
from typing import Literal, cast

import requests
from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.mail.choices import (
    ChoiceName,
    Choices,
    apply_choices,
    choices_at,
    weekly_recipients,
)
from mediaman.domain.mail.newsletter import NewsletterConfigError
from mediaman.domain.mail.newsletter.personal import Person
from mediaman.domain.mail.newsletter.preview import next_letter
from mediaman.domain.mail.newsletter.sent import read_last
from mediaman.domain.mail.provider import load_mailer
from mediaman.platform.crypto import (
    UnsubscribeKind,
    generate_turn_on_token,
    validate_turn_on_token,
    validate_unsubscribe_token,
)
from mediaman.platform.db import get_db, open_thread_connection
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.platform.rate_limit.instances import (
    NEWSLETTER_LIMITER as _NEWSLETTER_LIMITER,
)
from mediaman.shared.audit import security_event, security_event_or_raise
from mediaman.shared.format import mask_email
from mediaman.shared.settings_reader import get_string_setting
from mediaman.web.repository.newsletter import list_turned_off_users
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.users.rate_limits import too_many


class _SendNewsletterBody(BaseModel):
    recipients: list[str] = []


logger = logging.getLogger(__name__)

router = APIRouter()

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
    on) so the endpoint can only mail an opted-in address, then filtered for CRLF injection and
    email format.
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
    """Who the weekly email goes to, and the users who turned it off."""
    conn = get_db()
    return JSONResponse(
        {
            "recipients": [
                {"email": r.address, "username": r.username} for r in weekly_recipients(conn)
            ],
            "turned_off": [
                {"username": name, "email": address}
                for name, address in list_turned_off_users(conn)
            ],
        }
    )


@router.get("/api/newsletter/last")
def api_last_newsletter(admin: str = Depends(get_current_admin)) -> JSONResponse:
    """When the weekly email last went out and to how many, by hand or planned."""
    last = read_last(get_db())
    return JSONResponse({"last": last and {"at": last[0].isoformat(), "to": last[1]}})


@router.get("/api/newsletter/next")
def api_next_newsletter(request: Request, admin: str = Depends(get_current_admin)) -> JSONResponse:
    """The next weekly email as the admin asking would get it now; null when there is nothing
    new for them. It takes no name, so it can be nobody else's."""
    conn = get_db()
    row = conn.execute("SELECT id, email FROM admin_users WHERE username = ?", (admin,)).fetchone()
    person = Person(row["id"], admin, row["email"] or "")
    letter = next_letter(conn, person, request.app.state.config.secret_key)
    return JSONResponse({"letter": letter and {"subject": letter.subject, "html": letter.html}})


def _setup_fault(conn: sqlite3.Connection, secret_key: str) -> tuple[str, str] | None:
    """(code, message) naming everything a send is waiting for in settings, or None.

    The newsletter panel words the same needs the same way, so what it says before a send
    and what the answer says after one agree.
    """
    base_url = get_string_setting(conn, "base_url", secret_key=secret_key)
    needs = []
    mail_missing = load_mailer(conn, secret_key) is None
    if mail_missing:
        needs.append("set up the mail service")
    if not base_url:
        needs.append("set a Web address under Connections")
    elif not base_url.lower().startswith(("http://", "https://")):
        needs.append("make the Web address start with http:// or https://")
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
    from mediaman.domain.mail.newsletter import send_newsletter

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
            "Set up the mail service first",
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
            "no_valid_recipients",
            status=400,
            message="None of those addresses gets the weekly email",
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


_StopState = Literal["ask", "done", "on", "already", "unused", "old", "failed", "many"]
_STOP_STATUS: dict[_StopState, int] = {"failed": 503, "many": 429}

#: The switches a stop link turns off, by what it stops.
_STOPS: dict[UnsubscribeKind, tuple[ChoiceName, ...]] = {
    "weekly": ("weekly",),
    "asked": ("ready", "updates"),
}


def _stop_page(
    request: Request,
    state: _StopState,
    link: tuple[str, UnsubscribeKind] = ("", "weekly"),
    *,
    token: str = "",
    back: str = "",
    do: str = "",
) -> HTMLResponse:
    """The stop page in *state*, for the address and the mails of *link*. *back* is what a press
    that undoes the stop posts."""
    templates = cast(Jinja2Templates, request.app.state.templates)
    # A mail program that posts for the person then does not tell them that it worked.
    gone = state in ("old", "unused") and request.method == "POST"
    return templates.TemplateResponse(
        request,
        "subscribers/unsubscribe.html",
        {
            "state": state,
            "what": link[1],
            "email": link[0],
            "token": token,
            "back": back,
            "do": do,
        },
        status_code=410 if gone else _STOP_STATUS.get(state, 200),
        headers={"Retry-After": "60"} if state == "many" else None,
    )


def _open_stop_link(request: Request, token: str) -> HTMLResponse | tuple[str, UnsubscribeKind]:
    """The address of the link and what it stops, or the page that says why it cannot be used."""
    if not _UNSUB_LIMITER.check(get_client_ip(request)):
        return _stop_page(request, "many")
    if not token or len(token) > 4096:
        return _stop_page(request, "old")
    payload = validate_unsubscribe_token(token, request.app.state.config.secret_key)
    email = payload.get("email", "").lower() if payload is not None else ""
    if payload is None or not email:
        return _stop_page(request, "old")
    return email, payload.get("what", "weekly")


def _stop_page_now(
    request: Request, link: tuple[str, UnsubscribeKind], token: str, held: Mapping[str, Choices]
) -> HTMLResponse:
    """The stop page as things stand for *held*, the choices of the accounts at the address."""
    if not held:
        # They changed their address, or their account is gone: mails may well go to the new one.
        return _stop_page(request, "unused", link)
    if any(choices[name] for choices in held.values() for name in _STOPS[link[1]]):
        return _stop_page(request, "ask", link, token=token)
    # Off for long, perhaps by their own choice: turning them on is for the mail settings.
    return _stop_page(request, "already", link, token=token)


@router.get("/unsubscribe", response_class=HTMLResponse)
def unsubscribe_page(request: Request, token: str = "") -> HTMLResponse:
    """Ask before the mails of the link are stopped. Opening it changes nothing, since mail
    scanners open links. Accepts token= only; the address is derived from the validated token.
    """
    link = _open_stop_link(request, token)
    if isinstance(link, HTMLResponse):
        return link
    return _stop_page_now(request, link, token, choices_at(get_db(), link[0]))


@router.post("/unsubscribe", response_class=HTMLResponse)
def unsubscribe_confirm(
    request: Request,
    token: str = Form(default=""),
    do: str = Form(default="stop"),
    back: str = Form(default=""),
    one_click: str = Form(default="", alias="List-Unsubscribe"),
    query_token: str = Query(default="", alias="token"),
) -> HTMLResponse:
    """Stop the mails of the link, or with *do* "on" undo the stop whose answer gave *back*.
    CSRF-exempt: the route is HMAC-token-authenticated (the token rides in the form body) and
    submitted from email clients whose Origin is whichever webmail host the recipient uses.

    A mail client's one-click unsubscribe posts ``List-Unsubscribe=One-Click`` to the link in
    the header, where the token is in the query string, so only then is the query token read.
    """
    if one_click == "One-Click":
        token, do = token or query_token, "stop"
    link = _open_stop_link(request, token)
    if isinstance(link, HTMLResponse):
        return link
    email, what = link
    conn = get_db()
    on = do == "on"
    held = choices_at(conn, email)
    named = validate_turn_on_token(back, email, request.app.state.config.secret_key) if on else ()
    changed = [
        name
        for name in _STOPS[what]
        if held and (name in named if on else any(c[name] for c in held.values()))
    ]
    if not changed:
        return _stop_page_now(request, link, token, held)
    try:
        with conn:
            for username in held:
                apply_choices(conn, username, **dict.fromkeys(changed, on))
            security_event_or_raise(
                conn,
                event="subscriber.opted_in" if on else "subscriber.opted_out",
                actor=email,
                ip=get_client_ip(request),
                detail={
                    "user": ", ".join(held),
                    "mails": "the weekly mail" if what == "weekly" else "what they ask for",
                },
            )
    except sqlite3.Error:
        logger.exception("The mails of a stop link could not be changed")
        return _stop_page(request, "failed", link, token=token, back=back if on else "", do=do)
    logger.info("%s mails turned %s via link: %s", what, "on" if on else "off", mask_email(email))
    if on:
        return _stop_page(request, "on", link, token=token)
    undo = generate_turn_on_token(
        email=email, switches=changed, secret_key=request.app.state.config.secret_key
    )
    return _stop_page(request, "done", link, token=token, back=undo)
