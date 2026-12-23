"""TMDB as the engine's source of series, episode and movie metadata.

Every call goes through ``SafeHTTPClient`` with a bearer read token sent in a header, so
the token is in no URL; it is also passed as a secret to scrub, and no error or log line
here carries it. A failure raises a ``TmdbError`` subclass; nothing is swallowed into an
empty answer, since an empty answer would read as "the series has no episodes".

TMDB allows 20 appended requests on one call. A series is read as one call for the show,
then its seasons in batches of 20 (``season/N`` appended). TMDB ignores an
``episode/N/external_ids`` append on a season call (the key comes back absent), so an
episode's TVDB id costs a call of its own: ``series`` never carries them, and ``tvdb_episode_ids`` reads them for the episodes
a caller names.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from typing import Any

import requests

from mediaman.domain.engine.decide.specs import year_fits
from mediaman.domain.engine.decide.whose import as_posted, film_name_of, name_of
from mediaman.domain.engine.library.store import normalise_alias
from mediaman.domain.engine.metadata.types import (
    AltTitle,
    EpisodeInfo,
    MovieInfo,
    SeasonInfo,
    SeriesInfo,
)
from mediaman.domain.library.metadata.tmdb import dicts_in, year_of
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError, SSRFRefused
from mediaman.platform.http.client import SafeHTTPRateLimited, no_answer

_BASE = "https://api.themoviedb.org/3"
_SOURCE = "tmdb"
logger = logging.getLogger(__name__)

#: The types of series whose episodes are posted by the day they aired.
_BY_DATE = ("Talk Show", "News")
#: The marks a post of a show from each of these countries may carry after its name.
_MARKS = {"US": ("US",), "GB": ("UK",), "AU": ("AU", "Australia"), "NZ": ("NZ",), "CA": ("CA",)}
#: Most appended requests TMDB accepts on one call.
_APPEND_LIMIT = 20
#: A series with hundreds of episodes answers a season batch with several MiB.
_MAX_BYTES = 20 * 1024 * 1024
_CONNECT_TIMEOUT_S = 5.0
#: TMDB serves 100 changed ids a page; a fortnight is a few hundred pages at most.
_MAX_CHANGE_PAGES = 1000

# TMDB's release_dates types: 1 premiere, 2 limited theatrical, 3 theatrical, 4 digital,
# 5 physical, 6 television.
_CINEMA_TYPES = frozenset({2, 3})
_DIGITAL_TYPES = frozenset({4})
_PHYSICAL_TYPES = frozenset({5})
# The dates whose year a release may be named with: a disc or television one a year later
# is common and would let in another film of the name.
_YEAR_TYPES = _CINEMA_TYPES | {1}


class TmdbError(Exception):
    """Base of every error this module raises."""


class TmdbAuthError(TmdbError):
    """TMDB refused the read token."""


class TmdbNotFoundError(TmdbError):
    """TMDB has no such series, movie or episode group."""


class TmdbRateLimitedError(TmdbError):
    """TMDB's request limit is reached; retry_after is its Retry-After in seconds, if sent."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class TmdbUnreachableError(TmdbError):
    """TMDB gave no answer."""


class TmdbResponseError(TmdbError):
    """TMDB answered with something that is not the data asked for."""


@dataclass(frozen=True, slots=True)
class EpisodeGroupSummary:
    """One episode group of a series; type is TMDB's code (1 air date, 2 absolute, 3 DVD, ...)."""

    id: str
    name: str
    type: int | None
    episode_count: int
    group_count: int


@dataclass(frozen=True, slots=True)
class GroupedEpisode:
    """An episode's place in an episode group.

    group_order and episode_order are TMDB's own values (episode_order counts from 0
    within its group); season_number and episode_number are where TMDB's own numbering
    puts the same episode.
    """

    tmdb_episode_id: int
    group_order: int
    episode_order: int
    season_number: int
    episode_number: int


@dataclass(frozen=True, slots=True)
class EpisodeGroup:
    id: str
    name: str
    type: int | None
    episodes: tuple[GroupedEpisode, ...]


