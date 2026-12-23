"""Admin JSON routes of the Quality & Files page: one read, one save, and a library
folder chosen once more.

Every route is absent (404) while the engine gate is off.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.engine.gate import engine_mode
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.shared.time import now_iso
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import require_engine, throttled
from mediaman.web.routes.settings.engine_media import library_names

router = APIRouter(
    prefix="/api/engine", dependencies=[Depends(require_engine), Depends(get_current_admin)]
)

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
_Quality = Annotated[str, StringConstraints(min_length=1, max_length=40)]
_Terms = Annotated[list[_Text], Field(max_length=100)]
_Key = Annotated[str, StringConstraints(pattern=r"^([0-9]{1,12}|new-[\w-]{1,40})$")]
_LibraryId = Annotated[str, StringConstraints(min_length=1, max_length=64)]


class _Profile(BaseModel):
    """Rules to change (an id as ``key``) or to make (``new-*``): only what is sent counts.

    New rules ``for_library`` start as a copy of that library's present ones.
    """

    key: _Key
    for_library: _LibraryId | None = None
    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    kind: Literal["movie", "tv"] | None = None
    min_quality: _Quality | None = None
    cutoff_quality: _Quality | None = None
    max_quality: _Quality | None = None
    upgrades_allowed: bool | None = None
    upgrade_revisions: bool | None = None
    dolby_vision_allowed: bool | None = None
    preferred_language: Annotated[str, StringConstraints(max_length=20)] | None = None
    prefer_original_language: bool | None = None
    refuse_without_preferred: bool | None = None
    refused_terms: _Terms | None = None
    min_mb_per_min: Annotated[float, Field(ge=0)] | None = None
    max_mb_per_min: Annotated[float, Field(ge=0)] | None = None


class _Library(BaseModel):
    """A library's rules and folder; what is not sent stays as it is."""

    plex_library_id: _LibraryId
    kind: Literal["movie", "tv", "anime"] | None = None
    profile: _Key | None = None
    root_folder_id: int | None = None
    new_folder: Annotated[str, StringConstraints(min_length=1, max_length=4096)] | None = None
    series_type_default: Literal["standard", "anime"] | None = None
    monitor_new: Literal["all", "future", "none"] | None = None


class _Save(BaseModel):
    profiles: Annotated[list[_Profile], Field(max_length=200)] = []
    libraries: Annotated[list[_Library], Field(max_length=100)] = []


def _takes_no_writing(path: str) -> bool:
    """Only for a folder whose disk has just answered: this waits as long as the disk does."""
    return not os.access(path, os.W_OK | os.X_OK)


def _page(chosen: Iterable[str] = ()) -> JSONResponse:
    from mediaman.domain.engine import quality_files
    from mediaman.domain.engine.library import presence

    conn = get_db()
    page = quality_files.read(conn)
    on = engine_mode() == "on"
    away = set(presence.disconnected(conn)) if on else set()
    for root in page["roots"]:
        path = root["path"]
        # A folder that holds something is never marked unmarked, so it is asked for itself. An
        # away one is not: what is left of an unplugged disk may take no writing either.
        root["unmarked"] = on and (
            presence.is_unmarked(conn, path)
            or bool(root["exists"] and path not in away and _takes_no_writing(path))
        )
        # There or not, it is not the library: its disk is away.
        root["away"] = path in away and not root["unmarked"]
    # Of one that takes no writing, nothing else is worth saying.
    shut = {root["path"] for root in page["roots"] if root["unmarked"]}
    chosen = dict.fromkeys(chosen)
    said = [presence.UNMARKED.format(folder=path) for path in chosen if path in shut]
    if rest := [path for path in chosen if path not in shut]:
        # Here, as setup's routes import the settings ones.
        from mediaman.web.routes import setup_import

        said += setup_import.said_of_folders(conn, rest)
    return respond_ok({"trial": engine_mode() == "shadow", "said": said, **page})


@router.get("/quality-files")
def read_quality_files() -> JSONResponse:
    return _page()


@router.get("/folder")
def look_for_folder(path: Annotated[str, Query(min_length=1, max_length=4096)]) -> JSONResponse:
    """Whether a typed folder is there, before the page takes it: ``found`` is null when its
    disk does not answer. ``unwritable`` is true of one that is there and takes no writing."""
    from mediaman.domain.engine import quality_files

    found = quality_files.typed_folder(get_db(), path)
    unwritable = engine_mode() == "on" and found is True and _takes_no_writing(path)
    return respond_ok({"found": found, "unwritable": unwritable})


@router.post("/quality-files")
def save_quality_files(
    request: Request, body: _Save, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    from mediaman.domain.engine import quality_files

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    profiles = [p.model_dump(exclude_unset=True) for p in body.profiles]
    libraries = [lib.model_dump(exclude_unset=True) for lib in body.libraries]
    # Plex is asked before the save's transaction, and only when a name is needed.
    names = library_names(request) if quality_files.needs_names(conn, profiles, libraries) else {}
    before = _folders(conn)
    try:
        quality_files.save(conn, profiles, libraries, names=names, now=now_iso())
    except quality_files.Refused as exc:
        return respond_err(exc.code, status=exc.status, message=exc.message, **exc.extra)
    # Only where a folder is named: any other change says nothing of its disk.
    named = {
        lib["plex_library_id"]
        for lib in libraries
        if lib.get("new_folder") is not None or lib.get("root_folder_id") is not None
    }
    chosen = {lib: path for lib, path in _folders(conn).items() if lib in named}
    if not chosen:
        return _page()
    # Here, as setup's routes import the settings ones.
    from mediaman.web.routes import setup_import

    # The library's own folder, named once more, is a person's word that it is right as it is.
    setup_import.mark_roots(conn, [p for lib, p in chosen.items() if before.get(lib) == p])
    return _page(chosen.values())


def _folders(conn: sqlite3.Connection) -> dict[str, str]:
    """Each library's folder, by the library's id."""
    return dict(
        conn.execute(
            "SELECT l.plex_library_id, r.path FROM engine_library_settings l"
            " JOIN engine_root_folders r ON r.id = l.root_folder_id"
        ).fetchall()
    )


@router.post("/roots/{root_id}/connected")
def say_connected(root_id: int, admin: str = Depends(get_current_admin)) -> JSONResponse:
    """Take a library folder that is away as it is now: chosen once more."""
    from mediaman.domain.engine.library import presence, store
    from mediaman.web.routes import setup_import

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    if engine_mode() != "on":
        return respond_err("trial", status=409, message="Nothing is downloaded on trial.")
    conn = get_db()
    path = next((r["path"] for r in store.list_root_folders(conn) if r["id"] == root_id), None)
    if path is None:
        return respond_err("not_found", status=404, message="This folder is gone.")
    if path in presence.away(conn):
        setup_import.mark_roots(conn, [path])
        if path in presence.away(conn):
            return respond_err("cannot_use", status=409, message=presence.why_away(conn, path))
    if _takes_no_writing(path):
        message = presence.UNMARKED.format(folder=path)
        return respond_err("cannot_use", status=409, message=message)
    return respond_ok()
