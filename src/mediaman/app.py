"""FastAPI application factory and startup lifecycle.

This module owns the FastAPI-facing surface of startup:

- create_app — assembles the ``FastAPI`` instance, registers
  middleware, mounts static files, and wires all routers.
- lifespan — orchestrates startup and shutdown in the correct
  order (DB → crypto canary → scheduler → reconciliation).

The bootstrap helpers themselves live under mediaman.bootstrap:

- mediaman.bootstrap.db — DB open, migrations, ``app.state``.
- mediaman.platform.crypto.canary — AES canary + legacy-ciphertext sweep.
- mediaman.bootstrap.scan_jobs — scheduler start/stop.
- mediaman.bootstrap.data_dir — data-dir writability probe.
- mediaman.bootstrap.engine — the download engine, when its gate is not off.
- mediaman.bootstrap.tls — the OpenSSL version outbound TLS runs on.
"""

from __future__ import annotations

import asyncio
import functools
import gzip
import hashlib
import logging
import os
import queue
import signal
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from types import FrameType
from typing import Any, NamedTuple

import anyio
import anyio.to_thread
import brotli
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import NotModifiedResponse
from starlette.types import Scope

from mediaman.bootstrap import stall_watch
from mediaman.bootstrap.data_dir import DataDirNotWritableError
from mediaman.bootstrap.db import bootstrap_db
from mediaman.bootstrap.engine import STOP_SECONDS, start_engine
from mediaman.bootstrap.scan_jobs import bootstrap_scheduling, shutdown_scheduling
from mediaman.bootstrap.tls import log_openssl_version
from mediaman.config import ConfigError, load_config
from mediaman.domain.ai.models import catalogue
from mediaman.domain.ai.options import OPTIONS as AI_OPTIONS
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.setup import guard as setup_guard
from mediaman.platform.crypto.canary import bootstrap_crypto
from mediaman.platform.db.connection import SchemaTooOldError
from mediaman.platform.db.engine_schema import EngineSchemaChangedError
from mediaman.shared.scrub_filter import install_root_filter
from mediaman.shared.time import now_utc
from mediaman.web.bundles import build_bundles, minify, preload_link
from mediaman.web.encoding import best_coding
from mediaman.web.mcp.server import mount as mount_mcp
from mediaman.web.mcp.server import start as start_mcp

logger = logging.getLogger(__name__)

# How often idle Watch streams are looked for; a stream is stopped after three idle minutes.
_STREAM_REAP_INTERVAL_SECONDS = 30.0
_HOVER_REAP_INTERVAL_SECONDS = 5.0
_HOVER_STOP_WAIT_SECONDS = 0.5
_CAST_SAVE_BUDGET_SECONDS = 2.0
_REAPER_STOP_SECONDS = 2.0
# One deadline for the engine and MCP stops together. With uvicorn's drain and the reaper's
# stop before it, the whole shutdown stays inside 8 s of the 10 s Docker allows.
_PARTS_STOP_SECONDS = STOP_SECONDS
SYNC_REQUEST_THREADS = 40
# The liveness probe's own, so that it never waits behind a route.
_PROBE_THREAD = anyio.CapacityLimiter(1)

_STATIC_DIR = Path(__file__).parent / "web" / "static"

# A file at its own version's URL never changes.
_KEPT = "public, max-age=31536000, immutable"


class _StaticVersion(NamedTuple):
    """The digests of the static files, and what they were read from."""

    digest: str
    """Of them all together."""
    read_at: float
    files: dict[str, tuple[int, int]]
    """Each file's real path, with its size and mtime in nanoseconds."""
    assets: dict[str, str]
    """Each file's and bundle's own, by its path under /static."""


def _static_version(static_dir: Path, bundles: dict[str, bytes] | None = None) -> _StaticVersion:
    """A short digest of each file under *static_dir* and each bundle, so a changed asset gets a new URL.

    A bundle is hashed as it was joined, so a change to which files it holds, or their order,
    gets it a new URL too.
    """
    read_at = time.time()
    digest = hashlib.sha256()
    files = {}
    assets = {}

    def add(name: str, body: bytes) -> None:
        digest.update(name.encode())
        digest.update(body)
        assets[name] = hashlib.sha256(body).hexdigest()[:12]

    for path in sorted(p for p in static_dir.rglob("*") if p.is_file()):
        stat_result = path.stat()
        files[os.path.realpath(path)] = (stat_result.st_size, stat_result.st_mtime_ns)
        add(path.relative_to(static_dir).as_posix(), path.read_bytes())
    for name, body in sorted((bundles or {}).items()):
        add(name, body)
    return _StaticVersion(digest.hexdigest()[:12], read_at, files, assets)


