"""A person's taste portrait, theirs alone: shown in the check-in, with their own note to it and
the styles of it they chose more or less of; what they answered when mediaman did not know them
yet; and the picks they open, which it is partly made from.

Every route reads and writes only the signed-in person's own rows: there is no way to name
anyone else's.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from starlette.responses import Response

from mediaman.core.format import format_day_month
from mediaman.core.time import now_utc, parse_iso_strict_utc
from mediaman.db import get_db, open_thread_connection
from mediaman.services.ai.budget import resumes
from mediaman.services.ai.call import key_state
from mediaman.services.infra import get_bool_setting
from mediaman.services.media_meta.tmdb import TmdbClient
from mediaman.services.openai.client import OpenAIUnavailable
from mediaman.services.openai.recommendations import personal, user_picks
from mediaman.services.openai.recommendations.history_digest import NOTE_MAX_LEN
from mediaman.services.openai.recommendations.pick_outcomes import record_open
from mediaman.services.openai.recommendations.plays import marked_titles, person_plays
from mediaman.services.openai.recommendations.styles import (
    KEY_MAX,
    KEY_PATTERN,
    POSTER_SIZE,
    Anchor,
    Choice,
    read_choices,
    set_choice,
    slug,
)
from mediaman.services.openai.recommendations.taste_chat import (
    MESSAGE_MAX,
    add_exchange,
    answer_message,
    read_chat,
    tidy_message,
)
from mediaman.services.openai.recommendations.taste_portrait import (
    Held,
    Lane,
    Offer,
    Stored,
    ask_update,
    choices_moved,
    fill_anchors,
    lookup_due,
    make_portrait,
    mark_seen,
    person_styles,
    read_portrait,
    save_note,
    taken_in,
    update_held,
    updating_by,
)
from mediaman.services.openai.recommendations.user_picks import RefreshState, refresh_state
from mediaman.services.rate_limit import RateLimiter
from mediaman.services.watch_catalog import GENRES, library_titles, tmdb_image_url
from mediaman.web.auth.middleware import get_current_user
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.repository import search_assist as assist
from mediaman.web.repository.search_assist import user_id_of
from mediaman.web.responses import not_found, rate_limited, respond_err, respond_ok
from mediaman.web.routes.recommended.own import _run as _run_own_picks
from mediaman.web.routes.recommended.own import my_refresh
from mediaman.web.routes.search.assist import of_another

logger = logging.getLogger(__name__)

router = APIRouter()

_STYLE_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")

# The people whose portrait's anchors are being looked up now.
_FILLING: set[str] = set()
_FILLING_LOCK = threading.Lock()


def _has_history(conn: sqlite3.Connection, username: str, has_portrait: bool) -> bool:
    """Whether *username* has enough of a history for a portrait to be made of it."""
    if has_portrait or person_plays(conn, username):
        return True
    return bool(marked_titles(conn, username, []))


def _newer(at: str | None, than: str | None) -> bool:
    later, earlier = parse_iso_strict_utc(at or ""), parse_iso_strict_utc(than or "")
    return later is not None and earlier is not None and later > earlier


def _update_owed(conn: sqlite3.Connection, username: str, stored: Stored) -> bool:
    """Whether the person's note is newer than their portrait, or their choices of styles are
    not those it was made from, so an update of it is owed."""
    if stored.note_at and not stored.made_at:
        return True
    user_id = user_id_of(conn, username)
    chosen = {c.key: c.choice for c in read_choices(conn, user_id)} if user_id is not None else {}
    return _newer(stored.note_at, stored.made_at) or choices_moved(stored, chosen)


def _update_state(
    conn: sqlite3.Connection, username: str, stored: Stored, now: datetime, key_ok: bool
) -> tuple[str | None, Held | None]:
    """Who began the new portrait of *username* being made, "scan" or "person"; when none is
    and their note or their choices of styles wait for one, why it waits and until when."""
    if (by := updating_by(conn, username, now)) is not None:
        return by, None
    if not _update_owed(conn, username, stored):
        return None, None
    if not key_ok:
        return None, Held("off")
    return None, update_held(conn, username, now)


def _updating(by: str | None, held: Held | None) -> dict[str, object]:
    """Whether a new portrait is being made and who began it, and why one waits, as sent."""
    return {
        "updating": by is not None,
        "updating_by": by,
        "held": held.shown() if held else None,
    }


def _style(
    style: Lane | Offer, choices: dict[str, Choice], taken: set[str], shares: dict[str, int] | None
) -> dict[str, object]:
    found = {a.title.casefold(): a for a in style.found}
    shown: dict[str, object] = {"key": style.key, "name": style.name}
    if isinstance(style, Lane):
        shown |= {
            "share": style.share,
            "loves": style.loves,
            "was_share": shares.get(style.key) if shares else None,
            # Only a lane that a portrait before this one did not have.
            "new": shares is not None and style.key not in shares,
        }
    chosen = choices.get(style.key)
    shown["choice"] = chosen.choice if chosen else 0
    shown["taken"] = style.key in taken
    shown["anchors"] = [
        found[t.casefold()].shown() if t.casefold() in found else {"title": t, "poster": None}
        for t in style.anchors
    ]
    return shown


def taste_view(
    conn: sqlite3.Connection, username: str, now: datetime, *, key_ok: bool = True
) -> dict[str, object]:
    """*username*'s portrait as data, and where its next update stands. *key_ok*: whether the
    AI key works, else an update waiting is held as off."""
    stored = read_portrait(conn, username)
    portrait = stored.portrait
    by, held = _update_state(conn, username, stored, now, key_ok)
    shown = None
    if portrait is not None and stored.made_at:
        user_id = user_id_of(conn, username)
        choices = {c.key: c for c in read_choices(conn, user_id)} if user_id is not None else {}
        taken = taken_in(stored, choices)
        made = parse_iso_strict_utc(stored.made_at)
        shown = {
            "made_at": stored.made_at,
            "made_by": stored.made_by,
            "made": format_day_month(made, long_month=True) if made else "",
            "summary": portrait.summary,
            "lanes": [_style(lane, choices, taken, stored.prev_shares) for lane in portrait.lanes],
            "offers": [_style(offer, choices, taken, None) for offer in portrait.offers],
            "avoid": list(portrait.avoid),
            "stretch": {"note": portrait.stretch, "appetite": portrait.appetite},
        }
    return {
        "has_history": _has_history(conn, username, portrait is not None),
        "portrait": shown,
        **_updating(by, held),
        "seen_made_at": stored.seen_made_at,
        "note": stored.note,
    }


def _fill(db_path: str, secret_key: str, username: str) -> None:
    conn = None
    try:
        conn = open_thread_connection(db_path)
        fill_anchors(conn, username, secret_key)
    except Exception:  # rationale: background job; the portrait stays as it was
        logger.exception("Finding the anchors of a person's taste portrait failed")
    finally:
        if conn is not None:
            conn.close()
        with _FILLING_LOCK:
            _FILLING.discard(username)


def _fill_owed(request: Request, conn: sqlite3.Connection, username: str) -> bool:
    """Have the anchors of *username*'s portrait looked up when some are still to be and the
    last try was a while ago, away from the request so the page does not wait on TMDB; whether
    they are being looked up now, so the page reads them again soon."""
    with _FILLING_LOCK:
        if username in _FILLING:
            return True
    portrait = read_portrait(conn, username).portrait
    if portrait is None or not lookup_due(portrait, now_utc()):
        return False
    secret_key = request.app.state.config.secret_key
    if TmdbClient.from_db(conn, secret_key) is None:
        return False
    with _FILLING_LOCK:
        if username in _FILLING:
            return True
        # A lookup may have ended and kept its anchors since the first read.
        portrait = read_portrait(conn, username).portrait
        if portrait is None or not lookup_due(portrait, now_utc()):
            return False
        _FILLING.add(username)
    try:
        threading.Thread(
            target=_fill,
            args=(request.app.state.db_path, secret_key, username),
            name="taste-anchors",
            daemon=True,
        ).start()
    except RuntimeError:
        logger.exception("Could not start looking up the anchors of a person's taste portrait")
        with _FILLING_LOCK:
            _FILLING.discard(username)
        return False
    return True


@router.get("/api/account/taste/portrait")
def api_taste_portrait(request: Request, username: str = Depends(get_current_user)) -> Response:
    """The signed-in person's portrait as data: what moved since the last, whether a new one
    is being made or why the next waits, the last they looked over, their AI answers left
    today, whether its posters are being looked up (``filling``), and whether they played enough
    for picks of their own (``enough_plays``)."""
    conn = get_db()
    user_id = user_id_of(conn, username)
    if user_id is None:
        return not_found()
    filling = _fill_owed(request, conn, username)
    now = now_utc()
    key_ok = key_state(conn, request.app.state.config.secret_key) == "ok"
    response = respond_ok(
        {
            "available": not _ai_off(request, conn),
            "filling": filling,
            **taste_view(conn, username, now, key_ok=key_ok),
            "left": assist.questions_left(conn, user_id, now),
            "enough_plays": personal.has_enough_plays(conn, username),
        }
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response


class _SeenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    made_at: Annotated[str, Field(min_length=1, max_length=64)]


@router.put("/api/account/taste/seen")
def api_taste_seen(
    body: _SeenBody, request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """Keep that the person has looked over their portrait as it is now; one made since is
    refused, as they have not seen it."""
    conn = get_db()
    user_id = user_id_of(conn, username)
    if user_id is None:
        return not_found()
    refused = of_another(request, user_id, username)
    if refused is not None:
        return refused
    if not mark_seen(conn, username, body.made_at):
        return respond_err("not_current", status=409)
    return respond_ok({"seen_made_at": body.made_at})


def _refresh_picks(conn: sqlite3.Connection, db_path: str, secret_key: str, username: str) -> None:
    """Have the person's picks made again from their new portrait, by the waits and limits of
    a refresh they asked for themselves; none when one may not start now."""
    if not personal.has_enough_plays(conn, username):
        user_id = user_id_of(conn, username)
        if user_id is not None:
            personal.own_picks_from_answers(conn, user_id, secret_key=secret_key)
        return
    if not my_refresh(conn, username, secret_key)["available"]:
        return
    run = user_picks.start_run(conn, username, "person", now_utc())
    if isinstance(run, int):
        _run_own_picks(db_path, secret_key, username, run)


def _run(db_path: str, secret_key: str, username: str, run_id: int, *, picks: bool = False) -> None:
    """Make the person's portrait as run *run_id*; with *picks*, their picks follow once it is
    made."""
    conn = open_thread_connection(db_path)
    try:
        made = make_portrait(conn, username, now_utc(), secret_key=secret_key, run_id=run_id)
        if made and picks:
            _refresh_picks(conn, db_path, secret_key, username)
    except OpenAIUnavailable:
        pass  # the client has said why in one line
    except Exception:  # rationale: background job; their last portrait and picks stay
        logger.exception("Making a person's taste portrait, or their picks from it, failed")
    finally:
        conn.close()


def keep_note(
    request: Request, conn: sqlite3.Connection, username: str, note: str
) -> tuple[str, str | None, Held | None]:
    """Keep *note* as the person's own, and have their portrait made again from it when that
    may be done now; else at the next scan. The note as kept, who began the new portrait
    being made ("scan" or "person", None when none is), and if none is while the note waits
    for one, why and until when."""
    now = now_utc()
    kept, changed = save_note(conn, username, note, now)
    secret_key = request.app.state.config.secret_key
    if not changed:
        key_ok = key_state(conn, secret_key) == "ok"
        by, held = _update_state(conn, username, read_portrait(conn, username), now, key_ok)
        return kept, by, held
    run_id = ask_update(conn, username, now, secret_key)
    if isinstance(run_id, Held):
        return kept, None, run_id
    threading.Thread(
        target=_run,
        args=(request.app.state.db_path, secret_key, username, run_id),
        name="taste-portrait",
        daemon=True,
    ).start()
    return kept, "person", None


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
    conn = get_db()
    user_id = user_id_of(conn, username)
    refused = None if user_id is None else of_another(request, user_id, username)
    if refused is not None:
        return refused
    kept, by, held = keep_note(request, conn, username, note)
    return respond_ok({"note": kept, **_updating(by, held)})


# --- Styles ----------------------------------------------------------------------


class _ChoiceBody(BaseModel):
    """A choice of a style. The page may send the style's name and anchors as it shows them;
    those kept are the server's own."""

    model_config = ConfigDict(extra="ignore")
    choice: Annotated[StrictInt, Field(ge=-1, le=1)]


