"""What stands between mediaman and a download: the facts, read from the settings, the download
client and the library folders, and the problems they make (``problems.judge``).

``find`` reads and looks. It asks the download client for its status and settings, each
waited for ``PROBE_SECONDS`` at most, and no indexer. The one thing it writes is what the client
answered, for a read that asks nothing; a database that cannot take it costs the read nothing.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Hashable, Iterable
from dataclasses import replace
from datetime import date, datetime, timedelta
from functools import partial
from typing import Any, NamedTuple, cast

import requests
from cryptography.exceptions import InvalidTag

from mediaman.domain.engine import (
    config_store,
    news_server,
    nzbget_right,
    problems,
    read_cache,
)
from mediaman.domain.engine.clients import checks, nzbget
from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadAddressError,
    DownloadClientError,
    DownloadLoginError,
    DownloadSlowError,
    category_folder,
)
from mediaman.domain.engine.clients.checks import CheckResult, Level
from mediaman.domain.engine.clients.nzbget_setup import disk_categories, known_names
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
from mediaman.domain.engine.importing import run, watcher
from mediaman.domain.engine.indexers.newznab import failure_code, plain_failure
from mediaman.domain.engine.indexers.status import IndexerStatus, IndexerStatusService
from mediaman.domain.engine.library import asking, presence
from mediaman.domain.engine.library.store import list_root_folders
from mediaman.domain.engine.live.config import DbStatusStore
from mediaman.domain.setup.progress import download_gaps
from mediaman.platform.crypto import CryptoInputError
from mediaman.platform.db import note_in_passing, write_transaction
from mediaman.platform.db.engine_schema import DEFAULT_CATEGORIES
from mediaman.platform.http import SSRFRefused
from mediaman.platform.storage.deletion import delete_state
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.settings_reader import plex_is_configured
from mediaman.shared.time import parse_iso_utc

logger = logging.getLogger(__name__)

#: How long a health check waits on the download client before calling it not answering.
PROBE_SECONDS = 2.0

KINDS: tuple[problems.Kind, ...] = ("movie", "tv", "anime")
_KIND_WORDS = {"movie": "movies", "tv": "TV shows", "anime": "anime"}
#: How long a disk is given in all before it is said to be slow. A first look waits 2 s; one
#: that only had to spin up answers the second.
SECOND_LOOK_S = 5.0
# Whether each folder is there, may be written in and may be deleted from. A look that hangs
# keeps its thread, so there are enough that a dead disk never takes a healthy disk's turn.
_folder_reads: DiskReads[tuple[bool, bool, bool, bool]] = DiskReads(64)
#: How long a look at a folder may go unanswered before its disk is called slow; until then
#: the folder is still being checked, as a hard disk can take a while to wake.
SLOW_AFTER_S = 30.0
# The folders that did not answer a second look, each with when that look began: they are not
# waited for again until they do.
_unanswering: dict[str, float] = {}


#: How long NZBGet may say nothing before who reads this again and again is told, while what it
#: said last is no older than the next.
PATIENT_S = 8.0
_LAST_WORD_S = 75.0


class _Flight:
    """One call to the download client, and how it ended."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.done = threading.Event()
        self.value: object = None
        self.error: BaseException | None = None


_flights_lock = threading.Lock()
# The calls still under way, by what they ask.
_flights: dict[Hashable, _Flight] = {}


def bounded[T](key: Hashable, call: Callable[[], T]) -> T:
    """Run *call*, giving up after ``PROBE_SECONDS`` as a client that hangs rather than
    refuses would otherwise hold the page for the HTTP client's whole timeout. The stuck
    call is left to end on its own, in a daemon thread. At most one call of each *key* is
    under way: a caller that finds one waits for its answer within the same bound, and one
    under way longer than that is taken as not answering at once, so a client that hangs
    never piles up threads."""
    with _flights_lock:
        flight = _flights.get(key)
        if flight is None:
            flight = _flights[key] = _Flight()
            threading.Thread(
                target=_fly, args=(key, flight, call), name="engine-health-probe", daemon=True
            ).start()
    left = flight.started + PROBE_SECONDS - time.monotonic()
    if left <= 0 or not flight.done.wait(left):
        raise DownloadSlowError(f"the download client did not answer in {PROBE_SECONDS:g}s")
    if flight.error is not None:
        raise flight.error
    return cast(T, flight.value)