@functools.cache
def _encoded(body: bytes) -> dict[str | None, tuple[bytes, str]]:
    """*body* as each coding sends it, by coding (None for as it is), each with its own ETag.

    A cache never mixes two codings, as their tags differ. Brotli's quality 9 costs a
    twentieth of 11's time at startup for 7% more bytes. Cached, since every app made in
    one process serves the same bundles.
    """
    tag = hashlib.sha256(body).hexdigest()[:32]
    return {
        None: (body, f'"{tag}"'),
        "gzip": (gzip.compress(body, 9, mtime=0), f'"{tag}-gzip"'),
        "br": (brotli.compress(body, quality=9), f'"{tag}-br"'),
    }


#: A file larger than one chunk is streamed, which the compress middleware leaves as it is.
_STREAMED_BYTES = 64 * 1024


def _streamed_text(directory: str | os.PathLike[str] | None) -> dict[str, tuple[int, int, bytes]]:
    """Each script and sheet under *directory* too big to go in one chunk, by real path.

    Each with its size and mtime in nanoseconds, to tell it from a later edit, and its text.
    """
    found: dict[str, tuple[int, int, bytes]] = {}
    for path in Path(directory).rglob("*") if directory else ():
        if path.suffix in (".js", ".css") and path.is_file():
            stat_result = path.stat()
            if stat_result.st_size > _STREAMED_BYTES:
                found[os.path.realpath(path)] = (
                    stat_result.st_size,
                    stat_result.st_mtime_ns,
                    path.read_bytes(),
                )
    return found


