from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.reauth import (
    grant_recent_reauth,
    reauth_window_seconds,
    verify_reauth_password,
)
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip
from mediaman.shared.audit import security_event
from mediaman.web.cookies import read_session_token
from mediaman.web.models.users import ReauthBody
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.users.rate_limits import _REAUTH_LIMITER, too_many

logger = logging.getLogger(__name__)

router = APIRouter()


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
    if not _REAUTH_LIMITER.check(username):
        logger.warning("reauth.throttled actor=%s", _sanitise_log_field(username))
        return too_many(_REAUTH_LIMITER, username, "Too many tries.")
    conn = get_db()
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
