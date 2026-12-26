from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.passkeys import PasskeyError, assert_options, check
from mediaman.domain.auth.reauth import (
    grant_recent_reauth,
    reauth_window_seconds,
    verify_reauth_password,
)
from mediaman.domain.auth.session_store import device_word, set_session_passkey
from mediaman.domain.auth.sign_in_policy import proof_needed
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip
from mediaman.shared.audit import security_event
from mediaman.web.cookies import read_session_token
from mediaman.web.models.users import ReauthBody
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.users.rate_limits import _REAUTH_LIMITER, too_many

logger = logging.getLogger(__name__)

router = APIRouter()

#: How long a passkey touch counts for an admin; a viewer's counts as long as a password.
_ADMIN_TOUCH_SECONDS = 24 * 60 * 60


class _TouchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Annotated[str, Field(min_length=1, max_length=128)]
    credential: dict[str, Any]


def _throttled(username: str) -> JSONResponse | None:
    if _REAUTH_LIMITER.check(username):
        return None
    logger.warning("reauth.throttled actor=%s", _sanitise_log_field(username))
    return too_many(_REAUTH_LIMITER, username, "Too many tries.")


@router.post("/api/auth/reauth")
def api_reauth(
    request: Request,
    body: ReauthBody,
    username: str = Depends(get_current_user),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    """Establish a "recent reauth" ticket for the current session, the prelude to any
    privilege-establishing endpoint.

    The ticket is bound to the SHA-256 hash of the session token, so logout or session
    rotation cascades it away and another session of the same user gets no benefit. Wrong
    passwords feed the re-auth lockout namespace, kept apart from login counters, so a stolen
    cookie cannot use this endpoint as a password oracle.
    """
    conn = get_db()
    # Where only a passkey counts, the password is not looked at.
    if proof_needed(conn, username) in ("passkey", "make"):
        return respond_err("passkey_needed", status=403, message="Use your passkey to confirm")
    refused = _throttled(username)
    if refused is not None:
        return refused
    if not session_token:
        # Belt-and-braces: get_current_user would already have raised if
        # the token was missing, but guard anyway so we never persist a
        # ticket against an empty key.
        return respond_err("not_authenticated", status=401)

    if not verify_reauth_password(conn, username, body.password):
        logger.warning(
            "reauth.failed actor=%s ip=%s", _sanitise_log_field(username), get_client_ip(request)
        )
        security_event(
            conn,
            event="reauth.failed",
            actor=username,
            ip=get_client_ip(request),
        )
        return respond_err("wrong_password", status=403, message="Password is incorrect")

    grant_recent_reauth(conn, session_token, username)
    logger.info(
        "reauth.granted actor=%s ip=%s", _sanitise_log_field(username), get_client_ip(request)
    )
    security_event(
        conn,
        event="reauth.granted",
        actor=username,
        ip=get_client_ip(request),
        detail={"window_seconds": reauth_window_seconds()},
    )
    return respond_ok({"expires_in_seconds": reauth_window_seconds()})


@router.post("/api/auth/touch/options")
def api_touch_options(
    request: Request,
    username: str = Depends(get_current_user),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    """Which proof a guarded action asks of this person and, for a passkey, what to sign."""
    refused = _throttled(username)
    if refused is not None:
        return refused
    conn = get_db()
    method = proof_needed(conn, username)
    answer: dict[str, object] = {
        "method": method,
        "device": device_word(request.headers.get("user-agent", "")),
    }
    if method in ("passkey", "either"):
        answer["id"], answer["publicKey"] = assert_options(
            conn, "touch", username=username, session_token=session_token
        )
    return respond_ok(answer)


@router.post("/api/auth/touch")
def api_touch(
    request: Request,
    body: _TouchBody,
    username: str = Depends(get_current_user),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    """Check a passkey touch and grant this session its ticket."""
    refused = _throttled(username)
    if refused is not None:
        return refused
    if not session_token:
        return respond_err("not_authenticated", status=401)
    conn = get_db()
    ip = get_client_ip(request)
    try:
        used = check(
            conn,
            "touch",
            challenge_id=body.id,
            credential=body.credential,
            username=username,
            session_token=session_token,
        )
    except PasskeyError as exc:
        logger.warning(
            "reauth.failed actor=%s ip=%s reason=%s", _sanitise_log_field(username), ip, exc
        )
        security_event(conn, event="reauth.failed", actor=username, ip=ip)
        return respond_err("passkey_refused", status=403, message="That passkey didn’t work")

    admin = getattr(request.state, "user_role", None) == "admin"
    seconds = _ADMIN_TOUCH_SECONDS if admin else reauth_window_seconds()
    # The sign-in stays on the passkey it has, so that removing that one still ends it.
    set_session_passkey(conn, session_token, used.passkey_id, only_if_none=True)
    grant_recent_reauth(conn, session_token, username, method="passkey", window_seconds=seconds)
    security_event(conn, event="reauth.passkey", actor=username, ip=ip)
    return respond_ok({"expires_in_seconds": seconds})
