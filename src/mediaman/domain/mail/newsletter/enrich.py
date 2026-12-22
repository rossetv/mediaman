"""Arr-state enrichment for the recommendation cards embedded in the newsletter."""

from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING, cast

from requests.exceptions import RequestException

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.acquisition.state import (
    build_radarr_cache,
    build_sonarr_cache,
    download_state,
)
from mediaman.domain.library import catalog
from mediaman.platform.http import SafeHTTPError

from ._types import NewsletterRecItem

if TYPE_CHECKING:
    from mediaman.domain.acquisition.state import ArrCaches

logger = logging.getLogger(__name__)


def _annotate_rec_download_states(
    rec_items: list[NewsletterRecItem],
    conn: sqlite3.Connection,
    secret_key: str,
) -> None:
    """Annotate recommendation items in place with their Arr download state (in_library,
    partial, downloading, needs_attention or queued) from the Radarr and Sonarr caches; items without
    tmdb_id are skipped. While the engine is on, it answers instead.
    """
    if arr_or_engine.engine_on():
        _annotate_from_engine(rec_items)
        return
    radarr_client = build_radarr_from_db(conn, secret_key)
    sonarr_client = build_sonarr_from_db(conn, secret_key)
    try:
        radarr_cache = build_radarr_cache(radarr_client)
    except (SafeHTTPError, RequestException, ArrError):
        logger.warning(
            "Failed to build Radarr cache for newsletter; skipping download states", exc_info=True
        )
        radarr_cache = build_radarr_cache(None)
    try:
        sonarr_cache = build_sonarr_cache(sonarr_client)
    except (SafeHTTPError, RequestException, ArrError):
        logger.warning(
            "Failed to build Sonarr cache for newsletter; skipping download states", exc_info=True
        )
        sonarr_cache = build_sonarr_cache(None)

    caches = cast("ArrCaches", {**radarr_cache, **sonarr_cache})
    for item in rec_items:
        tmdb_id = item.get("tmdb_id")
        if not tmdb_id:
            continue
        state, _pct = download_state(item.get("media_type") or "movie", tmdb_id, caches)
        if state is not None:
            item["download_state"] = state


def _annotate_from_engine(rec_items: list[NewsletterRecItem]) -> None:
    """``_annotate_rec_download_states`` by the engine; no state while it is starting."""
    view = catalog.held_arr_view()
    for item in rec_items:
        tmdb_id = item.get("tmdb_id")
        if not tmdb_id:
            continue
        state, _pct = view.state(item.get("media_type") or "movie", tmdb_id)
        if state is not None:
            item["download_state"] = state
