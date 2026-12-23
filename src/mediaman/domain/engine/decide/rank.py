"""Which release to take: twins merged into one, the rest put in order, and the set that covers
the most wanted episodes.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
DecisionEngine/DownloadDecisionComparer.cs, Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.
Order, first difference wins: language (the one asked for, then the original; where that is
not known, a release that names another one last), a name that states a quality, a copy to take
only where there is no other (``specs.awkward``), a release group whose downloads are not mostly
dead, quality, a group that has not failed for the same episode or film, revision, which languages
a tie holds, Dolby Vision, then HDR (Dolby Vision that nothing else shows too goes after the rest),
episode count (a season pack outranks any other release, then a standard show prefers fewer
episodes and an anime more), lowest episode, indexer priority, age (under an hour, up to a day, up
to a week, then logarithmic buckets, newer first) and size (in 200 MB steps per episode, larger
first).
A release that may be another show's of the same name comes after all that are not, and of those
one tagged with the title's id first; one known by that id alone, where no other title has the name,
comes after those as good that say so themselves, a pack too.
Deliberate differences: torrent comparisons are gone, and one post that several indexers carry
is merged first, so it is one candidate with the others as fallbacks.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime
from math import log10

from mediaman.domain.engine.decide.reading import scene_season
from mediaman.domain.engine.decide.types import Candidate, GroupRecord, TitleContext
from mediaman.domain.engine.decide.whose import Says
from mediaman.domain.engine.release.quality import UNKNOWN, Source

#: A group is behind once so many of its downloads are dead and more than came.
_DEAD_PUTS_BEHIND = 2
#: A group with so many more dead than came is left out, but for what it posts from then on.
_DEAD_LEAVES_OUT = 8
#: Twins differ in size by at most this share of the larger, and in posting time by at most this.
TWIN_SIZE_TOLERANCE = 0.001
TWIN_WINDOW_SECONDS = 120
_SIZE_STEP = 200 * 1024 * 1024
_DOUBT = {Says.NOTHING: 2, Says.OTHER: 3, Says.WRONG_YEAR: 3}
_NOT_ALNUM = re.compile(r"[^a-z0-9]+")


def rank(candidates: Iterable[Candidate], ctx: TitleContext, *, now: datetime) -> list[Candidate]:
    """Best first, one candidate per post. ``now`` is a timezone-aware time, for the age."""
    merged = merge_twins(candidates)
    numbers = {e.id: (e.season, e.number) for e in ctx.episodes}
    return sorted(merged, key=lambda c: _key(c, ctx, numbers, now))


def merge_twins(candidates: Iterable[Candidate]) -> list[Candidate]:
    """One candidate per post: the same name once normalised, a size within 0.1% and a posting
    time within 2 minutes. The one on the best indexer leads and the others follow it as
    fallbacks. A release with no posting time is nobody's twin."""
    groups: list[list[Candidate]] = []
    # Only releases of one name can be twins, so no other group is compared with: a long show
    # keeps thousands of releases, and comparing each with all of them takes minutes.
    named: dict[str, list[list[Candidate]]] = {}
    for candidate in candidates:
        same_name = named.setdefault(name_key(candidate.name), [])
        for group in same_name:
            if _twins(group[0], candidate):
                group.append(candidate)
                break
        else:
            same_name.append([candidate])
            groups.append(same_name[-1])
    return [_merge(group) for group in groups]


def fills_gaps(c: Candidate, ctx: TitleContext) -> bool:
    """Whether *c* is a pack of which only part is brought in. Never one a person chose."""
    # Imported here: specs leads back to this module.
    from mediaman.domain.engine.decide.specs import chosen

    series = c.parsed.series
    if series is None or not c.season_pack or chosen(c, ctx):
        return False
    held = set(c.episode_ids)
    return any(scene_season(e) in series.seasons and e.id not in held for e in ctx.episodes)


