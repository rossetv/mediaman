"""Admin JSON route of the Engine check: what stands in the engine's way. It only reads, and is
absent (404) while the engine gate is off.

The engine's modules are imported inside the handler, so a started app with the gate off
loads none of them.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.platform.db import get_db
from mediaman.web.responses import respond_ok
from mediaman.web.routes.settings.engine_common import require_engine

router = APIRouter(
    prefix="/api/engine", dependencies=[Depends(require_engine), Depends(get_current_admin)]
)


@router.get("/health")
def engine_health(request: Request) -> JSONResponse:
    """``{"ok": true, "problems": ["...", ...]}``, each in plain words; empty when all is well.
    The running engine's own word when there is one, which adds what only it sees (a paused
    or silent download client, a failing indexer); otherwise what its settings show."""
    from mediaman.domain.engine.health_check import engine_problems

    engine = getattr(request.app.state, "engine", None)
    if engine is not None:
        return respond_ok({"problems": list(engine.health().problems)})
    conn = get_db()
    problems = engine_problems(
        conn,
        request.app.state.config.secret_key,
        read_delete_allowed_roots_setting(conn, quiet=True),
    )
    return respond_ok({"problems": problems})
