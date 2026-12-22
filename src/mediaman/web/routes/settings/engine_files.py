"""Admin JSON routes of the Quality & Files page: one read and one save.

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

    return respond_ok({"trial": engine_mode() == "shadow", **quality_files.read(get_db())})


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
    if engine_mode() == "on":
        from mediaman.domain.engine.importing.run import mark_root

        for path in added:
            mark_root(path)
    return _page()
