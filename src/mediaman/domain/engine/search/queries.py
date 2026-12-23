"""What to ask the indexers for in one search.

A movie is searched by its ids. Each season of a show is searched by its ids too: one query
for the season when two or more of its episodes are searched for, so season packs come back,
and one query for each of those episodes while there are at most ``EPISODE_QUERY_CAP`` of them;
past that the season query alone answers for them. An anime is
also searched by its name, and by each episode's absolute number, since anime posts are often
named only that way. A show whose posts are named by the day its episodes aired is asked for by
the year too, as by a season, and by the day, as by an episode, which is how indexers take them.
Indexers number episodes as the scene does, so the scene's numbers are asked for where they are
known. The title's name rides along with every id query, for an indexer that can search by no id.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable
from dataclasses import replace

from mediaman.domain.engine.decide.profiles import is_below_cutoff
from mediaman.domain.engine.decide.specs import year_fits
from mediaman.domain.engine.decide.types import Episode, TitleContext
from mediaman.domain.engine.decide.whose import as_posted
from mediaman.domain.engine.indexers.newznab import SearchKind
from mediaman.domain.engine.indexers.search import SearchRequest
from mediaman.domain.engine.release.parse_movie import LATIN_SPELT

EPISODE_QUERY_CAP = 4

_APOSTROPHES = str.maketrans("", "", "'’‘`´ʼ")
#: A number written in groups of three, which posts write as one.
_GROUPED = re.compile(r"(?<![\d.,])\d{1,3}(?:[,.]\d{3})+(?!\d)")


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
    if file is None:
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


def episode_queries(ctx: TitleContext, episodes: Collection[Episode]) -> list[SearchRequest]:
    """Each season's query (when it has two or more of *episodes*) first, then an anime's name
    and absolute-number queries, then one for each episode of a season with no more than
    ``EPISODE_QUERY_CAP`` of them. The order is what a search keeps when it must cut."""
    held = _by_season(episodes)
    found = [_tv(ctx, season) for season, numbers in held if len(numbers) >= 2]
    if ctx.series_type == "anime":
        found += _anime(ctx, sorted(episodes, key=_scene))
    found += [
        _tv(ctx, season, number)
        for season, numbers in held
        if len(numbers) <= EPISODE_QUERY_CAP
        for number in numbers
    ]
    return _unique(found)


def season_queries(ctx: TitleContext, episodes: Iterable[Episode]) -> list[SearchRequest]:
    """One query for each season *episodes* fall in, with an anime's name query."""
    found: list[SearchRequest] = []
    for season, _ in _by_season(episodes):
        found.append(_tv(ctx, season))
        if ctx.series_type == "anime":
            found += _anime(ctx, [])
    return _unique(found)


def every_query(ctx: TitleContext, episodes: Collection[Episode]) -> list[SearchRequest]:
    """Every query by which a search can have found a release of *episodes*, or of the film, however
    many others were searched for with them."""
    if ctx.unit.kind == "movie":
        found = [movie_query(ctx), *name_queries(ctx, ()), *other_name_queries(ctx, ())]
        return _unique([*found, *filter(None, [yearless_movie_query(ctx)])])
    found = [*season_queries(ctx, episodes)]
    for e in episodes:
        found += [
            *episode_queries(ctx, [e]),
            *name_queries(ctx, [e]),
            *other_name_queries(ctx, [e]),
        ]
    # By a name a season is asked for as one where several of its episodes are.
    found += [replace(r, episode=None) for r in found if r.season is not None and r.ids is None]
    return _unique(found)


def is_for(request: SearchRequest, episodes: Iterable[Episode]) -> bool:
    """Whether *request* asks for any of *episodes*; one that names no season always may."""
    return request.season is None or any(
        request.season == season and request.episode in (None, number)
        for e in episodes
        for season, number in _asked(e)
    )


def single_queries(
    ctx: TitleContext, episodes: Iterable[Episode], turn: int, seasons: Collection[int | None]
) -> list[SearchRequest]:
    """One query each for ``EPISODE_QUERY_CAP`` of *episodes* in *seasons*, others each *turn*."""
    ordered = [
        (season, number)
        for season, numbers in _by_season(episodes)
        if season in seasons
        for number in numbers
    ]
    start = turn * EPISODE_QUERY_CAP % len(ordered) if ordered else 0
    return [_tv(ctx, *asked) for asked in (ordered[start:] + ordered[:start])[:EPISODE_QUERY_CAP]]


