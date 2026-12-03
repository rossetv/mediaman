"""Settings routes package.

A thin aggregator over .api (JSON handlers), .secrets (field sets, masking, sentinels),
.testers (per-service tester functions, registry and result cache) and .core (URL-field
validation). This barrel owns the GET /settings pane handler and aggregates the .api router.

Import router from this package; import anything else from its own submodule.
"""

from __future__ import annotations

import logging
from functools import cache
from typing import cast
from zoneinfo import available_timezones

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.scanner.runner import DAY_SETTING_DEFAULTS, DAY_SETTING_RANGES, get_day_setting
from mediaman.services.infra import ConfigDecryptError
from mediaman.services.openai.client import key_refused
from mediaman.web.auth.middleware import resolve_admin_page_session
from mediaman.web.repository.search_assist import DAILY_LIMITS, daily_limit
from mediaman.web.repository.settings import fetch_encrypted_key_set, load_settings
from mediaman.web.routes.settings.api import router as api_router
from mediaman.web.routes.settings.secrets import ALL_KEYS, mask_encrypted_keys
from mediaman.web.routes.watch.pages import settings_section_valid, watch_shell

__all__ = ["router", "settings_page"]

logger = logging.getLogger(__name__)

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
def settings_section_page(request: Request, section: str, sub: str | None = None) -> Response:
    """The Watch page, open at a part of Settings."""
    resolved = resolve_admin_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    if not settings_section_valid(section, sub):
        raise HTTPException(status_code=404)
    username, conn = resolved
    return watch_shell(request, username, conn)


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request) -> Response:
    resolved = resolve_admin_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    if (
        request.query_params.get("pane") != "1"
        or request.headers.get("sec-fetch-mode") == "navigate"
    ):
        return watch_shell(request, username, conn)

    # Skip every encrypted secret — the page only ever shows '****' for
    # them, so decrypting just to throw the plaintext away is wasted
    # work and an unnecessary exposure window.
    enc_keys = fetch_encrypted_key_set(conn)
    config = request.app.state.config
    try:
        plain = load_settings(
            conn,
            config.secret_key,
            keys=set(ALL_KEYS) - enc_keys,
        )
    except ConfigDecryptError:
        plain = {}
    settings = mask_encrypted_keys(plain, enc_keys)
    # Show the value the scanner uses so a saved out-of-range row doesn't fail validation.
    for day_key in DAY_SETTING_RANGES:
        settings[day_key] = get_day_setting(conn, day_key, default=DAY_SETTING_DEFAULTS[day_key])
    for limit_key in DAILY_LIMITS:
        settings[limit_key] = daily_limit(conn, limit_key)

    try:
        openai_key_refused = key_refused(conn, config.secret_key)
    except ConfigDecryptError:
        openai_key_refused = False

    _libs_raw = settings.get("plex_libraries") or []
    plex_libraries_selected: list[str] = list(_libs_raw) if isinstance(_libs_raw, list) else []

    templates = cast(Jinja2Templates, request.app.state.templates)
    response = templates.TemplateResponse(
        request,
        "panes/_settings.html",
        {
            "username": username,
            "settings": settings,
            "plex_libraries_selected": plex_libraries_selected,
            "timezones": _timezones(),
            "openai_key_refused": openai_key_refused,
        },
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response


router.include_router(api_router)
