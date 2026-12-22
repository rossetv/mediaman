"""The seasons a download request names, and adding them to a show the engine tracks."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.downloads import requested
from mediaman.domain.engine.api import (
    Engine,
    EngineUnavailable,
    EpisodeRef,
    SeasonState,
    Title,
    TitleKey,
    TitleStatus,
    UnknownTitle,
)
from mediaman.domain.library import catalog as watch_catalog
from mediaman.web.repository.season_requests import (
    ShowIds,
    library_seasons,
    record_season,
    season_refusals,
    season_standing,
    seasons_being_deleted,
    show_ids,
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
    #: The seasons this request switched on: not wanted before, or evicted.
    started: frozenset[int] = frozenset()


def no_season() -> SeasonAnswer:
    return SeasonAnswer(False, 400, "Pick at least one season.")


@dataclass(frozen=True)
class WholeShow:
    """What asking for all of a show the engine tracks did."""

    #: Something was asked of the engine that was not wanted or here before.
    added: bool
    #: What stayed out and why, "" when none did, and what to answer with where that is all.
    kept_out: str
    status: int
    #: An admin brought back deleted seasons, and nothing stayed out.
    restored: bool
    #: What this ask is what made wanted, as ``requested.record`` takes it: seasons, and those
    #: to come where it is what has the show followed.
    started: frozenset[int] = frozenset()


def want_whole_show(
    conn: sqlite3.Connection, engine: Engine, tracked: Title, *, actor: str
) -> WholeShow:
    """Want every season but Specials of a show the engine tracks, and those to come, for a
    person who asks for all of it.

    The rules are a season's: one about to be deleted stays out, one an admin deleted comes back
    for an admin alone, one evicted for room for anyone. Raises as ``add_to_engine_show``."""
    key = tracked.key
    found = engine.states([key]).get(key)
    if found is None:
        raise UnknownTitle(f"the engine does not track {key}")
    seasons = {s.number: s for s in found.seasons if s.number != 0}
    show = show_ids(conn, key.tmdb_id, tracked.tvdb_id, tracked)
    is_admin = get_user_role(conn, actor) == "admin"
    refused = season_refusals(conn, show, set(seasons))
    going = seasons_being_deleted(conn, show)
    out: dict[int, Result] = {
        number: why
        for number, why in refused.items()
        if number in going
        or not ((why == "removed" and is_admin) or watch_catalog.season_held(seasons[number]))
    }
    asked = {n: s for n, s in seasons.items() if n not in out}
    settled = frozenset(n for n, s in asked.items() if lacks_nothing(engine, key, s))
    # A show with no season read yet is wanted whole, as its seasons are read.
    added = not seasons or settled != asked.keys()
    evicted = frozenset(n for n, s in asked.items() if s.evicted) - settled
    started = frozenset(
        n
        for n, s in asked.items()
        if (s.evicted or not s.wanted) and not watch_catalog.season_held(s)
    )
    # Where nothing is added nor on its way the caller refuses it, so nothing changes.
    moving = found.status not in (TitleStatus.IN_LIBRARY, TitleStatus.NOT_WANTED)
    # Season by season, so that what stays out is never wanted; where all of it does, the
    # later seasons are not followed either.
    if (added or moving) and (asked or not seasons):
        whole, partly = frozenset(asked) - evicted, frozenset[int]()
        if not is_admin:
            whole -= settled
            partly = frozenset(n for n in whole if seasons[n].with_file)
        taken = engine.add_title(key, whole - partly, follow=True)
        if partly:
            want_missing(engine, key, partly)
        if taken.began_following:
            started = requested.whole_but(n for n in seasons if n not in started)
    if evicted:
        engine.set_wanted(key, True, evicted)
    return WholeShow(
        added,
        " ".join(_sentences(out)),
        next((status for result, status in _REFUSED if result in out.values()), 200),
        restored=is_admin and not out and "removed" in refused.values(),
        started=started,
    )


def add_to_engine_show(
    conn: sqlite3.Connection,
    engine: Engine,
    *,
    tracked: Title,
    title: str,
    numbers: Sequence[int],
    actor: str,
    email: str | None,
) -> SeasonAnswer:
    """Add the seasons *numbers* to a show the engine tracks, and answer for each of them.

    Only adds: a season held is left as it is, and one wanted already is not searched again, so the
    same request can be sent twice. A season evicted is wanted again, and so are the
    episodes of a wanted one that somebody stopped. Each season is recorded as
    it is added. Raises ``UnknownTitle`` for a show the engine does not track, and
    ``EngineUnavailable`` when it cannot be asked at all."""
    key = tracked.key
    found = engine.states([key]).get(key)
    if found is None:
        raise UnknownTitle(f"the engine does not track {key}")
    seasons = {s.number: s for s in found.seasons}
    show = show_ids(conn, key.tmdb_id, tracked.tvdb_id, tracked)
    is_admin = get_user_role(conn, actor) == "admin"
    results: dict[int, Result] = {}
    started: set[int] = set()
    answering = recording = True
    for number in sorted(set(numbers)):
        if not recording:
            results[number] = "failed"
            continue
        season = seasons.get(number)
        stopped = _stopped_episodes(engine, key, season) if season else frozenset()
        result = _judge_engine_season(conn, show, season, number, is_admin, bool(stopped))
        was_removed = season_refusals(conn, show, {number}).get(number) == "removed"
        if result is None and answering:
            result, answering = _want_season(engine, key, seasons[number], stopped, is_admin)
            # A wanted season's stopped episodes are not the season: the rest was wanted before.
            if result == "asked" and (seasons[number].evicted or not seasons[number].wanted):
                started.add(number)
        elif result == "already_asked" and answering:
            # Maybe only episode by episode: from now on the season is, with what is listed later.
            try:
                want_missing(engine, key, frozenset({number}), search=False)
            except EngineUnavailable:
                logger.warning("Season %s of %s could not be wanted whole", number, key)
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
                if result == "asked" and stopped:
                    engine.set_episodes_wanted(key, stopped, False)
                elif result == "asked":
                    engine.set_wanted(key, False, frozenset({number}))
                result = refusal
                started.discard(number)
        results[number] = result
    answer = _answer(title, results, {n: s.held for n, s in seasons.items()})
    return replace(answer, started=frozenset(started))


def want_missing(
    engine: Engine, key: TitleKey, seasons: frozenset[int], *, search: bool = True
) -> None:
    """Want *seasons* as a viewer may: what is missing of them, searched for at once unless
    *search* is False, and what is listed later. What is here is not replaced where an admin
    switched it off or stopped another copy."""
    missing = frozenset(
        e.episode for number in seasons for e in engine.episodes(key, number) if not e.has_file
    )
    engine.set_episodes_wanted(key, missing, True, search=search, copies=False, for_season=True)


def _stopped_episodes(engine: Engine, key: TitleKey, season: SeasonState) -> frozenset[EpisodeRef]:
    """The episodes of a wanted season with no file that are not wanted, aired or still to."""
    if not season.wanted:
        return frozenset()
    return frozenset(
        e.episode for e in engine.episodes(key, season.number) if not (e.wanted or e.has_file)
    )


def lacks_nothing(engine: Engine, key: TitleKey, season: SeasonState) -> bool:
    """Whether asking for the season brings nothing: every episode of it is here or wanted."""
    if season.wanted:
        return not _stopped_episodes(engine, key, season)
    return watch_catalog.season_held(season)


def _judge_engine_season(
    conn: sqlite3.Connection,
    show: ShowIds,
    season: SeasonState | None,
    number: int,
    is_admin: bool,
    stopped: bool,
) -> Result | None:
    """What a season of the show is without being added; None for one to want. *stopped* says
    that some of it was stopped."""
    if season is None:
        return "not_listed"
    if number in seasons_being_deleted(conn, show):
        return "leaving"
    if watch_catalog.season_held(season) and not stopped:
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
    elif season.wanted and not stopped:
        return "already_asked"
    elif not season.with_file and number in library_seasons(conn, show):
        return "held"
    return None


def _want_season(
    engine: Engine,
    key: TitleKey,
    season: SeasonState,
    stopped: frozenset[EpisodeRef],
    is_admin: bool,
) -> tuple[Result, bool]:
    """Want the season, and say whether the engine is worth asking for more."""
    seasons = frozenset({season.number})
    try:
        if season.evicted:
            engine.set_wanted(key, True, seasons)
        elif stopped:
            engine.set_episodes_wanted(key, stopped, True, copies=is_admin, for_season=True)
        elif season.with_file and not is_admin:
            want_missing(engine, key, seasons)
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


def _sentences(results: dict[int, Result]) -> list[str]:
    said = []
    for result, one, more in _SAID:
        if numbers := [n for n, r in results.items() if r == result]:
            names = _names(numbers)
            verb = one if len(numbers) == 1 else more
            said.append(f"{names[0].upper()}{names[1:]} {verb}.")
    return said


def _answer(
    title: str, results: dict[int, Result], held: Mapping[int, int] | None = None
) -> SeasonAnswer:
    """*held* counts, by season, the episodes that wait for a check."""
    found = set(results.values())
    said = []
    if "asked" in found:
        added = [n for n, result in results.items() if result == "asked"]
        names, verb = _names(added), "is" if len(added) == 1 else "are"
        said.append(f"{names[0].upper()}{names[1:]} of '{title}' {verb} asked for.")
    waiting = {n: (held or {}).get(n, 0) for n, result in results.items() if result == "held"}
    said += [
        f"Season {n} is here, but {watch_catalog.waiting_note(count)}."
        for n, count in waiting.items()
        if count
    ]
    message = " ".join(
        [*said, *_sentences({n: r for n, r in results.items() if not waiting.get(n)})]
    )
    told: dict[str, object] = {
        "seasons": [{"number": n, "result": result} for n, result in results.items()]
    }
    if found & {"asked", "already_asked", "held"}:
        return SeasonAnswer(True, 200, message, told)
    status = next(status for result, status in _REFUSED if result in found)
    return SeasonAnswer(False, status, message, told)
