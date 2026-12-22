"""Read an indexer's item as a release for one title: its parse and the episodes it holds.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr), Parser/ParsingService.cs (GetEpisodes),
Copyright (c) Team Sonarr, GPL-3.0: each number in a release name is looked up by its scene
numbering first and by the title's own numbering only when no episode has that scene number,
a season pack holds the episodes the scene places in its season, and an anime release that
gives absolute numbers is read by them. A season beside such a number ("S2 - 05") may count
within the season or through the whole show: it is read within the season when that has it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime

from mediaman.domain.engine.api import Kind
from mediaman.domain.engine.decide.types import Candidate, Episode, TitleContext
from mediaman.domain.engine.decide.whose import Says, Whose, plain_name, whose_name
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.release.parse_tv import ParsedSeries, normalize_title
from mediaman.domain.engine.release.parsed import parse_release

# A later season the parser gives no number to: one said mid-title, a final one, a sequel's numeral.
_LATER_SEASON = re.compile(
    r"(?i:\bseason[ ]?(?P<number>\d{1,2})"
    r"|\b(?:(?P<nth>\d+)(?:st|nd|rd|th)|(?P<word>second|third|fourth|fifth)|final)[ ]+season\b)"
    r"| (?P<numeral>II|III|IV)(?![\w'])"
)
# A title that says a part, whose numbers may start again.
_PARTED = re.compile(r"(?i)\b(?:part|cour)\b")
_SEASON_WORDS = {"second": 2, "third": 3, "fourth": 4, "fifth": 5, "ii": 2, "iii": 3, "iv": 4}
# What a season still being listed may yet gain: a cour.
_COUR = 13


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
    if series and anime and not (series.seasons or series.part or _PARTED.search(series.title)):
        said = _later_season(series, ctx)
        season = _season_number(said) if said else None
        if season and series.absolute_episodes:
            # A number beside a numbered season is read as one beside "S2".
            series = replace(series, seasons=(season,), episodes=series.absolute_episodes)
            parsed = replace(parsed, series=series)
    if series is not None and not series.unparsed and not _unsure(series, ctx, anime=anime):
        episode_ids = _episode_ids(series, ctx.episodes, anime=anime)
        if series.seasons or series.part:
            episode_ids = tuple(i for i in episode_ids if i not in ctx.awaiting_xem)
    posted = iso_utc(item.pubdate)
    return Candidate(
        item=item,
        indexer_priority=indexer_priority,
        parsed=parsed,
        episode_ids=episode_ids,
        published_at=posted,
        whose=_whose(item, series, episode_ids, ctx, posted),
    )


def _whose(
    item: NewznabItem,
    series: ParsedSeries | None,
    episode_ids: tuple[int, ...],
    ctx: TitleContext,
    posted: str | None,
) -> Whose:
    """Whose the release is by the ids it is tagged with, else by its name."""
    if series is None or series.unparsed or ctx.show is None:
        return Whose()
    tagged = ids_agree(item, "tv", ctx.tmdb_id, ctx.tvdb_id, ctx.imdb_id)
    for other in ctx.namesakes if not tagged else ():
        if ids_agree(item, "tv", other.tmdb_id, other.tvdb_id, other.imdb_id):
            return Whose(Says.OTHER, other)
    places = [(e.season, e.number) for e in ctx.episodes if e.id in episode_ids]
    named = whose_name(series, ctx.show, places, ctx.namesakes, posted=posted)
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


def _later_season(series: ParsedSeries, ctx: TitleContext) -> re.Match[str] | None:
    """The words of the title that say a later season, and are not the show's own name."""
    own = _own_names(ctx)
    said = _LATER_SEASON.search(series.title)
    if series.normalized_title in own or said is None:
        return None
    return None if normalize_title(series.title[: said.end()]) in own else said


def _season_number(said: re.Match[str]) -> int | None:
    """The number of the season *said*; None for a final one."""
    digits = said["number"] or said["nth"]
    word = (said["word"] or said["numeral"] or "").lower()
    return int(digits) if digits else _SEASON_WORDS.get(word)


def _unsure(series: ParsedSeries, ctx: TitleContext, *, anime: bool) -> bool:
    """Whether the name leaves open which episodes its numbers are.

    A part counts the show's episodes only right after the show's name: an id does not tell it
    from a part of a story. An anime's title may say a later season that its numbers cannot be
    counted within: a final one, or one with a part of its own. They are read through the show
    only where that lands in the season said and the season does not have them too. A final
    season is the last one listed, and only for numbers too high to count within it.
    """
    if series.part:
        own = _own_names(ctx) | {normalize_title(a) for a in ctx.aliases}
        return series.normalized_title not in own
    said = _later_season(series, ctx) if anime and not series.seasons else None
    if said is None:
        return False
    season = _season_number(said)
    if season is None:
        season = max(map(_scene_season, ctx.episodes), default=0)
        listed = sum(_scene_season(e) == season for e in ctx.episodes)
        if min(series.absolute_episodes, default=0) <= listed + _COUR:
            return True
    elif all(_in_season(season, (n,), ctx.episodes) for n in series.absolute_episodes):
        return True
    return any(_scene_season(e) != season for e in _through(series, ctx.episodes))


def _episode_ids(
    series: ParsedSeries, episodes: tuple[Episode, ...], *, anime: bool
) -> tuple[int, ...]:
    if anime and series.absolute_episodes:
        found = _through(series, episodes)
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


def _through(series: ParsedSeries, episodes: tuple[Episode, ...]) -> list[Episode]:
    """The episodes the absolute numbers count through the whole show."""
    return _each(
        series.absolute_episodes,
        episodes,
        lambda e, n: e.scene_absolute == n,
        lambda e, n: e.absolute == n,
    )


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
