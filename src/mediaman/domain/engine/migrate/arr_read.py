"""A read-only client for the Sonarr v3 and Radarr v3 APIs.

Only GET is reachable from here: the class holds no method that sends
anything else. It returns the apps' JSON untouched.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlencode, urlsplit

import requests

from mediaman.platform.http import SafeHTTPClient, SafeHTTPError

#: To connect, and between bytes: a whole library is one answer.
_TIMEOUT_SECONDS = (5.0, 120.0)
#: How long one request may take in all, its tries included, so a server that hangs or trickles
#: its answer is let go.
_DEADLINE_SECONDS = 300.0
#: The same for what an app says of itself, which takes it no time.
_HELLO_SECONDS = 15.0
#: A library of tens of thousands of titles fits well within this.
_MAX_BYTES = 64 * 1024 * 1024
_ATTEMPTS = 4
_PAUSE_SECONDS = 1.0
_PAGE_SIZE = 500
# Stops a server that never reports an end from keeping the loop for ever.
_MAX_PAGES = 10_000
_FILE_ID_CHUNK = 100

logger = logging.getLogger(__name__)


class ArrReadError(RuntimeError):
    """An arr could not be read. The text is for the person setting up: it names the app, never
    the key, a path on it or the kind of exception; the detail goes to the log."""


class _NotFoundError(ArrReadError):
    """The app has no such path (HTTP 404)."""


class ArrKeyRefused(ArrReadError):
    """The app refused the API key."""


class ArrUnanswered(ArrReadError):
    """Nothing answered at the address."""


def _check_url(label: str, url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ArrReadError(f"{label}'s address must start with http:// or https://")
    return url.rstrip("/")


def _transport_words(error_class: str) -> str:
    """A connection failure in plain words, from the name of the exception class."""
    if "Timeout" in error_class:
        return "no answer in time"
    if "SSL" in error_class:
        return "the secure connection failed"
    return "connection failed"


def _nothing() -> None:
    return None


class ArrReader:
    """Reads one Sonarr or Radarr. ``label`` says what it brings and only names it in errors.

    Each request goes through the outbound client, which checks the address again and pins
    it, caps the answer and holds it to a deadline. *check* is called before each request and
    may raise to stop the read.
    """

    def __init__(
        self,
        label: str,
        base_url: str,
        api_key: str,
        *,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        check: Callable[[], None] = _nothing,
    ) -> None:
        self._label = label
        self._http = SafeHTTPClient(
            _check_url(label, base_url),
            session=session,
            default_timeout=_TIMEOUT_SECONDS,
            default_max_bytes=_MAX_BYTES,
        )
        self._key = api_key
        self._sleep = sleep
        self._check = check
        #: What was read otherwise than asked, in plain words, for the run's report.
        self.notes: list[str] = []

    def _refused(self, exc: SafeHTTPError) -> ArrReadError | None:
        """The error to stop at for *exc*, or None when it is worth another try."""
        status = exc.status_code
        if status == 0:
            if exc.body_snippet.startswith("transport error"):
                return None
            if "deadline" in exc.body_snippet:
                return ArrUnanswered(f"{self._label} did not answer in time")
            return ArrReadError(f"{self._label}'s address is one mediaman will not connect to")
        if 200 <= status < 300:
            if "too large" in exc.body_snippet:
                return ArrReadError(f"{self._label} gave an answer too large to read")
            return ArrReadError(f"{self._label} gave an answer mediaman could not read")
        if status >= 500:
            return None
        if status in (401, 403):
            return ArrKeyRefused(f"{self._label} refused the API key (HTTP {status})")
        if 300 <= status < 400:
            return ArrReadError(
                f"{self._label} redirected the request (HTTP {status}); give the address it answers on"
            )
        if status == 404:
            return _NotFoundError(f"{self._label} did not recognise the request (HTTP 404)")
        return ArrReadError(f"{self._label} answered with an error (HTTP {status})")

    # Any: the apps' JSON is passed through as it came.
    def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        version: str = "v3",
        within: float | None = None,
    ) -> Any:
        name = path.partition("?")[0]
        problem = ""
        # One deadline for the request, all its tries included: each gets what is left.
        deadline = time.monotonic() + (within or _DEADLINE_SECONDS)
        for attempt in range(_ATTEMPTS):
            if attempt:
                self._sleep(_PAUSE_SECONDS * attempt)
            self._check()
            left = deadline - time.monotonic()
            if left <= 0:
                raise ArrUnanswered(f"{self._label} did not answer in time")
            try:
                # No redirect is followed: the key is a header and would go wherever it points.
                response = self._http.get(
                    f"/api/{version}/{path}",
                    retry=False,
                    headers={"X-Api-Key": self._key},
                    params=params,
                    timeout=(min(_TIMEOUT_SECONDS[0], left), min(_TIMEOUT_SECONDS[1], left)),
                    total_timeout=left,
                    redact=(self._key,),
                )
            except SafeHTTPError as exc:
                refused = self._refused(exc)
                if refused is not None:
                    raise refused from None
                # The status or the class name alone: a message can hold the whole URL.
                problem = (
                    f"it answered with an error, HTTP {exc.status_code}"
                    if exc.status_code
                    else _transport_words(exc.body_snippet.rpartition(" ")[2])
                )
                continue
            except requests.RequestException as exc:
                problem = _transport_words(type(exc).__name__)
                continue
            try:
                return response.json()
            except ValueError:
                raise ArrReadError(
                    f"{self._label} gave an answer mediaman could not read"
                ) from None
        logger.warning("%s %s: %s after %d tries", self._label, name, problem, _ATTEMPTS)
        raise ArrUnanswered(
            f"{self._label} could not be reached ({problem}) after {_ATTEMPTS} tries"
        )

    def _list(self, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        data = self._get(path, params)
        if not isinstance(data, list):
            raise ArrReadError(f"{self._label} gave an answer mediaman could not read")
        return data

    def _paged(
        self, path: str, keep: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Every record, each cut down by *keep* as its page arrives, so no more than one
        page of whole records is ever held."""
        records: list[dict[str, Any]] = []
        first: list[Any] = []
        for page in range(1, _MAX_PAGES + 1):
            try:
                data = self._get(path, {"page": page, "pageSize": _PAGE_SIZE})
            except _NotFoundError as exc:
                if page == 1:
                    raise
                # Gone part-way through is not a build without it.
                raise ArrReadError(str(exc)) from None
            if not isinstance(data, dict) or not isinstance(data.get("records"), list):
                raise ArrReadError(f"{self._label} gave an answer mediaman could not read")
            batch = data["records"]
            if page == 1:
                first = batch[:1]
            elif batch[:1] == first:
                self.notes.append(
                    f"{self._label}'s {path} gave its first page again when asked for page {page};"
                    f" only the first {len(records)} records were read"
                )
                break
            records.extend(keep(r) for r in batch if isinstance(r, dict))
            # A short page is the last; a reported total is not relied on, as it can be missing.
            if len(batch) < _PAGE_SIZE:
                break
        return records

    def app_name(self) -> str:
        """What the app at this address says it is. One of another kind may know only an older
        address for the question."""
        for version in ("v3", "v1"):
            try:
                status = self._get("system/status", version=version, within=_HELLO_SECONDS)
            except (ArrKeyRefused, ArrUnanswered):
                raise
            except ArrReadError as exc:
                refused = exc
                continue
            name = status.get("appName") if isinstance(status, dict) else None
            if isinstance(name, str) and name:
                return name
            refused = ArrReadError(f"{self._label} did not say what it is")
        raise refused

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
            query = urlencode([("movieFileIds", i) for i in chunk])
            files.extend(self._list(f"moviefile?{query}"))
        return files

    def blocklist(self) -> list[dict[str, Any]]:
        """The blocklist, each entry cut down to the fields the adopters read; empty, with a
        note, from an older build that has no such path."""
        try:
            return self._paged("blocklist", slim_blocklist_entry)
        except _NotFoundError:
            self.notes.append(
                f"{self._label} has no blocklist to read (HTTP 404), so none was adopted"
            )
            return []

    def quality_profiles(self) -> list[dict[str, Any]]:
        return self._list("qualityprofile")

    def root_folders(self) -> list[dict[str, Any]]:
        return self._list("rootfolder")