def spares_titles(c: Candidate, ctx: TitleContext) -> bool:
    """Whether fewer than half the episodes of a pack that fills gaps are to come of it: all of it
    has to be fetched, and no title goes for so little."""
    series = c.parsed.series
    if series is None or not fills_gaps(c, ctx):
        return False
    return 2 * len(c.episode_ids) < sum(scene_season(e) in series.seasons for e in ctx.episodes)


def uncovered(c: Candidate, covered: set[int], ctx: TitleContext) -> Candidate | None:
    """*c* for what those taken, which hold *covered*, leave to it; None where it cannot go
    with them. Only a pack that fills gaps is cut down."""
    slots = c.episode_ids if ctx.unit.kind == "tv" else (ctx.unit.title_id,)
    if covered.isdisjoint(slots):
        return c
    if not fills_gaps(c, ctx):
        return None
    rest = tuple(e for e in c.episode_ids if e not in covered)
    return replace(c, episode_ids=rest) if rest else None


def best_set(ranked: Iterable[Candidate], ctx: TitleContext) -> list[Candidate]:
    """The candidates to grab for ``ctx``, taken from ``ranked`` (best first).

    A movie takes the best one. For a show, ``ranked`` is walked in order (a season pack is
    ahead of the singles it holds only when the ranking puts it there); a candidate is taken
    when it holds a wanted episode and shares no episode at all with one already taken.
    What brings an episode with no file is taken first, so that a better copy of one that is
    there does not shut out the only release of one that is missing. One that may be another
    show's brings what is left of it where a surer one is taken for a part. A pack that fills
    gaps takes only what all others leave, and so does one of several seasons, but where the
    others do not make up what it brings of the season searched: then it goes first.
    """
    ordered = list(ranked)
    if ctx.unit.kind == "movie":
        return ordered[:1]
    several = [bool(c.parsed.series and c.parsed.series.is_multi_season) for c in ordered]
    offered = {
        e for c, many in zip(ordered, several, strict=True) if not many for e in c.episode_ids
    }
    searched = {e.id for e in ctx.episodes if ctx.unit.season in (None, e.season)}
    ahead: list[Candidate] = []
    others: list[Candidate] = []
    last: list[Candidate] = []
    for c, many in zip(ordered, several, strict=True):
        if many and searched.intersection(c.episode_ids) - offered:
            ahead.append(c)
        else:
            (last if many or fills_gaps(c, ctx) else others).append(c)
    ordered = ahead + others
    taken: list[Candidate] = []
    covered: set[int] = set()
    missing = ctx.wanted - ctx.standings.keys()
    while pick := _first_for_missing(ordered, missing - covered, covered, ctx):
        taken.append(pick)
        covered.update(pick.episode_ids)
        ordered = [_beside(c, pick, ctx) for c in ordered]
    for candidate in ordered:
        held = set(candidate.episode_ids)
        if held & covered or not held & ctx.wanted:
            continue
        taken.append(candidate)
        covered |= held
    for candidate in last:
        left = uncovered(candidate, covered, ctx)
        if left is not None and not ctx.wanted.isdisjoint(left.episode_ids):
            taken.append(left)
            covered.update(left.episode_ids)
    return taken


def _beside(c: Candidate, taken: Candidate, ctx: TitleContext) -> Candidate:
    """*c* for what *taken*, a surer release than it, does not bring; as it is where *taken* is no
    surer, or brings none of it or all."""
    # Imported here: specs leads back to this module.
    from mediaman.domain.engine.decide.specs import a_surer_may_come

    rest = tuple(e for e in c.episode_ids if e not in taken.episode_ids)
    if not rest or len(rest) == len(c.episode_ids) or not a_surer_may_come(c, ctx):
        return c
    return replace(c, episode_ids=rest) if _doubt(taken, ctx) < _doubt(c, ctx) else c


