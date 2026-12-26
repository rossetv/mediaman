"""OAuth 2.1 endpoints and discovery documents that let Claude connect as a mediaman user.

The documents and endpoints answer 404 unless the public base URL is set and https; it is read
on every request. Registration is for public clients only. A code is issued by the consent
page, not here.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any, cast
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.domain.auth.oauth import provider, store
from mediaman.domain.auth.oauth.pending import make_pending
from mediaman.domain.auth.oauth.store import OAuthError
from mediaman.domain.mail.claude_connected import mail_claude_connected
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.shared.audit import security_event

logger = logging.getLogger(__name__)

_MAX_REGISTER_BODY = 16 * 1024

# Claude's traffic all comes from a few addresses, so this is generous; the stored-client cap
# is what bounds storage.
_register_limiter = RateLimiter(max_attempts=30, window_seconds=3600)
# Keyed on client and address, and only failed attempts stay counted.
_token_client_limiter = RateLimiter(max_attempts=30, window_seconds=60, key="actor")
_token_ip_limiter = RateLimiter(max_attempts=300, window_seconds=60)
_authorize_limiter = RateLimiter(max_attempts=60, window_seconds=60)

_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _feature_base() -> str:
    """The public base URL, or a 404 for every route of this feature when it is off."""
    base = provider.oauth_base_url(get_db())
    if base is None:
        raise HTTPException(status_code=404)
    return base


router = APIRouter(dependencies=[Depends(_feature_base)])
Base = Annotated[str, Depends(_feature_base)]


def _error(status: int, error: str, description: str = "", **headers: str) -> JSONResponse:
    body = {"error": error, **({"error_description": description} if description else {})}
    return JSONResponse(body, status_code=status, headers={**_NO_STORE, **headers})


def _too_many(limiter: RateLimiter, key: str) -> JSONResponse:
    return _error(
        429,
        "temporarily_unavailable",
        "too many requests",
        **{"Retry-After": str(limiter.retry_after(key))},
    )


def _audit(request: Request, event: str, **detail: object) -> None:
    security_event(get_db(), event=event, ip=get_client_ip(request), detail=detail)


# --- discovery ----------------------------------------------------------------------------


@router.get("/.well-known/oauth-authorization-server")
def authorization_server_metadata(base: Base) -> JSONResponse:
    return JSONResponse(
        {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "registration_endpoint": f"{base}/oauth/register",
            "revocation_endpoint": f"{base}/oauth/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none"],
            "revocation_endpoint_auth_methods_supported": ["none"],
            "code_challenge_methods_supported": ["S256"],
        }
    )


@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/mcp")
def protected_resource_metadata(base: Base) -> JSONResponse:
    return JSONResponse(
        {
            "resource": provider.resource_for(base),
            "authorization_servers": [base],
            "bearer_methods_supported": ["header"],
        }
    )


# --- registration -------------------------------------------------------------------------


async def _raw_body(request: Request) -> bytes:
    return await request.body()


async def _form_fields(request: Request) -> dict[str, str]:
    return {k: v for k, v in (await request.form()).items() if isinstance(v, str)}


@router.post("/oauth/register")
def register(request: Request, raw: Annotated[bytes, Depends(_raw_body)]) -> Response:
    ip = get_client_ip(request)
    if not _register_limiter.check(ip):
        return _too_many(_register_limiter, ip)
    try:
        if len(raw) > _MAX_REGISTER_BODY:
            raise ValueError("too large")
        body = json.loads(raw)
    except ValueError:
        return _error(400, "invalid_client_metadata", "the body must be JSON")
    try:
        client = provider.register(get_db(), body)
    except OAuthError as exc:
        _audit(request, "oauth.register_refused", error=exc.error)
        status = 503 if exc.error == "temporarily_unavailable" else 400
        return _error(status, exc.error, exc.description)
    return JSONResponse(client, status_code=201, headers=_NO_STORE)


# --- authorize ----------------------------------------------------------------------------


def unknown_page(request: Request, *, removed: bool) -> Response:
    templates = cast(Jinja2Templates, request.app.state.templates)
    if removed:
        title = "This connection was removed"
        message = "Remove mediaman in Claude, then start again in Profile → Connect Claude."
    else:
        title = "This sign-in link is not valid"
        message = "Start again in Profile → Connect Claude."
    return templates.TemplateResponse(
        request, "oauth_unknown.html", {"title": title, "message": message}, status_code=400
    )


@router.get("/oauth/authorize", response_class=HTMLResponse)
def authorize(request: Request, base: Base) -> Response:
    ip = get_client_ip(request)
    if not _authorize_limiter.check(ip):
        return _too_many(_authorize_limiter, ip)
    params = dict(request.query_params)
    try:
        req = provider.validate_authorize(get_db(), params, resource=provider.resource_for(base))
    except provider.UnknownClient as exc:
        return unknown_page(request, removed=exc.removed)
    except provider.RedirectError as exc:
        query = {"error": exc.error, "error_description": exc.description}
        if exc.state is not None:
            query["state"] = exc.state
        sep = "&" if "?" in exc.redirect_uri else "?"
        return RedirectResponse(f"{exc.redirect_uri}{sep}{urlencode(query)}", status_code=303)
    secret = request.app.state.config.secret_key
    token = make_pending(
        secret,
        client_id=req.client_id,
        redirect_uri=req.redirect_uri,
        state=req.state,
        code_challenge=req.code_challenge,
        resource=req.resource,
    )
    return RedirectResponse(f"/oauth/consent?{urlencode({'req': token})}", status_code=303)


# --- token --------------------------------------------------------------------------------


@router.post("/oauth/token")
def token(request: Request, form: Annotated[dict[str, str], Depends(_form_fields)]) -> Response:
    ip = get_client_ip(request)
    if not _token_ip_limiter.check(ip):
        return _too_many(_token_ip_limiter, ip)
    client_id = form.get("client_id", "")
    client_key = f"{client_id[:64]}|{ip}"
    reserved = _token_client_limiter.reserve(client_key) if client_id else None
    if client_id and reserved is None:
        return _too_many(_token_client_limiter, client_key)
    try:
        pair = provider.token_request(get_db(), form)
    except OAuthError as exc:
        _audit(
            request,
            "oauth.token_refused",
            error=exc.error,
            grant=form.get("grant_type", "")[:40],
            client_id=client_id[:64],
        )
        return _error(401 if exc.error == "invalid_client" else 400, exc.error, exc.description)
    if reserved is not None:
        _token_client_limiter.release(client_key, reserved)
    if form.get("grant_type") == "authorization_code":
        _announce(request, pair.connection_public_id)
    body: dict[str, Any] = {
        "access_token": pair.access_token,
        "token_type": "Bearer",
        "expires_in": pair.expires_in,
        "refresh_token": pair.refresh_token,
    }
    return JSONResponse(body, headers=_NO_STORE)


def _announce(request: Request, public_id: str) -> None:
    """Note a new connection and tell its owner."""
    conn = get_db()
    owner = store.connection_owner(conn, public_id)
    if owner is None:
        return
    username, name = owner
    security_event(
        conn,
        event="mcp.connected",
        actor=username,
        ip=get_client_ip(request),
        detail={"name": name},
    )
    mail_claude_connected(username, name=name, secret_key=request.app.state.config.secret_key)


# --- revoke -------------------------------------------------------------------------------


@router.post("/oauth/revoke")
def revoke(request: Request, form: Annotated[dict[str, str], Depends(_form_fields)]) -> Response:
    """RFC 7009: the answer is 200 whether or not the token was known."""
    ip = get_client_ip(request)
    if not _token_ip_limiter.check(ip):
        return _too_many(_token_ip_limiter, ip)
    token_value, client_id = form.get("token", ""), form.get("client_id", "")
    if token_value and client_id:
        store.revoke_token(get_db(), token_value, client_id)
    return Response(status_code=200, headers=_NO_STORE)
