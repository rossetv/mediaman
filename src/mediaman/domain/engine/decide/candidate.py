"""Read an indexer's item as a release for one title: its parse and the episodes it holds.

The numbers its name gives are read as reading.py says; one named by the day it aired is read by
``dated``.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime

from mediaman.domain.engine.api import Kind
from mediaman.domain.engine.decide.dated import aired_then
from mediaman.domain.engine.decide.reading import read_series, special_named
from mediaman.domain.engine.decide.types import Candidate, TitleContext
from mediaman.domain.engine.decide.whose import Says, Whose, partly_titled, whose_film, whose_name
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.release.parse_tv import ParsedSeries
from mediaman.domain.engine.release.parsed import ParsedRelease, parse_release, unfit_after


def build_candidate(
    item: NewznabItem, ctx: TitleContext, *, indexer_priority: int = 0
) -> Candidate:
    parsed = parse_release(item.title, ctx.unit.kind, ctx.series_type)
    series = parsed.series
    episode_ids: tuple[int, ...] = ()
    if (
        series is not None
        and series.unparsed
        and (special := special_named(parsed.name, (*ctx.names, *ctx.aliases), ctx.episodes))
    ):
        parsed, series = replace(parsed, series=special), special
        parsed = replace(parsed, unfit=parsed.unfit or unfit_after(parsed, special.title))
    if series is not None:
        read = read_series(
            series,
            names=ctx.names,
            aliases=ctx.aliases,
            episodes=ctx.episodes,
            anime=ctx.series_type == "anime",
        )
        series, episode_ids = read.series, read.episode_ids
        parsed = replace(parsed, series=series)
        if series.air_date and not read.unsure:
            episode_ids = _aired_id(series, ctx)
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
        open_ = named.loose or (named.says is not Says.OURS and named.other is None)
        if open_ and named.torn is None:
            theirs = partly_titled(parsed.series, ctx.show, places, named.among)
            named = Whose(Says.OTHER, theirs, sign=True) if theirs else named
    else:
        return Whose()
    # Indexers often tag a post by its name alone: what the name leaves open, an id only makes more
    # likely (``says_not``).
    if tagged and named.other is None:
        return Whose(among=named.among, sign=named.sign)
    return named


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


def _aired_id(series: ParsedSeries, ctx: TitleContext) -> tuple[int, ...]:
    """The episode a name gives by the day it aired; none where that leaves it open."""
    ids = {(e.season, e.number): e.id for e in ctx.episodes}
    told = ctx.show.episodes if ctx.show else {}
    here = {place: t for place, t in told.items() if place in ids}
    by_date = any(e.asked_days for e in ctx.episodes)
    found = aired_then(series, here, by_date=by_date, daily=ctx.daily)
    return (ids[found[0]],) if len(found) == 1 else ()
