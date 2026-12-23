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
other; past that every rule that refuses is listed, each rule's first fault only unless *every*
one is asked for. Only the comparison with a file already
there is ``EXISTING_FILE``: everything else stops a grab with ``replace_existing`` too.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import islice

from mediaman.domain.engine.api import Kind, RejectionKind
from mediaman.domain.engine.decide.candidate import ids_agree, imdb_number
from mediaman.domain.engine.decide.rank import behind, left_out, name_key, picture
from mediaman.domain.engine.decide.reading import season_aside
from mediaman.domain.engine.decide.types import (
    Candidate,
    KnownName,
    Reason,
    Refusal,
    TitleContext,
    Verdict,
)
from mediaman.domain.engine.decide.whose import (
    Says,
    Show,
    fits,
    length_would_tell,
    names_another,
    same_words,
)
from mediaman.domain.engine.release import parsed as names
from mediaman.domain.engine.release.parse_movie import ParsedMovie, normalise_title
from mediaman.domain.engine.release.parse_tv import normalize_title
from mediaman.domain.engine.release.profile import PREFERRED_LANGUAGE_SCORE, QualityProfile
from mediaman.domain.engine.release.quality import (
    CINEMA_SOURCES,
    SDTV,
    UNKNOWN,
    Modifier,
    Source,
)
from mediaman.domain.engine.release.quality_parse import is_show_disc
from mediaman.domain.engine.release.upgrade import Standing, is_upgrade
from mediaman.domain.tv.cast.tracks import LANGUAGES
from mediaman.shared.time import parse_iso_utc

_MB = 1024 * 1024
#: A release named "sample" and smaller than this is a sample, not the episode or film.
SAMPLE_MAX_BYTES = 70 * _MB
#: What must stay free on the disk once the release has landed.
MIN_FREE_AFTER_BYTES = 100 * _MB
EARLIEST_YEAR = 1800
#: How large a post is against the one file it holds.
_POST_LEAST, _POST_MOST = 0.95, 1.5
# Sonarr's and Radarr's raw disc names, and the disc tags their TV quality parser does not read.
_RAW_DISC = (
    re.compile(r"dis[ck][-_. ]\d+[-_. ](?:(?:480|720|1080|2160)[ip][-_. ])?Blu-?ray", re.I),
    re.compile(r"(?:(?:480|720|1080|2160)[ip]|)[-_. ]full[-_. ]Blu-?ray", re.I),
    re.compile(r"\d?x?M?DVD-?[R59](?![a-z\d])", re.I),
    re.compile(r"\b(?:BR[-_. ]?DISK|BDMV|BD[-_. ]?ISO|(?:BD|UHD)[-_. ]?(?:25|50|66|100))\b", re.I),
)

#: What numbers an episode, wherever it stands, and a season, after a year.
_EPISODE = re.compile(r"(?<![a-z0-9])S\d{1,3}[-_. ]?E\d{1,4}(?!\d)", re.I)
_SEASON = re.compile(
    r"(?<![a-z0-9])(?:S\d{2}|\d{1,2}x(?!26[456])\d{2,3}|Season[-_. ]?\d{1,2})(?![a-z0-9])", re.I
)

#: How long before the home date a disc or streaming copy may still be a real one.
_HOME_SOON = timedelta(days=14)
#: A guide may date weekly a season that all went online in one day, so only a post far older than
#: the air date is surely of something else.
_AIR_SLACK = timedelta(days=365)
_PROFILE = RejectionKind.PROFILE
_UNFIT = {
    names.SUBTITLE_PACK: Reason.SUBTITLE_PACK,
    names.HARDCODED: Reason.HARDCODED_SUBTITLES,
    names.THREE_D: Reason.THREE_D,
    names.UPSCALED: Reason.UPSCALED,
    names.PASSWORD: Reason.PASSWORD,
    names.PROGRAM: Reason.PROGRAM,
    names.EXTRAS: Reason.EXTRAS,
    names.PART_SEASON: Reason.PART_SEASON,
}
_RULES = {
    "never": Reason.RAW_DISC,
    "dv": Reason.DOLBY_VISION,
    "terms": Reason.REFUSED_WORD,
    "language": Reason.LANGUAGE,
    "small": Reason.TOO_SMALL,
    "big": Reason.SIZE,
}

