"""Redownload route (POST /api/media/redownload), its request schema and rate-limiter
singleton.

An admin brings back anything deleted; anyone signed in, a film evicted for room.

The flow itself is mediaman.domain.media_actions.requests.redownload; this route parses the
body and shapes the answer.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.media_actions.requests import REDOWNLOAD_LIMITER as _REDOWNLOAD_LIMITER
from mediaman.domain.media_actions.requests import ItemRef, redownload
from mediaman.platform.db import get_db
from mediaman.web.responses import respond_err
from mediaman.web.routes._ids import ID_MAX, TMDB_ID_MAX

router = APIRouter()

__all__ = ["_REDOWNLOAD_LIMITER", "api_media_redownload", "router"]


class _RedownloadRequest(BaseModel):
    """Body schema for POST /api/media/redownload.

    A movie carries tmdb_id; a season carries tvdb_id and season_number. extra="forbid"
    rejects unknown keys with a 422. The title is bounded at 4096 chars so oversize payloads
    are refused at the wire layer, and the handler truncates to 256 so clients sending
    slightly long titles keep working. ID fields have integer bounds so a negative or huge
    value cannot get in.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", max_length=4096)
    tmdb_id: int | None = Field(default=None, ge=1, le=TMDB_ID_MAX)
    tvdb_id: int | None = Field(default=None, ge=1, le=ID_MAX)
    season_number: int | None = Field(default=None, ge=0, le=10000)


@router.post("/api/media/redownload")
def api_media_redownload(
    request: Request,
    body: _RedownloadRequest,
    username: str = Depends(get_current_user),
) -> JSONResponse:
    conn = get_db()
    result = redownload(
        conn,
        ItemRef(
            title=body.title,
            tmdb_id=body.tmdb_id,
            tvdb_id=body.tvdb_id,
            season_number=body.season_number,
        ),
        user=username,
        role=get_user_role(conn, username) or "viewer",
        via="web",
        secret_key=request.app.state.config.secret_key,
    )
    told: dict[str, object] = {"setup": result.setup} if result.setup else {}
    if result.ok:
        return JSONResponse({"ok": True, "message": result.message, **told})
    return respond_err(
        result.error or result.message, status=result.status, message=result.message, **told
    )
