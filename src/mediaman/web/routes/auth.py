from __future__ import annotations

import hashlib
import logging
import math
import sqlite3
from typing import cast

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.known_device import known_device, set_known_device
from mediaman.domain.auth.middleware import LANDING_PATH, get_optional_user_from_token
from mediaman.domain.auth.password_hash import (
    account_name,
    authenticate,
    get_user_role,
    set_must_change_password,
    user_must_change_password,
)
from mediaman.domain.auth.password_policy import is_strong
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.auth.return_path import safe_return_path
from mediaman.domain.auth.session_store import (
    create_session,
    destroy_session,
    keep_signed_in,
    remembered_until,
    validate_session,
)
from mediaman.domain.setup.progress import read_progress
from mediaman.domain.tv.cast.tickets import get_ticket_store
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import (
    RateLimiter,
    get_client_ip,
)
from mediaman.shared.audit import security_event
from mediaman.web.cookies import (
    clear_session_cookie,
    is_request_secure,
    read_session_token,
    set_session_cookie,
)
from mediaman.web.models._common import _MAX_USERNAME_LEN
from mediaman.web.repository import tv as tvs
from mediaman.web.responses import respond_err
from mediaman.web.routes.plex_link import carry_attempt
from mediaman.web.routes.tv import end_plays_of

logger = logging.getLogger(__name__)

router = APIRouter()
# Login bucket: 5 failures per 5 minutes per /24 IPv4 block (or /64 IPv6).
# CGNAT lumps ~250 customers behind a single /24, so a 60-second window
# would cap legitimate concurrent attempts at one per 12 seconds across
# the whole pool.  A 300-second window keeps the bucket large enough that
# real users with fat-finger typos still get through while a credential-
# stuffing burst from one network gets shut down within the first few
# tries.  Per-actor lockout (see mediaman.domain.auth.login_lockout)
# handles slow grinding distinct from this fast-burst defence.
#
# CAPTCHA-after-N-failures gate (out of scope here): a follow-up could
# layer a hCaptcha/Turnstile challenge once a bucket trips this limit so
# a legitimate user is never locked out for the full window.
_LOGIN_RATE_WINDOW_SECONDS = 300
_limiter = RateLimiter(max_attempts=5, window_seconds=_LOGIN_RATE_WINDOW_SECONDS)
# Good sign-ins, which the bucket above does not keep: each costs a password hash and a session.
_success_limiter = RateLimiter(max_attempts=60, window_seconds=_LOGIN_RATE_WINDOW_SECONDS)

# Audit-log usernames are stored verbatim in the ``actor`` column for
# operator-friendly grep, but the ``detail`` blob is rendered into the
# history page UI.  Cap attacker-controlled usernames in the audit detail
# at this many chars to bound the log-row size and prevent a megabyte-
# username from polluting the history page.
_AUDIT_USERNAME_LIMIT = _MAX_USERNAME_LEN

#: Why the history says a sign-in failed: the password was read and was wrong, or the name's
#: attempts were slowed and this one was refused before its password was read.
_WRONG_PASSWORD = "bad_credentials"
_SLOWED = "slowed_password_not_read"


def _ua_hash(user_agent: str) -> str:
    """Return a stable 16-hex SHA-256 prefix of user_agent, so the audit log can correlate
    sessions without storing the full UA string.
    """
    return hashlib.sha256((user_agent or "").encode("utf-8", errors="ignore")).hexdigest()[:16]


@router.get("/login", response_class=HTMLResponse)
def login_page(
    request: Request,
    out: str = Query(default=""),
    next_page: str = Query(default="", alias="next"),
) -> Response:
    if get_db().execute("SELECT 1 FROM admin_users LIMIT 1").fetchone() is None:
        return RedirectResponse("/setup", status_code=302)
    # Whoever is signed in already goes on to the page they asked for. Not when the address
    # says why they are here: a page sends its person here when a call of its own is refused,
    # and sending them back to it would go round for ever.
    if not out and get_optional_user_from_token(read_session_token(request), request=request):
        return RedirectResponse(safe_return_path(next_page) or LANDING_PATH, status_code=302)
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "error": None,
            "signed_out": out == "1",
            "dropped": out == "safety",
            "expired": out == "expired",
            "keep_box": _offers_keep(),
        },
    )