#: A name that states no quality is taken once what it is of has been out this long, as a new one
#: is mostly a fake, and at a size a minute that an SD or HD copy can have.
_UNNAMED_AFTER = timedelta(days=30)
_UNNAMED_BOUNDS = (3, 150)
#: MB a minute under or over which no copy of a picture so many lines high is what it says.
_SIZE_BOUNDS = {720: (3, 150), 1080: (4, 300), 2160: (10, 500)}
#: MB a minute under which a copy is taken only where there is no other.
_THIN = {720: 5, 1080: 10, 2160: 25}
# The same for a codec that needs about half the room; at 4K nearly every copy is in one.
_THIN_LEAN = {720: 3, 1080: 6, 2160: 25}
_LEAN_CODEC = re.compile(r"(?<![a-z0-9])(?:x265|h[-_. ]?265|hevc|av1)(?![a-z0-9])", re.I)
# Anime groups that post the broadcast as it was; Erai-raws adds subtitles despite its name.
# Without the hyphen only "Raws" as written so: "Straws" is no raw.
_RAW_GROUP = re.compile(r"(?i:(?<!erai)-raws?)$|(?<![Ee]rai)(?<![Ee]rai-)(?:Raws|RAWS)$")
_RAW_TAG = re.compile(r"\[raw\]", re.I)
_FRENCH_SUBTITLES = re.compile(r"(?<![a-z0-9])(?:vostfr|subfrench)(?![a-z0-9])", re.I)


def evaluate(
    candidate: Candidate,
    ctx: TitleContext,
    *,
    blocklisted: bool,
    free_bytes: int | None,
    every: bool = False,
) -> Verdict:
    """The verdict on *candidate* for the title of *ctx*.

    *blocklisted* says whether the blocklist holds it, as ``state.is_blocklisted`` answers
    for its name, guid, indexer and ``published_at``. *free_bytes* is what the title's disk
    has free less what downloads already on their way there will take; None skips the check.
    With *every*, a rule that can refuse for more than one reason says each of them, not only the
    first, as a person looking at the copy is told them all.
    """
    identity = _identity(candidate, ctx)
    if identity is not None:
        return Verdict(candidate, (identity,))
    found = [
        *_raw_disc(candidate),
        *_unfit(candidate, ctx, every=every),
        *_profile(candidate, ctx, every=every),
        *_unnamed_quality(candidate, ctx),
        *_size(candidate, ctx),
        *_language(candidate, ctx),
        *only_picked(candidate, ctx),
        *_dead_group(candidate, ctx),
        *_sample(candidate),
        *_packs(candidate, ctx),
        *_too_early(candidate, ctx),
        *_wanted(candidate, ctx),
        *_upgrade(candidate, ctx, every=every),
    ]
    if blocklisted:
        found.append(
            Refusal(RejectionKind.BLOCKLISTED, "a download of it failed before", Reason.BLOCKLISTED)
        )
    if free_bytes is not None and free_bytes - candidate.size_bytes < MIN_FREE_AFTER_BYTES:
        text = "not enough free space to import it"
        found.append(Refusal(RejectionKind.ROOM, text, Reason.NO_SPACE))
    once: dict[Reason, Refusal] = {}
    for refusal in found:
        once.setdefault(refusal.reason, refusal)
    return Verdict(candidate, tuple(once.values()))


def faults(candidate: Candidate) -> list[Refusal]:
    """What refuses the release for any title and profile: a raw disc, a copy that is not the
    picture asked for, a sample."""
    unfit = candidate.parsed.unfit
    return [
        *_raw_disc(candidate),
        *([Refusal(_PROFILE, unfit, _UNFIT[unfit])] if unfit else []),
        *_sample(candidate),
    ]


def _slots(candidate: Candidate, ctx: TitleContext) -> tuple[int, ...]:
    return candidate.episode_ids if ctx.unit.kind == "tv" else (ctx.unit.title_id,)


# --- Is it this title's? --------------------------------------------------


def _identity(candidate: Candidate, ctx: TitleContext) -> Refusal | None:
    parsed = candidate.parsed
    if parsed.unparsed:
        return Refusal(_PROFILE, "its name could not be read", Reason.UNPARSED)
    if parsed.movie is not None and _is_an_episode(candidate, ctx):
        return Refusal(_PROFILE, "it is of a show, not the film", Reason.WRONG_TITLE)
    # An id the indexer tags the post with stands in for a name we do not know, unless that is
    # plainly another title's, and a different one refuses a name that matches.
    ids = _tagged(candidate, ctx)
    if ids is None:
        ids = _title_matches(candidate, ctx)
    elif ids:
        ids = not _names_another(candidate, ctx)
    if not ids:
        return Refusal(_PROFILE, "it is another title", Reason.WRONG_TITLE)
    # How long it runs may show that one that only starts with the other's title is this one.
    whose = candidate.whose
    said = whose.sign and chosen(candidate, ctx)  # a person knows better than a guide
    if (other := whose.other) and ctx.show and not whose.loose and not said:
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


