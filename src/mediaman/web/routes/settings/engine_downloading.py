"""Admin JSON routes of Settings, Downloading: whether mediaman can download, what stands in
its way, and what it downloads with. Absent (404) while the engine gate is off.

The read asks NZBGet for its status and settings and no indexer, and writes nothing. Only a
check asks the indexers. No answer holds a key, a password, or more of NZBGet's settings than
is named here.

The engine's modules are imported inside the handlers, so a started app with the gate off
loads none of them.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Iterable, Sequence
from concurrent.futures import Future, wait
from dataclasses import asdict, replace
from datetime import date, datetime
from functools import partial
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

import requests
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, model_validator
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.platform.db import get_db, write_transaction
from mediaman.platform.db.engine_schema import DEFAULT_CATEGORIES
from mediaman.platform.http import SSRFRefused
from mediaman.platform.rate_limit.instances import SETTINGS_TEST_LIMITER, SETTINGS_WRITE_LIMITER
from mediaman.platform.storage.deletion import path_within_delete_roots
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.settings_reader import ConfigDecryptError
from mediaman.shared.time import now_utc, parse_iso_utc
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
    from mediaman.domain.engine.clients.base import ClientCategory
    from mediaman.domain.engine.indexers.search import IndexerOutcome, IndexerSlot
    from mediaman.domain.engine.indexers.status import IndexerStatus
    from mediaman.domain.engine.problems import (
        IndexerFacts,
        LibraryFacts,
        LibraryTrouble,
        NzbgetAnswer,
        Problem,
    )

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/engine", dependencies=[Depends(require_engine), Depends(get_current_admin)]
)

_KINDS: tuple[Literal["movie", "tv", "anime"], ...] = ("movie", "tv", "anime")
#: How long one indexer is waited for by a check, and how long the whole check takes at most.
_INDEXER_S = 10.0
_CHECK_S = 25.0
_CHECK_AT_ONCE = 4
# Whether each folder is there, may be written in and may be deleted from.
_folder_reads: DiskReads[tuple[bool, bool, bool]] = DiskReads(4)


class _Asked(NamedTuple):
    """What NZBGet said; of its settings only these, as the rest holds its passwords."""

    answer: NzbgetAnswer
    paused: bool = False
    history_days: int | None = None
    categories: tuple[ClientCategory, ...] = ()
    #: The login is one NZBGet hides its passwords from, which may not change its settings.
    restricted: bool = False


class _Check(BaseModel):
    model_config = ConfigDict(extra="forbid")

    what: Literal["all", "nzbget", "indexer"]
    id: int | None = None

    @model_validator(mode="after")
    def _named(self) -> _Check:
        if self.what == "indexer" and self.id is None:
            raise ValueError("an indexer is checked by its id")
        return self


class _PutAway(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: Literal["not_moved_over"]


@router.get("/downloading")
def downloading(request: Request) -> JSONResponse:
    """Everything the page shows."""
    return respond_ok(_body(request))


@router.post("/downloading/check")
def check(request: Request, body: _Check, admin: str = Depends(get_current_admin)) -> Response:
    """Ask NZBGet, the indexers, or both, keep what was found and answer as the read does,
    with ``checked`` naming what was asked."""
    refused = throttled(SETTINGS_TEST_LIMITER, admin, "Too many tests.")
    if refused is not None:
        return refused
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    slots: list[tuple[IndexerSlot, list[int]]] = []
    if body.what != "nzbget":
        slots = _to_ask(conn, secret_key, body.id if body.what == "indexer" else None)
        if body.what == "indexer" and not slots:
            row = conn.execute("SELECT 1 FROM engine_indexers WHERE id = ?", (body.id,)).fetchone()
            if row is None:
                return not_found()
    client = None
    if body.what != "indexer":
        client, _ = _client_rows(conn, secret_key)
        if client is not None and (not client["enabled"] or client.get("unreadable")):
            client = None

    asked, outcomes = _ask_all(client, slots)

    _record(outcomes)
    checked = [f"indexer-{outcome.indexer_id}" for outcome in outcomes]
    if asked is not None and client is not None:
        checked.insert(0, "nzbget")
        if asked.answer == "ok":
            _keep(conn, f"client_seen:{client['id']}", json.dumps({"ok_at": _iso(now_utc())}))
    return respond_ok({**_body(request, asked), "checked": checked})


@router.post("/downloading/put-away")
def put_away(request: Request, body: _PutAway, admin: str = Depends(get_current_admin)) -> Response:
    """Stop showing a notice until it says something else."""
    refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
    if refused is not None:
        return refused
    conn = get_db()
    text = _not_moved_over(conn)
    if text:
        _keep(conn, f"put_away:{body.code}", _fingerprint(text))
    return respond_ok(_body(request))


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


def _body(request: Request, asked: _Asked | None = None) -> dict[str, Any]:
    """The whole answer. *asked* is what NZBGet has just said, else it is asked here."""
    from mediaman.domain.engine import problems, test_run
    from mediaman.domain.mail import indexer_expiry

    conn = get_db()
    secret_key = request.app.state.config.secret_key
    mode = engine_mode()
    now = now_utc()
    today = indexer_expiry.local_today(conn, now)

    client, second = _client_rows(conn, secret_key)
    seen = _kept_json(conn, f"client_seen:{client['id']}") if client else {}
    if client is None or not client["enabled"]:
        asked = None
    elif asked is None:
        asked = _ask(client)
    indexers = _indexers(conn, secret_key, now, today)
    libraries, library_facts, may_not_delete = _libraries(conn, client, asked, seen)
    nzbget = None if client is None else _nzbget(conn, client, asked, seen)

    not_moved_over = _not_moved_over(conn)
    if not_moved_over and _kept(conn, "put_away:not_moved_over") == _fingerprint(not_moved_over):
        not_moved_over = None
    facts = problems.Facts(
        mode=mode,
        now=now,
        not_started=mode == "on" and getattr(request.app.state, "engine", None) is None,
        indexers=tuple(fact for _, fact in indexers),
        nzbget=None
        if asked is None
        else problems.NzbgetFacts(
            asked.answer,
            worked=nzbget is not None and nzbget["worked"],
            answered_at=parse_iso_utc(seen.get("ok_at") or ""),
            paused=asked.paused,
            history_days=asked.history_days,
        ),
        second_client=second is not None,
        libraries=tuple(library_facts),
        may_not_delete=tuple(may_not_delete),
        not_moved_over=not_moved_over,
    )
    found = problems.judge(facts)

    if nzbget is not None:
        nzbget["state"] = next(
            (p.code for p in found if p.about == "nzbget" and p.level != "wait"),
            "ok" if nzbget["enabled"] else "off",
        )
    run = test_run.current()
    return {
        "mode": mode,
        "state": problems.state(facts, found),
        "now": _iso(now),
        "today": today.isoformat(),
        "email": _can_mail(conn, secret_key),
        "problems": [_problem_json(p) for p in found],
        "indexers": [_indexer_json(row, fact, found) for row, fact in indexers],
        "nzbget": nzbget,
        "second": None if second is None else {"id": second["id"], "url": second["url"]},
        "libraries": libraries,
        "held": _held(conn),
        "run": None if run is None else run.status(),
        "last_run": _last_run(conn),
        "suggest": None if run is not None else _suggestion(conn),
    }


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _problem_json(problem: Problem) -> dict[str, Any]:
    out = asdict(problem)
    out.update(since=_iso(problem.since), until=_iso(problem.until), kinds=list(problem.kinds))
    return out


def _client_rows(
    conn: sqlite3.Connection, secret_key: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The download client in use, or the first saved one when none is on, and another one.
    The one in use holds its ``password``, or ``unreadable`` when that cannot be opened."""
    from mediaman.domain.engine import config_store

    rows = config_store.list_clients(conn, secret_key)
    if not rows:
        return None, None
    client = next((r for r in rows if r["enabled"]), rows[0])
    second = next((r for r in rows if r["id"] != client["id"]), None)
    client["has_password"] = client["id"] in keyed_ids(conn, "engine_download_clients", "password")
    if client["enabled"]:
        try:
            opened = config_store.get_client(conn, secret_key, client["id"], with_secret=True)
            client["password"] = (opened or {}).get("password")
        except KEY_UNREADABLE:
            client["unreadable"] = True
    return client, second


