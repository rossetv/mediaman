"""Admin JSON routes for the engine's Newznab indexers: add, change and remove.

An address or a key is saved only once the indexer answers to it; a press that fails saves
nothing. An indexer's api key is never sent back: a row carries ``has_key`` only. A change that
leaves the key out, or sends it empty, keeps the stored one. Every route is absent while
the engine is off.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from dataclasses import replace
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.shared.time import now_iso
from mediaman.web.cookies import read_session_token
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import (
    KEY_UNREADABLE,
    Name,
    Secret,
    Url,
    indexers_changed,
    keyed_ids,
    not_working,
    place,
    reauth_refusal,
    require_engine,
    throttled,
)
from mediaman.web.routes.settings.engine_downloading import _INDEXER_S, _ask_all, _record

if TYPE_CHECKING:
    from mediaman.domain.engine.indexers.search import IndexerOutcome

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/engine/indexers", dependencies=[Depends(require_engine)])

#: What changing needs a recent password check: where the key is sent.
_SENSITIVE = ("base_url", "api_path")
_BOOLEANS = ("rss_enabled", "search_enabled", "enabled")
_STATUS_TIMES = ("disabled_until", "last_rss_at", "last_search_at")
#: Held while one is added, so that two presses never make two.
_adding = threading.Lock()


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


def _no_id_twice(levels: list[list[int]]) -> list[list[int]]:
    ids = [i for level in levels for i in level]
    if len(ids) != len(set(ids)):
        raise ValueError("must not name an indexer twice")
    return levels


class _Order(BaseModel):
    """The indexers' ids level by level, best first."""

    model_config = ConfigDict(extra="forbid")

    levels: Annotated[
        list[Annotated[list[int], Field(min_length=1)]],
        Field(min_length=1, max_length=50),
        AfterValidator(_no_id_twice),
    ]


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


def _place(base_url: str, api_path: str) -> tuple[tuple[str, str, str], str]:
    """What makes two addresses the same indexer."""
    return place(base_url), api_path.rstrip("/")


def _saved_key(conn: sqlite3.Connection, secret_key: str, indexer_id: int) -> str | None:
    from mediaman.domain.engine import config_store

    try:
        row = config_store.get_indexer(conn, secret_key, indexer_id, with_secret=True)
    except KEY_UNREADABLE:
        return None
    return row["api_key"] if row else None


def _ask(row: dict[str, Any], key: str) -> IndexerOutcome | None:
    """One check of an indexer as *row* would have it; None when it did not answer in time."""
    from mediaman.domain.engine.indexers.newznab import NewznabClient, NewznabConfig
    from mediaman.domain.engine.indexers.search import IndexerSlot

    config = NewznabConfig(
        base_url=row["base_url"],
        api_key=key,
        name=row["name"],
        id=row["id"],
        api_path=row["api_path"],
        inside_address=row["inside_address"],
    )
    slot = IndexerSlot(id=row["id"], name=row["name"], client=NewznabClient(config))
    outcomes = _ask_all(None, None, [(slot, row["categories"])])[2]
    return outcomes[0] if outcomes else None


def _who_answers(row: dict[str, Any]) -> Literal["indexer", "other", "unsure"]:
    """What is at the address, asked for its capabilities without a key: an indexer mostly
    gives them, or refuses in its own XML."""
    from mediaman.domain.engine.indexers import newznab
    from mediaman.platform.http.client import SafeHTTPRateLimited

    config = newznab.NewznabConfig(
        base_url=row["base_url"],
        api_key="",
        name=row["name"],
        id=row["id"],
        api_path=row["api_path"],
        inside_address=row["inside_address"],
    )
    try:
        caps = newznab.NewznabClient(config).caps(timeout=_INDEXER_S)
    except newznab.NewznabCredentialsError:
        return "indexer"
    except newznab.NewznabIndexerError as exc:
        if "indexer error" in str(exc):
            return "indexer"
        status = exc.code
        unsure = status is not None and (status in (0, 401, 403) or status >= 500)
        return "unsure" if unsure else "other"
    except (newznab.NewznabError, SafeHTTPRateLimited):
        return "unsure"
    # Any page that reads as XML parses, to capabilities that hold nothing.
    held = caps.search or caps.tv_search or caps.movie_search or caps.categories
    return "indexer" if held else "other"


def _refusal(outcome: IndexerOutcome | None, row: dict[str, Any], new: bool) -> JSONResponse | None:
    """Why what was checked is not to be saved; None for one that works, or would but for a
    limit."""
    from mediaman.domain.engine.indexers.newznab import failure_code, plain_failure

    if outcome is not None and outcome.status in ("ok", "rate_limited"):
        return None
    if outcome is None:
        reason = "timeout"
    elif outcome.status == "credentials":
        reason = "credentials refused"
    else:
        reason = outcome.error or outcome.status
    site = urlsplit(row["base_url"]).hostname
    stranger = f"Check the address: what answers at {site} isn’t an indexer"
    match failure_code(reason):
        case "limited":
            return None
        case "key":
            # A bare 401 or 403 is what anything may answer, an indexer or not.
            refused = outcome is not None and outcome.status == "credentials"
            match "indexer" if refused else _who_answers(row):
                case "other":
                    return not_working("address", stranger, new)
                case "unsure":
                    either = f"Check the address and the key: {site} turns mediaman away"
                    return not_working("key", either, new)
            return not_working("key", f"{site} refuses your key", new)
        case "name":
            return not_working("address", f"There is no site called {site}", new)
        case "refused":
            return not_working("address", f"mediaman may not connect to {site}", new)
        case "path":
            return not_working("path", f"{site} has nothing at that path", new)
        case "silent":
            if status := re.search(r"HTTP (5\d\d) from", reason):
                trouble = f"Try again later: {site} answers, but has trouble of its own right now"
                return not_working("address", f"{trouble} (HTTP {status[1]})", new)
            return not_working("address", f"{site} isn’t answering right now", new)
    if "unreadable response" in reason:
        return not_working("address", stranger, new)
    if re.search(r"indexer error 10[12]\b", reason):
        return not_working("key", f"{site} can’t be used: {plain_failure(reason)}", new)
    return not_working("address", f"{site} can’t be used: {plain_failure(reason)}", new)