class _RevalidatedStaticFiles(StaticFiles):
    """Serve /static with ``no-cache``, or kept for good at its own ``?v=``, on the 200 and the 304.

    A link from before an update can carry an old digest; for it a browser must
    check the ETag on every load, which costs a 304 for an unchanged file. Without
    a *version* every request is checked. *bundles* are served from memory at
    their path, such as ``bundle/site.css``, and so is a large script or sheet,
    compressed at startup.
    """

    def __init__(
        self,
        *,
        version: _StaticVersion | None = None,
        bundles: dict[str, bytes] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._version = version
        self._bundles = {path: _encoded(body) for path, body in (bundles or {}).items()}
        self._streamed = {
            path: (size, mtime_ns, _encoded(body))
            for path, (size, mtime_ns, body) in _streamed_text(self.directory).items()
        }

    async def get_response(self, path: str, scope: Scope) -> Response:
        bundle = self._bundles.get(path)
        if bundle is None:
            return await super().get_response(path, scope)
        if scope["method"] not in ("GET", "HEAD"):
            raise HTTPException(status_code=405)
        coding = best_coding(Headers(scope=scope).get("accept-encoding", ""))
        body, etag = bundle[coding]
        # Joined at startup, as its digest was read, so the digest names it for good.
        current = self._asks_for(path, scope)
        headers = {
            "ETag": etag,
            "Cache-Control": _KEPT if current else "no-cache",
            "Vary": "Accept-Encoding",
        }
        if etag in Headers(scope=scope).get("if-none-match", ""):
            return Response(status_code=304, headers=headers)
        if coding:
            headers["Content-Encoding"] = coding
        media_type = "text/css" if path.endswith(".css") else "text/javascript"
        return Response(body, media_type=f"{media_type}; charset=utf-8", headers=headers)

    def _asks_for(self, path: str, scope: Scope) -> bool:
        """Whether *scope* asks for *path* at the digest it had at startup."""
        digest = self._version.assets.get(path) if self._version else None
        return digest is not None and scope.get("query_string", b"") == f"v={digest}".encode()

    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        response = self._compressed_file(full_path, stat_result, scope)
        if response is None:
            response = super().file_response(full_path, stat_result, scope, status_code)
        version = self._version
        # The digest was read at startup; a file changed on disk since is not what it names.
        # The time tells a change made in the same tick of the file's clock as the read.
        current = (
            version is not None
            and self._asks_for(self.get_path(scope).replace(os.sep, "/"), scope)
            and stat_result.st_mtime <= version.read_at
            and version.files.get(os.fspath(full_path))
            == (stat_result.st_size, stat_result.st_mtime_ns)
        )
        response.headers["Cache-Control"] = _KEPT if current else "no-cache"
        return response

    def _compressed_file(
        self, full_path: str | os.PathLike[str], stat_result: os.stat_result, scope: Scope
    ) -> Response | None:
        """A large script or sheet as compressed at startup, or None to send the file as it is.

        A range is of the plain file, and a file changed since startup is read afresh.
        """
        streamed = self._streamed.get(os.fspath(full_path))
        if streamed is None or streamed[:2] != (stat_result.st_size, stat_result.st_mtime_ns):
            return None
        request = Headers(scope=scope)
        coding = None if "range" in request else best_coding(request.get("accept-encoding", ""))
        if coding is None:
            response = super().file_response(full_path, stat_result, scope)
            response.headers["Vary"] = "Accept-Encoding"
            return response
        body, etag = streamed[2][coding]
        headers = {"ETag": etag, "Vary": "Accept-Encoding"}
        if self.is_not_modified(Headers(headers), request):
            return NotModifiedResponse(Headers(headers))
        headers["Content-Encoding"] = coding
        media_type = "text/css" if os.fspath(full_path).endswith(".css") else "text/javascript"
        return Response(body, media_type=f"{media_type}; charset=utf-8", headers=headers)


_TEMPLATE_DIR = Path(__file__).parent / "web" / "templates"


class _Templates(Jinja2Templates):
    """Pages that name their first stylesheet and script in a ``Link`` header too.

    A proxy can send it as an Early Hint, so the browser fetches them while the page is made.
    """

    def TemplateResponse(self, *args: Any, **kwargs: Any) -> Response:  # type: ignore[override]
        response = super().TemplateResponse(*args, **kwargs)
        link = preload_link(bytes(response.body))
        if link:
            response.headers["Link"] = link
        return response


# How long the start's reconcile waits for the engine, which starts beside it.
_ENGINE_WAIT_SECONDS = 300


def _wait_for_engine() -> None:
    """Wait while the engine is on and not running yet: it must forget a deleted title
    before the delete is booked."""
    for _ in range(_ENGINE_WAIT_SECONDS):
        if engine_mode() != "on":
            return
        try:
            current.engine()
        except EngineUnavailable:
            time.sleep(1)
        else:
            return


def _reconcile_delete_intents_in_background(started_before: str, secret_key: str = "") -> None:
    """Close delete intents stranded by a crash, on a connection owned by this thread.

    Only intents started before *started_before* (this process's start) are
    touched; later ones belong to deletes still in flight. An intent is
    booked deleted only when the item's files are seen gone.
    """
    # rationale: runs on a daemon thread; an exception here must be logged,
    # never allowed to propagate out of the thread.
    try:
        from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
        from mediaman.platform.db import close_db, get_db
        from mediaman.web.repository.delete_intents import (
            build_verify_gone,
            reconcile_pending_delete_intents,
        )

        conn = get_db()
        try:
            if conn.execute("SELECT 1 FROM delete_intents WHERE completed_at IS NULL").fetchone():
                _wait_for_engine()
            try:
                delete_roots = read_delete_allowed_roots_setting(conn)
            except Exception:
                # Without roots the reconcile only skips the on-disk check; it
                # must still close the intents it can.
                logger.exception("could not read delete roots; reconciling without them")
                delete_roots = []
            reconciled = reconcile_pending_delete_intents(
                conn,
                verify_gone=build_verify_gone(conn),
                started_before=started_before,
                delete_roots=delete_roots,
                secret_key=secret_key,
            )
        finally:
            close_db()
        if reconciled:
            logger.info("Reconciled %d pending delete intent(s) at startup", reconciled)
    except Exception:
        logger.exception("delete-intent reconciliation failed at startup")


def _run_startup_reconciliation(app: FastAPI) -> None:
    """Reconcile state stranded by a crash on a previous run.

    Idempotent, best-effort steps, run after the scheduler has started:

    1. With setup finished, the episodes an import left out are wanted again. Then a reading of
       Plex that setup still owes, on a thread of its own.
    2. In-flight manual delete operations that crashed between removing
       the files and the local DB cleanup (started on a background
       thread).
    3. ``download_notifications`` rows stranded at ``notified=2`` by a
       crashed worker.
    4. ``user_ai_runs`` rows a previous process left open.

    No failure aborts startup — the web UI must still come up so an
    operator can investigate.
    """
    # A reading of Plex that setup owes, cut short by the restart, goes on as a job of its own.
    try:
        from mediaman.web.routes import setup_import

        # Here, not in a thread: it is done before the engine first decides what to look for.
        setup_import.look_again_if_no_import_can_follow(app.state.db)
        setup_import.read_at_start(app)
    # rationale: startup must not fail for it; the Overview still offers the reading.
    except Exception:
        logger.exception("the owed reading of Plex did not start")

    # Runs off the startup path: looking for an item's files on a sleeping
    # disk can be slow and must not hold up the web UI.
    threading.Thread(
        target=_reconcile_delete_intents_in_background,
        args=(now_utc().isoformat(),),
        kwargs={"secret_key": app.state.config.secret_key},
        name="delete-intent-reconcile",
        daemon=True,
    ).start()

    # Reconcile download_notifications rows stranded at notified=2 by a
    # crashed worker.
    try:
        from mediaman.domain.downloads.notifications import (
            reconcile_stranded_notifications,
        )

        reset = reconcile_stranded_notifications(app.state.db)
        if reset:
            logger.info("Reconciled %d stranded download notification(s) at startup", reset)
    # rationale: best-effort reconciliation;
    # don't block startup if the DB query path is briefly unhappy.
    except Exception:
        logger.exception("download-notification reconciliation failed at startup; continuing")

    # An AI search run left open holds the person's place until it is stale: no call of it is left.
    try:
        from mediaman.web.repository.search_assist import close_open_runs

        closed = close_open_runs(app.state.db, now_utc())
        if closed:
            logger.info("Closed %s AI search run(s) left open at startup", closed)
    # rationale: best-effort reconciliation, as above.
    except Exception:
        logger.exception("AI search run reconciliation failed at startup; continuing")


def _start_watch_streams(secret_key: str) -> Callable[[], None]:
    """Create the Watch stream manager, tidy Plex sessions left by an earlier run, start the reaper.

    The tidy also puts back the selections of tracks an earlier run left on Plex. It runs on its own thread so a Plex that is down never holds up startup. Returns
    the function that saves the places of what plays on TVs, stops the reaper and then every
    live stream. When told to end, it also frees the download-ready emails claimed and not
    yet sent, since a kill may come before the lifespan's end does.
    """
    from mediaman.domain.downloads import _notification_claims
    from mediaman.domain.downloads._notification_claims import release_claims_on_shutdown
    from mediaman.domain.library.metadata.plex_hover import init_hover_streams
    from mediaman.domain.library.metadata.plex_level import find_leveller
    from mediaman.domain.library.metadata.plex_stream import init_stream_manager
    from mediaman.platform.db import close_db, get_db
    from mediaman.platform.http import allowed_outbound_hosts
    from mediaman.web.routes import tv
    from mediaman.web.routes.watch.pages import read_plex_credentials
    from mediaman.web.routes.watch.stream_api import save_tv_place

    manager = init_stream_manager(
        lambda: read_plex_credentials(get_db(), secret_key),
        allowed_hosts=lambda: allowed_outbound_hosts(get_db()),
        db=get_db,
        leveller=find_leveller(),
        place_saver=save_tv_place,
    )

    def tidy() -> int:
        manager.put_back_held()
        return manager.tidy_orphans()

    threading.Thread(
        target=_tidy_stream_orphans,
        args=(tidy,),
        name="watch-stream-tidy",
        daemon=True,
    ).start()

    def reap() -> int:
        from mediaman.web.repository import language_copies

        stopped = manager.reap()
        language_copies.prune(get_db())
        return stopped

    stop_reaper = _start_stream_reaper(reap, _STREAM_REAP_INTERVAL_SECONDS)
    hovers = init_hover_streams(manager)
    # A timer of its own: a round of the streams' reaper can run long.
    stop_hover_reaper = _start_stream_reaper(hovers.reap, _HOVER_REAP_INTERVAL_SECONDS)

    _notification_claims._ending.clear()

    def save_cast_places() -> None:
        try:
            manager.save_places()
        finally:
            close_db()

    def told_to_end() -> None:
        try:
            try:
                tv.save_places()
            finally:
                # A busy database must not use up the grace the stop gives the process.
                saving = threading.Thread(target=save_cast_places, name="cast-places", daemon=True)
                saving.start()
                saving.join(_CAST_SAVE_BUDGET_SECONDS)
        finally:
            try:
                release_claims_on_shutdown(get_db())
            finally:
                close_db()

    stop_listening = _when_told_to_end(told_to_end)

    def shutdown() -> None:
        stop_listening()
        tv.save_places()
        stop_reaper()
        stop_hover_reaper()
        hovers.close()
        manager.stop_all()
        hovers.wait(_HOVER_STOP_WAIT_SECONDS)

    return shutdown


def _when_told_to_end(act: Callable[[], None]) -> Callable[[], None]:
    """Call *act* on a thread of its own once the process is told to end; return what undoes this.

    uvicorn runs the lifespan's end only after the last open response, which may be a long one,
    and the process may be killed before.
    """
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    # True to act. Its put, unlike an event's set, may interrupt itself.
    told: queue.SimpleQueue[bool] = queue.SimpleQueue()
    before = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}

    def wait() -> None:
        if told.get():
            act()

    def hear(number: int, frame: FrameType | None) -> None:
        # Nothing more: it may have interrupted whatever holds a lock.
        told.put(True)
        was = before[signal.Signals(number)]
        if callable(was):
            was(number, frame)

    heard = [number for number, was in before.items() if callable(was)]
    threading.Thread(target=wait, name="told-to-end", daemon=True).start()
    for number in heard:
        signal.signal(number, hear)

    def undo() -> None:
        for number in heard:
            if signal.getsignal(number) is hear:
                signal.signal(number, before[number])
        told.put(False)

    return undo


