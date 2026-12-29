"""What would be evicted were the eviction settings saved: asked while they are typed, and
before a change that lets more go. It saves nothing, and takes none of the saves' allowance."""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.eviction.preview import would_go
from mediaman.platform.db import get_db
from mediaman.web.routes.settings.api import _merge_disk_thresholds, _merge_libraries, _SettingsPut

router = APIRouter()

#: The settings that decide what is evicted; no other is taken.
_KEYS = frozenset(
    {
        "keep_free_gb",
        "eviction_mode",
        "daily_limit_gb",
        "daily_limit_on",
        "evict_only_recoverable",
        "plex_libraries",
        "disk_thresholds",
    }
)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: _SettingsPut
    #: Every title that has to go for the values, not only those that go sooner for them.
    every: bool = False


@router.post("/api/dashboard/would-go")
def api_dashboard_would_go(
    request: Request, body: _Body, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """What would go were *values* saved over what is saved now; ``domain.eviction.preview``."""
    sent = body.values
    others = sent.model_fields_set - _KEYS - {"plex_libraries_base"}
    if others:
        raise RequestValidationError(
            [
                {
                    "type": "extra_forbidden",
                    "loc": ("body", "values", key),
                    "msg": "not an eviction setting",
                }
                for key in sorted(others)
            ]
        )
    conn = get_db()
    changes = sent.model_dump(exclude_none=True, exclude={"plex_libraries_base"})
    # Merged as a save merges them.
    if sent.plex_libraries is not None and sent.plex_libraries_base is not None:
        changes["plex_libraries"] = _merge_libraries(
            conn, sent.plex_libraries, sent.plex_libraries_base
        )
    if sent.disk_thresholds is not None:
        thresholds = _merge_disk_thresholds(conn, sent.disk_thresholds)
        if thresholds is None:
            del changes["disk_thresholds"]
        else:
            changes["disk_thresholds"] = thresholds
    found = would_go(
        conn, changes, secret_key=request.app.state.config.secret_key, every=body.every
    )
    return JSONResponse(asdict(found))
