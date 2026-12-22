"""Read an indexer's item as a release for one title: its parse and the episodes it holds.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr), Parser/ParsingService.cs (GetEpisodes),
Copyright (c) Team Sonarr, GPL-3.0: each number in a release name is looked up by its scene
numbering first and by the title's own numbering only when no episode has that scene number,
a season pack holds the episodes the scene places in its season, and an anime release that
gives absolute numbers is read by them. A season beside such a number ("S2 - 05") may count
within the season or through the whole show: it is read within the season when that has it. One
named by the day it aired is read by ``dated``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime

from mediaman.domain.engine.api import Kind
from mediaman.domain.engine.decide.dated import aired_then
from mediaman.domain.engine.decide.types import Candidate, Episode, TitleContext
from mediaman.domain.engine.decide.whose import Says, Whose, plain_name, whose_film, whose_name
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.release.parse_tv import ParsedSeries, normalize_title
from mediaman.domain.engine.release.parsed import ParsedRelease, parse_release

# A later season the parser gives no number to: one said mid-title, a final one, a sequel's numeral.
_UNSURE_SEASON = re.compile(
    r"(?i:\bseason[ ]?\d|\b(?:\d+(?:st|nd|rd|th)|second|third|fourth|fifth|final)[ ]+season\b)"
    r"| (?:II|III|IV)$"
)


def build_candidate(
    item: NewznabItem, ctx: TitleContext, *, indexer_priority: int = 0
) -> Candidate:
    parsed = parse_release(item.title, ctx.unit.kind, ctx.series_type)
    series = parsed.series
    # "2nd Season" in the show's own name numbers none of its seasons.
    if series and series.season_from_title and series.normalized_title in _own_names(ctx):
        series = replace(series, seasons=(), episodes=(), is_full_season=False)
        parsed = replace(parsed, series=series)
    episode_ids: tuple[int, ...] = ()
    anime = ctx.series_type == "anime"
    if series is not None and not series.unparsed and not _unsure(series, ctx, anime=anime):
        episode_ids = (
            _aired_id(series, ctx)
            if series.air_date
            else _episode_ids(series, ctx.episodes, anime=anime)
        )
        if series.seasons or series.part:
            episode_ids = tuple(i for i in episode_ids if i not in ctx.awaiting_xem)
    posted = iso_utc(item.pubdate)
    return Candidate(
        item=item,
        indexer_priority=indexer_priority,
        parsed=parsed,
        episode_ids=episode_ids,
        published_at=posted,
        whose=_whose(item, parsed, episode_ids, ctx, posted),
    )


def _whose(
    item: NewznabItem,
    parsed: ParsedRelease,
    episode_ids: tuple[int, ...],
    ctx: TitleContext,
    posted: str | None,
) -> Whose:
    """Whose the release is by the ids it is tagged with, else by its name."""
    if parsed.unparsed or ctx.show is None:
        return Whose()
    kind = ctx.unit.kind
    tagged = ids_agree(item, kind, ctx.tmdb_id, ctx.tvdb_id, ctx.imdb_id)
    for other in ctx.namesakes if not tagged else ():
        if ids_agree(item, kind, other.tmdb_id, other.tvdb_id, other.imdb_id):
            return Whose(Says.OTHER, other)
    if parsed.movie is not None:
        names = (parsed.movie.title, *parsed.movie.alternative_titles)
        named = whose_film(names, parsed.movie.year, ctx.show, ctx.namesakes)
    elif parsed.series is not None:
        places = [(e.season, e.number) for e in ctx.episodes if e.id in episode_ids]
        named = whose_name(parsed.series, ctx.show, places, ctx.namesakes, posted=posted)
    else:
        return Whose()
    # Indexers often tag a post by its name alone: an id settles what the name leaves open, but not
    # so surely that a file would be given up for it.
    return Whose(among=named.among) if tagged and named.other is None else named


def ids_agree(
    item: NewznabItem, kind: Kind, tmdb_id: int | None, tvdb_id: int | None, imdb_id: str | None
) -> bool | None:
    """Whether the ids the indexer tags the post with are those given, a title's: True when one is,
    False when it carries ids for what the title has ids for and none is, None when no id of a
    kind both sides have is there to compare.

    For a show only a TVDB id that differs refuses: indexers tag a post of one episode with
    that episode's own IMDb or TMDB id, which is not the show's.
    """
    tv = kind == "tv"
    # (theirs, ours, whether a difference refuses)
    pairs = [
        (item.tmdbid, tmdb_id, not tv),
        (item.tvdbid, tvdb_id, True) if tv else (None, None, False),
        (imdb_number(item.imdbid), imdb_number(imdb_id), not tv),
    ]
    compared = [(theirs, ours, refuses) for theirs, ours, refuses in pairs if theirs and ours]
    if any(theirs == ours for theirs, ours, _ in compared):
        return True
    return False if any(refuses for *_, refuses in compared) else None


def imdb_number(imdb_id: str | None) -> int | None:
    digits = re.fullmatch(r"(?:tt)?0*(\d+)", (imdb_id or "").strip(), re.IGNORECASE)
    return int(digits.group(1)) if digits else None


def iso_utc(when: datetime | None) -> str | None:
    """``when`` as ISO 8601 in UTC, the form the blocklist compares; a feed's RFC 822 date
    carries the poster's own offset."""
    return when.astimezone(UTC).isoformat() if when is not None else None


