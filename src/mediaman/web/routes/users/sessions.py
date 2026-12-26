from __future__ import annotations

import logging
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.reauth import (
    carry_passkey_ticket,
    read_passkey_ticket,
    revoke_all_reauth_for,
    revoke_reauth,
)
from mediaman.domain.auth.session_store import (
    SessionEnded,
    carried,
    create_session,
    destroy_all_sessions_for,
    end_other_session,
    list_sessions_for,
)
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip
from mediaman.shared.audit import security_event
from mediaman.web.cookies import (
    is_request_secure,
    read_session_token,
    require_session_token,
    set_session_cookie,
)
from mediaman.web.middleware.rate_limit import rate_limit
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.plex_link import carry_attempt
from mediaman.web.routes.tv import end_plays_of, leave_every_tv
from mediaman.web.routes.users.crud import _reserve
from mediaman.web.routes.users.passwords import _others_signed_in, signed_out_answer
from mediaman.web.routes.users.rate_limits import (
    _SESSIONS_LIST_LIMITER,
    _SESSIONS_REVOKE_LIMITER,
)

logger = logging.getLogger(__name__)

router = APIRouter()

#: Keys returned to the client by api_list_sessions.
#:
#: ``issued_ip`` and ``fingerprint`` are deliberately stripped: the
#: fingerprint exposes the SHA-256-prefix of the user-agent + the /24 of
#: the issuing IP, which is exactly the material an attacker holding a
#: stolen cookie would need to forge a matching fingerprint header on
#: another device. ``issued_ip`` is the legitimate user's IP and useful
#: for nothing but reconnaissance / doxxing. Timestamps, the device's name and whether the
#: session is the caller's own are enough to tell one from another, and ``public_id``, random and
#: never the token or its hash, to end one.
_SESSION_SAFE_KEYS = (
    "created_at",
    "expires_at",
    "last_used_at",
    "current",
    "device_label",
    "public_id",
    "remembered",
)


@router.get("/api/users/sessions")
@rate_limit(_SESSIONS_LIST_LIMITER)
def api_list_sessions(
    request: Request,
    username: str = Depends(get_current_user),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """List active sessions for the signed-in user.

    Returns timestamps, device names, public ids and which session is the caller's, never raw tokens, IPs or fingerprints: a cookie thief
    could use a fingerprint to detect the legitimate user logging in or to forge a match on
    a third device. Rate limited per actor (_SESSIONS_LIST_LIMITER) for the same reason.
    """
    conn = get_db()
    safe = [
        {key: row.get(key) for key in _SESSION_SAFE_KEYS}
        for row in list_sessions_for(conn, username, current_token=session_token)
    ]
    return JSONResponse({"sessions": safe})


@router.post("/api/users/sessions/revoke-others")
def api_revoke_other_sessions(
    request: Request,
    username: str = Depends(get_current_user),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Revoke every session for the signed-in user except the current one. Requires a recent
    reauth ticket, so a stolen session cookie cannot sign the owner out. Reauth tickets bound
    to the destroyed sessions are dropped too so they cannot be reused.
    """
    reserved = _reserve(
        request,
        _SESSIONS_REVOKE_LIMITER,
        username,
        session_token,
        "session.revoke_all",
        what="Too many tries.",
    )
    if isinstance(reserved, Response):
        return reserved
    conn = get_db()
    ticket = read_passkey_ticket(conn, session_token, username)
    kept = carried(conn, session_token)
    if kept is None:
        return signed_out_answer()
    client_ip = get_client_ip(request)
    try:
        new_token = create_session(
            conn,
            username,
            user_agent=request.headers.get("user-agent", ""),
            client_ip=client_ip,
            remember=kept.remember,
            ends_at=kept.ends_at,
            stage=kept.stage,
            passkey_id=kept.passkey_id,
            replaces=session_token,
        )
    except SessionEnded:
        return signed_out_answer()
    # Drop reauth tickets for this user before destroying their sessions
    # so a thief who held a ticket cannot perform one last privileged
    # action in between.
    revoke_all_reauth_for(conn, username)
    # Counted before the delete: a session idle past its window but not yet swept was not signed in.
    ended = _others_signed_in(conn, username, new_token)
    destroy_all_sessions_for(conn, username, keep=new_token)
    end_plays_of(username)
    # A TV goes on as a person with no session of theirs: it is to be paired again.
    leave_every_tv(request, username)
    carry_passkey_ticket(conn, new_token, ticket)
    carry_attempt(session_token, new_token)

    response = respond_ok(
        {
            "revoked": ended,
            "message": "Other sessions revoked. You are now logged in with a fresh token.",
        }
    )
    cookie_ends = kept.ends_at if kept.remember else None
    set_session_cookie(response, new_token, secure=is_request_secure(), ends_at=cookie_ends)
    logger.info("session.revoke_all user=%s revoked=%d", _sanitise_log_field(username), ended)
    security_event(
        conn,
        event="session.revoke_all",
        actor=username,
        ip=client_ip,
        detail={"revoked": ended},
    )
    # Belt-and-braces: drop any ticket that may have been re-granted for
    # the freshly issued token (none should exist, but it costs us nothing
    # to ensure the old ticket's data is gone).
    if session_token:
        revoke_reauth(conn, session_token)
    return response


@router.delete("/api/users/sessions/{public_id}")
def api_revoke_session(
    public_id: str,
    request: Request,
    username: str = Depends(get_current_user),
    session_token: str = Depends(require_session_token),
) -> Response:
    """End one other session of the signed-in user. Requires a recent reauth ticket, so a stolen
    session cookie cannot sign the owner's devices out one by one. A session already gone and
    another person's answer alike, as done.
    """
    reserved = _reserve(
        request,
        _SESSIONS_REVOKE_LIMITER,
        username,
        session_token,
        "session.revoke_one",
        what="Too many tries.",
    )
    if isinstance(reserved, Response):
        return reserved
    try:
        outcome = end_other_session(
            get_db(), username, public_id, current_token=session_token, ip=get_client_ip(request)
        )
    except sqlite3.Error:
        logger.exception("session.revoke_one failed user=%s", _sanitise_log_field(username))
        return respond_err(
            "internal_error", status=500, message="Couldn’t sign that device out. Try again."
        )
    if outcome == "current":
        _SESSIONS_REVOKE_LIMITER.release(username, reserved)
        return respond_err(
            "current_session", status=400, message="Use Sign out to end this session."
        )
    return respond_ok()
