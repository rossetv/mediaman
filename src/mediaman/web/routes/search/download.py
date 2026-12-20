from __future__ import annotations

import unicodedata
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import Field, field_validator

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions.requests import (
    DOWNLOAD_ADMIN_LIMITER as _DOWNLOAD_ADMIN_LIMITER,
)
from mediaman.domain.media_actions.requests import (
    DOWNLOAD_IP_LIMITER as _DOWNLOAD_IP_LIMITER,
)
from mediaman.domain.media_actions.requests import (
    AddResult,
    _download_dedup,
    _reset_download_dedup_for_tests,
)
from mediaman.domain.media_actions.seasons import SeasonPicks
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip
from mediaman.web.responses import respond_failure
from mediaman.web.routes._ids import TMDB_ID_MAX

__all__ = [
    "_DOWNLOAD_ADMIN_LIMITER",
    "_DOWNLOAD_IP_LIMITER",
    "_download_dedup",
    "_reset_download_dedup_for_tests",
    "api_download",
    "router",
]


class _DownloadRequest(SeasonPicks):
    """Body schema for POST /api/search/download. media_type is limited to the two handled
    values and the title to 256 chars.
    """

    media_type: Literal["movie", "tv"]
    tmdb_id: int = Field(ge=1, le=TMDB_ID_MAX)
    title: str = Field(max_length=256)

    @field_validator("title")
    @classmethod
    def _one_line(cls, title: str) -> str:
        # A line break would end the subject line of the mail sent when it arrives.
        if any(unicodedata.category(c) == "Cc" for c in title):
            raise ValueError("A title can’t hold a line break or other control character.")
        return title


router = APIRouter()


def respond(result: AddResult) -> JSONResponse:
    """The web's answer for *result*."""
    if result.ok:
        return JSONResponse({"ok": True, "message": result.message, **result.extra})
    return respond_failure(result.message, status=result.status, **result.extra)


def _check_rate_limits(admin: str, request: Request) -> JSONResponse | None:
    over = media_requests.check_limits(admin, get_client_ip(request))
    return None if over is None else respond(over)


@router.post("/api/search/download")
def api_download(
    body: _DownloadRequest, request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    return respond(
        media_requests.add_title(
            get_db(),
            kind=body.media_type,
            tmdb_id=body.tmdb_id,
            seasons=body,
            user=username,
            via="web",
            title=body.title,
            secret_key=request.app.state.config.secret_key,
            client_ip=get_client_ip(request),
        )
    )
