"""Downloads: the one list, a title a row, as JSON. The routes only authenticate and hand the
result over. The /downloads address leads to Downloading on Watch.
"""

from __future__ import annotations

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.responses import Response

from mediaman.domain.auth.middleware import (
    get_current_user,
    resolve_admin_page_session,
    resolve_page_session,
)
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.downloads import strip, titles
from mediaman.platform.db import get_db
from mediaman.web.routes.downloads_strip import current, library_of
from mediaman.web.routes.watch.pages import copies_key_valid, downloads_sub_valid, watch_shell

router = APIRouter()


def _is_coming_soon(conn: sqlite3.Connection, secret_key: str, refs: list[str]) -> bool:
    """Whether any title coming soon is one of *refs*, as the shared answer of
    /api/downloads/strip has them: nobody is asked for it past its time."""
    try:
        coming = current(conn, secret_key).strip.coming
    except strip.Unavailable:
        return False
    if not coming:
        return False
    index = library_of(conn, secret_key)
    for kind, tmdb_id in coming:
        held = (index.movies_by_tmdb if kind == "movie" else index.shows_by_tmdb).get(tmdb_id)
        if f"tmdb-{kind}-{tmdb_id}" in refs or (held and held in refs):
            return True
    return False


@router.get("/downloads")
def downloads_page(request: Request) -> Response:
    """The Watch page with Downloading open."""
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    return watch_shell(request, username, conn, dl_open=True)


def _admin_shell(request: Request, valid: bool) -> Response:
    """The Watch page at a page of Downloads that is an admin's alone."""
    resolved = resolve_admin_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    if not valid:
        raise HTTPException(status_code=404)
    username, conn = resolved
    return watch_shell(request, username, conn)


@router.api_route("/downloads/{sub}", methods=["GET", "HEAD"])
def downloads_sub_page(request: Request, sub: str) -> Response:
    return _admin_shell(request, downloads_sub_valid(sub))


@router.api_route("/downloads/copies/{key}", methods=["GET", "HEAD"])
def downloads_copies_page(request: Request, key: str) -> Response:
    return _admin_shell(request, copies_key_valid(key))


@router.get("/api/downloads")
def downloads_api(
    request: Request,
    username: str = Depends(get_current_user),
    soon: Annotated[list[str] | None, Query()] = None,
) -> JSONResponse:
    """Everybody's downloads for an admin, a viewer's own for them. With *soon*, the refs a
    title is known by, only whether it is coming soon: of anybody's, as a title's page says it,
    with nothing of who asked or how far along it is."""
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    if soon:
        return JSONResponse({"soon": _is_coming_soon(conn, secret_key, soon)})
    admin = get_user_role(conn, username) == "admin"
    return JSONResponse(titles.answer(conn, secret_key, username, admin=admin))
