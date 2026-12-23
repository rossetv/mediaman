"""Admin JSON routes of Settings, Downloading: whether mediaman can download, what stands in
its way, and what it downloads with. Absent (404) while the engine gate is off.

The read asks NZBGet for its status and settings and no indexer, and writes nothing. Only a
check asks the indexers. No answer holds a key, a password, or more of NZBGet's settings than
is named here.

The engine's modules are imported inside the handlers, so a started app with the gate off
loads none of them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, wait
from dataclasses import replace
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Annotated, Any, Literal

import requests
from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.downloads import titles
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library import activity
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.platform.db import get_db, write_transaction
from mediaman.platform.db.engine_schema import DEFAULT_CATEGORIES
from mediaman.platform.http import SSRFRefused
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.rate_limit.instances import SETTINGS_TEST_LIMITER, SETTINGS_WRITE_LIMITER
from mediaman.shared.settings_reader import ConfigDecryptError
from mediaman.shared.time import now_iso, now_utc
from mediaman.web.cookies import read_session_token
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import (
    KEY_UNREADABLE,
    keyed_ids,
    reauth_refusal,
    require_engine,
    throttled,
)

if TYPE_CHECKING:
    from mediaman.domain.engine.api import Engine
    from mediaman.domain.engine.clients.checks import CheckResult
    from mediaman.domain.engine.clients.nzbget import NzbgetClient
    from mediaman.domain.engine.health_check import Asked, Found, Library
    from mediaman.domain.engine.indexers.search import IndexerOutcome, IndexerSlot
    from mediaman.domain.engine.indexers.status import IndexerStatus
    from mediaman.domain.engine.problems import IndexerFacts, Problem

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/engine", dependencies=[Depends(require_engine), Depends(get_current_admin)]
)

_KINDS = ("movie", "tv", "anime")
#: How long one indexer is waited for by a check, and how long the whole check takes at most.
_INDEXER_S = 10.0
_CHECK_S = 25.0
# Asked by itself at each return to the page, so far above what going between tabs makes.
_REREAD_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")
#: Held while NZBGet's settings are being changed.
_changing = threading.Lock()
#: The reasons of ``SetupNotDone`` under which NZBGet's settings are as they were.
_NOTHING_WRITTEN = frozenset(
    {
        "nzbget_old",
        "nzbget_login",
        "nzbget_busy",
        "nzbget_paused",
        "nzbget_unloaded",
        "nzbget_start_options",
        "nzbget_changed",
    }
)


class _Check(BaseModel):
    model_config = ConfigDict(extra="forbid")

    what: Literal["all", "nzbget", "indexer"]
    id: int | None = None

    @model_validator(mode="after")
    def _named(self) -> _Check:
        if self.what == "indexer" and self.id is None:
            raise ValueError("an indexer is checked by its id")
        return self


class _Categories(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kinds: Annotated[list[Literal["movie", "tv", "anime"]], Field(min_length=1, max_length=3)]


class _PutAway(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: Literal["not_moved_over"]


@router.get("/downloading")
def downloading(request: Request, known: bool = False) -> JSONResponse:
    """Everything the page shows; with *known*, what needs no wait for NZBGet or a disk, marked
    ``checking``."""
    if known:
        return respond_ok(known_body(request))
    return respond_ok(_body(request))


def known_body(request: Request) -> dict[str, Any]:
    """What needs no wait for NZBGet or a disk, marked ``checking``."""
    return {**_read(request, probe=False)[0], "checking": True}


@router.post("/downloading/check")
def check(request: Request, body: _Check, admin: str = Depends(get_current_admin)) -> Response:
    """Ask NZBGet, the indexers, or both, keep what was found and answer as the read does.

    ``checked`` names what was asked and answered for, ``unchecked`` what was not: an indexer
    that asked to be left alone, or one the check did not get to. ``failed`` holds the problem,
    shaped as those of ``problems``, of each of them that does not work, whatever its level and
    whether or not it is switched on.
    """
    refused = throttled(SETTINGS_TEST_LIMITER, admin, "Too many checks.")
    if refused is not None:
        return refused
    from mediaman.domain.engine import health_check, news_server, problems
    from mediaman.domain.engine.clients.checks import Level

    conn = get_db()
    secret_key = request.app.state.config.secret_key
    slots: list[tuple[IndexerSlot, list[int]]] = []
    wanted: list[int] = []
    if body.what != "nzbget":
        wanted, slots = _to_ask(conn, secret_key, body.id if body.what == "indexer" else None)
        if body.what == "indexer" and not wanted:
            row = conn.execute("SELECT id FROM engine_indexers WHERE id = ?", (body.id,)).fetchone()
            if row is None:
                return not_found()
            wanted = [row["id"]]  # one with no key to ask it with
    client = None
    nzbget_wanted = body.what != "indexer"
    if nzbget_wanted:
        client, _ = health_check.client_rows(conn, secret_key)
        if client is not None and (not client["enabled"] or client.get("unreadable")):
            client = None
    check_client = None if client is None else health_check.client_check(conn, client, client["id"])

    asked, results, outcomes = _ask_all(client, check_client, slots)

    _record(getattr(request.app.state, "engine", None), outcomes)
    for outcome in outcomes:
        if outcome.status == "ok":
            health_check.keep(conn, f"indexer_seen:{outcome.indexer_id}", now_iso())
    answered = {outcome.indexer_id for outcome in outcomes}
    checked = [f"indexer-{indexer_id}" for indexer_id in wanted if indexer_id in answered]
    unchecked = [f"indexer-{indexer_id}" for indexer_id in wanted if indexer_id not in answered]
    # One that is off, unreadable or not there is not asked, and is never passed over in silence.
    if nzbget_wanted and asked is None:
        unchecked.insert(0, "nzbget")
    if asked is not None and client is not None:
        checked.insert(0, "nzbget")
        if asked.answer == "ok":
            news_server.look_again(conn, now=now_iso())
            key = f"client_seen:{client['id']}"
            # Slow is only known by trying a rename, so it is kept from the last check, and
            # from the one before where this one did not get as far.
            slow = health_check.kept_json(conn, key).get("kinds", {})
            if results:
                copied = {r.category for r in results if r.level is Level.SLOWER}
                slow = {
                    kind: "slow"
                    for kind in _KINDS
                    if (client[f"category_{kind}"] or DEFAULT_CATEGORIES[kind]) in copied
                }
            health_check.keep(conn, key, json.dumps({"ok_at": _iso(now_utc()), "kinds": slow}))
            _nzbget_changed(request)
    body_now, found = _read(request)
    failed = [problems.as_json(p) for p in _failed(found, wanted, nzbget_wanted, asked)]
    return respond_ok({**body_now, "checked": checked, "unchecked": unchecked, "failed": failed})


@router.post("/downloading/reread")
def reread(admin: str = Depends(get_current_admin)) -> Response:
    """Forget what NZBGet last said of itself, for someone back from changing its settings
    there; the next read asks it anew."""
    refused = throttled(_REREAD_LIMITER, admin, "Asked too often.")
    if refused is not None:
        return refused
    from mediaman.domain.engine import read_cache

    read_cache.forget_all()  # it holds NZBGet's answers alone
    return respond_ok()


@router.post("/downloading/put-away")
def put_away(request: Request, body: _PutAway, admin: str = Depends(get_current_admin)) -> Response:
    """Stop showing a notice until it says something else."""
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    from mediaman.domain.engine import health_check

    conn = get_db()
    text = health_check.not_moved_over(conn)
    if text:
        health_check.keep(conn, f"put_away:{body.code}", health_check.fingerprint(text))
    return respond_ok(_body(request))


@router.post("/downloading/resume")
def resume(request: Request, admin: str = Depends(get_current_admin)) -> Response:
    """End NZBGet's pause of all downloading and answer as the read does."""
    from mediaman.domain.engine import health_check
    from mediaman.domain.engine.clients.base import (
        DownloadClientError,
        DownloadLoginError,
        DownloadSlowError,
    )

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    client = _client_in_use(request)
    if isinstance(client, Response):
        return client
    try:
        # As briefly as the page waits for it: a hung NZBGet must not hold a request thread.
        health_check.bounded(
            ("resume", client["url"], client["username"]), _nzbget_client(client).resume_all
        )
    except DownloadLoginError:
        return respond_err("nzbget_login", status=409, message="NZBGet turned this login away.")
    except DownloadSlowError:
        return respond_err(
            "nzbget_slow",
            status=504,
            message="NZBGet is slow to answer. Check again in a moment.",
        )
    except (DownloadClientError, SSRFRefused, requests.RequestException, ValueError) as exc:
        logger.info("could not resume the download client: %s", type(exc).__name__)
        return respond_err(
            "nzbget_refused", status=502, message="NZBGet did not resume. Resume it in NZBGet."
        )
    _nzbget_changed(request)
    logger.info("engine.client_resumed id=%d", client["id"])
    return respond_ok(_body(request))


