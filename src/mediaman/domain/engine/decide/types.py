"""What deciding on a release works with: the unit searched for, a release on offer for one
title, what is known of that title, and the verdict on the release.

A movie has one slot, its title id; a show has one per episode, the episode's id. ``wanted``,
``evicted``, ``standings`` and ``active`` are all keyed by slot.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import NamedTuple

from mediaman.domain.engine.api import Kind, Rejection
from mediaman.domain.engine.api import Reason as Reason
from mediaman.domain.engine.decide.whose import Show, Whose
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.release.parsed import ParsedRelease
from mediaman.domain.engine.release.profile import QualityProfile
from mediaman.domain.engine.release.quality import Quality, Revision
from mediaman.domain.engine.release.series_type import SeriesType
from mediaman.domain.engine.release.upgrade import Standing


@dataclass(frozen=True)
class Unit:
    """What one search is for: a movie, or one season of a show (``season`` None for a movie,
    and for a whole show)."""

    kind: Kind
    #: The engine's own row id of the series or movie.
    title_id: int
    season: int | None = None


@dataclass(frozen=True)
class Episode:
    id: int
    season: int
    number: int
    absolute: int | None = None
    scene_season: int | None = None
    scene_number: int | None = None
    scene_absolute: int | None = None
    #: Aired, or airs within a day: a season pack is taken only once all of it has.
    aired: bool = True
    #: From when it may have aired; None where not known.
    aired_at: datetime | None = None
    #: The day it aired, or both it may have, where the show's releases are named by it.
    asked_days: tuple[date, ...] = ()
    #: What the guide calls it; None where not loaded.
    title: str | None = None
    #: The year it aired; None where not known or not loaded.
    year: int | None = None


@dataclass(frozen=True)
class KnownName:
    """A name a title of the library is known by."""

    kind: Kind
    title_id: int
    year: int | None
    #: Set when the name is an alias; ``season`` then ties it to one season, or None for all.
    alias: str | None = None
    season: int | None = None


#: A release group left out, and a repost refused, are tried again this long after: else what only
#: they offer would never be fetched unless a person asked.
TRY_AGAIN = timedelta(days=7)


class GroupRecord(NamedTuple):
    """How the downloads of one release group have gone for a film, or for a season of a show."""

    #: The slots a download of the group failed for, or was turned down for.
    failed: frozenset[int]
    #: Downloads that never arrived, as their articles are gone, and that came, both since a person
    #: last asked for the film or season.
    dead: int
    came: int
    #: When the last of the dead ended; None once that is long ago.
    died: str | None


@dataclass(frozen=True)
class TitleContext:
    """What is known of the title a release is judged for."""

    unit: Unit
    #: The title's names, its original one too; matched after normalising.
    names: tuple[str, ...]
    #: The library's profile, without the title's overrides: a refusal it makes too is a
    #: PROFILE one, a refusal only ``merged`` makes is an OVERRIDE one.
    profile: QualityProfile
    #: The profile the title uses: its own choice of profile, with its overrides laid over.
    merged: QualityProfile
    #: Other names for the whole title. An alias bound to one season does not belong here:
    #: it would let a release under that name pass as any season.
    aliases: tuple[str, ...] = ()
    #: Of those that are no other title's, the ones releases likely carry, best first.
    known_as: tuple[str, ...] = ()
    #: The aliases that other titles of the library are known by too, with those titles' names.
    shared: Mapping[str, frozenset[KnownName]] = field(default_factory=dict)
    year: int | None = None
    #: For a film, when it can be had at home; None while only a cinema date is known.
    home_at: datetime | None = None
    #: For a film, from when it has surely been out at home; None while not known.
    out_at: datetime | None = None
    #: For a film, the years of its premiere and cinema dates in any country; empty while not
    #: known.
    release_years: frozenset[int] = frozenset()
    #: For a film, the years of the other films known by one of its names, so that a release
    #: a year off is taken only when none of them can be meant; None while not known.
    namesake_years: frozenset[int] | None = None
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    imdb_id: str | None = None
    series_type: SeriesType = "standard"
    original_language: str | None = None
    #: Minutes of one episode, or of the movie; None when not known, which skips the size check.
    runtime_minutes: int | None = None
    #: Every episode of a show; empty for a movie.
    episodes: tuple[Episode, ...] = ()
    #: Episodes XEM has yet to number for releases: none is taken for one by season and episode.
    awaiting_xem: frozenset[int] = frozenset()
    #: The show with what tells its episodes from another's, or the film with its length.
    show: Show | None = None
    #: Whether the show is news, a talk show or on most days of the week.
    daily: bool = False
    #: The other shows, or films of about its year, known by a name of it.
    namesakes: tuple[Show, ...] = ()
    #: Slots wanted in the library, with a file or not.
    wanted: frozenset[int] = frozenset()
    #: Slots evicted: never wanted again until a person asks.
    evicted: frozenset[int] = frozenset()
    #: Episodes with a file whose number the source has no longer: nothing is looked for there.
    dropped: frozenset[int] = frozenset()
    #: The file each slot has, scored with ``merged.language_score``; a slot with no file, or
    #: with one that is another show's, is absent.
    standings: Mapping[int, Standing] = field(default_factory=dict)
    #: The name of the release the file of each slot came from, empty where it is not known, and the
    #: file's size, whether or not it counts as there.
    sources: Mapping[int, tuple[str, int]] = field(default_factory=dict)
    #: The title that so many downloads by a release group turned out to be of that no more of the
    #: group's are taken for this one; None for any other group.
    group_is_of: Callable[[str], str | None] = lambda _group: None
    #: The record of a release group's downloads, by its name in small letters and a slot, whose
    #: season it is of; None for a group that has had none there, and for releases naming none.
    record_of: Callable[[str, int | None], GroupRecord | None] = lambda _group, _slot: None
    #: When the context was read; None where nothing lapses with time.
    read_at: datetime | None = None
    #: Slots whose file counts as none, as it is another title's: the right copy takes its place.
    mistaken: frozenset[int] = frozenset()
    #: Of those the ones whose file is being replaced for its language.
    dubbed: frozenset[int] = frozenset()
    #: The releases a person asked for another copy in place of, by ``name_key``.
    refused: frozenset[str] = frozenset()
    #: The (indexer id, guid) of each post of the releases a person said are the title's.
    chosen: frozenset[tuple[int | None, str]] = frozenset()
    #: The names of the library's other titles that are one of those given.
    known_elsewhere: Callable[[Collection[str]], Collection[KnownName]] = lambda _names: ()
    #: Slots an active grab already covers.
    active: frozenset[int] = frozenset()
    #: Slots whose file a person stopped a copy of: nothing takes its place by itself.
    stopped: frozenset[int] = frozenset()
    #: Slots whose file a person chose, and when: what was on offer then, they passed over.
    chosen_at: Mapping[int, datetime] = field(default_factory=dict)


@dataclass(frozen=True)
class Candidate:
    """A release on offer, read for one title. Not hashable (the item and the parse hold a
    dict and a list): key it by ``(indexer_id, guid)``."""

    item: NewznabItem
    indexer_priority: int
    parsed: ParsedRelease
    #: The episodes it holds, by id, in order; empty for a movie.
    episode_ids: tuple[int, ...] = ()
    #: When the indexer says it was posted, ISO 8601 in UTC; None when it does not say.
    published_at: str | None = None
    #: Whether it is the title's, or another's of the same name.
    whose: Whose = field(default_factory=Whose)
    #: The same post on other indexers, best first, to fetch when this one fails.
    fallbacks: tuple[Candidate, ...] = field(default=(), repr=False)

    @property
    def name(self) -> str:
        return self.item.title

    @property
    def guid(self) -> str:
        return self.item.guid

    @property
    def indexer_id(self) -> int:
        return self.item.indexer_id

    @property
    def size_bytes(self) -> int:
        return self.item.size or 0

    @property
    def quality(self) -> Quality:
        return self.parsed.quality

    @property
    def revision(self) -> Revision:
        return self.parsed.revision

    @property
    def languages(self) -> tuple[str, ...]:
        return tuple(self.parsed.languages)

    @property
    def dolby_vision(self) -> bool:
        return self.parsed.dolby_vision

    @property
    def season_pack(self) -> bool:
        return self.parsed.series is not None and self.parsed.series.is_full_season


#: The reasons a quality profile refuses for.
PROFILE_RULES = frozenset(
    {
        Reason.PICTURE,
        Reason.UNKNOWN_PICTURE,
        Reason.CINEMA_RECORDING,
        Reason.RAW_DISC,
        Reason.DOLBY_VISION,
        Reason.REFUSED_WORD,
        Reason.LANGUAGE,
        Reason.SIZE,
        Reason.TOO_SMALL,
    }
)


@dataclass(frozen=True)
class Refusal(Rejection):
    """A contract ``Rejection`` that always says which rule refused."""

    reason: Reason = field()


@dataclass(frozen=True)
class Verdict:
    candidate: Candidate
    rejections: tuple[Refusal, ...] = ()

    @property
    def accepted(self) -> bool:
        return not self.rejections