@dataclass(frozen=True, slots=True)
class FoundEpisode:
    """An episode /find matched by its TVDB id."""

    series_tmdb_id: int
    tmdb_episode_id: int
    season_number: int
    episode_number: int


@dataclass(frozen=True, slots=True)
class FindResult:
    """What /find holds for a TVDB id: a series, an episode, both or neither."""

    series_tmdb_id: int | None = None
    episodes: tuple[FoundEpisode, ...] = ()


@dataclass(frozen=True, slots=True)
class NamedTitle:
    """A series or a film a search by name gives."""

    tmdb_id: int
    names: tuple[str, ...]
    year: int | None
    popularity: float


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _positive(value: object) -> int | None:
    number = _int(value)
    return number if number is not None and number > 0 else None


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _alt_titles(entries: Iterable[Mapping[str, Any]]) -> tuple[AltTitle, ...]:
    seen: set[str] = set()
    found: list[AltTitle] = []
    for entry in entries:
        title = _text(entry.get("title"))
        if title is not None and title not in seen:
            seen.add(title)
            found.append(AltTitle(title=title, source=_SOURCE))
    return tuple(found)


def _original(title: object, original: object) -> tuple[AltTitle, ...]:
    """The original title as another name, where it is in Latin letters and is not *title*."""
    name = _text(original)
    if name is None or normalise_alias(name) in ("", normalise_alias(_text(title) or "")):
        return ()
    latin = all(not c.isalpha() or unicodedata.name(c, "").startswith("LATIN") for c in name)
    return (AltTitle(name, "original"),) if latin else ()


def _written(language: object, *names: object) -> Iterator[AltTitle]:
    """Each of *names* as posts write it, where that is spelled otherwise."""
    for name in filter(None, map(_text, names)):
        spelt = as_posted(name, _text(language))
        if spelt != unicodedata.normalize("NFC", name):
            yield AltTitle(spelt, _SOURCE)


def _marked(title: object, origins: object) -> tuple[AltTitle, ...]:
    """The show's title with its country's mark, so that a post so marked is known as the show's."""
    name = _text(title)
    if name is None or not isinstance(origins, list):
        return ()
    last = re.findall(r"\w+", name)[-1:]
    # In brackets, so that the namesake lookup takes it for the title and asks TMDB nothing by it.
    return tuple(
        AltTitle(f"{name} ({mark})", "country")
        for country, marks in _MARKS.items()
        if country in origins
        for mark in marks
        if last != [mark]
    )


def _dates(entries: Iterable[Mapping[str, Any]], types: frozenset[int]) -> Iterator[datetime]:
    """The release dates of *entries* of *types* that can be read."""
    for entry in entries:
        if _int(entry.get("type")) not in types or not isinstance(entry.get("release_date"), str):
            continue
        try:
            parsed = datetime.fromisoformat(entry["release_date"])
        except ValueError:
            continue
        yield parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _release_date(entries: Iterable[Mapping[str, Any]], types: frozenset[int]) -> str | None:
    """The earliest date of a type across every country, as an ISO 8601 UTC string."""
    dates = list(_dates(entries, types))
    return min(dates).astimezone(UTC).isoformat() if dates else None


def _episode(payload: Mapping[str, Any], season_number: int) -> EpisodeInfo:
    return EpisodeInfo(
        season_number=season_number,
        episode_number=_int(payload.get("episode_number")) or 0,
        title=_text(payload.get("name")),
        # TMDB gives a calendar date with no time of day.
        air_date_utc=_text(payload.get("air_date")),
        tmdb_episode_id=_positive(payload.get("id")),
        runtime_minutes=_positive(payload.get("runtime")),
    )