def _offers_keep() -> bool:
    """Whether the sign-in page shows Keep me signed in: not when the admin turned it off.

    A failed read of the setting shows the box, as the default does, rather than no sign-in page.
    """
    try:
        return keep_signed_in(get_db()) != "off"
    except sqlite3.Error:
        logger.warning("login.keep_setting_unreadable", exc_info=True)
        return True


def _render_rate_limited(
    request: Request, username: str, remember: bool, limiter: RateLimiter, reason: str
) -> Response:
    """Re-render the login form with how long to wait, said in a Retry-After header too."""
    wait = limiter.retry_after(get_client_ip(request))
    minutes = math.ceil(wait / 60)
    templates = cast(Jinja2Templates, request.app.state.templates)
    response: Response = templates.TemplateResponse(
        request,
        "login.html",
        {
            "error": f"{reason} Try again in {minutes} minute{'' if minutes == 1 else 's'}.",
            "wait": True,
            # Only the posted username comes back (the template escapes it); never the password.
            "username": username,
            "remember": remember,
            "keep_box": _offers_keep(),
        },
    )
    response.status_code = 429
    response.headers["Retry-After"] = str(wait)
    return response


def _handle_failed_login(
    conn: sqlite3.Connection,
    username: str,
    typed: str,
    remember: bool,
    client_ip: str,
    request: Request,
    reason: str,
) -> Response:
    """Audit a sign-in refused for *reason* under *username* and re-render the form with *typed*.

    The page is the same whatever the reason; only the history tells them apart.

    username is the account's own name when one matched, the typed text otherwise, so it is
    attacker-controlled here: sanitise it before it reaches the log message, the audit actor
    column and the audit detail blob (rendered in the history UI), so control bytes (log
    forging, ANSI escapes) and huge strings cannot land in every audit row.
    """
    safe_username = _sanitise_log_field(username, limit=_AUDIT_USERNAME_LIMIT)
    logger.info("auth.login_failed user=%s ip=%s reason=%s", safe_username, client_ip, reason)
    security_event(
        conn,
        event="login.failed",
        actor=safe_username,
        ip=client_ip,
        detail={"reason": reason},
    )
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "error": "Invalid username or password.",
            # Only the posted username comes back (the template escapes it); never the password.
            "username": typed,
            "remember": remember,
            "keep_box": _offers_keep(),
        },
    )


def _flag_weak_password(
    conn: sqlite3.Connection, username: str, password: str, client_ip: str
) -> bool:
    """Flip the must-change-password flag when the plaintext fails the policy; return whether
    it was weak.

    The session is still issued, since the force-change page needs it. The audit event is
    emitted only when the flag flips from 0 to 1, because the flag is sticky and would
    otherwise log one row per login.
    """
    weak_password = not is_strong(password, username=username)
    if weak_password:
        already_flagged = user_must_change_password(conn, username)
        # Read first: the flag unpairs them.
        paired = tvs.owned(conn, username)
        set_must_change_password(conn, username, True)
        end_plays_of(username, unpaired=paired)
        if not already_flagged:
            logger.info(
                "auth.weak_password_detected user=%s ip=%s — flagged for rotation",
                _sanitise_log_field(username),
                client_ip,
            )
            security_event(
                conn,
                event="password.weak_detected",
                actor=username,
                ip=client_ip,
            )
    return weak_password


def _landing(conn: sqlite3.Connection, username: str) -> str:
    """Where a sign-in with no page to go back to lands: an admin's unfinished setup, else Watch."""
    if get_user_role(conn, username) == "admin" and not read_progress(conn)["finished"]:
        return "/setup"
    return LANDING_PATH