def _first_for_missing(
    ordered: list[Candidate], missing: frozenset[int], covered: set[int], ctx: TitleContext
) -> Candidate | None:
    """The best candidate that brings some of *missing* and overlaps nothing in *covered*. One
    is passed over when taking it would leave a missing episode out of reach that can be had
    together with all it brings, from a release as sure to be the title's."""
    free = [c for c in ordered if covered.isdisjoint(c.episode_ids)]
    holders: dict[int, list[frozenset[int]]] = {episode: [] for episode in missing}
    doubts: dict[frozenset[int], tuple[int, bool]] = {}
    for c in free:
        held = frozenset(c.episode_ids)
        doubt = _doubt(c, ctx)
        doubts[held] = min(doubt, doubts.get(held, doubt))
    for held in doubts:
        for episode in held & missing:
            holders[episode].append(held)

    def passed_over(held: frozenset[int], doubt: tuple[int, bool]) -> bool:
        return any(
            sets
            and all(held & other for other in sets)
            and any(held & missing <= other and doubts[other] <= doubt for other in sets)
            for episode, sets in holders.items()
            if episode not in held
        )

    for candidate in free:
        held = frozenset(candidate.episode_ids)
        if held & missing and not passed_over(held, _doubt(candidate, ctx)):
            return candidate
    return None


def _twins(a: Candidate, b: Candidate) -> bool:
    """Whether two releases of the same name are one post."""
    return are_one_upload((a.size_bytes, a.published_at), (b.size_bytes, b.published_at))


def are_one_upload(a: tuple[int, str | None], b: tuple[int, str | None]) -> bool:
    """Whether two posts of one name, each its size and when it was posted, are one upload."""
    (size_a, at_a), (size_b, at_b) = a, b
    if abs(size_a - size_b) > max(size_a, size_b) * TWIN_SIZE_TOLERANCE or not (at_a and at_b):
        return False
    apart = datetime.fromisoformat(at_a) - datetime.fromisoformat(at_b)
    return abs(apart.total_seconds()) <= TWIN_WINDOW_SECONDS


def _merge(group: list[Candidate]) -> Candidate:
    ordered = sorted(group, key=lambda c: (c.indexer_priority, c.indexer_id, c.guid))
    lead, rest = ordered[0], ordered[1:]
    fallbacks: dict[tuple[int, str], Candidate] = {}
    for other in (*lead.fallbacks, *(x for c in rest for x in (c, *c.fallbacks))):
        if (other.indexer_id, other.guid) != (lead.indexer_id, lead.guid):
            fallbacks.setdefault((other.indexer_id, other.guid), replace(other, fallbacks=()))
    return replace(lead, fallbacks=tuple(fallbacks.values()))


def _doubt(c: Candidate, ctx: TitleContext) -> tuple[int, bool]:
    """How far the release may be another title's of the name, less than any for one a person
    chose, and whether only the indexer's id says that it is not."""
    # Imported here: specs leads back to this module.
    from mediaman.domain.engine.decide.specs import chosen, says_not, unsure

    tagged = int(says_not(c, ctx))
    return -1 if chosen(c, ctx) else _DOUBT.get(c.whose.says, tagged), unsure(c, ctx)


def behind(c: Candidate, ctx: TitleContext) -> bool:
    """Whether another group's release as good may go before *c*, as its group failed."""
    return _mostly_dead(c, ctx) or _failed_here(c, ctx)


def _mostly_dead(c: Candidate, ctx: TitleContext) -> bool:
    """Whether most downloads of the group of *c* for the title never arrived; such a release goes
    after a lesser one too. Never one a person chose."""
    # Imported here: specs leads back to this module.
    from mediaman.domain.engine.decide.specs import chosen

    record = _record(c, ctx)
    if record is None or chosen(c, ctx):
        return False
    return record.dead >= _DEAD_PUTS_BEHIND and record.dead > record.came


def _failed_here(c: Candidate, ctx: TitleContext) -> bool:
    """Whether a download of the group of *c* failed for one of what it brings: once says little
    of the group, so only among releases of one quality. Never one a person chose."""
    # Imported here: specs leads back to this module.
    from mediaman.domain.engine.decide.specs import chosen

    record = _record(c, ctx)
    if record is None or chosen(c, ctx):
        return False
    slots = c.episode_ids if ctx.unit.kind == "tv" else (ctx.unit.title_id,)
    return not record.failed.isdisjoint(slots)


