"""Admin JSON routes for the episodes to check and the releases turned down.

Every route is absent (404) while the engine gate is off.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.shared.time import now_utc
from mediaman.web.responses import respond_ok
from mediaman.web.routes.settings.engine_common import require_engine, throttled

router = APIRouter(
    prefix="/api/engine", dependencies=[Depends(require_engine), Depends(get_current_admin)]
)

# Bounded so that no number sent is too big for the database.
_Id = Annotated[int, Field(ge=1, le=2**53)]
_Season = Annotated[int, Field(ge=0, le=100_000)]
_Episode = Annotated[int, Field(ge=1, le=100_000)]


class _Answer(BaseModel):
    """One episode's answer: the season and episode to move to, or neither to keep its own."""

    episode_id: _Id
    season_number: _Season | None = None
    episode_number: _Episode | None = None

    @model_validator(mode="after")
    def _both_or_neither(self) -> _Answer:
        if (self.season_number is None) != (self.episode_number is None):
            raise ValueError("give both the season and the episode number, or neither")
        return self

    def place(self) -> tuple[int, int] | None:
        if self.season_number is None or self.episode_number is None:
            return None
        return self.season_number, self.episode_number


class _Show(BaseModel):
    series_id: _Id
    answers: Annotated[list[_Answer], Field(max_length=10_000)]


class _Settle(BaseModel):
    #: True to learn what would be left, with nothing written.
    check: bool = False
    shows: Annotated[list[_Show], Field(max_length=10_000)]


@router.post("/numbering-review/settle")
def settle_numbering(body: _Settle, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.engine.library import settle

    if not body.check:
        refused = throttled(SETTINGS_WRITE_LIMITER, admin, "Too many settings changes.")
        if refused is not None:
            return refused
    conn = get_db()
    settled = 0
    left = []
    for show in body.shows:
        answers = {a.episode_id: a.place() for a in show.answers}
        count, not_settled = settle.settle(conn, show.series_id, answers, body.check)
        settled += count
        left += not_settled
    return respond_ok({"settled": settled, "left": left})


@router.get("/turned-down")
def turned_down_lately() -> JSONResponse:
    from mediaman.domain.engine.search import turned_down

    return respond_ok({"items": turned_down.recent(get_db(), now_utc())})
