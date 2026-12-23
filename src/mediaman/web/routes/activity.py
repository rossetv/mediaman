"""The Activity tab's JSON: the server now, every two seconds while the tab is open, and its
history over a period. Admins only."""

from __future__ import annotations

import sqlite3
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.library.activity import SAMPLER, history, live_payload, measures
from mediaman.domain.library.activity.sampler import LIVE_EVERY, LIVE_SECONDS, Reading
from mediaman.domain.library.scanner.scheduler import watch_activity
from mediaman.platform.db import get_db
from mediaman.web.responses import respond_err
from mediaman.web.routes.downloads_strip import small_poster
from mediaman.web.routes.poster.title_art import title_art

router = APIRouter()


def _posters(conn: sqlite3.Connection, reading: Reading) -> list[str | None]:
    """The picture of what each session plays, in the order the sessions are told: a film's,
    or an episode's show's, by Plex's own key; None where the library does not hold it."""
    keys = []
    for session in reading.sessions:
        show = session.media == "episode"
        key = session.show_key if show else session.rating_key
        column = "show_rating_key" if show else "id"
        held = (
            key
            and conn.execute(
                f"SELECT 1 FROM media_items WHERE {column} = ? LIMIT 1",  # nosec B608
                (key,),
            ).fetchone()
        )
        keys.append(key if held else "")
    keys += [key for _, key in reading.own]
    return [small_poster(title_art(key)["poster_url"]) if key else None for key in keys]


@router.get("/api/activity")
def api_activity(
    request: Request, known: bool = False, username: str = Depends(get_current_admin)
) -> JSONResponse:
    """The server now; with *known*, what needs no wait for a source or the engine."""
    watch_activity()
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    if known:
        reading = SAMPLER.known(conn, secret_key, now=time.time())
    else:
        reading = SAMPLER.read(conn, secret_key, max_age=LIVE_EVERY * 0.75, now=time.time())
    live = SAMPLER.recent()
    # A tab just opened has seconds of its own: the minute before comes from the history.
    first = float(live[0]["at"]) if live else reading.at  # type: ignore[arg-type]
    kept = history.rows(conn, 0, reading.at - LIVE_SECONDS, first - history.STEP / 2)
    body = live_payload(conn, secret_key, reading, kept + live, known=known)
    for session, poster in zip(body["sessions"], _posters(conn, reading), strict=True):  # type: ignore[call-overload]
        session["poster"] = poster
    return JSONResponse(body)


@router.get("/api/activity/history")
def api_activity_history(
    period: str = "1h", username: str = Depends(get_current_admin)
) -> JSONResponse:
    if period not in history.PERIODS:
        return respond_err("unknown_period", status=400)
    watch_activity()
    conn = get_db()
    now = time.time()
    return JSONResponse(
        {
            "period": period,
            "now": now,
            "since": history.since(conn),
            "step": history.PERIODS[period][2],
            "points": [
                measures.told(point, SAMPLER.mem_total)
                for point in history.period(conn, period, now)
            ],
        }
    )
