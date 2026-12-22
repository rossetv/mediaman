"""Read an indexer's item as a release for one title: its parse and the episodes it holds.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr), Parser/ParsingService.cs (GetEpisodes),
Copyright (c) Team Sonarr, GPL-3.0: each number in a release name is looked up by its scene
numbering first and by the title's own numbering only when no episode has that scene number,
a season pack holds the episodes the scene places in its season, and an anime release that
gives absolute numbers is read by them. A season beside such a number ("S2 - 05") may count
within the season or through the whole show: it holds no episode when the two disagree.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from mediaman.domain.engine.decide.types import Candidate, Episode, TitleContext
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.release.parse_tv import ParsedSeries
from mediaman.domain.engine.release.parsed import parse_release


def build_candidate(
    item: NewznabItem, ctx: TitleContext, *, indexer_priority: int = 0
) -> Candidate:
    parsed = parse_release(item.title, ctx.unit.kind, ctx.series_type)
    series = parsed.series
    episode_ids: tuple[int, ...] = ()
    if series is not None and not series.unparsed:
        episode_ids = _episode_ids(series, ctx.episodes, anime=ctx.series_type == "anime")
    return Candidate(
        item=item,
        indexer_priority=indexer_priority,
        parsed=parsed,
        episode_ids=episode_ids,
        published_at=iso_utc(item.pubdate),
    )


def iso_utc(when: datetime | None) -> str | None:
    """``when`` as ISO 8601 in UTC, the form the blocklist compares; a feed's RFC 822 date
    carries the poster's own offset."""
    return when.astimezone(UTC).isoformat() if when is not None else None


def _episode_ids(
    series: ParsedSeries, episodes: tuple[Episode, ...], *, anime: bool
) -> tuple[int, ...]:
    if anime and series.absolute_episodes:
        found = _each(
            series.absolute_episodes,
            episodes,
            lambda e, n: e.scene_absolute == n,
            lambda e, n: e.absolute == n,
        )
        if series.seasons:
            found = _settle(series, episodes, found)
    elif series.is_full_season or series.is_multi_season:
        # An episode the scene places in another season belongs to that season's pack.
        found = [e for e in episodes if _scene_season(e) in series.seasons]
    elif series.seasons:
        found = _in_season(series.seasons[0], series.episodes, episodes)
    else:
        found = []
    unique = {e.id: e for e in found}
    return tuple(e.id for e in sorted(unique.values(), key=lambda e: (e.season, e.number)))


def _scene_season(episode: Episode) -> int:
    return episode.season if episode.scene_season is None else episode.scene_season


def _in_season(season: int, numbers: Iterable[int], episodes: tuple[Episode, ...]) -> list[Episode]:
    return _each(
        numbers,
        episodes,
        lambda e, n: e.scene_season == season and e.scene_number == n,
        lambda e, n: e.season == season and e.number == n,
    )


def _settle(
    series: ParsedSeries, episodes: tuple[Episode, ...], through: list[Episode]
) -> list[Episode]:
    """The episodes of a season and a number that counts within it or, as *through* reads it,
    through the whole show; none when nothing says which."""
    season = series.seasons[0]
    within = [_in_season(season, (n,), episodes) for n in series.episodes]
    also = [e for e in through if _scene_season(e) == season]
    if within and all(within):
        found = [e for held in within for e in held]
        return found if all(e in found for e in also) else []
    # Only a number through the whole show is left, and it must be of the season named.
    return also if len(also) == len(through) else []


def _each(
    numbers: Iterable[int],
    episodes: tuple[Episode, ...],
    scene: Callable[[Episode, int], bool],
    own: Callable[[Episode, int], bool],
) -> list[Episode]:
    found: list[Episode] = []
    for n in numbers:
        found += [e for e in episodes if scene(e, n)] or [e for e in episodes if own(e, n)]
    return found
