"""Whether the engine would take a release for a title, and every reason it would not.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
DecisionEngine/Specifications/*.cs and the title and id matching of Parser/ParsingService.cs,
Copyright (c) Team Sonarr and Team Radarr, GPL-3.0. Kept: raw disk, the profile's qualities,
hardcoded subtitles, 3D, extras,
refused terms, Dolby Vision, language and size, sample, title and episode match, season packs,
monitored, queue, upgrade, same-group repacks, blocklist and free space. Left out: torrent,
delay and indexer-flag checks. Deliberate differences: an overlap with an active
grab refuses even an upgrade (one grab per episode at a time), and the checks are pure, so
the blocklist and the free space come in from the caller.

A release that is not this title's, or names no episode of it, gets that one rejection and no
other; past that every rule that refuses is listed. Only the comparison with a file already
there is ``EXISTING_FILE``: everything else stops a grab with ``replace_existing`` too.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from mediaman.domain.engine.api import Kind, RejectionKind
from mediaman.domain.engine.decide.candidate import ids_agree, imdb_number
from mediaman.domain.engine.decide.rank import name_key
from mediaman.domain.engine.decide.types import (
    Candidate,
    KnownName,
    Reason,
    Refusal,
    TitleContext,
    Verdict,
)
from mediaman.domain.engine.decide.whose import length_would_tell
from mediaman.domain.engine.release.parse_movie import ParsedMovie, normalise_title
from mediaman.domain.engine.release.parse_tv import normalize_title
from mediaman.domain.engine.release.parsed import unfit_after
from mediaman.domain.engine.release.profile import PREFERRED_LANGUAGE_SCORE, QualityProfile
from mediaman.domain.engine.release.quality_parse import is_show_disc
from mediaman.domain.engine.release.upgrade import Standing, is_upgrade

_MB = 1024 * 1024
#: A release named "sample" and smaller than this is a sample, not the episode or film.
SAMPLE_MAX_BYTES = 70 * _MB
#: What must stay free on the disk once the release has landed.
MIN_FREE_AFTER_BYTES = 100 * _MB
EARLIEST_YEAR = 1800
# Sonarr's and Radarr's raw disc names, and the disc tags their TV quality parser does not read.
_RAW_DISC = (
    re.compile(r"dis[ck][-_. ]\d+[-_. ](?:(?:480|720|1080|2160)[ip][-_. ])?Blu-?ray", re.I),
    re.compile(r"(?:(?:480|720|1080|2160)[ip]|)[-_. ]full[-_. ]Blu-?ray", re.I),
    re.compile(r"\d?x?M?DVD-?[R59](?![a-z\d])", re.I),
    re.compile(r"\b(?:BR[-_. ]?DISK|BDMV|BD[-_. ]?ISO|(?:BD|UHD)[-_. ]?(?:25|50|66|100))\b", re.I),
)

_PROFILE = RejectionKind.PROFILE


def evaluate(
    candidate: Candidate, ctx: TitleContext, *, blocklisted: bool, free_bytes: int | None
) -> Verdict:
    """The verdict on *candidate* for the title of *ctx*.

    *blocklisted* says whether the blocklist holds it, as ``state.is_blocklisted`` answers
    for its name, guid, indexer and ``published_at``. *free_bytes* is what the title's disk
    has free less what downloads already on their way there will take; None skips the check.
    """
    identity = _identity(candidate, ctx)
    if identity is not None:
        return Verdict(candidate, (identity,))
    found = [
        *_raw_disc(candidate),
        *_unfit(candidate, ctx),
        *_profile(candidate, ctx),
        *_sample(candidate),
        *_packs(candidate, ctx),
        *_wanted(candidate, ctx),
        *_upgrade(candidate, ctx),
    ]
    if blocklisted:
        found.append(
            Refusal(RejectionKind.BLOCKLISTED, "a download of it failed before", Reason.BLOCKLISTED)
        )
    if free_bytes is not None and free_bytes - candidate.size_bytes < MIN_FREE_AFTER_BYTES:
        found.append(Refusal(_PROFILE, "not enough free space to import it", Reason.NO_SPACE))
    return Verdict(candidate, tuple(found))


def faults(candidate: Candidate) -> list[Refusal]:
    """What refuses the release for any title and profile: a raw disc, a copy that is not the
    picture asked for, a sample."""
    unfit = candidate.parsed.unfit
    return [
        *_raw_disc(candidate),
        *([Refusal(_PROFILE, unfit, Reason.UNFIT)] if unfit else []),
        *_sample(candidate),
    ]


def _slots(candidate: Candidate, ctx: TitleContext) -> tuple[int, ...]:
    return candidate.episode_ids if ctx.unit.kind == "tv" else (ctx.unit.title_id,)


# --- Is it this title's? --------------------------------------------------


def _identity(candidate: Candidate, ctx: TitleContext) -> Refusal | None:
    parsed = candidate.parsed
    if parsed.unparsed:
        return Refusal(_PROFILE, "its name could not be read", Reason.UNPARSED)
    # An id the indexer tags the post with beats its name either way: it stands in for a
    # name that does not match, and a different one refuses a name that does.
    ids = ids_agree(candidate.item, ctx.unit.kind, ctx.tmdb_id, ctx.tvdb_id, ctx.imdb_id)
    if ids is None:
        ids = _title_matches(candidate, ctx)
    if not ids:
        return Refusal(_PROFILE, "it is another title", Reason.WRONG_TITLE)
    if (other := candidate.whose.other) and ctx.show:
        return Refusal(_PROFILE, f"it is {other.label}, not {ctx.show.label}", Reason.WRONG_TITLE)
    if ctx.unit.kind == "movie":
        return None
    if not candidate.episode_ids:
        return Refusal(_PROFILE, "it holds no episode of this show", Reason.NO_EPISODE)
    season = ctx.unit.season
    seasons = {e.season for e in ctx.episodes if e.id in candidate.episode_ids}
    if season is not None and season not in seasons:
        return Refusal(_PROFILE, f"it is not of season {season}", Reason.WRONG_SEASON)
    return None


def year_fits(
    year: int,
    film_year: int,
    release_years: frozenset[int],
    namesake_years: frozenset[int] | None,
) -> bool:
    """Whether a release named with *year* can be of the film of *film_year*: in its own year,
    or in the one before or after when that is one of *release_years*, the years of the film's
    premiere and cinema dates, and *namesake_years*, the years of the other films known by its
    name, has none within a year of *year*; None says those are not known."""
    if year == film_year:
        return True
    return (
        abs(year - film_year) == 1
        and year in release_years
        and namesake_years is not None
        and all(abs(year - other) > 1 for other in namesake_years)
    )


def names_meant(
    found: Iterable[KnownName], kind: Kind, year: int, season: int | None
) -> set[KnownName]:
    """Of the names *found* under the name of a release, those it can mean by its *year* (0 for
    none) and *season*. It is of a title for certain only where all of them are that title's."""
    found = {n for n in found if n.season is None or n.season == season}
    named = {n for n in found if year < EARLIEST_YEAR or n.year is None or n.year == year}
    # No title of that year: a film may be posted a year off, which the decision rules on.
    return named or {n for n in found if kind == "movie" and n.year and abs(n.year - year) == 1}