@router.post("/login", response_class=HTMLResponse)
def login_submit(
    request: Request,
    username: str = Form(default=""),
    password: str = Form(default=""),
    remember_box: str = Form(default="", alias="remember"),
    next_page: str = Query(default="", alias="next"),
) -> Response:
    client_ip = get_client_ip(request)
    # A box left unticked is not posted at all.
    remember = bool(remember_box)
    # The name is looked up and shown again as UTF-8.
    username = username.encode("utf-8", "replace").decode()
    # Counted before the check, so that guesses sent at once cannot all slip under the limit;
    # a success takes back its own count only.
    attempt = _limiter.reserve(client_ip)
    if attempt is None:
        return _render_rate_limited(request, username, remember, _limiter, "Too many attempts.")
    # Before the check too, so that a refusal here says nothing about the password.
    success = _success_limiter.reserve(client_ip)
    if success is None:
        _limiter.release(client_ip, attempt)
        return _render_rate_limited(
            request, username, remember, _success_limiter, "Too many sign-ins from this network."
        )

    conn = get_db()
    typed = username
    # From here on the account's own name, so capital variants share its lock and session.
    username = account_name(conn, typed)
    # A box posted from a page left open before Keep me signed in was turned off counts for nothing.
    remember = remember and keep_signed_in(conn) != "off"
    device = known_device(request, conn, username)
    slowed: list[bool] = []
    if not authenticate(
        conn,
        username,
        password,
        client_ip=client_ip,
        device=device,
        on_slowed=lambda: slowed.append(True),
    ):
        _success_limiter.release(client_ip, success)
        reason = _SLOWED if slowed else _WRONG_PASSWORD
        return _handle_failed_login(conn, username, typed, remember, client_ip, request, reason)
    _limiter.release(client_ip, attempt)

    user_agent = request.headers.get("user-agent", "")
    weak_password = _flag_weak_password(conn, username, password, client_ip)

    replaced = read_session_token(request)
    replaced_user = replaced and validate_session(
        conn, replaced, user_agent=user_agent, client_ip=client_ip, request_supplied=True
    )

    token = create_session(
        conn,
        username,
        user_agent=user_agent,
        client_ip=client_ip,
        remember=remember,
    )
    # Typing the password just now is a fresh proof, so a sensitive action needs no second prompt.
    grant_recent_reauth(conn, token, username)
    # The cookie is replaced, whoever it was of; what the person had under way goes on.
    if replaced and replaced_user:
        if replaced_user == username:
            carry_attempt(replaced, token)
            get_ticket_store().move(hash_token(replaced), hash_token(token))
        destroy_session(conn, replaced, ip=client_ip)
    logger.info("auth.login_success user=%s ip=%s", _sanitise_log_field(username), client_ip)
    security_event(
        conn,
        event="login.success",
        actor=username,
        ip=client_ip,
        # ``ua_hash`` is a SHA-256 hash prefix so a long attacker-controlled
        # UA cannot pollute the audit row.
        detail={
            "ua_hash": _ua_hash(user_agent),
            "force_rotation": weak_password,
            "remembered": remember,
        },
    )
    target = safe_return_path(next_page) or _landing(conn, username)
    response = RedirectResponse(target, status_code=302)
    set_session_cookie(
        response, token, secure=is_request_secure(request), ends_at=remembered_until(conn, token)
    )
    # Only here, with the sign-in done: a refused attempt never sets or clears it.
    set_known_device(request, response, conn, username, token)
    return response


@router.post("/api/auth/logout")
def logout(request: Request) -> Response:
    """Log out the current session.

    Requires a valid session cookie, so a cross-origin POST without one gets a 401 and no
    Set-Cookie clear (closes forced-logout CSRF). The Origin middleware alone is not enough:
    some legacy webviews and programmatic clients omit Origin.
    """
    token = read_session_token(request)
    if not token:
        return respond_err("not_authenticated", status=401)
    conn = get_db()
    user_agent = request.headers.get("user-agent", "")
    client_ip = get_client_ip(request)
    username = validate_session(
        conn,
        token,
        user_agent=user_agent,
        client_ip=client_ip,
        request_supplied=True,
    )
    secure = is_request_secure(request)
    if username is None:
        # Stale / forged token — return 401 and clear the cookie so the
        # browser doesn't keep sending a known-bad token on every
        # subsequent request.  Unauthenticated CSRF still hits the
        # earlier branch (no token at all), so this only fires for the
        # legitimate "expired session" case.
        stale_response = respond_err("not_authenticated", status=401)
        clear_session_cookie(stale_response, secure=secure)
        return stale_response
    destroy_session(conn, token)
    logger.info("logout: session terminated for user=%s", _sanitise_log_field(username))
    security_event(
        conn,
        event="logout",
        actor=username,
        ip=client_ip,
    )
    redirect_response = RedirectResponse("/login?out=1", status_code=302)
    clear_session_cookie(redirect_response, secure=secure)
    return redirect_response
