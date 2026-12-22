"""The storage meter's and panel's JSON endpoints.

View-model shaping lives in _data (the meter and the Storage tab), _lists (the other tabs) and
_poster_fanout. Every query lives in mediaman.web.repository.dashboard, so no SQL belongs here.
"""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.platform.db import get_db
from mediaman.shared.format import format_bytes
from mediaman.web.repository.dashboard import fetch_notices, fetch_reclaimed_chart
from mediaman.web.responses import respond_err
from mediaman.web.routes.dashboard import eviction
from mediaman.web.routes.dashboard._data import (
    StorageUnread,
    meter_stats,
    read_storage,
    space_stats,
)
from mediaman.web.routes.dashboard._lists import evicted_list, heaviest, reclaimable_lines

logger = logging.getLogger(__name__)

router = APIRouter()
router.include_router(eviction.router)


def _unread() -> JSONResponse:
    """The answer while the disks have told nothing yet: the page asks again."""
    return respond_err("busy", status=503)


@router.get("/api/dashboard/stats")
def api_dashboard_stats(
    request: Request, username: str = Depends(get_current_admin)
) -> JSONResponse:
    try:
        return JSONResponse(space_stats(get_db(), request.app.state.config.secret_key))
    except StorageUnread:
        return _unread()


@router.get("/api/dashboard/reclaimable")
def api_dashboard_reclaimable(
    request: Request,
    limit: int = Query(5, ge=1, le=100),
    username: str = Depends(get_current_admin),
) -> JSONResponse:
    """The line on each disk in eviction order, *limit* titles of each, with the skipped titles."""
    conn = get_db()
    cfg = read_eviction_config(conn)
    try:
        st, _fresh = read_storage(request.app.state.config.secret_key, cfg)
    except StorageUnread:
        return _unread()
    return JSONResponse(reclaimable_lines(conn, st, cfg, fetch_notices(conn), limit))


@router.get("/api/dashboard/heaviest")
def api_dashboard_heaviest(
    request: Request,
    kind: Literal["movie", "tv", "anime"],
    limit: int = Query(8, ge=1, le=100),
    part: Literal["room", "stays"] | None = None,
    username: str = Depends(get_current_admin),
) -> JSONResponse:
    """The titles of a kind that take most room, each with whether it is kept or may go; *part*
    keeps only those with some of them reclaimable, or some of them staying."""
    conn = get_db()
    try:
        st, _fresh = read_storage(request.app.state.config.secret_key, read_eviction_config(conn))
    except StorageUnread:
        return _unread()
    return JSONResponse(heaviest(conn, st, kind, limit, part))


@router.get("/api/dashboard/evicted")
def api_dashboard_evicted(
    request: Request, username: str = Depends(get_current_admin)
) -> JSONResponse:
    """What was evicted in the last 7 days, grouped by day and by what the room was for."""
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    return JSONResponse(evicted_list(conn, secret_key, read_eviction_config(conn), username))


@router.get("/api/dashboard/reclaimed-chart")
def api_dashboard_reclaimed_chart(username: str = Depends(get_current_admin)) -> JSONResponse:
    """Return weekly reclaimed space by ISO week: {week: 'YYYY-WNN', reclaimed_bytes: int,
    reclaimed: str}.
    """
    conn = get_db()
    weeks = fetch_reclaimed_chart(conn, limit=12)

    data = [
        {
            "week": w.week,
            "reclaimed_bytes": w.reclaimed_bytes,
            "reclaimed": format_bytes(w.reclaimed_bytes),
        }
        for w in weeks
    ]
    return JSONResponse({"weeks": data})


__all__ = [
    "meter_stats",
    "router",
    "space_stats",
]
