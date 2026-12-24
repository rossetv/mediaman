"""Admin JSON routes for the engine's download clients: list, add, change and remove.

NZBGet is the one kind. An address or a login is saved only once NZBGet answers to it; a
press that fails saves nothing. A client's password is never sent back: a row carries
``has_password`` only, and a change that leaves it out, or sends it empty, keeps the stored
one. Every route is absent while the engine is off.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.web.cookies import read_session_token
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import (
    KEY_UNREADABLE,
    Name,
    Secret,
    Url,
    keyed_ids,
    not_working,
    place,
    reauth_refusal,
    require_engine,
    throttled,
)
from mediaman.web.routes.settings.engine_downloading import _ask_all

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/engine/clients", dependencies=[Depends(require_engine)])

_KINDS = ("movie", "tv", "anime")
#: Held while one is added, so that two presses never make two.
_adding = threading.Lock()
#: How long an NZBGet that mediaman itself restarts just now is given to answer.
_RESTART_S = 5.0
#: By NZBGet's answer: the field at fault and what is said of it.
_REFUSALS = {
    "login": (
        "password",
        "The user name or password was turned away. If this is NZBGet’s address, check them; if"
        " not, check the address",
    ),
    "add_only": (
        "username",
        "That NZBGet login can only add downloads (use its main one, the ControlUsername)",
    ),
    "name": ("url", "There is no machine by that name"),
    "refused": ("url", "mediaman may not connect to that address"),
    "silent": ("url", "NZBGet isn’t answering at that address right now"),
}


_RESTARTING = "mediaman is restarting NZBGet for a change (save again in a moment)"


def _plain_text(value: str) -> str:
    value = value.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("must not hold line breaks or control characters")
    return value


Text = Annotated[str, Field(max_length=200), AfterValidator(_plain_text)]
Priority = Annotated[int, Field(ge=-100, le=100)]


class _Client(BaseModel):
    """The fields a client has, each with its limits; every one is optional here."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["nzbget"] | None = None
    name: Name | None = None
    url: Url | None = None
    username: Text | None = None
    password: Secret | None = None
    category_movie: Text | None = None
    category_tv: Text | None = None
    category_anime: Text | None = None
    priority_user: Priority | None = None
    priority_auto: Priority | None = None
    enabled: bool | None = None


class _ClientNew(_Client):
    name: Name
    url: Url


def _shape(row: dict[str, Any], keyed: set[int]) -> dict[str, Any]:
    out = {k: row[k] for k in ("id", "kind", "name", "url", "priority_user", "priority_auto")}
    out["username"] = row["username"] or ""
    out["enabled"] = bool(row["enabled"])
    for kind in _KINDS:
        out[f"category_{kind}"] = row[f"category_{kind}"] or ""
    out["has_password"] = row["id"] in keyed
    return out


def _one(conn: sqlite3.Connection, secret_key: str, client_id: int) -> dict[str, Any] | None:
    from mediaman.domain.engine import config_store

    row = config_store.get_client(conn, secret_key, client_id)
    keyed = keyed_ids(conn, "engine_download_clients", "password")
    return None if row is None else _shape(row, keyed)


def _bad(message: str) -> JSONResponse:
    return respond_err("invalid", status=422, message=message)


def _without_nulls(fields: dict[str, Any]) -> str | None:
    """The first field sent as null; a client has no field that can be cleared that way."""
    return next((k for k, v in fields.items() if v is None), None)


@router.get("")
def list_clients(request: Request, admin: str = Depends(get_current_admin)) -> JSONResponse:
    """``{"ok": true, "clients": [...]}``, each client with ``has_password``."""
    from mediaman.domain.engine import config_store

    conn = get_db()
    keyed = keyed_ids(conn, "engine_download_clients", "password")
    rows = config_store.list_clients(conn, request.app.state.config.secret_key)
    return respond_ok({"clients": [_shape(r, keyed) for r in rows]})


def _saved_password(conn: sqlite3.Connection, secret_key: str, client_id: int) -> str | None:
    from mediaman.domain.engine import config_store

    try:
        row = config_store.get_client(conn, secret_key, client_id, with_secret=True)
    except KEY_UNREADABLE:
        return None
    return row["password"] if row else None


def _stranger(row: dict[str, Any]) -> str | None:
    """What to say where something that is not NZBGet answers at the address; None where
    nothing does."""
    from mediaman.domain.engine.clients import nzbget
    from mediaman.domain.engine.clients.base import DownloadClientError

    config = nzbget.NzbgetConfig(row["url"], row["username"] or "", row["password"] or "")
    status = 200
    try:
        nzbget.NzbgetClient(config).call("version")
    except DownloadClientError as exc:
        if isinstance(exc.__cause__, SafeHTTPError):
            status = exc.__cause__.status_code
    else:
        return None
    if status == 0:
        return None
    if status >= 500:
        return (
            "Check the address, or try again later: what answers there has trouble of its own"
            f" (HTTP {status})"
        )
    return "Check the address: what answers there isn’t NZBGet"


