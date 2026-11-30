"""Settings routes package.

A thin aggregator over .api (JSON handlers), .secrets (field sets, masking, sentinels),
.testers (per-service tester functions, registry and result cache) and .core (URL-field
validation). This barrel owns the GET /settings pane handler and _load_settings (a
monkeypatch target in the tests), and aggregates the .api router.

Import router from this package. The "import X as X" block re-exports the submodule names so
callers import them from mediaman.web.routes.settings; the tests patch several of them on
this module object.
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
from mediaman.services.arr.build import (
    build_plex_from_db as build_plex_from_db,  # re-exported: callers import it from this package
)
from mediaman.services.infra import ConfigDecryptError
from mediaman.services.infra import (
    is_safe_outbound_url as is_safe_outbound_url,  # re-exported for patch targets
)
from mediaman.services.openai.client import key_refused
from mediaman.web.auth.middleware import resolve_admin_page_session
from mediaman.web.repository.search_assist import DAILY_LIMITS, daily_limit
from mediaman.web.repository.settings import (
    fetch_encrypted_key_set as _encrypted_keys,
)
from mediaman.web.repository.settings import (
    load_settings as _load_settings,
)

# Submodule imports — re-exported so they resolve from this package.
# Tests monkeypatch attributes on this module object; everything they touch
# must live or be re-imported here.
from mediaman.web.routes.settings.api import (
    router as _api_router,
)
from mediaman.web.routes.settings.core import (
    _URL_FIELDS as _URL_FIELDS,
)
from mediaman.web.routes.settings.core import (
    _scrub_url_for_log as _scrub_url_for_log,
)
from mediaman.web.routes.settings.core import (
    validate_url_fields as _validate_url_fields,
)
from mediaman.web.routes.settings.secrets import (
    ALL_KEYS as _ALL_KEYS,
)
from mediaman.web.routes.settings.secrets import (
    SECRET_FIELDS as SECRET_FIELDS,  # re-exported so tests can import it from this package
)
from mediaman.web.routes.settings.secrets import (
    SENSITIVE_KEYS as SENSITIVE_KEYS,
)
from mediaman.web.routes.settings.secrets import (
    has_sensitive_key_changes as _touches_sensitive_keys,
)
from mediaman.web.routes.settings.secrets import (
    mask_encrypted_keys as _mask_encrypted_keys,
)
from mediaman.web.routes.settings.testers import (
    SERVICE_TESTER_KEYS as _SERVICE_TESTER_KEYS,
)
from mediaman.web.routes.settings.testers import (
    TEST_CACHE as _TEST_CACHE,
)
from mediaman.web.routes.settings.testers import (
    TESTER_TIMEOUT_SECONDS as _TESTER_TIMEOUT_SECONDS,
)
from mediaman.web.routes.settings.testers import (
    TESTERS as _SERVICE_TESTERS,
)
from mediaman.web.routes.settings.testers import (
    cache_get as _cache_get,
)
from mediaman.web.routes.settings.testers import (
    cache_put as _cache_put,
)
from mediaman.web.routes.settings.testers import (
    invalidate_test_cache_for_keys as _invalidate_test_cache_for_keys,
)
from mediaman.web.routes.watch.pages import settings_section_valid, watch_shell

# Re-export the cache dict under the name tests import directly.
TEST_CACHE = _TEST_CACHE

# Explicit public surface: ``router`` is the only name outside callers
# need, but the leading-underscore and submodule re-exports below must stay
# importable from this package root for the test suite's flat-import and
# monkeypatch contract — listing them here marks them as intentional exports.
__all__ = [
    "SECRET_FIELDS",
    "SENSITIVE_KEYS",
    "TEST_CACHE",
    "_ALL_KEYS",
    "_SERVICE_TESTERS",
    "_SERVICE_TESTER_KEYS",
    "_TESTER_TIMEOUT_SECONDS",
    "_TEST_CACHE",
    "_URL_FIELDS",
    "_cache_get",
    "_cache_put",
    "_encrypted_keys",
    "_invalidate_test_cache_for_keys",
    "_load_settings",
    "_mask_encrypted_keys",
    "_scrub_url_for_log",
    "_touches_sensitive_keys",
    "_validate_url_fields",
    "build_plex_from_db",
    "is_safe_outbound_url",
    "router",
    "settings_page",
]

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
    enc_keys = _encrypted_keys(conn)
    config = request.app.state.config
    try:
        plain = _load_settings(
            conn,
            config.secret_key,
            keys=set(_ALL_KEYS) - enc_keys,
        )
    except ConfigDecryptError:
        plain = {}
    settings = _mask_encrypted_keys(plain, enc_keys)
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


router.include_router(_api_router)