def _save(
    request: Request,
    current: dict[str, Any] | None,
    fields: dict[str, Any],
    api_key: str | None,
) -> Response:
    """Add an indexer, or change *current*, having asked it first where its address or key
    is new. Nothing is written for one that does not work."""
    from mediaman.domain.engine import config_store, health_check

    conn = get_db()
    secret_key = request.app.state.config.secret_key
    new = current is None
    row = {
        "id": 0,
        "api_path": "/api",
        "categories": [],
        "inside_address": None,
        **(current or {}),
        **fields,
    }
    name = fields.get("name")
    if name is not None and name != (current or {}).get("name"):
        others = config_store.list_indexers(conn, secret_key)
        if any(r["id"] != row["id"] and r["name"].casefold() == name.casefold() for r in others):
            return not_working("name", f"Another indexer is already called {name}", new)
    saved = None if current is None else _saved_key(conn, secret_key, current["id"])
    moved = current is not None and _place(row["base_url"], row["api_path"]) != _place(
        current["base_url"], current["api_path"]
    )
    asked = new or moved or api_key not in (None, saved)
    outcome = None
    if asked:
        if current is not None and row["base_url"] != current["base_url"]:
            row["inside_address"] = None
        key = api_key or saved
        if key is None:
            return not_working("key", "The saved key cannot be read; type it again", new)
        outcome = _ask(row, key)
        if (refused := _refusal(outcome, row, new)) is not None:
            return refused
    # Only when sent: a request without the field keeps the date.
    dated = "expires_on" in fields
    expires_on = fields.pop("expires_on", None)
    if current is None:
        indexer_id = config_store.add_indexer(
            conn, secret_key, api_key=api_key or "", now=now_iso(), **fields
        )
        logger.info("engine.indexer_added id=%d", indexer_id)
    else:
        indexer_id = current["id"]
        try:
            config_store.update_indexer(conn, secret_key, indexer_id, api_key=api_key, **fields)
        except KeyError:
            return not_found()
    if dated:
        _set_expiry(conn, indexer_id, expires_on)
    indexers_changed(request)
    if outcome is not None:
        engine = getattr(request.app.state, "engine", None)
        _record(engine, [replace(outcome, indexer_id=indexer_id)])
        if outcome.status == "ok":
            health_check.keep(conn, f"indexer_seen:{indexer_id}", now_iso())
    return respond_ok(
        {"indexer": _one(conn, secret_key, indexer_id), "checked": asked},
        status=201 if new else 200,
    )


@router.post("")
def add_indexer(
    request: Request,
    body: _IndexerNew,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Add an indexer once it answers; ``{"ok": true, "indexer": {...}}`` with status 201.
    One already saved at the same address is changed instead, keeping its name, with status
    200. One that does not work is refused with 422 ``not_working`` and its ``field``."""
    from mediaman.domain.engine import config_store

    conn = get_db()
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    refused = refused or reauth_refusal(conn, session_token, admin)
    if refused is not None:
        return refused
    fields = body.model_dump(exclude_unset=True)
    if (null := _null_field(fields)) is not None:
        return _bad(f"{null} cannot be empty")
    api_key = fields.pop("api_key")
    with _adding:
        wanted = _place(body.base_url, body.api_path or "/api")
        rows = config_store.list_indexers(conn, request.app.state.config.secret_key)
        there = next((r for r in rows if _place(r["base_url"], r["api_path"]) == wanted), None)
        if there is not None:
            del fields["name"]
            fields.setdefault("enabled", True)
        return _save(request, there, fields, api_key)


# Declared before "/{indexer_id}", which would otherwise take "order" for an id.
@router.put("/order")
def order_indexers(
    request: Request, body: _Order, admin: str = Depends(get_current_admin)
) -> Response:
    """Keep the order of the indexers; ``{"ok": true, "levels": [[id, ...], ...]}``. Refused
    with 409 ``indexers_changed``, nothing written, when the ids are not those saved."""
    from mediaman.domain.engine import config_store

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    if not config_store.set_indexer_order(get_db(), body.levels):
        return respond_err(
            "indexers_changed", status=409, message="The indexers have changed since."
        )
    indexers_changed(request)
    return respond_ok({"levels": body.levels})


@router.put("/{indexer_id}")
def update_indexer(
    indexer_id: int,
    request: Request,
    body: _Indexer,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Change the fields sent; an empty or absent ``api_key`` keeps the stored key. A limit
    or the expiry date sent as null is cleared. A new address or key is saved only if the
    indexer answers to it, else none of what was sent is."""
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
    return _save(request, current, fields, api_key)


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


def _bad(message: str) -> JSONResponse:
    return respond_err("invalid", status=422, message=message)
