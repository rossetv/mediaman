"""A read-only client for the Sonarr v3 and Radarr v3 APIs.

Only GET is reachable from here: the class holds no method that sends
anything else. It returns the apps' JSON untouched.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlsplit

import requests

#: 5 s to connect, 120 s to read: a whole library is one answer.
_TIMEOUT_SECONDS = (5.0, 120.0)
_ATTEMPTS = 4
_PAUSE_SECONDS = 1.0
_PAGE_SIZE = 500
# Stops a server that never reports an end from keeping the loop for ever.
_MAX_PAGES = 10_000
_FILE_ID_CHUNK = 100


class ArrReadError(RuntimeError):
    """An arr could not be read. The text names the app and the path, never the key."""


class _NotFoundError(ArrReadError):
    """The app has no such path (HTTP 404)."""


def _check_url(label: str, url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ArrReadError(f"the {label} URL must start with http:// or https://")
    return url.rstrip("/")


class ArrReader:
    """Reads one Sonarr or Radarr. ``label`` ("Sonarr" or "Radarr") only names it in errors."""

    def __init__(
        self,
        label: str,
        base_url: str,
        api_key: str,
        *,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._label = label
        self._base = _check_url(label, base_url)
        self._session = session or requests.Session()
        self._session.headers["X-Api-Key"] = api_key
        self._sleep = sleep
        #: What was read otherwise than asked, in plain words, for the run's report.
        self.notes: list[str] = []

    # Any: the apps' JSON is passed through as it came.
    def _get(self, path: str, params: Any = None) -> Any:
        problem = ""
        for attempt in range(_ATTEMPTS):
            if attempt:
                self._sleep(_PAUSE_SECONDS * attempt)
            try:
                # The key is a header: a redirect would carry it to wherever it points.
                response = self._session.get(
                    f"{self._base}/api/v3/{path}",
                    params=params,
                    timeout=_TIMEOUT_SECONDS,
                    allow_redirects=False,
                )
            except requests.RequestException as exc:
                # The class name alone: a requests message can hold the whole URL.
                problem = f"could not connect ({type(exc).__name__})"
                continue
            if response.status_code >= 500:
                problem = f"HTTP {response.status_code}"
                continue
            if response.status_code in (401, 403):
                raise ArrReadError(
                    f"{self._label} refused the API key (HTTP {response.status_code})"
                )
            if 300 <= response.status_code < 400:
                raise ArrReadError(
                    f"{self._label} {path}: redirected (HTTP {response.status_code});"
                    " give the address it answers on"
                )
            if response.status_code == 404:
                raise _NotFoundError(f"{self._label} {path}: HTTP 404")
            if response.status_code >= 400:
                raise ArrReadError(f"{self._label} {path}: HTTP {response.status_code}")
            try:
                return response.json()
            except ValueError:
                raise ArrReadError(f"{self._label} {path}: the answer was not JSON") from None
        raise ArrReadError(f"{self._label} {path}: {problem} after {_ATTEMPTS} tries")

    def _list(self, path: str, params: Any = None) -> list[dict[str, Any]]:
        data = self._get(path, params)
        if not isinstance(data, list):
            raise ArrReadError(f"{self._label} {path}: expected a list")
        return data

    def _paged(self, path: str) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            try:
                data = self._get(path, {"page": page, "pageSize": _PAGE_SIZE})
            except _NotFoundError as exc:
                if page == 1:
                    raise
                # Gone part-way through is not a build without it.
                raise ArrReadError(str(exc)) from None
            if not isinstance(data, dict) or not isinstance(data.get("records"), list):
                raise ArrReadError(f"{self._label} {path}: expected a page of records")
            if page > 1 and data["records"][:1] == records[:1]:
                self.notes.append(
                    f"{self._label} {path} gave its first page again when asked for page {page};"
                    f" only the first {len(records)} records were read"
                )
                break
            records.extend(data["records"])
            # A short page is the last; a reported total is not relied on, as it can be missing.
            if len(data["records"]) < _PAGE_SIZE:
                break
        return records

    def series(self) -> list[dict[str, Any]]:
        return self._list("series")

    def episodes(self, series_id: int) -> list[dict[str, Any]]:
        return self._list("episode", {"seriesId": series_id})

    def episode_files(self, series_id: int) -> list[dict[str, Any]]:
        return self._list("episodefile", {"seriesId": series_id})

    def movies(self) -> list[dict[str, Any]]:
        return self._list("movie")

    def movie_files(self, file_ids: list[int]) -> list[dict[str, Any]]:
        """The files with these ids; Radarr lists them by id, not all at once."""
        files: list[dict[str, Any]] = []
        for start in range(0, len(file_ids), _FILE_ID_CHUNK):
            chunk = file_ids[start : start + _FILE_ID_CHUNK]
            files.extend(self._list("moviefile", [("movieFileIds", i) for i in chunk]))
        return files

    def blocklist(self) -> list[dict[str, Any]]:
        """The blocklist; empty, with a note, from an older build that has no such path."""
        try:
            return self._paged("blocklist")
        except _NotFoundError:
            self.notes.append(
                f"{self._label} has no blocklist to read (HTTP 404), so none was adopted"
            )
            return []

    def quality_profiles(self) -> list[dict[str, Any]]:
        return self._list("qualityprofile")

    def root_folders(self) -> list[dict[str, Any]]:
        return self._list("rootfolder")


def movie_file_ids(movies: list[dict[str, Any]]) -> Iterator[int]:
    """The id of each movie's file, for the movies that have one."""
    for movie in movies:
        file_id = movie.get("movieFileId") or (movie.get("movieFile") or {}).get("id")
        if file_id:
            yield int(file_id)
