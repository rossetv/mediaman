from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from typing import Annotated

import requests
from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse

from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.ai.picks import user_picks
from mediaman.domain.ai.picks.repository import (
    SuggestionDetail,
    fetch_suggestion_by_id,
    mark_downloaded,
)
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions.seasons import SeasonPicks
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.time import now_iso
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import respond_failure

logger = logging.getLogger(__name__)

router = APIRouter()

# The largest whole number SQLite takes.
_RowId = Annotated[int, Path(ge=1, le=2**63 - 1)]

_DOWNLOAD_ACTION_LIMITER = RateLimiter(
    max_attempts=30, window_seconds=60, max_per_day=500, key="actor"
)


@router.post("/api/recommended/{recommendation_id}/download")
def api_download_recommendation(
    recommendation_id: _RowId,
    request: Request,
    body: SeasonPicks | None = None,
    username: str = Depends(get_current_user),
) -> JSONResponse:
    if not _DOWNLOAD_ACTION_LIMITER.check(username):
        return respond_failure(refusal(_DOWNLOAD_ACTION_LIMITER, username), status=429)
    conn = get_db()
    row = fetch_suggestion_by_id(conn, recommendation_id)
    return _download(
        conn,
        request,
        username,
        row,
        lambda: mark_downloaded(conn, recommendation_id, now_iso()),
        body or SeasonPicks(),
    )


@router.post("/api/watch/picks/{pick_id}/download")
def api_download_pick(
    pick_id: _RowId,
    request: Request,
    body: SeasonPicks | None = None,
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """Download one of the person's own picks; anyone else's is not found."""
    if not _DOWNLOAD_ACTION_LIMITER.check(username):
        return respond_failure(refusal(_DOWNLOAD_ACTION_LIMITER, username), status=429)
    conn = get_db()
    row = user_picks.fetch_pick(conn, username, pick_id)
    return _download(
        conn,
        request,
        username,
        row,
        lambda: user_picks.mark_downloaded(conn, username, pick_id, now_iso()),
        body or SeasonPicks(),
    )


def _download(
    conn: sqlite3.Connection,
    request: Request,
    username: str,
    row: SuggestionDetail | None,
    mark: Callable[[], None],
    picks: SeasonPicks,
) -> JSONResponse:
    if not row:
        return respond_failure("Recommendation not found", status=404)

    if not row.tmdb_id:
        noun = "film" if row.media_type == "movie" else "show"
        return respond_failure(f"There’s no TMDB id for this {noun}.", status=200)

    try:
        result = media_requests.add_title(
            conn,
            kind="movie" if row.media_type == "movie" else "tv",
            tmdb_id=row.tmdb_id,
            seasons=picks,
            user=username,
            via="web",
            title=media_requests.sanitise_title(row.title),
            secret_key=request.app.state.config.secret_key,
            # The caller's own limiter has run already.
            limited=False,
            ask_held=False,
            mark=mark,
        )
    except SafeHTTPError as exc:
        logger.exception(
            "Failed to add recommendation '%s': HTTP %s",
            row.title,
            exc.status_code,
        )
        return respond_failure("Couldn’t add it to downloads. Try again.", status=502)
    except (requests.RequestException, ArrError, ValueError):
        logger.exception("Failed to add recommendation '%s'", row.title)
        return respond_failure("Couldn’t add it to downloads. Try again.", status=502)
    if result.ok:
        return JSONResponse({"ok": True, "message": result.message, **result.extra})
    # A service that cannot be asked, or does not know the show, is answered 200 here: only the
    # "ok" says it was asked for.
    if result.reason in ("not_configured", "not_found", "no_tvdb"):
        return respond_failure(result.message, status=200)
    if result.reason in ("refused", "unanswered") and result.status in (502, 503):
        return respond_failure("Couldn’t add it to downloads. Try again.", status=502)
    return respond_failure(result.message, status=result.status, **result.extra)
