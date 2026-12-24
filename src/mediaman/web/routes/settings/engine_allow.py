"""Let one missing title through the setting that keeps it out, and take that back.

The title gets rules of its own: the ones it is judged by, with that one setting moved. No
rules already stored are changed, so taking it back points the title where it pointed before.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.downloads import titles
from mediaman.domain.engine.gate import engine_mode
from mediaman.platform.db import get_db, write_transaction
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.shared.time import now_utc
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import throttled

logger = logging.getLogger(__name__)

# Not behind require_engine: with downloads off a press is told so, rather than "not found".
router = APIRouter(prefix="/api/engine", dependencies=[Depends(get_current_admin)])

_TABLES = {"movie": "movie", "tv": "series"}
_Ref = Annotated[str, Field(pattern=r"^tmdb-(movie|tv)-[0-9]{1,12}$")]
_Overrides = Annotated[str, Field(max_length=20_000)] | None
_NOT_OURS = ("id", "name", "kind", "for_titles", "page_made")
#: Each rule by the name the view gives its setting.
_SETTING = {
    "lo": "Lowest", "hi": "Highest", "dv": "Dolby Vision", "terms": "Refused words",
    "language": "Language", "big": "Largest file", "small": "Smallest file",
}  # fmt: skip


class _Allow(BaseModel):
    """What the page showed of the title, so that a press allows only that."""

    model_config = ConfigDict(extra="forbid")

    ref: _Ref
    rule: Literal["lo", "hi", "dv", "terms", "language", "small", "big"]
    quality: Annotated[str, Field(max_length=40)]
    words: Annotated[list[Annotated[str, Field(max_length=100)]], Field(max_length=100)] = []


class _Undo(BaseModel):
    """What a press answered with: the rules it made and what the title had before."""

    model_config = ConfigDict(extra="forbid")

    ref: _Ref
    made: int
    after: _Overrides = None
    before: int | None = None
    overrides: _Overrides = None
    #: The last download there was at the press, so that a later one is known.
    grab: int


class _Refused(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.answer = respond_err(code, status=status, message=message)


def _title(conn: sqlite3.Connection, ref: str) -> tuple[str, sqlite3.Row]:
    _, kind, number = ref.split("-")
    # rationale: the table is one of two literals, chosen by the checked ref.
    table = "engine_movies" if kind == "movie" else "engine_series"
    row = conn.execute(
        f"SELECT * FROM {table} WHERE tmdb_id = ?",  # nosec B608
        (int(number),),
    ).fetchone()
    if row is None:
        raise _Refused("gone", "That title is gone.", 404)
    return kind, row


def _why_not(conn: sqlite3.Connection, kind: str, title: sqlite3.Row) -> _Refused:
    """Why a title the page listed is not kept out now."""
    from mediaman.domain.engine.search import turned_down

    # The read's own idea of missing, so that the two cannot disagree.
    places = turned_down._places(conn, now_utc()).get((kind, title["id"]), {})
    if places and not any(lacking for lacking, _ in places.values()):
        return _Refused("arrived", f"{title['title']} isn’t missing any more.")
    rules = turned_down.keeping(conn, now_utc(), kind, title["id"])
    if rules:
        names = " and ".join(_SETTING[r] for r in rules)
        keep = "keeps" if len(rules) == 1 else "keep"
        return _Refused("kept", f"{names} {keep} {title['title']} out now.")
    return _Refused("allowed", f"{title['title']} is allowed already.")


def _since(conn: sqlite3.Connection, kind: str, title_id: int, after: int) -> tuple[bool, bool]:
    """Whether a download of the title begun after the grab *after* is on its way, and whether a
    file one brought is still here."""
    from mediaman.domain.engine.library import namesakes

    if kind == "movie":
        files = "engine_movies t JOIN engine_movie_files f ON f.id = t.file_id WHERE t.id"
        away = namesakes.FILMS_NOT_THERE_SQL
    else:
        files = (
            "engine_episodes t JOIN engine_episode_files f ON f.id = t.file_id WHERE t.series_id"
        )
        away = namesakes.NOT_THERE_SQL
    # rationale: the text put into the statement is this module's and namesakes' own constants.
    under_way, here = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"  # nosec B608
        " AND i.active = 1 WHERE g.id > ?1 AND g.kind = ?2 AND g.title_id = ?3),"
        f" EXISTS (SELECT 1 FROM {files} = ?3 AND f.imported_from_grab_id > ?1"
        f" AND f.id NOT IN ({away}))",
        (after, kind, title_id),
    ).fetchone()
    return bool(under_way), bool(here)


def _wider(kind: str, quality: str) -> str:
    """The highest quality to allow for *quality*: the Blu-ray of its picture, as the page's
    own choices have it, unless it is above that."""
    from mediaman.domain.engine import quality_files

    ranks = {q["name"]: q["tier"] for q in quality_files.qualities(kind)}  # type: ignore[arg-type]
    disc = f"Bluray-{quality.rsplit('-', 1)[-1]}"
    if not quality.startswith("Remux") and ranks.get(disc, -1) >= ranks[quality]:
        return disc
    return quality


def _moved(
    kind: str, rules: dict[str, Any], overrides: dict[str, Any], item: dict[str, Any]
) -> None:
    """Move the one setting *item* names, in *rules* and in the title's *overrides* over them."""
    from mediaman.domain.engine.search import turned_down

    rule = item["rule"]
    if rule == "terms":
        for held in (rules, overrides):
            if "refused_terms" in held:
                held["refused_terms"] = [t for t in held["refused_terms"] if t not in item["words"]]
        return
    field = turned_down.FIELD[rule]
    if rule == "hi":
        rules[field] = _wider(kind, item["quality"])
    else:
        rules[field] = {"lo": item["quality"], "dv": True, "language": False}.get(rule)
    # An override wins over the rules, so it must not hold the old value.
    overrides.pop(field, None)


