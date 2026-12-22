"""The seasons a download request names, and adding them to a show Sonarr already tracks."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

import requests
from pydantic import BaseModel, ConfigDict, Field

from mediaman.domain.acquisition import ArrError
from mediaman.domain.acquisition._sonarr_methods import SeriesChange
from mediaman.domain.acquisition._types import SonarrSeries
from mediaman.domain.acquisition.base import ArrClient, SeasonsNotListed
from mediaman.domain.acquisition.seasons import (
    SeasonRefused,
    add_season,
    is_asked,
    readable_seasons,
    show_seasons,
)
from mediaman.domain.acquisition.state import _season_stats, season_on_disk
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.engine.api import (
    Engine,
    EngineUnavailable,
    SeasonState,
    TitleKey,
    UnknownTitle,
)
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.library.seasons import is_refused_start
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.deadline import answer_within
from mediaman.web.repository.season_requests import (
    ShowIds,
    library_seasons,
    record_season,
    record_started,
    season_refusals,
    season_standing,
)

logger = logging.getLogger(__name__)

#: How long adding seasons to a show may take; those not come to by then are answered as failed.
REQUEST_SECONDS = 40.0

Result = Literal[
    "asked",
    "already_asked",
    "held",
    "not_listed",
    "leaving",
    "removed",
    "show_unmonitored",
    "failed",
    # Asked for in Sonarr, with no history line and no mail.
    "unrecorded",
]


class SeasonPicks(BaseModel):
    """The seasons of a show to download. extra="forbid" turns unknown keys into a 422, and the
    lists are limited to 100 entries to refuse flood payloads."""

    model_config = ConfigDict(extra="forbid")

    monitored_seasons: list[int] | None = Field(default=None, max_length=100)
    search_seasons: list[int] | None = Field(default=None, max_length=100)

    def to_add(self) -> list[int] | None:
        """The seasons to add a show with; None for all of it.

        Sonarr searches every monitored season it is missing files for, so a season not
        asked to be searched is not monitored.
        """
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


def seasons_not_listed(exc: SeasonsNotListed, asked: Sequence[int]) -> SeasonAnswer:
    """The refusal of seasons Sonarr does not list: the person's own pick, not a fault."""
    names = _names(exc.seasons)
    message = f"{names[0].upper()}{names[1:]} can’t be asked for yet."
    if set(asked) - set(exc.seasons):
        message += " Untick " + ("it" if len(exc.seasons) == 1 else "them") + " to add the rest."
    return SeasonAnswer(False, 422, message)


@dataclass(frozen=True)
class _Request:
    """The seasons *named* of a show, and whether an admin asks."""

    conn: sqlite3.Connection
    show: ShowIds
    named: list[int]
    is_admin: bool

    def judge(self, series: SonarrSeries, number: int) -> Result | None:
        """What season *number* is without being added to *series*; None for one to add."""
        seasons, whole = readable_seasons(series)
        season = next((s for s in seasons if s["seasonNumber"] == number), None)
        if season is None:
            return "not_listed" if whole else "failed"
        if season_on_disk(season):
            return "held"
        started = self.started(series, number)
        refused, evicted = season_standing(self.conn, self.show, {number} | started)
        refusal = refused.get(number)
        if refusal == "leaving":
            return "leaving"
        if refusal == "removed":
            # Sonarr may still be to be told of the deletion, and so want it, and Plex's last
            # scan may list it. Asked for by an admin, it is left monitored then.
            if not self.is_admin:
                return "removed"
        elif number in evicted:
            # Evicted for room, and anyone may bring it back: Sonarr may still want it, and
            # Plex's last scan may still list it.
            pass
        elif is_asked(series, season):
            return "already_asked"
        elif not _season_stats(season).get("episodeFileCount") and (
            number in library_seasons(self.conn, self.show)
        ):
            return "held"
        bring_back = self.named if self.is_admin else ()
        barred = {n for n, why in refused.items() if why == "leaving" or n not in bring_back}
        # One whose state cannot be read could be started as well.
        if started and not whole:
            return "show_unmonitored"
        if is_refused_start(started, barred, self.named, is_admin=self.is_admin):
            return "show_unmonitored"
        return None

    def started(self, series: SonarrSeries, number: int) -> set[int]:
        return show_seasons(series, {}, {}).started_with(number)

    def was_removed(self, number: int) -> bool:
        return season_refusals(self.conn, self.show, {number}).get(number) == "removed"


def add_to_tracked_show(
    conn: sqlite3.Connection,
    sonarr: ArrClient,
    *,
    tmdb_id: int,
    tvdb_id: int,
    title: str,
    numbers: Sequence[int],
    actor: str,
    email: str | None,
) -> SeasonAnswer:
    """Add the seasons *numbers* to a show Sonarr tracks, and answer for each of them, in a
    limited time.

    Only adds: a season held, or wanted already, is left as it is and not searched again, so the
    same request can be sent twice. Each season is recorded as it is added. Raises what Sonarr
    raises when the show cannot be read.
    """
    with answer_within(REQUEST_SECONDS):
        return _add_all(
            conn,
            sonarr,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            title=title,
            numbers=numbers,
            actor=actor,
            email=email,
        )