def _tidy_stream_orphans(tidy: Callable[[], int]) -> None:
    from mediaman.platform.db import close_db

    # rationale: runs on a daemon thread; an exception here must be logged,
    # never allowed to propagate out of the thread.
    try:
        stopped = tidy()
        if stopped:
            logger.info("Stopped %d Plex stream(s) left by an earlier run", stopped)
    except Exception:
        logger.exception("could not tidy Plex streams at startup")
    finally:
        close_db()


def _start_stream_reaper(reap: Callable[[], int], interval: float) -> Callable[[], None]:
    """Call *reap* every *interval* seconds on a daemon thread; return the function that stops it."""
    from mediaman.platform.db import close_db

    stop = threading.Event()

    def run() -> None:
        try:
            while not stop.wait(interval):
                # rationale: one failed round must not end the reaper.
                try:
                    reap()
                except Exception:
                    logger.exception("watch stream reaper failed; trying again next round")
        finally:
            close_db()

    thread = threading.Thread(target=run, name="watch-stream-reaper", daemon=True)
    thread.start()

    def shutdown() -> None:
        stop.set()
        # A round may be waiting on Plex; the thread is a daemon, so do not wait long.
        thread.join(timeout=_REAPER_STOP_SECONDS)

    return shutdown


def _no_stop() -> None:
    return None


