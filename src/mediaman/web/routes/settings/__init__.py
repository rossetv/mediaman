"""Settings routes package.

A thin aggregator over .api (JSON handlers), .secrets (field sets, masking, sentinels),
.testers (per-service tester functions, registry and last answers) and .core (URL-field
validation). This barrel owns the GET /settings pane handler and aggregates the .api router.

Import router from this package; import anything else from its own submodule.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from functools import cache, partial
from typing import Any, cast
from zoneinfo import available_timezones

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.domain.ai import claude
from mediaman.domain.ai import client as openai_client
from mediaman.domain.ai.budget import SETTING as BUDGET_SETTING
from mediaman.domain.ai.budget import monthly_budget, next_month, spent, until_text, warns
from mediaman.domain.ai.call import get_provider, key_state, provider_name
from mediaman.domain.ai.models import current_model
from mediaman.domain.ai.options import OPTIONS as AI_OPTIONS
from mediaman.domain.ai.options import option
from mediaman.domain.ai.picks.personal import picks_people
from mediaman.domain.ai.usage import month_usage
from mediaman.domain.auth.middleware import resolve_admin_page_session
from mediaman.domain.downloads import strip
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library.activity.last_active import active_people
from mediaman.domain.setup import plex_server, state
from mediaman.domain.setup.progress import setup_under_way
from mediaman.shared.settings_reader import ConfigDecryptError
from mediaman.shared.time import now_utc
from mediaman.web.repository.search_assist import DAILY_LIMITS, daily_limit
from mediaman.web.repository.settings import fetch_encrypted_key_set, load_settings
from mediaman.web.routes.dashboard._data import storage_shape
from mediaman.web.routes.settings.ai_budget import router as ai_budget_router
from mediaman.web.routes.settings.api import MODEL_KEYS, service_answers
from mediaman.web.routes.settings.api import router as api_router
from mediaman.web.routes.settings.engine_clients import router as engine_clients_router
from mediaman.web.routes.settings.engine_doubts import router as engine_doubts_router
from mediaman.web.routes.settings.engine_downloading import known_body
from mediaman.web.routes.settings.engine_downloading import router as engine_downloading_router
from mediaman.web.routes.settings.engine_files import router as engine_files_router
from mediaman.web.routes.settings.engine_indexers import router as engine_indexers_router
from mediaman.web.routes.settings.engine_media import router as engine_media_router
from mediaman.web.routes.settings.engine_test import router as engine_test_router
from mediaman.web.routes.settings.secrets import ALL_KEYS, mask_encrypted_keys
from mediaman.web.routes.watch.pages import (
    engine_settings_shown,
    settings_section_valid,
    watch_shell,
)

__all__ = ["router", "settings_page"]

logger = logging.getLogger(__name__)

#: How long that downloads were well is told as how they are, while they are looked at again.
_WELL_S = 3600.0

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


def _to_check(conn: sqlite3.Connection) -> str:
    """What waits for a person in Quality & Files, as "7 episodes and 4 titles"; "" for nothing."""
    if not engine_settings_shown():
        return ""
    from mediaman.domain.engine import quality_files
    from mediaman.domain.engine.library import namesakes

    titles = {(line.film, line.title_id) for line in namesakes.lines(conn) if line.asks}
    counts = ((quality_files.episodes_to_check(conn), "episode"), (len(titles), "title"))
    return " and ".join(f"{n:,} {word}{'' if n == 1 else 's'}" for n, word in counts if n)


def _sent_with_pane(what: str, read: Callable[[], dict[str, Any]]) -> dict[str, Any] | None:
    """What the pane's first draw is made from, so that it need not wait; None when unreadable."""
    try:
        return read()
    except Exception:  # rationale: only a head start, asked again by the page; Settings, where a fault is put right, must open
        logger.warning("settings.pane.%s_unread", what, exc_info=True)
        return None