def _ask(client: dict[str, Any]) -> _Asked:
    """Ask the client in use for its status and, once a minute at most, its settings."""
    from mediaman.domain.engine import read_cache
    from mediaman.domain.engine.clients.base import DownloadClientError
    from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig
    from mediaman.domain.engine.health_check import _bounded

    if client.get("unreadable"):
        return _Asked("password_unreadable")

    def settings() -> tuple[int, tuple[ClientCategory, ...], bool]:
        # One read, of which nothing else is kept: it holds every password NZBGet has.
        config = nzbget._config()
        return (
            nzbget._keep_history_days(config),
            tuple(nzbget._categories(config)),
            "***" in config.values(),
        )

    asked = (client["id"], client["url"], client["username"])
    try:
        nzbget = NzbgetClient(
            NzbgetConfig(client["url"], client["username"] or "", client["password"] or "")
        )
        paused = _bounded(("downloading_status", *asked), nzbget.downloads_paused)
        key = ("downloading_settings", *asked)
        days, categories, restricted = read_cache.remembered(key, partial(_bounded, key, settings))
    except (DownloadClientError, SSRFRefused, requests.RequestException, ValueError) as exc:
        # Its kind only: the reply it was made from can hold passwords.
        logger.info("could not ask the download client: %s", type(exc).__name__)
        return _Asked("silent")
    return _Asked("ok", paused, days, categories, restricted)


