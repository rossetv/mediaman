"""An admin dismisses the AI budget's pop-up, for its level, until next month."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from starlette.responses import Response

from mediaman.domain.ai.budget import dismiss_notice
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc
from mediaman.web.responses import respond_ok

router = APIRouter()


class _Dismissed(BaseModel):
    level: Literal["warn", "cap"]


@router.post("/api/settings/ai-budget/dismiss")
def api_dismiss_ai_budget(body: _Dismissed, admin: str = Depends(get_current_admin)) -> Response:
    dismiss_notice(get_db(), admin, body.level, now_utc())
    return respond_ok()
