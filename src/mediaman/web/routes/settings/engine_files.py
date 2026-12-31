"""Admin JSON routes of the Libraries section: one read, one save, the delete of title rules
nothing uses, and one more try to write to a library folder.

Every route is absent (404) while the engine gate is off.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.engine.gate import engine_mode
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.shared.time import now_iso
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import require_engine, throttled
from mediaman.web.routes.settings.engine_media import library_folders, library_names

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

    model_config = ConfigDict(extra="forbid")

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

    model_config = ConfigDict(extra="forbid")

    plex_library_id: _LibraryId
    kind: Literal["movie", "tv", "anime"] | None = None
    profile: _Key | None = None
    root_folder_id: int | None = None
    new_folder: Annotated[str, StringConstraints(min_length=1, max_length=4096)] | None = None
    series_type_default: Literal["standard", "anime"] | None = None
    monitor_new: Literal["all", "future", "none"] | None = None


class _Save(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profiles: Annotated[list[_Profile], Field(max_length=200)] = []
    libraries: Annotated[list[_Library], Field(max_length=100)] = []


def _with_posters(request: Request, titles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*titles* each with the address of its poster, "" for none."""
    if not titles:
        return titles
    from mediaman.domain.library import catalog
    from mediaman.web.routes.downloads_strip import held_poster, held_ref, library_of, sized_poster
    from mediaman.web.routes.poster.title_art import title_art

    index = library_of(get_db(), request.app.state.config.secret_key)
    view = catalog.download_view()
    view.prime((t["kind"], int(t["ref"].rpartition("-")[2])) for t in titles)
    for title in titles:
        kind, tmdb_id = title["kind"], int(title["ref"].rpartition("-")[2])
        own = (held_ref(index, view, kind, tmdb_id, title["name"]) or "").partition("-")[2]
        poster = title_art(own)["poster_url"] if own else held_poster(kind, tmdb_id)
        # As wide as a row draws it.
        title["poster"] = sized_poster(poster, 44)
    return titles


def _page(request: Request, said: Sequence[str] = ()) -> JSONResponse:
    from mediaman.domain.disks import moved
    from mediaman.domain.engine import quality_files
    from mediaman.domain.engine.library import presence

    conn = get_db()
    page = quality_files.read(conn)
    on = engine_mode() == "on"
    away = set(presence.disconnected(conn)) if on else set()
    unwritable = set(presence.unwritable(conn)) if on else set()
    lost = moved.lost(conn) if away else set()
    for root in page["roots"]:
        # mediaman can't write there, as it was chosen or now; what it holds plays all the same.
        root["unmarked"] = root["path"] in unwritable
        # There or not, it is not the library: its disk is away.
        root["away"] = root["path"] in away and not root["unmarked"]
        # It is the folder that is missing: its disk is there.
        root["lost"] = root["away"] and root["path"] in lost
    own = _with_posters(request, quality_files.titles(conn))
    return respond_ok({"said": said, "own": own, **page})


@router.get("/quality-files")
def read_quality_files(request: Request) -> JSONResponse:
    return _page(request)


@router.get("/quality-files/titles")
def find_titles(
    request: Request,
    q: Annotated[str, Query(max_length=100)] = "",
    offset: Annotated[int, Query(ge=0, le=10**6)] = 0,
) -> JSONResponse:
    """A page of the tracked titles, in the library or asked for, whose name holds *q*."""
    from mediaman.domain.engine import quality_files

    found = quality_files.titles(get_db(), q, offset=offset)
    return respond_ok(
        {
            "titles": _with_posters(request, found[: quality_files.PAGE]),
            "more": len(found) > quality_files.PAGE,
        }
    )


@router.get("/quality-files/titles/{ref}")
def read_title(
    request: Request, ref: Annotated[str, Path(pattern=r"^tmdb-(movie|tv)-[0-9]{1,18}$")]
) -> JSONResponse:
    """One tracked title, as the search gives it, whether or not its quality is its own."""
    from mediaman.domain.engine import quality_files

    found = _with_posters(request, quality_files.titles(get_db(), ref=ref))
    return respond_ok({"title": found[0]}) if found else not_found()


