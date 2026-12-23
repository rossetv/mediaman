"""Admin JSON routes of the Quality & Files page: one read, one save, and a person's word
that the disk of an empty library folder is connected.

Every route is absent (404) while the engine gate is off.
"""

from __future__ import annotations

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


def _page() -> JSONResponse:
    from mediaman.domain.engine import quality_files
    from mediaman.domain.engine.library import presence

    conn = get_db()
    page = quality_files.read(conn)
    asks = set(presence.waiting(conn)) if engine_mode() == "on" else set()
    for root in page["roots"]:
        root["asks"] = root["path"] in asks
        root["unmarked"] = root["asks"] and presence.is_unmarked(conn, root["path"])
        root["warning"] = presence.warning(conn, root["path"]) if root["asks"] else ""
    return respond_ok({"trial": engine_mode() == "shadow", **page})


@router.get("/quality-files")
def read_quality_files() -> JSONResponse:
    return _page()


@router.get("/folder")
def look_for_folder(path: Annotated[str, Query(min_length=1, max_length=4096)]) -> JSONResponse:
    """Whether a typed folder is there, before the page takes it: ``found`` is null when its
    disk does not answer."""
    from mediaman.domain.engine import quality_files

    return respond_ok({"found": quality_files.typed_folder(get_db(), path)})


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
    try:
        added = quality_files.save(conn, profiles, libraries, names=names, now=now_iso())
    except quality_files.Refused as exc:
        return respond_err(exc.code, status=exc.status, message=exc.message, **exc.extra)
    if added:
        # Here, as setup's routes import the settings ones.
        from mediaman.web.routes import setup_import

        setup_import.mark_roots(conn)
    return _page()


@router.post("/roots/{root_id}/connected")
def say_connected(root_id: int, admin: str = Depends(get_current_admin)) -> JSONResponse:
    """A person's yes to "This folder is empty. Is its disk connected?"."""
    from mediaman.domain.engine import quality_files
    from mediaman.domain.engine.importing.run import mark_root
    from mediaman.domain.engine.library import presence, store

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    if engine_mode() != "on":
        return respond_err("trial", status=409, message="Nothing is downloaded on trial.")
    conn = get_db()
    path = next((r["path"] for r in store.list_root_folders(conn) if r["id"] == root_id), None)
    if path is None:
        return respond_err("not_found", status=404, message="This folder is gone.")
    if path in presence.waiting(conn):
        try:
            marked = presence.say_connected(conn, path, mark_root)
        except presence.SaidElsewhere:
            message = presence.ELSEWHERE.format(folder=path)
            return respond_err("said_elsewhere", status=409, message=message)
        if marked is None:
            message = f"{quality_files.SILENT_DISK} Try again in a moment."
            return respond_err("disk_silent", status=409, message=message)
        if not marked:
            message = presence.SAID_UNMARKED.format(folder=path)
            return respond_err("cannot_write", status=409, message=message)
    elif path in presence.away(conn):  # gone, or silent, since the page asked
        message = presence.why_away(conn, path)
        return respond_err("not_found_on_disk", status=409, message=message)
    return respond_ok()
