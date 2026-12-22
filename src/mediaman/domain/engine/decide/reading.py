"""What the numbers of a release or file name say of a show's episodes, for the search that takes
a release and the import that files what it holds.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr), Parser/ParsingService.cs (GetEpisodes),
Copyright (c) Team Sonarr, GPL-3.0: each number in a release name is looked up by its scene
numbering first and by the title's own numbering only when no episode has that scene number,
a season pack holds the episodes the scene places in its season, and an anime release that
gives absolute numbers is read by them. A season beside such a number ("S2 - 05") may count
within the season or through the whole show: it is read within the season when that has it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, replace

from mediaman.domain.engine.decide.types import Episode
from mediaman.domain.engine.decide.whose import plain_name
from mediaman.domain.engine.release.parse_tv import ParsedSeries, normalize_title

# A later season the parser gives no number to: one said mid-title ("S2", "Season 2", "2nd
# Season"), a final one, a sequel's numeral.
_LATER_SEASON = re.compile(
    r"(?i:\bseason[ ]?(?P<number>\d{1,2})"
    r"|\b(?:(?P<nth>\d+)(?:st|nd|rd|th)|(?P<word>second|third|fourth|fifth)|final)[ ]+season\b)"
    r"| (?P<numeral>II|III|IV)(?![\w'])"
    r"| [Ss](?P<short>\d{1,2})(?![\w'])(?![-~+&.]?[Ss]\d)"
)
# A title that says a part, whose numbers may start again.
_PARTED = re.compile(r"(?i)\b(?:part|cour)\b")
# The words and the episode's number that follow what reads as a season's pack: "Part 2 - 05",
# "Some Arc 05". A number with no dash is zero-padded and comes last, unlike a tag's.
_LOOSE_NUMBER = re.compile(
    r"(?i)^(?P<words>[^\[(]*?)(?:[-_. ]+-[-_. ]+(?P<dashed>\d{1,3})(?:v\d+)?(?![\dipkb]|\.\d)(?!\s*[-~]\s*\d)"
    r"|[-_. ]+(?P<padded>0\d{1,2})(?:v\d+)?[-_. ]*(?=[\[(]|$))"
)
# What makes the number after it no episode's: a part's, a disc's, or a range's first.
_NUMBERS_ELSE = re.compile(r"(?i)(?:\b(?:part|cour|vol|volume|disc)\.?|\d{2})$")
_SEASON_WORDS = {"second": 2, "third": 3, "fourth": 4, "fifth": 5, "ii": 2, "iii": 3, "iv": 4}
# What a season still being listed may yet gain: a cour.
_COUR = 13


@dataclass(frozen=True)
class Reading:
    #: The name's parse, with a season it says in words given as "S2" would be.
    series: ParsedSeries
    #: The episodes it holds, by id, in order; none where that is open.
    episode_ids: tuple[int, ...]
    #: Whether the name leaves open which episodes its numbers are.
    unsure: bool
    #: The season it says beside its numbers, the last one listed for a final one; else None.
    season: int | None


def read_series(
    series: ParsedSeries,
    *,
    names: Collection[str],
    aliases: Collection[str],
    episodes: tuple[Episode, ...],
    anime: bool,
) -> Reading:
    """*series*, as parsed, read for the show of *names* and *aliases* that has *episodes*."""
    own = {normalize_title(plain_name(n)) for n in names}
    # "2nd Season" in the show's own name numbers none of its seasons.
    if series.season_from_title and series.normalized_title in own:
        series = replace(series, seasons=(), episodes=(), is_full_season=False)
    if series.unparsed:
        return Reading(series, (), False, None)
    season = series.seasons[0] if len(series.seasons) == 1 else None
    # Whether a season is said that the numbers may not count within, and its number.
    doubted, number, parted = False, None, False
    loose = _loose_number(series) if anime else None
    if loose:
        # "S2 Part 2 - 05" reads as the season's pack: the number makes it one episode of it.
        words, episode = loose
        doubted = parted = bool(_PARTED.search(words))
        number = season
        series = replace(
            series,
            seasons=() if parted else series.seasons,
            episodes=() if parted else (episode,),
            absolute_episodes=(episode,),
            is_full_season=False,
        )
    elif anime and not (series.seasons or series.part) and (said := _later_season(series, own)):
        doubted, number = True, _season_number(said)
        parted = bool(_PARTED.search(series.title))
        if number and series.absolute_episodes and not parted:
            # A number beside a numbered season is read as one beside "S2".
            series = replace(series, seasons=(number,), episodes=series.absolute_episodes)
        listed = max(map(scene_season, episodes), default=0)
        season = listed if number is None else number
    if series.part:
        # A part counts the show's episodes only right after the show's name: an id does not
        # tell it from a part of a story.
        unsure = series.normalized_title not in own | {normalize_title(a) for a in aliases}
    else:
        unsure = doubted and not series.seasons and _open(series, number, episodes)
    ids = () if unsure else _episode_ids(series, episodes, anime=anime)
    return Reading(series, ids, unsure, season)


def _later_season(series: ParsedSeries, own: set[str]) -> re.Match[str] | None:
    """The words of the title that say a later season, and are not the show's own name."""
    said = _LATER_SEASON.search(series.title)
    if series.normalized_title in own or said is None:
        return None
    return None if normalize_title(series.title[: said.end()]) in own else said


def _loose_number(series: ParsedSeries) -> tuple[str, int] | None:
    """The words and the episode's number that follow the one season *series* reads as a pack of;
    None where it is no pack, or no episode's number follows."""
    if not (series.is_full_season and len(series.seasons) == 1):
        return None
    found = _LOOSE_NUMBER.match(series.after)
    if found is None or _NUMBERS_ELSE.search(found["words"]):
        return None
    return found["words"], int(found["dashed"] or found["padded"])


def _season_number(said: re.Match[str]) -> int | None:
    """The number of the season *said*; None for a final one."""
    digits = said["number"] or said["nth"] or said["short"]
    word = (said["word"] or said["numeral"] or "").lower()
    return int(digits) if digits else _SEASON_WORDS.get(word)


def _open(series: ParsedSeries, season: int | None, episodes: tuple[Episode, ...]) -> bool:
    """Whether numbers that cannot be counted within *season*, a final one (None) or one with
    a part of its own, leave open which episodes they are.

    They are read through the show only where that lands in the season said and the season does
    not have them too. A final season is the last one listed, and only for numbers too high to
    count within it.
    """
    if season is None:
        season = max(map(scene_season, episodes), default=0)
        listed = sum(scene_season(e) == season for e in episodes)
        if min(series.absolute_episodes, default=0) <= listed + _COUR:
            return True
    elif all(_in_season(season, (n,), episodes) for n in series.absolute_episodes):
        return True
    return any(scene_season(e) != season for e in _through(series, episodes))


def _episode_ids(
    series: ParsedSeries, episodes: tuple[Episode, ...], *, anime: bool
) -> tuple[int, ...]:
    if anime and series.absolute_episodes:
        found = _through(series, episodes)
        if series.seasons:
            found = _settle(series, episodes, found)
    elif series.is_full_season or series.is_multi_season:
        # An episode the scene places in another season belongs to that season's pack.
        found = [e for e in episodes if scene_season(e) in series.seasons]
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


def scene_season(episode: Episode) -> int:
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
    return through if all(scene_season(e) == season for e in through) else []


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
