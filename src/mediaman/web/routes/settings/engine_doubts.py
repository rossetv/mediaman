"""Admin JSON routes for the episodes to check and the releases turned down.

Every route is absent (404) while the engine gate is off.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.web.routes.settings.engine_common import require_engine

router = APIRouter(
    prefix="/api/engine", dependencies=[Depends(require_engine), Depends(get_current_admin)]
)
