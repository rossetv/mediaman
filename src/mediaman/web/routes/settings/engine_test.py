"""Admin JSON routes of Test the engine: start a test run on one small release, and read how
it is going. Both are absent (404) while the engine gate is off.

The engine's modules are imported inside the handlers, so a started app with the gate off
loads none of them.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit.instances import SETTINGS_TEST_LIMITER
from mediaman.shared.settings_reader import get_setting
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes.settings.engine_common import (
    KEY_UNREADABLE,
    KEY_UNREADABLE_WORDS,
    require_engine,
    throttled,
)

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


def _library_folders(conn: sqlite3.Connection) -> list[str]:
    """The folder set for each library under Libraries & Paths."""
    thresholds = get_setting(conn, "disk_thresholds", default={})
    if not isinstance(thresholds, dict):
        return []
    paths = (cfg.get("path") if isinstance(cfg, dict) else None for cfg in thresholds.values())
    return [p.strip() for p in paths if isinstance(p, str) and p.strip().startswith("/")]


def _not_ready(message: str) -> JSONResponse:
    return respond_err("not_ready", status=422, message=message)


def _setup(request: Request, body: _Start) -> Any:
    """The run's Setup from the saved settings, or the 422 answer saying what is missing."""
    from mediaman.domain.engine import config_store, test_run
    from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig
    from mediaman.domain.engine.clients.path_mapping import PathMapper
    from mediaman.domain.engine.indexers.newznab import NewznabClient, NewznabConfig
    from mediaman.domain.engine.indexers.search import IndexerSlot
    from mediaman.domain.engine.library.store import list_root_folders

    conn = get_db()
    config = request.app.state.config
    secret_key = config.secret_key
    try:
        # Rows turned off are never opened, so a key that cannot be read there is no matter.
        indexers = [
            IndexerSlot(
                id=row["id"],
                name=row["name"],
                client=NewznabClient(
                    NewznabConfig(
                        base_url=row["base_url"],
                        api_key=row["api_key"],
                        name=row["name"],
                        id=row["id"],
                        api_path=row["api_path"],
                    )
                ),
                priority=row["priority"],
            )
            for listed in config_store.list_indexers(conn, secret_key)
            if listed["enabled"] and listed["search_enabled"]
            if (row := config_store.get_indexer(conn, secret_key, listed["id"], with_secret=True))
            and row.get("api_key")
        ]
        client_row = next(
            (
                row
                for listed in config_store.list_clients(conn, secret_key)
                if listed["enabled"]
                if (
                    row := config_store.get_client(conn, secret_key, listed["id"], with_secret=True)
                )
            ),
            None,
        )
    except KEY_UNREADABLE:
        logger.warning("a saved key of the engine could not be opened for a test run")
        return _not_ready(KEY_UNREADABLE_WORDS)
    if not indexers:
        return _not_ready("No indexer is set up for searching. Add one under Indexers.")
    if client_row is None:
        return _not_ready("No download client is turned on. Add NZBGet under Download clients.")
    mappings = [
        (m["remote_prefix"], m["local_prefix"])
        for m in config_store.list_path_mappings(conn, client_row["id"])
    ]
    roots = [r["path"] for r in list_root_folders(conn)]
    roots += read_delete_allowed_roots_setting(conn, quiet=True)
    roots += _library_folders(conn)
    return test_run.Setup(
        title=body.title,
        kind=body.kind,
        indexers=indexers,
        client=NzbgetClient(
            NzbgetConfig(
                client_row["url"], client_row["username"] or "", client_row["password"] or ""
            )
        ),
        mapper=PathMapper(mappings),
        roots=roots,
        work_dir=config.data_dir,
    )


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
    run, started = test_run.start(setup)
    if not started:
        return respond_err(
            "running", status=409, message="A test is already running.", run=run.status()
        )
    logger.info("engine.test_run_started run=%s", run.run_id)
    return respond_ok({"run": run.status()}, status=202)


@router.get("/{run_id}")
def engine_run_status(run_id: str, admin: str = Depends(get_current_admin)) -> Response:
    """``{"ok": true, "run": {"run_id", "title", "kind", "running",
    "steps": [{"name", "state": "pending" | "running" | "ok" | "problem", "text"}]}}``."""
    from mediaman.domain.engine import test_run

    run = test_run.get(run_id)
    if run is None:
        return not_found()
    return respond_ok({"run": run.status()})