def _fly(key: Hashable, flight: _Flight, call: Callable[[], object]) -> None:
    try:
        flight.value = call()
    except BaseException as exc:  # handed to the callers by bounded
        flight.error = exc
    finally:
        with _flights_lock:
            if _flights.get(key) is flight:
                del _flights[key]
        flight.done.set()


class Asked(NamedTuple):
    """What the download client said; of its settings only these, as the rest holds its
    passwords."""

    answer: problems.NzbgetAnswer
    paused: bool = False
    post_paused: bool = False
    history_days: int | None = None
    categories: tuple[ClientCategory, ...] = ()
    restricted: bool = False
    renames: bool = False
    news: bool = True


def client_row(conn: sqlite3.Connection, secret_key: str) -> dict[str, Any] | None:
    """The download client in use, or the first saved one when none is on. The one in use
    holds its ``password``, or ``unreadable`` when that cannot be opened."""
    rows = config_store.list_clients(conn, secret_key)
    if not rows:
        return None
    client = next((r for r in rows if r["enabled"]), rows[0])
    if client["enabled"]:
        try:
            opened = config_store.get_client(conn, secret_key, client["id"], with_secret=True)
            client["password"] = (opened or {}).get("password")
        except (InvalidTag, CryptoInputError, ValueError):
            client["unreadable"] = True
    return client


def ask(client: dict[str, Any] | None, paused: Callable[[], bool] | None = None) -> Asked:
    """Ask the client in use whether it is paused, and once a minute at most for its
    settings. *paused* is how a running engine learns of the pause; it raises as the client
    does. With no *client* row there is only that to ask."""
    if client is not None and client.get("unreadable"):
        return Asked("password_unreadable")
    try:
        if client is None or not client["enabled"]:
            return Asked("ok", paused() if paused else False)
        asked = (client["id"], client["url"], client["username"])
        box = nzbget.NzbgetClient(
            nzbget.NzbgetConfig(client["url"], client["username"] or "", client["password"] or "")
        )
        # A running engine knows of the downloading alone.
        downloading, post = (
            (paused(), False) if paused else bounded(("downloading_status", *asked), box.pauses)
        )
        key = ("downloading_settings", *asked)
        settings = read_cache.remembered(key, partial(bounded, key, box.settings))
    except DownloadLoginError as exc:
        return _failed("add_only" if exc.add_only else "login", exc)
    except DownloadAddressError as exc:
        return _failed(exc.what, exc)
    except (DownloadClientError, SSRFRefused, requests.RequestException, ValueError) as exc:
        return _failed("silent", exc)
    return Asked(
        "ok",
        downloading,
        post,
        settings.history_days,
        settings.categories,
        settings.restricted,
        settings.renames,
        settings.news,
    )


def _failed(answer: problems.NzbgetAnswer, exc: Exception) -> Asked:
    # Its kind only: the reply it was made from can hold passwords.
    logger.info("could not ask the download client: %s", type(exc).__name__)
    return Asked(answer)


class Library(NamedTuple):
    """One kind of library as it was looked at."""

    #: What new titles go to first, then the kind's other folders; empty when none is chosen.
    folders: list[str]
    #: The download client's category for the kind, and whether it is one someone typed.
    category: str
    own: bool
    fact: problems.LibraryFacts
    #: Whether what new titles go to is on a full disk.
    full: bool


