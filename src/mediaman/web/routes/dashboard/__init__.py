"""The storage meter's and panel's JSON endpoints.

View-model shaping lives in _data (the meter and the Storage tab), _lists (the other tabs) and
_poster_fanout. Every query lives in mediaman.web.repository.dashboard, so no SQL belongs here.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.line import eviction_day, scan_zone
from mediaman.platform.db import get_db, open_thread_connection
from mediaman.shared.format import format_bytes
from mediaman.shared.time import now_utc
from mediaman.web.repository.dashboard import (
    StorageMark,
    fetch_notices,
    fetch_reclaimed_chart,
    last_press,
    storage_mark,
)
from mediaman.web.routes.dashboard import eviction
from mediaman.web.routes.dashboard._data import DISKS_SILENT, read_storage, space_stats
from mediaman.web.routes.dashboard._lists import evicted_list, heaviest, reclaimable_lines
from mediaman.web.routes.dashboard._one_read import KeptRead

logger = logging.getLogger(__name__)

router = APIRouter()
router.include_router(eviction.router)


@router.get("/api/dashboard/stats")
def api_dashboard_stats(
    request: Request, username: str = Depends(get_current_admin)
) -> JSONResponse:
    """The storage figures, the kept ones at once (``KeptRead``): every admin page asks for them.

    ``reading`` says that newer ones are on their way, ``outdated`` that these do not show what
    the asker did last; only then, and with none kept, does the ask wait, for a moment.
    """
    conn, state = get_db(), request.app.state
    secret_key = state.config.secret_key

    def mark(of: sqlite3.Connection) -> StorageMark:
        day = eviction_day(now_utc(), scan_zone(of))
        return storage_mark(of, engine_mode(), read_eviction_config(of), day)

    def read() -> tuple[StorageMark, dict[str, object]]:
        with contextlib.closing(open_thread_connection(state.db_path)) as own:
            return mark(own), space_stats(own, secret_key)

    if getattr(state, "storage_answer", None) is None:
        state.storage_answer = KeptRead()
    now, pressed = mark(conn), last_press(conn, username)
    try:
        answer, reading, outdated = state.storage_answer.get(
            now, lambda kept: kept.settings == now.settings and kept.last_line >= pressed, read
        )
    except TimeoutError as exc:
        raise HTTPException(503, DISKS_SILENT) from exc
    return JSONResponse({**answer, "reading": reading, "outdated": outdated})


@router.get("/api/dashboard/reclaimable")
def api_dashboard_reclaimable(
    request: Request,
    limit: int = Query(5, ge=1, le=100),
    username: str = Depends(get_current_admin),
) -> JSONResponse:
    """The line on each disk in eviction order, *limit* titles of each, with the skipped titles."""
    conn = get_db()
    cfg = read_eviction_config(conn)
    st = read_storage(conn, request.app.state.config.secret_key, cfg)
    return JSONResponse(reclaimable_lines(conn, st, cfg, fetch_notices(conn), limit))


@router.get("/api/dashboard/heaviest")
def api_dashboard_heaviest(
    request: Request,
    kind: Literal["movie", "tv", "anime"],
    limit: int = Query(8, ge=1, le=100),
    part: Literal["room", "stays"] | None = None,
    also: Annotated[list[str] | None, Query()] = None,
    username: str = Depends(get_current_admin),
) -> JSONResponse:
    """The titles of a kind that take most room, each with whether it is kept or may go; *part*
    keeps only those with some of them reclaimable, or some of them staying, and *also* names
    ones to list though others take more."""
    conn = get_db()
    st = read_storage(conn, request.app.state.config.secret_key, read_eviction_config(conn))
    return JSONResponse(heaviest(conn, st, kind, limit, part, also or ()))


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
    "router",
    "space_stats",
]
