"""The page where a person lets Claude into their account."""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
from typing import Literal, cast
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from starlette.responses import Response

from mediaman.domain.auth import passkeys
from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.login_lockout import lock_minutes, reauth_key
from mediaman.domain.auth.middleware import get_current_user, resolve_page_session
from mediaman.domain.auth.oauth import pending, store
from mediaman.domain.auth.oauth.pending import Pending
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.auth.reauth import verify_reauth_password
from mediaman.domain.auth.sign_in_policy import proof_needed
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip
from mediaman.shared.audit import security_event
from mediaman.web.cookies import read_session_token
from mediaman.web.repository.avatars import avatar_url, find_user_id
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.oauth import _feature_base, unknown_page
from mediaman.web.routes.users.rate_limits import _REAUTH_LIMITER

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(_feature_base)])

_NAME_MAX = 60
_LOCAL_APP = "App on this computer"
_IOS_RE = re.compile(r"iPhone|iPad|iPod|\biOS\b")
Needs = Literal["passkey", "password", "make"]


def _render(request: Request, template: str, /, **context: object) -> HTMLResponse:
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(request, template, context)


def _expired(request: Request, *, status: int = 410) -> HTMLResponse:
    response = _render(request, "oauth_done.html")
    response.status_code = status
    return response


def _origin(uri: str) -> str:
    parts = urlsplit(uri)
    return f"{parts.scheme}://{parts.netloc}"


def _display_name(conn: sqlite3.Connection, asked: Pending, user_agent: str) -> str:
    """What the person sees in their list of connected apps.

    Named from the redirect the client registered, which it cannot fake: only Claude's own
    callbacks are called Claude. Any other client is a program on the person's computer, and
    is shown under the name it gave, never as Claude.
    """
    if store.is_claude_callback(asked.redirect_uri):
        return "Claude on iPhone" if _IOS_RE.search(user_agent) else "Claude on the web"
    name = (store.get_client(conn, asked.client_id) or {}).get("client_name")
    name = name if isinstance(name, str) else ""
    cleaned = " ".join("".join(c if c.isprintable() else " " for c in name).split())[:_NAME_MAX]
    return f"{_LOCAL_APP} ({cleaned})" if cleaned else _LOCAL_APP


def _redirect(pending_request: Pending, **params: str | None) -> RedirectResponse:
    """The client's redirect address with *params* added to whatever query it already has."""
    parts = urlsplit(pending_request.redirect_uri)
    query = parse_qsl(parts.query, keep_blank_values=True)
    query += [(k, v) for k, v in params.items() if v is not None]
    target = urlunsplit(parts._replace(query=urlencode(query, quote_via=quote)))
    return RedirectResponse(target, status_code=303)


def _read(request: Request, token: str) -> Pending | None:
    return pending.read_pending(request.app.state.config.secret_key, token)


def _needs(conn: sqlite3.Connection, username: str) -> Needs:
    """What Allow takes. A viewer with a passkey for this site is asked for it, not the password."""
    proof = proof_needed(conn, username)
    return "passkey" if proof == "either" else proof


def _consent(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    req: str,
    *,
    needs: Needs,
    error: Literal["cancelled", "wrong", "locked"] | None = None,
    minutes: int | None = None,
    status: int = 200,
) -> HTMLResponse:
    response = _render(
        request,
        "oauth_consent.html",
        username=username,
        role=get_user_role(conn, username) or "viewer",
        picture=avatar_url(conn, username),
        req=req,
        needs=needs,
        error=error,
        minutes=minutes,
    )
    response.status_code = status
    return response


def _stopped(
    request: Request, conn: sqlite3.Connection, username: str, why: Literal["not_started", "over"]
) -> HTMLResponse:
    security_event(
        conn, event="mcp.refused", actor=username, ip=get_client_ip(request), detail={"why": why}
    )
    response = _render(request, "oauth_stopped.html", why=why)
    response.status_code = 403
    return response


def _passkey_fits(
    conn: sqlite3.Connection, username: str, session_token: str, asked: Pending, field: str
) -> bool:
    try:
        sent = json.loads(field)
        passkeys.check(
            conn,
            "connect",
            challenge_id=sent["id"],
            credential=sent["credential"],
            username=username,
            session_token=session_token,
            context=asked.nonce,
        )
    except (ValueError, KeyError, TypeError, passkeys.PasskeyError):
        return False
    return True


