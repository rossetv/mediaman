"""Admin JSON routes for the engine's Newznab indexers: list, add, change, remove and test.

An indexer's api key is never sent back: a row carries ``has_key`` only. A change that
leaves the key out, or sends it empty, keeps the stored one. Every route is absent while
the engine is off.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit.instances import SETTINGS_TEST_LIMITER, SETTINGS_WRITE_LIMITER
from mediaman.shared.time import now_iso
from mediaman.web.cookies import read_session_token
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import (
    KEY_UNREADABLE,
    KEY_UNREADABLE_WORDS,
    Name,
    Secret,
    Url,
    indexers_changed,
    keyed_ids,
    reauth_refusal,
    require_engine,
    throttled,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/engine/indexers", dependencies=[Depends(require_engine)])

#: What changing needs a recent password check: where the key is sent.
_SENSITIVE = ("base_url", "api_path")
_BOOLEANS = ("rss_enabled", "search_enabled", "enabled")
_STATUS_TIMES = ("disabled_until", "last_rss_at", "last_search_at")


def _api_path(value: str) -> str:
    if not value.startswith("/") or any(c in value for c in "?# ") or not value.isprintable():
        raise ValueError("must be a path that starts with / and holds no query or spaces")
    return value


def _day(value: str) -> str:
    try:
        # The form's own floor.
        if date.fromisoformat(value).isoformat() == value and value >= "2000-01-01":
            return value
    except ValueError:
        pass
    raise ValueError("must be a date such as 2028-01-03")


Day = Annotated[str, AfterValidator(_day)]
ApiPath = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_api_path)]
Limit = Annotated[int, Field(ge=1, le=1_000_000)]


class _Indexer(BaseModel):
    """The fields an indexer has, each with its limits; every one is optional here."""

    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    base_url: Url | None = None
    api_path: ApiPath | None = None
    api_key: Secret | None = None
    categories: (
        Annotated[list[Annotated[int, Field(ge=0, le=99999)]], Field(max_length=200)] | None
    ) = None
    priority: Annotated[int, Field(ge=1, le=50)] | None = None
    rss_enabled: bool | None = None
    search_enabled: bool | None = None
    enabled: bool | None = None
    daily_query_limit: Limit | None = None
    daily_grab_limit: Limit | None = None
    expires_on: Day | None = None


class _IndexerNew(_Indexer):
    name: Name
    base_url: Url
    api_key: Annotated[Secret, Field(min_length=1)]


def _null_field(fields: dict[str, Any]) -> str | None:
    """The first field sent as null that may not be: only a daily limit or the expiry date can
    be cleared."""
    return next(
        (
            k
            for k, v in fields.items()
            if v is None and not (k.endswith("_limit") or k == "expires_on")
        ),
        None,
    )


def _iso(value: object) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _why(reason: str | None) -> str | None:
    """The kept reason an indexer failed, as a sentence for a person."""
    if not reason:
        return reason
    from mediaman.domain.engine.indexers.newznab import plain_failure

    said = plain_failure(reason)
    return said[:1].upper() + said[1:] + "."


def _set_expiry(conn: sqlite3.Connection, indexer_id: int, day: str | None) -> None:
    from mediaman.domain.engine import config_store
    from mediaman.domain.mail import indexer_expiry

    config_store.set_indexer_expiry(
        conn,
        indexer_id,
        None if day is None else date.fromisoformat(day),
        indexer_expiry.local_today(conn),
    )


def _shape(
    row: dict[str, Any], keyed: set[int], status: dict[str, Any], today: date
) -> dict[str, Any]:
    out = {k: row[k] for k in ("id", "name", "base_url", "api_path", "categories", "priority")}
    out.update({k: bool(row[k]) for k in _BOOLEANS})
    out.update({k: row[k] for k in ("daily_query_limit", "daily_grab_limit", "added_at")})
    out["has_key"] = row["id"] in keyed
    out["expires_on"] = expires = row["expires_on"]
    # Days are counted here, in the daily jobs' time zone, so the page and the mail agree.
    out["expires_in"] = (date.fromisoformat(expires) - today).days if expires else None
    out["status"] = {
        "failure_count": status["failure_count"],
        "last_failure_reason": _why(status["last_failure_reason"]),
        **{k: _iso(status[k]) for k in _STATUS_TIMES},
    }
    return out


def _one(conn: sqlite3.Connection, secret_key: str, indexer_id: int) -> dict[str, Any] | None:
    from mediaman.domain.engine import config_store
    from mediaman.domain.mail import indexer_expiry

    row = config_store.get_indexer(conn, secret_key, indexer_id)
    if row is None:
        return None
    keyed = keyed_ids(conn, "engine_indexers", "api_key")
    status = config_store.get_indexer_status(conn, indexer_id)
    return _shape(row, keyed, status, indexer_expiry.local_today(conn))


@router.get("")
def list_indexers(request: Request, admin: str = Depends(get_current_admin)) -> JSONResponse:
    """``{"ok": true, "indexers": [...]}``, each indexer with ``has_key`` and its ``status``."""
    from mediaman.domain.engine import config_store
    from mediaman.domain.mail import indexer_expiry

    conn = get_db()
    keyed = keyed_ids(conn, "engine_indexers", "api_key")
    rows = config_store.list_indexers(conn, request.app.state.config.secret_key)
    today = indexer_expiry.local_today(conn)
    return respond_ok(
        {
            "indexers": [
                _shape(r, keyed, config_store.get_indexer_status(conn, r["id"]), today)
                for r in rows
            ]
        }
    )


@router.post("")
def add_indexer(
    request: Request,
    body: _IndexerNew,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Add an indexer; ``{"ok": true, "indexer": {...}}`` with status 201."""
    from mediaman.domain.engine import config_store

    conn = get_db()
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    refused = refused or reauth_refusal(conn, session_token, admin)
    if refused is not None:
        return refused
    fields = body.model_dump(exclude_unset=True)
    if (null := _null_field(fields)) is not None:
        return _bad(f"{null} cannot be empty")
    secret_key = request.app.state.config.secret_key
    expires_on = fields.pop("expires_on", None)
    indexer_id = config_store.add_indexer(
        conn,
        secret_key,
        name=fields.pop("name"),
        base_url=fields.pop("base_url"),
        api_key=fields.pop("api_key"),
        now=now_iso(),
        **fields,
    )
    if expires_on is not None:
        _set_expiry(conn, indexer_id, expires_on)
    logger.info("engine.indexer_added id=%d", indexer_id)
    indexers_changed(request)
    return respond_ok({"indexer": _one(conn, secret_key, indexer_id)}, status=201)