def _nzbget(
    conn: sqlite3.Connection,
    client: dict[str, Any],
    asked: _Asked | None,
    seen: dict[str, Any],
) -> dict[str, Any]:
    taken = conn.execute(
        "SELECT 1 FROM engine_grabs WHERE client_id = ? AND client_job_id IS NOT NULL LIMIT 1",
        (client["id"],),
    ).fetchone()
    return {
        "id": client["id"],
        "url": client["url"],
        "username": client["username"] or "",
        "enabled": bool(client["enabled"]),
        "has_password": client["has_password"],
        "priority_user": client["priority_user"],
        "priority_auto": client["priority_auto"],
        **{f"category_{kind}": client[f"category_{kind}"] or "" for kind in _KINDS},
        "worked": bool(seen) or taken is not None,
        "answered_at": _iso(parse_iso_utc(seen.get("ok_at") or "")),
        "history_days": None if asked is None else asked.history_days,
        "under_way": _under_way(conn, client["id"]),
        "can_add_categories": (asked is not None and asked.answer == "ok" and not asked.restricted),
    }


def _under_way(conn: sqlite3.Connection, client_id: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM engine_grabs WHERE client_id = ?"
        " AND state NOT IN ('imported', 'failed', 'cancelled')",
        (client_id,),
    ).fetchone()
    return int(row[0])


# --- Indexers ---


def _used_up(row: dict[str, Any], status: IndexerStatus, today: date) -> str | None:
    """Which of the indexer's daily limits is used up, "searches" or "downloads"; None for
    neither. A day is a UTC one."""
    if status.count_day != today:
        return None
    if row["daily_query_limit"] is not None and status.query_count >= row["daily_query_limit"]:
        return "searches"
    if row["daily_grab_limit"] is not None and status.grab_count >= row["daily_grab_limit"]:
        return "downloads"
    return None


def _indexers(
    conn: sqlite3.Connection, secret_key: str, now: datetime, today: date
) -> list[tuple[dict[str, Any], IndexerFacts]]:
    """Each saved indexer as the answer lists it, with its facts, in the order they are asked."""
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.indexers.newznab import plain_failure
    from mediaman.domain.engine.indexers.status import IndexerStatusService
    from mediaman.domain.engine.live.config import DbStatusStore
    from mediaman.domain.engine.problems import IndexerFacts

    kept = IndexerStatusService(DbStatusStore(lambda: conn))
    keyed = keyed_ids(conn, "engine_indexers", "api_key")
    rows = config_store.list_indexers(conn, secret_key)
    out = []
    for row in sorted(rows, key=lambda r: (r["priority"], r["id"])):
        indexer_id = row["id"]
        try:
            opened = config_store.get_indexer(conn, secret_key, indexer_id, with_secret=True)
            readable = bool(opened and opened.get("api_key"))
        except KEY_UNREADABLE:
            readable = False
        status = kept.get(indexer_id)
        worked = status.last_rss_at is not None or config_store.indexer_has_answered(
            conn, indexer_id
        )
        today_counts = status.count_day == now.date()
        searches = status.query_count if today_counts else 0
        downloads = status.grab_count if today_counts else 0
        expires = row["expires_on"]
        days = (date.fromisoformat(expires) - today).days if expires else None
        failing = status.failure_count > 0
        listed = {
            key: row[key]
            for key in ("id", "name", "base_url", "api_path", "categories", "priority")
        }
        listed.update({key: bool(row[key]) for key in ("rss_enabled", "search_enabled", "enabled")})
        listed.update(
            {key: row[key] for key in ("daily_query_limit", "daily_grab_limit", "added_at")}
        )
        listed.update(
            has_key=indexer_id in keyed,
            expires_on=expires,
            expires_in=days,
            worked=worked,
            used={"searches": searches, "downloads": downloads},
            searched_at=_iso(status.last_search_at),
            read_at=_iso(status.last_rss_at),
        )
        fact = IndexerFacts(
            id=indexer_id,
            name=row["name"],
            in_use=bool(row["enabled"] and (row["search_enabled"] or row["rss_enabled"])),
            key_unreadable=not readable,
            worked=worked,
            failure="fault" if failing else None,
            why=plain_failure(status.last_failure_reason or "it failed") if failing else "",
            since=status.initial_failure if failing else None,
            until=status.disabled_until if failing else None,
            used_up=_used_up(row, status, now.date()),
            days=days,
        )
        out.append((listed, fact))
    return out


