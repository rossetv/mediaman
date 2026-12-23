"""Admin JSON routes for the engine's media settings: deleting quality rules, the Plex
libraries, root folders, remote path mappings, the numbering conflicts and the files that are another
show's.

Every route is absent (404) while the engine gate is off. A change is checked before it is
stored, and a refusal says in plain words what is in the way.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Sequence
from typing import TYPE_CHECKING, Annotated, Any, Literal

import requests as _requests
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from plexapi.exceptions import PlexApiException
from pydantic import BaseModel, StringConstraints

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.library.metadata.build import build_plex_from_db
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError, SSRFRefused
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.shared.settings_reader import ConfigDecryptError
from mediaman.shared.time import now_iso
from mediaman.web.cookies import read_session_token
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.settings import engine_mixed
from mediaman.web.routes.settings.engine_common import reauth_refusal, require_engine, throttled

if TYPE_CHECKING:
    from mediaman.domain.engine.library.namesakes import Line

logger = logging.getLogger(__name__)


router = APIRouter(
    prefix="/api/engine", dependencies=[Depends(require_engine), Depends(get_current_admin)]
)

_Path = Annotated[str, StringConstraints(min_length=1, max_length=4096)]


# === Quality profiles ===


@router.delete("/profiles/{profile_id}")
def delete_profile(
    request: Request,
    profile_id: int,
    let_go: bool = False,
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Delete rules nothing uses; with ``let_go``, ones in use too."""
    from mediaman.domain.engine import config_store, quality_files

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    try:
        if let_go:
            quality_files.let_go(conn, profile_id, library_names(request))
        else:
            config_store.delete_profile(conn, profile_id)
    except KeyError:
        return respond_err("not_found", status=404, message="These rules are gone.")
    except config_store.ProfileInUse as exc:
        return respond_err("in_use", status=409, message=str(exc))
    except quality_files.Refused as exc:
        return respond_err(exc.code, status=exc.status, message=exc.message, **exc.extra)
    return respond_ok()


# === Root folders ===


class _RootNew(BaseModel):
    kind: Literal["movie", "tv", "anime"]
    path: _Path


def _root_out(row: Any) -> dict[str, Any]:
    return {**dict(row), "exists": os.path.isdir(row["path"])}


@router.get("/roots")
def list_roots() -> JSONResponse:
    from mediaman.domain.engine.library import store

    return respond_ok({"roots": [_root_out(r) for r in store.list_root_folders(get_db())]})


