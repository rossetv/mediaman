"""Where Sonarr numbers an adopted series otherwise than the engine itself would.

An adopted series keeps Sonarr's numbering (frozen), so this changes nothing: it tells
the owner, before they apply, which anime and scene-numbered series the engine would
number differently from TMDB and TVmaze, should they ever switch one to the engine's
own numbering. Only regular seasons are compared, and a number the engine's sources do
not give (an absolute number without a source for one) is unknown, not different.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from mediaman.domain.engine.metadata.numbering import RefreshPlan, cross_check, plan_refresh
from mediaman.domain.engine.metadata.tmdb import (
    TmdbAuthError,
    TmdbError,
    TmdbMetadataClient,
    TmdbRateLimitedError,
)
from mediaman.domain.engine.metadata.tvmaze import (
    TvmazeClient,
    TvmazeError,
    TvmazeNotFoundError,
    TvmazeRateLimitedError,
)
from mediaman.domain.engine.metadata.types import EpisodeInfo, SeasonInfo
from mediaman.domain.engine.migrate import id_map

# Each series costs a few TMDB calls and one or two TVmaze calls; past the budget the
# series left are counted, so a dry run of a large library still ends.
BUDGET_SECONDS = 600.0
MAX_LINES_PER_SERIES = 7


class Report(Protocol):
    def numbering_difference(self, line: str) -> None: ...
    def note(self, line: str) -> None: ...


class _Stop(Exception):
    """A source refuses every further call: the key is bad or its limit is reached."""


def compare_numbering(
    conn: sqlite3.Connection,
    data: Mapping[str, Any],
    report: Report,
    tmdb: TmdbMetadataClient | None,
    tvmaze: TvmazeClient | None,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Report, per adopted anime or scene-numbered series, where Sonarr's numbering
    differs from the engine's own. Reads *conn*, writes nothing; a series that cannot be
    compared is one line, never a failure of the run."""
    episodes = data.get("sonarr_episodes") or {}
    todo = []
    for series in data.get("sonarr_series") or []:
        arr_id = series.get("id")
        if not isinstance(arr_id, int) or not needs_check(series, episodes.get(arr_id) or []):
            continue
        engine_id = id_map.engine_id(conn, "sonarr", "series", arr_id)
        row = conn.execute("SELECT * FROM engine_series WHERE id = ?", (engine_id,)).fetchone()
        if row is not None:
            todo.append((row, arr_id))
    if not todo:
        return
    if tmdb is None:
        report.note("Numbering was not compared with the engine's own: no TMDB key is set.")
        return
    started = clock()
    for done, (row, arr_id) in enumerate(todo):
        if clock() - started >= BUDGET_SECONDS:
            report.note(
                f"Numbering of {len(todo) - done} more series was not compared:"
                f" the comparison stops after {BUDGET_SECONDS / 60:.0f} minutes."
            )
            return
        name = row["title"]
        try:
            # Read again, not kept from the first pass, so no series' episodes wait in memory.
            lines = compare(
                episodes.get(arr_id) or [],
                _engine_plan(row, tmdb, tvmaze),
                anime=row["series_type"] == "anime",
            )
        except _Stop as exc:
            report.note(
                f"Numbering of {len(todo) - done} series was not compared: {exc.__cause__}."
            )
            return
        except (TmdbError, TvmazeError, ValueError) as exc:
            report.numbering_difference(f"{name}: could not be compared ({exc})")
            continue
        for line in lines[:MAX_LINES_PER_SERIES]:
            report.numbering_difference(f"{name}: {line}")
        if len(lines) > MAX_LINES_PER_SERIES:
            report.numbering_difference(f"{name}: ... and {len(lines) - MAX_LINES_PER_SERIES} more")


