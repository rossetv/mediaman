"""Media delete route (POST /api/media/{id}/delete).

The delete itself lives in `mediaman.domain.media_actions.deletion`; this module parses the
request and shapes the answer. The barrel mounts this router and re-exports _DELETE_LIMITER
so tests can reach it there.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.domain.media_actions.deletion import (
    _DELETE_LIMITER as _DELETE_LIMITER,
)
from mediaman.domain.media_actions.deletion import (
    MAX_SEASONS,
    DeletePlan,
    DeleteRefused,
    Shown,
    delete_confirm,
)
from mediaman.platform.db import get_db
from mediaman.web.cookies import read_session_token
from mediaman.web.repository.kept import KeepsAsRead
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.kept_show import KeepRead

logger = logging.getLogger(__name__)

router = APIRouter()


class _Shown(BaseModel):
    """An item as the page showed it: its season number, None for a film, and its size."""

    model_config = ConfigDict(extra="forbid")
    season: int | None = None
    bytes: int


class _KeptAsRead(BaseModel):
    """The keeps of a kept item and of its show as the person deleting it read them."""

    own: KeepRead | None = None
    show: KeepRead | None = None

    def read(self) -> KeepsAsRead:
        return KeepsAsRead(
            self.own.row() if self.own else None, self.show.row() if self.show else None
        )


class _DeleteBody(BaseModel):
    """Optional: the other seasons of the same show to delete with this one, a yes to delete
    a title that is playing now, by id the keeps the person was told of and deletes over all the same,
    that the whole show is meant, so that nothing more of it is wanted after, that the person was
    told its new episodes end with it, and by id what the person was shown of each item, which are
    then deleted only while every one still is that."""

    model_config = ConfigDict(extra="forbid")
    seasons: list[str] = Field(default_factory=list, max_length=MAX_SEASONS)
    even_if_playing: bool = False
    even_if_kept: dict[str, _KeptAsRead] = Field(default_factory=dict, max_length=MAX_SEASONS + 1)
    whole_show: bool = False
    ends_following: bool = False
    shown: dict[str, _Shown] | None = Field(default=None, max_length=MAX_SEASONS + 1)


def _refusal_response(refused: DeleteRefused) -> JSONResponse:
    response = respond_err(
        refused.error, status=refused.status, message=refused.message, **refused.extra
    )
    if not refused.deleted:
        return response
    body = json.loads(bytes(response.body))
    body["deleted"] = refused.deleted
    return JSONResponse(body, status_code=response.status_code)


@router.post("/api/media/{media_id}/delete")
def api_media_delete(
    media_id: str,
    request: Request,
    body: _DeleteBody | None = None,
    username: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    """Delete a media item; with ``seasons``, other seasons of its show too.

    The checks, their order and the delete are those of `delete_confirm`; a refusal or an
    unconfirmed delete answers with its status and lists the ids already deleted.
    """
    body = body or _DeleteBody()
    conn = get_db()
    ids = list(dict.fromkeys([media_id, *(s for s in body.seasons if s != media_id)]))
    shown = None
    if body.shown is not None:
        shown = {each: Shown(was.season, was.bytes) for each, was in body.shown.items()}
    try:
        result = delete_confirm(
            conn,
            DeletePlan(
                ids=tuple(ids),
                digest=None,
                shown=shown,
                whole_show=body.whole_show,
                ends_following=body.ends_following,
            ),
            user=username,
            # get_current_admin has already refused anyone who is not an admin.
            role="admin",
            via="web",
            reauthed=has_recent_reauth(conn, session_token, username),
            even_if_playing=body.even_if_playing,
            secret_key=request.app.state.config.secret_key,
            session_key=session_token,
            even_if_kept={each: was.read() for each, was in body.even_if_kept.items()},
        )
    except DeleteRefused as refused:
        # Only an admin gets here, so an unknown id can be told for what it is: a title that has
        # left the library, which the page says as such rather than as a delete that failed.
        if refused.error == "forbidden" and refused.message is None:
            refused = DeleteRefused(None, status=403, error="not_in_library")
        return _refusal_response(refused)
    return respond_ok({"id": result.id, "ids": result.ids, "message": result.message})
