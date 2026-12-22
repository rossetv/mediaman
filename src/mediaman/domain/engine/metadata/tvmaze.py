"""TVmaze as a second opinion on a series' episode numbering.

TVmaze's data is licensed CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/):
anything shown to a person that comes from here must credit TVmaze (https://www.tvmaze.com).

Every call goes through ``SafeHTTPClient`` with a size cap. A failure raises a
``TvmazeError`` subclass; an empty answer is never made up. ``/lookup/shows`` answers 301
to the show's own URL. The client this module builds allows only TVmaze's API host, so a
redirect elsewhere is refused before it is followed; the final host is checked again for a
client passed in.

TVmaze files a special under the season it belongs to, with no episode number. Here every
special is season 0, numbered 1, 2, ... in the order TVmaze lists them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import requests

from mediaman.domain.engine.metadata.types import EpisodeInfo, SeasonInfo
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError, SSRFRefused
from mediaman.platform.http.client import SafeHTTPRateLimited, no_answer

_HOST = "api.tvmaze.com"
_BASE = f"https://{_HOST}"
#: A long-running daily show lists thousands of episodes.
_MAX_BYTES = 8 * 1024 * 1024
_CONNECT_TIMEOUT_S = 5.0


class TvmazeError(Exception):
    """Base of every error this module raises."""


class TvmazeNotFoundError(TvmazeError):
    """TVmaze has no such show."""


class TvmazeRateLimitedError(TvmazeError):
    """TVmaze's request limit is reached; retry_after is its Retry-After in seconds, if sent."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class TvmazeResponseError(TvmazeError):
    """TVmaze answered with something that is not the data asked for, or from another host."""


@dataclass(frozen=True, slots=True)
class TvmazeShow:
    tvmaze_id: int
    title: str
    tvdb_id: int | None = None
    imdb_id: str | None = None
    year: int | None = None
    status: str | None = None
    runtime_minutes: int | None = None


def _positive(value: object) -> int | None:
    ok = isinstance(value, int) and not isinstance(value, bool) and value > 0
    return value if ok else None  # type: ignore[return-value]


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _air_time(entry: Mapping[str, Any]) -> str | None:
    """The airstamp in UTC, else the bare airdate (no time of day is made up for it)."""
    stamp = _text(entry.get("airstamp"))
    if stamp is not None:
        try:
            parsed = datetime.fromisoformat(stamp)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.tzinfo is not None:
            return parsed.astimezone(UTC).isoformat()
    return _text(entry.get("airdate"))


def _year(value: object) -> int | None:
    text = _text(value)
    return int(text[:4]) if text and text[:4].isdigit() else None


class TvmazeClient:
    def __init__(self, *, http: SafeHTTPClient | None = None, timeout: float = 20.0) -> None:
        self._http = http or SafeHTTPClient(
            _BASE,
            default_timeout=(min(_CONNECT_TIMEOUT_S, timeout), timeout),
            allowed_hosts=frozenset({_HOST}),
        )

    def lookup(self, *, tvdb_id: int | None = None, imdb_id: str | None = None) -> TvmazeShow:
        """The show with this TVDB or IMDb id. Raises TvmazeNotFoundError when TVmaze has none."""
        if (tvdb_id is None) == (imdb_id is None):
            raise ValueError("give exactly one of tvdb_id and imdb_id")
        params: dict[str, object] = (
            {"thetvdb": tvdb_id} if tvdb_id is not None else {"imdb": imdb_id}
        )
        show = self._get("/lookup/shows", params, follow=True)
        if not isinstance(show, Mapping):
            raise TvmazeResponseError("TVmaze's show was not an object")
        externals = show.get("externals")
        externals = externals if isinstance(externals, Mapping) else {}
        tvmaze_id = _positive(show.get("id"))
        title = _text(show.get("name"))
        if tvmaze_id is None or title is None:
            raise TvmazeResponseError("TVmaze's show had no id or name")
        return TvmazeShow(
            tvmaze_id=tvmaze_id,
            title=title,
            tvdb_id=_positive(externals.get("thetvdb")),
            imdb_id=_text(externals.get("imdb")),
            year=_year(show.get("premiered")),
            status=_text(show.get("status")),
            runtime_minutes=_positive(show.get("averageRuntime")) or _positive(show.get("runtime")),
        )

    def episodes(self, tvmaze_id: int) -> tuple[SeasonInfo, ...]:
        """Every episode, specials included (as season 0), grouped by season in order."""
        listing = self._get(f"/shows/{tvmaze_id}/episodes", {"specials": 1})
        if not isinstance(listing, list):
            raise TvmazeResponseError("TVmaze's episode list was not a list")
        by_season: dict[int, list[EpisodeInfo]] = {}
        specials = 0
        for entry in listing:
            if not isinstance(entry, Mapping):
                continue
            number = _positive(entry.get("number"))
            if number is None:
                specials += 1
                season, number = 0, specials
            else:
                found = _positive(entry.get("season"))
                if found is None:
                    continue
                season = found
            by_season.setdefault(season, []).append(
                EpisodeInfo(
                    season_number=season,
                    episode_number=number,
                    title=_text(entry.get("name")),
                    air_date_utc=_air_time(entry),
                    aired_on=_text(entry.get("airdate")),
                    after_midnight="00:00" <= (_text(entry.get("airtime")) or "") <= "05:00",
                    runtime_minutes=_positive(entry.get("runtime")),
                )
            )
        return tuple(SeasonInfo(n, tuple(eps)) for n, eps in sorted(by_season.items()))

    def _get(self, path: str, params: dict[str, object], *, follow: bool = False) -> Any:
        try:
            response = self._http.get(
                path,
                params=params,
                headers={"Accept": "application/json"},
                max_bytes=_MAX_BYTES,
                follow_redirects=follow,
            )
        except SafeHTTPRateLimited as exc:
            raise TvmazeRateLimitedError(
                "TVmaze's request limit is reached", exc.retry_after
            ) from None
        except SafeHTTPError as exc:
            if no_answer(exc):
                raise TvmazeError("TVmaze did not answer") from None
            if exc.status_code == 0:
                raise TvmazeResponseError(
                    "TVmaze's address or a redirect was refused by the outbound guard"
                ) from None
            if exc.status_code == 404:
                raise TvmazeNotFoundError("TVmaze has no such show (HTTP 404)") from None
            raise TvmazeError(f"TVmaze request failed (HTTP {exc.status_code})") from None
        except (SSRFRefused, requests.RequestException) as exc:
            raise TvmazeError(f"TVmaze could not be reached ({type(exc).__name__})") from None
        if urlsplit(str(response.url)).hostname != _HOST:
            raise TvmazeResponseError("TVmaze redirected to another host; refused")
        try:
            return response.json()
        except ValueError:
            raise TvmazeResponseError("TVmaze's answer was not JSON") from None
