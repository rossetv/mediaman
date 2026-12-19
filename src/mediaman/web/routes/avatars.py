"""People's avatars: choose a drawn one, upload a photo, remove it, and see it."""

from __future__ import annotations

import logging
import pathlib
import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.avatars import drawn, files, photo
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.repository import avatars
from mediaman.web.repository.tv import shares_a_tv
from mediaman.web.responses import respond_err, respond_ok

logger = logging.getLogger(__name__)

router = APIRouter()

_CHANGE_LIMITER = RateLimiter(max_attempts=20, window_seconds=60, key="actor")
_UPLOAD_LIMITER = RateLimiter(max_attempts=20, window_seconds=3600, key="actor")

_MESSAGES = {
    "not_a_photo": "That file is not a photo mediaman can use. Choose a JPEG, PNG or WebP.",
    "too_big": photo.too_big_message(),
    "too_small": f"That photo is too small. It needs at least {photo.MIN_SIDE} pixels each way.",
    "too_large": f"That photo is too large. The most is {photo.MAX_SIDE} pixels each way.",
    "too_many_requests": "Too many tries. Wait a while and try again.",
    "not_saved": "Couldn’t save your picture. Try again.",
}
_STATUS = {"too_big": 413, "too_many_requests": 429, "not_saved": 500}


class _ChooseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    choice: int = Field(strict=True, ge=1, le=drawn.COUNT)


def _refuse(reason: str) -> JSONResponse:
    return respond_err(reason, status=_STATUS.get(reason, 400), message=_MESSAGES[reason])


def _user_id(conn: sqlite3.Connection, username: str) -> int:
    user_id = avatars.find_user_id(conn, username)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user_id


def _view(conn: sqlite3.Connection, user_id: int) -> JSONResponse:
    avatar = avatars.get_avatar(conn, user_id)
    kind = "photo" if avatar.file_name else "drawn" if avatar.choice else "default"
    return respond_ok(
        {
            "kind": kind,
            "choice": avatar.choice,
            "default": drawn.default_choice(user_id),
            "url": avatar.url,
            "drawn": [drawn.url(choice) for choice in range(1, drawn.COUNT + 1)],
        }
    )


def _tidy(conn: sqlite3.Connection, unused: str | None) -> None:
    where = files.folder(conn)
    files.remove(where, unused)
    files.sweep(where, avatars.file_names(conn))


@router.get("/api/account/avatar")
def api_my_avatar(username: str = Depends(get_current_user)) -> JSONResponse:
    conn = get_db()
    return _view(conn, _user_id(conn, username))


@router.put("/api/account/avatar")
def api_choose_avatar(body: _ChooseBody, username: str = Depends(get_current_user)) -> JSONResponse:
    conn = get_db()
    user_id = _user_id(conn, username)
    if not _CHANGE_LIMITER.check(username):
        return _refuse("too_many_requests")
    _tidy(conn, avatars.set_drawn(conn, user_id, body.choice))
    return _view(conn, user_id)


@router.delete("/api/account/avatar")
def api_remove_avatar(username: str = Depends(get_current_user)) -> JSONResponse:
    conn = get_db()
    user_id = _user_id(conn, username)
    if not _CHANGE_LIMITER.check(username):
        return _refuse("too_many_requests")
    _tidy(conn, avatars.clear(conn, user_id))
    return _view(conn, user_id)


@router.put("/api/account/avatar/photo")
async def api_upload_avatar(
    request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """Take a photo as the request's whole body; its declared type is not looked at."""
    if not _UPLOAD_LIMITER.check(username):
        return _refuse("too_many_requests")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > photo.MAX_BYTES:
            return _refuse("too_big")
        data += chunk
    return await run_in_threadpool(_save_photo, username, bytes(data))


def _save_photo(username: str, data: bytes) -> JSONResponse:
    try:
        cleaned = photo.shrink(photo.clean(data), photo.KEPT_SIDE)
    except photo.PhotoError as exc:
        return _refuse(exc.reason)
    conn = get_db()
    user_id = _user_id(conn, username)
    where = files.folder(conn)
    try:
        name = files.write(where, cleaned)
    except OSError:
        logger.exception("could not keep an avatar")
        return _refuse("not_saved")
    try:
        unused = avatars.set_upload(conn, user_id, name)
    except sqlite3.Error:
        files.remove(where, name)
        logger.exception("could not save an avatar")
        return _refuse("not_saved")
    _tidy(conn, unused)
    return _view(conn, user_id)


@router.get("/api/avatars/{user_id}")
def api_avatar(
    user_id: Annotated[int, Path(ge=1, le=2**63 - 1)],
    v: str = "",
    s: int | None = None,
    username: str = Depends(get_current_user),
) -> Response:
    """Serve a photo to its owner, to admins, who see it in the lists of people, and to those
    paired with a TV with them, who see it beside their name on it."""
    conn = get_db()
    if (
        user_id != _user_id(conn, username)
        and get_user_role(conn, username) != "admin"
        and not shares_a_tv(conn, username, user_id)
    ):
        raise HTTPException(status_code=404, detail="Not found")
    return photo_answer(conn, user_id, v, s)


def photo_answer(
    conn: sqlite3.Connection, user_id: int, v: str, side: int | None = None
) -> Response:
    """The person's photo, the smallest of its sizes at least *side* wide (the largest without
    one), or a redirect to their drawing where they have none to read."""
    avatar = avatars.get_avatar(conn, user_id)
    wanted = photo.SIZES[-1] if side is None else side
    fits = next((size for size in photo.SIZES if size >= wanted), photo.SIZES[-1])
    data = _sized(files.folder(conn), avatar.file_name, fits) if avatar.file_name else None
    kind = photo.content_type(data) if data else None
    if data is None or kind is None:
        choice = avatar.choice or drawn.default_choice(user_id)
        return RedirectResponse(
            drawn.url(choice), status_code=302, headers={"Cache-Control": "no-store, private"}
        )
    current = v == avatar.version
    return Response(
        data,
        media_type=kind,
        headers={
            "Cache-Control": "private, max-age=31536000, immutable"
            if current
            else "private, no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _sized(where: pathlib.Path, name: str, side: int) -> bytes | None:
    """The photo *name* made *side* wide, from the copy kept of it or made now and kept."""
    copy = files.copy_name(name, side)
    data = files.read(where, copy)
    if data is not None:
        return data
    data = files.read(where, name)
    if data is None:
        return None
    try:
        small = photo.shrink(data, side)
    except Exception:
        # Kept as the copy too, so it is tried once and not on every request.
        logger.warning("could not make an avatar smaller", exc_info=True)
        small = data
    try:
        files.write(where, small, copy)
    except OSError:
        logger.warning("could not keep a smaller avatar", exc_info=True)
    return small