async def _stop_parts(stop_engine: Callable[[], None], mcp_stack: AsyncExitStack | None) -> None:
    """Stop the engine and close MCP at the same time, both within one deadline.

    The engine stop blocks, so it runs on a daemon thread of its own; a stop still running at
    the deadline is left to end with the process.
    """
    done = threading.Event()

    def stop() -> None:
        try:
            stop_engine()
        # rationale: a failing engine stop must not skip the rest of the shutdown.
        except Exception:
            logger.exception("the engine failed to stop")
        finally:
            done.set()

    ends = time.monotonic() + _PARTS_STOP_SECONDS
    threading.Thread(target=stop, name="engine-shutdown", daemon=True).start()
    if mcp_stack is not None:
        try:
            with anyio.move_on_after(_PARTS_STOP_SECONDS):
                await mcp_stack.aclose()
        except Exception:  # rationale: a failing MCP stop must not skip the rest of the shutdown
            logger.exception("MCP session manager failed to stop")
    # A thread of its own for the wait too, so the loop stays free to run MCP's last tasks.
    await anyio.to_thread.run_sync(done.wait, max(0.0, ends - time.monotonic()))


def _shutdown(app: FastAPI, scheduler_started: bool) -> None:
    """Tear down in reverse dependency order: scheduler, then DB.

    The scheduler is stopped first (only if it actually started) so no
    background job is mid-flight against a connection that ``close()``
    is about to invalidate. Download-ready emails claimed and not yet sent
    are then freed for the next start.
    """
    from mediaman.domain.downloads._notification_claims import release_claims_on_shutdown

    if scheduler_started:
        shutdown_scheduling()

    release_claims_on_shutdown(app.state.db)
    app.state.db.close()
    logger.info("Mediaman shutting down")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup and shutdown lifecycle.

    Orchestrates the bootstrap steps in dependency order:

    1. OpenSSL version — logged once; a warning if outbound TLS cannot
       use post-quantum key exchange. Never fatal.
    2. DB — every step after it needs an open connection.
    3. Crypto canary — must run before the scheduler so a key mismatch
       refuses to spawn background jobs that would silently fail.
    4. Scheduling — opt-in; failures here are logged but do NOT take
       the web UI down.
    5. Startup reconciliation — best-effort sweeps of crash-stranded
       state, after the scheduler is up.
    6. Engine — started on its own thread unless ``MEDIAMAN_ENGINE`` is
       off; at shutdown it is stopped after the reaper, within a few seconds.
    7. Watch streams — the stream manager and its reaper. At shutdown the
       places of what plays on TVs are saved first, then the reaper is stopped.
    8. MCP — its session manager runs last and stops after the reaper has saved TV
       places, within a few seconds; if it cannot start, only ``/mcp`` is off.

    Fatal startup errors are converted into a single clean log line
    followed by ``sys.exit(1)`` rather than allowed to surface as an
    ASGI traceback. The traceback path buries the actionable line under
    fifteen frames of uvicorn/FastAPI internals; the single-line path
    fits in an orchestrator's restart-loop log without truncation.
    """
    try:
        config = load_config()
    except ConfigError as exc:
        logger.critical("Configuration error at startup: %s", exc)
        sys.exit(1)

    log_openssl_version()
    # A household never needs the default 40 sync requests at once; each thread costs memory.
    anyio.to_thread.current_default_thread_limiter().total_tokens = SYNC_REQUEST_THREADS

    try:
        bootstrap_db(app, config)
    except DataDirNotWritableError as exc:
        logger.critical("%s", exc)
        sys.exit(1)
    except (SchemaTooOldError, EngineSchemaChangedError) as exc:
        logger.critical("Database bootstrap failed at startup: %s", exc)
        sys.exit(1)
    # rationale: any further bootstrap failure
    # must abort process; we cannot serve traffic without a DB.
    except Exception as exc:
        logger.critical("Database bootstrap failed at startup: %s", exc, exc_info=True)
        sys.exit(1)

    if not setup_guard.has_users(app.state.db):
        setup_guard.open_window(config.port)

    try:
        bootstrap_crypto(app, config)
    # rationale: crypto absence means we cannot
    # decrypt secrets or sign tokens; abort process rather than serve broken
    # responses. bootstrap_crypto itself swallows recoverable errors.
    except Exception as exc:  # pragma: no cover — bootstrap_crypto already swallows
        logger.critical("Crypto bootstrap failed at startup: %s", exc, exc_info=True)
        sys.exit(1)

    scheduler_started = bootstrap_scheduling(app, config)

    _run_startup_reconciliation(app)

    stop_engine = start_engine(app, config)

    stop_stream_reaper: Callable[[], None] = _no_stop
    stop_stall_watch: Callable[[], None] = _no_stop
    mcp_stack = None
    try:
        stop_stall_watch = stall_watch.start(asyncio.get_running_loop())
        stop_stream_reaper = _start_watch_streams(config.secret_key)

        mcp_stack = await start_mcp(app)

        logger.info("Mediaman started on port %s", config.port)
        yield
    finally:
        # The reaper saves TV places, so it stops first; the engine and MCP then stop together
        # within one deadline, so neither can hold the rest of the shutdown. A startup step that failed ends here too,
        # so the engine it started never runs on.
        try:
            stop_stream_reaper()
        # rationale: a failing reaper stop must not skip the engine's or the database's.
        except Exception:
            logger.exception("the Watch stream reaper failed to stop")
        await _stop_parts(stop_engine, mcp_stack)
        stop_stall_watch()
        _shutdown(app, scheduler_started)


def _register_routers(app: FastAPI) -> None:
    """Mount every route module's router on *app*.

    The router imports are deferred into this function body (rather than
    placed at module top) so importing mediaman.app does
    not transitively import every route module and its dependencies —
    keeps import cost low.
    """
    from mediaman.web.routes.account import router as account_router
    from mediaman.web.routes.account_connections import router as account_connections_router
    from mediaman.web.routes.activity import router as activity_router
    from mediaman.web.routes.auth import router as auth_router
    from mediaman.web.routes.avatars import router as avatars_router
    from mediaman.web.routes.cast import router as cast_router
    from mediaman.web.routes.dashboard import router as dashboard_router
    from mediaman.web.routes.download import router as download_router
    from mediaman.web.routes.downloads import router as downloads_router
    from mediaman.web.routes.downloads_act import router as downloads_act_router
    from mediaman.web.routes.downloads_copies import router as downloads_copies_router
    from mediaman.web.routes.downloads_strip import router as downloads_strip_router
    from mediaman.web.routes.force_password_change import router as force_pw_router
    from mediaman.web.routes.history import router as history_router
    from mediaman.web.routes.keep import router as keep_router
    from mediaman.web.routes.kept import router as kept_router
    from mediaman.web.routes.library import router as library_router
    from mediaman.web.routes.library_api import router as library_api_router
    from mediaman.web.routes.newsletter import router as newsletter_router
    from mediaman.web.routes.oauth import router as oauth_router
    from mediaman.web.routes.oauth_consent import router as oauth_consent_router
    from mediaman.web.routes.plex_link import router as plex_link_router
    from mediaman.web.routes.poster import router as poster_router
    from mediaman.web.routes.ratings import router as ratings_router
    from mediaman.web.routes.recommended import router as recommended_router
    from mediaman.web.routes.scan import router as scan_router
    from mediaman.web.routes.search import router as search_router
    from mediaman.web.routes.search.assist import router as search_assist_router
    from mediaman.web.routes.seen import router as seen_router
    from mediaman.web.routes.settings import router as settings_router
    from mediaman.web.routes.setup import router as setup_router
    from mediaman.web.routes.setup_plex import router as setup_plex_router
    from mediaman.web.routes.taste import router as taste_router
    from mediaman.web.routes.tv import images as tv_images_router
    from mediaman.web.routes.tv import router as tv_router
    from mediaman.web.routes.tv_app import router as tv_app_router
    from mediaman.web.routes.tv_page import router as tv_page_router
    from mediaman.web.routes.users import router as users_router
    from mediaman.web.routes.watch.another_copy_api import router as watch_another_copy_api_router
    from mediaman.web.routes.watch.asked_api import router as watch_asked_api_router
    from mediaman.web.routes.watch.browse_api import router as watch_browse_api_router
    from mediaman.web.routes.watch.catalog_api import router as watch_catalog_api_router
    from mediaman.web.routes.watch.chapter_api import router as watch_chapter_api_router
    from mediaman.web.routes.watch.explore_api import router as watch_explore_api_router
    from mediaman.web.routes.watch.hover_api import router as watch_hover_api_router
    from mediaman.web.routes.watch.image_api import router as watch_image_api_router
    from mediaman.web.routes.watch.languages_api import router as watch_languages_api_router
    from mediaman.web.routes.watch.library_row_api import router as watch_library_row_api_router
    from mediaman.web.routes.watch.list_page import router as watch_list_page_router
    from mediaman.web.routes.watch.manage_api import router as watch_manage_api_router
    from mediaman.web.routes.watch.marks_api import router as watch_marks_api_router
    from mediaman.web.routes.watch.next_api import router as watch_next_api_router
    from mediaman.web.routes.watch.pages import router as watch_pages_router
    from mediaman.web.routes.watch.preview_api import router as watch_preview_api_router
    from mediaman.web.routes.watch.recommended_api import router as watch_recommended_api_router
    from mediaman.web.routes.watch.signed_image_api import router as signed_image_api_router
    from mediaman.web.routes.watch.stream_api import router as watch_stream_api_router
    from mediaman.web.routes.watch.title_admin import router as watch_title_admin_router
    from mediaman.web.routes.watch.title_now import router as watch_title_now_router
    from mediaman.web.routes.watch.title_preview_api import router as watch_title_preview_api_router
    from mediaman.web.routes.watch.tracks_api import router as watch_tracks_api_router

    app.include_router(auth_router)
    app.include_router(force_pw_router)
    app.include_router(dashboard_router)
    app.include_router(activity_router)
    app.include_router(download_router)
    app.include_router(downloads_router)
    app.include_router(downloads_act_router)
    app.include_router(downloads_copies_router)
    app.include_router(downloads_strip_router)
    app.include_router(history_router)
    app.include_router(keep_router)
    app.include_router(library_router)
    app.include_router(library_api_router)
    app.include_router(poster_router)
    app.include_router(kept_router)
    app.include_router(scan_router)
    app.include_router(settings_router)
    app.include_router(newsletter_router)
    app.include_router(search_router)
    app.include_router(search_assist_router)
    app.include_router(recommended_router)
    app.include_router(users_router)
    app.include_router(account_router)
    app.include_router(account_connections_router)
    app.include_router(oauth_router)
    app.include_router(oauth_consent_router)
    app.include_router(taste_router)
    app.include_router(avatars_router)
    app.include_router(plex_link_router)
    app.include_router(setup_router)
    app.include_router(setup_plex_router)
    app.include_router(watch_pages_router)
    app.include_router(watch_browse_api_router)
    app.include_router(watch_stream_api_router)
    app.include_router(watch_hover_api_router)
    app.include_router(cast_router)
    app.include_router(tv_router)
    app.include_router(tv_images_router)
    app.include_router(tv_app_router)
    app.include_router(tv_page_router)
    app.include_router(watch_preview_api_router)
    app.include_router(watch_chapter_api_router)
    app.include_router(watch_marks_api_router)
    app.include_router(ratings_router)
    app.include_router(seen_router)
    app.include_router(watch_library_row_api_router)
    app.include_router(watch_image_api_router)
    app.include_router(signed_image_api_router)
    app.include_router(watch_catalog_api_router)
    app.include_router(watch_recommended_api_router)
    app.include_router(watch_asked_api_router)
    app.include_router(watch_list_page_router)
    app.include_router(watch_explore_api_router)
    app.include_router(watch_next_api_router)
    app.include_router(watch_title_preview_api_router)
    app.include_router(watch_tracks_api_router)
    app.include_router(watch_languages_api_router)
    app.include_router(watch_another_copy_api_router)
    app.include_router(watch_title_admin_router)
    app.include_router(watch_title_now_router)
    app.include_router(watch_manage_api_router)


def _register_probes(app: FastAPI) -> None:
    """Register the ``/healthz`` and ``/readyz`` container probes on *app*.

    Both endpoints close over ``app.state`` (the readiness probe reads
    the scheduler/canary flags stashed there by the lifespan), so they
    must be defined where *app* is in scope — hence *app* is passed in
    rather than the probes living at module scope.
    """

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        """Liveness probe for the container HEALTHCHECK.

        Returns 200 with a tiny JSON body whenever the ASGI event loop
        is responsive. Deliberately no DB or Plex round-trip — those are
        failure modes the healthcheck should not conflate with the
        process being alive. Waits for no route's worker thread, so it answers
        while stream starts hold them all.
        """
        # AnyIO ends idle worker threads, and so closes their database connections, only
        # when one is asked for: without this an idle app keeps every thread of its last burst.
        await anyio.to_thread.run_sync(lambda: None, limiter=_PROBE_THREAD)
        return {"status": "ok"}

    last_reason: str | None = None

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> JSONResponse:
        """Readiness probe — ``/healthz`` says "alive", this says "alive AND configured".

        The scheduler is the most consequential background service; if
        it did not come up the deletion executor and library sync will
        never run, so the app is technically responsive but
        operationally broken. Returning 503 here gives orchestrators a
        signal they can switch their healthcheck to without confusing
        liveness and readiness.

        ``/readyz`` is UNAUTHENTICATED and reachable on the public vhost, so the
        response body must not disclose internal state. The reason a probe is
        failing — scheduler/crypto-canary up-state and the raw bootstrap exception
        text (which can carry filesystem paths and exception class names, and
        whose crypto field reveals whether MEDIAMAN_SECRET_KEY matches the canary)
        — is written to the LOGS for operators, not returned to callers. The body
        is just the bare ready/not-ready status; the 200/503 code is the signal an
        orchestrator needs.
        """
        scheduler_healthy = bool(getattr(app.state, "scheduler_healthy", False))
        canary_ok = bool(getattr(app.state, "canary_ok", False))  # fail-closed: unset → not ready
        ready = scheduler_healthy and canary_ok
        # Log on a change of reason only, so a probe polling every few seconds
        # does not flood the log while the app stays unready.
        nonlocal last_reason
        reason = (
            None
            if ready
            else "scheduler={} crypto={} error={}".format(
                "ok" if scheduler_healthy else "down",
                "ok" if canary_ok else "down",
                getattr(app.state, "scheduler_error", None),
            )
        )
        if reason != last_reason:
            if reason is None:
                logger.info("readyz ready again")
            else:
                logger.warning("readyz not_ready: %s", reason)
            last_reason = reason
        return JSONResponse(
            {"status": "ready" if ready else "not_ready"},
            status_code=200 if ready else 503,
        )


def create_app() -> FastAPI:
    # Set up the mediaman logger's scrubbing stderr handler before anything
    # logs, so the middleware warnings and startup errors go through it too.
    # Secrets (OMDB key, Plex token) are runtime-resolved from the DB after
    # bootstrap_db completes; callers register them via register_secret().
    install_root_filter()

    from mediaman.web.error_pages import refuse_text_with_no_utf8_form, register_error_pages

    app = FastAPI(
        title="Mediaman",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(refuse_text_with_no_utf8_form)],
    )

    from mediaman.web import register_security_middleware
    from mediaman.web.template_context import signed_in_avatar

    register_security_middleware(app)
    register_error_pages(app)

    version = None
    if _STATIC_DIR.is_dir():
        bundles = {path: minify(path, body) for path, body in build_bundles(_STATIC_DIR).items()}
        version = _static_version(_STATIC_DIR, bundles)
        app.mount(
            "/static",
            _RevalidatedStaticFiles(directory=str(_STATIC_DIR), version=version, bundles=bundles),
            name="static",
        )

    app.state.templates = _Templates(
        directory=str(_TEMPLATE_DIR), context_processors=[signed_in_avatar]
    )
    # Templates link assets as ``?v={{ asset_v(path) }}``; computed once, not per request.
    assets = version.assets if version else {}
    app.state.templates.env.globals["asset_v"] = lambda path: assets.get(path, "")
    # A TV's page loads itself anew when any of them changes.
    app.state.templates.env.globals["static_v"] = version.digest if version else ""
    # The models each AI provider offers, for every page that lists them.
    app.state.templates.env.globals["ai_models"] = catalogue()
    app.state.templates.env.globals["ai_options"] = AI_OPTIONS

    _register_routers(app)
    mount_mcp(app)
    _register_probes(app)

    return app
