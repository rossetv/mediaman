"""XEM (thexem.info) as the source of scene numbering and scene names.

XEM maps a series' TVDB numbering to the numbering releases use (scene season, episode and
absolute number). Its API asks clients to send a User-Agent that names them, so every call
carries ``mediaman/<version>``. A series XEM does not know answers ``"result": "failure"``
or an empty list; that is "no mapping", an empty result, and never an error.

Every call goes through ``SafeHTTPClient`` with a size cap; a failure raises an ``XemError``
subclass.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import requests

from mediaman import __version__
from mediaman.domain.engine.metadata.types import AltTitle, EpisodeInfo
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError, SSRFRefused
from mediaman.platform.http.client import SafeHTTPRateLimited

_BASE = "https://thexem.info"
_USER_AGENT = f"mediaman/{__version__}"
_SOURCE = "xem"
#: allNames answers for every series XEM knows, and is the larger of the two.
_MAX_BYTES = 16 * 1024 * 1024
_CONNECT_TIMEOUT_S = 5.0


class XemError(Exception):
    """Base of every error this module raises."""


class XemRateLimitedError(XemError):
    """XEM's request limit is reached; retry_after is its Retry-After in seconds, if sent."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class XemResponseError(XemError):
    """XEM answered with something that is not the data asked for."""


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _positive(value: object) -> int | None:
    number = _int(value)
    return number if number is not None and number > 0 else None


class XemClient:
    def __init__(self, *, http: SafeHTTPClient | None = None, timeout: float = 20.0) -> None:
        self._http = http or SafeHTTPClient(
            _BASE, default_timeout=(min(_CONNECT_TIMEOUT_S, timeout), timeout)
        )

    def mapping(self, tvdb_id: int) -> tuple[EpisodeInfo, ...]:
        """Each episode XEM maps for a TVDB series: its TVDB season, episode and absolute
        number with the scene ones. No mapping gives an empty tuple."""
        payload = self._get("/map/all", {"origin": "tvdb", "id": tvdb_id})
        data = self._data(payload)
        if not isinstance(data, list):
            return ()
        found: list[EpisodeInfo] = []
        for entry in data:
            tvdb = entry.get("tvdb") if isinstance(entry, Mapping) else None
            scene = entry.get("scene") if isinstance(entry, Mapping) else None
            if not isinstance(tvdb, Mapping) or not isinstance(scene, Mapping):
                continue
            season, episode = _int(tvdb.get("season")), _positive(tvdb.get("episode"))
            if season is None or season < 0 or episode is None:
                continue
            scene_season = _int(scene.get("season"))
            found.append(
                EpisodeInfo(
                    season_number=season,
                    episode_number=episode,
                    absolute_number=_positive(tvdb.get("absolute")),
                    scene_season=scene_season
                    if scene_season is not None and scene_season >= 0
                    else None,
                    scene_episode=_positive(scene.get("episode")),
                    scene_absolute=_positive(scene.get("absolute")),
                )
            )
        return tuple(found)

    def names(self, tvdb_id: int) -> tuple[AltTitle, ...]:
        """Every scene name XEM has for a TVDB series; a name that applies to one season
        carries it. An unknown series gives an empty tuple."""
        payload = self._get("/map/allNames", {"origin": "tvdb", "defaultNames": 1})
        data = self._data(payload)
        entries = data.get(str(tvdb_id)) if isinstance(data, Mapping) else None
        if not isinstance(entries, list):
            return ()
        found: list[AltTitle] = []
        for entry in entries:
            # A name is a bare string, or {name: season} where season -1 means every season.
            pairs = [(entry, None)] if isinstance(entry, str) else []
            if isinstance(entry, Mapping):
                pairs = [(n, s) for n, s in entry.items() if isinstance(n, str)]
            for name, season in pairs:
                number = _int(season)
                if name.strip():
                    found.append(
                        AltTitle(
                            title=name.strip(),
                            source=_SOURCE,
                            season_number=number if number is not None and number >= 0 else None,
                        )
                    )
        return tuple(dict.fromkeys(found))

    @staticmethod
    def _data(payload: dict[str, Any]) -> Any:
        if payload.get("result") != "success":
            return None
        return payload.get("data")

    def _get(self, path: str, params: dict[str, object]) -> dict[str, Any]:
        try:
            response = self._http.get(
                path,
                params=params,
                headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
                max_bytes=_MAX_BYTES,
            )
        except SafeHTTPRateLimited as exc:
            raise XemRateLimitedError("XEM's request limit is reached", exc.retry_after) from None
        except SafeHTTPError as exc:
            raise XemError(f"XEM request failed (HTTP {exc.status_code})") from None
        except (SSRFRefused, requests.RequestException) as exc:
            raise XemError(f"XEM could not be reached ({type(exc).__name__})") from None
        try:
            payload = response.json()
        except ValueError:
            raise XemResponseError("XEM's answer was not JSON") from None
        if not isinstance(payload, dict):
            raise XemResponseError("XEM's answer was not an object")
        return payload