@router.post("/downloading/categories")
async def add_categories(
    request: Request, body: _Categories, admin: str = Depends(get_current_admin)
) -> Response:
    """Add NZBGet's categories for the libraries of the kinds named; see ``_change_nzbget``."""
    from mediaman.domain.engine.clients import nzbget_setup

    def change() -> Callable[[], object] | Response:
        wanted = _to_add(request, body.kinds)
        if isinstance(wanted, Response):
            return wanted
        return partial(nzbget_setup.add_categories, *wanted)

    return await _change_nzbget(request, admin, change)


@router.post("/downloading/stop-renaming")
async def stop_renaming(request: Request, admin: str = Depends(get_current_admin)) -> Response:
    """Have NZBGet no longer rename what it unpacks, which loses a pack's episodes; see
    ``_change_nzbget``."""
    from mediaman.domain.engine.clients import nzbget_setup

    def change() -> Callable[[], object] | Response:
        client = _client_in_use(request)
        if isinstance(client, Response):
            return client
        return partial(nzbget_setup.stop_renaming, _nzbget_client(client))

    return await _change_nzbget(request, admin, change)


async def _change_nzbget(
    request: Request, admin: str, prepare: Callable[[], Callable[[], object] | Response]
) -> Response:
    """Change NZBGet's settings by what *prepare* returns, restart NZBGet and answer as the read
    does. When it was not done, or something is left to do, the error is the code of
    ``nzbget_setup.SetupNotDone``: 409 when nothing was written, else 502. While one change
    goes on another is refused with ``nzbget_adding``.
    """
    from mediaman.domain.engine import read_cache
    from mediaman.domain.engine.clients.nzbget_setup import SetupNotDone
    from mediaman.domain.engine.daemon_pool import DaemonPool

    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    if not _changing.acquire(blocking=False):
        return respond_err(
            "nzbget_adding", status=409, message="NZBGet's settings are already being changed."
        )
    done = None
    try:
        change = await run_in_threadpool(prepare)
        if isinstance(change, Response):
            return change
        # A thread of its own: this takes 20 seconds and more, and the few threads that
        # serve requests are every page's.
        pool = DaemonPool(1, "nzbget-settings")
        done = pool.submit(change)
        # Freed when the work ends, whether or not anyone still waits for the answer.
        done.add_done_callback(lambda _done: _changing.release())
        pool.shutdown(wait=False)
    finally:
        if done is None:
            _changing.release()
    try:
        await asyncio.wrap_future(done)
    except SetupNotDone as exc:
        status = 409 if exc.code in _NOTHING_WRITTEN else 502
        return respond_err(exc.code, status=status, message=str(exc))
    finally:
        read_cache.forget_all()  # NZBGet's settings may be new ones now
    return respond_ok(await run_in_threadpool(_body, request))


