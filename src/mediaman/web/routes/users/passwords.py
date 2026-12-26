from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import change_password, get_user_role
from mediaman.domain.auth.password_hash._change_password import (
    ChangeLock,
    change_lock,
    is_same_password,
)
from mediaman.domain.auth.reauth import carry_passkey_ticket, read_passkey_ticket
from mediaman.domain.auth.session_store import (
    SessionEnded,
    carried,
    create_session,
    destroy_session,
    list_sessions_for,
)
from mediaman.domain.auth.sign_in_policy import still_holds
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip
from mediaman.shared.audit import security_event
from mediaman.shared.time import now_utc, parse_iso_strict_utc
from mediaman.web.cookies import is_request_secure, read_session_token, set_session_cookie
from mediaman.web.models.users import ChangePasswordBody
from mediaman.web.repository import tv as tvs
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.plex_link import carry_attempt
from mediaman.web.routes.tv import end_plays_of
from mediaman.web.routes.users.rate_limits import (
    _PASSWORD_CHANGE_IP_LIMITER,
    _PASSWORD_CHANGE_LIMITER,
    _wait_text,
    too_many,
)

logger = logging.getLogger(__name__)

router = APIRouter()

#: How each issue of `password_issues` starts, and the name its rule goes by.
_RULES = (
    ("Password is required", "required"),
    ("Password is too long", "too_long"),
    ("Must be at least", "length"),
    ("Avoid repeating", "repeats"),
    ("Must not contain the username", "username"),
    ("This password is on the common-password list", "common"),
    ("Mix at least", "mix"),
    ("Avoid sequential", "sequence"),
)


def rules_of(issues: Iterable[str]) -> list[str]:
    """The name of the rule behind each of *issues*, in their order."""
    return [
        next((rule for start, rule in _RULES if issue.startswith(start)), "other")
        for issue in issues
    ]


def lock_words(lock: ChangeLock) -> str:
    when = "later" if lock.seconds_left is None else f"in {_wait_text(lock.seconds_left)}"
    return f"Too many wrong tries. Try again {when}."


def _others_signed_in(conn: sqlite3.Connection, username: str, token: str | None) -> int:
    now = now_utc()
    return sum(
        not session["current"]
        and (ends := parse_iso_strict_utc(session["expires_at"])) is not None
        and ends > now
        for session in list_sessions_for(conn, username, current_token=token)
    )


def signed_out_answer() -> JSONResponse:
    """The answer to a request whose session ended while it was served: sign in again."""
    return respond_err(
        "not_authenticated", status=401, message="Your session has ended. Sign in again."
    )


@router.post("/api/users/change-password")
def api_change_password(
    request: Request,
    body: ChangePasswordBody,
    username: str = Depends(get_current_user),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    """Change the current user's password. Per-actor (_PASSWORD_CHANGE_LIMITER) and per-IP
    (_PASSWORD_CHANGE_IP_LIMITER) throttles stop a stolen cookie being replayed unbounded
    from one network across user buckets; the reauth-namespace lockout in change_password is
    the bcrypt-grade defence behind them.
    """
    request_ip = get_client_ip(request)
    reserved = _PASSWORD_CHANGE_LIMITER.reserve(username)
    if reserved is None:
        logger.warning(
            "password.change_throttled actor=%s scope=actor", _sanitise_log_field(username)
        )
        return too_many(_PASSWORD_CHANGE_LIMITER, username)
    reserved_ip = _PASSWORD_CHANGE_IP_LIMITER.reserve(request_ip)
    if reserved_ip is None:
        logger.warning(
            "password.change_throttled actor=%s scope=ip ip=%s",
            _sanitise_log_field(username),
            request_ip,
        )
        return too_many(_PASSWORD_CHANGE_IP_LIMITER, request_ip)

    def refuse_input(error: str, message: str, **extra: object) -> JSONResponse:
        _PASSWORD_CHANGE_LIMITER.release(username, reserved)
        _PASSWORD_CHANGE_IP_LIMITER.release(request_ip, reserved_ip)
        return respond_err(error, status=400, message=message, **extra)

    old_password = body.old_password
    new_password = body.new_password

    if is_same_password(new_password, old_password):
        return refuse_input(
            "same_password",
            "New password must differ from the old password",
            field="new_password",
            rules=["same"],
        )

    from mediaman.domain.auth.password_policy import password_issues

    issues = password_issues(new_password, username=username)
    if issues:
        return refuse_input(
            "weak_password",
            "Password does not meet the strength policy",
            issues=issues,
            field="new_password",
            rules=rules_of(issues),
        )

    conn = get_db()
    client_ip = request_ip
    # Read first: the change ends them.
    signed_out = _others_signed_in(conn, username, session_token)
    # Before the session is read: a promotion made earlier than this has ended it.
    was_viewer = get_user_role(conn, username) == "viewer"
    kept = carried(conn, session_token)
    if kept is None:
        return signed_out_answer()
    ticket = read_passkey_ticket(conn, session_token, username)
    paired = tvs.owned(conn, username)
    unpaired = [tv.name for tv in paired]
    try:
        changed = change_password(
            conn,
            username,
            old_password,
            new_password,
            audit_actor=username,
            audit_ip=client_ip,
            audit_event="password.changed",
            session_token=session_token,
        )
    except SessionEnded:
        return signed_out_answer()
    if changed:
        end_plays_of(username, unpaired=paired)
        # Create a new session since the old ones were invalidated.
        new_token = create_session(
            conn,
            username,
            user_agent=request.headers.get("user-agent", ""),
            client_ip=client_ip,
            remember=kept.remember,
            ends_at=kept.ends_at,
            stage=kept.stage,
            passkey_id=kept.passkey_id,
        )
        if not still_holds(conn, username, passkey_id=kept.passkey_id, was_viewer=was_viewer):
            destroy_session(conn, new_token, ip=client_ip)
            return respond_ok(
                {
                    "message": "Password changed. Sign in again with your new password.",
                    "signed_out": signed_out,
                    "unpaired": unpaired,
                }
            )
        carry_passkey_ticket(conn, new_token, ticket)
        carry_attempt(session_token, new_token)
        response = respond_ok(
            {
                "message": "Password changed. You will be re-authenticated.",
                "signed_out": signed_out,
                "unpaired": unpaired,
            }
        )
        cookie_ends = kept.ends_at if kept.remember else None
        set_session_cookie(response, new_token, secure=is_request_secure(), ends_at=cookie_ends)
        return response
    logger.warning(
        "password.change_rejected user=%s reason=wrong_old_password", _sanitise_log_field(username)
    )
    security_event(
        conn,
        event="password.change_failed",
        actor=username,
        ip=client_ip,
        detail={"reason": "wrong_old_password"},
    )
    # Read after the try, so that the one that sets the lock says so, and the same whether the
    # password was right or wrong.
    lock = change_lock(conn, username)
    if lock is not None:
        return respond_err(
            "wrong_password",
            status=403,
            message=lock_words(lock),
            field="old_password",
            locked=True,
            retry_after=lock.seconds_left,
        )
    return respond_err(
        "wrong_password",
        status=403,
        message="Current password is incorrect",
        field="old_password",
        locked=False,
    )