class Found(NamedTuple):
    """The problems, and what they were made from, for whoever shows more than the problems."""

    #: The day expiry dates are counted from: today where the daily jobs run.
    today: date
    facts: problems.Facts
    problems: list[problems.Problem]
    #: The client in use, or the first saved; None when none is saved.
    client: dict[str, Any] | None
    #: What the client in use said; None when none is switched on.
    asked: Asked | None
    #: What the last check of the client kept: ``ok_at`` and ``kinds``.
    seen: dict[str, Any]
    worked: bool
    answered_at: datetime | None
    #: Each saved indexer with its status, in the order they are asked.
    indexers: list[tuple[dict[str, Any], IndexerStatus, problems.IndexerFacts]]
    libraries: list[Library]
    #: The download client's folder names: (its own, mediaman's).
    mappings: list[tuple[str, str]]


class _LastWord(NamedTuple):
    """What the client said when it last answered, when, and since when it has said nothing."""

    asked: Asked
    at: datetime
    silent_since: datetime | None = None


# By database, client and the time its login last changed: an answer to another login says nothing
# of this one.
_last_word: dict[tuple[str, int, str], _LastWord] = {}


def _patiently(client: tuple[str, int, str], asked: Asked, now: datetime) -> Asked:
    """*asked*, or what *client* said before while it has been silent for a moment only: one slow
    answer says nothing of whether it is down."""
    if asked.answer != "silent":
        _last_word[client] = _LastWord(asked, now)
        return asked
    last = _last_word.get(client)
    if last is None or now - last.at > timedelta(seconds=_LAST_WORD_S):
        return asked
    since = last.silent_since or now
    _last_word[client] = last._replace(silent_since=since)
    return last.asked if now - since < timedelta(seconds=PATIENT_S) else asked


def find(
    conn: sqlite3.Connection,
    secret_key: str,
    delete_roots: list[str],
    *,
    mode: str,
    now: datetime,
    started: bool = True,
    paused: Callable[[], bool] | None = None,
    read_at: datetime | None = None,
    probe: bool = True,
    patient: bool = False,
) -> Found:
    """Everything that stands in the way of a download, and what it was read from.

    *delete_roots* are the folders mediaman may delete from. *started* is False when the
    engine should be running and is not. A running engine gives *paused*, how it learns
    whether the client is paused, and *read_at*, when it last read the client's queue.
    Without *probe* only what is already known is read: the client is not asked, no folder is
    looked at, and what either would tell counts as well. What the client last said, kept when
    it is asked, still counts against it. *patient* is for who reads it every few seconds: a
    moment in which the client says nothing is passed over.
    """
    from mediaman.domain.mail.indexer_expiry import local_today

    today = local_today(conn, now)
    client = client_row(conn, secret_key)
    in_use = client if client is not None and client["enabled"] else None
    asked = heard = None
    if probe and (paused is not None or in_use is not None):
        asked = heard = ask(client, paused)
    if in_use is not None:
        if asked is not None:
            if patient:
                database = conn.execute("PRAGMA database_list").fetchone()[2]
                login = config_store.changed_at(conn, "client", in_use["id"], "login_changed")
                asked = heard = _patiently((database, in_use["id"], login), asked, now)
            _keep_answer(conn, in_use["id"], asked)
        elif not probe:
            heard = _kept_answer(conn, in_use["id"])
    seen = kept_json(conn, f"client_seen:{client['id']}") if client else {}
    checked_at = parse_iso_utc(seen.get("ok_at") or "")

    def proven(what: str) -> tuple[datetime | None, bool]:
        """When the client last answered since *what* changed, and whether it ever has."""
        since = config_store.changed_at(conn, "client", client["id"], what) if client else ""
        changed = parse_iso_utc(since)
        times = [t for t in (checked_at, read_at) if t and (changed is None or t > changed)]
        latest = max(times, default=None)
        taken = client is not None and _has_taken(conn, client["id"], since)
        return latest, latest is not None or taken

    answered_at, worked = proven("changed")
    _, login_worked = proven("login_changed")
    indexers = _indexers(conn, secret_key, now, today)
    mappings = known_names(conn, client["id"]).pairs if client else []
    # Short of ``on`` nothing is downloaded, so no disk is missed.
    away = presence.disconnected(conn) if mode == "on" and probe else []
    libraries, may_not_delete = _libraries(
        conn, client, asked, mappings, delete_roots, away, probe=probe
    )
    facts = problems.Facts(
        mode=mode,
        now=now,
        not_started=not started,
        gaps=tuple(download_gaps(conn)),
        indexers=tuple(fact for _, _, fact in indexers),
        nzbget=None
        if heard is None
        else problems.NzbgetFacts(
            heard.answer,
            worked=worked,
            login_worked=login_worked,
            answered_at=answered_at,
            paused=heard.paused,
            paused_for_room=heard.paused and watcher.paused_for_room(conn),
            post_paused=heard.post_paused,
            history_days=heard.history_days,
            renames=heard.renames,
            news=heard.news,
            news_server_down=bool(news_server.problems(conn)),
            news_unproven=news_server.unproven(conn),
        ),
        libraries=tuple(library.fact for library in libraries),
        cannot_file=run.cannot_file(conn) if mode == "on" else None,
        plex=plex_is_configured(conn),
        may_not_delete=tuple(may_not_delete),
    )
    pages = asking.pages(conn) if away else {}
    judged = [
        replace(p, asks=pages.get(p.path or "")) if p.code == "library_away" else p
        for p in nzbget_right.told(problems.judge(facts), mode, read=probe)
    ]
    return Found(
        today,
        facts,
        judged,
        client,
        asked,
        seen,
        worked,
        answered_at,
        indexers,
        libraries,
        mappings,
    )