def _is_anothers(alias: str, ctx: TitleContext, year: int, season: int | None) -> bool:
    """Whether a release of that name may be another title's of the library."""
    others = ctx.shared.get(alias)
    if not others:
        return False
    ours = KnownName(ctx.unit.kind, ctx.unit.title_id, ctx.year)
    meant = names_meant({ours, *others}, ctx.unit.kind, year, season)
    return {n.title_id for n in meant} != {ours.title_id}


def _title_matches(candidate: Candidate, ctx: TitleContext) -> bool:
    parsed = candidate.parsed
    season = None
    if parsed.movie is not None:
        normalise = normalise_title
        titles = (parsed.movie.title, *parsed.movie.alternative_titles)
        year = parsed.movie.year
    elif parsed.series is not None:
        normalise = normalize_title
        titles = (parsed.series.title,)
        year = parsed.series.year or 0
        if len(parsed.series.seasons) == 1:
            season = parsed.series.seasons[0]
    else:
        return False
    by_id = parsed.movie is not None and _names_the_film(parsed.movie, ctx)
    if (
        year >= EARLIEST_YEAR
        and ctx.year
        and not year_fits(year, ctx.year, ctx.release_years, ctx.namesake_years)
        and not by_id
    ):
        return False
    aliases = (a for a in ctx.aliases if by_id or not _is_anothers(a, ctx, year, season))
    known = {normalise(n) for n in (*ctx.names, *aliases)} - {""}
    offered = {normalise(t) for t in titles} - {""}
    # A title known with its year in it ("Example Show (2019)") is named that way too.
    if year >= EARLIEST_YEAR:
        offered |= {t + str(year) for t in offered}
    return bool(known & offered)


def _names_the_film(parsed: ParsedMovie, ctx: TitleContext) -> bool:
    """Whether the release's name carries one of the film's own ids."""
    imdb = imdb_number(parsed.imdb_id)
    return (parsed.tmdb_id != 0 and parsed.tmdb_id == ctx.tmdb_id) or (
        imdb is not None and imdb == imdb_number(ctx.imdb_id)
    )


# --- The release itself ---------------------------------------------------


