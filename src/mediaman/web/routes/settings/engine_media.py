"""Admin JSON routes for the engine's media settings: deleting quality rules, the Plex
libraries, root folders, remote path mappings and the numbering conflicts.

Every route is absent (404) while the engine gate is off. A change is checked before it is
stored, and a refusal says in plain words what is in the way.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from typing import Annotated, Any, Literal

import requests as _requests
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from plexapi.exceptions import PlexApiException
from pydantic import BaseModel, StringConstraints

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library.metadata.build import build_plex_from_db
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError, SSRFRefused
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.shared.settings_reader import ConfigDecryptError
from mediaman.shared.time import now_iso
from mediaman.web.cookies import read_session_token
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import reauth_refusal, require_engine, throttled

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
    if engine_mode() == "on":
        from mediaman.domain.engine.importing.run import mark_root

        mark_root(body.path)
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

    if not quality_files.is_folder(conn, body.local_prefix):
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
    from mediaman.domain.engine.library import namesakes, store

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
    others = [
        {
            "file_id": row["file_id"],
            "series_title": row["series_title"],
            "season_number": row["season_number"],
            "episode_number": row["episode_number"],
            "title": row["title"],
            "reason": _whose_file(row),
            "asks": row["other_show_state"] in namesakes.IN_DOUBT,
        }
        for row in namesakes.files_of_others(conn)
    ]
    others += [
        {
            "file_id": row["file_id"],
            "film": True,
            "series_title": f"{row['title']} ({row['year']})" if row["year"] else row["title"],
            "season_number": None,
            "episode_number": None,
            "title": None,
            "reason": _whose_film(row),
            "asks": row["other_show_state"] in namesakes.IN_DOUBT,
        }
        for row in namesakes.films_in_doubt(conn)
    ]
    return respond_ok({"episodes": items, "others": others})


def _whose_film(row: sqlite3.Row) -> str:
    """What is known of a film's file that may be another film's, and what is being done about it."""
    from mediaman.domain.engine.library import namesakes

    if row["other_show_state"] == namesakes.TAKEN:
        return f"{_maybe('film', row['other_show'])} Replace it, or keep it?"
    if not row["wanted"]:
        return "You asked to replace it, but this film isn’t wanted, so no copy is looked for."
    return "Looking for the right one. It replaces this file once it is in."


def _maybe(kind: str, other: str | None) -> str:
    if other is None:
        return f"This may be another {kind}: it was posted under a name this one isn’t known by."
    return f"This may be another {kind} of the same name, {other}."


def _whose_file(row: sqlite3.Row) -> str:
    """What is known of a file that is another show's, and what is being done about it."""
    from mediaman.domain.engine.decide.whose import plain_name
    from mediaman.domain.engine.library import namesakes

    other, show = row["other_show"], plain_name(row["series_title"])
    doubt = {
        namesakes.LENGTH: f"Its name says {other}, but it runs as long as this episode does.",
        namesakes.OUTSIDE: f"This seems to be {other}, which isn’t in the library.",
        namesakes.RUNS: f"Its name says {show}, but it runs as long as {other} does.",
        namesakes.UNSURE: f"Its name says {other}, and its length doesn’t tell.",
        namesakes.DOUBLE: f"It runs as long as two episodes. It may hold two, or be {other}.",
        namesakes.TAKEN: _maybe("show", other),
    }.get(row["other_show_state"])
    if doubt:
        return f"{doubt} Replace it, or keep it?"
    known = f"This is {other}, not {show}." if other else f"This may not be {show}."
    if row["other_show_state"] == namesakes.LACKS:
        return f"{known} {other} has no file of this episode. Replace it, or keep it?"
    if not row["wanted"]:
        return f"{known} This episode isn’t wanted, so the right one isn’t looked for."
    return f"{known} Looking for the right one."


class _Settle(BaseModel):
    #: The right copy takes the file's place once it is in; else the file stays as it is.
    replace: bool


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
    try:
        namesakes.settle(get_db(), file_id, replace=body.replace, film=film)
    except LookupError:
        return respond_err("not_found", status=404, message="This file was dealt with already.")
    return respond_ok()