def _add_all(
    conn: sqlite3.Connection,
    sonarr: ArrClient,
    *,
    tmdb_id: int,
    tvdb_id: int,
    title: str,
    numbers: Sequence[int],
    actor: str,
    email: str | None,
) -> SeasonAnswer:
    series = sonarr.get_series_by_tvdb(tvdb_id)
    series_id = series.get("id") if series else None
    if series is None or not isinstance(series_id, int):
        raise ArrError("Sonarr holds the series with no usable id")
    wanted = sorted(set(numbers))
    # The request's title is whatever the browser sent.
    show = ShowIds(tmdb_id, tvdb_id, str(series.get("title") or title))
    request = _Request(conn, show, wanted, get_user_role(conn, actor) == "admin")
    results: dict[int, Result] = {}
    started: set[int] = set()
    answering = recording = True
    try:
        for number in wanted:
            # A record that failed waited long to be written, and the next would too.
            if not recording:
                results[number] = "failed"
                continue
            result = request.judge(series, number)
            was_removed = request.was_removed(number)
            change = SeriesChange()
            also: set[int] = set()
            if result is None and answering:
                result, answering = _add(sonarr, series_id, request, number, change, also)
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
                        started=also if change.series else (),
                    )
                except sqlite3.Error:
                    logger.exception("Season %s of %s could not be recorded", number, show)
                    result, refusal, recording = "unrecorded", None, False
                if refusal is not None:
                    if result == "asked":
                        sonarr.take_back_season(series_id, number, change)
                    result = refusal
            if also and result not in ("asked", "unrecorded") and change.left_on is not False:
                try:
                    record_started(
                        conn,
                        show,
                        title=title,
                        number=number,
                        actor=actor,
                        started=also,
                        certain=change.left_on is True,
                    )
                except sqlite3.Error:
                    logger.exception("Started seasons %s could not be recorded", sorted(also))
                    recording = False
            if change.left_on or (result in ("asked", "unrecorded") and change.series):
                started |= also
            results[number] = result
    finally:
        # A failed season may have been added too.
        watch_catalog.invalidate()
    return _answer(title, results, sorted(started))


def _add(
    sonarr: ArrClient,
    series_id: int,
    request: _Request,
    number: int,
    change: SeriesChange,
    also: set[int],
) -> tuple[Result | None, bool]:
    """What became of adding the season, and whether Sonarr is worth asking for more. Tells
    *change* what was changed, and *also* which seasons nobody named that starts."""

    def judge(series: SonarrSeries) -> Result | None:
        result = request.judge(series, number)
        if result is None:
            also.update(request.started(series, number) - set(request.named))
        return result

    try:
        add_season(sonarr, series_id, number, judge, change)
    except SeasonRefused as exc:
        return cast(Result, exc.result), True
    except (SafeHTTPError, requests.RequestException, ValueError, ArrError) as exc:
        logger.exception("Season %s of Sonarr series %s could not be added", number, series_id)
        return "failed", not _gave_no_answer(exc)
    return "asked", True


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
    """``add_to_tracked_show`` for a show the download engine tracks: the same refusals and
    records, each season wanted by the engine. A season the engine evicted is wanted again, as
    Sonarr's is monitored again when asked for. Raises ``UnknownTitle`` for a show it does not
    track, and ``EngineUnavailable`` when it cannot be asked at all."""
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
    return _answer(title, results, [])


def _judge_engine_season(
    conn: sqlite3.Connection,
    show: ShowIds,
    season: SeasonState | None,
    number: int,
    is_admin: bool,
) -> Result | None:
    """``_Request.judge`` of a season of a show the engine tracks; None for one to want."""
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


def _gave_no_answer(exc: Exception) -> bool:
    if isinstance(exc, SafeHTTPError):
        # 0 is a transport error; a proxy answers 502-504 for a service that is down.
        return exc.status_code in (0, 502, 503, 504)
    return isinstance(exc, requests.RequestException)


_SHOW_OFF = (
    "can’t be asked for: downloads are off for this show, and turning them on would start other"
    " seasons"
)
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
    (
        "show_unmonitored",
        _SHOW_OFF,
        _SHOW_OFF,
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
    ("show_unmonitored", 409),
    ("removed", 403),
    ("not_listed", 422),
)


def _names(numbers: Sequence[int]) -> str:
    if len(numbers) == 1:
        return f"season {numbers[0]}"
    return "seasons " + ", ".join(str(n) for n in numbers[:-1]) + f" and {numbers[-1]}"


def _answer(title: str, results: dict[int, Result], started: Sequence[int]) -> SeasonAnswer:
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
    if started:
        said.append(f"Downloads were off for this show, so {_names(started)} started too.")
    message = " ".join(said)
    told = {
        "seasons": [{"number": n, "result": result} for n, result in results.items()],
        "also_started": list(started),
    }
    if found & {"asked", "already_asked", "held"}:
        return SeasonAnswer(True, 200, message, told)
    status = next(status for result, status in _REFUSED if result in found)
    return SeasonAnswer(False, status, message, told)
