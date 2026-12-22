"""Admin JSON routes of Settings, Downloading: whether mediaman can download, what stands in
its way, and what it downloads with. Absent (404) while the engine gate is off.

The engine's modules are imported inside the handlers, so a started app with the gate off
loads none of them.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.web.responses import respond_ok
from mediaman.web.routes.settings.engine_common import require_engine

router = APIRouter(
    prefix="/api/engine/downloading",
    dependencies=[Depends(require_engine), Depends(get_current_admin)],
)

# Made-up data in the answer's shape.
_EXAMPLE: dict[str, Any] = {
    "mode": "on",
    "state": "stop",
    "now": "2026-12-22T13:12:00+00:00",
    "today": "2026-12-22",
    "email": True,
    "problems": [
        {
            "code": "nzbget_down", "level": "stop", "at": "get", "about": "nzbget", "id": None,
            "name": None, "kinds": [], "worked": True, "since": "2026-12-22T13:04:00+00:00",
            "until": None, "what": None, "path": None, "days": None,
            "text": "The download client is not answering, so nothing is being downloaded.",
        },
        {
            "code": "indexer_expiring", "level": "warn", "at": "find", "about": "indexer",
            "id": 1, "name": "Example Indexer", "kinds": [], "worked": True, "since": None,
            "until": None, "what": None, "path": None, "days": 12,
            "text": "Example Indexer runs out in 12 days.",
        },
    ],
    "indexers": [
        {
            "id": 1, "name": "Example Indexer", "base_url": "https://indexer.example",
            "api_path": "/api", "categories": [], "priority": 10, "rss_enabled": True,
            "search_enabled": True, "enabled": True, "daily_query_limit": 1000,
            "daily_grab_limit": 100, "added_at": "2026-01-03T10:00:00+00:00", "has_key": True,
            "expires_on": "2027-01-03", "expires_in": 12, "state": "indexer_expiring",
            "worked": True, "used": {"searches": 412, "downloads": 12},
            "searched_at": "2026-12-22T13:04:00+00:00", "read_at": "2026-12-22T12:58:00+00:00",
            "since": None, "until": None,
        }
    ],
    "nzbget": {
        "id": 1, "url": "http://nzbget.example:6789", "username": "mediaman", "enabled": True,
        "has_password": True, "priority_user": 50, "priority_auto": 0, "category_movie": "",
        "category_tv": "", "category_anime": "", "state": "nzbget_down", "worked": True,
        "answered_at": "2026-12-22T13:04:00+00:00", "history_days": 30, "under_way": 2,
        "can_add_categories": True,
    },
    "second": {"id": 2, "url": "http://old-nzbget.example:6789"},
    "libraries": [
        {
            "kind": "tv", "folder": "/media/tv", "more": 0, "category": "mm-tv", "own": False,
            "dest_dir": "/media/tv/.mediaman-incoming/mm-tv", "state": "category_missing",
        }
    ],
    "held": [
        {"kind": "tv", "title": "Harbour Lights", "episodes": ["S01E03"],
         "reason": "The disk was full."}
    ],
    "run": None,
    "last_run": {
        "at": "2026-12-18T09:00:00+00:00", "ok": True, "seconds": 160,
        "title": "Harbour Lights", "code": None,
    },
    "suggest": {"title": "Harbour Lights", "kind": "tv"},
}  # fmt: skip


@router.get("")
def downloading() -> JSONResponse:
    """Everything the page shows."""
    return respond_ok(_EXAMPLE)
