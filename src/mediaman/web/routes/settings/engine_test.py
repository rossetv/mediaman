"""Admin JSON routes of Test the engine: start a test run on one small release, and read how
it is going. Both are absent (404) while the engine gate is off.

The engine's modules are imported inside the handlers, so a started app with the gate off
loads none of them.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit.instances import SETTINGS_TEST_LIMITER
from mediaman.shared.time import now_iso
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import (
    KEY_UNREADABLE,
    KEY_UNREADABLE_WORDS,
    require_engine,
    throttled,
)

if TYPE_CHECKING:
    from mediaman.domain.engine.test_run import TestRun

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/engine/test-run", dependencies=[Depends(require_engine)])


def _clean_title(value: str) -> str:
    value = value.strip()
    if not value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("must be a title without line breaks")
    return value


class _Start(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_clean_title)]
    kind: Literal["movie", "tv"] = "movie"


def _not_ready(message: str) -> JSONResponse:
    return respond_err("not_ready", status=422, message=message)


def _setup(request: Request, body: _Start) -> Any:
    """The run's Setup from the saved settings, or the 422 answer saying what is missing."""
    from mediaman.domain.engine import test_run
    from mediaman.domain.engine.live.config import build_download_setup, build_slots, media_roots

    conn = get_db()
    config = request.app.state.config
    try:
        indexers = [s for s in build_slots(conn, config.secret_key).values() if s.search_enabled]
        download = build_download_setup(conn, config.secret_key)
    except KEY_UNREADABLE:
        logger.warning("a saved key of the engine could not be opened for a test run")
        return _not_ready(KEY_UNREADABLE_WORDS)
    if not indexers:
        return _not_ready("No indexer is set up for searching. Add one in Settings, Downloading.")
    if download is None:
        return _not_ready("No download client is turned on. Add NZBGet in Settings, Downloading.")
    return test_run.Setup(
        title=body.title,
        kind=body.kind,
        indexers=indexers,
        client=download.client,
        mapper=download.mapper,
        roots=media_roots(conn),
        work_dir=config.data_dir,
    )


def _keep_last_run(run: TestRun) -> None:
    """Keep how the last real download went, for the page after a restart. Called on the
    run's own thread."""
    from mediaman.domain.engine import health_check

    status = run.status()
    found = status["found"]
    kept = {
        "at": now_iso(),
        # Files left behind are told, and the download still worked.
        "ok": status["code"] in (None, "left_behind"),
        "seconds": status["seconds"],
        "title": found["title"] if isinstance(found, dict) else status["title"],
        "code": status["code"],
    }
    health_check.keep(get_db(), "last_test_run", json.dumps(kept))


@router.post("")
def start_test_run(
    request: Request, body: _Start, admin: str = Depends(get_current_admin)
) -> Response:
    """Start a test run: ``{"ok": true, "run": status}`` with status 202.

    409 with the running ``run`` while one is going; 422 with a ``message`` when no indexer or
    download client is set up.
    """
    from mediaman.domain.engine import test_run

    refused = throttled(SETTINGS_TEST_LIMITER, admin, "Too many tests.")
    if refused is not None:
        return refused
    going = test_run.current()
    if going is not None:
        return respond_err(
            "running", status=409, message="A test is already running.", run=going.status()
        )
    setup = _setup(request, body)
    if isinstance(setup, JSONResponse):
        return setup
    run, started = test_run.start(setup, _keep_last_run)
    if not started:
        return respond_err(
            "running", status=409, message="A test is already running.", run=run.status()
        )
    logger.info("engine.test_run_started run=%s", run.run_id)
    return respond_ok({"run": run.status()}, status=202)


@router.get("/{run_id}")
def engine_run_status(run_id: str, admin: str = Depends(get_current_admin)) -> Response:
    """``{"ok": true, "run": {"run_id", "title", "kind", "running",
    "steps": [{"name", "state": "pending" | "running" | "ok" | "problem", "text"}],
    "code", "done", "tries", "seconds", "found"}}``. ``code`` says why a run that ended did not
    work, ``done`` the share of the download that is in, ``found`` the title, season, episode,
    size and indexer of what was found."""
    from mediaman.domain.engine import test_run

    run = test_run.get(run_id)
    if run is None:
        return not_found()
    return respond_ok({"run": run.status()})