def _series_runtime(show: Mapping[str, Any], seasons: Iterable[SeasonInfo]) -> int | None:
    """The show's own run time, else the middle one of its episodes' (the lower middle of two)."""
    listed = show.get("episode_run_time")
    first = next((m for m in listed if _positive(m)), None) if isinstance(listed, list) else None
    if first is not None:
        return int(first)
    lengths = sorted(
        e.runtime_minutes for s in seasons if s.season_number > 0 for e in s.episodes
        if e.runtime_minutes is not None
    )  # fmt: skip
    return lengths[(len(lengths) - 1) // 2] if lengths else None


def _is_whole(show: Mapping[str, Any], seasons: Iterable[SeasonInfo]) -> bool:
    """Whether each season came with as many episodes as *show* counts in it."""
    came = {s.season_number: len(s.episodes) for s in seasons}
    return bool(came) and all(
        came.get(number, 0) >= (_int(entry.get("episode_count")) or 0)
        for entry in dicts_in(show, "seasons")
        if (number := _int(entry.get("season_number"))) is not None
    )


def _is_anime(show: Mapping[str, Any]) -> bool:
    genres = {(_text(g.get("name")) or "").lower() for g in dicts_in(show, "genres")}
    origins = show.get("origin_country")
    japanese = show.get("original_language") == "ja" or (
        isinstance(origins, list) and "JP" in origins
    )
    return "anime" in genres or ("animation" in genres and japanese)


def _season_numbers(show: Mapping[str, Any]) -> list[int]:
    return [
        number
        for entry in dicts_in(show, "seasons")
        if (number := _int(entry.get("season_number"))) is not None
    ]


class TmdbMetadataClient:
    def __init__(
        self,
        read_token: str,
        *,
        http: SafeHTTPClient | None = None,
        timeout: float = 20.0,
    ) -> None:
        self._token = read_token
        self._headers = {"Authorization": f"Bearer {read_token}", "Accept": "application/json"}
        self._http = http or SafeHTTPClient(
            _BASE, default_timeout=(min(_CONNECT_TIMEOUT_S, timeout), timeout)
        )

    def series(self, tmdb_id: int) -> SeriesInfo:
        """The series with every season and episode, each episode's TMDB id, and the
        alternative titles. An episode's tvdb_episode_id is always None here, meaning not
        fetched: read it with ``tvdb_episode_ids``. Raises TmdbNotFoundError for an unknown id
        and TmdbResponseError when a season TMDB listed did not come back whole."""
        show = self._get(
            f"/tv/{tmdb_id}", {"append_to_response": "external_ids,alternative_titles"}
        )
        seasons = self._seasons(tmdb_id, _season_numbers(show))
        ids = show.get("external_ids")
        ids = ids if isinstance(ids, Mapping) else {}
        original = self._unshared(
            _original(show.get("name"), show.get("original_name")),
            tmdb_id,
            self.named,
            name_of,
        )
        written = tuple(
            spelt
            for one in _written(
                show.get("original_language"), show.get("name"), *(a.title for a in original)
            )
            for spelt in self._unshared((one,), tmdb_id, self.named, name_of)
        )
        try:
            return SeriesInfo(
                tmdb_id=tmdb_id,
                title=_text(show.get("name")) or "",
                tvdb_id=_positive(ids.get("tvdb_id")),
                imdb_id=_text(ids.get("imdb_id")),
                year=year_of(show.get("first_air_date")),
                original_language=_text(show.get("original_language")),
                status=_text(show.get("status")),
                runtime_minutes=_series_runtime(show, seasons),
                seasons=seasons,
                alt_titles=written
                + _alt_titles(dicts_in(show.get("alternative_titles"), "results"))
                + original
                + _marked(show.get("name"), show.get("origin_country")),
                by_date=show.get("type") in _BY_DATE,
                anime=_is_anime(show),
                whole=_is_whole(show, seasons),
            )
        except (ValueError, TypeError) as exc:
            raise TmdbResponseError(f"TMDB's series {tmdb_id} was unusable: {exc}") from None

    def latest_seasons(self, tmdb_id: int, count: int = 1) -> tuple[SeasonInfo, ...]:
        """The last *count* regular seasons TMDB lists for the series, with their episodes
        (tvdb_episode_id not fetched, as in ``series``): two calls however long the series
        is. Only these seasons come back, so this is never a whole series."""
        if count < 1:
            raise ValueError(f"count must be at least 1: {count}")
        regular = sorted(n for n in _season_numbers(self._get(f"/tv/{tmdb_id}")) if n > 0)
        return self._seasons(tmdb_id, regular[-count:])

    def tvdb_episode_ids(
        self, tmdb_id: int, episodes: Iterable[tuple[int, int]]
    ) -> dict[tuple[int, int], int | None]:
        """The TVDB id of each (season, episode) named, one call each; None where TMDB holds
        none. Raises TmdbResponseError when an answer lacks the tvdb_id field, so a missing
        id is never taken for one TMDB does not have."""
        found: dict[tuple[int, int], int | None] = {}
        for season, number in dict.fromkeys(episodes):
            ids = self._get(f"/tv/{tmdb_id}/season/{season}/episode/{number}/external_ids")
            if "tvdb_id" not in ids:
                raise TmdbResponseError(
                    f"TMDB's series {tmdb_id} season {season} episode {number} "
                    "came without its TVDB id field"
                )
            found[(season, number)] = _positive(ids["tvdb_id"])
        return found

    def named(self, name: str) -> tuple[NamedTitle, ...]:
        """The series a search for *name* gives first, one page of it: a call."""
        found = self._get("/search/tv", {"query": name, "include_adult": "false"})
        return self._named(found, "name", "first_air_date")

    def named_films(self, name: str, year: int) -> tuple[NamedTitle, ...]:
        """The films released anywhere in *year* that a search for *name* gives first, one page of
        it: a call."""
        found = self._get(
            "/search/movie", {"query": name, "include_adult": "false", "year": str(year)}
        )
        return self._named(found, "title", "release_date")

    @staticmethod
    def _named(found: Mapping[str, Any], name: str, dated: str) -> tuple[NamedTitle, ...]:
        return tuple(
            NamedTitle(
                tmdb_id,
                tuple(n for n in map(_text, (r.get(name), r.get(f"original_{name}"))) if n),
                year_of(r.get(dated)),
                float(p) if isinstance(p := r.get("popularity"), int | float) else 0.0,
            )
            for r in dicts_in(found, "results")
            if (tmdb_id := _positive(r.get("id"))) is not None
        )

    def _unshared(
        self,
        original: tuple[AltTitle, ...],
        tmdb_id: int,
        search: Callable[[str], Iterable[NamedTitle]],
        fold: Callable[[str], str],
        same_time: Callable[[int], bool] = lambda _year: True,
    ) -> tuple[AltTitle, ...]:
        """*original*, unless *search* finds another title of exactly that name, of a year a
        post of this one may carry. Left out too where the search fails: it cannot be told."""
        if not original:
            return ()
        name = fold(original[0].title)
        try:
            others = search(original[0].title)
        except TmdbError as exc:
            logger.warning("the titles named as %d could not be read: %s", tmdb_id, exc)
            return ()
        shared = any(
            o.tmdb_id != tmdb_id
            and o.year is not None
            and same_time(o.year)
            and name in map(fold, o.names)
            for o in others
        )
        return () if shared else original

    def some_seasons(self, tmdb_id: int, seasons: Iterable[int]) -> SeriesInfo:
        """The series with those of *seasons* it has, up to what one call gives, its ids and no
        other names: one call."""
        numbers = sorted(set(seasons))[: _APPEND_LIMIT - 1]
        wanted = ["external_ids", *(f"season/{n}" for n in numbers)]
        show = self._get(f"/tv/{tmdb_id}", {"append_to_response": ",".join(wanted)})
        ids = show.get("external_ids")
        ids = ids if isinstance(ids, Mapping) else {}
        try:
            found = tuple(
                SeasonInfo(
                    number,
                    tuple(
                        _episode(entry, number)
                        for entry in dicts_in(show.get(f"season/{number}"), "episodes")
                        if _positive(entry.get("episode_number")) is not None
                    ),
                )
                for number in numbers
            )
            return SeriesInfo(
                tmdb_id=tmdb_id,
                title=_text(show.get("name")) or "",
                tvdb_id=_positive(ids.get("tvdb_id")),
                imdb_id=_text(ids.get("imdb_id")),
                year=year_of(show.get("first_air_date")),
                status=_text(show.get("status")),
                runtime_minutes=_series_runtime(show, found),
                seasons=found,
            )
        except (ValueError, TypeError) as exc:
            raise TmdbResponseError(f"TMDB's series {tmdb_id} was unusable: {exc}") from None

    def movie(self, tmdb_id: int) -> MovieInfo:
        """The movie with its alternative titles, its cinema, digital and physical release
        dates (the earliest of each across countries) and the years of its premiere and cinema
        dates."""
        payload = self._get(
            f"/movie/{tmdb_id}", {"append_to_response": "alternative_titles,release_dates"}
        )
        releases = [
            release
            for country in dicts_in(payload.get("release_dates"), "results")
            for release in dicts_in(country, "release_dates")
        ]
        year = year_of(payload.get("release_date"))
        release_years = tuple(sorted({d.year for d in _dates(releases, _YEAR_TYPES)}))
        unshared = partial(
            self._unshared,
            tmdb_id=tmdb_id,
            search=lambda name: self.named_films(name, year) if year else (),
            fold=film_name_of,
            same_time=lambda other: year_fits(
                other, year or other, frozenset(release_years), frozenset()
            ),
        )
        original = unshared(_original(payload.get("title"), payload.get("original_title")))
        written = tuple(
            spelt
            for one in _written(
                payload.get("original_language"),
                payload.get("title"),
                *(a.title for a in original),
            )
            for spelt in unshared((one,))
        )
        try:
            return MovieInfo(
                tmdb_id=tmdb_id,
                title=_text(payload.get("title")) or "",
                imdb_id=_text(payload.get("imdb_id")),
                year=year,
                original_language=_text(payload.get("original_language")),
                cinema_date=_release_date(releases, _CINEMA_TYPES),
                digital_date=_release_date(releases, _DIGITAL_TYPES),
                physical_date=_release_date(releases, _PHYSICAL_TYPES),
                release_years=release_years,
                runtime_minutes=_positive(payload.get("runtime")),
                alt_titles=written
                + _alt_titles(dicts_in(payload.get("alternative_titles"), "titles"))
                + original,
            )
        except (ValueError, TypeError) as exc:
            raise TmdbResponseError(f"TMDB's movie {tmdb_id} was unusable: {exc}") from None

    def episode_groups(self, tmdb_id: int) -> tuple[EpisodeGroupSummary, ...]:
        payload = self._get(f"/tv/{tmdb_id}/episode_groups")
        return tuple(
            EpisodeGroupSummary(
                id=group_id,
                name=_text(entry.get("name")) or "",
                type=_int(entry.get("type")),
                episode_count=_int(entry.get("episode_count")) or 0,
                group_count=_int(entry.get("group_count")) or 0,
            )
            for entry in dicts_in(payload, "results")
            if (group_id := _text(entry.get("id"))) is not None
        )

    def episode_group(self, group_id: str) -> EpisodeGroup:
        """One group's order: each episode with the group and place TMDB gives it."""
        payload = self._get(f"/tv/episode_group/{group_id}")
        episodes: list[GroupedEpisode] = []
        for group in dicts_in(payload, "groups"):
            group_order = _int(group.get("order"))
            for entry in dicts_in(group, "episodes"):
                episode_id = _positive(entry.get("id"))
                order = _int(entry.get("order"))
                season = _int(entry.get("season_number"))
                number = _int(entry.get("episode_number"))
                if (
                    group_order is None
                    or episode_id is None
                    or order is None
                    or season is None
                    or number is None
                ):
                    continue
                episodes.append(GroupedEpisode(episode_id, group_order, order, season, number))
        return EpisodeGroup(
            id=group_id,
            name=_text(payload.get("name")) or "",
            type=_int(payload.get("type")),
            episodes=tuple(episodes),
        )

    def find_by_tvdb(self, tvdb_id: int) -> FindResult:
        """What TMDB holds for a TVDB id: the series and the episodes it matches."""
        payload = self._get(f"/find/{tvdb_id}", {"external_source": "tvdb_id"})
        series = next(
            (
                found
                for entry in dicts_in(payload, "tv_results")
                if (found := _positive(entry.get("id"))) is not None
            ),
            None,
        )
        episodes: list[FoundEpisode] = []
        for entry in dicts_in(payload, "tv_episode_results"):
            show_id = _positive(entry.get("show_id"))
            episode_id = _positive(entry.get("id"))
            season = _int(entry.get("season_number"))
            number = _positive(entry.get("episode_number"))
            if show_id and episode_id and season is not None and number:
                episodes.append(FoundEpisode(show_id, episode_id, season, number))
        return FindResult(series_tmdb_id=series, episodes=tuple(episodes))

    def changed_ids(self, kind: str, start: date, end: date) -> tuple[int, ...]:
        """The ids of every series (kind "tv") or movie (kind "movie") that changed from
        *start* to *end*; TMDB keeps this to two weeks. Reads every page."""
        if kind not in ("tv", "movie"):
            raise ValueError(f"kind must be 'tv' or 'movie': {kind!r}")
        found: list[int] = []
        page, pages = 1, 1
        while page <= pages:
            if page > _MAX_CHANGE_PAGES:
                raise TmdbResponseError("TMDB's list of changes ran past the page limit")
            payload = self._get(
                f"/{kind}/changes",
                {"start_date": start.isoformat(), "end_date": end.isoformat(), "page": page},
            )
            pages = _int(payload.get("total_pages")) or 1
            found.extend(
                found_id
                for entry in dicts_in(payload, "results")
                if (found_id := _positive(entry.get("id"))) is not None
            )
            page += 1
        return tuple(found)

    def _seasons(self, tmdb_id: int, numbers: list[int]) -> tuple[SeasonInfo, ...]:
        payloads: dict[int, Mapping[str, Any]] = {}
        for start in range(0, len(numbers), _APPEND_LIMIT):
            batch = numbers[start : start + _APPEND_LIMIT]
            answer = self._get(
                f"/tv/{tmdb_id}",
                {"append_to_response": ",".join(f"season/{n}" for n in batch)},
            )
            for number in batch:
                season = answer.get(f"season/{number}")
                if not isinstance(season, Mapping) or not isinstance(season.get("episodes"), list):
                    raise TmdbResponseError(f"TMDB's series {tmdb_id} came without season {number}")
                payloads[number] = season
        seasons: list[SeasonInfo] = []
        for number, season in payloads.items():
            listed = [
                entry
                for entry in dicts_in(season, "episodes")
                if _positive(entry.get("episode_number")) is not None
            ]
            try:
                episodes = tuple(_episode(entry, number) for entry in listed)
                seasons.append(SeasonInfo(season_number=number, episodes=episodes))
            except (ValueError, TypeError) as exc:
                raise TmdbResponseError(
                    f"TMDB's series {tmdb_id} season {number} was unusable: {exc}"
                ) from None
        return tuple(seasons)

    def _get(self, path: str, params: dict[str, object] | None = None) -> dict[str, Any]:
        try:
            response = self._http.get(
                path,
                headers=self._headers,
                params=params or {},
                max_bytes=_MAX_BYTES,
                redact=(self._token,),
            )
        except SafeHTTPRateLimited as exc:
            raise TmdbRateLimitedError("TMDB's request limit is reached", exc.retry_after) from None
        except SafeHTTPError as exc:
            raise _http_error(exc) from None
        except (SSRFRefused, requests.RequestException) as exc:
            raise TmdbUnreachableError(
                f"TMDB could not be reached ({type(exc).__name__})"
            ) from None
        try:
            payload = response.json()
        except ValueError:
            raise TmdbResponseError("TMDB's answer was not JSON") from None
        if not isinstance(payload, dict):
            raise TmdbResponseError("TMDB's answer was not an object")
        return payload


def _http_error(exc: SafeHTTPError) -> TmdbError:
    status = exc.status_code
    if status in (401, 403):
        return TmdbAuthError(f"TMDB refused the read token (HTTP {status})")
    if status == 404:
        return TmdbNotFoundError("TMDB has no such item (HTTP 404)")
    if no_answer(exc):
        return TmdbUnreachableError("TMDB did not answer")
    return TmdbError(f"TMDB request failed ({exc.status_words})")