def _indexer_json(
    listed: dict[str, Any], fact: IndexerFacts, found: Sequence[Problem]
) -> dict[str, Any]:
    own = [p for p in found if p.about == "indexer" and p.id == fact.id]
    # What keeps it from being asked says more than how long it is paid for.
    own.sort(key=lambda p: p.code in ("indexer_expiring", "indexer_expired"))
    problem = own[0] if own else None
    if problem:
        state = problem.code
    elif not listed["enabled"]:
        state = "off"
    elif not fact.in_use:
        state = "unused"
    elif not (fact.worked or listed["searched_at"] or listed["read_at"]):
        state = "new"
    else:
        state = "ok"
    return {
        **listed,
        "state": state,
        "since": _iso(problem.since) if problem else None,
        "until": _iso(problem.until) if problem else None,
    }


# --- Libraries ---


def _look(delete_roots: list[str], path: str) -> tuple[bool, bool, bool]:
    return (
        os.path.isdir(path),
        os.access(path, os.W_OK | os.X_OK),
        # The check refuses a delete root itself, so a child of the folder is asked about.
        path_within_delete_roots(os.path.join(path, "file"), delete_roots),
    )


def _within(path: str, folders: Iterable[str]) -> bool:
    path = os.path.normpath(path)
    for folder in map(os.path.normpath, folders):
        if path != folder and os.path.commonpath([path, folder]) == folder:
            return True
    return False


def _as_nzbget(path: str, mappings: Sequence[tuple[str, str]]) -> str:
    """*path* of this machine as the download client names it, by the longest folder name."""
    for remote, local in sorted(mappings, key=lambda m: len(m[1].rstrip("/")), reverse=True):
        local = local.rstrip("/")
        if path == local or path.startswith(local + "/"):
            return remote.rstrip("/\\") + path[len(local) :]
    return path


