"""The titles still missing because of a quality setting, for an admin.

Absent (404) while the engine gate is off, as the other engine settings routes are.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.downloads import titles
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc
from mediaman.web.responses import respond_ok
from mediaman.web.routes.settings.engine_common import require_engine

router = APIRouter(
    prefix="/api/engine", dependencies=[Depends(require_engine), Depends(get_current_admin)]
)


@router.get("/turned-down")
def turned_down_titles() -> JSONResponse:
    from mediaman.domain.engine.search import turned_down

    conn = get_db()
    now = now_utc()
    found = turned_down.kept_out(conn, now)
    if found["items"]:
        _add_looks(found["items"], titles.standing(conn), now)
    return respond_ok(found)


def _add_looks(items: list[dict[str, object]], built: titles.Built, now: datetime) -> None:
    """Say of each title how many minutes ago it was looked for, in how many it is next and
    what its poster is, as the Downloads list has them."""
    rows = {row.item["key"]: row for row in built.rows}
    for item in items:
        row = rows.get(str(item["ref"]).removeprefix("tmdb-"))
        its = row.parts if row else ()
        item["poster"] = (row.item.get("poster_url") if row else None) or None
        last = max((p.last_look for p in its if p.last_look), default=None)
        due = min((p.next_look for p in its if p.next_look), default=None)
        item["looked"] = None if last is None else _minutes(now - last)
        item["next"] = None if due is None else _minutes(due - now)


def _minutes(span: timedelta) -> int:
    return max(0, int(span.total_seconds() // 60))