def _downloads_well(known: dict[str, Any] | None) -> bool:
    """Whether the last whole look at downloading, an hour old at most, found NZBGet answering
    with the settings it now has, and nothing, a folder's disk included, holding downloads up."""
    nzbget = (known or {}).get("nzbget") or {}
    last = strip.shared.newest()
    return (
        last is not None
        and last.age_s <= _WELL_S
        and not last.strip.outage
        and nzbget.get("state") == "ok"
        and bool(nzbget["answered_at"])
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
    for limit_key in DAILY_LIMITS:
        settings[limit_key] = daily_limit(conn, limit_key)
    settings[BUDGET_SETTING] = monthly_budget(conn)
    for option_key in AI_OPTIONS:
        settings[option_key] = option(conn, option_key)

    try:
        ai_key_refused = {
            "openai": openai_client.key_refused(conn, config.secret_key),
            "anthropic": claude.key_refused(conn, config.secret_key),
        }
        ai_key_state = key_state(conn, config.secret_key)
    except ConfigDecryptError:
        ai_key_refused = {"openai": False, "anthropic": False}
        ai_key_state = "ok"
    settings["ai_provider"] = get_provider(conn)

    _libs_raw = settings.get("plex_libraries") or []
    plex_libraries_selected: list[str] = list(_libs_raw) if isinstance(_libs_raw, list) else []

    for model_key in MODEL_KEYS:
        saved = settings.get(model_key)
        if isinstance(saved, str):
            settings[model_key] = current_model(saved)

    known = (
        _sent_with_pane("downloading", partial(known_body, request))
        if engine_settings_shown()
        else None
    )
    templates = cast(Jinja2Templates, request.app.state.templates)
    response = templates.TemplateResponse(
        request,
        "panes/_settings.html",
        {
            "username": username,
            "settings": settings,
            "plex_libraries_selected": plex_libraries_selected,
            "timezones": _timezones(),
            # Each provider's key refused, the chosen provider's key "ok", "no_key" or
            # "refused", and the calls and cost of this month by provider.
            "ai_key_refused": ai_key_refused,
            "ai_key_state": ai_key_state,
            "ai_provider_name": provider_name(conn),
            "ai_usage": month_usage(conn, now_utc()),
            # This month's spend on every provider, the cap, whether to warn, and the day
            # new AI work starts again once the cap is spent.
            "ai_spent": spent(conn, now_utc()),
            "ai_budget_warns": warns(conn, now_utc()),
            "ai_resumes": until_text(next_month(now_utc())),
            # Who the estimate of a month's AI use counts: for search those active lately, and
            # at most everyone who can sign in; for picks those they would be made for.
            "ai_people": conn.execute("SELECT COUNT(*) FROM admin_users").fetchone()[0],
            "ai_active_people": len(active_people(conn, now_utc())),
            "ai_picks_people": len(picks_people(conn, now_utc())),
            "engine_settings": engine_settings_shown(),
            "engine_on": engine_mode() == "on",
            "files_to_check": _to_check(conn),
            "storage_shape": storage_shape(conn),
            # Neither waits on a disk or on NZBGet: the page reads the rest.
            "setup_state": _sent_with_pane(
                "setup", partial(state.admin_state, conn, username, look=False)
            ),
            "downloading_known": known,
            "downloads_well": _downloads_well(known),
            "service_answers": _sent_with_pane(
                "services", partial(service_answers, conn, config.secret_key)
            ),
            "setup_waiting": setup_under_way(conn),
            "plex_trouble": plex_server.trouble(conn),
        },
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response


router.include_router(api_router)
router.include_router(ai_budget_router)
router.include_router(engine_indexers_router)
router.include_router(engine_clients_router)
router.include_router(engine_media_router)
router.include_router(engine_files_router)
router.include_router(engine_doubts_router)
router.include_router(engine_test_router)
router.include_router(engine_downloading_router)