def name_queries(ctx: TitleContext, episodes: Iterable[Episode]) -> list[SearchRequest]:
    """The movie, or each season *episodes* fall in, asked for by its name and no id: an indexer
    asked by an id leaves out the posts that carry none."""
    if not _name(ctx):
        return []
    if ctx.unit.kind == "movie":
        return [replace(movie_query(ctx), ids=None)]
    return [
        replace(_tv(ctx, season, numbers[0] if len(numbers) == 1 else None), ids=None)
        for season, numbers in _by_season(episodes)
    ]


def other_name_queries(ctx: TitleContext, episodes: Iterable[Episode]) -> list[SearchRequest]:
    """The movie, or the season of *episodes*, asked for by the first of the other names it is
    ``known_as``, for posts that do not carry its own, and by one plain spelling where an umlaut
    was written out or asterisks closed up: of its own name, else of that other one; none where
    neither could find more. An anime is asked for by the bare name, and one episode of it by the
    other name's absolute number too."""
    own = _words(_name(ctx))
    # Releases are named in Latin letters, and a name that holds every word of the title's own
    # finds nothing that one does not.
    language = ctx.original_language
    # A dotted name's joined spelling is only for reading posts.
    joined = _words(_sent(as_posted(ctx.names[0], language), language)) if ctx.names else set()
    other = next(
        (
            a
            for a in ctx.known_as
            if _is_latin(a) and not own <= (words := _words(_sent(a, language))) and words != joined
        ),
        None,
    )
    names = [] if other is None else [other]
    # Many posts only drop an umlaut, or part the letters as the title does.
    for name in (*ctx.names[:1], *names):
        plain = _sent(name.replace("*", " "))
        if plain != _sent(name, language):
            names.append(plain)
            break
    held = list(episodes)
    found: list[SearchRequest] = []
    for name in names:
        named = replace(ctx, names=(name,))
        if ctx.series_type == "anime":
            found += _anime(named, held if name == other and len(held) == 1 else [])
        else:
            found += name_queries(named, held)
    return _unique(found)


def _plain(name: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))


def _sent(name: str, language: str | None = None) -> str:
    """*name* as an indexer is asked for it: indexers match words as written, and post names
    carry no accents or punctuation."""
    # Most posts write a dotted name dotted, which its letters joined would not find.
    text = as_posted(name.translate(_APOSTROPHES), language, dotted=False).replace("&", " and ")
    text = _GROUPED.sub(lambda n: re.sub(r"[,.]", "", n[0]), text)
    # Letter by letter: decomposing the whole name would split Hangul and unvoice kana.
    spelt = (
        c if not (b := _plain(c).translate(LATIN_SPELT)) or not b.isascii() else b for c in text
    )
    kept = "".join(
        c if unicodedata.category(c)[0] in "LMN" or c in "\u200c\u200d" else " "
        for c in "".join(spelt)
    )
    return " ".join(kept.split()) or name.strip()


def _words(name: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", _plain(name).casefold()))


def _is_latin(name: str) -> bool:
    return not any(c.isalpha() and not c.isascii() for c in _sent(name))


def _name(ctx: TitleContext) -> str:
    return _sent(ctx.names[0], ctx.original_language) if ctx.names else ""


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


def _asked(e: Episode) -> list[tuple[int, int | str]]:
    """The season and number indexers know it by and, where its show is posted by date, the year
    and the day, which they take in place of those."""
    return [_scene(e), *((day.year, f"{day:%m/%d}") for day in e.asked_days)]


def _by_season(episodes: Iterable[Episode]) -> list[tuple[int, list[int | str]]]:
    """What the *episodes* are asked for by, season after season and then year after year."""
    seasons: dict[tuple[int, int], list[int | str]] = {}
    for e in sorted(episodes, key=_scene):
        for at, (season, number) in enumerate(_asked(e)):
            seasons.setdefault((min(at, 1), season), []).append(number)
    return [(season, numbers) for (_, season), numbers in sorted(seasons.items())]


def _tv(ctx: TitleContext, season: int, episode: int | str | None = None) -> SearchRequest:
    return SearchRequest(
        SearchKind.TV,
        ids=_ids(ctx, ("tvdbid", "imdbid", "tmdbid")),
        season=season,
        episode=episode,
        query=_name(ctx) or None,
    )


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
