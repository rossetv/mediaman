"""First-time setup: the page, what it may offer, the setup code and the first account.

The routes check who may use them themselves: with no users yet, the guards in
`mediaman.domain.setup.guard` and the setup code decide; once an account exists, only an
admin reaches any step, and the account step answers 409 for ever.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from typing import Annotated, cast

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth._password_hash_helpers import (
    BCRYPT_ROUNDS,
    _prepare_bcrypt_input,
    _sanitise_log_field,
)
from mediaman.domain.auth.middleware import (
    LANDING_PATH,
    get_current_admin,
    get_optional_user_from_token,
    resolve_admin_page_session,
)
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.auth.password_policy import password_issues
from mediaman.domain.auth.reauth import grant_recent_reauth, has_recent_reauth
from mediaman.domain.auth.session_store import create_session, keep_signed_in, remembered_until
from mediaman.domain.setup import code, guard, state
from mediaman.domain.setup.guard import Refusal
from mediaman.domain.setup.progress import read_progress
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip, peer_is_trusted, trusted_proxies
from mediaman.shared.audit import security_event_or_raise
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_iso
from mediaman.web.cookies import is_request_secure, read_session_token, set_session_cookie
from mediaman.web.models._common import _MAX_PASSWORD_LEN
from mediaman.web.repository.settings import write_settings
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes import setup_import, setup_libraries
from mediaman.web.routes.setup_plex import _reauth_required
from mediaman.web.routes.users.passwords import rules_of

logger = logging.getLogger(__name__)

router = APIRouter()
router.include_router(setup_import.router)
router.include_router(setup_libraries.router)

#: Every step of the page, in order. ``source``, bringing a library in, is not counted by
#: ``read_progress``, so an install set up before it was offered has nothing new left to do.
PAGE_STEPS = (
    "welcome",
    "account",
    "plex",
    "libraries",
    "source",
    "apps",
    "email",
    "address",
    "done",
)
#: The steps that make the first account, open only while there are no users.
_FIRST_STEPS = ("welcome", "account")
#: Long enough for the whole setup, so its saves of addresses and keys ask for no password.
SETUP_REAUTH_SECONDS = 1800

_REFUSAL_STATUS: dict[Refusal, int] = {
    "taken": 409,
    "host": 403,
    "away": 403,
    "closed": 403,
    "spent": 403,
}
_HOST_MESSAGE = (
    "Open mediaman by its IP address to set it up, or add the name you use to "
    "MEDIAMAN_ALLOWED_HOSTS and restart it."
)

_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
#: Held while setup is finished, so that of two presses one does it and the other finds it done.
_finish_lock = threading.Lock()


class _CodeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Annotated[str, Field(max_length=32)]


class _AccountBody(_CodeBody):
    username: Annotated[str, Field(max_length=64)]
    password: Annotated[str, Field(max_length=_MAX_PASSWORD_LEN)]
    remember: bool = False


class _NoBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _cookie_kept(request: Request) -> bool:
    """Whether the browser will keep the session cookie: one marked Secure is dropped over
    plain http from any host but localhost.
    """
    if not is_request_secure(request) or request.url.scheme == "https":
        return True
    peer = request.client.host if request.client else None
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if proto == "https" and peer_is_trusted(peer, trusted_proxies()):
        return True
    return (request.url.hostname or "") in _LOCAL_HOSTS


def _signed_in_admin(request: Request, conn: sqlite3.Connection) -> str | None:
    username = get_optional_user_from_token(read_session_token(request), request=request)
    if username is None or get_user_role(conn, username) != "admin":
        return None
    return username


def _refused(why: Refusal) -> Response:
    message = _HOST_MESSAGE if why == "host" else None
    return respond_err(why, status=_REFUSAL_STATUS[why], message=message)


def _checked_code(request: Request, typed: str) -> Response | None:
    """None when *typed* is the live code, otherwise the answer that says why not."""
    address = get_client_ip(request, quiet=True)
    result = code.check(typed, address)
    if result == "ok":
        return None
    if result == "spent":
        return _refused("spent")
    if result == "slow":
        return respond_err("too_many_tries", status=429, retry_after=code.retry_after(address))
    return respond_err("wrong_code", status=400, tries_left=code.tries_left(address))


def _create_first_admin(conn: sqlite3.Connection, username: str, password: str, ip: str) -> bool:
    """Make *username* the first account, an admin, with its audit row; False if one exists.

    The check that nobody has an account and the insert share one ``BEGIN IMMEDIATE``, so of two
    sent at once only the first wins. The hash is made before the write lock is taken.
    """
    password_hash = bcrypt.hashpw(
        _prepare_bcrypt_input(password), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)
    ).decode()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if guard.has_users(conn):
            return False
        conn.execute(
            "INSERT INTO admin_users "
            "(username, password_hash, created_at, must_change_password, role) "
            "VALUES (?, ?, ?, 0, 'admin')",
            (username, password_hash, now_iso()),
        )
        security_event_or_raise(
            conn,
            event="user.created",
            actor=username,
            ip=ip,
            detail={"new_username": username, "role": "admin", "via": "setup"},
        )
    return True


@router.get("/api/setup/state")
def setup_state(request: Request) -> Response:
    """What the setup page may offer whoever asks.

    ``refused`` says why an account cannot be made from here now (``taken``, ``away``,
    ``closed``, ``spent``), or is null when it can; opened by a name not allowed, the answer
    is a 403 ``host`` refusal instead. An admin is also told what each part of setup has, and
    ``source``, how the library question was answered (``arr``, ``plex``, ``plex_pending``,
    ``empty`` or null).
    """
    conn = get_db()
    why = guard.refusal(conn, request)
    if why == "host":
        return _refused(why)
    if why is None:
        code.remind()
    data: dict[str, object] = {
        "has_users": guard.has_users(conn),
        "refused": why,
        "cookie_kept": _cookie_kept(request),
        "admin": False,
    }
    username = _signed_in_admin(request, conn)
    if username is not None:
        source = get_string_setting(conn, setup_import.SOURCE_KEY) or None
        data.update(state.read_state(conn, username, source))
        data["admin"], data["source"] = True, source
    return respond_ok(data)


@router.post("/api/setup/code")
def setup_code(request: Request, body: _CodeBody) -> Response:
    """Check the setup code typed on the welcome step; the account step checks it again."""
    why = guard.refusal(get_db(), request)
    if why is not None:
        return _refused(why)
    return _checked_code(request, body.code) or respond_ok()


@router.post("/api/setup/account")
def setup_account(request: Request, body: _AccountBody) -> Response:
    """Make the first account, an admin, and sign it in.

    Every guard and the code are checked again here: this is the check that counts.
    """
    conn = get_db()
    why = guard.refusal(conn, request)
    if why is not None:
        return _refused(why)
    wrong = _checked_code(request, body.code)
    if wrong is not None:
        return wrong

    username = body.username.strip()
    if len(username) < 3 or not username.isprintable():
        return respond_err(
            "invalid_username",
            status=400,
            message="Username must be between 3 and 64 characters",
            field="username",
        )
    issues = password_issues(body.password, username=username)
    if issues:
        return respond_err(
            "weak_password",
            status=400,
            message="Password does not meet the strength policy",
            issues=issues,
            field="password",
            rules=rules_of(issues),
        )

    client_ip = get_client_ip(request)
    try:
        made = _create_first_admin(conn, username, body.password, client_ip)
    except sqlite3.Error:
        logger.exception("setup.account failed user=%s", _sanitise_log_field(username))
        return respond_err(
            "internal_error", status=500, message="Couldn’t make the account. Try again."
        )
    if not made:
        return _refused("taken")
    code.kill()
    logger.info("setup.admin_created user=%s ip=%s", _sanitise_log_field(username), client_ip)

    remember = body.remember and keep_signed_in(conn) != "off"
    token = create_session(
        conn,
        username,
        user_agent=request.headers.get("user-agent", ""),
        client_ip=client_ip,
        remember=remember,
    )
    grant_recent_reauth(conn, token, username, window_seconds=SETUP_REAUTH_SECONDS)
    response = respond_ok({"username": username})
    set_session_cookie(
        response, token, secure=is_request_secure(request), ends_at=remembered_until(conn, token)
    )
    return response


def _let_waiting_moves_go() -> None:
    """Stop any move still being checked or waiting to be applied, so its keys are let go."""
    with setup_import._jobs_lock:
        for job in setup_import._jobs.values():
            if job.kind == "arr" and job.state in ("running", "ready"):
                job.ask_to_stop()


def _read_plex_if_due(
    request: Request, conn: sqlite3.Connection, admin: str, session_token: str | None
) -> str | None:
    """Start reading Plex into the library where finishing setup calls for it: the job's id."""
    source = get_string_setting(conn, setup_import.SOURCE_KEY) or None
    if not state.reading_due(conn, source):
        _let_waiting_moves_go()
        return None
    ip = get_client_ip(request)
    try:
        return setup_import.start_reading(request.app, admin, session_token, ip)
    # rationale: Plex's client raises many types, and their text can hold the token.
    except Exception as exc:
        # Setup still finishes where the reading is noted as owed, as when Plex is off for now.
        if get_string_setting(conn, setup_import.SOURCE_KEY) != setup_import.PENDING:
            raise
        logger.warning("setup.reading_not_started error=%s", type(exc).__name__)
        return None