@router.post("/quality-files")
def save_quality_files(
    request: Request, body: _Save, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    from mediaman.domain.disks import moved
    from mediaman.domain.engine import config_store, quality_files
    from mediaman.domain.engine.library import plex_paths

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    profiles = [p.model_dump(exclude_unset=True) for p in body.profiles]
    libraries = [lib.model_dump(exclude_unset=True) for lib in body.libraries]
    # Plex is asked before the save's transaction, and only when a name is needed.
    names = library_names(request) if quality_files.needs_names(conn, profiles, libraries) else {}
    # Here, as setup's routes import the settings ones.
    from mediaman.web.routes import setup_import

    before = setup_import.library_folders(conn)
    # A first folder, which is the library's for good.
    first = {
        lib["plex_library_id"]: lib
        for lib in libraries
        if lib.get("new_folder") and lib["plex_library_id"] not in before
    }
    listed = (library_folders(request) or plex_paths.locations(conn)) if first else {}
    kinds = {s["plex_library_id"]: s["kind"] for s in config_store.list_library_settings(conn)}
    kinds |= {i: lib["kind"] for i, lib in first.items() if lib.get("kind")}
    try:
        for library_id, lib in first.items():
            folder = os.path.normpath(lib["new_folder"])
            why = library_id in kinds and moved.why_not(
                conn, library_id, kinds[library_id], folder, listed
            )
            if why:
                raise quality_files.Refused("wrong_folder", why, library=library_id)
        quality_files.save(conn, profiles, libraries, names=names, now=now_iso())
    except quality_files.Refused as exc:
        return respond_err(exc.code, status=exc.status, message=exc.message, **exc.extra)
    for library_id in first.keys() & kinds.keys():
        moved.forget_typed(conn, library_id, kinds[library_id], listed)
    # Only where a folder is named: any other change says nothing of its disk.
    named = {
        lib["plex_library_id"]
        for lib in libraries
        if lib.get("new_folder") is not None or lib.get("root_folder_id") is not None
    }
    now = setup_import.library_folders(conn)
    quality_files.libraries_added(conn, now.keys() - before.keys())
    chosen = {lib: path for lib, path in now.items() if lib in named}
    if not chosen:
        return _page(request)
    # Only the library's own folder, named once more, is a person's word that it is right as it
    # is: the page fills in the folder of a first save by itself.
    again = [p for lib, p in chosen.items() if before.get(lib) == p]
    setup_import.mark_roots(conn, chosen.values(), again)
    return _page(request, setup_import.said_of_folders(conn, chosen.values()))


@router.delete("/quality-files/rules/{profile_id}")
def delete_title_rules(
    profile_id: Annotated[int, Path(ge=1, le=10**12)], admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Take back rules made for a title whose change was discarded before it got them."""
    from mediaman.domain.engine import quality_files

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    if not quality_files.delete_title_rules(get_db(), profile_id):
        return respond_err("in_use", status=409, message="These rules stay.")
    return respond_ok()


@router.post("/roots/{root_id}/connected")
def say_connected(
    request: Request, root_id: int, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Try once more to write to a library folder that took no writing when it was chosen, and to
    find one that is missing where Plex has it now."""
    from mediaman.domain.disks import moved
    from mediaman.domain.engine.library import presence, store
    from mediaman.web.routes import setup_import

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    path = next((r["path"] for r in store.list_root_folders(conn) if r["id"] == root_id), None)
    if path is None:
        return respond_err("not_found", status=404, message="This folder is gone.")
    if presence.may_try_again(conn, path):
        setup_import.mark_roots(conn, [path])
    if path in presence.away(conn) and not moved.look_again(
        conn, root_id, library_folders(request)
    ):
        message = (
            moved.STILL_MISSING.format(folder=path)
            if moved.missing([path])
            else presence.why_away(conn, path)
        )
        return respond_err("cannot_use", status=409, message=message)
    if path in presence.unwritable(conn):
        message = presence.READ_ONLY.format(folder=path)
        return respond_err("cannot_use", status=409, message=message)
    return respond_ok()
