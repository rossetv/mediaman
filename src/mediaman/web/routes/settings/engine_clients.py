"""Admin JSON routes for the engine's download clients: list, add, change, remove and test.

NZBGet is the one kind. A client's password is never sent back: a row carries
``has_password`` only, and a change that leaves it out, or sends it empty, keeps the stored
one. Every route is absent while the engine is off.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.platform.db import get_db, write_transaction
from mediaman.platform.rate_limit.instances import SETTINGS_TEST_LIMITER, SETTINGS_WRITE_LIMITER
from mediaman.web.cookies import read_session_token
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import (
    KEY_UNREADABLE,
    KEY_UNREADABLE_WORDS,
    Name,
    Secret,
    Url,
    keyed_ids,
    reauth_refusal,
    require_engine,
    throttled,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/engine/clients", dependencies=[Depends(require_engine)])

_KINDS = ("movie", "tv", "anime")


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


def _forget_seen(conn: sqlite3.Connection, client_id: int) -> None:
    """Drop what a check kept of the client at the address it had."""
    with write_transaction(conn):
        conn.execute("DELETE FROM engine_meta WHERE key = ?", (f"client_seen:{client_id}",))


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


@router.post("")
def add_client(
    request: Request,
    body: _ClientNew,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Add a client; ``{"ok": true, "client": {...}}`` with status 201."""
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
    secret_key = request.app.state.config.secret_key
    client_id = config_store.add_client(
        conn,
        secret_key,
        kind=fields.pop("kind", "nzbget"),
        name=fields.pop("name"),
        url=fields.pop("url"),
        password=password,
        **fields,
    )
    logger.info("engine.client_added id=%d", client_id)
    return respond_ok({"client": _one(conn, secret_key, client_id)}, status=201)


@router.put("/{client_id}")
def update_client(
    client_id: int,
    request: Request,
    body: _Client,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Change the fields sent; an empty or absent ``password`` keeps the stored one."""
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
    try:
        config_store.update_client(conn, secret_key, client_id, password=password, **fields)
    except KeyError:
        return not_found()
    if fields.get("url", current["url"]) != current["url"]:
        _forget_seen(conn, client_id)
    return respond_ok({"client": _one(conn, secret_key, client_id)})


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
    _forget_seen(conn, client_id)
    logger.info("engine.client_removed id=%d", client_id)
    return respond_ok()


@router.post("/{client_id}/test")
def try_client(
    client_id: int, request: Request, admin: str = Depends(get_current_admin)
) -> Response:
    """Check the saved client in plain words.

    ``{"ok": bool, "results": [{"level": "ok" | "problem" | "slower", "text": "..."}]}``,
    always with status 200 once the client exists. ``ok`` is false when any line is a
    ``problem``; ``slower`` means finished downloads will be copied instead of renamed.
    """
    from mediaman.domain.engine import config_store, health_check
    from mediaman.domain.engine.clients.checks import Level

    conn = get_db()
    refused = throttled(SETTINGS_TEST_LIMITER, admin, "Too many tests.")
    if refused is not None:
        return refused
    try:
        row = config_store.get_client(
            conn, request.app.state.config.secret_key, client_id, with_secret=True
        )
    except KEY_UNREADABLE:
        logger.warning("the saved password of client %d could not be opened", client_id)
        return respond_err(
            "test_failed",
            status=200,
            results=[{"level": Level.PROBLEM.value, "text": KEY_UNREADABLE_WORDS}],
        )
    if row is None:
        return not_found()
    check = health_check.client_check(conn, row, client_id)
    results = [{"level": r.level.value, "text": r.text} for r in check()]
    if any(r["level"] == Level.PROBLEM for r in results):
        return respond_err("test_failed", status=200, results=results)
    return respond_ok({"results": results})