def _has_taken(conn: sqlite3.Connection, client_id: int, since: str) -> bool:
    """Whether the client took a download after *since*."""
    row = conn.execute(
        "SELECT 1 FROM engine_grabs WHERE client_id = ? AND client_job_id IS NOT NULL"
        " AND created_at > ? LIMIT 1",
        (client_id, since),
    ).fetchone()
    return row is not None


# === Indexers ===


def _indexers(
    conn: sqlite3.Connection, secret_key: str, now: datetime, today: date
) -> list[tuple[dict[str, Any], IndexerStatus, problems.IndexerFacts]]:
    kept = IndexerStatusService(DbStatusStore(lambda: conn), clock=lambda: now)
    out = []
    rows = config_store.list_indexers(conn, secret_key)
    for row in sorted(rows, key=lambda r: (r["priority"], r["id"])):
        indexer_id = row["id"]
        try:
            opened = config_store.get_indexer(conn, secret_key, indexer_id, with_secret=True)
            readable = bool(opened and opened.get("api_key"))
        except (InvalidTag, CryptoInputError, ValueError):
            readable = False
        status = kept.get(indexer_id)
        failing = status.failure_count > 0
        reason = status.last_failure_reason or "it failed"
        expires = row["expires_on"]
        # Worked at this address, and with this key.
        worked, key_worked = (
            _answered_since(conn, indexer_id, status.last_rss_at, what)
            for what in ("changed", "login_changed")
        )
        fact = problems.IndexerFacts(
            id=indexer_id,
            name=row["name"],
            in_use=bool(row["enabled"] and (row["search_enabled"] or row["rss_enabled"])),
            key_unreadable=not readable,
            worked=worked,
            key_worked=key_worked,
            failure=failure_code(reason) if failing else None,
            why=plain_failure(reason) if failing else "",
            since=status.initial_failure if failing else None,
            failed_last=status.most_recent_failure if failing else None,
            until=status.disabled_until if failing else None,
            used_up=kept.used_up(
                indexer_id,
                query_limit=row["daily_query_limit"],
                grab_limit=row["daily_grab_limit"],
            ),
            days=(date.fromisoformat(expires) - today).days if expires else None,
        )
        out.append((row, status, fact))
    return out


def _answered_since(
    conn: sqlite3.Connection, indexer_id: int, fed: datetime | None, what: str
) -> bool:
    """Whether the indexer has worked since *what* of it changed; *fed* is when its feed was
    last read."""
    since = config_store.changed_at(conn, "indexer", indexer_id, what)
    changed = parse_iso_utc(since)
    if fed is not None and (changed is None or fed > changed):
        return True
    return config_store.indexer_has_answered(conn, indexer_id, since)