def _file_id(movie: dict[str, Any]) -> int | None:
    file_id = movie.get("movieFileId") or (movie.get("movieFile") or {}).get("id")
    return int(file_id) if file_id else None


def movie_file_ids(movies: list[dict[str, Any]]) -> Iterator[int]:
    """The id of each movie's file, for the movies that have one."""
    for movie in movies:
        file_id = _file_id(movie)
        if file_id is not None:
            yield file_id


class PerSeries:
    """A series' episodes or episode files, read from the app each time they are asked for
    and never kept, so only the series being adopted is in memory."""

    def __init__(self, read: Callable[[int], list[dict[str, Any]]]) -> None:
        self._read = read

    def get(self, series_id: int, default: Any = None) -> list[dict[str, Any]]:
        return self._read(series_id)


class MovieFilesByMovie:
    """Each movie's file, read from Radarr one page of ``_FILE_ID_CHUNK`` movies at a time,
    in the order the movies are asked for, keeping only the page last read."""

    def __init__(self, reader: ArrReader, movies: list[dict[str, Any]]) -> None:
        self._reader = reader
        self._pairs = [(m["id"], f) for m in movies if (f := _file_id(m)) is not None]
        self._position = {movie_id: n for n, (movie_id, _) in enumerate(self._pairs)}
        self._page: set[int] = set()
        self._files: dict[Any, dict[str, Any]] = {}

    def get(self, movie_id: int, default: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if movie_id not in self._page:
            start = self._position.get(movie_id)
            if start is None:
                return default
            page = self._pairs[start : start + _FILE_ID_CHUNK]
            self._page = {m for m, _ in page}
            self._files = {}
            for f in self._reader.movie_files([file_id for _, file_id in page]):
                self._files[f.get("movieId")] = slim_file(f)
        return self._files.get(movie_id) or default


def _pick(record: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: record[k] for k in keys if k in record} if isinstance(record, dict) else {}


def _pick_each(records: Any, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    return [_pick(r, keys) for r in records] if isinstance(records, list) else []


_TITLE_KEYS = (
    "id", "title", "year", "tvdbId", "tmdbId", "imdbId", "sortTitle", "runtime", "monitored",
    "added", "path", "rootFolderPath", "qualityProfileId", "profileId",
)  # fmt: skip
_SERIES_KEYS = (
    *_TITLE_KEYS, "tvMazeId", "status", "monitorNewItems", "seriesType",
)  # fmt: skip
_MOVIE_KEYS = (*_TITLE_KEYS, "hasFile", "movieFileId")
_FILE_KEYS = (
    "id", "movieId", "relativePath", "size", "dateAdded", "sceneName", "releaseGroup",
)  # fmt: skip


_WINDOWS = re.compile(r"(?:[A-Za-z]:(?:[\\/]|$)|\\\\)")
#: Such a path as ``with_slashes`` writes it.
WINDOWS_WITH_SLASHES = re.compile(r"/(?:/|[A-Za-z]:(?:/|$))")


def with_slashes(path: str) -> str:
    """A path of an app as mediaman works with it: one on Windows, ``D:\\TV`` or
    ``\\\\box\\TV``, becomes ``/D:/TV`` or ``//box/TV``."""
    if not _WINDOWS.match(path):
        return path
    path = path.replace("\\", "/")
    return path if path.startswith("/") else f"/{path}"


def as_the_app_writes_it(path: str) -> str:
    """The path that ``with_slashes`` made *path* of."""
    if not WINDOWS_WITH_SLASHES.match(path):
        return path
    path = path.replace("/", "\\")
    if path.startswith("\\\\"):
        return path
    return f"{path[1:]}\\" if path.endswith(":") else path[1:]


def slim_folder(raw: dict[str, Any]) -> dict[str, Any]:
    """A root folder, its path with slashes."""
    return {**raw, **_paths_with_slashes(raw)}


def _paths_with_slashes(raw: dict[str, Any]) -> dict[str, str]:
    paths = {key: raw.get(key) for key in ("path", "rootFolderPath")}
    return {key: with_slashes(path) for key, path in paths.items() if isinstance(path, str)}


def slim_file(f: dict[str, Any]) -> dict[str, Any]:
    """An episode or movie file with only the fields the adopters read."""
    slim = _pick(f, _FILE_KEYS)
    if isinstance(name := f.get("relativePath"), str):
        # An app on Windows; no name mediaman can use holds a backslash.
        slim["relativePath"] = name.replace("\\", "/")
    if "language" in f:
        slim["language"] = _pick(f["language"], ("name",))
    if isinstance(f.get("languages"), list):
        slim["languages"] = _pick_each(f["languages"], ("name",))
    quality = f.get("quality")
    if isinstance(quality, dict):
        slim["quality"] = {
            "quality": _pick(quality.get("quality"), ("name",)),
            "revision": _pick(quality.get("revision"), ("version", "real")),
        }
    if "mediaInfo" in f:
        info = f["mediaInfo"]
        slim["mediaInfo"] = (
            _pick(info, ("videoDynamicRangeType", "videoDynamicRange"))
            if isinstance(info, dict)
            else None
        )
    return slim


def _slim_title(raw: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    slim = _pick(raw, keys) | _paths_with_slashes(raw)
    if "originalLanguage" in raw:
        slim["originalLanguage"] = _pick(raw["originalLanguage"], ("name",))
    if isinstance(raw.get("alternateTitles"), list):
        slim["alternateTitles"] = _pick_each(
            raw["alternateTitles"], ("title", "sceneSeasonNumber", "seasonNumber")
        )
    return slim


def slim_series(raw: dict[str, Any]) -> dict[str, Any]:
    """A series with only the fields the adopters read, as the apps' JSON names them."""
    slim = _slim_title(raw, _SERIES_KEYS)
    if isinstance(raw.get("seasons"), list):
        slim["seasons"] = _pick_each(raw["seasons"], ("seasonNumber", "monitored"))
    if "statistics" in raw:
        slim["statistics"] = _pick(raw["statistics"], ("episodeFileCount",))
    return slim


def slim_movie(raw: dict[str, Any]) -> dict[str, Any]:
    """A movie with only the fields the adopters read; its embedded file is slimmed too."""
    slim = _slim_title(raw, _MOVIE_KEYS)
    if isinstance(raw.get("movieFile"), dict):
        slim["movieFile"] = slim_file(raw["movieFile"])
    return slim


def slim_blocklist_entry(raw: dict[str, Any]) -> dict[str, Any]:
    """A blocklist entry with only the fields the adopters read."""
    slim = _pick(
        raw,
        (
            "sourceTitle",
            "movieId",
            "seriesId",
            "publishedDate",
            "indexer",
            "size",
            "message",
            "date",
        ),
    )
    for key in ("movie", "series"):
        if key in raw:
            slim[key] = _pick(raw[key], ("tmdbId", "tvdbId"))
    return slim
