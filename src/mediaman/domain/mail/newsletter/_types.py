"""The shapes shared across the newsletter submodules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import NotRequired, TypedDict

from mediaman.domain.library.pictures import PLAIN_BAND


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
    year: NotRequired[int | None]
    runtime: NotRequired[int | None]
    rating: float | None
    rt_rating: str | None
    # Added by enrich stage
    download_state: NotRequired[str | None]
    # Added by per-recipient render loop
    download_url: NotRequired[str]


# One person's weekly mail. Every URL is absolute, "" when there is no base URL.


@dataclass(frozen=True, slots=True)
class UpNext:
    """The episode of a show in progress the person would play next."""

    key: str  # the show's, in Plex
    title: str  # the show's
    url: str  # the show's page
    play_url: str  # plays this episode
    poster_url: str
    season: int
    number: int
    episode_title: str  # "" when not known
    #: When it came out, if that was since the last mail (from the engine's calendar); else None.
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
    #: The state of its download (in_library, downloading, ...), None when it has none.
    download_state: str | None
    play_url: str = ""  # of a film the library holds
    runtime: int | None = None  # in minutes, None when not stored


@dataclass(frozen=True, slots=True)
class Arrived:
    """A title the library holds that came since the last mail."""

    key: str  # the film's or the show's, in Plex
    title: str
    year: int | None
    media_type: str
    url: str
    play_url: str  # "" when there is nothing to play straight away (a show)
    poster_url: str
    arrived_on: date
    trending: bool  # also on TMDB's trending list this week
    asked: bool = False  # they asked for it, and have not watched it
    #: They know of it: they had a ready mail about it, or have watched it.
    told: bool = False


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
    taste: str  # the check-in
    settings: str
    unsubscribe: str


@dataclass(frozen=True, slots=True)
class Week:
    """One person's weekly mail, its sections in the order they are drawn.

    *since* is the day the mail's window opens: what it calls new came after it.
    *invite* asks someone mediaman knows nothing of yet to the check-in, in the cover's place.
    *new* is all that came since the last mail, what they asked for and have not watched first;
    *asked_earlier* how many more of those came before, the first on *asked_since*. *band* is the
    colour the cover's poster stands on.
    """

    sent_on: date
    since: date
    invite: bool
    up_next: tuple[UpNext, ...]
    picks: tuple[Pick, ...]  # the best first; the mail draws the first few in full
    new: tuple[Arrived, ...]
    asked_earlier: int
    asked_since: date | None
    trending: tuple[Trending, ...]
    links: Links
    band: str = PLAIN_BAND