def _save(
    request: Request,
    current: dict[str, Any] | None,
    fields: dict[str, Any],
    password: str | None,
) -> Response:
    """Add a client, or change *current*, having asked NZBGet first where its address or
    login is new. Nothing is written for one that does not work."""
    from mediaman.domain.engine import config_store, nzbget_right

    conn = get_db()
    secret_key = request.app.state.config.secret_key
    new = current is None
    row = {"id": 0, "username": "", **(current or {}), **fields}
    saved = None if current is None else _saved_password(conn, secret_key, current["id"])
    moved = current is not None and place(row["url"]) != place(current["url"])
    asked = (
        current is None
        or password not in (None, saved)
        or moved
        or (row["username"] or "") != (current["username"] or "")
    )
    if asked:
        # An id of its own: no other call's answer, given to another password, counts as this one's.
        row |= {"id": object(), "enabled": True, "password": password or saved}
        # Of another address nothing is known.
        restarts = nzbget_right.setting() and not moved
        until = time.monotonic() + (_RESTART_S if restarts else 0)
        while True:
            # The check of the Downloading page, with its time limit.
            got = _ask_all(row, lambda: [], [])[0]
            answer = "silent" if got is None else got.answer
            if answer != "silent" or time.monotonic() >= until:
                break
            time.sleep(0.5)
        if answer != "ok":
            if answer == "silent" and restarts and nzbget_right.setting():
                return not_working("url", _RESTARTING, new)
            # Only where it answered in time, so that one more try does not wait again.
            if got is not None and answer == "silent" and (said := _stranger(row)):
                return not_working("url", said, new)
            return not_working(*_REFUSALS[answer], new)
    if current is None:
        client_id = config_store.add_client(
            conn, secret_key, kind=fields.pop("kind", "nzbget"), password=password, **fields
        )
        logger.info("engine.client_added id=%d", client_id)
    else:
        client_id = current["id"]
        try:
            config_store.update_client(conn, secret_key, client_id, password=password, **fields)
        except KeyError:
            return not_found()
    nzbget_right.look(secret_key)
    return respond_ok({"client": _one(conn, secret_key, client_id)}, status=201 if new else 200)


@router.post("")
def add_client(
    request: Request,
    body: _ClientNew,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Add a client once NZBGet answers; ``{"ok": true, "client": {...}}`` with status 201.
    One already saved at the same address is changed instead, with status 200; while one is
    saved, another address is refused with 409 ``already_connected``. One that does
    not work is refused with 422 ``not_working`` and its ``field``."""
    from mediaman.domain.engine import config_store

    conn = get_db()
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    refused = refused or reauth_refusal(conn, session_token, admin)
    if refused is not None:
        return refused
    fields = body.model_dump(exclude_unset=True)
    password = fields.pop("password", None) or None
    if (null := _without_nulls(fields)) is not None:
        return _bad(f"{null} cannot be empty")
    with _adding:
        wanted = place(body.url)
        rows = config_store.list_clients(conn, request.app.state.config.secret_key)
        there = next((r for r in rows if place(r["url"]) == wanted), None)
        if rows and there is None:
            return respond_err(
                "already_connected",
                status=409,
                message="NZBGet is already connected. Change its address instead",
            )
        if there is not None:
            del fields["name"]
            fields.setdefault("enabled", True)
        return _save(request, there, fields, password)


@router.put("/{client_id}")
def update_client(
    client_id: int,
    request: Request,
    body: _Client,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Change the fields sent; an empty or absent ``password`` keeps the stored one. A new
    address or login is saved only if NZBGet answers to it, else none of what was sent is."""
    from mediaman.domain.engine import config_store

    conn = get_db()
    secret_key = request.app.state.config.secret_key
    current = config_store.get_client(conn, secret_key, client_id)
    if current is None:
        return not_found()
    fields = body.model_dump(exclude_unset=True)
    password = fields.pop("password", None) or None
    if (null := _without_nulls(fields)) is not None:
        return _bad(f"{null} cannot be empty")
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is None and (
        password is not None or fields.get("url", current["url"]) != current["url"]
    ):
        refused = reauth_refusal(conn, session_token, admin)
    if refused is not None:
        return refused
    return _save(request, current, fields, password)


@router.delete("/{client_id}")
def delete_client(
    client_id: int, request: Request, admin: str = Depends(get_current_admin)
) -> Response:
    from mediaman.domain.engine import config_store

    conn = get_db()
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    if config_store.get_client(conn, request.app.state.config.secret_key, client_id) is None:
        return not_found()
    config_store.delete_client(conn, client_id)
    logger.info("engine.client_removed id=%d", client_id)
    return respond_ok()