StyleKey = Annotated[str, Path(pattern=KEY_PATTERN, max_length=KEY_MAX)]


@router.put("/api/account/taste/styles/{key}")
def api_taste_style_choice(
    key: StyleKey, body: _ChoiceBody, request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """Keep the person's More of (1) or Less of (-1) one of their styles; 0 clears it. It
    counts in their next picks and answers at once; their portrait is made again from it when
    they leave the check-in (POST /api/account/taste/rewrite)."""
    if not _STYLE_LIMITER.check(username):
        return rate_limited(refusal(_STYLE_LIMITER, username))
    conn = get_db()
    user_id = user_id_of(conn, username)
    refused = None if user_id is None else of_another(request, user_id, username)
    if refused is not None:
        return refused
    style = next((s for s in person_styles(conn, username) if s.key == key), None)
    if user_id is None or style is None:
        return not_found()
    set_choice(conn, user_id, key, style.name, style.anchors, body.choice, now_utc())
    return respond_ok({"key": key, "choice": body.choice})


@router.post("/api/account/taste/rewrite")
def api_taste_rewrite(request: Request, username: str = Depends(get_current_user)) -> JSONResponse:
    """Have the person's portrait made again from the styles they chose in a check-in they
    have just left, by the same waits as a changed note, and their picks again once it is made,
    by the waits of a refresh of their own. Whether it is being made, and if not, why and until
    when."""
    conn = get_db()
    user_id = user_id_of(conn, username)
    refused = None if user_id is None else of_another(request, user_id, username)
    if refused is not None:
        return refused
    if user_id is None or read_portrait(conn, username).portrait is None:
        return not_found()
    secret_key = request.app.state.config.secret_key
    run_id = ask_update(conn, username, now_utc(), secret_key)
    if isinstance(run_id, Held):
        return respond_ok(_updating(None, run_id))
    threading.Thread(
        target=_run,
        args=(request.app.state.db_path, secret_key, username, run_id),
        kwargs={"picks": True},
        name="taste-portrait",
        daemon=True,
    ).start()
    return respond_ok(_updating("person", None))


@router.post("/api/watch/picks/{pick_id}/opened")
def api_pick_opened(pick_id: int, username: str = Depends(get_current_user)) -> JSONResponse:
    """Note that the person opened the card of one of their own picks."""
    if not record_open(get_db(), username, pick_id, now_utc()):
        return respond_err("not_found", status=404)
    return respond_ok({})


# --- Talking with mediaman ---------------------------------------------------------


def _ai_off(request: Request, conn: sqlite3.Connection) -> bool:
    """Whether no AI answer may be asked for now: switched off, no key that works, or the
    month's spending cap reached."""
    secret_key = request.app.state.config.secret_key
    return (
        assist.switched_off(conn)
        or key_state(conn, secret_key) != "ok"
        or resumes(conn, now_utc()) is not None
    )


class _ChatBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: Annotated[str, Field(min_length=1, max_length=MESSAGE_MAX)]


@router.post("/api/account/taste/chat")
def api_taste_chat_send(
    body: _ChatBody, request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """Answer what the person said of their taste with one AI call, counted against their
    AI answers for the day; keep it in their note and their styles, and both messages."""
    message = tidy_message(body.message)
    if not message:
        return respond_err("empty", status=400)
    conn = get_db()
    user_id = user_id_of(conn, username)
    if user_id is None:
        return not_found()
    refused = of_another(request, user_id, username)
    if refused is not None:
        return refused
    if _ai_off(request, conn):
        return respond_ok({"status": "off"})
    run_id = assist.start_run(conn, user_id, assist.CHAT, now_utc())
    if isinstance(run_id, assist.Refused):
        if run_id.reason in ("limit", "limit_everyone"):
            return respond_ok({"status": "limit", "left": 0})
        return respond_err(run_id.reason, status=409)
    try:
        answer = answer_message(
            conn,
            username,
            message,
            note=read_portrait(conn, username).note,
            styles=person_styles(conn, username),
            recent=read_chat(conn, user_id),
            secret_key=request.app.state.config.secret_key,
        )
        if answer is not None:
            with conn:
                # Not kept when the run was closed meanwhile, as when it was stopped.
                if not assist._end(conn, user_id, run_id, "done", now_utc()):
                    answer = None
    except OpenAIUnavailable:
        answer = None
    finally:
        assist.call_ended(conn, run_id, now_utc())
    left = assist.questions_left(conn, user_id, now_utc())
    if answer is None:
        return respond_err("no_answer", status=502, left=left)
    now = now_utc()
    add_exchange(conn, user_id, message, answer.reply, now)
    for style, choice in answer.choices:
        set_choice(conn, user_id, style.key, style.name, style.anchors, choice, now)
    note, by, held = keep_note(request, conn, username, answer.note)
    return respond_ok(
        {
            "status": "done",
            "reply": answer.reply,
            "note": note,
            "choices": [
                {"key": style.key, "name": style.name, "choice": choice}
                for style, choice in answer.choices
            ],
            "left": left,
            **_updating(by, held),
        }
    )


# --- Getting to know someone -----------------------------------------------------------

#: How long the invitation to the check-in stays aside once the person said Not now to it.
INVITE_LATER = timedelta(days=14)
#: The kinds of thing a person can say they put on, or would rather skip.
KINDS = (
    "Reality TV",
    "Space and science fiction",
    "Fantasy sagas",
    "Animation",
    "Crime and thrillers",
    "Horror",
    "Comedy",
    "Documentaries",
    "Romance",
    "Action",
    "Anime",
    "Period drama",
    "Kids and family",
)
#: The genres a known title is taken from, one each in turn, so the titles offered are varied.
_KNOWN_GENRES = (
    "science-fiction",
    "drama",
    "comedy",
    "animation",
    "crime",
    "fantasy",
    "documentary",
    "family",
    "action",
    "horror",
    "romance",
    "reality",
)
_KNOWN_MOST = 12
_LOVED_KEY = "loved-"


def _invite_row(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT username, taste_invite_seen_at, taste_invite_later_until FROM admin_users"
        " WHERE id = ?",
        (user_id,),
    ).fetchone()
    return row


def _answered_cards(conn: sqlite3.Connection, user_id: int, stored: Stored) -> bool:
    """Whether the person answered the cards that get to know them: a kind or a loved title
    they pressed, or, with no portrait yet, words of their own."""
    kinds = {slug(k) for k in KINDS}
    if any(c.key in kinds or c.key.startswith(_LOVED_KEY) for c in read_choices(conn, user_id)):
        return True
    return stored.portrait is None and bool(stored.note.strip())


def _picks_held(conn: sqlite3.Connection, username: str, now: datetime) -> RefreshState:
    """Whether picks may be made for the person now: a reason of "disabled", "off", "wait" or
    "daily_limit" says why not, "running" that some are being made."""
    if not get_bool_setting(conn, "suggestions_enabled", default=True):
        return RefreshState("disabled")
    return refresh_state(conn, username, now)


def taste_invite(
    conn: sqlite3.Connection, user_id: int, secret_key: str | None = None
) -> dict[str, object]:
    """What Watch says to the person of their taste. ``state`` "unknown": mediaman has no
    portrait of them, or fewer than five titles they played, and they have not answered the
    cards; "held": they answered them, but picks may not be made for them yet, which ``held``
    says ({reason, until}); "owed": they answered them and have no picks of their own, which
    may be made from the answers now (POST /api/account/taste/picks); "moved": a scan rewrote their portrait since they last looked it
    over; else None, as when the AI is switched off, has no key that works (checked when
    *secret_key* is given) or its month's spending is used, or they put the invitation aside
    lately. ``auto_open``: the check-in opens by itself for someone with no portrait and too
    few plays for picks, which it does once only."""
    row = _invite_row(conn, user_id)
    now = now_utc()
    if (
        row is None
        or assist.switched_off(conn)
        or (secret_key is not None and key_state(conn, secret_key) != "ok")
        or resumes(conn, now) is not None
    ):
        return {"state": None, "auto_open": False}
    username = row["username"]
    stored = read_portrait(conn, username)
    if stored.portrait is None or not personal.has_enough_plays(conn, username):
        if _answered_cards(conn, user_id, stored):
            state = _picks_held(conn, username, now)
            if state.reason in (None, "running"):
                owed = not user_picks.fetch_picks(conn, username, latest_only=True)
                return {"state": "owed" if owed else None, "auto_open": False}
            held = {"reason": state.reason, "until": state.next_available_at}
            return {"state": "held", "auto_open": False, "held": held}
        later = row["taste_invite_later_until"]
        until = parse_iso_strict_utc(later) if later else None
        if until is not None and until > now:
            return {"state": None, "auto_open": False}
        # Only someone mediaman knows nothing of, no portrait and too few plays for picks of
        # their own, gets the cards to get to know them by themselves.
        auto = (
            stored.portrait is None
            and row["taste_invite_seen_at"] is None
            and not personal.has_enough_plays(conn, username)
        )
        return {"state": "unknown", "auto_open": auto}
    # A portrait the person asked for is the one they are waiting on, not news to them.
    moved = stored.made_at != stored.seen_made_at and stored.made_by != "person"
    return {"state": "moved" if moved else None, "auto_open": False}


class _InviteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    did: Literal["opened", "later"]


@router.put("/api/account/taste/invite")
def api_taste_invite(
    body: _InviteBody, request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """Keep that the check-in opened by itself for the person ("opened"), so it never does
    again, or that they put its invitation aside ("later") for a while."""
    conn = get_db()
    user_id = user_id_of(conn, username)
    if user_id is None:
        return not_found()
    refused = of_another(request, user_id, username)
    if refused is not None:
        return refused
    now = now_utc()
    with conn:
        conn.execute(
            "UPDATE admin_users SET taste_invite_seen_at = COALESCE(taste_invite_seen_at, ?)"
            " WHERE id = ?",
            (now.isoformat(), user_id),
        )
        if body.did == "later":
            conn.execute(
                "UPDATE admin_users SET taste_invite_later_until = ? WHERE id = ?",
                ((now + INVITE_LATER).isoformat(), user_id),
            )
    return respond_ok(taste_invite(conn, user_id, request.app.state.config.secret_key))


def _known_titles(conn: sqlite3.Connection) -> list[dict[str, object]]:
    """Well-known titles of the library, each of another genre while there are, with posters."""
    chosen: list[dict[str, object]] = []
    taken: set[tuple[str, int]] = set()
    lists = [library_titles(conn, GENRES[g])[0] for g in _KNOWN_GENRES]
    for depth in range(3):
        for items in lists:
            found = [i for i in items if i.get("poster_path")][depth:]
            title = next((i for i in found if (i["media_type"], i["id"]) not in taken), None)
            if title is None or len(chosen) >= _KNOWN_MOST:
                continue
            taken.add((title["media_type"], title["id"]))
            chosen.append(title)
    return [
        {
            "ref": f"{t['media_type']}:{t['id']}",
            "title": t["title"],
            "tmdb_id": t["id"],
            "media_type": t["media_type"],
            "poster_path": t["poster_path"],
        }
        for t in chosen
    ]


@router.get("/api/account/taste/know")
def api_taste_know(request: Request, username: str = Depends(get_current_user)) -> JSONResponse:
    """What the cards that get to know the person offer: the kinds of thing to press, and
    titles of the library they may have loved."""
    conn = get_db()
    if user_id_of(conn, username) is None:
        return not_found()
    titles = [
        {
            "ref": t["ref"],
            "title": t["title"],
            "poster": tmdb_image_url(t["poster_path"], POSTER_SIZE),
        }
        for t in _known_titles(conn)
    ]
    response = respond_ok(
        {
            "kinds": list(KINDS),
            "titles": titles,
            "plays": len(person_plays(conn, username)),
            "available": not _ai_off(request, conn),
        }
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response


class _AnswersBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kinds: Annotated[list[str], Field(max_length=len(KINDS))] = []
    nope: Annotated[list[str], Field(max_length=len(KINDS))] = []
    loved: Annotated[list[Annotated[str, Field(max_length=32)]], Field(max_length=_KNOWN_MOST)] = []
    note: Annotated[str, Field(max_length=NOTE_MAX_LEN * 2)] = ""


def _make_own_picks(db_path: str, secret_key: str, user_id: int) -> None:
    conn = open_thread_connection(db_path)
    try:
        personal.own_picks_from_answers(conn, user_id, secret_key=secret_key)
    except OpenAIUnavailable:
        pass  # the client has said why in one line
    except Exception:  # rationale: background job; the person keeps what they answered
        logger.exception("Making a person's picks from their answers failed")
    finally:
        conn.close()


@router.post("/api/account/taste/answers")
def api_taste_answers(
    body: _AnswersBody, request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """Keep what the person answered on the cards that get to know them: the kinds they put on
    as More of, those they would rather skip as Less of, each title they loved as More like
    it, and their own words as their note. Someone who has played too little for picks of
    their own has them made from this, away from the request, unless picks are off or they may
    not have new ones yet, which ``held`` says, with until when. Kinds and titles are only ones
    the cards offered."""
    conn = get_db()
    user_id = user_id_of(conn, username)
    if user_id is None:
        return not_found()
    refused = of_another(request, user_id, username)
    if refused is not None:
        return refused
    offered = {t["ref"]: t for t in _known_titles(conn)}
    if not {*body.kinds, *body.nope} <= set(KINDS) or not set(body.loved) <= offered.keys():
        return respond_err("not_offered", status=400)
    kinds = [k for k in KINDS if k in body.kinds]
    nope = [k for k in KINDS if k in body.nope and k not in kinds]
    loved = [offered[r] for r in dict.fromkeys(body.loved)]
    now = now_utc()
    for kind, choice in [*((k, 1) for k in kinds), *((k, -1) for k in nope)]:
        set_choice(conn, user_id, slug(kind), kind, (), choice, now)
    for t in loved:
        anchor = Anchor(
            str(t["title"]),
            cast(int, t["tmdb_id"]),
            str(t["media_type"]),
            cast("str | None", t["poster_path"]),
        )
        key = slug(f"{_LOVED_KEY}{t['media_type']}-{t['tmdb_id']}")
        set_choice(conn, user_id, key, f"Like {t['title']}", (anchor,), 1, now)
    note = body.note.strip()
    if note:
        keep_note(request, conn, username, note)
    answered = bool(kinds or nope or loved or note)
    picks, held = (
        _picks_from_answers(request, conn, username, user_id) if answered else (False, None)
    )
    return respond_ok({"answered": answered, "picks": picks, "held": held})


def _picks_from_answers(
    request: Request, conn: sqlite3.Connection, username: str, user_id: int
) -> tuple[bool, dict[str, object] | None]:
    """Start making the picks of someone who played too little for them from what they
    answered, away from the request: whether picks are on their way, and when none may be made
    yet, why and until when. Nothing starts when the AI is off or they play enough already."""
    if personal.has_enough_plays(conn, username) or _ai_off(request, conn):
        return False, None
    state = _picks_held(conn, username, now_utc())
    if state.reason not in (None, "running"):
        return False, {"reason": state.reason, "until": state.next_available_at}
    # A run already going for them is not started twice.
    if state.reason is None:
        threading.Thread(
            target=_make_own_picks,
            args=(request.app.state.db_path, request.app.state.config.secret_key, user_id),
            name="taste-own-picks",
            daemon=True,
        ).start()
    return True, None


@router.post("/api/account/taste/picks")
def api_taste_picks(request: Request, username: str = Depends(get_current_user)) -> JSONResponse:
    """Make the person's picks from the answers they gave earlier, once a hold on them has
    passed, by the answers' own rules; ``picks`` False, with ``held``, when none may be made."""
    conn = get_db()
    user_id = user_id_of(conn, username)
    if user_id is None:
        return not_found()
    refused = of_another(request, user_id, username)
    if refused is not None:
        return refused
    if not _answered_cards(conn, user_id, read_portrait(conn, username)):
        return respond_err("not_answered", status=409)
    picks, held = _picks_from_answers(request, conn, username, user_id)
    return respond_ok({"picks": picks, "held": held})