def needs_check(series: Mapping[str, Any], episodes: Sequence[Mapping[str, Any]]) -> bool:
    """An anime series, or one where Sonarr gives an episode a scene number of its own."""
    if series.get("seriesType") == "anime":
        return True
    for ep in episodes:
        scene = (ep.get("sceneSeasonNumber"), ep.get("sceneEpisodeNumber"))
        own = (ep.get("seasonNumber"), ep.get("episodeNumber"))
        if all(isinstance(n, int) for n in scene) and scene != own:
            return True
    return False


def compare(sonarr: Sequence[Mapping[str, Any]], plan: RefreshPlan, *, anime: bool) -> list[str]:
    """Each regular-season episode Sonarr and the engine's numbering place apart, in order."""
    engine = [
        EpisodeInfo(
            season_number=item["season_number"],
            episode_number=item["episode_number"],
            title=item.get("title"),
            air_date_utc=item.get("air_date_utc"),
            absolute_number=item.get("absolute_number"),
        )
        for item in plan.episodes
        if not item.get("unplaced") and item["season_number"] > 0
    ]
    theirs = [ep for raw in sonarr if (ep := _sonarr_episode(raw)) is not None]
    seasons = [
        SeasonInfo(n, tuple(ep for ep in theirs if ep.season_number == n))
        for n in sorted({ep.season_number for ep in theirs})
    ]
    found: list[tuple[tuple[int, int], str]] = []
    for d in cross_check(engine, seasons):
        if d.tvmaze is None:
            text = f"{d.tmdb}: only the engine's numbering has it"
        elif d.tmdb is None:
            text = f"{d.tvmaze}: only the series app has it"
        else:
            text = f"the series app has {d.tvmaze}, the engine {d.tmdb}"
        found.append(((d.season_number, d.episode_number or 0), text))
    if anime:
        ours = {(e.season_number, e.episode_number): e.absolute_number for e in engine}
        for ep in theirs:
            place = (ep.season_number, ep.episode_number)
            mine = ours.get(place)
            if ep.absolute_number is not None and mine is not None and mine != ep.absolute_number:
                found.append(
                    (
                        place,
                        f"S{place[0]:02d}E{place[1]:02d} is absolute {ep.absolute_number}"
                        f" in the series app, {mine} in the engine",
                    )
                )
    return [text for _, text in sorted(found, key=lambda f: f[0])]


def _engine_plan(
    row: sqlite3.Row, tmdb: TmdbMetadataClient, tvmaze: TvmazeClient | None
) -> RefreshPlan:
    """The engine's own numbering of the series, from TMDB and, where it lists it, TVmaze."""
    try:
        info = tmdb.series(row["tmdb_id"])
        listing = _tvmaze_seasons(row, tvmaze)
    except (TmdbAuthError, TmdbRateLimitedError, TvmazeRateLimitedError) as exc:
        raise _Stop from exc
    return plan_refresh(info, "tmdb", series_type=row["series_type"], tvmaze=listing)


def _tvmaze_seasons(row: sqlite3.Row, tvmaze: TvmazeClient | None) -> tuple[SeasonInfo, ...] | None:
    if tvmaze is None:
        return None
    try:
        tvmaze_id = row["tvmaze_id"]
        if tvmaze_id is None and row["tvdb_id"] is not None:
            tvmaze_id = tvmaze.lookup(tvdb_id=row["tvdb_id"]).tvmaze_id
        return None if tvmaze_id is None else tvmaze.episodes(tvmaze_id)
    except TvmazeNotFoundError:
        return None


def _sonarr_episode(raw: Mapping[str, Any]) -> EpisodeInfo | None:
    season, number = raw.get("seasonNumber"), raw.get("episodeNumber")
    if not isinstance(season, int) or not isinstance(number, int) or season < 1 or number < 1:
        return None
    absolute = raw.get("absoluteEpisodeNumber")
    title = raw.get("title")
    aired = raw.get("airDateUtc") or raw.get("airDate")
    return EpisodeInfo(
        season_number=season,
        episode_number=number,
        title=title if isinstance(title, str) else None,
        air_date_utc=aired if isinstance(aired, str) else None,
        absolute_number=absolute if isinstance(absolute, int) and absolute > 0 else None,
    )
