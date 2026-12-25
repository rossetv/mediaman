"""Mediaman application entry point.

Thin CLI wrapper around mediaman.app. All application
logic — ``create_app()``, ``lifespan()``, and the bootstrap helpers —
lives in ``app`` so this module stays a slim entry point that
uvicorn and the ``mediaman`` console script target.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
import threading
from pathlib import Path
from types import TracebackType
from typing import cast

from uvicorn._types import ASGI3Application, ASGIReceiveCallable, ASGISendCallable, Scope
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from mediaman.app import create_app
from mediaman.bootstrap.validators import enforce_single_worker, sanitise_trusted_proxies
from mediaman.config import ConfigError, load_config
from mediaman.platform.db.connection import SchemaTooOldError, check_schema_version
from mediaman.platform.rate_limit.ip_resolver import SOCKET_PEER, both_spellings
from mediaman.shared.scrub_filter import install_root_filter

logger = logging.getLogger(__name__)

# Docker kills at 10 seconds, and what plays is stopped on Plex after the wait; the reaper and
# the engine and MCP stops come after this, and the three together stay inside 8 seconds.
_GRACEFUL_SHUTDOWN_SECONDS = 3

# At the default 5 ms, one busy thread made a request reading the whole library wait seconds for the GIL.
_GIL_SWITCH_INTERVAL_SECONDS = 0.0005


def cli_main() -> None:
    # A second app on the same database would close the live one's running scan.
    if sys.argv[1:]:
        print(
            "Error: mediaman takes no arguments; mediaman-create-user adds a user", file=sys.stderr
        )
        sys.exit(2)

    enforce_single_worker()

    import uvicorn

    _set_up_logging()

    try:
        config = load_config()
    except ConfigError as exc:
        # ``load_config`` is also called inside the lifespan, so the
        # error would surface there too — but if we wait, the operator
        # sees uvicorn's ASGI startup failure traceback rather than the
        # one-line config error. Catch here so the CLI exits cleanly
        # with the actionable message before uvicorn is even imported.
        print(f"Error: configuration is invalid: {exc}", file=sys.stderr)
        sys.exit(1)

    # The lifespan refuses an old database too, but Starlette turns its
    # SystemExit into a ~180-line traceback; refuse here, before uvicorn.
    try:
        check_schema_version(str(Path(config.data_dir) / "mediaman.db"))
    except SchemaTooOldError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    except sqlite3.Error:
        # Unreadable here (not writable, corrupt, a directory): let the
        # lifespan report it with its own message.
        pass

    sys.setswitchinterval(_GIL_SWITCH_INTERVAL_SECONDS)
    app = create_app()

    # If the operator has not set MEDIAMAN_BIND_HOST explicitly, defer to
    # the Docker-aware resolver so a containerised deployment binds to
    # 0.0.0.0 rather than the unreachable container loopback.
    bind_host = config.bind_host or _resolve_bind_host()
    trusted_proxies = sanitise_trusted_proxies(config.trusted_proxies)

    # Uvicorn's proxy headers machinery rewrites BOTH
    # ``request.url.scheme`` and ``request.client.host`` whenever the
    # direct peer is one it trusts. The second rewrite is a
    # rate-limit-bypass footgun, so only apply it when the
    # operator has EXPLICITLY set ``MEDIAMAN_TRUSTED_PROXIES`` to a
    # non-wildcard value (see mediaman.bootstrap.validators.sanitise_trusted_proxies).
    # Applied here rather than by uvicorn.run, so that who really connected is kept first.
    # The app logs each request itself, with its time (see RequestTimingMiddleware).
    # No route speaks WebSocket, so ws="none" keeps the websockets library from loading.
    uvicorn.run(
        behind_proxies(app, trusted_proxies) if trusted_proxies else app,
        host=bind_host,
        port=config.port,
        proxy_headers=False,
        ws="none",
        server_header=False,
        date_header=False,
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=_GRACEFUL_SHUTDOWN_SECONDS,
    )


def behind_proxies(app: object, trusted: str) -> ASGI3Application:
    """*app* behind uvicorn's proxy headers for the *trusted* peers, with the real socket peer
    kept in the scope under ``SOCKET_PEER``."""
    forwarded = ProxyHeadersMiddleware(
        cast(ASGI3Application, app), trusted_hosts=both_spellings(trusted)
    )

    async def keep_peer(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
        if scope["type"] != "lifespan":
            cast(dict[str, object], scope)[SOCKET_PEER] = scope.get("client")
        await forwarded(scope, receive, send)

    return keep_peer


def _set_up_logging() -> None:
    """Give every line the process logs its time and level, with credentials hidden.

    Called before the config is read, whose warnings are otherwise printed bare.
    """
    install_root_filter()
    # The config is read here and again as the app starts.
    logging.getLogger("mediaman.config").addFilter(_SaidOnce())
    logging.captureWarnings(True)
    sys.excepthook = _log_unhandled
    threading.excepthook = _log_unhandled_in_thread
    sys.unraisablehook = _log_unraisable


class _SaidOnce(logging.Filter):
    """Drop a line already logged."""

    def __init__(self) -> None:
        super().__init__()
        self._said: set[str] = set()

    def filter(self, record: logging.LogRecord) -> bool:
        line = record.getMessage()
        if line in self._said:
            return False
        self._said.add(line)
        return True


def _log_unhandled(
    kind: type[BaseException], error: BaseException, trace: TracebackType | None
) -> None:
    logger.critical("Unhandled error", exc_info=(kind, error, trace))


def _log_unhandled_in_thread(args: threading.ExceptHookArgs) -> None:
    # A thread that ends itself is not an error, as the default hook has it.
    if args.exc_type is SystemExit or args.exc_value is None:
        return
    name = args.thread.name if args.thread else "unknown"
    logger.error(
        "Unhandled error in thread %s",
        name,
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


def _log_unraisable(unraisable: sys.UnraisableHookArgs) -> None:
    said = unraisable.err_msg or "Exception ignored in"
    if unraisable.object is not None:
        # Made into text here: a record holding the object would keep it alive.
        try:
            about = repr(unraisable.object)
        except Exception:  # rationale: the line must be written whatever the object does
            about = "<object with no repr>"
        said = f"{said}: {about}"
    error = unraisable.exc_value
    trace = (unraisable.exc_type, error, unraisable.exc_traceback) if error else None
    logger.error("%s", said, exc_info=trace)


def _resolve_bind_host() -> str:
    """Return the host address uvicorn should bind to.

    On bare metal the default is ``127.0.0.1`` (localhost-only) so a fresh deployment is
    not accidentally exposed to the network. When running inside a
    Docker container the default becomes ``0.0.0.0`` — the container's
    own loopback is not reachable from the host port forward, and the
    Docker network already isolates the service from the outside world.
    ``MEDIAMAN_BIND_HOST``, read into the config, overrides either.
    """
    # /.dockerenv is the canonical Docker marker file. systemd/podman/lxc set
    # the lowercase `container` env var by convention; SIM112's "use uppercase"
    # advice doesn't apply since the variable name is dictated by the runtime.
    in_container = (
        Path("/.dockerenv").exists() or os.environ.get("container") == "docker"  # noqa: SIM112
    )
    # Inside a container the only route into the process is the published
    # port — binding to 0.0.0.0 is required, not an exposure bug.
    return "0.0.0.0" if in_container else "127.0.0.1"  # nosec B104  # rationale: bind 0.0.0.0 only inside a container; the published port is the only route into the process