def _libraries(
    conn: sqlite3.Connection,
    client: dict[str, Any] | None,
    asked: _Asked | None,
    seen: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[LibraryFacts], list[tuple[Any, str]]]:
    """Each kind of library as the answer lists it and as a fact, and the folders mediaman may
    not delete from. Folders are only looked at: none is made or written in."""
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.clients.path_mapping import PathMapper
    from mediaman.domain.engine.importing.cleanup import INCOMING
    from mediaman.domain.engine.library.store import list_root_folders
    from mediaman.domain.engine.problems import LibraryFacts

    roots = list_root_folders(conn)
    by_id = {r["id"]: r["path"] for r in roots}
    settings = config_store.list_library_settings(conn)
    chosen = {
        kind: list(
            dict.fromkeys(
                by_id[s["root_folder_id"]]
                for s in settings
                if s["kind"] == kind and s["root_folder_id"] in by_id
            )
        )
        for kind in _KINDS
    }
    # What new titles go to first, then the kind's other folders, which titles may be in.
    folders = {
        kind: list(dict.fromkeys([*chosen[kind], *(r["path"] for r in roots if r["kind"] == kind)]))
        if chosen[kind]
        else []
        for kind in _KINDS
    }
    mappings = (
        [
            (m["remote_prefix"], m["local_prefix"])
            for m in config_store.list_path_mappings(conn, client["id"])
        ]
        if client
        else []
    )
    names = {
        kind: (client[f"category_{kind}"] if client else None) or DEFAULT_CATEGORIES[kind]
        for kind in _KINDS
    }
    answered = asked is not None and asked.answer == "ok"
    remote = {c.name: c.dest_dir for c in asked.categories} if answered and asked else {}
    mapper = PathMapper(mappings)
    local: dict[str, str] = {}
    for kind in _KINDS:
        theirs = remote.get(names[kind], "")
        if theirs.strip():
            # One that cannot be mapped is no folder of ours, and is told as unseen.
            with contextlib.suppress(ValueError):
                local[kind] = mapper.map(theirs)

    looked_at = [r["path"] for r in roots] + [p for f in folders.values() for p in f]
    delete_roots = read_delete_allowed_roots_setting(conn, quiet=True)
    looks = _folder_reads.read_all([*looked_at, *local.values()], partial(_look, delete_roots))

    def there(path: str) -> bool:
        # A disk that does not answer counts as a folder that is not there.
        look = looks.get(path)
        return look is not None and look[0]

    def writable(path: str) -> bool:
        look = looks.get(path)
        return look is not None and look[1]

    listed, facts = [], []
    for kind in _KINDS:
        own = folders[kind]
        folder = own[0] if own else None
        trouble: LibraryTrouble | None = None
        path: str | None = None
        if folder is not None:
            dest = local.get(kind)
            if missing := [p for p in own if not there(p)]:
                trouble, path = "folder_missing", missing[0]
            elif answered and names[kind] not in remote:
                trouble = "category_missing"
            # NZBGet makes a category's folder only when a download lands, so one that is not
            # there yet is fine inside a library folder.
            elif answered and (
                dest is None or not (there(dest) or _within(dest, filter(there, looked_at)))
            ):
                trouble, path = "folder_unseen", remote[names[kind]]
            elif shut := [p for p in own if not writable(p)]:
                trouble, path = "not_writable", shut[0]
            elif dest is not None and there(dest) and not writable(dest):
                trouble, path = "not_writable", dest
        if folder is None:
            state = "with_tv" if kind == "anime" else "no_folder"
        elif trouble:
            state = trouble
        elif not answered:
            state = "unknown"
        else:
            state = "slow" if seen.get("kinds", {}).get(kind) == "slow" else "ok"
        listed.append(
            {
                "kind": kind,
                "folder": folder,
                "more": max(len(own) - 1, 0),
                "category": names[kind],
                "own": bool(client and client[f"category_{kind}"]),
                "dest_dir": None
                if folder is None
                else _as_nzbget(f"{folder.rstrip('/')}/{INCOMING}/{names[kind]}", mappings),
                "state": state,
            }
        )
        facts.append(LibraryFacts(kind, folder, trouble, path))
    may_not_delete = [
        (r["kind"], r["path"])
        for r in roots
        if (look := looks.get(r["path"])) is not None and not look[2]
    ]
    return listed, facts, may_not_delete


# --- The rest ---


def _keep(conn: sqlite3.Connection, key: str, value: str) -> None:
    with write_transaction(conn):
        conn.execute("INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", (key, value))


