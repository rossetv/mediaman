"""A person's taste portrait, theirs alone: shown in Profile, with their own note to it and the
styles of it they chose more or less of; and the picks they open, which it is partly made from.

Every route reads and writes only the signed-in person's own rows: there is no way to name
anyone else's.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from starlette.responses import Response

from mediaman.core.format import format_day_month
from mediaman.core.time import now_utc, parse_iso_strict_utc
from mediaman.db import get_db, open_thread_connection
from mediaman.services.openai.client import OpenAIUnavailable
from mediaman.services.openai.recommendations.history_digest import NOTE_MAX_LEN
from mediaman.services.openai.recommendations.pick_outcomes import record_open
from mediaman.services.openai.recommendations.plays import marked_titles, person_plays
from mediaman.services.openai.recommendations.styles import KEY_MAX, KEY_PATTERN, set_choice
from mediaman.services.openai.recommendations.taste_portrait import (
    ask_update,
    make_portrait,
    person_styles,
    read_portrait,
    save_note,
)
from mediaman.services.rate_limit import RateLimiter
from mediaman.web.auth.middleware import get_current_user
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.repository.search_assist import user_id_of
from mediaman.web.responses import not_found, rate_limited, respond_err, respond_ok

logger = logging.getLogger(__name__)

router = APIRouter()

# Who has their portrait being made now, at their asking.
_making: set[str] = set()
_making_lock = threading.Lock()

_STYLE_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")


def _has_history(conn: sqlite3.Connection, username: str, has_portrait: bool) -> bool:
    """Whether *username* has enough of a history for a portrait to be made of it."""
    if has_portrait or person_plays(conn, username):
        return True
    return bool(marked_titles(conn, username, []))


def taste_context(conn: sqlite3.Connection, username: str, now: datetime) -> dict[str, object]:
    """What the Profile view of *username*'s portrait shows."""
    stored = read_portrait(conn, username)
    made = parse_iso_strict_utc(stored.made_at) if stored.made_at else None
    with _making_lock:
        updating = username in _making
    has_history = _has_history(conn, username, stored.portrait is not None)
    return {
        "portrait": stored.portrait,
        "made_at": stored.made_at,
        "made": format_day_month(made, long_month=True) if made else "",
        "note": stored.note,
        "updating": updating,
        "has_history": has_history,
    }


def _render(request: Request, username: str) -> Response:
    templates = cast(Jinja2Templates, request.app.state.templates)
    response = templates.TemplateResponse(
        request, "panes/_taste.html", {"taste": taste_context(get_db(), username, now_utc())}
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response


@router.get("/api/account/taste", response_class=HTMLResponse)
def api_taste(request: Request, username: str = Depends(get_current_user)) -> Response:
    """The signed-in person's portrait, as Profile shows it."""
    return _render(request, username)


def _run(db_path: str, secret_key: str, username: str) -> None:
    conn = open_thread_connection(db_path)
    try:
        make_portrait(conn, username, now_utc(), secret_key=secret_key, requested_by="person")
    except OpenAIUnavailable:
        pass  # the client has said why in one line
    except Exception:  # rationale: background job; their last portrait stays
        logger.exception("Making a person's taste portrait failed")
    finally:
        conn.close()
        with _making_lock:
            _making.discard(username)


def keep_note(
    request: Request, conn: sqlite3.Connection, username: str, note: str
) -> tuple[str, bool]:
    """Keep *note* as the person's own, and have their portrait made again from it when that
    may be done now; else at the next scan. The note as kept, and whether an update began."""
    now = now_utc()
    kept, changed = save_note(conn, username, note, now)
    secret_key = request.app.state.config.secret_key
    updating = changed and ask_update(conn, username, now, secret_key)
    if updating:
        with _making_lock:
            _making.add(username)
        threading.Thread(
            target=_run,
            args=(request.app.state.db_path, secret_key, username),
            name="taste-portrait",
            daemon=True,
        ).start()
    return kept, updating


@router.put("/api/account/taste/note")
async def api_taste_note(
    request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """Keep what the person added or corrected, and have their portrait made again from it
    when that may be done now; else at the next scan."""
    try:
        body = await request.json()
    except ValueError:
        return respond_err("invalid_json", status=400)
    note = body.get("note") if isinstance(body, dict) else None
    if not isinstance(note, str) or len(note) > NOTE_MAX_LEN * 2:
        return respond_err("invalid_note", status=400)
    kept, updating = keep_note(request, get_db(), username, note)
    return respond_ok({"note": kept, "updating": updating})


# --- Styles ----------------------------------------------------------------------


@router.get("/api/account/taste/styles")
def api_taste_styles(username: str = Depends(get_current_user)) -> JSONResponse:
    """The person's styles, each with the More of or Less of they chose for it."""
    conn = get_db()
    stored = read_portrait(conn, username)
    return respond_ok(
        {
            "styles": [s.shown() for s in person_styles(conn, username)],
            "portrait_at": stored.made_at,
            "thin": not _has_history(conn, username, stored.portrait is not None),
        }
    )


class _ChoiceBody(BaseModel):
    """A choice of a style. The page may send the style's name and anchors as it shows them;
    those kept are the server's own."""

    model_config = ConfigDict(extra="ignore")
    choice: Annotated[StrictInt, Field(ge=-1, le=1)]


StyleKey = Annotated[str, Path(pattern=KEY_PATTERN, max_length=KEY_MAX)]


@router.put("/api/account/taste/styles/{key}")
def api_taste_style_choice(
    key: StyleKey, body: _ChoiceBody, username: str = Depends(get_current_user)
) -> JSONResponse:
    """Keep the person's More of (1) or Less of (-1) one of their styles; 0 clears it. It
    takes effect in their next picks and answers, with no new portrait."""
    if not _STYLE_LIMITER.check(username):
        return rate_limited(refusal(_STYLE_LIMITER, username))
    conn = get_db()
    user_id = user_id_of(conn, username)
    style = next((s for s in person_styles(conn, username) if s.key == key), None)
    if user_id is None or style is None:
        return not_found()
    set_choice(conn, user_id, key, style.name, style.anchors, body.choice, now_utc())
    return respond_ok({"key": key, "choice": body.choice})


@router.post("/api/watch/picks/{pick_id}/opened")
def api_pick_opened(pick_id: int, username: str = Depends(get_current_user)) -> JSONResponse:
    """Note that the person opened the card of one of their own picks."""
    if not record_open(get_db(), username, pick_id, now_utc()):
        return respond_err("not_found", status=404)
    return respond_ok({})
