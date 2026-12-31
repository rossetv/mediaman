"""Start the download engine with the app, and stop it in time at shutdown.

With ``MEDIAMAN_ENGINE`` off nothing of the engine is imported or started. Otherwise the
engine starts on a thread of its own, since its start may wait on the download client, and
``app.state.engine`` holds its facade once it runs (None until then, and while it is off). A
start that fails is tried again until one does not.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from fastapi import FastAPI

from mediaman.config import Config
from mediaman.domain.engine import current
from mediaman.domain.engine.gate import engine_mode

if TYPE_CHECKING:
    from mediaman.domain.engine.live.runtime import Runtime

logger = logging.getLogger(__name__)

#: Shutdown waits this long for the engine at most.
STOP_SECONDS = 3.0
#: A start that failed is tried again after this long, and twice as long each time after that.
RETRY_SECONDS = 30.0
MAX_RETRY_SECONDS = 600.0


def _nothing() -> None:
    return None


def start_engine(app: FastAPI, config: Config) -> Callable[[], None]:
    """Start the engine when the gate allows it; return what stops it (nothing to stop when
    it did not start)."""
    app.state.engine = None
    current.publish(None)
    if engine_mode() == "off":
        return _nothing
    if not getattr(app.state, "canary_ok", False):
        logger.error("the engine is not started: the saved keys cannot be opened")
        return _nothing

    try:
        from mediaman.domain.engine.live.runtime import Runtime

        runtime = Runtime(config.secret_key, config.data_dir)
    # rationale: the engine is optional; a fault in it must never keep the app from serving.
    except Exception:
        logger.exception("the engine could not be built; mediaman runs on without it")
        return _nothing
    publishing = _Publishing(runtime)
    threading.Thread(
        target=_run, args=(app, config, publishing), name="engine-start", daemon=True
    ).start()

    def stop() -> None:
        with publishing.lock:
            publishing.ended.set()
            app.state.engine = None
            current.publish(None)
        publishing.runtime.stop(STOP_SECONDS)

    return stop


class _Publishing:
    """Held while the start publishes the facade and while the stop withdraws it and marks the
    end, so a stop never leaves the facade on an engine it has stopped."""

    def __init__(self, runtime: Runtime) -> None:
        self.lock = threading.Lock()
        self.ended = threading.Event()
        #: The run now, which a stop stops: each try to start is one of its own.
        self.runtime = runtime


def _run(app: FastAPI, config: Config, publishing: _Publishing) -> None:
    """Start the engine, and while its start fails try again, each time after a longer wait."""
    from mediaman.domain.engine.live.runtime import Runtime
    from mediaman.platform.db import close_db

    wait = RETRY_SECONDS
    try:
        _find_disks()
        while not _started(app, config, publishing):
            if publishing.ended.wait(wait):
                return
            wait = min(2 * wait, MAX_RETRY_SECONDS)
            runtime = Runtime(config.secret_key, config.data_dir)
            with publishing.lock:
                if publishing.ended.is_set():
                    return
                publishing.runtime = runtime
    finally:
        close_db()


def _find_disks() -> None:
    """Give the library folders their disks; a failure holds up nothing, and the next start
    tries again."""
    try:
        from mediaman.domain.engine.library import places
        from mediaman.platform.db import get_db

        places.ensure_disks(get_db())
    # rationale: the engine starts without them, and reads its folders as before.
    except Exception:
        logger.exception("the disks of the library folders could not be told")


def _started(app: FastAPI, config: Config, publishing: _Publishing) -> bool:
    """Start the run and publish its facade; False when that failed and may be tried again."""
    runtime = publishing.runtime
    parts = runtime.start()
    if parts is None:
        return not runtime.failed
    try:
        from mediaman.domain.engine.live.engine import LiveEngine

        engine = LiveEngine(parts, sources=runtime.sources, secret_key=config.secret_key)
    # rationale: a facade that fails to build must not leave a headless engine running.
    except Exception:
        logger.exception("the engine's facade could not be built; the engine is stopped")
        # One that has not stopped could work beside the next.
        return not runtime.stop(STOP_SECONDS)
    with publishing.lock:
        if publishing.ended.is_set() or runtime.stopping:
            return True
        app.state.engine = engine
        current.publish(engine)
    logger.info("the engine started")
    return True