def _own_names(ctx: TitleContext) -> set[str]:
    return {normalize_title(plain_name(n)) for n in ctx.names}


def _unsure(series: ParsedSeries, ctx: TitleContext, *, anime: bool) -> bool:
    """Whether the name leaves open which episodes its numbers are.

    A part counts the show's episodes only right after the show's name: an id does not tell it
    from a part of a story. An anime's title may say a later season without saying which, and its
    numbers would be read as the first one's. Neither a show whose own name says so is doubted,
    nor a number past the first season's last, which can only count through the show.
    """
    own = _own_names(ctx)
    if series.part:
        return series.normalized_title not in own | {normalize_title(a) for a in ctx.aliases}
    if not anime or series.seasons or not _UNSURE_SEASON.search(series.title):
        return False
    if series.normalized_title in own:
        return False
    last = max((e.number for e in ctx.episodes if _scene_season(e) == 1), default=None)
    return last is None or min(series.absolute_episodes, default=0) <= last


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
    elif series.part:
        found = _part(series.part, series.parts, episodes)
    else:
        found = []
    unique = {e.id: e for e in found}
    return tuple(e.id for e in sorted(unique.values(), key=lambda e: (e.season, e.number)))


def _aired_id(series: ParsedSeries, ctx: TitleContext) -> tuple[int, ...]:
    """The episode a name gives by the day it aired; none where that leaves it open."""
    ids = {(e.season, e.number): e.id for e in ctx.episodes}
    told = ctx.show.episodes if ctx.show else {}
    here = {place: t for place, t in told.items() if place in ids}
    by_date = any(e.asked_days for e in ctx.episodes)
    found = aired_then(series, here, by_date=by_date, daily=ctx.daily)
    return (ids[found[0]],) if len(found) == 1 else ()


def _part(number: int, count: int | None, episodes: tuple[Episode, ...]) -> list[Episode]:
    """A miniseries' part: the episode of that number, where the show has a single season and it
    holds as many episodes as the name counts."""
    regular = [e for e in episodes if e.season > 0]
    seasons = {e.season for e in regular}
    if len(seasons) != 1 or (count and count != len(regular)) or number > len(regular):
        return []
    return _in_season(seasons.pop(), (number,), episodes)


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
    through the whole show: within the season when it has every number, else through the show
    when that stays in the season, else none."""
    season = series.seasons[0]
    within = [_in_season(season, (n,), episodes) for n in series.episodes]
    if all(within):
        return [e for held in within for e in held]
    return through if all(_scene_season(e) == season for e in through) else []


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