@router.put("/{indexer_id}")
def update_indexer(
    indexer_id: int,
    request: Request,
    body: _Indexer,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Change the fields sent; an empty or absent ``api_key`` keeps the stored key. A limit
    or the expiry date sent as null is cleared."""
    from mediaman.domain.engine import config_store

    conn = get_db()
    secret_key = request.app.state.config.secret_key
    current = config_store.get_indexer(conn, secret_key, indexer_id)
    if current is None:
        return not_found()
    fields = body.model_dump(exclude_unset=True)
    api_key = fields.pop("api_key", None) or None
    if (null := _null_field(fields)) is not None:
        return _bad(f"{null} cannot be empty")
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is None and (
        api_key is not None or any(k in fields and fields[k] != current[k] for k in _SENSITIVE)
    ):
        refused = reauth_refusal(conn, session_token, admin)
    if refused is not None:
        return refused
    # Only when sent: a request without the field keeps the date.
    dated = "expires_on" in fields
    expires_on = fields.pop("expires_on", None)
    try:
        config_store.update_indexer(conn, secret_key, indexer_id, api_key=api_key, **fields)
        if dated:
            _set_expiry(conn, indexer_id, expires_on)
    except KeyError:
        return not_found()
    indexers_changed(request)
    return respond_ok({"indexer": _one(conn, secret_key, indexer_id)})


@router.delete("/{indexer_id}")
def delete_indexer(
    indexer_id: int, request: Request, admin: str = Depends(get_current_admin)
) -> Response:
    from mediaman.domain.engine import config_store

    conn = get_db()
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    if config_store.get_indexer(conn, request.app.state.config.secret_key, indexer_id) is None:
        return not_found()
    config_store.delete_indexer(conn, indexer_id)
    logger.info("engine.indexer_removed id=%d", indexer_id)
    indexers_changed(request)
    return respond_ok()


@router.post("/{indexer_id}/test")
def try_indexer(
    indexer_id: int, request: Request, admin: str = Depends(get_current_admin)
) -> Response:
    """Try the saved indexer: its capabilities and one small search.

    ``{"ok": true, "message": "..."}`` on success; ``{"ok": false, "error": "test_failed",
    "message": "..."}`` with status 200 when the indexer cannot be used. The message never
    holds the key or an address.
    """
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.indexers.check import check_indexer
    from mediaman.domain.engine.indexers.newznab import NewznabConfig

    conn = get_db()
    refused = throttled(SETTINGS_TEST_LIMITER, admin, "Too many tests.")
    if refused is not None:
        return refused
    try:
        row = config_store.get_indexer(
            conn, request.app.state.config.secret_key, indexer_id, with_secret=True
        )
    except KEY_UNREADABLE:
        logger.warning("the saved key of indexer %d could not be opened", indexer_id)
        return respond_err("test_failed", status=200, message=KEY_UNREADABLE_WORDS)
    if row is None:
        return not_found()
    config = NewznabConfig(
        base_url=row["base_url"],
        api_key=row["api_key"] or "",
        name=row["name"],
        id=row["id"],
        api_path=row["api_path"],
        inside_address=row["inside_address"],
    )
    worked = config_store.indexer_has_answered(conn, indexer_id)
    result = check_indexer(config, row["categories"], worked=worked)
    if result.ok:
        return respond_ok({"message": result.message})
    return respond_err("test_failed", status=200, message=result.message)


def _bad(message: str) -> JSONResponse:
    return respond_err("invalid", status=422, message=message)
