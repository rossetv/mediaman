"""An admin dismisses the AI budget's pop-up, for its level, until next month."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from starlette.responses import Response

from mediaman.core.time import now_utc
from mediaman.db import get_db
from mediaman.services.ai.budget import dismiss_notice
from mediaman.web.auth.middleware import get_current_admin
from mediaman.web.responses import respond_ok

router = APIRouter()


class _Dismissed(BaseModel):
    level: Literal["warn", "cap"]


@router.post("/api/settings/ai-budget/dismiss")
def api_dismiss_ai_budget(body: _Dismissed, admin: str = Depends(get_current_admin)) -> Response:
    dismiss_notice(get_db(), admin, body.level, now_utc())
    return respond_ok()
