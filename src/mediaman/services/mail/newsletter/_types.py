"""The shapes shared across the newsletter submodules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import NotRequired, TypedDict


class EvictedNewsletterItem(TypedDict):
    """A title evicted in the last week; tmdb_id is None when the eviction recorded none."""

    title: str
    kind: str
    poster_url: str
    evicted_on: str
    media_type: str
    tmdb_id: int | None
    audit_id: int
    season_number: int | None
    # Added by the per-recipient render loop
    redownload_url: NotRequired[str]


class NewTitleItem(TypedDict):
    """A title that arrived in the library this week."""

    title: str
    media_type: str
    poster_url: str
    watch_url: str


class ComingItem(TypedDict):
    """A title not out yet that Radarr or Sonarr will download when it is."""

    title: str
    line: str
    when: str
    poster_url: str


class NewsletterRecItem(TypedDict):
    """A recommendation card; download_state is injected later by
    _annotate_rec_download_states. id is None on a person's own pick, which no link may name.
    """

    id: int | None
    title: str
    media_type: str
    category: str
    description: str | None
    reason: str | None
    poster_url: str | None
    tmdb_id: int | None
    rating: float | None
    rt_rating: str | None
    # Added by enrich stage
    download_state: NotRequired[str | None]
    # Added by per-recipient render loop
    download_url: NotRequired[str]


class StorageLine(TypedDict):
    """The mail's one storage line and its bar: sizes as words, parts as (name, percent, colour, class)."""

    free: str
    reclaimable: str
    total: str
    rword: str
    note: list[str]
    parts: list[tuple[str, float, str, str]]


# One person's weekly mail. Every URL is absolute, "" when there is no base URL.


@dataclass(frozen=True, slots=True)
class UpNext:
    """The episode of a show in progress the person would play next."""

    title: str  # the show's
    url: str  # the show's page
    play_url: str  # plays this episode
    poster_url: str
    season: int
    number: int
    episode_title: str  # "" when not known
    #: When it came out, if that was since the last mail (from Sonarr's calendar); else None.
    new_on: date | None
    #: The episode they saw last, and when; None when not known.
    seen_season: int | None
    seen_number: int | None
    seen_on: date | None


@dataclass(frozen=True, slots=True)
class Pick:
    """One of the person's own picks, new since their last mail."""

    title: str
    year: int | None
    media_type: str  # "movie" or "tv"
    url: str
    poster_url: str
    reason: str | None
    download_url: str
    #: Radarr's or Sonarr's state of it (in_library, downloading, ...), None when it has none.
    download_state: str | None


@dataclass(frozen=True, slots=True)
class Arrived:
    """A title the library holds that came since the last mail, or one asked for and unwatched."""

    title: str
    year: int | None
    media_type: str
    url: str
    play_url: str  # "" when there is nothing to play straight away (a show)
    poster_url: str
    arrived_on: date
    trending: bool  # also on TMDB's trending list this week


@dataclass(frozen=True, slots=True)
class Trending:
    """A title on TMDB's trending list this week that the library does not hold."""

    title: str
    year: int | None
    media_type: str
    url: str
    poster_url: str


@dataclass(frozen=True, slots=True)
class Links:
    home: str
    picks: str  # Recommended for you
    asked: str  # what they asked for
    taste: str  # the check-in
    settings: str
    unsubscribe: str


@dataclass(frozen=True, slots=True)
class Week:
    """One person's weekly mail, its sections in the order they are drawn.

    *invite* asks someone mediaman knows nothing of yet to the check-in, in the hero's place.
    *asked* is what they asked for that arrived since the last mail and they have not watched;
    *asked_earlier* how many more of those came before, the first on *asked_since*.
    """

    sent_on: date
    invite: bool
    up_next: tuple[UpNext, ...]
    picks: tuple[Pick, ...]  # the best first; the mail draws the first few in full
    asked: tuple[Arrived, ...]
    asked_earlier: int
    asked_since: date | None
    library: tuple[Arrived, ...]
    trending: tuple[Trending, ...]
    links: Links
