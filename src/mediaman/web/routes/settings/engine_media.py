"""Admin JSON routes for the engine's media settings: quality profiles, library settings,
root folders, remote path mappings, the numbering conflicts and the fixed file naming.

Every route is absent (404) while the engine gate is off. A change is checked before it is
stored, and a refusal says in plain words what is in the way.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from typing import TYPE_CHECKING, Annotated, Any, Literal

import requests as _requests
from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse
from plexapi.exceptions import PlexApiException
from pydantic import BaseModel, Field, StringConstraints, model_validator

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library.metadata.build import build_plex_from_db
from mediaman.platform.db import get_db
from mediaman.platform.db.engine_schema import DEFAULT_PROFILE_NAMES
from mediaman.platform.http import SafeHTTPError, SSRFRefused
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.shared.settings_reader import ConfigDecryptError
from mediaman.shared.time import now_iso
from mediaman.web.cookies import read_session_token
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import reauth_refusal, require_engine, throttled

if TYPE_CHECKING:
    from mediaman.domain.engine import config_store

logger = logging.getLogger(__name__)


router = APIRouter(
    prefix="/api/engine", dependencies=[Depends(require_engine), Depends(get_current_admin)]
)

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
_Path = Annotated[str, StringConstraints(min_length=1, max_length=4096)]
_Quality = Annotated[str, StringConstraints(min_length=1, max_length=40)]
_Terms = Annotated[list[_Text], Field(max_length=100)]


# === Quality profiles ===


class _ProfileChange(BaseModel):
    """A profile edit: only the fields sent change."""

    name: _Text | None = None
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


class _ProfileNew(_ProfileChange):
    name: _Text
    kind: Literal["movie", "tv"]
    min_quality: _Quality
    cutoff_quality: _Quality
    max_quality: _Quality


def _quality_names(kind: Literal["movie", "tv"]) -> list[str]:
    """The qualities a profile of *kind* may be bounded by, worst first."""
    from mediaman.domain.engine.release import quality as q

    return [x.name for tier in q.ladder(kind) for x in tier if x != q.UNKNOWN]


def _places(kind: Literal["movie", "tv"]) -> dict[str, int]:
    """Each quality's tier on the ladder; qualities of one tier rank level."""
    from mediaman.domain.engine.release import quality as q

    return {
        x.name: place for place, tier in enumerate(q.ladder(kind)) for x in tier if x != q.UNKNOWN
    }


def _rank_for(kind: Literal["movie", "tv"]) -> config_store.Rank:
    return _places(kind).get


_PROFILE_FLAGS = (
    "upgrades_allowed",
    "upgrade_revisions",
    "dolby_vision_allowed",
    "prefer_original_language",
    "refuse_without_preferred",
)


def _profile_out(row: dict[str, Any]) -> dict[str, Any]:
    """The profile as the page reads it; ``default`` marks the one a new library of its kind
    takes."""
    flags = {flag: bool(row[flag]) for flag in _PROFILE_FLAGS}
    return {**row, **flags, "default": row["name"] == DEFAULT_PROFILE_NAMES[row["kind"]]}


@router.get("/profiles")
def list_profiles() -> JSONResponse:
    from mediaman.domain.engine import config_store

    return respond_ok(
        {
            "profiles": [_profile_out(p) for p in config_store.list_profiles(get_db())],
            "qualities": {kind: _quality_names(kind) for kind in ("movie", "tv")},
            "quality_ranks": {kind: _places(kind) for kind in ("movie", "tv")},
        }
    )


