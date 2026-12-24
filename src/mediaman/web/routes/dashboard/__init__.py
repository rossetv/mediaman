"""The storage meter's and panel's JSON endpoints.

View-model shaping lives in _data (the meter and the Storage tab), _lists (the other tabs) and
_poster_fanout. Every query lives in mediaman.web.repository.dashboard, so no SQL belongs here.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.line import Storage, eviction_day, scan_zone
from mediaman.platform.db import get_db, open_thread_connection
from mediaman.shared.format import format_bytes
from mediaman.shared.time import now_utc
from mediaman.web.repository.dashboard import (
    StorageMark,
    fetch_delete_question,
    fetch_notices,
    fetch_reclaimed_chart,
    last_press,
    storage_mark,
)
from mediaman.web.routes.dashboard import eviction
from mediaman.web.routes.dashboard._data import (
    DISKS_SILENT,
    Plays,
    Reading,
    space_reading,
    what_plays,
)
from mediaman.web.routes.dashboard._lists import evicted_list, heaviest, reclaimable_lines
from mediaman.web.routes.dashboard._one_read import KeptRead, StillReading

logger = logging.getLogger(__name__)

router = APIRouter()
router.include_router(eviction.router)


_making = threading.Lock()


def _without_lines(found: Reading) -> Reading:
    """What stays of a reading nobody asks after: the figures every page shows."""
    return found._replace(lines=None)


def _storage_mark(conn: sqlite3.Connection) -> StorageMark:
    day = eviction_day(now_utc(), scan_zone(conn))
    return storage_mark(conn, engine_mode(), read_eviction_config(conn), day)


def _kept_reading(
    request: Request, username: str, plays: Plays | None = None
) -> tuple[Reading, bool, bool]:
    """The one reading of the disks the figures and lists answer from (``KeptRead``). For show
    only: whatever deletes, evicts or asks before a delete reads for itself.

    With *plays*, what plays now, the answer is for a list: its lines show that, the titles that
    arrived today and the asker's last press, or it was read since the ask.
    """
    conn, state = get_db(), request.app.state
    secret_key = state.config.secret_key

    def read() -> tuple[StorageMark, Plays, Reading]:
        with contextlib.closing(open_thread_connection(state.db_path)) as own:
            mark = _storage_mark(own)
            found = space_reading(own, secret_key)
            return mark, found.plays, found

    with _making:
        if getattr(state, "storage_answer", None) is None:
            state.storage_answer = KeptRead(_without_lines)
    kept_read: KeptRead[StorageMark, Reading] = state.storage_answer
    now, pressed = _storage_mark(conn), last_press(conn, username)

    def shows(mark: StorageMark) -> bool:
        if mark.settings != now.settings or mark.last_line < pressed:
            return False
        return plays is None or mark.arrived == now.arrived

    try:
        return kept_read.get(now, shows, read, plays=plays)
    except StillReading as exc:
        # Told apart from a reading that failed: the page goes on showing that it loads.
        raise HTTPException(503, {"reading": True}) from exc
    except TimeoutError as exc:
        raise HTTPException(503, DISKS_SILENT) from exc


@router.get("/api/dashboard/stats")
def api_dashboard_stats(
    request: Request, username: str = Depends(get_current_admin)
) -> JSONResponse:
    """The storage figures, the kept ones at once: every admin page asks for them.

    ``reading`` says that newer ones are on their way, ``outdated`` that these do not show what
    the asker did last; only then, and with none kept, does the ask wait, for a moment.
    """
    found, reading, outdated = _kept_reading(request, username)
    return JSONResponse({**found.stats, "reading": reading, "outdated": outdated})


def _lines(request: Request, username: str) -> tuple[Storage, bool]:
    """The disks' lines for a list, and whether newer ones are on their way."""
    plays = what_plays(get_db(), request.app.state.config.secret_key)
    found, reading, _ = _kept_reading(request, username, plays)
    assert found.lines is not None  # only a reading with its lines shows what plays
    return found.lines, reading


@router.get("/api/dashboard/reclaimable")
def api_dashboard_reclaimable(
    request: Request,
    limit: int = Query(5, ge=1, le=100),
    username: str = Depends(get_current_admin),
) -> JSONResponse:
    """The line on each disk in eviction order, *limit* titles of each, with the skipped titles."""
    st, reading = _lines(request, username)
    conn = get_db()
    cfg = read_eviction_config(conn)
    lines = reclaimable_lines(conn, st, cfg, fetch_notices(conn), limit)
    return JSONResponse({**lines, "reading": reading})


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
    st, reading = _lines(request, username)
    titles = heaviest(get_db(), st, kind, limit, part, also or ())
    return JSONResponse({**titles, "reading": reading})


@router.get("/api/dashboard/delete-question")
def api_dashboard_delete_question(
    media_id: Annotated[str | None, Query(max_length=256)] = None,
    show: Annotated[str | None, Query(max_length=256)] = None,
    username: str = Depends(get_current_admin),
) -> JSONResponse:
    """What a Delete of a film (*media_id*) or a *show* in the panel would take, read for the
    press that asks and never from the kept reading: none once it has left the library."""
    items = fetch_delete_question(get_db(), media_id, show)
    return JSONResponse({"items": [item._asdict() for item in items]})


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
]