def _tagged(candidate: Candidate, ctx: TitleContext) -> bool | None:
    return ids_agree(candidate.item, ctx.unit.kind, ctx.tmdb_id, ctx.tvdb_id, ctx.imdb_id)


def by_id_alone(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether nothing but the id the indexer tags the release with says that it is the title's."""
    return bool(_tagged(candidate, ctx)) and not (
        _name_known(candidate, ctx) or _is_a_season(candidate, ctx)
    )


def chosen(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether a person said that this very release is the title's."""
    if not ctx.chosen:
        return False
    return any((c.indexer_id, c.guid) in ctx.chosen for c in (candidate, *candidate.fallbacks))


def unsure(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether the release's name leaves open that it is another title's, and no person said that it
    is not."""
    return bool(doubt_of(candidate, ctx)) and not chosen(candidate, ctx)


def says_not(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether the release's name does not say which of the titles of that name it is of, whatever
    id it is tagged with, and no person did."""
    whose = candidate.whose
    return bool(whose.among) and not whose.sign and not chosen(candidate, ctx)


def _says_whose(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether the release's name says that it is the title's, or a person did."""
    if chosen(candidate, ctx):
        return True
    ours = candidate.whose.says is Says.OURS
    return ours and not says_not(candidate, ctx) and not by_id_alone(candidate, ctx)


def a_surer_may_come(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether another release may say what this one's name leaves open: its quality, or whose it
    is (``says_not``), of which none of a film says more than its year."""
    film = candidate.parsed.movie
    if candidate.quality == UNKNOWN and not chosen(candidate, ctx):
        return True  # one that states its quality
    return says_not(candidate, ctx) and not (film and film.year)


def hardly_bettered(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether no other release could be much better for the title: it is surely the title's, in
    the language asked for, of the largest picture the home takes and never upgraded for its
    quality."""
    merged, quality, series = ctx.merged, candidate.quality, candidate.parsed.series
    rank = merged.rank(quality)
    return (
        rank is not None
        # One of several seasons goes behind single ones, which a silent indexer may have.
        and not (series is not None and series.is_multi_season)
        and rank >= merged.cutoff_rank
        and quality.resolution >= merged.max_quality.resolution
        and not (unsure(candidate, ctx) or says_not(candidate, ctx) or behind(candidate, ctx))
        and not awkward(candidate, ctx)
        # Where the picture is that large, one with HDR is still to be had.
        and picture(candidate, ctx) >= int(quality.resolution >= 2160)
        and not merged.sound(list(candidate.languages), ctx.original_language)
    )


def doubt_of(candidate: Candidate, ctx: TitleContext) -> str:
    """Why the release's name leaves open that it is another title's, as a person is told after
    being asked whether it is this one; empty where it does not."""
    if among := candidate.whose.among:
        labels = list(dict.fromkeys(show.label for show in among))
        told = labels[:2] + (["another of the name"] if len(labels) > 2 else [])
        return f"its name could also mean {' or '.join(told)}"
    return "only the download site says so" if by_id_alone(candidate, ctx) else ""


def _is_an_episode(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether a name read as a film's numbers an episode or a season, which none of the film's
    own does."""
    movie, name = candidate.parsed.movie, candidate.parsed.name
    after = name[name.rfind(str(movie.year)) :] if movie and movie.year else ""
    if not (_EPISODE.search(name) or _SEASON.search(after)):
        return False
    return not any(rx.search(n) for n in (*ctx.names, *ctx.aliases) for rx in (_EPISODE, _SEASON))


def _names_another(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether the name of a release tagged with the title's id is another title's all the same,
    by its year or its words: indexers tag many a post by a name that is only like it."""
    series = candidate.parsed.series
    titles, year = _titles_and_year(candidate)
    known = (*ctx.names, *ctx.aliases)
    if same_words((f"{t} {year}" for t in titles), known):
        return False  # the title ends in a number that reads as a year
    seasons = tuple(series.seasons) if series is not None else ()
    ours = ctx.show or Show(ctx.names[0], ctx.year)
    if year >= EARLIEST_YEAR and not (
        ours.near(year, seasons)
        and (year == ctx.year or not any(o.year == year for o in candidate.whose.among))
    ):
        return True
    if _name_known(candidate, ctx):
        return False
    season = seasons[0] if len(seasons) == 1 else None
    if names_meant(ctx.known_elsewhere(titles), ctx.unit.kind, year, season):
        return True
    if _is_a_season(candidate, ctx):
        return False
    foreign = any(code not in ("en", "unknown") for code in candidate.languages)
    # A show is posted under the year of the season, which was seen to fit above.
    dated = year >= EARLIEST_YEAR and (series is not None or year == ctx.year)
    return all(names_another(t, known, dated=dated, foreign=foreign) for t in titles)


def _name_known(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether the release goes by a name of the title, whatever its year."""
    return _title_matches(candidate, replace(ctx, year=None)) or same_words(
        _titles_and_year(candidate)[0], (*ctx.names, *ctx.aliases)
    )


def _is_a_season(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether an anime's release goes by a name of the title and a later season it has."""
    titles = map(season_aside, _titles_and_year(candidate)[0])
    return (
        ctx.series_type == "anime"
        and bool(candidate.episode_ids)
        and same_words(titles, (*ctx.names, *ctx.aliases))
    )


def _titles_and_year(candidate: Candidate) -> tuple[tuple[str, ...], int]:
    movie, series = candidate.parsed.movie, candidate.parsed.series
    if movie is not None:
        return (movie.title, *movie.alternative_titles), movie.year
    return ((series.title,), series.year or 0) if series is not None else ((), 0)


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


def _is_anothers(
    alias: str, candidate: Candidate, ctx: TitleContext, year: int, season: int | None
) -> bool:
    """Whether a release of that name may be another title's of the library."""
    others = ctx.shared.get(alias)
    if not others:
        return False
    ours = KnownName(ctx.unit.kind, ctx.unit.title_id, ctx.year)
    meant = {n.title_id for n in names_meant({ours, *others}, ctx.unit.kind, year, season)}
    if meant == {ours.title_id}:
        return False
    # Its episodes may prove it this one's, where they were weighed against each of the others'.
    proved = candidate.whose.says is Says.OURS
    weighed = {show.series_id for show in ctx.namesakes}
    return not (proved and meant - {ours.title_id} <= weighed)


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
    aliases = (
        a
        for a in ctx.aliases
        if not _mark_unsaid(a, titles)
        and (by_id or not _is_anothers(a, candidate, ctx, year, season))
    )
    known = {normalise(n) for n in (*ctx.names, *aliases)} - {""}
    offered = {normalise(t) for t in titles} - {""}
    # A title known with its year in it ("Example Show (2019)") is named that way too.
    if year >= EARLIEST_YEAR:
        offered |= {t + str(year) for t in offered}
    return bool(known & offered)


def _mark_unsaid(alias: str, titles: Iterable[str]) -> bool:
    """Whether *alias* ends in the American mark where one of *titles* writes it as the word
    "Us", capital and small letter, in a name not all in lower case, and has no "US" besides."""
    if not alias.endswith("(US)"):
        return False
    rests = (re.subn(r"\bUs\b", "", t) for t in titles)
    return any(
        said and rest != rest.lower() and not re.search(r"\bUS\b", rest) for rest, said in rests
    )


def _names_the_film(parsed: ParsedMovie, ctx: TitleContext) -> bool:
    """Whether the release's name carries one of the film's own ids."""
    imdb = imdb_number(parsed.imdb_id)
    return (parsed.tmdb_id != 0 and parsed.tmdb_id == ctx.tmdb_id) or (
        imdb is not None and imdb == imdb_number(ctx.imdb_id)
    )


# --- The release itself ---------------------------------------------------


def _profile(candidate: Candidate, ctx: TitleContext, *, every: bool) -> list[Refusal]:
    found = _profile_refusals(ctx.merged, candidate, ctx)
    refused = list(islice(found, None if every else 1))
    if not refused:
        return []
    # Only the title's overrides refuse it for a rule the library's profile alone would pass.
    anyway = {reason for reason, _ in _profile_refusals(ctx.profile, candidate, ctx)}
    return [
        Refusal(
            _PROFILE if reason in anyway else RejectionKind.OVERRIDE,
            why,
            reason,
            _not_in(ctx) if reason is Reason.LANGUAGE else "",
        )
        for reason, why in refused
    ]


def _profile_refusals(
    profile: QualityProfile, candidate: Candidate, ctx: TitleContext
) -> Iterator[tuple[Reason, str]]:
    quality = candidate.quality
    for rule, why in profile.refusals(
        candidate.parsed.name,
        quality,
        languages=list(candidate.languages),
        dolby_vision=candidate.dolby_vision,
        original_language=ctx.original_language,
        size_mb=candidate.size_bytes / _MB if candidate.size_bytes else None,
        runtime_minutes=_runtime(candidate, ctx),
    ):
        if rule == "lo" and quality == UNKNOWN and _takes_unnamed(profile):
            continue  # ``_unnamed_quality`` says on what terms
        if rule not in ("lo", "hi"):
            yield _RULES[rule], why
        elif quality == UNKNOWN:
            yield Reason.UNKNOWN_PICTURE, why
        elif quality.source in CINEMA_SOURCES:
            yield Reason.CINEMA_RECORDING, why
        else:
            yield Reason.PICTURE, why


def _takes_unnamed(profile: QualityProfile) -> bool:
    """Whether the lowest the profile takes is so low that any quality will do."""
    lowest = profile.rank(SDTV)
    return lowest is not None and profile.min_rank <= lowest


def _unnamed_quality(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    """What a home that takes any quality still asks of a name that states none."""
    if candidate.quality != UNKNOWN or not _takes_unnamed(ctx.merged) or chosen(candidate, ctx):
        return []
    posted = parse_iso_utc(candidate.published_at)
    early = posted and ctx.home_at and posted < ctx.home_at and not _reissued(ctx)
    if early or names.hints_at_cinema(candidate.parsed):
        text = (
            "it was posted before the film was out at home, so is likely a cinema recording"
            if early
            else "its name hints at a cinema recording"
        )
        return [Refusal(RejectionKind.GROUP, text, Reason.CINEMA_RECORDING)]
    held = [e.aired_at for e in ctx.episodes if e.id in candidate.episode_ids]
    out = held if ctx.unit.kind == "tv" else [ctx.out_at]
    per_minute = _mb_per_minute(candidate, ctx)
    low, high = _UNNAMED_BOUNDS
    why, reason = "its name does not say the quality, and ", Reason.UNKNOWN_PICTURE
    if not all(out):
        why += "when it came out is not known"
    elif not ctx.read_at or any(ctx.read_at - at < _UNNAMED_AFTER for at in filter(None, out)):
        why += "it is too new to take such a copy"
    elif per_minute is None:
        why += "its size cannot be checked"
    elif per_minute < low:
        why, reason = why + "it is too small a file", Reason.TOO_SMALL
    elif per_minute > high:
        why, reason = why + "it is too large a file", Reason.SIZE
    else:
        return []
    return [Refusal(RejectionKind.GROUP, why, reason)]


def _runtime(candidate: Candidate, ctx: TitleContext) -> float | None:
    """How many minutes what the release holds runs; None where not known, and of a special."""
    series = candidate.parsed.series
    if series is not None and series.is_special:
        return None
    # Each episode's own length, else the show's: a double-length finale is twice the size.
    places = [(e.season, e.number) for e in ctx.episodes if e.id in candidate.episode_ids]
    runtime = ctx.show.runs(places) if ctx.show else None
    if runtime is None and ctx.runtime_minutes:
        return ctx.runtime_minutes * max(1, len(candidate.episode_ids))
    return runtime


def _mb_per_minute(candidate: Candidate, ctx: TitleContext) -> float | None:
    runtime = _runtime(candidate, ctx)
    if not runtime or not candidate.size_bytes:
        return None
    return candidate.size_bytes / _MB / runtime


def _size(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    """A size no copy of its picture has. A limit of the home's own takes the place of ours on
    that side; ``QualityProfile.refusal`` holds the release to it."""
    per_minute = _mb_per_minute(candidate, ctx)
    bounds = _SIZE_BOUNDS.get(candidate.quality.resolution)
    if per_minute is None or bounds is None or chosen(candidate, ctx):
        return []
    low, high = bounds
    remux = candidate.quality.modifier is Modifier.REMUX
    if ctx.merged.min_mb_per_minute is None and per_minute < low:
        text, reason = "it is too small a file for how long it runs", Reason.TOO_SMALL
    elif ctx.merged.max_mb_per_minute is None and per_minute > high and not remux:
        text, reason = "it is too large a file for how long it runs", Reason.SIZE
    else:
        return []
    # The kind a person's pick passes.
    return [Refusal(RejectionKind.GROUP, text, reason)]


def awkward(candidate: Candidate, ctx: TitleContext) -> str:
    """Why the release is taken only where there is no other, and never in place of a file;
    empty where it is as good as any."""
    wish = ctx.merged.preferred_language or ctx.original_language
    if wish != "fr" and _FRENCH_SUBTITLES.search(candidate.name):
        return "it has French subtitles"
    if ctx.series_type == "anime":
        group = candidate.parsed.release_group or ""
        raw = _RAW_GROUP.search(group) or _RAW_TAG.search(candidate.name)
        # An anime is small for its length, so its size says nothing.
        return "it is a raw, with no subtitles" if raw else ""
    per_minute = _mb_per_minute(candidate, ctx)
    floors = _THIN_LEAN if _LEAN_CODEC.search(candidate.name) else _THIN
    floor = floors.get(candidate.quality.resolution)
    if per_minute is None or floor is None or per_minute >= floor:
        return ""
    return "it is a very small file for how long it runs"


def _language(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    """A release holding neither the title's own language nor the one asked for is of no use."""
    languages = list(candidate.languages)
    if ctx.merged.sound(languages, ctx.original_language) < 2 or chosen(candidate, ctx):
        return []
    held = [(e.season, e.number) for e in ctx.episodes if e.id in candidate.episode_ids]
    # A pack's name carries no episode's title.
    if ctx.show is not None and not candidate.season_pack and ctx.show.names_a_language(held):
        return []  # the word may be of the episode's title
    spoken = " and ".join(LANGUAGES.get(code, code) for code in languages)
    asked = " nor the one you asked for" if ctx.merged.preferred_language else ""
    text = f"it is in {spoken}, which is not the original language{asked}"
    # The kind a person's pick passes: they may want exactly this language.
    return [Refusal(RejectionKind.GROUP, text, Reason.LANGUAGE, _not_in(ctx))]


def _not_in(ctx: TitleContext) -> str:
    """The language refusals in a few words, naming the language the home asks for."""
    named = LANGUAGES.get(ctx.merged.preferred_language or "")
    return f"Not in {named}" if named else ""


def only_picked(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    """One that does not say whose it is, where too many others of its release group, or for its
    season, were not the title's: a person may pick it all the same."""
    group = candidate.parsed.release_group
    found = []
    if group and says_not(candidate, ctx) and (other := ctx.group_is_of(group)):
        text = f"the downloads by {group} so far were, or may be, of {other}"
        found.append(Refusal(RejectionKind.GROUP, text, Reason.GROUP_DOUBT))
    if ctx.wary and not _says_whose(candidate, ctx):
        held = {e.season for e in ctx.episodes if e.id in candidate.episode_ids}
        if wary := sorted(held & ctx.wary):
            text = f"too many downloads for season {wary[0]} were, or may be, of another show"
            found.append(Refusal(RejectionKind.GROUP, text, Reason.SEASON_DOUBT))
    return found


def _dead_group(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    if not left_out(candidate, ctx):
        return []
    text = "its release group's posts keep failing"
    return [Refusal(RejectionKind.GROUP, text, Reason.DEAD_GROUP)]


def _raw_disc(candidate: Candidate) -> list[Refusal]:
    series = candidate.parsed.series
    # A disc holds several episodes, so one that is named alone is a file, however it is tagged.
    several = series is not None and not (
        series.episodes or series.absolute_episodes or series.part or series.air_date
    )
    if any(rx.search(candidate.name) for rx in _RAW_DISC) or (
        several and is_show_disc(candidate.name)
    ):
        return [Refusal(_PROFILE, "it is a raw Blu-ray or DVD disc", Reason.RAW_DISC)]
    return []


def _unfit(candidate: Candidate, ctx: TitleContext, *, every: bool) -> list[Refusal]:
    parsed = candidate.parsed
    whys = [parsed.unfit] if parsed.unfit else []
    if whys and every:
        read = parsed.series or parsed.movie
        whys += names.unfits_after(parsed, read.title if read else "")
    elif not whys and not _title_matches(candidate, ctx):
        # An id vouched for a name we do not know: judge what follows the title we do.
        for title in (*ctx.names, *ctx.aliases):
            whys = list(islice(names.unfits_after(parsed, title), None if every else 1))
            if whys:
                break
    return [Refusal(_PROFILE, why, _UNFIT[why]) for why in whys]


def _sample(candidate: Candidate) -> list[Refusal]:
    if "sample" in candidate.name.lower() and candidate.size_bytes < SAMPLE_MAX_BYTES:
        return [Refusal(_PROFILE, "it is a sample", Reason.SAMPLE)]
    return []


def _packs(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    series = candidate.parsed.series
    if series is None:
        return []
    found = []
    held = set(candidate.episode_ids)
    if series.is_multi_season and not ctx.standings.keys().isdisjoint(held):
        why = "a pack of several seasons is taken only when none of them is here"
        found.append(Refusal(_PROFILE, why, Reason.MULTI_SEASON))
    if (series.is_full_season or series.is_multi_season) and any(
        not e.aired for e in ctx.episodes if e.id in held
    ):
        why = "it is a whole season, and not all of it has aired"
        found.append(Refusal(_PROFILE, why, Reason.NOT_AIRED))
    return found


def _reissued(ctx: TitleContext) -> bool:
    """Whether the home date is so long after the film's year that it is a reissue's: there have
    been copies for ever."""
    return bool(ctx.home_at and ctx.year and ctx.home_at.year > ctx.year + 1)


def _too_early(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    """A post from before there could be any copy, or a name that says a source there cannot be
    yet."""
    if chosen(candidate, ctx):
        return []
    # A special's date is too often wrong to hold a post to it.
    dates = [e.aired_at for e in ctx.episodes if e.id in candidate.episode_ids and e.season]
    posted = parse_iso_utc(candidate.published_at)
    # Of several the last: a post that old cannot hold them all.
    if posted and dates and all(dates) and posted < max(filter(None, dates)) - _AIR_SLACK:
        text = "it was posted before the episode aired"
        return [Refusal(RejectionKind.GROUP, text, Reason.BEFORE_AIRED)]
    if not ctx.home_at or _reissued(ctx) or not ctx.read_at:
        return []
    quality = candidate.quality
    at_home = quality.source in (Source.DVD, Source.WEBDL, Source.WEBRIP, Source.BLURAY)
    screener = quality.modifier in (Modifier.SCREENER, Modifier.REGIONAL)
    if not at_home or screener or ctx.home_at - ctx.read_at <= _HOME_SOON:
        return []
    text = "it is named as a disc or streaming copy, and the film is not out at home yet"
    return [Refusal(RejectionKind.GROUP, text, Reason.BEFORE_HOME)]


# --- The title's state ----------------------------------------------------


def _wanted(candidate: Candidate, ctx: TitleContext) -> list[Refusal]:
    slots = _slots(candidate, ctx)
    found = []
    if any(s in ctx.evicted for s in slots):
        found.append(Refusal(_PROFILE, "it was removed on purpose", Reason.EVICTED))
    if not all(s in ctx.wanted or s in ctx.evicted for s in slots):
        why = "not all of it is being looked for"
        found.append(Refusal(_PROFILE, why, Reason.NOT_WANTED))
    if any(s in ctx.active for s in slots):
        why = "a download of it is already on its way"
        found.append(Refusal(_PROFILE, why, Reason.QUEUED))
    return found


def _posted(candidate: Candidate) -> datetime:
    """When it was posted; one that does not say counts as long on offer."""
    return parse_iso_utc(candidate.published_at) or datetime.min.replace(tzinfo=UTC)


def _upgrade(candidate: Candidate, ctx: TitleContext, *, every: bool) -> list[Refusal]:
    """Every file it would replace must be worth replacing (Sonarr's season pack rule "all"), and
    none is by the release it came from, whatever is stored of it: that would bring it back."""
    offered = Standing(
        quality=candidate.quality,
        revision=candidate.revision,
        score=ctx.merged.language_score(list(candidate.languages), ctx.original_language),
        sound=ctx.merged.sound(list(candidate.languages), ctx.original_language),
        third=ctx.merged.is_third(list(candidate.languages), ctx.original_language),
        release_group=candidate.parsed.release_group,
    )
    only_alone = "" if chosen(candidate, ctx) else awkward(candidate, ctx)
    found = (
        why
        for slot in _slots(candidate, ctx)
        for why in _against_the_file(candidate, ctx, slot, offered, only_alone)
    )
    return [
        Refusal(RejectionKind.EXISTING_FILE, text, reason)
        for reason, text in islice(found, None if every else 1)
    ]


_STAYS = ", so it does not replace the file there"


def bettered(candidate: Candidate, ctx: TitleContext) -> set[int]:
    """The episodes of the release whose files nothing about the file keeps it from replacing."""
    return {
        slot
        for slot in candidate.episode_ids
        if not _upgrade(replace(candidate, episode_ids=(slot,)), ctx, every=False)
    }


def _against_the_file(
    candidate: Candidate, ctx: TitleContext, slot: int, offered: Standing, only_alone: str
) -> Iterator[tuple[Reason, str]]:
    """Why the release does not take the place of the file at *slot*, the weightiest first."""
    wrong_colours = ""
    if picture(candidate, ctx) < 0 and not chosen(candidate, ctx):
        wrong_colours = "it has Dolby Vision alone, wrong in colour on a screen without it"
    untold = "it may be a different film or show, and there would be no way to tell"
    current = ctx.standings.get(slot)
    if current is None:
        if _is_of_the_file(candidate, ctx, slot):
            why = "it is the release of the very file that is to be replaced"
            yield Reason.SAME_RELEASE, why
        if slot in ctx.dubbed and _cannot_tell(candidate, ctx):
            yield Reason.MAY_BE_ANOTHER, untold
        return
    if current.left_alone:
        yield Reason.FILE_KEPT, "a person keeps the file there"
    if slot in ctx.stopped:
        yield Reason.COPY_STOPPED, "a better copy was stopped before, so the file there stays"
    if name_key(current.release_name or "") == name_key(candidate.name):
        yield Reason.SAME_RELEASE, "it is the release the file already there came from"
    if not is_upgrade(ctx.merged, current, offered, series_type=ctx.series_type):
        yield Reason.NOT_AN_UPGRADE, _no_better(current, offered)
    # A poor copy in a better language is still worth more than the file.
    worse_heard = current.language_open or offered.heard >= current.heard
    barred = wrong_colours or (only_alone if worse_heard else "")
    if barred:
        yield Reason.LESSER_COPY, f"{barred}{_STAYS}"
    if slot in ctx.chosen_at and _posted(candidate) <= ctx.chosen_at[slot]:
        why = "a copy chosen by hand is here, and this one was on offer then"
        yield Reason.PASSED_OVER, why
    if _cannot_tell(candidate, ctx):
        yield Reason.MAY_BE_ANOTHER, untold


def _no_better(current: Standing, offered: Standing) -> str:
    if current.score >= PREFERRED_LANGUAGE_SCORE > offered.score:
        return "it is not in the preferred language, as the file already there is"
    if current.language_open and offered.score < 0:
        return "it is not in the preferred language, as the file already there may be"
    if (
        offered.revision.is_repack
        and offered.quality == current.quality
        and offered.revision > current.revision
        and not _same_group(offered, current)
    ):
        return "a repack from another group than the file already there"
    return "it is no better than the file already there"


def _is_of_the_file(candidate: Candidate, ctx: TitleContext, slot: int) -> bool:
    """Whether the file at *slot*, which counts as none, came from the release: by its name and,
    where both sizes are known, one that can be of it. A post is a little larger than what it holds,
    and a pack much."""
    name, size = ctx.sources.get(slot, ("", 0))
    if not name or name_key(name) != name_key(candidate.name):
        return False
    if not size or not candidate.size_bytes:
        return True
    ratio = candidate.size_bytes / size
    return ratio >= _POST_LEAST and (candidate.season_pack or ratio <= _POST_MOST)


def in_doubt(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether the release would take the place of a file though nothing would show it to be this
    title's, or though a person keeps that file."""
    there = [s for slot in _slots(candidate, ctx) if (s := ctx.standings.get(slot))]
    good = bool(there) or not ctx.dubbed.isdisjoint(candidate.episode_ids)
    return any(s.left_alone for s in there) or (good and _cannot_tell(candidate, ctx))


def _cannot_tell(candidate: Candidate, ctx: TitleContext) -> bool:
    """Whether the release may be a namesake's as well as this title's, and the length of the video
    would not show it to be the namesake's, or is this title's by the indexer's id alone: no file
    is given up for one."""
    if by_id_alone(candidate, ctx):
        return True
    if ctx.show is None or not candidate.whose.among:
        return False
    if candidate.whose.torn:
        return True
    places = [(e.season, e.number) for e in ctx.episodes if e.id in candidate.episode_ids]
    # Whatever the guide says, a file there that runs as the namesake's does shows that none tells.
    there = (ctx.standings.get(slot) for slot in _slots(candidate, ctx))
    lengths = [current.length for current in there if current is not None and current.length]
    if any(
        fits(length, other, [place])
        for other in candidate.whose.among
        for length in lengths
        for place in places
    ):
        return True
    series = candidate.parsed.series
    aired = series.air_date if series else None
    return not length_would_tell(ctx.show, places, candidate.whose.among, aired)


def _same_group(a: Standing, b: Standing) -> bool:
    x, y = a.release_group, b.release_group
    return x is not None and y is not None and x.lower() == y.lower()
