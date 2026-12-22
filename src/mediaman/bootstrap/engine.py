"""Start the download engine with the app, and stop it in time at shutdown.

With ``MEDIAMAN_ENGINE`` off nothing of the engine is imported or started. Otherwise the
engine starts on a thread of its own, since its start may wait on the download client, and
``app.state.engine`` holds its facade once it runs (None until then, and while it is off).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from fastapi import FastAPI

from mediaman.config import Config
from mediaman.domain import arr_or_engine
from mediaman.domain.engine.gate import engine_mode

if TYPE_CHECKING:
    from mediaman.domain.engine.live.runtime import Runtime

logger = logging.getLogger(__name__)

#: Shutdown waits this long for the engine at most.
STOP_SECONDS = 3.0


def _nothing() -> None:
    return None


def start_engine(app: FastAPI, config: Config) -> Callable[[], None]:
    """Start the engine when the gate allows it; return what stops it (nothing to stop when
    it did not start)."""
    app.state.engine = None
    arr_or_engine.publish(None)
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
    publishing = _Publishing()
    threading.Thread(
        target=_run, args=(app, runtime, config, publishing), name="engine-start", daemon=True
    ).start()

    def stop() -> None:
        with publishing.lock:
            publishing.ended = True
            app.state.engine = None
            arr_or_engine.publish(None)
        runtime.stop(STOP_SECONDS)

    return stop


class _Publishing:
    """Held while the start publishes the facade and while the stop withdraws it and marks the
    end, so a stop never leaves the facade on an engine it has stopped."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.ended = False


def _run(app: FastAPI, runtime: Runtime, config: Config, publishing: _Publishing) -> None:
    from mediaman.platform.db import close_db

    try:
        parts = runtime.start()
        if parts is None:
            return
        try:
            from mediaman.domain.engine.live.engine import LiveEngine

            engine = LiveEngine(parts, sources=runtime.sources, secret_key=config.secret_key)
        # rationale: a facade that fails to build must not leave a headless engine running.
        except Exception:
            logger.exception("the engine's facade could not be built; the engine is stopped")
            runtime.stop(STOP_SECONDS)
            return
        with publishing.lock:
            if publishing.ended or runtime.stopping:
                return
            app.state.engine = engine
            arr_or_engine.publish(engine)
        logger.info("the engine started in %s mode", parts.mode)
    finally:
        close_db()
