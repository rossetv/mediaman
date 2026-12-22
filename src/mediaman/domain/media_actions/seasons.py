"""The seasons a download request names, and adding them to a show the engine tracks."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.engine.api import (
    Engine,
    EngineUnavailable,
    SeasonState,
    TitleKey,
    UnknownTitle,
)
from mediaman.domain.library import catalog as watch_catalog
from mediaman.web.repository.season_requests import (
    ShowIds,
    library_seasons,
    record_season,
    season_refusals,
    season_standing,
)

logger = logging.getLogger(__name__)

Result = Literal[
    "asked",
    "already_asked",
    "held",
    "not_listed",
    "leaving",
    "removed",
    "failed",
    # Asked for, with no history line and no mail.
    "unrecorded",
]


class SeasonPicks(BaseModel):
    """The seasons of a show to download. extra="forbid" turns unknown keys into a 422, and the
    lists are limited to 100 entries to refuse flood payloads."""

    model_config = ConfigDict(extra="forbid")

    monitored_seasons: list[int] | None = Field(default=None, max_length=100)
    search_seasons: list[int] | None = Field(default=None, max_length=100)

    def to_add(self) -> list[int] | None:
        """The seasons to add a show with; None for all of it. A season wanted is searched for,
        so one not asked to be searched is not added."""
        return self.monitored_seasons if self.search_seasons is None else self.search_seasons


@dataclass(frozen=True)
class SeasonAnswer:
    """What became of a request for seasons: whether any is here or on its way, the status the
    web answers with, a sentence for people and the per-season detail."""

    ok: bool
    status: int
    message: str
    extra: dict[str, object] = field(default_factory=dict)


def no_season() -> SeasonAnswer:
    return SeasonAnswer(False, 400, "Pick at least one season.")


def add_to_engine_show(
    conn: sqlite3.Connection,
    engine: Engine,
    *,
    tmdb_id: int,
    tvdb_id: int | None,
    title: str,
    numbers: Sequence[int],
    actor: str,
    email: str | None,
) -> SeasonAnswer:
    """Add the seasons *numbers* to a show the engine tracks, and answer for each of them.

    Only adds: a season held, or wanted already, is left as it is and not searched again, so the
    same request can be sent twice. A season evicted is wanted again. Each season is recorded as
    it is added. Raises ``UnknownTitle`` for a show the engine does not track, and
    ``EngineUnavailable`` when it cannot be asked at all."""
    key = TitleKey("tv", tmdb_id)
    found = engine.states([key]).get(key)
    if found is None:
        raise UnknownTitle(f"the engine does not track {key}")
    seasons = {s.number: s for s in found.seasons}
    show = ShowIds(tmdb_id, tvdb_id, title)
    is_admin = get_user_role(conn, actor) == "admin"
    results: dict[int, Result] = {}
    answering = recording = True
    try:
        for number in sorted(set(numbers)):
            if not recording:
                results[number] = "failed"
                continue
            result = _judge_engine_season(conn, show, seasons.get(number), number, is_admin)
            was_removed = season_refusals(conn, show, {number}).get(number) == "removed"
            if result is None and answering:
                result, answering = _want_season(engine, key, seasons[number])
            result = result or "failed"
            if result in ("asked", "already_asked"):
                try:
                    refusal = record_season(
                        conn,
                        show,
                        title=title,
                        number=number,
                        actor=actor,
                        email=email,
                        added=result == "asked",
                        was_removed=was_removed,
                    )
                except sqlite3.Error:
                    logger.exception("Season %s of %s could not be recorded", number, show)
                    result, refusal, recording = "unrecorded", None, False
                if refusal is not None:
                    if result == "asked":
                        engine.set_wanted(key, False, frozenset({number}))
                    result = refusal
            results[number] = result
    finally:
        # A failed season may have been added too.
        watch_catalog.invalidate()
    return _answer(title, results)


def _judge_engine_season(
    conn: sqlite3.Connection,
    show: ShowIds,
    season: SeasonState | None,
    number: int,
    is_admin: bool,
) -> Result | None:
    """What a season of the show is without being added; None for one to want."""
    if season is None:
        return "not_listed"
    if watch_catalog.season_held(season):
        return "held"
    refused, evicted = season_standing(conn, show, {number})
    refusal = refused.get(number)
    if refusal == "leaving":
        return "leaving"
    if refusal == "removed":
        # Asked for by an admin, it is wanted again.
        if not is_admin:
            return "removed"
    elif number in evicted:
        # Evicted for room, and anyone may bring it back.
        pass
    elif season.wanted:
        return "already_asked"
    elif not season.with_file and number in library_seasons(conn, show):
        return "held"
    return None


def _want_season(engine: Engine, key: TitleKey, season: SeasonState) -> tuple[Result, bool]:
    """Want the season, and say whether the engine is worth asking for more."""
    seasons = frozenset({season.number})
    try:
        if season.evicted:
            engine.set_wanted(key, True, seasons)
        else:
            engine.add_title(key, seasons)
    except EngineUnavailable:
        logger.warning("Season %s of %s could not be wanted", season.number, key, exc_info=True)
        return "failed", False
    except (UnknownTitle, ValueError):
        return "not_listed", True
    return "asked", True


# What each result says of its seasons, after their names: for one, and for more.
_SAID: tuple[tuple[Result, str, str], ...] = (
    ("already_asked", "is already on its way", "are already on their way"),
    ("held", "is already here", "are already here"),
    ("not_listed", "can’t be asked for yet", "can’t be asked for yet"),
    (
        "leaving",
        "is about to be deleted: keep it first",
        "are about to be deleted: keep them first",
    ),
    (
        "removed",
        "was deleted by an admin, so only an admin can bring it back",
        "were deleted by an admin, so only an admin can bring them back",
    ),
    ("failed", "couldn’t be added", "couldn’t be added"),
    (
        "unrecorded",
        "is asked for, but mediaman couldn’t note it",
        "are asked for, but mediaman couldn’t note it",
    ),
)
# The answer when no season is here or on its way, by the first result there is.
_REFUSED: tuple[tuple[Result, int], ...] = (
    ("failed", 502),
    ("unrecorded", 502),
    ("leaving", 409),
    ("removed", 403),
    ("not_listed", 422),
)


def _names(numbers: Sequence[int]) -> str:
    if len(numbers) == 1:
        return f"season {numbers[0]}"
    return "seasons " + ", ".join(str(n) for n in numbers[:-1]) + f" and {numbers[-1]}"


def _answer(title: str, results: dict[int, Result]) -> SeasonAnswer:
    found = set(results.values())
    said = []
    if "asked" in found:
        added = [n for n, result in results.items() if result == "asked"]
        names, verb = _names(added), "is" if len(added) == 1 else "are"
        said.append(f"{names[0].upper()}{names[1:]} of '{title}' {verb} asked for.")
    for result, one, more in _SAID:
        if numbers := [n for n, r in results.items() if r == result]:
            names = _names(numbers)
            verb = one if len(numbers) == 1 else more
            said.append(f"{names[0].upper()}{names[1:]} {verb}.")
    message = " ".join(said)
    told: dict[str, object] = {
        "seasons": [{"number": n, "result": result} for n, result in results.items()]
    }
    if found & {"asked", "already_asked", "held"}:
        return SeasonAnswer(True, 200, message, told)
    status = next(status for result, status in _REFUSED if result in found)
    return SeasonAnswer(False, status, message, told)
