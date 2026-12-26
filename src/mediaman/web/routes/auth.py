from __future__ import annotations

import hashlib
import logging
import math
import sqlite3
from collections.abc import Callable
from functools import partial
from typing import Any, Literal, cast
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.responses import Response

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.known_device import known_device, set_known_device
from mediaman.domain.auth.login_lockout import code_key, lock_minutes
from mediaman.domain.auth.middleware import LANDING_PATH, get_optional_user_from_token
from mediaman.domain.auth.passkeys import PasskeyError, assert_options
from mediaman.domain.auth.passkeys import check as check_passkey
from mediaman.domain.auth.password_hash import (
    account_name,
    authenticate,
    get_password_hash,
    get_user_role,
    set_must_change_password,
    user_must_change_password,
)
from mediaman.domain.auth.password_policy import is_strong
from mediaman.domain.auth.reauth import (
    carry_passkey_ticket,
    grant_recent_reauth,
    read_passkey_ticket,
)
from mediaman.domain.auth.return_path import safe_return_path
from mediaman.domain.auth.second_step import (
    CodeCheck,
    Step,
    begin_step,
    end_step,
    read_step,
    use_code,
    verify_code,
)
from mediaman.domain.auth.session_store import (
    SessionEnded,
    create_session,
    destroy_session,
    keep_signed_in,
    remembered_until,
    validate_session,
)
from mediaman.domain.auth.sign_in_policy import (
    after_password,
    opens_at,
    passkey_site,
    proof_needed,
    still_holds,
)
from mediaman.domain.setup.progress import read_progress
from mediaman.domain.tv.cast.tickets import get_ticket_store
from mediaman.platform.db import get_db
from mediaman.platform.db.connection import write_transaction
from mediaman.platform.rate_limit import (
    RateLimiter,
    get_client_ip,
)
from mediaman.shared.audit import security_event
from mediaman.shared.time import now_utc
from mediaman.web.cookies import (
    clear_session_cookie,
    clear_step_cookie,
    is_request_secure,
    read_session_token,
    read_step_token,
    set_session_cookie,
    set_step_cookie,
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
# Passkeys, which cannot be guessed, have limits of their own, so that wrong passwords never
# stand in their way. A sign-in page asks for options as it opens, hence the larger one.
_passkey_options_limiter = RateLimiter(max_attempts=60, window_seconds=_LOGIN_RATE_WINDOW_SECONDS)
_passkey_limiter = RateLimiter(max_attempts=30, window_seconds=_LOGIN_RATE_WINDOW_SECONDS)

#: How long a session that still has a passkey to make lasts.
_ENROL_SECONDS = 3600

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
    again: str = Query(default=""),
    back: str = Query(default=""),
) -> Response:
    conn = get_db()
    if conn.execute("SELECT 1 FROM admin_users LIMIT 1").fetchone() is None:
        return RedirectResponse("/setup", status_code=302)
    # Back from the second step: what was started is dropped.
    step_token = read_step_token(request) if back else None
    if step_token:
        end_step(conn, step_token)
    # Whoever is signed in already goes on to the page they asked for. Not when the address
    # says why they are here: a page sends its person here when a call of its own is refused,
    # and sending them back to it would go round for ever.
    if not out and get_optional_user_from_token(read_session_token(request), request=request):
        return RedirectResponse(safe_return_path(next_page) or LANDING_PATH, status_code=302)
    response = _login_template(
        request,
        error=None,
        signed_out=out == "1",
        dropped=out == "safety",
        expired=out == "expired",
        again=bool(again),
    )
    if step_token:
        clear_step_cookie(response)
    return response


def _login_template(request: Request, **context: object) -> Response:
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(
        request,
        "login.html",
        {"keep_box": _offers_keep(), "passkeys": _offers_passkey(request), **context},
    )