def _profile(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    why = _profile_rejection(ctx.merged, candidate, ctx)
    if why is None:
        return []
    # Only the title's overrides refuse it when the library's profile alone would take it.
    refused_anyway = _profile_rejection(ctx.profile, candidate, ctx) is not None
    kind = _PROFILE if refused_anyway else RejectionKind.OVERRIDE
    return [Refusal(kind, why, Reason.PROFILE)]


def _profile_rejection(
    profile: QualityProfile, candidate: Candidate, ctx: TitleContext
) -> str | None:
    series = candidate.parsed.series
    special = series is not None and series.is_special
    runtime = None
    if not special:
        # Each episode's own length, else the show's: a double-length finale is twice the size.
        places = [(e.season, e.number) for e in ctx.episodes if e.id in candidate.episode_ids]
        runtime = ctx.show.runs(places) if ctx.show else None
        if runtime is None and ctx.runtime_minutes:
            runtime = ctx.runtime_minutes * max(1, len(candidate.episode_ids))
    return profile.rejection(
        candidate.parsed.name,
        candidate.quality,
        languages=list(candidate.languages),
        dolby_vision=candidate.dolby_vision,
        original_language=ctx.original_language,
        size_mb=candidate.size_bytes / _MB if candidate.size_bytes else None,
        runtime_minutes=runtime,
    )


def _raw_disc(candidate: Candidate) -> list[Refusal]:
    series = candidate.parsed.series
    # A disc holds several episodes, so one that is named alone is a file, however it is tagged.
    several = series is not None and not (
        series.episodes or series.absolute_episodes or series.part or series.air_date
    )
    if any(rx.search(candidate.name) for rx in _RAW_DISC) or (
        several and is_show_disc(candidate.name)
    ):
        return [Refusal(_PROFILE, "it is a raw Blu-ray or DVD disc", Reason.PROFILE)]
    return []


def _unfit(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    why = candidate.parsed.unfit
    if why is None and not _title_matches(candidate, ctx):
        # An id vouched for a name we do not know: judge what follows the title we do.
        known = (*ctx.names, *ctx.aliases)
        why = next(filter(None, (unfit_after(candidate.parsed, t) for t in known)), None)
    return [Refusal(_PROFILE, why, Reason.UNFIT)] if why else []


def _sample(candidate: Candidate) -> list[Refusal]:
    if "sample" in candidate.name.lower() and candidate.size_bytes < SAMPLE_MAX_BYTES:
        return [Refusal(_PROFILE, "it is a sample", Reason.SAMPLE)]
    return []


def _packs(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    series = candidate.parsed.series
    if series is None:
        return []
    if series.is_multi_season:
        return [Refusal(_PROFILE, "a pack of several seasons is not taken", Reason.MULTI_SEASON)]
    held = set(candidate.episode_ids)
    if series.is_full_season and any(not e.aired for e in ctx.episodes if e.id in held):
        return [Refusal(_PROFILE, "a season pack before the season has aired", Reason.NOT_AIRED)]
    return []


# --- The title's state ----------------------------------------------------


def _wanted(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    slots = _slots(candidate, ctx)
    found = []
    if any(s in ctx.evicted for s in slots):
        found.append(Refusal(_PROFILE, "it was removed on purpose", Reason.EVICTED))
    elif not all(s in ctx.wanted for s in slots):
        found.append(Refusal(_PROFILE, "not everything it holds is wanted", Reason.NOT_WANTED))
    if any(s in ctx.active for s in slots):
        found.append(Refusal(_PROFILE, "a download already covers it", Reason.QUEUED))
    return found


def _upgrade(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    """Every file it would replace must be worth replacing (Sonarr's season pack rule "all"), and
    none is by the release it came from, whatever is stored of it: that would bring it back."""
    offered = Standing(
        quality=candidate.quality,
        revision=candidate.revision,
        score=ctx.merged.language_score(list(candidate.languages), ctx.original_language),
        release_group=candidate.parsed.release_group,
    )
    for slot in _slots(candidate, ctx):
        current = ctx.standings.get(slot)
        if current is None:
            continue
        if current.left_alone:
            text = "whether the file there is this show's is a person's to say"
            return [Refusal(RejectionKind.EXISTING_FILE, text, Reason.NOT_AN_UPGRADE)]
        own = name_key(current.release_name or "") == name_key(candidate.name)
        stopped = slot in ctx.stopped
        better = is_upgrade(ctx.merged, current, offered, series_type=ctx.series_type)
        if better and not stopped and not own and not _cannot_tell(candidate, ctx):
            continue
        text = "it is no better than the file already there"
        if stopped:
            text = "a person stopped another copy of the file already there"
        elif own:
            text = "it is the release the file already there came from"
        elif better:
            text = "it may be of another show of that name, which nothing in it would tell"
        elif current.score >= PREFERRED_LANGUAGE_SCORE > offered.score:
            text = "it is not in the preferred language, as the file already there is"
        elif current.language_open and offered.score < 0:
            text = "it is not in the preferred language, as the file already there may be"
        elif (
            offered.revision.is_repack
            and offered.quality == current.quality
            and offered.revision > current.revision
            and not _same_group(offered, current)
        ):
            text = "a repack from another group than the file already there"
        return [Refusal(RejectionKind.EXISTING_FILE, text, Reason.NOT_AN_UPGRADE)]
    return []


def _cannot_tell(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether the release may be a namesake's as well as this show's, and the length of the video
    would not show it to be the namesake's: no file is given up for one."""
    if ctx.show is None or not candidate.whose.among:
        return False
    places = [(e.season, e.number) for e in ctx.episodes if e.id in candidate.episode_ids]
    return not length_would_tell(ctx.show, places, candidate.whose.among)


def _same_group(a: Standing, b: Standing) -> bool:
    x, y = a.release_group, b.release_group
    return x is not None and y is not None and x.lower() == y.lower()