# === Libraries ===


def _look(delete_roots: list[str], path: str) -> tuple[bool, bool, bool, bool]:
    there = os.path.isdir(path)
    full = False
    if there:
        with contextlib.suppress(OSError):
            full = shutil.disk_usage(path).free < MIN_FREE_AFTER_BYTES
    return (
        there,
        os.access(path, os.W_OK | os.X_OK),
        delete_state(path, delete_roots) == "yes",
        full,
    )


def _looks(
    paths: list[str], delete_roots: list[str]
) -> dict[str, tuple[bool, bool, bool, bool] | None]:
    """A look at each of *paths*; None for one whose disk has not answered a second look."""

    def reader(path: str) -> tuple[bool, bool, bool, bool]:
        try:
            return _look(delete_roots, path)
        finally:
            _unanswering.pop(path, None)  # answered, however late: the next wait starts over

    started = time.monotonic()
    ends = started + SECOND_LOOK_S
    looks = _folder_reads.read_all(paths, reader)
    late = [p for p in paths if looks[p] is None and p not in _unanswering]
    while late and time.monotonic() < ends:
        time.sleep(0.1)
        looks.update(_folder_reads.read_all(late, reader))
        late = [p for p in late if looks[p] is None]
    for path in late:
        _unanswering.setdefault(path, started)
    for path in paths:
        if looks[path] is not None:
            _unanswering.pop(path, None)
    return looks


def _within(path: str, folders: Iterable[str]) -> bool:
    path = os.path.normpath(path)
    return any(
        path != folder and os.path.commonpath([path, folder]) == folder
        for folder in map(os.path.normpath, folders)
    )


def told_elsewhere(conn: sqlite3.Connection) -> set[str]:
    """The folders health says nothing of, as Disk space tells of them: those of a library on
    more than one disk, and those on a disk that is being added or is gone."""
    of: dict[str, dict[str, int]] = {}
    for row in conn.execute(
        "SELECT r.plex_library_id AS library, r.path, d.id AS disk FROM engine_root_folders r"
        " JOIN engine_disks d ON d.id = r.disk_id"
        " WHERE d.shared = 1 AND r.plex_library_id IS NOT NULL"
        " AND d.state IN ('in_use', 'emptying', 'empty')"
        " UNION SELECT s.plex_library_id, r.path, d.id FROM engine_library_settings s"
        " JOIN engine_root_folders r ON r.id = s.root_folder_id"
        " JOIN engine_disks d ON d.id = r.disk_id"
        " WHERE d.state IN ('in_use', 'emptying', 'empty')"
    ):
        of.setdefault(row["library"], {})[row["path"]] = row["disk"]
    elsewhere = {path for own in of.values() if len(set(own.values())) > 1 for path in own}
    elsewhere.update(
        row["path"]
        for row in conn.execute(
            "SELECT r.path FROM engine_root_folders r JOIN engine_disks d ON d.id = r.disk_id"
            " WHERE d.state IN ('adding', 'gone')"
        )
    )
    return elsewhere