def _kept(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row[0]


def _kept_json(conn: sqlite3.Connection, key: str) -> dict[str, Any]:
    try:
        value = json.loads(_kept(conn, key) or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _not_moved_over(conn: sqlite3.Connection) -> str | None:
    if engine_mode() != "on":
        return None
    from mediaman.domain.engine.live.engine import _not_rekeyed

    return " ".join(_not_rekeyed(conn)) or None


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
    """The downloads held for a fault of ours, by title and reason, the longest held first."""
    from mediaman.domain.engine.reasons import plain_reason

    rows = conn.execute(
        "SELECT g.kind, g.title_id, COALESCE(s.title, m.title) AS title, g.last_error,"
        " e.season_number, e.episode_number FROM engine_grabs g"
        " LEFT JOIN engine_series s ON g.kind = 'tv' AND s.id = g.title_id"
        " LEFT JOIN engine_movies m ON g.kind = 'movie' AND m.id = g.title_id"
        " LEFT JOIN engine_grab_items i ON i.grab_id = g.id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
        " WHERE g.state = 'held' AND g.our_fault = 1 ORDER BY g.state_since, g.id"
    ).fetchall()
    held: dict[tuple[str, int, str], tuple[str, set[tuple[int, int]]]] = {}
    for row in rows:
        # Grouped by the words read, so two faults that read alike are said once.
        reason = plain_reason(row["last_error"] or "") or "no reason given"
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
    run = _kept_json(conn, "last_test_run")
    return {key: run.get(key) for key in ("at", "ok", "seconds", "title", "code")} if run else None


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
) -> list[tuple[IndexerSlot, list[int]]]:
    """The indexers a check asks, each with its categories: *only* that one, else every one in
    use with something of today's limit left. One whose key cannot be opened is not asked."""
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.indexers.newznab import NewznabClient, NewznabConfig
    from mediaman.domain.engine.indexers.search import IndexerSlot
    from mediaman.domain.engine.indexers.status import IndexerStatusService
    from mediaman.domain.engine.live.config import DbStatusStore

    kept = IndexerStatusService(DbStatusStore(lambda: conn))
    today = now_utc().date()
    out = []
    for row in config_store.list_indexers(conn, secret_key):
        if only is None:
            if not (row["enabled"] and (row["search_enabled"] or row["rss_enabled"])):
                continue
            # A rest after a failure is no reason to leave it: finding out is what a check
            # is for.
            if _used_up(row, kept.get(row["id"]), today):
                continue
        elif row["id"] != only:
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
        )
        slot = IndexerSlot(id=opened["id"], name=opened["name"], client=NewznabClient(config))
        out.append((slot, opened["categories"]))
    return out


def _ask_indexer(slot: IndexerSlot, categories: list[int]) -> IndexerOutcome:
    """One small search, its failure told as the engine's own searches tell theirs."""
    from mediaman.domain.engine.indexers.check import _QUERY, _kind
    from mediaman.domain.engine.indexers.search import SearchRequest, search_many

    asked = SearchRequest(_kind(categories), query=_QUERY, categories=categories or None, limit=1)
    return search_many(
        [slot],
        [asked],
        may_send=lambda _slot: True,
        deadline_s=_INDEXER_S,
        per_indexer_s=_INDEXER_S,
    ).outcomes[0]


def _ask_all(
    client: dict[str, Any] | None, slots: list[tuple[IndexerSlot, list[int]]]
) -> tuple[_Asked | None, list[IndexerOutcome]]:
    """Ask them all, a few at once, and give up on what has not answered in time."""
    from mediaman.domain.engine import read_cache
    from mediaman.domain.engine.daemon_pool import DaemonPool
    from mediaman.domain.engine.indexers.search import UNSENT

    pool = DaemonPool(_CHECK_AT_ONCE, "downloading-check")
    try:
        nzbget: Future[_Asked] | None = None
        if client is not None:
            read_cache.forget_all()  # a check reads the settings as they are now
            nzbget = pool.submit(_ask, client)
        asked = [pool.submit(_ask_indexer, slot, categories) for slot, categories in slots]
        done, _ = wait([*asked, *([nzbget] if nzbget else [])], timeout=_CHECK_S)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    outcomes = [future.result() for future in asked if future in done]
    return (
        nzbget.result() if nzbget is not None and nzbget in done else None,
        [outcome for outcome in outcomes if outcome.error != UNSENT],
    )


def _record(outcomes: Iterable[IndexerOutcome]) -> None:
    """Keep what a check found where the engine keeps it: a failure as a search's, a pass
    ending every failure and rest; the day's counts stay."""
    from mediaman.domain.engine.indexers.status import IndexerStatusService
    from mediaman.domain.engine.live.config import DbStatusStore

    store = DbStatusStore()
    status = IndexerStatusService(store)
    for outcome in outcomes:
        indexer_id = outcome.indexer_id
        status.record_query(indexer_id)
        if outcome.status == "ok":
            store.put(
                indexer_id,
                replace(
                    status.get(indexer_id),
                    escalation_level=0,
                    failure_count=0,
                    initial_failure=None,
                    most_recent_failure=None,
                    disabled_until=None,
                    last_failure_reason=None,
                ),
            )
        elif outcome.status == "rate_limited":
            status.record_rate_limited(indexer_id, outcome.retry_after)
        else:
            refused = outcome.status == "credentials"
            reason = "credentials refused" if refused else outcome.error or outcome.status
            status.record_failure(indexer_id, reason)