@router.post("/profiles")
def add_profile(body: _ProfileNew, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.engine import config_store

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    fields = body.model_dump(exclude_unset=True)
    try:
        profile_id = config_store.add_profile(conn, rank=_rank_for(body.kind), **fields)
    except ValueError as exc:
        return respond_err("invalid_profile", message=str(exc))
    except sqlite3.IntegrityError:
        return respond_err("name_taken", status=409, message="A profile has this name already.")
    profile = config_store.get_profile(conn, profile_id)
    assert profile is not None
    return respond_ok({"profile": _profile_out(profile)}, status=201)


@router.put("/profiles/{profile_id}")
def update_profile(
    profile_id: int, body: _ProfileChange, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    from mediaman.domain.engine import config_store

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    current = config_store.get_profile(conn, profile_id)
    if current is None:
        return respond_err("not_found", status=404, message="No such profile.")
    changes = body.model_dump(exclude_unset=True)
    # An unset field stays; a null one is a value only where the column holds one.
    nullable = {"preferred_language", "min_mb_per_min", "max_mb_per_min"}
    changes = {k: v for k, v in changes.items() if v is not None or k in nullable}
    kind = changes.get("kind", current["kind"])
    try:
        config_store.update_profile(conn, profile_id, _rank_for(kind), **changes)
    except config_store.ProfileInUse as exc:
        return respond_err("in_use", status=409, message=str(exc))
    except ValueError as exc:
        return respond_err("invalid_profile", message=str(exc))
    except sqlite3.IntegrityError:
        return respond_err("name_taken", status=409, message="A profile has this name already.")
    profile = config_store.get_profile(conn, profile_id)
    assert profile is not None
    return respond_ok({"profile": _profile_out(profile)})


@router.delete("/profiles/{profile_id}")
def delete_profile(profile_id: int, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.engine import config_store

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    try:
        config_store.delete_profile(get_db(), profile_id)
    except KeyError:
        return respond_err("not_found", status=404, message="No such profile.")
    except config_store.ProfileInUse as exc:
        return respond_err("in_use", status=409, message=str(exc))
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


class _LibrarySettings(BaseModel):
    """What a library gives the titles added to it; a save replaces the whole record."""

    kind: Literal["movie", "tv", "anime"]
    profile_id: int | None = None
    root_folder_id: int | None = None
    series_type_default: Literal["standard", "anime"] = "standard"
    monitor_new: Literal["all", "future", "none"] = "all"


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


def _library_out(library_id: str, plex: dict[str, Any] | None, settings: Any) -> dict[str, Any]:
    plex_type = plex.get("type") if plex else None
    return {
        "plex_library_id": library_id,
        "title": plex.get("title") if plex else None,
        "type": plex_type,
        "suggested_kind": _KIND_OF_PLEX_TYPE.get(plex_type or ""),
        "settings": None
        if settings is None
        else {k: settings[k] for k in _LibrarySettings.model_fields},
    }


@router.get("/libraries")
def list_libraries(request: Request) -> JSONResponse:
    from mediaman.domain.engine import config_store

    conn = get_db()
    plex = _plex_libraries(request)
    saved = {s["plex_library_id"]: s for s in config_store.list_library_settings(conn)}
    libraries = [
        _library_out(str(lib["id"]), lib, saved.pop(str(lib["id"]), None)) for lib in plex or []
    ]
    # A library with settings that Plex no longer lists (or while Plex is out of reach).
    libraries += [_library_out(library_id, None, s) for library_id, s in saved.items()]
    return respond_ok({"libraries": libraries, "plex_available": plex is not None})


def _check_library(conn: Any, body: _LibrarySettings) -> JSONResponse | None:
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.library import store

    titles = "movie" if body.kind == "movie" else "tv"
    if body.profile_id is not None:
        profile = config_store.get_profile(conn, body.profile_id)
        if profile is None:
            return respond_err("no_profile", message="No such quality profile.")
        if profile["kind"] != titles:
            return respond_err(
                "wrong_profile", message=f"This library needs a {titles} quality profile."
            )
    if body.root_folder_id is not None:
        root = next(
            (r for r in store.list_root_folders(conn) if r["id"] == body.root_folder_id), None
        )
        if root is None:
            return respond_err("no_root", message="No such root folder.")
        if root["kind"] not in ({"movie"} if titles == "movie" else {"tv", "anime"}):
            return respond_err("wrong_root", message=f"This library needs a {titles} root folder.")
    return None


@router.put("/libraries/{plex_library_id}")
def set_library(
    plex_library_id: Annotated[str, Path(min_length=1, max_length=64)],
    body: _LibrarySettings,
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    from mediaman.domain.engine import config_store

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    refused = _check_library(conn, body)
    if refused is not None:
        return refused
    config_store.set_library_settings(conn, plex_library_id, **body.model_dump())
    saved = config_store.get_library_settings(conn, plex_library_id)
    return respond_ok({"library": _library_out(plex_library_id, None, saved)})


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


class _Accept(BaseModel):
    """Settle an episode where it is, or move it to the given season and episode."""

    season_number: Annotated[int, Field(ge=0)] | None = None
    episode_number: Annotated[int, Field(ge=1)] | None = None

    @model_validator(mode="after")
    def _both_or_neither(self) -> _Accept:
        if (self.season_number is None) != (self.episode_number is None):
            raise ValueError("give both the season and the episode number, or neither")
        return self


@router.get("/numbering-review")
def list_numbering_review() -> JSONResponse:
    """The episodes whose number is in doubt, and those whose file is another show's."""
    from mediaman.domain.engine.library import namesakes, store

    conn = get_db()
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
    return respond_ok({"episodes": items, "others": others})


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
    }.get(row["other_show_state"])
    if doubt:
        return f"{doubt} Replace it, or keep it?"
    known = f"This is {other}, not {show}."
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
    from mediaman.domain.engine.library import namesakes

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    try:
        namesakes.settle(get_db(), file_id, replace=body.replace)
    except LookupError:
        return respond_err("not_found", status=404, message="This file was dealt with already.")
    return respond_ok()


class _Keep(BaseModel):
    """The episodes the page showed: only those are settled."""

    episode_ids: Annotated[list[int], Field(max_length=10_000)]


@router.post("/numbering-review/series/{series_id}/keep")
def keep_numbering(
    series_id: int, body: _Keep, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Settle the given flagged episodes of one show where they are. ``kept`` lists those
    settled; ``left`` counts those that cannot stay, their number being another episode's."""
    from mediaman.domain.engine.library import store

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    shown = set(body.episode_ids)
    kept: list[int] = []
    left = 0
    for row in store.episodes_for_review(conn, series_id):
        if row["id"] not in shown:
            continue
        try:
            store.accept_source_numbering(conn, row["id"])
        except LookupError:
            continue  # gone meanwhile
        except ValueError:
            left += 1
        else:
            kept.append(row["id"])
    return respond_ok({"kept": kept, "left": left})


@router.post("/numbering-review/{episode_id}/accept")
def accept_numbering(
    episode_id: int, body: _Accept | None = None, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    from mediaman.domain.engine.library import store

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    episode = store.get_episode(conn, episode_id)
    if episode is None or not (
        episode["numbering_review"] or episode["review_reason"] == store.CLAIMED
    ):
        return respond_err("not_found", status=404, message="No such episode waiting for review.")
    body = body or _Accept()
    try:
        store.accept_source_numbering(conn, episode_id, body.season_number, body.episode_number)
    except LookupError:
        return respond_err("not_found", status=404, message="No such episode waiting for review.")
    except ValueError as exc:
        return respond_err("numbering_taken", status=409, message=str(exc))
    return respond_ok()


# === Naming ===


@router.get("/naming")
def naming_formats() -> JSONResponse:
    """The fixed formats files are named by, as text, with an invented example of each."""
    from mediaman.domain.engine.importing import naming
    from mediaman.domain.engine.release import quality as q

    episode = naming.episode_target(
        "Example Show",
        [naming.NamedEpisode(1, 2, "Pilot")],
        q.WEBDL_1080P,
        q.Revision(),
        ".mkv",
    )
    movie = naming.movie_target("Example Movie", 2001, ".mkv")
    return respond_ok(
        {
            "episode": {
                "format": "{Series Title}/Season {season}/{Series Title} - S{season:00}E{episode:00}"
                " - {Episode Title} {Quality Full}",
                "multi_episode": "S{season:00}E{episode:00}-E{last episode:00}",
                "specials_folder": "Specials",
                "example": episode.relative_path,
            },
            "movie": {
                "format": "{Movie Title} ({Release Year})/{Movie Title} {Release Year}",
                "example": movie.relative_path,
            },
        }
    )