def _libraries(
    conn: sqlite3.Connection,
    client: dict[str, Any] | None,
    asked: Asked | None,
    mappings: list[tuple[str, str]],
    delete_roots: list[str],
    away: list[str],
    *,
    probe: bool,
) -> tuple[list[Library], list[tuple[problems.Kind, str]]]:
    """Each kind of library, and the folders mediaman may not delete from. Folders are only
    looked at: none is made or written in."""
    roots = list_root_folders(conn)
    by_id = {r["id"]: r["path"] for r in roots}
    settings = config_store.list_library_settings(conn)
    folders: dict[str, list[str]] = {}
    for kind in KINDS:
        chosen = [
            by_id[s["root_folder_id"]]
            for s in settings
            if s["kind"] == kind and s["root_folder_id"] in by_id
        ]
        # A title may be in another folder of the kind than new ones go to.
        rest = [r["path"] for r in roots if r["kind"] == kind] if chosen else []
        folders[kind] = list(dict.fromkeys([*chosen, *rest]))
    names = {
        kind: (client[f"category_{kind}"] if client else None) or DEFAULT_CATEGORIES[kind]
        for kind in KINDS
    }
    answered = asked is not None and asked.answer == "ok" and client is not None
    categories = asked.categories if answered and asked else ()
    theirs = {kind: category_folder(categories, names[kind]) for kind in KINDS}
    mapper = PathMapper(mappings)
    ours: dict[str, str] = {}
    for kind in KINDS:
        remote = theirs[kind] or ""
        if remote.strip():
            # One that cannot be mapped is no folder of ours, and is told as unseen.
            with contextlib.suppress(ValueError):
                ours[kind] = mapper.map(remote)

    every = [r["path"] for r in roots]
    elsewhere = told_elsewhere(conn)
    on_disks = [r for r in disk_categories(conn) if r.path not in away]
    paths = [*every, *ours.values()]
    looks = (
        _looks(paths, delete_roots) if probe else dict.fromkeys(paths, (True, True, True, False))
    )

    # A disk that does not answer in time leaves a folder unknown: neither there nor missing.
    def gone(path: str) -> bool:
        look = looks[path]
        return look is not None and not look[0]

    def there(path: str) -> bool:
        look = looks[path]
        return look is not None and look[0]

    def shut_to_us(path: str) -> bool:
        look = looks[path]
        return look is not None and not look[1]

    libraries = []
    for kind in KINDS:
        own = folders[kind]
        trouble: problems.LibraryTrouble | None = None
        path: str | None = None
        dest = ours.get(kind)
        why, other = "", False
        if own:
            told = [p for p in own if p not in elsewhere]
            # What an unplugged disk leaves behind may look like any folder.
            unplugged = [p for p in told if p in away]
            near = [p for p in told if p not in away]
            # NZBGet's folder on a disk that is away, which is not told of here.
            hidden = dest is not None and any(_within(dest, [p]) for p in away if p in elsewhere)
            lacks_category = theirs[kind] is None or any(
                category_folder(categories, r.category or "") is None
                for r in on_disks
                if r.kind == kind
            )
            # New files go to the first of them (``actions.add_title``).
            if own[0] in unplugged:
                trouble, path = "library_away", own[0]
            elif missing := [p for p in near if gone(p)]:
                trouble, path = "folder_missing", missing[0]
            elif answered and lacks_category:
                trouble = "category_missing"
            # NZBGet makes a category's folder only when a download lands, so one that is not
            # there yet is fine inside a library folder.
            elif (
                answered
                and not hidden
                and (
                    dest is None
                    or (gone(dest) and not _within(dest, [p for p in every if not gone(p)]))
                )
            ):
                trouble, path = "folder_unseen", theirs[kind]
            elif shut := [p for p in near if shut_to_us(p)]:
                trouble, path = "not_writable", shut[0]
            elif dest is not None and not hidden and there(dest) and shut_to_us(dest):
                trouble, path = "not_writable", dest
            elif silent := [
                p for p in (*near, None if hidden else dest) if p is not None and looks[p] is None
            ]:
                # The one that has gone unanswered longest decides.
                now = time.monotonic()
                path = min(silent, key=lambda p: _unanswering.get(p, now))
                long = now - _unanswering.get(path, now) >= SLOW_AFTER_S
                trouble = "folder_slow" if long else "folder_checking"
            elif unplugged:
                trouble, path, other = "library_away", unplugged[0], True
            if trouble == "library_away" and path is not None:
                why = presence.why_away(conn, path)
        fact = problems.LibraryFacts(kind, own[0] if own else None, trouble, path, why, other)
        typed = bool(client and client[f"category_{kind}"])
        first = looks[own[0]] if own else None
        full = first is not None and first[3] and own[0] not in elsewhere
        libraries.append(Library(own, names[kind], typed, fact, full))
    may_not_delete = [
        (r["kind"], r["path"])
        for r in roots
        if r["path"] not in elsewhere and (look := looks.get(r["path"])) is not None and not look[2]
    ]
    return libraries, may_not_delete


