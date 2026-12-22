"""What to ask the indexers for in one search.

A movie is searched by its ids. Each season of a show is searched by its ids too: one query
for the season when two or more of its episodes are searched for, so season packs come back,
and one query for each of those episodes while there are at most ``EPISODE_QUERY_CAP`` of them;
past that the season query alone answers for them. An anime is
also searched by its name, and by each episode's absolute number, since anime posts are often
named only that way. Indexers number
episodes as the scene does, so the scene's numbers are asked for where they are known. The
title's name rides along with every id query, for an indexer that can search by no id.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable

from mediaman.domain.engine.decide.profiles import is_below_cutoff
from mediaman.domain.engine.decide.specs import year_fits
from mediaman.domain.engine.decide.types import Episode, TitleContext
from mediaman.domain.engine.indexers.newznab import SearchKind
from mediaman.domain.engine.indexers.search import SearchRequest

EPISODE_QUERY_CAP = 4


def searched_episodes(ctx: TitleContext, aired: Collection[int]) -> list[Episode]:
    """The episodes of the unit a search is for: in *aired* (those that have aired, without the
    day's allowance a season pack has), wanted, not evicted, not already being downloaded, and
    with no file or one below the cutoff."""
    season = ctx.unit.season
    return [
        e
        for e in ctx.episodes
        if (season is None or e.season == season)
        and e.id in aired
        and e.id in ctx.wanted
        and e.id not in ctx.evicted
        and e.id not in ctx.active
        and _wants_better(ctx, e.id)
    ]


def _wants_better(ctx: TitleContext, slot: int) -> bool:
    file = ctx.standings.get(slot)
    if file is None or file.doubtful:
        return True
    return not file.left_alone and is_below_cutoff(ctx.merged, file.quality)


def movie_query(ctx: TitleContext) -> SearchRequest:
    name = _name(ctx)
    text = f"{name} {ctx.year}" if name and ctx.year else name
    return SearchRequest(SearchKind.MOVIE, ids=_ids(ctx, ("imdbid", "tmdbid")), query=text or None)


def yearless_movie_query(ctx: TitleContext) -> SearchRequest | None:
    """The film asked for by its name alone, where it may be posted a year off and the words
    with its year would leave that post out; None otherwise. It carries no id, so an indexer
    that searches by ids is asked by the words too."""
    name = _name(ctx)
    if not (
        name
        and ctx.year
        and any(
            year_fits(year, ctx.year, ctx.release_years, ctx.namesake_years)
            for year in (ctx.year - 1, ctx.year + 1)
        )
    ):
        return None
    return SearchRequest(SearchKind.MOVIE, query=name)


def episode_queries(ctx: TitleContext, episodes: Iterable[Episode]) -> list[SearchRequest]:
    """Each season's query (when it has two or more of *episodes*) first, then an anime's name
    and absolute-number queries, then one for each episode of a season with no more than
    ``EPISODE_QUERY_CAP`` of them. The order is what a search keeps when it must cut."""
    seasons = _by_scene_season(episodes)
    found = [_tv(ctx, season) for season, held in seasons.items() if len(held) >= 2]
    if ctx.series_type == "anime":
        found += _anime(ctx, [e for held in seasons.values() for e in held])
    found += [
        _episode(ctx, e)
        for held in seasons.values()
        if len(held) <= EPISODE_QUERY_CAP
        for e in held
    ]
    return _unique(found)


def season_queries(ctx: TitleContext, episodes: Iterable[Episode]) -> list[SearchRequest]:
    """One query for each season *episodes* fall in, with an anime's name query."""
    found: list[SearchRequest] = []
    for season in _by_scene_season(episodes):
        found.append(_tv(ctx, season))
        if ctx.series_type == "anime":
            found += _anime(ctx, [])
    return _unique(found)


def _name(ctx: TitleContext) -> str:
    return ctx.names[0].strip() if ctx.names else ""


def _ids(ctx: TitleContext, kinds: tuple[str, ...]) -> dict[str, int | str]:
    known: dict[str, int | str | None] = {
        "tvdbid": ctx.tvdb_id,
        "imdbid": ctx.imdb_id,
        "tmdbid": ctx.tmdb_id,
    }
    return {k: v for k in kinds if (v := known[k]) is not None and v != ""}


def _scene(e: Episode) -> tuple[int, int]:
    if e.scene_season is not None and e.scene_number is not None:
        return e.scene_season, e.scene_number
    return e.season, e.number


def _by_scene_season(episodes: Iterable[Episode]) -> dict[int, list[Episode]]:
    seasons: dict[int, list[Episode]] = {}
    for e in sorted(episodes, key=_scene):
        seasons.setdefault(_scene(e)[0], []).append(e)
    return seasons


def _tv(ctx: TitleContext, season: int, episode: int | None = None) -> SearchRequest:
    return SearchRequest(
        SearchKind.TV,
        ids=_ids(ctx, ("tvdbid", "imdbid", "tmdbid")),
        season=season,
        episode=episode,
        query=_name(ctx) or None,
    )


def _episode(ctx: TitleContext, e: Episode) -> SearchRequest:
    return _tv(ctx, *_scene(e))


def _anime(ctx: TitleContext, episodes: Iterable[Episode]) -> list[SearchRequest]:
    # No ids: given one the indexer searches by it and the name is never sent.
    name = _name(ctx)
    if not name:
        return []
    found = [SearchRequest(SearchKind.ANIME, query=name)]
    for e in episodes:
        number = e.scene_absolute if e.scene_absolute is not None else e.absolute
        if number is not None:
            found.append(SearchRequest(SearchKind.ANIME, query=f"{name} {number:02d}"))
    return found


def _unique(requests: list[SearchRequest]) -> list[SearchRequest]:
    seen: set[tuple[object, ...]] = set()
    kept = []
    for r in requests:
        key = (r.kind, tuple(sorted((r.ids or {}).items())), r.season, r.episode, r.query)
        if key not in seen:
            seen.add(key)
            kept.append(r)
    return kept