@router.post("/roots")
def add_root(body: _RootNew, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.engine.library import store

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    if not body.path.startswith("/"):
        return respond_err("not_absolute", message="Give the full path, starting with /.")
    if not os.path.isdir(body.path):
        return respond_err("not_a_folder", message="That folder does not exist.")
    conn = get_db()
    try:
        root_id = store.add_root_folder(conn, body.kind, body.path, now_iso())
    except ValueError as exc:
        return respond_err("invalid_root", message=str(exc))
    from mediaman.web.routes import setup_import

    setup_import.mark_roots(conn)  # an empty folder waits for a person's yes
    root = next(r for r in store.list_root_folders(conn) if r["id"] == root_id)
    return respond_ok({"root": _root_out(root)}, status=201)


@router.delete("/roots/{root_id}")
def remove_root(root_id: int, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.engine.library import store

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    try:
        store.remove_root_folder(get_db(), root_id)
    except LookupError:
        return respond_err("not_found", status=404, message="No such folder.")
    except store.RootFolderInUse as exc:
        return respond_err("in_use", status=409, message=str(exc))
    return respond_ok()


# === Libraries ===


# What a Plex library of a type most likely is, offered to the page as a starting point.
_KIND_OF_PLEX_TYPE = {"movie": "movie", "show": "tv"}

_PLEX_FAILURES = (
    SafeHTTPError,
    SSRFRefused,
    _requests.RequestException,
    ConfigDecryptError,
    PlexApiException,
    ValueError,
)


def _plex_libraries(request: Request) -> list[dict[str, Any]] | None:
    """Plex's libraries, or None when Plex is not set up or cannot be reached."""
    try:
        client = build_plex_from_db(get_db(), request.app.state.config.secret_key)
        return [dict(lib) for lib in client.get_libraries()] if client else None
    except _PLEX_FAILURES as exc:
        logger.warning("Failed to fetch Plex libraries for the engine: %s", type(exc).__name__)
        return None


def library_names(request: Request) -> dict[str, str]:
    """Each library's name in Plex, by id; empty while Plex cannot say."""
    plex = _plex_libraries(request) or []
    return {str(lib["id"]): lib["title"] for lib in plex if lib.get("title")}


_SETTINGS_FIELDS = (
    "kind",
    "profile_id",
    "root_folder_id",
    "series_type_default",
    "monitor_new",
)


def _library_out(
    library_id: str,
    plex: dict[str, Any] | None,
    settings: Any,
    guess: tuple[str | None, str | None],
) -> dict[str, Any]:
    plex_type = plex.get("type") if plex else None
    return {
        "plex_library_id": library_id,
        "title": plex.get("title") if plex else None,
        "type": plex_type,
        "suggested_kind": _KIND_OF_PLEX_TYPE.get(plex_type or ""),
        "guess_kind": guess[0],
        "guess_path": guess[1],
        "settings": None if settings is None else {k: settings[k] for k in _SETTINGS_FIELDS},
    }


@router.get("/libraries")
def list_libraries(request: Request) -> JSONResponse:
    from mediaman.domain.engine import config_store, quality_files

    conn = get_db()
    plex = _plex_libraries(request)
    saved = {s["plex_library_id"]: s for s in config_store.list_library_settings(conn)}
    # Music and photo libraries hold nothing mediaman fetches.
    listed = [
        lib
        for lib in plex or []
        if lib.get("type") in _KIND_OF_PLEX_TYPE or str(lib["id"]) in saved
    ]
    guesses = quality_files.guesses(
        conn,
        [
            (str(lib["id"]), lib.get("type"), lib.get("title"), lib.get("folders") or [])
            for lib in listed
        ],
    )
    libraries = [
        _library_out(str(lib["id"]), lib, saved.pop(str(lib["id"]), None), guesses[str(lib["id"])])
        for lib in listed
    ]
    # A library with settings that Plex no longer lists (or while Plex is out of reach).
    libraries += [_library_out(i, None, s, (None, None)) for i, s in saved.items()]
    return respond_ok({"libraries": libraries, "plex_available": plex is not None})


# === Remote path mappings ===


class _MappingNew(BaseModel):
    client_id: int
    remote_prefix: _Path
    local_prefix: _Path


@router.get("/path-mappings")
def list_mappings() -> JSONResponse:
    from mediaman.domain.engine import config_store

    return respond_ok({"mappings": config_store.list_path_mappings(get_db())})


@router.post("/path-mappings")
def add_mapping(
    request: Request,
    body: _MappingNew,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    from mediaman.domain.engine import config_store

    conn = get_db()
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    refused = refused or reauth_refusal(conn, session_token, admin)
    if refused is not None:
        return refused
    secret_key = request.app.state.config.secret_key
    if config_store.get_client(conn, secret_key, body.client_id) is None:
        return respond_err("no_client", status=404, message="No such download client.")
    if not body.local_prefix.startswith("/"):
        return respond_err("not_absolute", message="Give the full local path, starting with /.")
    if any(ord(c) < 32 for c in body.remote_prefix + body.local_prefix):
        return respond_err("invalid_mapping", message="A path cannot hold control characters.")
    from mediaman.domain.engine import quality_files

    here = quality_files.is_folder(conn, body.local_prefix)
    if here is None:
        return respond_err("disk_silent", message=quality_files.SILENT_DISK)
    if not here:
        return respond_err("not_a_folder", message="mediaman can’t find that folder.")
    mapping_id = config_store.add_path_mapping(
        conn, body.client_id, body.remote_prefix, body.local_prefix
    )
    mapping = next(m for m in config_store.list_path_mappings(conn) if m["id"] == mapping_id)
    return respond_ok({"mapping": mapping}, status=201)


@router.delete("/path-mappings/{mapping_id}")
def remove_mapping(
    mapping_id: int,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    from mediaman.domain.engine import config_store

    conn = get_db()
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    refused = refused or reauth_refusal(conn, session_token, admin)
    if refused is not None:
        return refused
    if all(m["id"] != mapping_id for m in config_store.list_path_mappings(conn)):
        return respond_err("not_found", status=404, message="No such mapping.")
    config_store.remove_path_mapping(conn, mapping_id)
    return respond_ok()


# === Numbering review ===


@router.get("/numbering-review")
def list_numbering_review() -> JSONResponse:
    """The episodes whose number is in doubt, and the files that are another title's, or may be."""
    from mediaman.domain.engine.library import store

    conn = get_db()
    # The episode that holds each number in doubt besides the one asked about.
    holders: dict[int, str] = dict(
        conn.execute(
            "SELECT k.id, o.title FROM engine_episodes k JOIN engine_episodes o"
            " ON o.series_id = k.series_id AND o.season_number = k.season_number"
            " AND o.episode_number = k.episode_number AND o.id != k.id"
            " AND (o.gone_from_source_at IS NULL OR o.file_id IS NOT NULL)"
            " WHERE k.numbering_review = 1 AND o.title IS NOT NULL"
        ).fetchall()
    )
    titles: dict[int, str] = {}
    items = []
    for row in store.episodes_for_review(conn):
        if row["series_id"] not in titles:
            series = store.get_series(conn, row["series_id"])
            titles[row["series_id"]] = series["title"] if series else ""
        items.append(
            {
                "episode_id": row["id"],
                "series_id": row["series_id"],
                "series_title": titles[row["series_id"]],
                "season_number": row["season_number"],
                "episode_number": row["episode_number"],
                "title": row["title"],
                "source_season": row["source_season"],
                "source_episode": row["source_episode"],
                "has_file": row["file_id"] is not None,
                "reason": row["review_reason"] or "Flagged for you to check.",
                "taken_by": holders.get(row["id"]),
            }
        )
    return respond_ok({"episodes": items, **_files_of_others(conn)})


def _files_of_others(conn: sqlite3.Connection) -> dict[str, object]:
    """The files that are another title's, or may be, as the page draws them."""
    from mediaman.domain.engine.library import namesakes

    return {
        "others": _others(conn, namesakes.lines(conn)),
        "shows": engine_mixed.shows(conn),
        "moves": engine_mixed.moves_shown(conn),
    }


def _others(conn: sqlite3.Connection, lines: Sequence[Line]) -> list[dict[str, object]]:
    return [_line_shown(conn, line) for line in lines if line.film or line.dubbed or not line.asks]


def _line_shown(conn: sqlite3.Connection, line: Line) -> dict[str, object]:
    """A question for an admin, or what is being done, in the words of the page."""
    from mediaman.domain.engine.decide.whose import dated_name

    first, count = line.rows[0], len(line.rows)
    one = not line.film and count == 1
    return {
        "file_id": line.file_id,
        "shown": line.shown,
        "film": line.film,
        "title_id": line.title_id,
        "series_title": dated_name(line.title, line.year),
        "season_number": first["season_number"] if one else None,
        "episode_number": first["episode_number"] if one else None,
        "title": first["title"] if one else None,
        "episodes": count,
        "which": ""
        if line.film or one
        else engine_mixed.which((r["season_number"], r["episode_number"]) for r in line.rows),
        "reason": engine_mixed.dubbed(conn, line, _put_right(line))
        if line.dubbed
        else _whose(line, line.year, 0 if line.film else _signs(conn, line), _is_here(conn, line)),
        "asks": line.asks,
        "dubbed": engine_mixed.dubbed_files(line) if line.dubbed else None,
    }


def _signs(conn: sqlite3.Connection, line: Line) -> int:
    """How many files of a show's *line* are taken for the other's by the title they carry alone."""
    from mediaman.domain.engine.library import namesakes

    # That of a show outside the library is worded as no more than a sign already.
    if not any(row["why"] in (namesakes.HAS_OWN, namesakes.LACKS) for row in line.rows):
        return 0
    of = set(line.files)
    return sum(f.sign for f in namesakes.files_of(conn, line.title_id) if f.row["id"] in of)


def _is_here(conn: sqlite3.Connection, line: Line) -> bool:
    """Whether the other show of a show's *line* is in the library by now: a mark made while it
    was not may outlive that."""
    from mediaman.domain.engine.library import namesakes

    others = () if line.film else namesakes.namesakes(conn, line.title_id)
    return any(o.label == line.other and o.series_id for o in others)


def _whose(line: Line, year: int | None, signs: int, here: bool) -> str:
    """What is known of the files of *line*, and what is asked or being done about them. *signs* of
    them are only by a sign the other show's."""
    then = "Replace it, or keep it?" if line.asks else _put_right(line)
    known = _known(line, year, here)
    if signs:
        one, why = len(line.files) == 1, engine_mixed.by_signs(len(line.files), signs)
        those = "This seems" if one else f"These {len(line.rows)} episodes seem"
        known = f"{those} to be {line.other}: {why}."
    return f"{known} {then}".strip()


def _known(line: Line, year: int | None, here: bool) -> str:
    """What is known of the files of *line*; "" where that was not kept. The title is told from the
    other of its name by its *year*."""
    from mediaman.domain.engine.decide.whose import plain_name
    from mediaman.domain.engine.library import namesakes

    count, other = len(line.rows), line.other
    show = plain_name(line.title)
    ours = f"{show} ({year})" if year else show
    if count == 1:
        return _one_file(line.rows[0], "film" if line.film else "show", ours, here)
    if line.against is None:
        if other is None:
            return (
                f"{count} episodes may be from another show: they were posted under a name this"
                " one isn’t known by."
            )
        return f"{count} episodes may be from another show of the same name, {other}."
    return {
        namesakes.HAS_OWN: f"These are {other}, not {ours}.",
        namesakes.LENGTH: f"The names of {count} episodes say {other}, but they run as long as this show’s do.",
        namesakes.OUTSIDE: f"{count} episodes seem to be {other}, "
        + (f"not {ours}." if here else "which isn’t in the library."),
        namesakes.RUNS: f"The names of {count} episodes say {show}, but they run as long as those of {other} do.",
        namesakes.UNSURE: f"The names of {count} episodes say {other}, and their lengths don’t tell.",
        namesakes.TORN: f"The names of {count} episodes have signs of {show} and of {other}.",
        namesakes.BESIDE: f"Most of their season is {other}, and nothing shows that {count} episodes are {ours}.",
        namesakes.LACKS: f"{count} episodes are {other}, not {ours}. {other} has no files of them.",
    }.get(line.against, "")


def _put_right(line: Line) -> str:
    """What is being done about files a person need not say anything of."""
    one = len(line.rows) == 1
    if not any(row["wanted"] for row in line.rows):
        if not one:
            return "These episodes aren’t wanted, so the right ones aren’t looked for."
        what = "film" if line.film else "episode"
        return f"This {what} isn’t wanted, so the right one isn’t looked for."
    if one:
        return "Looking for the right one. It replaces this file once it is in."
    return "Looking for the right ones. Each replaces its file once it is in."


def _one_file(row: sqlite3.Row, kind: str, ours: str, here: bool) -> str:
    """What is known of a file; "" where that was not kept. *ours* is its title, with its year."""
    from mediaman.domain.engine.decide.whose import plain_name
    from mediaman.domain.engine.library import namesakes

    other = row["other_show"]
    if row["why"] == namesakes.TAKEN:
        if other is None:
            return (
                f"This may be another {kind}: it was posted under a name this one isn’t known by."
            )
        return f"This may be another {kind} of the same name, {other}."
    show = plain_name(row["series_title"])
    return {
        namesakes.HAS_OWN: f"This is {other}, not {ours}.",
        namesakes.LENGTH: f"Its name says {other}, but it runs as long as this episode does.",
        namesakes.OUTSIDE: f"This seems to be {other}, "
        + (f"not {ours}." if here else "which isn’t in the library."),
        namesakes.RUNS: f"Its name says {show}, but it runs as long as {other} does.",
        namesakes.UNSURE: f"Its name says {other}, and its length doesn’t tell.",
        namesakes.TORN: f"Its name has signs of {show} and of {other}.",
        namesakes.BESIDE: f"Most of its season is {other}, and nothing shows that this is {ours}.",
        namesakes.DOUBLE: f"It runs as long as two episodes. It may hold two, or be {other}.",
        namesakes.LACKS: f"This is {other}, not {ours}. {other} has no file of this episode.",
    }.get(row["why"], "")


class _Settle(BaseModel):
    #: The right copy takes the file's place once it is in; else the file stays as it is.
    replace: bool
    #: The files the person was shown that this is for, as their row's ``shown``.
    shown: str


@router.post("/other-shows/{file_id}")
def settle_other_show(
    file_id: int, body: _Settle, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    return _settled(file_id, body, admin, film=False)


@router.post("/other-films/{file_id}")
def settle_other_film(
    file_id: int, body: _Settle, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    return _settled(file_id, body, admin, film=True)


def _settled(file_id: int, body: _Settle, admin: str, *, film: bool) -> JSONResponse:
    from mediaman.domain.engine.library import namesakes

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    asked = next((x for x in namesakes.lines(conn) if x.film == film and file_id in x.files), None)
    if asked is not None and asked.asks and not film and not asked.dubbed:
        return _refusal("not_found")  # whose a show's files are is answered as a whole
    try:
        namesakes.settle(conn, file_id, replace=body.replace, film=film, shown=body.shown)
    except LookupError:
        return _refusal("not_found")
    except namesakes.Changed:
        return _refusal("changed")
    lines = namesakes.lines(conn)
    # Of a question only those that are wanted are replaced, and the rest are asked about still.
    files = {file_id} if asked is None else set(asked.files)
    line = next(
        (
            x
            for x in lines
            if x.film == film and x.asks is not body.replace and not files.isdisjoint(x.files)
        ),
        None,
    )
    looked_for = line is not None and any(row["wanted"] for row in line.rows)
    said = "" if line is None else _put_right(line)
    # What is replaced now may be in one line with others that were already.
    return respond_ok({"reason": said, "looked_for": looked_for, "others": _others(conn, lines)})


_REFUSALS = {
    "not_found": (404, "This was dealt with already."),
    "changed": (409, "The list had changed, so nothing was done. This is it now."),
    "reading": (409, "mediaman is still reading how long these files run. It asks once it knows."),
    "moving": (409, "Files of one of these two shows are being moved already. Finish that first."),
    "not_now": (409, "The move had changed, so nothing was done. This is it now."),
}


def _refusal(code: str) -> JSONResponse:
    status, message = _REFUSALS[code]
    return respond_err(code, status=status, message=message)


class _Whose(BaseModel):
    """What is to be done with the files of one show that are another's of its name."""

    #: To the other show with those that are surely its; the right copies in their place; or
    #: they stay.
    answer: Literal["move", "replace", "keep"]
    #: For the last two: those that are surely the other show's, or those that cannot be told.
    of: Literal["all", "theirs", "untold"] = "all"
    #: The files the person was shown that this is for, as the question's ``shown``.
    shown: str


@router.post("/mixed-shows/{file_id}")
def answer_mixed_show(
    file_id: int, body: _Whose, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    from mediaman.domain.engine import current
    from mediaman.domain.engine.api import EngineUnavailable
    from mediaman.domain.engine.library import mixed, moves, namesakes

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    line = next((x for x in moves.questions(conn) if file_id in x.files), None)
    if line is None:
        if body.answer == "move" and moves.is_moving(conn, file_id):
            return respond_ok(_files_of_others(conn))
        return _refusal("not_found")
    if namesakes.being_read(conn, line.title_id):
        return _refusal("reading")
    shown = body.shown.partition(".")[0]
    try:
        if body.answer == "move":
            current.engine()  # it does the moving
            asked = mixed.look(conn, line)
            if asked.shown != body.shown:
                return _refusal("changed")
            moves.begin(conn, asked, now_iso())
        else:
            replace = body.answer == "replace"
            if replace and body.of == "all":
                return _refusal("not_found")  # what cannot be told is answered by itself
            sure = None if body.of == "all" else body.of == "theirs"
            namesakes.settle(conn, line.file_id, replace=replace, shown=shown, sure=sure)
    except EngineUnavailable as exc:
        return respond_err("engine_off", status=503, message=str(exc))
    except moves.Refused as exc:
        return _refusal(exc.code)
    except LookupError:
        return _refusal("not_found")
    except namesakes.Changed:
        return _refusal("changed")
    return respond_ok(_files_of_others(conn))


class _MovePress(BaseModel):
    press: Literal["stop", "go_on", "move_back", "get_missing", "close"]


@router.post("/show-moves/{move_id}")
def press_show_move(
    move_id: int, body: _MovePress, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    from mediaman.domain.engine import current
    from mediaman.domain.engine.api import EngineError, EngineUnavailable
    from mediaman.domain.engine.library import moves

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    try:
        if body.press == moves.GET_MISSING:
            _get_missing(conn, move_id)
        else:
            if body.press in (moves.GO_ON, moves.MOVE_BACK):
                current.engine()  # it does the moving
            moves.press(conn, move_id, body.press, now_iso())
    except EngineUnavailable as exc:
        return respond_err("engine_off", status=503, message=str(exc))
    except (moves.Refused, EngineError) as exc:
        return _refusal(exc.code if isinstance(exc, moves.Refused) else "not_now")
    return respond_ok(_files_of_others(conn))


def _get_missing(conn: sqlite3.Connection, move_id: int) -> None:
    """Want, and look for, the episodes of the first show whose files a move took with it."""
    from mediaman.domain.engine import current
    from mediaman.domain.engine.api import EpisodeRef, TitleKey
    from mediaman.domain.engine.library import moves, store

    row = moves.load(conn, move_id)
    series = None if row is None else store.get_series(conn, row["series_id"])
    if row is None or series is None or row["state"] == moves.CLOSED:
        raise moves.Refused("not_found")
    if row["state"] != moves.DONE or row["back"]:
        raise moves.Refused("not_now")
    engine, lacks = current.engine(), moves.read(conn, row).lacks
    if lacks is not None and lacks.not_wanted:
        episodes = frozenset(EpisodeRef(season, number) for season, number in lacks.not_wanted)
        engine.set_episodes_wanted(TitleKey("tv", series["tmdb_id"]), episodes, True)