def _make(conn: sqlite3.Connection, kind: str, name: str, rules: dict[str, Any]) -> int:
    from mediaman.domain.engine import config_store, quality_files

    taken = {p["name"] for p in config_store.list_profiles(conn)}
    free, number = name[:90], 1
    while free in taken:
        number += 1
        free = f"{name[:90]} {number}"
    ranks = {q["name"]: q["tier"] for q in quality_files.qualities(kind)}  # type: ignore[arg-type]
    return config_store.add_profile(
        conn, name=free, kind=kind, rank=ranks.get, page_made=True, **rules
    )


def _allow(conn: sqlite3.Connection, body: _Allow) -> tuple[str, dict[str, Any]]:
    """Give the title its rules, inside the caller's transaction: its name and what undoes it."""
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.library import store
    from mediaman.domain.engine.search import turned_down

    kind, title = _title(conn, body.ref)
    items = turned_down.kept_out(conn, now_utc())["items"]
    item = next((i for i in items if i["ref"] == body.ref), None)
    if item is None:
        raise _why_not(conn, kind, title)
    if (item["rule"], item["quality"], item["words"]) != (body.rule, body.quality, body.words):
        raise _Refused("changed", f"Something else keeps {title['title']} out now.")
    own = title["profile_id"]
    if own is None:
        own = next(
            s["profile_id"]
            for s in config_store.list_library_settings(conn)
            if s["plex_library_id"] == title["plex_library_id"]
        )
    chosen = config_store.get_profile(conn, own)
    assert chosen is not None  # the read judged the title by these rules
    rules = {k: v for k, v in chosen.items() if k not in _NOT_OURS}
    before = title["profile_overrides"]
    overrides = json.loads(before) if before else {}
    held = dict(overrides)
    _moved(kind, rules, overrides, item)
    after = before if overrides == held else (json.dumps(overrides) if overrides else None)
    made = _make(conn, kind, title["title"], rules)
    store.set_title_profile(conn, _TABLES[kind], title["id"], made, after)
    undo = {
        "ref": body.ref,
        "made": made,
        "after": after,
        "before": title["profile_id"],
        "overrides": before,
        "grab": conn.execute("SELECT COALESCE(MAX(id), 0) FROM engine_grabs").fetchone()[0],
    }
    return title["title"], undo


def _search(ref: str) -> bool:
    """Look for the title at once, as its page's "Search now" does; False where that could not
    be started, so the next look of its own finds it."""
    from mediaman.domain.engine import current
    from mediaman.domain.engine.api import EngineError, TitleKey

    _, kind, number = ref.split("-")
    try:
        return current.engine().search_now(TitleKey(kind, int(number)))  # type: ignore[arg-type]
    except EngineError as exc:
        logger.warning("no search was started for %s: %s", ref, type(exc).__name__)
        return False
    finally:
        titles.forget_built()


def _writing() -> sqlite3.Connection:
    conn = get_db()
    # The write transaction must be this press's own, so that a second press waits for it.
    if conn.in_transaction:
        conn.commit()
    return conn


@router.post("/turned-down/allow")
def allow_title(body: _Allow, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.engine import current
    from mediaman.domain.engine.api import EngineUnavailable

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    if engine_mode() != "on":
        return respond_err("off", status=503, message="Downloads are switched off.")
    try:
        current.engine()
    except EngineUnavailable:
        message = "Downloads are still starting. Try again in a moment."
        return respond_err("engine_starting", status=503, message=message)
    conn = _writing()
    try:
        with write_transaction(conn):
            title, undo = _allow(conn, body)
    except _Refused as exc:
        return exc.answer
    return respond_ok({"title": title, "looking": _search(body.ref), "undo": undo})


@router.post("/turned-down/undo")
def undo_allow(body: _Undo, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.library import store

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = _writing()
    try:
        with write_transaction(conn):
            kind, title = _title(conn, body.ref)
            if (title["profile_id"], title["profile_overrides"]) != (body.made, body.after):
                message = f"{title['title']} was changed since, so nothing was undone."
                raise _Refused("changed", message)
            try:
                store.set_title_profile(
                    conn, _TABLES[kind], title["id"], body.before, body.overrides
                )
            except ValueError:
                raise _Refused("gone", "The settings from before are gone.") from None
            if not config_store.profile_used(conn, body.made):
                config_store.delete_profile(conn, body.made)
            under_way, here = _since(conn, kind, title["id"], body.grab)
    except _Refused as exc:
        return exc.answer
    titles.forget_built()
    return respond_ok({"coming": under_way or here, "here": here and not under_way})