@router.post("/api/setup/finish")
def finish_setup(
    request: Request,
    body: _NoBody,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """End setup for good: ``job`` is the id of the reading of Plex this started, or null.

    What is owed is written before ``setup_finished``, so a failure or a restart between the
    two leaves setup unfinished and finishing again does the rest.
    """
    conn = get_db()
    if not has_recent_reauth(conn, session_token, admin):
        return _reauth_required()
    with _finish_lock:
        if read_progress(conn)["finished"]:
            return respond_ok({"job": None})
        job = _read_plex_if_due(request, conn, admin, session_token)
        write_settings(
            conn,
            body_dict={"setup_finished": True},
            allowed_keys=("setup_finished",),
            secret_key=request.app.state.config.secret_key,
            now=now_iso(),
            audit={
                "event": "settings.write",
                "actor": admin,
                "ip": get_client_ip(request),
                "detail": {"keys": ["setup_finished"], "via": "setup"},
            },
        )
    return respond_ok({"job": job})


def _render(request: Request, step: str, single: bool, status: int = 200) -> Response:
    templates = cast(Jinja2Templates, request.app.state.templates)
    from_watch = request.query_params.get("back") == "watch"
    return templates.TemplateResponse(
        request,
        "setup.html",
        {
            "step": step,
            "steps": PAGE_STEPS,
            "single": single,
            # After setup only the move from Sonarr and Radarr can still start.
            "move_only": read_progress(get_db())["finished"],
            # A step on its own goes back to the page that opened it.
            "back": ("/", "Watch") if from_watch else ("/settings/overview", "Overview"),
        },
        status_code=status,
    )


@router.get("/setup")
def setup_page(request: Request) -> Response:
    return _setup_step(request, None)


@router.get("/setup/{step}")
def setup_step_page(request: Request, step: str) -> Response:
    if step not in PAGE_STEPS:
        raise HTTPException(status_code=404)
    return _setup_step(request, step)


def _setup_step(request: Request, step: str | None) -> Response:
    """With no users, the first steps; then, for an admin only, the step asked for.

    ``/setup`` itself, and the first steps once an account exists, go to the first step neither
    done nor skipped, or to Watch once setup is finished. ``?single=1`` is one step on its own.
    """
    conn = get_db()
    if not guard.has_users(conn):
        if not guard.host_allowed(request):
            # The page holds nothing private; its script asks for the state, hears the
            # refusal and says how to open mediaman instead.
            return _render(request, "welcome", False, status=403)
        if step is None or step in _FIRST_STEPS:
            return _render(request, step or "welcome", False)
        return RedirectResponse("/setup", status_code=302)
    resolved = resolve_admin_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    if step is None or step in _FIRST_STEPS:
        progress = read_progress(conn)
        if progress["finished"]:
            return RedirectResponse(LANDING_PATH, status_code=302)
        target = progress["next"] or "done"
        # The library step is not in the progress, so it comes up here until it is answered.
        if PAGE_STEPS.index(target) > PAGE_STEPS.index("source") and not get_string_setting(
            conn, setup_import.SOURCE_KEY
        ):
            target = "source"
        return RedirectResponse(f"/setup/{target}", status_code=302)
    return _render(request, step, request.query_params.get("single") == "1")