def _nzbget_changed(request: Request) -> None:
    """NZBGet answers, or goes on, again: what was held of it before is read anew."""
    engine = getattr(request.app.state, "engine", None)
    if engine is not None:
        engine.client_resumed()
    activity.SAMPLER.ask_again("nzbget")
    titles.forget_built()


def _client_in_use(request: Request) -> dict[str, Any] | Response:
    """The download client in use, or why there is none to ask."""
    from mediaman.domain.engine import health_check

    client, _ = health_check.client_rows(get_db(), request.app.state.config.secret_key)
    if client is None or not client["enabled"] or client.get("unreadable"):
        return respond_err("no_nzbget", status=409, message="NZBGet is not connected.")
    return client


def _to_add(
    request: Request, kinds: Sequence[str]
) -> tuple[NzbgetClient, dict[str, str]] | Response:
    """The client in use and the categories its libraries of *kinds* want of it, each with its
    folder as NZBGet names it; or why nothing can be added."""
    from mediaman.domain.engine import health_check
    from mediaman.domain.engine.clients.nzbget_setup import incoming_dest

    conn = get_db()
    found = health_check.find(
        conn,
        request.app.state.config.secret_key,
        read_delete_allowed_roots_setting(conn, quiet=True),
        mode=engine_mode(),
        now=now_utc(),
    )
    client = found.client
    if client is None or not client["enabled"] or client.get("unreadable"):
        return respond_err("no_nzbget", status=409, message="NZBGet is not connected.")
    wanted = {
        library.category: incoming_dest(library.fact.folder, library.category, found.mappings)
        for library in found.libraries
        if library.fact.kind in kinds and library.fact.folder is not None
    }
    if not wanted:
        return respond_err("invalid", status=422, message="No library folder is chosen.")
    return _nzbget_client(client), wanted


