"""The pages where a person lets Claude into their account, and where they confirm their
password again so Claude can delete more today."""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import cast
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import resolve_page_session
from mediaman.domain.auth.oauth import pending, provider, store
from mediaman.domain.auth.oauth.pending import Pending
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.auth.reauth import reauth_window_seconds, verify_reauth_password
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip
from mediaman.shared.audit import security_event
from mediaman.web.repository.search_assist import user_id_of
from mediaman.web.routes.oauth import unknown_page
from mediaman.web.routes.users.rate_limits import _REAUTH_LIMITER, _wait_text

logger = logging.getLogger(__name__)

router = APIRouter()

_NAME_MAX = 60
_LOCAL_APP = "App on this computer"
_IOS_RE = re.compile(r"iPhone|iPad|iPod|\biOS\b")


def _render(request: Request, template: str, /, **context: object) -> HTMLResponse:
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(request, template, context)


def _done(request: Request, state: str, *, status: int = 200, **context: object) -> HTMLResponse:
    response = _render(request, "oauth_done.html", state=state, **context)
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


@router.get("/oauth/consent", response_class=HTMLResponse)
def consent_page(request: Request, req: str = Query(default="")) -> Response:
    if provider.oauth_base_url(get_db()) is None:
        raise HTTPException(status_code=404)
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    asked = _read(request, req)
    if asked is None:
        return _done(request, "expired", status=410)
    # The decision posts to the client's own address, which the page's policy must allow.
    request.state.extra_form_action = _origin(asked.redirect_uri)
    role = get_user_role(conn, username) or "viewer"
    return _render(request, "oauth_consent.html", username=username, role=role, req=req)


@router.post("/oauth/consent", response_class=HTMLResponse)
def consent_submit(
    request: Request,
    req: str = Form(default=""),
    decision: str = Form(default=""),
) -> Response:
    if provider.oauth_base_url(get_db()) is None:
        raise HTTPException(status_code=404)
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    asked = _read(request, req)
    if asked is None:
        return _done(request, "expired", status=410)
    request.state.extra_form_action = _origin(asked.redirect_uri)

    if decision not in ("allow", "deny"):
        return _done(request, "expired", status=400)
    if not pending.spend(asked):
        return _done(request, "expired", status=410)
    if decision == "deny":
        return _redirect(asked, error="access_denied", state=asked.state)

    user_id = user_id_of(conn, username)
    if user_id is None:
        return _done(request, "expired", status=410)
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
    except store.OAuthError:
        return _done(request, "expired", status=400)
    return _redirect(asked, code=code, state=asked.state)


def _own_connection(
    conn: sqlite3.Connection, username: str, public_id: str
) -> tuple[int, str] | None:
    """The user's id and the name of their connection *public_id*, or None when it is not theirs."""
    user_id = user_id_of(conn, username)
    if user_id is None:
        return None
    for row in store.list_connections(conn, user_id):
        if row["public_id"] == public_id:
            return user_id, row["display_name"]
    return None


def _reauth_page(
    request: Request, public_id: str, name: str, error: str | None = None, status: int = 200
) -> HTMLResponse:
    response = _render(request, "oauth_reauth.html", public_id=public_id, name=name, error=error)
    response.status_code = status
    return response


@router.get("/oauth/reauth", response_class=HTMLResponse)
def reauth_page(request: Request, c: str = Query(default="")) -> Response:
    if provider.oauth_base_url(get_db()) is None:
        raise HTTPException(status_code=404)
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    own = _own_connection(conn, username, c)
    if own is None:
        raise HTTPException(status_code=404)
    return _reauth_page(request, c, own[1])


@router.post("/oauth/reauth", response_class=HTMLResponse)
def reauth_submit(
    request: Request, c: str = Form(default=""), password: str = Form(default="")
) -> Response:
    if provider.oauth_base_url(get_db()) is None:
        raise HTTPException(status_code=404)
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    own = _own_connection(conn, username, c)
    if own is None:
        raise HTTPException(status_code=404)
    user_id, name = own

    if not _REAUTH_LIMITER.check(username):
        logger.warning("oauth.reauth.throttled actor=%s", _sanitise_log_field(username))
        wait = _wait_text(_REAUTH_LIMITER.retry_after(username))
        return _reauth_page(request, c, name, f"Too many tries. Try again in {wait}.", 429)
    ip = get_client_ip(request)
    if not password or not verify_reauth_password(conn, username, password):
        logger.warning("oauth.reauth.failed actor=%s ip=%s", _sanitise_log_field(username), ip)
        security_event(conn, event="reauth.failed", actor=username, ip=ip)
        return _reauth_page(request, c, name, "Password is incorrect.", 403)

    store.grant_reauth(conn, user_id, c)
    security_event(conn, event="reauth.granted", actor=username, ip=ip, detail={"via": "claude"})
    return _done(request, "reauthed", lift=_wait_text(reauth_window_seconds()))