def left_out(c: Candidate, ctx: TitleContext) -> bool:
    """Whether so many downloads of the group of *c* never arrived that only what it posted after
    the last of them is taken. Never one a person chose."""
    # Imported here: specs leads back to this module.
    from mediaman.domain.engine.decide.specs import chosen

    record = _record(c, ctx)
    if record is None or record.died is None or chosen(c, ctx):
        return False
    if record.dead - record.came < _DEAD_LEAVES_OUT:
        return False
    posted = _posted(c)
    return posted is None or posted <= datetime.fromisoformat(record.died)


def _record(c: Candidate, ctx: TitleContext) -> GroupRecord | None:
    slot = ctx.unit.title_id if ctx.unit.kind == "movie" else next(iter(c.episode_ids), None)
    return ctx.record_of((c.parsed.release_group or "").casefold(), slot)


def picture(c: Candidate, ctx: TitleContext) -> int:
    """2 for Dolby Vision with a picture behind it, 1 for HDR without it, -1 for Dolby Vision
    alone, which a screen without it shows in wrong colours, 0 for the rest."""
    if not (c.dolby_vision and ctx.merged.dolby_vision_allowed):
        return int(c.parsed.hdr)
    return 2 if c.parsed.hdr or c.quality.source is Source.BLURAY else -1


def _key(
    c: Candidate, ctx: TitleContext, numbers: dict[int, tuple[int, int]], now: datetime
) -> tuple[int | float | tuple[int, int], ...]:
    # Imported here: specs leads back to this module.
    from mediaman.domain.engine.decide.specs import awkward

    doubt, by_id = _doubt(c, ctx)
    quality = ctx.merged.rank(c.quality)
    languages = list(c.languages)
    lowest = min((numbers.get(i, (0, 0)) for i in c.episode_ids), default=(0, 0))
    count = len(c.episode_ids)
    return (
        # Of the shows of one name, a release that proves it is this one's goes first, whatever
        # its quality: the other show's may come in a better one. One with a year that is no
        # show's comes last.
        doubt,
        # The language comes before the picture: a dub is not watched however sharp it is.
        ctx.merged.sound(languages, ctx.original_language),
        ctx.merged.is_third(languages, ctx.original_language),
        # One that states no quality may be anything.
        c.quality == UNKNOWN,
        # Wrong colours beat a dub, but not any other copy that replaces one.
        bool(awkward(c, ctx)) or (picture(c, ctx) < 0 and not ctx.dubbed.isdisjoint(c.episode_ids)),
        _mostly_dead(c, ctx),
        -(quality if quality is not None else -1),
        _failed_here(c, ctx),
        -c.revision.real,
        -c.revision.version,
        -picture(c, ctx),
        *ctx.merged.language_tie(languages, ctx.original_language),
        by_id,
        not c.season_pack,
        -count if ctx.series_type == "anime" else count,
        lowest,
        c.indexer_priority,
        _age_bucket(c, now),
        -(round(c.size_bytes / _SIZE_STEP) * _SIZE_STEP // max(1, count)),
    )


def _age_bucket(c: Candidate, now: datetime) -> float:
    """Smaller is newer: Sonarr's usenet age buckets, negated."""
    posted = _posted(c)
    if posted is None:
        return float("inf")  # an unknown age is the oldest
    age = now - posted
    hours = age.total_seconds() / 3600
    if hours < 1:
        return -1000
    if hours <= 24:
        return -100
    if age.days <= 7:
        return -10
    return round(log10(age.days))  # whole days, rounded to even like Sonarr's Math.Round


def _posted(c: Candidate) -> datetime | None:
    return datetime.fromisoformat(c.published_at) if c.published_at else None


def name_key(name: str) -> str:
    """A release name once normalised: twins share it."""
    return _NOT_ALNUM.sub("", name.lower())