# === A check of the client ===


def client_check(
    conn: sqlite3.Connection, row: dict[str, Any], client_id: int
) -> Callable[[], list[CheckResult]]:
    """Read what the client has to be checked against, and give back the check, which asks it
    and may run on a thread of its own. It makes a category's missing folder inside a library
    folder, and tries a rename from each into its library folder."""
    categories: dict[str, list[str]] = {}
    results: list[CheckResult] = []
    away = set(presence.disconnected(conn))
    unsaid = away & told_elsewhere(conn)
    own = {r["path"] for r in list_root_folders(conn) if r["category"]}
    for root in disk_categories(conn):
        if root.path not in away:
            categories.setdefault(root.category or "", []).append(root.path)
    for kind, label in _KIND_WORDS.items():
        category = row[f"category_{kind}"]
        every = _import_folders(conn, kind)
        roots = [r for r in every if r not in own and r not in unsaid]
        if every and not roots:
            continue  # each has a category of its own, or is not told of here
        if not category:
            # The default is used, which only matters where there is a library of the kind.
            if not roots:
                continue
            category = DEFAULT_CATEGORIES[kind]
        if not roots:
            results.append(
                CheckResult(
                    Level.PROBLEM,
                    f"No library folder is set for {label}, so category '{category}' "
                    "cannot be checked. Set up a library in Settings, under Libraries.",
                )
            )
        else:
            known = categories.setdefault(category, [])
            known += [r for r in roots if r not in known]
    if not categories and not results:
        results.append(
            CheckResult(
                Level.PROBLEM,
                "No library folder is set, so no category can be checked. Set up a library in "
                "Settings, under Libraries.",
            )
        )
    mappings = known_names(conn, client_id).pairs
    config = nzbget.NzbgetConfig(row["url"], row["username"] or "", row["password"] or "")

    def check() -> list[CheckResult]:
        box = nzbget.NzbgetClient(config)
        return [*checks.check_nzbget(box, categories, mappings), *results]

    return check


def _import_folders(conn: sqlite3.Connection, kind: str) -> list[str]:
    """The folders the libraries of *kind* import into; with none chosen, the folders of
    that kind."""
    rows = (
        conn.execute(
            "SELECT DISTINCT r.path FROM engine_library_settings s"
            " JOIN engine_root_folders r ON r.id = s.root_folder_id WHERE s.kind = ? ORDER BY r.id",
            (kind,),
        ).fetchall()
        or conn.execute(
            "SELECT path FROM engine_root_folders WHERE kind = ? ORDER BY id", (kind,)
        ).fetchall()
    )
    return [r[0] for r in rows]


# === Kept beside the settings ===


def _keep_answer(conn: sqlite3.Connection, client_id: int, asked: Asked) -> None:
    """Keep what the client said, and to which login, for a read that asks nothing, one after a
    restart too; its folders are not among it."""
    login = config_store.changed_at(conn, "client", client_id, "login_changed")
    value = json.dumps({**asked._asdict(), "categories": [], "login": login}, sort_keys=True)
    note_in_passing(conn, f"client_answer:{client_id}", value)


def _kept_answer(conn: sqlite3.Connection, client_id: int) -> Asked | None:
    """What the client last said to the login it has now; None where it said nothing to it."""
    kept = kept_json(conn, f"client_answer:{client_id}")
    login = config_store.changed_at(conn, "client", client_id, "login_changed")
    # One written by another version may not have these fields: it is as none kept.
    if kept.pop("login", None) != login or set(kept) != set(Asked._fields):
        return None
    return Asked(**{**kept, "categories": ()})


def keep(conn: sqlite3.Connection, key: str, value: str) -> None:
    with write_transaction(conn):
        conn.execute("INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", (key, value))


def _kept(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row[0]


def kept_json(conn: sqlite3.Connection, key: str) -> dict[str, Any]:
    try:
        value = json.loads(_kept(conn, key) or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
