"""Bring a library in during setup, from Sonarr and Radarr or from Plex.

Each import is a job on a thread of its own, which the page polls. The Sonarr and Radarr keys
are held by the job, in memory, for as long as it needs them and no longer; they are never put
in an answer, a log line, an audit row or a setting. A job is bound to the session that started
it, and only one runs at a time. It goes on when the tab is closed or the setup's password
window ends: starting, applying and choosing ask for a recent password, polling and stopping
only for the same session. A restart loses the job; what it brought in is kept, each title
whole, and it can simply be run again.

It is offered on first run: once setup has finished nothing new starts here, though a job
already running can still be watched and stopped. Two things may still start then: the move from
Sonarr and Radarr, for an install that still has their settings saved or whose move may bring more,
and the reading from Plex, while one is owed or files it did not find are left. Reading Plex's libraries for the folders to
suggest can take minutes, so that is a job too (a ``scan``), under the same rules.

The engine's modules are imported only when a job needs them, so an app with the engine off
loads none of them.
"""

from __future__ import annotations

import contextlib
import logging
import secrets
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.responses import Response

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.domain.engine import current
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library.metadata.build import build_plex_from_db, plex_connector
from mediaman.domain.setup import plex_server
from mediaman.domain.setup.progress import PENDING, SOURCE_KEY, read_progress
from mediaman.platform.db import get_db, open_thread_connection
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.shared import arr_move
from mediaman.shared.arr_move import arr_is_configured, has_titles_from, moves_with_more
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_iso
from mediaman.web.cookies import read_session_token
from mediaman.web.repository.settings import write_settings
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.setup_plex import _reauth_required

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterator

    from mediaman.domain.engine.metadata.tmdb import TmdbMetadataClient
    from mediaman.domain.engine.migrate.reroot import RootMap
    from mediaman.domain.engine.migrate.service import ArrTarget

logger = logging.getLogger(__name__)

router = APIRouter()

#: How long a finished dry run keeps the keys, waiting to be applied.
_READY_SECONDS = 1800.0
#: How long an ended job can still be polled, so a page opened again finds how it went.
_KEEP_SECONDS = 3600.0
_MAX_JOBS = 50
_START_LIMITER = RateLimiter(max_attempts=30, window_seconds=3600, key="actor")
_POLL_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")

Kind = Literal["arr", "plex", "scan"]
State = Literal["running", "ready", "applying", "done", "failed"]

_FAILED = {
    "code": "failed",
    "message": "Something went wrong, so it stopped. Anything already brought in is kept,"
    " each title whole; try again.",
}
_CANCELLED = {
    "code": "cancelled",
    "message": "Stopped. Anything already brought in is kept, each title whole; run it again"
    " to bring in the rest.",
}
_EXPIRED = {
    "code": "expired",
    "message": "This import is no longer held here, so its keys are gone. Start it again.",
}
_NO_PLEX = {"code": "no_plex", "message": "Connect Plex first, in the Plex step."}
_NO_FOLDERS = {"code": "bad_choice", "message": "Give at least one library its folder first."}
_PLEX_UNREADABLE = {
    "code": "unreachable",
    "message": "Plex could not be read. Check that it is running, then try again.",
}
_SETUP_DONE = "Setup has finished, so this can no longer be done from here."


class _Stopped(Exception):
    """Raised inside a job to stop it once someone asks; what is committed stays."""