def _offers_passkey(request: Request) -> bool:
    """Whether the page was opened at the address passkeys are made for."""
    try:
        site = passkey_site(get_db())
    except sqlite3.Error:
        logger.warning("login.web_address_unreadable", exc_info=True)
        return False
    return site is not None and request.url.hostname == site.rp_id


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
    response = _login_template(
        request,
        error=f"{reason} Try again in {minutes} minute{'' if minutes == 1 else 's'}.",
        wait=True,
        minutes=minutes,
        # Only the posted username comes back (the template escapes it); never the password.
        username=username,
        remember=remember,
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
    return _login_template(
        request,
        error="Invalid username or password.",
        # Only the posted username comes back (the template escapes it); never the password.
        username=typed,
        remember=remember,
    )


def _flag_weak_password(
    conn: sqlite3.Connection, username: str, password: str, client_ip: str
) -> None:
    """Flip the must-change-password flag when the plaintext fails the policy.

    The sign-in goes on, since the force-change page needs a session. The audit event is
    emitted only when the flag flips from 0 to 1, because the flag is sticky and would
    otherwise log one row per login.
    """
    if not is_strong(password, username=username):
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
    # Read before the check: a password replaced from here on ends the sign-in.
    password_hash = get_password_hash(conn, username)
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

    # Here, and not once signed in: only now is the password at hand to judge.
    _flag_weak_password(conn, username, password, client_ip)

    kind = after_password(conn, username)
    if kind == "open":
        return _sign_in(
            request,
            username,
            by="password",
            remember=remember,
            next_page=next_page,
            answer=_redirect,
            password_hash=password_hash,
        )
    previous = read_step_token(request)
    if previous:
        end_step(conn, previous)
    step = begin_step(
        conn, username, kind, remember=remember, next_path=safe_return_path(next_page) or ""
    )
    # Once stored, a step ends with its password; one replaced before that is asked about here.
    if get_password_hash(conn, username) != password_hash:
        end_step(conn, step)
        return _step_over()
    security_event(conn, event="login.second_step", actor=username, ip=client_ip)
    response = _redirect("/login/step")
    set_step_cookie(response, step)
    return response


def _redirect(target: str) -> Response:
    return RedirectResponse(target, status_code=302)


def _sign_in(
    request: Request,
    username: str,
    *,
    by: Literal["password", "code", "recovery", "passkey"],
    remember: bool,
    next_page: str,
    answer: Callable[[str], Response],
    passkey_id: int | None = None,
    password_hash: str | None = None,
) -> Response:
    """Make the session of a sign-in whose last proof was right: every way in ends here.

    *answer* builds the response that carries the cookie, given where the person goes.
    *password_hash* is what the password was checked against; a passkey sign-in has none.
    """
    conn = get_db()
    client_ip = get_client_ip(request)
    user_agent = request.headers.get("user-agent", "")
    stage = opens_at(conn, username, by_recovery=by == "recovery")

    replaced = read_session_token(request)
    replaced_user = replaced and validate_session(
        conn, replaced, user_agent=user_agent, client_ip=client_ip, request_supplied=True
    )
    # A passkey's touch outlives a password sign-in where a password is no proof. Read before
    # the old session ends, which takes the ticket with it.
    touched = None
    if by != "passkey" and proof_needed(conn, username) in ("passkey", "make"):
        touched = read_passkey_ticket(conn, replaced, username)

    make = partial(
        create_session,
        conn,
        username,
        user_agent=user_agent,
        client_ip=client_ip,
        remember=remember,
        stage=stage,
        ttl_seconds=_ENROL_SECONDS if stage == "enrol" else None,
        passkey_id=passkey_id,
    )
    same = replaced_user == username
    try:
        token = make(replaces=replaced if same else None)
    except SessionEnded:
        # Ended meanwhile: the sign-in stands on its own proof and takes nothing from it.
        same, replaced_user, touched = False, None, None
        token = make()
    # The role, the passkey or the password may have gone since the proof was judged.
    if not _still_holds(
        conn, username, by=by, stage=stage, passkey_id=passkey_id, password_hash=password_hash
    ):
        destroy_session(conn, token, ip=client_ip)
        return respond_err("step_over", status=409) if by == "passkey" else _step_over()
    # A proof just given is a fresh one, so a sensitive action needs no second prompt.
    grant_recent_reauth(conn, token, username, method="passkey" if by == "passkey" else "password")
    carry_passkey_ticket(conn, token, touched)
    # The cookie is replaced, whoever it was of; what the person had under way goes on.
    if replaced and replaced_user:
        if same:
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
            "by": by,
            "ua_hash": _ua_hash(user_agent),
            "force_rotation": user_must_change_password(conn, username),
            "remembered": remember,
        },
    )
    target = safe_return_path(next_page) or _landing(conn, username)
    if stage == "enrol":
        target = "/make-passkey?" + urlencode({"next": target})
    response = answer(target)
    set_session_cookie(
        response, token, secure=is_request_secure(), ends_at=remembered_until(conn, token)
    )
    # Only here, with the sign-in done: a refused attempt never sets or clears it.
    set_known_device(request, response, conn, username, token)
    if read_step_token(request):
        clear_step_cookie(response)
    return response


