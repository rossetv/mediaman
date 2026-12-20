"""The signed-in person's own Claude connections: list them, revoke one."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.oauth import provider, store
from mediaman.platform.db import get_db
from mediaman.web.repository.avatars import find_user_id
from mediaman.web.responses import respond_err, respond_ok


def _feature_on() -> None:
    """Answer 404 where the Claude connection is off, as the OAuth endpoints do."""
    if provider.oauth_base_url(get_db()) is None:
        raise HTTPException(status_code=404)


router = APIRouter(dependencies=[Depends(_feature_on)])

#: What a person is told about a connection. Never its row id, client id or any token.
_SAFE_KEYS = ("public_id", "display_name", "created_at", "last_used_at")


def _user_id(username: str) -> int | None:
    return find_user_id(get_db(), username)


@router.get("/api/account/connections")
def api_list_connections(username: str = Depends(get_current_user)) -> Response:
    """The connections of the signed-in person, oldest first."""
    user_id = _user_id(username)
    rows = [] if user_id is None else store.list_connections(get_db(), user_id)
    return JSONResponse({"connections": [{k: row[k] for k in _SAFE_KEYS} for row in rows]})


@router.delete("/api/account/connections/{public_id}")
def api_revoke_connection(public_id: str, username: str = Depends(get_current_user)) -> Response:
    """End one of the person's own connections; its tokens stop working on their next use."""
    user_id = _user_id(username)
    if user_id is None or not store.revoke_connection(get_db(), user_id, public_id):
        return respond_err("not_found", status=404, message="That connection is already gone.")
    return respond_ok()