@router.post("/clients/{client_id}/use")
def use_client(
    client_id: int,
    request: Request,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Use this download client and switch the others off; refused with 409 while downloads
    are under way in the one in use, which would no longer be followed."""
    conn = get_db()
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    refused = refused or reauth_refusal(conn, session_token, admin)
    if refused is not None:
        return refused
    with write_transaction(conn):
        ids = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM engine_download_clients ORDER BY enabled DESC, id"
            )
        ]
        if client_id not in ids:
            return not_found()
        count = 0 if ids[0] == client_id else _under_way(conn, ids[0])
        if count:
            return respond_err(
                "under_way",
                status=409,
                count=count,
                message="Downloads are under way in the NZBGet in use. Switch when they are done.",
            )
        conn.execute("UPDATE engine_download_clients SET enabled = (id = ?)", (client_id,))
    logger.info("engine.client_used id=%d", client_id)
    return respond_ok(_body(request))


# === The read ===


def _body(request: Request) -> dict[str, Any]:
    """The whole answer."""
    return _read(request)[0]


def _read(request: Request, *, probe: bool = True) -> tuple[dict[str, Any], Found]:
    """The whole answer, and what it was made from."""
    from mediaman.domain.engine import health_check, problems, test_run

    conn = get_db()
    secret_key = request.app.state.config.secret_key
    engine = getattr(request.app.state, "engine", None)
    mode = engine_mode()
    now = now_utc()
    found = health_check.find(
        conn,
        secret_key,
        read_delete_allowed_roots_setting(conn, quiet=True),
        mode=mode,
        now=now,
        started=mode != "on" or engine is not None,
        read_at=None if engine is None else engine.client_read_at(),
        probe=probe,
    )
    keyed = keyed_ids(conn, "engine_indexers", "api_key")
    run = test_run.current()
    told = _with_disks_away(conn, found.problems) if mode == "on" and probe else found.problems
    answer = {
        "mode": mode,
        "state": problems.state(found.facts, told),
        "now": _iso(now),
        "today": found.today.isoformat(),
        "email": _can_mail(conn, secret_key),
        "problems": [problems.as_json(p) for p in told],
        "indexers": [
            _indexer_json(row, status, fact, keyed, now, found.problems)
            for row, status, fact in found.indexers
        ],
        "nzbget": _nzbget_json(conn, found),
        "second": None
        if found.second is None
        else {"id": found.second["id"], "url": found.second["url"]},
        "libraries": [_library_json(library, found) for library in found.libraries],
        "held": _held(conn),
        "run": None if run is None else run.status(),
        "last_run": _last_run(conn),
        "proven_at": _proven_at(conn, found.client),
        "suggest": None if run is not None else _suggestion(conn),
    }
    return answer, found


def _failed(
    found: Found, wanted: Sequence[int], nzbget_wanted: bool, asked: Asked | None
) -> list[Problem]:
    """The problem of each thing a check wanted to ask that does not work."""
    from mediaman.domain.engine import problems

    facts = found.facts
    failed = []
    if nzbget_wanted and asked is None:
        failed += [p for p in found.problems if p.about == "nzbget" and p.code != "nzbget_second"]
    elif asked is not None:
        client = problems.NzbgetFacts(
            asked.answer,
            worked=found.worked,
            answered_at=found.answered_at,
            paused=asked.paused,
            post_paused=asked.post_paused,
            history_days=asked.history_days,
        )
        failed += problems.judge(problems.Facts(facts.mode, facts.now, nzbget=client))
    for indexer in facts.indexers:
        if indexer.id not in wanted:
            continue
        # On its own, so that neither a switch nor a limit of the day hides how it answered.
        alone = replace(indexer, in_use=True, used_up=None, days=None)
        failed += problems.judge(problems.Facts(facts.mode, facts.now, indexers=(alone,)))
    if nzbget_wanted:
        failed += [p for p in found.problems if p.code in ("folder_slow", "folder_checking")]
    return failed


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _with_disks_away(conn: sqlite3.Connection, found: Sequence[Problem]) -> list[Problem]:
    """*found*, with each library folder whose disk is away told as that: more than that it is
    missing, and said even where the empty mount point is still there."""
    from mediaman.domain.engine.library import asking, presence, store
    from mediaman.domain.engine.problems import Problem

    away = presence.disconnected(conn)
    if not away:
        return list(found)
    roots = store.list_root_folders(conn)
    pages = asking.pages(conn)
    # A folder that waits is told once, as the library that cannot be filed into.
    told = {p.path for p in found if p.code == "library_away" and p.asks}
    return [p for p in found if not (p.code == "folder_missing" and p.path in away)] + [
        Problem(
            "folder_missing",
            "stop",
            "file",
            "folder",
            presence.why_away(conn, folder),
            kinds=tuple(r["kind"] for r in roots if r["path"] == folder),
            what="away",
            path=folder,
            asks=pages.get(folder),
        )
        for folder in away
        if folder not in told
    ]


def _indexer_json(
    row: dict[str, Any],
    status: IndexerStatus,
    fact: IndexerFacts,
    keyed: set[int],
    now: datetime,
    found: Sequence[Problem],
) -> dict[str, Any]:
    own = [p for p in found if p.about == "indexer" and p.id == fact.id]
    # What keeps it from being asked says more than how long it is paid for.
    own.sort(key=lambda p: p.code in ("indexer_expiring", "indexer_expired"))
    problem = own[0] if own else None
    if problem:
        state = problem.code
    elif not row["enabled"]:
        state = "off"
    elif not fact.in_use:
        state = "unused"
    elif not (fact.worked or status.last_search_at or status.last_rss_at):
        state = "new"
    else:
        state = "ok"
    today_counts = status.count_day == now.date()
    return {
        **{k: row[k] for k in ("id", "name", "base_url", "api_path", "categories", "priority")},
        **{k: bool(row[k]) for k in ("rss_enabled", "search_enabled", "enabled")},
        **{k: row[k] for k in ("daily_query_limit", "daily_grab_limit", "added_at")},
        "has_key": fact.id in keyed,
        "expires_on": row["expires_on"],
        "expires_in": fact.days,
        "state": state,
        "worked": fact.worked,
        "used": {
            "searches": status.query_count if today_counts else 0,
            "downloads": status.grab_count if today_counts else 0,
        },
        "searched_at": _iso(status.last_search_at),
        "read_at": _iso(status.last_rss_at),
        "since": _iso(problem.since) if problem else None,
        "until": _iso(problem.until) if problem else None,
    }


def _nzbget_json(conn: sqlite3.Connection, found: Found) -> dict[str, Any] | None:
    client, asked = found.client, found.asked
    if client is None:
        return None
    state = next(
        (p.code for p in found.problems if p.about == "nzbget" and p.level != "wait"),
        "ok" if client["enabled"] else "off",
    )
    codes = {p.code for p in found.problems}
    # Asked only when there is something to change.
    may_change = (
        bool(codes & {"category_missing", "nzbget_renames"})
        and asked is not None
        and not asked.restricted
        and _new_enough(client)
    )
    return {
        "id": client["id"],
        "url": client["url"],
        "username": client["username"] or "",
        "enabled": bool(client["enabled"]),
        "has_password": client["id"] in keyed_ids(conn, "engine_download_clients", "password"),
        "priority_user": client["priority_user"],
        "priority_auto": client["priority_auto"],
        **{f"category_{kind}": client[f"category_{kind}"] or "" for kind in _KINDS},
        "state": state,
        "worked": found.worked,
        "answered_at": _iso(found.answered_at),
        "history_days": None if asked is None else asked.history_days,
        "under_way": _under_way(conn, client["id"]),
        "can_add_categories": may_change and "category_missing" in codes,
        "can_stop_renaming": may_change and "nzbget_renames" in codes,
    }


def _nzbget_client(client: dict[str, Any]) -> NzbgetClient:
    from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig

    return NzbgetClient(
        NzbgetConfig(client["url"], client["username"] or "", client["password"] or "")
    )


def _new_enough(client: dict[str, Any]) -> bool:
    """Whether NZBGet is one whose settings can be saved without losing any."""
    from mediaman.domain.engine import health_check, read_cache
    from mediaman.domain.engine.clients.base import DownloadClientError
    from mediaman.domain.engine.clients.nzbget_setup import SetupNotDone, check_version

    key = ("downloading_version", client["id"], client["url"], client["username"])
    try:
        box = _nzbget_client(client)
        read_cache.remembered(key, partial(health_check.bounded, key, partial(check_version, box)))
    except (SetupNotDone, DownloadClientError, SSRFRefused, requests.RequestException):
        return False
    return True


def _under_way(conn: sqlite3.Connection, client_id: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM engine_grabs WHERE client_id = ?"
        " AND state NOT IN ('imported', 'failed', 'cancelled')",
        (client_id,),
    ).fetchone()
    return int(row[0])


def _library_json(library: Library, found: Found) -> dict[str, Any]:
    from mediaman.domain.engine.clients.nzbget_setup import incoming_dest

    fact = library.fact
    if fact.folder is None:
        state = "with_tv" if fact.kind == "anime" else "no_folder"
    elif fact.trouble:
        state = fact.trouble
    elif found.asked is None or found.asked.answer != "ok":
        state = "unknown"
    else:
        state = "slow" if found.seen.get("kinds", {}).get(fact.kind) == "slow" else "ok"
    return {
        "kind": fact.kind,
        "folder": fact.folder,
        "more": max(len(library.folders) - 1, 0),
        "category": library.category,
        "own": library.own,
        "dest_dir": None
        if fact.folder is None
        else incoming_dest(fact.folder, library.category, found.mappings),
        "state": state,
    }


# --- The rest ---


def _can_mail(conn: sqlite3.Connection, secret_key: str) -> bool:
    """Whether a warning mail would reach an admin."""
    from mediaman.domain.mail.choices import admin_addresses
    from mediaman.domain.mail.provider import load_mailer

    try:
        mailer = load_mailer(conn, secret_key, unusable_level=logging.DEBUG)
    except ConfigDecryptError:
        return False
    return mailer is not None and bool(admin_addresses(conn))


def _held(conn: sqlite3.Connection) -> list[dict[str, object]]:
    """The downloads that wait for a fix, by title and reason, the longest held first."""
    from mediaman.domain.engine.importing.run import WAITS_FOR_A_FIX_SQL
    from mediaman.domain.engine.library import asking

    rows = conn.execute(
        "SELECT g.kind, g.title_id, COALESCE(s.title, m.title) AS title, g.last_error,"
        " e.season_number, e.episode_number FROM engine_grabs g"
        " LEFT JOIN engine_series s ON g.kind = 'tv' AND s.id = g.title_id"
        " LEFT JOIN engine_movies m ON g.kind = 'movie' AND m.id = g.title_id"
        " LEFT JOIN engine_grab_items i ON i.grab_id = g.id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
        f" WHERE {WAITS_FOR_A_FIX_SQL} ORDER BY g.state_since, g.id"
    ).fetchall()
    waiting = asking.titles(conn) if rows else {}
    held: dict[tuple[str, int, str], tuple[str, set[tuple[int, int]]]] = {}
    for row in rows:
        # Grouped by the words read, so two faults that read alike are said once.
        unit = (row["kind"], row["title_id"])
        reason = asking.held_reason(waiting, *unit, row["last_error"] or "") or "no reason given"
        _, episodes = held.setdefault(
            (row["kind"], row["title_id"], reason), (row["title"] or "A title", set())
        )
        if row["season_number"] is not None:
            episodes.add((row["season_number"], row["episode_number"]))
    return [
        {
            "kind": kind,
            "title": title,
            "episodes": [f"S{season:02d}E{number:02d}" for season, number in sorted(episodes)],
            "reason": reason,
        }
        for (kind, _, reason), (title, episodes) in held.items()
    ]


def _last_run(conn: sqlite3.Connection) -> dict[str, Any] | None:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = 'last_test_run'").fetchone()
    if row is None:
        return None
    try:
        run = json.loads(row[0])
    except ValueError:
        return None
    return {key: run.get(key) for key in ("at", "ok", "seconds", "title", "code")}


def _proven_at(conn: sqlite3.Connection, client: dict[str, Any] | None) -> str | None:
    """When a download last went from NZBGet into a library, of NZBGet as it is now set."""
    if client is None:
        return None
    from mediaman.domain.engine import config_store

    row = conn.execute(
        "SELECT MAX(state_since) FROM engine_grabs"
        " WHERE state = 'imported' AND client_id = ? AND created_at > ?",
        (client["id"], config_store.changed_at(conn, "client", client["id"])),
    ).fetchone()
    return None if row[0] is None else str(row[0])


def _suggestion(conn: sqlite3.Connection) -> dict[str, str] | None:
    """A show whose episodes are small enough for a test download: the one with the smallest."""
    from mediaman.domain.engine.test_run import SIZE_CAP

    row = conn.execute(
        "SELECT s.title FROM engine_series s JOIN engine_episode_files f ON f.series_id = s.id"
        " WHERE f.size_bytes > 0 AND f.size_bytes < ? GROUP BY s.id HAVING COUNT(*) >= 3"
        " ORDER BY AVG(f.size_bytes), s.id LIMIT 1",
        (SIZE_CAP,),
    ).fetchone()
    return None if row is None else {"title": row[0], "kind": "tv"}


# === The check ===


def _to_ask(
    conn: sqlite3.Connection, secret_key: str, only: int | None
) -> tuple[list[int], list[tuple[IndexerSlot, list[int]]]]:
    """The indexers a check is about, *only* that one or else every one in use with something of
    today's limit left, and those of them it asks, each with its categories. One that asked to
    be left alone for longer, or whose key cannot be opened, is not asked."""
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.indexers.newznab import (
        NewznabClient,
        NewznabConfig,
        failure_code,
    )
    from mediaman.domain.engine.indexers.search import IndexerSlot
    from mediaman.domain.engine.indexers.status import IndexerStatusService
    from mediaman.domain.engine.live.config import DbStatusStore

    kept = IndexerStatusService(DbStatusStore(lambda: conn))
    now = now_utc()
    wanted: list[int] = []
    out = []
    for row in config_store.list_indexers(conn, secret_key):
        if only is None:
            if not (row["enabled"] and (row["search_enabled"] or row["rss_enabled"])):
                continue
            # A rest after a failure is no reason to leave it: finding out is what a check
            # is for.
            if kept.used_up(
                row["id"],
                query_limit=row["daily_query_limit"],
                grab_limit=row["daily_grab_limit"],
            ):
                continue
        elif row["id"] != only:
            continue
        wanted.append(row["id"])
        status = kept.get(row["id"])
        if (
            status.disabled_until is not None
            and status.disabled_until > now
            and failure_code(status.last_failure_reason or "") == "limited"
        ):
            continue
        try:
            opened = config_store.get_indexer(conn, secret_key, row["id"], with_secret=True)
        except KEY_UNREADABLE:
            continue
        if not opened or not opened.get("api_key"):
            continue
        config = NewznabConfig(
            base_url=opened["base_url"],
            api_key=opened["api_key"],
            name=opened["name"],
            id=opened["id"],
            api_path=opened["api_path"],
            inside_address=opened["inside_address"],
        )
        slot = IndexerSlot(id=opened["id"], name=opened["name"], client=NewznabClient(config))
        out.append((slot, opened["categories"]))
    return wanted, out


def _ask_indexer(slot: IndexerSlot, categories: list[int]) -> IndexerOutcome:
    """One small search, its failure told as the engine's own searches tell theirs."""
    from mediaman.domain.engine.indexers.newznab import SearchKind
    from mediaman.domain.engine.indexers.search import SearchRequest, search_many

    # Films when every category is a film one, else TV.
    films = bool(categories) and all(2000 <= category < 3000 for category in categories)
    asked = SearchRequest(
        SearchKind.MOVIE if films else SearchKind.TV,
        query="test",
        categories=categories or None,
        limit=1,
    )
    return search_many(
        [slot],
        [asked],
        may_send=lambda _slot: True,
        deadline_s=_INDEXER_S,
        per_indexer_s=_INDEXER_S,
    ).outcomes[0]


def _ask_all(
    client: dict[str, Any] | None,
    check_client: Callable[[], list[CheckResult]] | None,
    slots: list[tuple[IndexerSlot, list[int]]],
) -> tuple[Asked | None, list[CheckResult], list[IndexerOutcome]]:
    """Ask them all at once, as a search does, and give up on what has not answered in time."""
    from mediaman.domain.engine import health_check, read_cache
    from mediaman.domain.engine.daemon_pool import DaemonPool

    pool = DaemonPool(len(slots) + 2, "downloading-check")
    try:
        answer: Future[Asked] | None = None
        results: Future[list[CheckResult]] | None = None
        if client is not None and check_client is not None:
            read_cache.forget_all()  # a check reads the settings as they are now
            answer = pool.submit(health_check.ask, client)
            results = pool.submit(check_client)
        asked = [pool.submit(_ask_indexer, slot, categories) for slot, categories in slots]
        waited: list[Future[Any]] = [*asked, *(f for f in (answer, results) if f is not None)]
        done, _ = wait(waited, timeout=_CHECK_S)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    checked: list[CheckResult] = []
    if results is not None and results in done:
        if failed := results.exception():
            logger.warning("NZBGet could not be checked: %s", type(failed).__name__)
        else:
            checked = results.result()
    outcomes = [future.result() for future in asked if future in done]
    return (
        answer.result() if answer is not None and answer in done else None,
        checked,
        # A skipped one says nothing of the indexer: not sent in time, cut off by the
        # search's own deadline, or without a search it could run.
        [outcome for outcome in outcomes if outcome.status != "skipped"],
    )


def _record(engine: Engine | None, outcomes: Iterable[IndexerOutcome]) -> None:
    """Keep what a check found where the engine keeps it, a failure told as a search's."""
    from mediaman.domain.engine.indexers.status import IndexerStatusService
    from mediaman.domain.engine.live.config import DbStatusStore

    # The running engine's own word, so a search going now is not written over.
    answered = (
        IndexerStatusService(DbStatusStore()).answered
        if engine is None
        else engine.indexer_answered
    )
    for outcome in outcomes:
        if outcome.status == "ok":
            answered(outcome.indexer_id)
        elif outcome.status == "rate_limited":
            answered(outcome.indexer_id, "rate limited", outcome.retry_after)
        else:
            refused = outcome.status == "credentials"
            reason = "credentials refused" if refused else outcome.error or outcome.status
            answered(outcome.indexer_id, reason)