@dataclass
class _Job:
    username: str
    kind: Kind
    # The keys live here, and only while the job runs, waits to be applied or is held.
    targets: tuple[ArrTarget | None, ArrTarget | None] | None = field(default=None, repr=False)
    # The apps' folders as mediaman sees them, for the dry run and the apply alike.
    root_map: RootMap = field(default_factory=list)
    #: The folders the summary was made with.
    checked_map: RootMap = field(default_factory=list)
    id: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    state: State = "running"
    phase: str = ""
    done: int = 0
    total: int = 0
    summary: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    stop: bool = False
    #: Asked for once more while it ran, as when other libraries are chosen meanwhile.
    again: bool = False
    #: Failed, with its keys kept a while to try again.
    held: bool = False
    #: A reading whose next one, if any, is seen to by whoever started it.
    followed: bool = False
    ended_at: float | None = None
    go: threading.Event = field(default_factory=threading.Event, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def note(self, phase: str, done: int, total: int) -> None:
        """Progress: the migration may hold the write lock, so this only notes it in memory.

        Raising here once asked to stop ends the migration at its next step, and a Plex
        adoption at its next library. A Plex phase stays a name (``sync``, ``adopt``) for the
        page to put in words; the migration's are words already.
        """
        if self.stop:
            raise _Stopped
        self.phase, self.done, self.total = phase, done, total

    def ask_to_stop(self) -> None:
        with self.lock:
            self.stop = True
            self.go.set()


_jobs: dict[str, _Job] = {}
_jobs_lock = threading.Lock()
#: Set, under ``_jobs_lock``, while the libraries are being written outside it: no start gets
#: in meanwhile.
_reserved = False


def _in_the_way(job: _Job) -> bool:
    """Whether *job* must end before another may bring titles in, or check a move.

    Neither a scan nor a check asked to stop must: a move and a reading both begin with the
    same scan and take over what one before them read, and a check writes only to a copy."""
    return job.state == "applying" or (
        job.state == "running" and job.kind != "scan" and not (job.kind == "arr" and job.stop)
    )


def _busy_now() -> bool:
    """Whether a job is bringing titles in or checking a move, or the libraries are being
    written; hold ``_jobs_lock``."""
    return _reserved or any(_in_the_way(job) for job in _jobs.values())


def _keep_locked(session: str, job: _Job) -> str | None:
    """Hold *job* for *session* in place of any before it, counted as a start; the refusal's
    code, or None. Hold ``_jobs_lock``."""
    now = time.monotonic()
    for key in [
        k for k, j in _jobs.items() if j.ended_at is not None and now - j.ended_at >= _KEEP_SECONDS
    ]:
        del _jobs[key]
    if _busy_now():
        return "busy"
    if session not in _jobs and len(_jobs) >= _MAX_JOBS:
        return "too_many_requests"
    if not _START_LIMITER.check(job.username):
        return "too_many_requests"
    # A move that waits to be applied, or still holds its keys, is not to be scanned over.
    if job.kind == "scan" and any(
        j.kind == "arr" and not j.stop and (j.state == "ready" or j.held) for j in _jobs.values()
    ):
        return "busy"
    # Another reading answers for the ended one mediaman started, which every admin still saw.
    own = _jobs.get(_session(None))
    if job.kind == "plex" and own is not None and own.ended_at is not None:
        del _jobs[_session(None)]
    before = _jobs.get(session)
    if before is not None:
        before.ask_to_stop()
    _jobs[session] = job
    return None


def _keep(session: str, job: _Job) -> str | None:
    with _jobs_lock:
        return _keep_locked(session, job)


def _find(session: str, username: str, job_id: str | None = None) -> _Job | None:
    """The job of *session* that *username* started, else one mediaman started by itself, which
    is every admin's; one of those at work comes before an ended one of the session's."""
    with _jobs_lock:
        mine, own = _jobs.get(session), _jobs.get(_session(None))
    if mine is not None and mine.username != username:
        mine = None
    found = [job for job in (mine, own) if job is not None and job_id in (None, job.id)]
    at_work = [job for job in found if _in_the_way(job)]
    return next(iter(at_work or found), None)


def _end(job: _Job) -> None:
    with job.lock:
        job.targets, job.held = None, False
        job.ended_at = time.monotonic()


def _fail(job: _Job, error: dict[str, Any]) -> None:
    job.error, job.state = dict(error), "failed"


def _unexpected(job: _Job, exc: Exception) -> None:
    # The class name only: an error's text can hold an address with a token in it.
    logger.error("setup_import.failed kind=%s error=%s", job.kind, type(exc).__name__)
    _fail(job, _FAILED)


def _migration_error(exc: Exception) -> dict[str, Any]:
    """The page's error for a migration that refused or stopped; its text never holds a key."""
    from mediaman.domain.engine.migrate import service

    if isinstance(exc, service.MissingRootsError):
        return {"code": "missing_roots", "message": str(exc), "paths": list(exc.paths)}
    for cls, code in (
        (service.ArrUnreachable, "unreachable"),
        (service.ArrAddressRefused, "bad_url"),
        (service.NoRoomForCopy, "no_room"),
        (service.SchemaTooOld, "schema"),
    ):
        if isinstance(exc, cls):
            return {"code": code, "message": str(exc)}
    return {"code": "failed", "message": str(exc)}


def _mark(
    conn: sqlite3.Connection, secret_key: str, source: str, audit: dict[str, Any] | None = None
) -> None:
    write_settings(
        conn,
        body_dict={SOURCE_KEY: source},
        allowed_keys=(SOURCE_KEY,),
        secret_key=secret_key,
        now=now_iso(),
        audit=audit,  # type: ignore[arg-type]  # the keys security_event_or_raise takes
    )


def _carry_out(job: _Job, db_path: str, secret_key: str) -> None:
    """Dry run, wait to be applied or tried again with folders, apply."""
    from mediaman.domain.engine.migrate import service

    assert job.targets is not None
    while job.state == "running":
        _check(job, db_path, secret_key)
        job.go.wait(_READY_SECONDS)
        with job.lock:
            if job.stop:
                raise _Stopped
            if not job.go.is_set():  # set only with a state to go on in
                _fail(job, _EXPIRED)
                return
    assert job.summary is not None
    if unseen := service.unseen_roots(job.summary):
        raise service.MissingRootsError(unseen)
    conn = open_thread_connection(db_path)
    try:
        known = _root_folders(conn)
        job.summary = service.apply(
            conn,
            secret_key,
            *job.targets,
            job.note,
            actor=job.username,
            root_map=job.root_map,
        )
        # Under the lock ``start_reading`` takes, so it writes over no finished move.
        with _jobs_lock:
            # apply wrote the audit entry for the whole import.
            _mark(conn, secret_key, _source_after_move(conn, job.targets))
        mark_roots(conn, _root_folders(conn) - known)
        with _jobs_lock:
            job.state = "done"
        current.carry_over()
    finally:
        conn.close()


def _a_disk_may_mend(exc: Exception) -> bool:
    """Whether a move stopped because a disk did not answer or lacked files: with the disk put
    right, the same move goes through."""
    from mediaman.domain.engine.library import on_disk
    from mediaman.domain.engine.migrate import service

    lacking = (service.FilesMissing, service.MissingRootsError)
    return isinstance(exc, lacking) or isinstance(exc.__cause__, on_disk.DiskSilent)


def _wait_to_try_again(job: _Job, error: dict[str, Any]) -> bool:
    """Say why the move failed and keep its keys ``_READY_SECONDS``: True once another try is
    asked for, False once that time is up."""
    with job.lock:
        if job.stop:
            raise _Stopped
        job.go.clear()
        _fail(job, error)
        job.held = True
    job.go.wait(_READY_SECONDS)
    with job.lock:
        if job.stop:
            raise _Stopped
        job.held = False
        return job.go.is_set()


def _run_arr(job: _Job, db_path: str, secret_key: str) -> None:
    """Carry a move through, holding it for another try where a disk stopped it; the keys go
    when this ends, however it ends."""
    from mediaman.domain.engine.migrate import service
    from mediaman.domain.engine.migrate.reroot import RootMapRefused

    try:
        assert job.targets is not None
        _sync_first(job, db_path, secret_key)
        while True:
            try:
                _carry_out(job, db_path, secret_key)
                break
            except service.MigrationError as exc:
                if not _a_disk_may_mend(exc):
                    raise
                if not _wait_to_try_again(job, _migration_error(exc)):
                    break
    except _Stopped:
        _fail(job, _CANCELLED)
    except service.MigrationError as exc:
        _fail(job, _migration_error(exc))
    except RootMapRefused as exc:
        _fail(job, _refused_map(exc))
    except Exception as exc:  # rationale: a job's last guard; the page must hear it ended.
        _unexpected(job, exc)
    finally:
        _end(job)


def _refused_map(exc: Exception) -> dict[str, Any]:
    return {"code": "bad_root_map", "message": str(exc)}


def _check(job: _Job, db_path: str, secret_key: str) -> None:
    """Try the move on a copy, then leave the job ready to be applied. Folders given for
    another try that the library refuses are let go of: the job is ready as it was before them,
    with the reason, so they can be typed again without the keys."""
    from mediaman.domain.engine.migrate import service
    from mediaman.domain.engine.migrate.reroot import RootMapRefused

    assert job.targets is not None
    given = job.root_map
    refused = None
    try:
        job.summary = service.dry_run(db_path, secret_key, *job.targets, job.note, root_map=given)
    except RootMapRefused as exc:
        if job.summary is None:
            raise
        refused = _refused_map(exc)
    with job.lock:
        if job.stop:
            raise _Stopped
        if refused is None:
            job.checked_map = given
        else:
            job.root_map, job.error = job.checked_map, refused
        job.go.clear()
        job.state = "ready"


def _source_after_move(
    conn: sqlite3.Connection, targets: tuple[ArrTarget | None, ArrTarget | None]
) -> str:
    """How the library question stands once a move ended whole: answered, but where setup was
    finished meanwhile and only one app came, whose other half Plex is still to be read for."""
    other = [app for app, given in zip(("sonarr", "radarr"), targets, strict=True) if given is None]
    owed = get_string_setting(conn, SOURCE_KEY) == PENDING
    return PENDING if owed and any(not has_titles_from(conn, app) for app in other) else "arr"


def _sync_first(job: _Job, db_path: str, secret_key: str) -> None:
    """Sync the chosen Plex libraries if nothing of them is scanned yet, so the import can link
    each to its folder; when Plex cannot be read, the import goes on without those links."""
    from mediaman.domain.setup import adopt_run

    conn = open_thread_connection(db_path)
    try:
        plex = build_plex_from_db(conn, secret_key)
        if plex is not None:
            adopt_run.ensure_scanned(conn, plex, job.note)
    except _Stopped:
        raise
    except (
        Exception
    ) as exc:  # rationale: Plex's client raises many types; the import needs no Plex.
        logger.warning("setup_import.sync_failed error=%s", type(exc).__name__)
    finally:
        conn.close()


class _StoppableTmdb:
    """The TMDB client, refusing every call once the job is asked to stop.

    Adoption reads TMDB for each title, so it stops at the next one; a title is committed whole.
    """

    def __init__(self, client: TmdbMetadataClient, job: _Job) -> None:
        self._client = client
        self._job = job

    def __getattr__(self, name: str) -> Any:
        if self._job.stop:
            raise _Stopped
        return getattr(self._client, name)


def _run_scan(job: _Job, db_path: str, secret_key: str) -> None:
    """Sync the chosen Plex libraries if need be; the summary is the folders to suggest."""
    from mediaman.domain.setup import adopt_run

    try:
        conn = open_thread_connection(db_path)
        try:
            plex = build_plex_from_db(conn, secret_key)
            if plex is None:
                _fail(job, _NO_PLEX)
                return
            while job.state == "running":
                job.again = False
                adopt_run.ensure_scanned(conn, plex, job.note)
                libraries = adopt_run.suggest_libraries(conn)
                with _jobs_lock:
                    if not job.again:
                        job.summary, job.state = {"libraries": libraries}, "done"
        finally:
            conn.close()
    except _Stopped:
        _fail(job, _CANCELLED)
    # rationale: Plex's client raises many types, and their text can hold the token.
    except Exception as exc:
        logger.warning("setup_import.plex_unreadable error=%s", type(exc).__name__)
        _fail(job, _PLEX_UNREADABLE)
    finally:
        _end(job)


def _run_plex(job: _Job, app: FastAPI, ip: str, choices: list[dict[str, Any]] | None) -> None:
    """Adopt the titles of the libraries as they are set up, or as *choices* set them up first."""
    from mediaman.domain.engine.config_store import list_library_settings
    from mediaman.domain.engine.migrate.service import tmdb_client
    from mediaman.domain.setup import adopt_run

    db_path, secret_key = app.state.db_path, app.state.config.secret_key
    try:
        conn = open_thread_connection(db_path)
        try:
            try:
                plex = build_plex_from_db(conn, secret_key)
            except Exception as exc:  # rationale: Plex's client raises many types, on connecting.
                logger.warning("setup_import.plex_unreadable error=%s", type(exc).__name__)
                _fail(job, _PLEX_UNREADABLE)
                return
            if plex is None:
                _fail(job, _NO_PLEX)
                return
            if not plex_server.is_known_server(conn, plex_server.server_of(plex)):
                error = {"code": "other_server", "message": plex_server.trouble(conn)}
                _fail(job, error)
                return
            try:
                if choices is not None:
                    adopt_run.prepare(conn, choices)
            except ValueError as exc:
                _fail(job, {"code": "bad_choice", "message": str(exc)})
                return
            if choices is None and not any(
                lib["root_folder_id"] for lib in list_library_settings(conn)
            ):
                _fail(job, _NO_FOLDERS)
                return
            mark_roots(conn, () if choices is None else library_folders(conn).values())
            tmdb = tmdb_client(conn, secret_key)
            summary = adopt_run.run(
                conn,
                plex,
                _StoppableTmdb(tmdb, job) if tmdb else None,  # type: ignore[arg-type]  # forwards
                job.note,
            )
            _mark(
                conn,
                secret_key,
                "plex" if tmdb and not summary["owed_total"] else PENDING,
                {
                    "event": "setup.plex_adopted",
                    "actor": job.username,
                    "ip": ip,
                    "detail": {
                        "series": summary["series"],
                        "movies": summary["movies"],
                        "skipped": summary["skipped_total"],
                    },
                },
            )
        finally:
            conn.close()
        job.summary, job.state = summary, "done"
    except _Stopped:
        _fail(job, _CANCELLED)
    except Exception as exc:  # rationale: a job's last guard; the page must hear it ended.
        _unexpected(job, exc)
    finally:
        _end(job)
    if _left_late(job) and not job.followed:
        _start(_read_again, app)


def _left_late(job: _Job) -> bool:
    """Whether the reading left titles owed because downloads of them kept starting."""
    return bool(job.summary and job.summary.get("late_total"))


def library_folders(conn: sqlite3.Connection) -> dict[str, str]:
    """Each library's folder, by the library's id."""
    rows = conn.execute(
        "SELECT l.plex_library_id, r.path FROM engine_library_settings l"
        " JOIN engine_root_folders r ON r.id = l.root_folder_id ORDER BY l.plex_library_id"
    )
    return dict(rows.fetchall())


def _root_folders(conn: sqlite3.Connection) -> set[str]:
    return {path for (path,) in conn.execute("SELECT path FROM engine_root_folders")}


def mark_roots(
    conn: sqlite3.Connection, named: Iterable[str] = (), again: Iterable[str] = ()
) -> None:
    """Take the library folders *named* just now as right, empty or not, and the engine's look at
    all of them at once; *again* as ``presence.choose`` takes it."""
    if engine_mode() != "on":
        return
    from mediaman.domain.engine.importing.run import mark_root
    from mediaman.domain.engine.library import presence

    presence.choose(conn, mark_root, named, again)
    presence.note_seen(conn, mark_root)


def said_of_folders(conn: sqlite3.Connection, folders: Iterable[str]) -> list[str]:
    """What there is to tell a person of the library *folders* they have just chosen."""
    if engine_mode() != "on":
        return []
    from mediaman.domain.engine.library import presence

    return presence.said_of_choice(conn, folders)


def _start(work: Any, *args: Any) -> None:
    threading.Thread(target=work, args=args, name="setup-import", daemon=True).start()


def _let_waiting_moves_go() -> None:
    for job in _jobs.values():
        if job.kind == "arr" and (job.held or job.state in ("running", "ready")):
            job.ask_to_stop()


def let_waiting_moves_go() -> None:
    """Stop every move still being checked, or waiting to be applied, and let its keys go:
    nothing of it was written."""
    with _jobs_lock:
        _let_waiting_moves_go()


def start_reading(
    app: FastAPI, admin: str, session: str | None, ip: str, *, followed: bool = False
) -> str | None:
    """Read the chosen Plex libraries into the engine as setup finishes: the job's id, for the
    page of *session* (the session token) to poll, or None where no reading starts now.

    Waiting moves are let go. ``setup_source`` is ``plex_pending`` before the reading starts, so
    one that a restart, a Plex that is off or a missing TMDB token cuts short is known to be
    owed. A move being applied goes on and no reading starts beside it. Plex is only asked in
    the job, never here, as it may take long not to answer. The caller has checked that *admin*
    may do this, and calls it with no write open on the thread's connection.
    """
    secret_key = app.state.config.secret_key
    key = _session(session)
    with _jobs_lock:
        _let_waiting_moves_go()
        _mark(get_db(), secret_key, PENDING)
        running = _jobs.get(key)
        if running is not None and running.kind == "plex" and running.state == "running":
            return running.id
        job = _Job(username=admin, kind="plex", followed=followed)
        if _keep_locked(key, job) is not None:
            return None
    _start(_run_plex, job, app, ip, None)
    return job.id


def read_if_owed(app: FastAPI, actor: str, ip: str, *, followed: bool = False) -> _Job | None:
    """Start the reading of Plex that setup, now finished, still owes, once TMDB is connected:
    at a start, as a restart cuts one short, and when the token is saved. Only the database is
    read here; the reading is a job of its own, which every admin sees as theirs. A move that
    waits to be applied is left to wait. The job, or None where none started."""
    if engine_mode() == "off":
        return None
    from mediaman.domain.setup import state

    conn = get_db()
    progress = read_progress(conn)
    if not progress["finished"] or "tmdb" in progress["missing"]:
        return None
    if get_string_setting(conn, SOURCE_KEY) != PENDING or not state.reading_due(conn, PENDING):
        return None
    with _jobs_lock:
        waiting = any(
            j.kind == "arr" and (j.held or j.state in ("running", "ready")) for j in _jobs.values()
        )
        if waiting or _busy_now():
            return None
    job_id = start_reading(app, actor, None, ip, followed=followed)
    return None if job_id is None else _find(_session(None), actor, job_id)


#: How long mediaman waits before each further reading of its own, where one failed (after a
#: host restarts, Plex may come up later than mediaman does) or left titles owed for downloads.
_AGAIN_AFTER = (30.0, 120.0, 600.0)


def read_at_start(app: FastAPI) -> None:
    """Start the owed reading beside the start, which is not held up for it."""
    if get_string_setting(get_db(), SOURCE_KEY) != PENDING:
        return
    threading.Thread(target=_read_at_start, args=(app,), name="owed-reading", daemon=True).start()


def _read_at_start(app: FastAPI) -> None:
    _read_while_owed(app, (0.0, *_AGAIN_AFTER))


def _read_again(app: FastAPI) -> None:
    _read_while_owed(app, _AGAIN_AFTER)


def _read_while_owed(app: FastAPI, waits: tuple[float, ...]) -> None:
    """Read what is owed after each of *waits* in turn, until a reading neither fails nor
    leaves titles for downloads. What is still owed then is read at the next start."""
    try:
        for wait in waits:
            time.sleep(wait)
            job = read_if_owed(app, "mediaman", "", followed=True)
            if job is None:
                continue  # nothing may start just now
            while job.ended_at is None:
                time.sleep(1.0)
            # One a person stopped stays stopped.
            failed = job.state == "failed" and job.error != _CANCELLED
            if not (failed or _left_late(job)):
                return
    # rationale: nothing waits on this thread; the Overview still offers the reading.
    except Exception:
        logger.exception("the owed reading of Plex did not start")


def forget_readings() -> None:
    """Drop the ended readings of Plex, whose counts are of a server no longer connected."""
    with _jobs_lock:
        for key, job in list(_jobs.items()):
            if job.kind != "arr" and job.state in ("done", "failed"):
                del _jobs[key]


def bringing_in() -> bool:
    """Whether a move or a reading is at work now, anybody's, so libraries must stay as they are."""
    with _jobs_lock:
        return _busy_now()


@contextlib.contextmanager
def held_off() -> Iterator[bool]:
    """Keep every move and reading from starting while the block writes the libraries; False,
    with nothing kept off, where one is at work already."""
    global _reserved
    with _jobs_lock:
        free = not _busy_now()
        _reserved = _reserved or free
    try:
        yield free
    finally:
        if free:
            with _jobs_lock:
                _reserved = False


def start_scan(app: FastAPI, admin: str, session: str | None) -> tuple[str | None, str | None]:
    """Read what the chosen Plex libraries hold, as a job the page of *session* (the session
    token) polls: ``(id, None)``, or ``(None, code)`` where it is refused.

    One already running for that session answers for this one too. The caller has checked that
    Plex is connected and that *admin* may do this.
    """
    key = _session(session)
    job = _Job(username=admin, kind="scan")
    with _jobs_lock:
        running = _jobs.get(key)
        if (
            running is not None
            and running.username == admin
            and running.kind == "scan"
            and running.state == "running"
        ):
            running.again = True
            return running.id, None
        code = _keep_locked(key, job)
    if code is not None:
        return None, code
    _start(_run_scan, job, app.state.db_path, app.state.config.secret_key)
    return job.id, None


def _view(job: _Job) -> dict[str, object]:
    return {
        "id": job.id,
        "kind": job.kind,
        "phase": job.phase,
        "done": job.done,
        "total": job.total,
        "state": job.state,
        "summary": job.summary,
        "error": job.error,
        **({"held": True} if job.held else {}),
    }


def _session(session_token: str | None) -> str:
    return hash_token(session_token or "")


def _refused_start(
    admin: str, session_token: str | None, *, from_arr: bool = False, reading: bool = False
) -> Response | None:
    """Why *admin* may not start, apply or choose now, or None: these need a recent password
    and an unfinished setup, or for a move *from_arr* their saved settings or a move that may
    bring more, or for a *reading* of Plex that one is owed or files were not found. Only what
    really starts is counted against the hourly limit."""
    conn = get_db()
    if not has_recent_reauth(conn, session_token, admin):
        return _reauth_required()
    if (
        read_progress(conn)["finished"]
        and not (from_arr and (arr_is_configured(conn) or moves_with_more(conn)))
        and not (reading and _reading_left(conn))
    ):
        return respond_err("setup_done", status=409, message=_SETUP_DONE)
    return None


def _reading_left(conn: sqlite3.Connection) -> bool:
    """Whether Plex may still be read after setup: a reading is owed, files were left out that
    another may find, a library turned on since has not been read, or a reading brought
    nothing in."""
    from mediaman.domain.engine import adopt_plex
    from mediaman.domain.setup import adopt_run

    source = get_string_setting(conn, SOURCE_KEY)
    if source == PENDING or adopt_plex.files_not_found(conn) > 0:
        return True
    if adopt_run.unread_libraries(conn):
        return True
    return source == "plex" and not adopt_plex.holds_files(conn)


def _over_limit(admin: str) -> Response | None:
    """The refusal once *admin* is past the hourly limit, else None, counting this start."""
    if _START_LIMITER.check(admin):
        return None
    return respond_err("too_many_requests", status=429)


def _refusal(code: str) -> Response:
    if code == "busy":
        return respond_err(
            "busy", status=409, message="An import is already running. Wait for it to finish."
        )
    return respond_err("too_many_requests", status=429)


def _expired() -> Response:
    return respond_err("expired", status=404, message=_EXPIRED["message"])


class _Arr(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Annotated[str, Field(min_length=1, max_length=512)]
    key: Annotated[SecretStr, Field(min_length=1, max_length=256)]


class _ArrBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sonarr: _Arr | None = None
    radarr: _Arr | None = None
    # The addresses and keys this install has saved, which never leave the server.
    saved: bool = False
    # One ARR=MEDIAMAN pair a line, for apps that see the library under other folders.
    root_map: Annotated[str, Field(max_length=4096)] = ""


class _MapBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Empty to try again with the folders as they are.
    root_map: Annotated[str, Field(max_length=4096)]


class _Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plex_library: Annotated[str, Field(max_length=64)]
    kind: Annotated[str, Field(max_length=16)]
    folder: Annotated[str, Field(max_length=4096)]


class _PlexBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # None: the folders the libraries have.
    choices: Annotated[list[_Choice], Field(max_length=100)] | None = None


@router.get("/api/setup/import")
def current_import(
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """This session's import, so a page opened again picks it up; ``job`` is null when none.
    ``elsewhere`` is one another sign-in has at work, for which a start here is refused."""
    if not _POLL_LIMITER.check(admin):
        return respond_err("too_many_requests", status=429)
    session = _session(session_token)
    job = _find(session, admin)
    with _jobs_lock:
        elsewhere = next(
            (
                {"kind": j.kind, "state": j.state}
                for k, j in _jobs.items()
                if k not in (session, _session(None)) and _in_the_way(j)
            ),
            None,
        )
    return respond_ok({"job": None if job is None else _view(job), "elsewhere": elsewhere})


def _saved_arrs(
    conn: sqlite3.Connection, secret_key: str
) -> tuple[tuple[ArrTarget | None, ArrTarget | None], Response | None]:
    """The apps whose address and key are saved, or why they cannot be used."""
    from mediaman.domain.engine.migrate.service import ArrTarget

    found: list[ArrTarget | None] = [None, None]
    for app in arr_move.saved_apps(conn):
        url = get_string_setting(conn, f"{app}_url").strip()
        key = get_string_setting(conn, f"{app}_api_key", secret_key=secret_key).strip()
        if not key:
            return (None, None), respond_err(
                "none_saved",
                status=409,
                message=f"{app.capitalize()}'s saved key can no longer be read. Type it in again.",
            )
        found[app == "radarr"] = ArrTarget(url, key)
    if found == [None, None]:
        return (None, None), respond_err(
            "none_saved", status=409, message="No address and key of Sonarr or Radarr are saved."
        )
    return (found[0], found[1]), None


def _typed_map(text: str) -> RootMap | Response:
    """The folders typed, one ARR=MEDIAMAN pair a line, or the refusal."""
    from mediaman.domain.engine.migrate.reroot import RootMapRefused, parse_root_map

    try:
        return parse_root_map(line for line in text.splitlines() if line.strip())
    except RootMapRefused as exc:
        return respond_err("bad_root_map", message=str(exc))


@router.post("/api/setup/import/arr/dry-run")
def start_arr_import(
    request: Request,
    body: _ArrBody,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Read Sonarr, Radarr or both and try the move on a copy; the page polls ``id``."""
    refused = _refused_start(admin, session_token, from_arr=True)
    if refused is not None:
        return refused
    from mediaman.domain.engine.migrate.service import ArrTarget, validate_arr_url

    if body.saved:
        (sonarr, radarr), refused = _saved_arrs(get_db(), request.app.state.config.secret_key)
        if refused is not None:
            return refused
    else:
        sonarr, radarr = (
            None if given is None else ArrTarget(given.url, given.key.get_secret_value())
            for given in (body.sonarr, body.radarr)
        )
    if sonarr is None and radarr is None:
        return respond_err("no_app", message="Give Sonarr, Radarr or both.")
    for label, target in (("Sonarr", sonarr), ("Radarr", radarr)):
        why = None if target is None else validate_arr_url(target.url)
        if why is not None:
            return respond_err("bad_url", message=f"{label}: {why}", app=label.lower())
    root_map = _typed_map(body.root_map)
    if isinstance(root_map, Response):
        return root_map
    job = _Job(username=admin, kind="arr", targets=(sonarr, radarr), root_map=root_map)
    code = _keep(_session(session_token), job)
    if code is not None:
        job.targets = None
        return _refusal(code)
    _start(_run_arr, job, request.app.state.db_path, request.app.state.config.secret_key)
    return respond_ok({"id": job.id}, status=202)


@router.post("/api/setup/import/{job_id}/map")
def map_folders(
    job_id: str,
    body: _MapBody,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Try a move again with these folders too, on the keys it still holds, whether it waits
    or a disk stopped it: a pair given before stays unless it is given again. The same job then
    reports ``running``, and ``ready`` once more, with ``error`` where the library refused the
    folders."""
    refused = _refused_start(admin, session_token, from_arr=True)
    if refused is not None:
        return refused
    pairs = _typed_map(body.root_map)
    if isinstance(pairs, Response):
        return pairs
    return _go_on(_find(_session(session_token), admin, job_id[:64]), admin, "running", pairs)


@router.post("/api/setup/import/plex")
def start_plex_adoption(
    request: Request,
    body: _PlexBody,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Bring in the titles of the chosen libraries, from the folders they have or those of
    ``choices``; the page polls ``id``.

    A choice the engine's settings would refuse ends the job as ``bad_choice``, in its words.
    """
    refused = _refused_start(admin, session_token, reading=True)
    if refused is not None:
        return refused
    secret_key = request.app.state.config.secret_key
    # Plex is asked in the job alone: one that never answers must not hold the request.
    if plex_connector(get_db(), secret_key) is None:
        return respond_err("no_plex", status=409, message=_NO_PLEX["message"])
    job = _Job(username=admin, kind="plex")
    code = _keep(_session(session_token), job)
    if code is not None:
        return _refusal(code)
    choices = None
    if body.choices is not None:
        choices = [choice.model_dump() for choice in body.choices]
    _start(_run_plex, job, request.app, get_client_ip(request), choices)
    return respond_ok({"id": job.id}, status=202)


@router.post("/api/setup/import/plex/scan")
def start_plex_scan(
    request: Request,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Read the chosen Plex libraries so their folders can be suggested; the page polls ``id``,
    whose summary holds ``libraries`` once done. Asked again while it runs, it answers the same
    job."""
    refused = _refused_start(admin, session_token, reading=True)
    if refused is not None:
        return refused
    secret_key = request.app.state.config.secret_key
    if plex_connector(get_db(), secret_key) is None:
        return respond_err("no_plex", status=409, message=_NO_PLEX["message"])
    job_id, code = start_scan(request.app, admin, session_token)
    if code is not None:
        return _refusal(code)
    return respond_ok({"id": job_id}, status=202)


@router.get("/api/setup/import/{job_id}")
def poll_import(
    job_id: str,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """How the import is going. An unknown id, or another session's, is ``expired``."""
    if not _POLL_LIMITER.check(admin):
        return respond_err("too_many_requests", status=429)
    job = _find(_session(session_token), admin, job_id[:64])
    return _expired() if job is None else respond_ok(_view(job))


@router.post("/api/setup/import/{job_id}/apply")
def apply_import(
    job_id: str,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Do for real what the dry run tried; the same job then reports ``applying``."""
    # Only a move from the apps ever waits to be applied.
    refused = _refused_start(admin, session_token, from_arr=True)
    if refused is not None:
        return refused
    return _go_on(_find(_session(session_token), admin, job_id[:64]), admin, "applying")


def _go_on(
    job: _Job | None,
    admin: str,
    state: Literal["running", "applying"],
    pairs: RootMap | None = None,
) -> Response:
    """Send a waiting move on: to be applied, or tried again with *pairs* added to its folders,
    as a held one may be too."""
    if job is None:
        return _expired()
    with _jobs_lock:
        if _busy_now():
            return _refusal("busy")
        with job.lock:
            held = job.held and state == "running"
            if not (job.state == "ready" or held) or job.stop:
                return _expired()
            over = _over_limit(admin)
            if over is not None:
                return over
            if pairs is not None:
                whole = {**dict(job.root_map), **dict(pairs)}
                job.root_map = sorted(whole.items(), key=lambda pair: len(pair[0]), reverse=True)
            job.error, job.held = None, False
            job.state, job.phase, job.done, job.total = state, "", 0, 0
            job.go.set()
    return respond_ok({"id": job.id}, status=202)


@router.post("/api/setup/import/{job_id}/cancel")
def cancel_import(
    job_id: str,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Ask the import to stop: a waiting one lets go of its keys now, a running one at its next
    step (a Plex adoption at its next title or library), keeping what it committed. It is not
    rate-limited: it only ever stops this session's own job."""
    job = _find(_session(session_token), admin, job_id[:64])
    if job is None:
        return _expired()
    job.ask_to_stop()
    return Response(status_code=204)
