"""Plain values the metadata sources return, shaped like the engine's title tables."""

from __future__ import annotations

from dataclasses import dataclass


def _non_negative(owner: str, **values: int | None) -> None:
    for name, value in values.items():
        if value is not None and value < 0:
            raise ValueError(f"{owner}.{name} must not be negative: {value}")


def _positive(owner: str, **values: int | None) -> None:
    for name, value in values.items():
        if value is not None and value < 1:
            raise ValueError(f"{owner}.{name} must be positive: {value}")


@dataclass(frozen=True, slots=True)
class AltTitle:
    """Another name for a series or movie; season_number None covers every season."""

    title: str
    source: str
    season_number: int | None = None

    def __post_init__(self) -> None:
        if not self.title.strip():
            raise ValueError("AltTitle.title must not be empty")
        _non_negative("AltTitle", season_number=self.season_number)


@dataclass(frozen=True, slots=True)
class EpisodeInfo:
    """One episode as a source numbers it.

    air_date_utc is an ISO 8601 string or None: a bare date when the source gives no time of
    day, else a time in UTC. aired_on is the night it belongs to where it was shown, as TVmaze gives
    it, which that time may not fall on; after_midnight says it started in the small hours, when
    TMDB may date it the day after that night. runtime_minutes is the episode's own length, None when unknown.
    """

    season_number: int
    episode_number: int
    title: str | None = None
    air_date_utc: str | None = None
    tmdb_episode_id: int | None = None
    tvdb_episode_id: int | None = None
    absolute_number: int | None = None
    scene_season: int | None = None
    scene_episode: int | None = None
    scene_absolute: int | None = None
    runtime_minutes: int | None = None
    aired_on: str | None = None
    after_midnight: bool = False

    def __post_init__(self) -> None:
        # Season 0 holds specials; episode numbers start at 1.
        _non_negative(
            "EpisodeInfo", season_number=self.season_number, scene_season=self.scene_season
        )
        _positive(
            "EpisodeInfo",
            episode_number=self.episode_number,
            absolute_number=self.absolute_number,
            scene_episode=self.scene_episode,
            scene_absolute=self.scene_absolute,
            tmdb_episode_id=self.tmdb_episode_id,
            tvdb_episode_id=self.tvdb_episode_id,
            runtime_minutes=self.runtime_minutes,
        )


@dataclass(frozen=True, slots=True)
class SeasonInfo:
    season_number: int
    episodes: tuple[EpisodeInfo, ...] = ()

    def __post_init__(self) -> None:
        _non_negative("SeasonInfo", season_number=self.season_number)
        for episode in self.episodes:
            if episode.season_number != self.season_number:
                raise ValueError(
                    f"episode of season {episode.season_number} in season {self.season_number}"
                )


@dataclass(frozen=True, slots=True)
class SeriesInfo:
    tmdb_id: int
    title: str
    tvdb_id: int | None = None
    imdb_id: str | None = None
    tvmaze_id: int | None = None
    year: int | None = None
    original_language: str | None = None
    status: str | None = None
    runtime_minutes: int | None = None
    seasons: tuple[SeasonInfo, ...] = ()
    alt_titles: tuple[AltTitle, ...] = ()
    #: News or a talk show, whose episodes are posted by the day they aired.
    by_date: bool = False
    #: Animation from Japan.
    anime: bool = False
    #: Every episode the source counts is among them, as far as it says.
    whole: bool = True

    def __post_init__(self) -> None:
        _positive(
            "SeriesInfo",
            tmdb_id=self.tmdb_id,
            tvdb_id=self.tvdb_id,
            tvmaze_id=self.tvmaze_id,
            runtime_minutes=self.runtime_minutes,
        )
        if not self.title.strip():
            raise ValueError("SeriesInfo.title must not be empty")
        numbers = [season.season_number for season in self.seasons]
        if len(numbers) != len(set(numbers)):
            raise ValueError("SeriesInfo has a season twice")


@dataclass(frozen=True, slots=True)
class MovieInfo:
    """A movie; the release dates are ISO 8601 strings or None."""

    tmdb_id: int
    title: str
    imdb_id: str | None = None
    year: int | None = None
    original_language: str | None = None
    cinema_date: str | None = None
    digital_date: str | None = None
    physical_date: str | None = None
    #: The years of its premiere and cinema dates in any country, in order.
    release_years: tuple[int, ...] = ()
    runtime_minutes: int | None = None
    alt_titles: tuple[AltTitle, ...] = ()

    def __post_init__(self) -> None:
        _positive("MovieInfo", tmdb_id=self.tmdb_id, runtime_minutes=self.runtime_minutes)
        if not self.title.strip():
            raise ValueError("MovieInfo.title must not be empty")


@dataclass(frozen=True, slots=True)
class Dispute:
    """A regular-season episode two sources number differently; an admin settles it.

    episode_number is None when the sources disagree about the season as a whole.
    """

    season_number: int
    episode_number: int | None
    reason: str
    tmdb: str | None = None
    tvmaze: str | None = None

    def __post_init__(self) -> None:
        # Specials are not cross-checked, so a dispute in season 0 is a caller's mistake.
        _positive("Dispute", season_number=self.season_number, episode_number=self.episode_number)
        if not self.reason.strip():
            raise ValueError("Dispute.reason must not be empty")