def _still_holds(
    conn: sqlite3.Connection,
    username: str,
    *,
    by: Literal["password", "code", "recovery", "passkey"],
    stage: str,
    passkey_id: int | None,
    password_hash: str | None,
) -> bool:
    """Whether what a session just stored was judged on still holds, as `still_holds` and the
    proof given say."""
    if not still_holds(conn, username, passkey_id=passkey_id):
        return False
    if by != "passkey" and get_password_hash(conn, username) != password_hash:
        return False
    if by in ("password", "code") and after_password(conn, username) not in ("open", by):
        return False
    return stage == "enrol" or opens_at(conn, username, by_recovery=by == "recovery") == "full"


# -- the second step ----------------------------------------------------------


def _step_over() -> Response:
    response = _redirect("/login?again=1")
    clear_step_cookie(response)
    return response


def _current_step(request: Request, conn: sqlite3.Connection) -> tuple[str, Step] | None:
    """The step the request's cookie names, with its token, while the account still asks for it.

    One the account has outgrown, by being made an admin or making a passkey, is ended.
    """
    token = read_step_token(request)
    step = read_step(conn, token) if token else None
    if token is None or step is None:
        return None
    if after_password(conn, step.username) != step.kind:
        end_step(conn, token)
        return None
    return token, step


def _step_page(
    request: Request,
    step: Step,
    *,
    recovery: bool,
    error: Literal["wrong", "locked"] | None = None,
    minutes: int | None = None,
) -> Response:
    templates = cast(Jinja2Templates, request.app.state.templates)
    kind = "recovery" if recovery else step.kind
    site = passkey_site(get_db())
    return templates.TemplateResponse(
        request,
        "login_step.html",
        {
            "site": site,
            "at_site": site is not None and request.url.hostname == site.rp_id,
            "next": step.next,
            "kind": kind,
            "two_step": kind == "recovery" and step.kind == "code",
            "error": error,
            "minutes": minutes,
        },
    )


@router.get("/login/step", response_class=HTMLResponse)
def step_page(request: Request, by: str = Query(default="")) -> Response:
    conn = get_db()
    current = _current_step(request, conn)
    if current is None:
        return _step_over()
    step = current[1]
    minutes = lock_minutes(conn, code_key(step.username))
    return _step_page(
        request,
        step,
        recovery=by == "recovery",
        error="locked" if minutes else None,
        minutes=minutes,
    )


def _refused_code(
    request: Request, step: Step, check: CodeCheck, *, recovery: bool, reason: str
) -> Response:
    client_ip = get_client_ip(request)
    locked = check.locked_minutes
    if locked:
        reason = "codes_locked"
    logger.info(
        "auth.login_failed user=%s ip=%s reason=%s",
        _sanitise_log_field(step.username),
        client_ip,
        reason,
    )
    security_event(
        get_db(),
        event="login.failed",
        actor=step.username,
        ip=client_ip,
        detail={"reason": reason},
    )
    response = _step_page(
        request,
        step,
        recovery=recovery,
        error="locked" if locked else "wrong",
        minutes=locked,
    )
    if locked:
        response.status_code = 429
        response.headers["Retry-After"] = str(locked * 60)
    return response


@router.post("/login/code", response_class=HTMLResponse)
def step_code(request: Request, code: str = Form(default="")) -> Response:
    conn = get_db()
    current = _current_step(request, conn)
    if current is None:
        return _step_over()
    token, step = current
    if step.kind != "code":
        return _redirect("/login/step")
    check = verify_code(conn, step.username, code, request.app.state.config.secret_key)
    if not check.ok:
        return _refused_code(request, step, check, recovery=False, reason="wrong_code")
    return _finish_step(request, token, step, by="code")


@router.post("/login/recovery", response_class=HTMLResponse)
def step_recovery(request: Request, code: str = Form(default="")) -> Response:
    conn = get_db()
    # A recovery code finishes a step of any kind, so the kind is not held against the account.
    token = read_step_token(request)
    step = read_step(conn, token) if token else None
    if token is None or step is None:
        return _step_over()
    check = use_code(conn, step.username, code)
    if not check.ok:
        return _refused_code(request, step, check, recovery=True, reason="wrong_recovery_code")
    return _finish_step(request, token, step, by="recovery")