def _refusal(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    req: str,
    asked: Pending,
    *,
    password: str,
    passkey: str,
) -> Response | None:
    """The page that refuses Allow, or None when the proof it came with is right.

    Asked every time: no sign-in or confirmation from before counts, and none is left behind.
    """
    needs = _needs(conn, username)
    if needs == "make":
        return _consent(request, conn, username, req, needs=needs, status=403)
    if needs == "passkey":
        if _passkey_fits(conn, username, read_session_token(request) or "", asked, passkey):
            return None
        return _consent(request, conn, username, req, needs=needs, error="cancelled", status=403)

    if not _REAUTH_LIMITER.check(username):
        logger.warning("oauth.consent.throttled actor=%s", _sanitise_log_field(username))
        minutes: int | None = math.ceil(_REAUTH_LIMITER.retry_after(username) / 60)
    else:
        if password and verify_reauth_password(conn, username, password):
            return None
        ip = get_client_ip(request)
        logger.warning(
            "oauth.consent.wrong_password actor=%s ip=%s", _sanitise_log_field(username), ip
        )
        security_event(conn, event="reauth.failed", actor=username, ip=ip)
        minutes = lock_minutes(conn, reauth_key(username))
    return _consent(
        request,
        conn,
        username,
        req,
        needs=needs,
        error="wrong" if minutes is None else "locked",
        minutes=minutes,
        status=403 if minutes is None else 429,
    )


@router.get("/oauth/consent", response_class=HTMLResponse)
def consent_page(request: Request, req: str = Query(default="")) -> Response:
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    asked = _read(request, req)
    if asked is None:
        return _expired(request)
    user_id = find_user_id(conn, username)
    if user_id is None:
        return _expired(request)
    if not store.window_state(conn, user_id).open:
        why: Literal["not_started", "over"] = (
            "over" if store.window_just_over(conn, user_id) else "not_started"
        )
        return _stopped(request, conn, username, why)
    # The decision posts to the client's own address, which the page's policy must allow.
    request.state.extra_form_action = _origin(asked.redirect_uri)
    return _consent(request, conn, username, req, needs=_needs(conn, username))


class _OptionsBody(BaseModel):
    req: str


@router.post("/oauth/consent/options")
def consent_options(
    request: Request,
    body: _OptionsBody,
    username: str = Depends(get_current_user),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    """The passkey question for one Allow button, good for that request alone."""
    conn = get_db()
    asked = _read(request, body.req)
    if asked is None:
        return respond_err("expired", status=410)
    if _needs(conn, username) != "passkey":
        return respond_err("no_passkey", status=409)
    challenge_id, options = passkeys.assert_options(
        conn, "connect", username=username, session_token=session_token, context=asked.nonce
    )
    return respond_ok({"id": challenge_id, "publicKey": options})


@router.post("/oauth/consent", response_class=HTMLResponse)
def consent_submit(
    request: Request,
    req: str = Form(default=""),
    decision: str = Form(default=""),
    password: str = Form(default=""),
    passkey: str = Form(default=""),
) -> Response:
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    asked = _read(request, req)
    if asked is None:
        return _expired(request)
    request.state.extra_form_action = _origin(asked.redirect_uri)

    if decision not in ("allow", "deny"):
        return _expired(request, status=400)
    if decision == "allow":
        refusal = _refusal(request, conn, username, req, asked, password=password, passkey=passkey)
        if refusal is not None:
            return refusal
    if not pending.spend(asked):
        return _expired(request)
    if decision == "deny":
        return _redirect(asked, error="access_denied", state=asked.state)

    user_id = find_user_id(conn, username)
    if user_id is None:
        return _expired(request)
    if store.get_client(conn, asked.client_id) is None:
        return unknown_page(request, removed=True)
    try:
        code = store.issue_code(
            conn,
            client_id=asked.client_id,
            user_id=user_id,
            display_name=_display_name(conn, asked, request.headers.get("user-agent", "")),
            redirect_uri=asked.redirect_uri,
            code_challenge=asked.code_challenge,
            resource=asked.resource,
        )
    except store.OAuthError as exc:
        if exc.error == "window_closed":
            return _stopped(request, conn, username, "over")
        return _expired(request, status=400)
    return _redirect(asked, code=code, state=asked.state)
