"""Settings routes package.

A thin aggregator over .api (JSON handlers), .secrets (field sets, masking, sentinels),
.testers (per-service tester functions, registry and last answers) and .core (URL-field
validation). This barrel owns the addresses of the pages and aggregates the .api router.

Import router from this package; import anything else from its own submodule.
"""

from __future__ import annotations

from functools import cache
from zoneinfo import available_timezones

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.responses import Response

from mediaman.domain.auth.middleware import resolve_admin_page_session, resolve_page_session
from mediaman.web.routes.settings.ai_budget import router as ai_budget_router
from mediaman.web.routes.settings.api import router as api_router
from mediaman.web.routes.settings.engine_allow import router as engine_allow_router
from mediaman.web.routes.settings.engine_clients import router as engine_clients_router
from mediaman.web.routes.settings.engine_downloading import router as engine_downloading_router
from mediaman.web.routes.settings.engine_files import router as engine_files_router
from mediaman.web.routes.settings.engine_indexers import router as engine_indexers_router
from mediaman.web.routes.settings.engine_media import router as engine_media_router
from mediaman.web.routes.settings.engine_turned_down import router as engine_turned_down_router
from mediaman.web.routes.watch.pages import settings_section_valid, watch_shell

__all__ = ["router"]

router = APIRouter()

#: The regions of the zones named after a place; the other names are older ones for the same zones.
_ZONE_REGIONS = (
    "Africa/",
    "America/",
    "Antarctica/",
    "Arctic/",
    "Asia/",
    "Atlantic/",
    "Australia/",
    "Europe/",
    "Indian/",
    "Pacific/",
)


@cache
def _timezones() -> list[str]:
    return sorted(zone for zone in available_timezones() if zone.startswith(_ZONE_REGIONS))


@router.get("/settings/{section}", response_class=HTMLResponse)
@router.get("/settings/{section}/{sub}", response_class=HTMLResponse)
@router.get("/settings/{section}/{sub}/{rest}", response_class=HTMLResponse)
def settings_section_page(
    request: Request, section: str, sub: str | None = None, rest: str | None = None
) -> Response:
    """The Watch page, open at a part of Settings."""
    resolved = resolve_admin_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    if not settings_section_valid(section, sub if rest is None else f"{sub}/{rest}"):
        raise HTTPException(status_code=404)
    username, conn = resolved
    return watch_shell(request, username, conn)


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request) -> Response:
    """The Watch page, open at the panel's first page."""
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    return watch_shell(request, username, conn)


router.include_router(api_router)
router.include_router(ai_budget_router)
router.include_router(engine_indexers_router)
router.include_router(engine_clients_router)
router.include_router(engine_media_router)
router.include_router(engine_files_router)
router.include_router(engine_downloading_router)
router.include_router(engine_turned_down_router)
router.include_router(engine_allow_router)