def _finish_step(
    request: Request, token: str, step: Step, *, by: Literal["code", "recovery"]
) -> Response:
    conn = get_db()
    # Read while the step is stored: a replaced password ends it, so the claim below then fails
    # or this is the hash the step was begun with.
    password_hash = get_password_hash(conn, step.username)
    # Claimed before the session is made: two requests at once give one.
    if not end_step(conn, token):
        return _step_over()
    return _sign_in(
        request,
        step.username,
        by=by,
        remember=step.remember and keep_signed_in(conn) != "off",
        next_page=step.next,
        answer=_redirect,
        password_hash=password_hash,
    )


# -- passkeys -----------------------------------------------------------------


def _too_many(limiter: RateLimiter, client_ip: str) -> Response:
    response = respond_err("too_many_requests", status=429)
    response.headers["Retry-After"] = str(limiter.retry_after(client_ip))
    return response


@router.post("/api/auth/passkey/options")
def passkey_options(request: Request) -> Response:
    client_ip = get_client_ip(request)
    if not _passkey_options_limiter.check(client_ip):
        return _too_many(_passkey_options_limiter, client_ip)
    try:
        challenge_id, public_key = assert_options(get_db(), "sign_in")
    except PasskeyError:
        return respond_err("no_passkeys_here", status=409)
    return JSONResponse({"id": challenge_id, "publicKey": public_key})


@router.post("/login/step/passkey")
def step_passkey_options(request: Request) -> Response:
    client_ip = get_client_ip(request)
    if not _passkey_options_limiter.check(client_ip):
        return _too_many(_passkey_options_limiter, client_ip)
    conn = get_db()
    current = _current_step(request, conn)
    if current is None or current[1].kind != "passkey":
        return respond_err("step_over", status=409)
    token, step = current
    try:
        challenge_id, public_key = assert_options(
            conn, "sign_in", username=step.username, context=hash_token(token)
        )
    except PasskeyError:
        return respond_err("no_passkeys_here", status=409)
    return JSONResponse({"id": challenge_id, "publicKey": public_key})


class _PasskeySignIn(BaseModel):
    id: str = Field(max_length=200)
    credential: dict[str, Any]
    remember: bool = False
    next: str = Field(default="", max_length=2048)


def _claim_passkey_step(
    conn: sqlite3.Connection, step_hash: str, username: str
) -> tuple[bool, str] | None:
    """End *username*'s passkey step of *step_hash* and return its remember and next.

    None when it is over, used up or another person's. By the hash, because the step's cookie
    is not sent to ``/api``.
    """
    with write_transaction(conn):
        row = conn.execute(
            "DELETE FROM sign_in_steps WHERE token_hash = ? AND kind = 'passkey'"
            " AND expires_at > ? AND user_id = (SELECT id FROM admin_users WHERE username = ?)"
            " RETURNING remember, next",
            (step_hash, now_utc().isoformat(), username),
        ).fetchone()
    return None if row is None else (bool(row["remember"]), row["next"])


@router.post("/api/auth/passkey")
def passkey_sign_in(request: Request, body: _PasskeySignIn) -> Response:
    """Sign in with a passkey. The password's locks do not count here."""
    client_ip = get_client_ip(request)
    if not _passkey_limiter.check(client_ip):
        return _too_many(_passkey_limiter, client_ip)
    conn = get_db()
    try:
        checked = check_passkey(conn, "sign_in", challenge_id=body.id, credential=body.credential)
    except PasskeyError as exc:
        logger.info("auth.login_failed ip=%s reason=wrong_passkey cause=%s", client_ip, exc)
        security_event(conn, event="login.failed", ip=client_ip, detail={"reason": "wrong_passkey"})
        return respond_err("passkey_failed")
    remember, next_page = body.remember, body.next
    if checked.context is not None:
        claimed = _claim_passkey_step(conn, checked.context, checked.username)
        if claimed is None or after_password(conn, checked.username) != "passkey":
            return respond_err("step_over", status=409)
        remember, next_page = claimed
    return _sign_in(
        request,
        checked.username,
        by="passkey",
        remember=remember and keep_signed_in(conn) != "off",
        next_page=next_page,
        passkey_id=checked.passkey_id,
        answer=lambda target: JSONResponse({"ok": True, "next": target}),
    )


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
    secure = is_request_secure()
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
