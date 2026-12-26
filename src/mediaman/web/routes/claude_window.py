"""The ten minutes in which a person connects a Claude."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.oauth import provider, store
from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.domain.auth.sign_in_policy import proof_needed
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip
from mediaman.shared.audit import security_event
from mediaman.web.cookies import read_session_token
from mediaman.web.repository.avatars import find_user_id
from mediaman.web.responses import respond_err, respond_ok

router = APIRouter()


def _user_id(username: str) -> int:
    user_id = find_user_id(get_db(), username)
    assert user_id is not None  # a valid session always has its user
    return user_id


def _address() -> str | None:
    base = provider.oauth_base_url(get_db())
    return None if base is None else provider.resource_for(base)


def _state(user_id: int) -> JSONResponse:
    conn = get_db()
    window = store.window_state(conn, user_id)
    live = {row["public_id"] for row in store.list_connections(conn, user_id)}
    return respond_ok(
        {
            "open": window.open,
            "ends_at": window.ends_at,
            "now": window.now,
            "connected": window.connected if window.connected in live else None,
            "address": _address(),
        }
    )


@router.get("/api/account/claude")
def read_window(username: str = Depends(get_current_user)) -> JSONResponse:
    return _state(_user_id(username))


@router.post("/api/account/claude")
def start_window(
    request: Request,
    username: str = Depends(get_current_user),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    conn = get_db()
    # Checked here and not by the admins' middleware: viewers reach this too, and are not asked.
    if proof_needed(conn, username) in ("passkey", "make") and not has_recent_reauth(
        conn, session_token, username
    ):
        return respond_err("reauth_required", status=403, reauth_required=True)
    if _address() is None:
        return respond_err("no_address", status=409)
    user_id = _user_id(username)
    store.open_window(conn, user_id)
    security_event(conn, event="mcp.window_opened", actor=username, ip=get_client_ip(request))
    return _state(user_id)


@router.delete("/api/account/claude")
def stop_window(username: str = Depends(get_current_user)) -> JSONResponse:
    user_id = _user_id(username)
    store.stop_window(get_db(), user_id)
    return _state(user_id)
