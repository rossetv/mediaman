"""Anime ID mapping: TVDB and TMDB series ids to AniDB ids, with each one's default season and
episode offset, read from the Anime-Lists project's ``anime-list-master.xml``.

The list has no clear licence, so it is never shipped with mediaman: it is fetched at run time
into the data folder, at most once a week, with a conditional GET (ETag / Last-Modified). The last
good copy stays when a fetch fails or answers something that does not parse. A missing, unreachable
or corrupt list gives an empty lookup and one warning, never an error.

A series can map to several AniDB entries (one per season or cour), so a lookup answers a tuple.
``episode_offset`` is what to add to an AniDB episode number to get the episode number in the
season; ``season`` is None where the list names none, and ``absolute`` is True only where the list
marks the entry absolute-numbered (an explicit ``a``), never for a missing or unreadable season.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import requests
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from mediaman import __version__
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError, SSRFRefused

logger = logging.getLogger(__name__)

_URL = "https://raw.githubusercontent.com/Anime-Lists/anime-lists/master/anime-list-master.xml"
_USER_AGENT = f"mediaman/{__version__}"
_FILE_NAME = "anime-list-master.xml"
_STATE_NAME = "anime-list-master.json"
_MAX_BYTES = 10 * 1024 * 1024
_TIMEOUT_S = (5.0, 30.0)
_TOTAL_TIMEOUT_S = 60.0
REFRESH_AFTER_S = 7 * 24 * 3600
#: After a failed fetch, wait this long before asking again.
RETRY_AFTER_S = 3600


@dataclass(frozen=True)
class AnimeEntry:
    anidb_id: int
    season: int | None
    episode_offset: int
    absolute: bool = False


_NUMBER = re.compile(r"-?[0-9]{1,9}")


def _number(value: str | None) -> int | None:
    """The integer in an attribute, or None when it is not a plain one (so its row is skipped)."""
    if value is None or _NUMBER.fullmatch(value) is None:
        return None
    return int(value)


@dataclass(frozen=True)
class AnimeLookup:
    """The parsed list. An empty one is a valid answer: nothing is mapped."""

    by_tvdb: dict[int, tuple[AnimeEntry, ...]]
    by_tmdb: dict[int, tuple[AnimeEntry, ...]]

    def for_tvdb(self, tvdb_id: int) -> tuple[AnimeEntry, ...]:
        return self.by_tvdb.get(tvdb_id, ())

    def for_tmdb(self, tmdb_id: int) -> tuple[AnimeEntry, ...]:
        return self.by_tmdb.get(tmdb_id, ())


def parse(xml: bytes) -> AnimeLookup:
    """Parse the list; raises ``ValueError`` when it is not the list."""
    try:
        root = ElementTree.fromstring(xml)
    except (ElementTree.ParseError, DefusedXmlException) as exc:
        raise ValueError("not a valid anime list") from exc
    if root.tag != "anime-list":
        raise ValueError("not an anime list")
    tvdb: dict[int, list[AnimeEntry]] = {}
    tmdb: dict[int, list[AnimeEntry]] = {}
    for node in root.iter("anime"):
        anidb_id = _number(node.get("anidbid"))
        if anidb_id is None or anidb_id <= 0:
            continue
        tvdb_id = _number(node.get("tvdbid"))
        if tvdb_id is not None and tvdb_id > 0:
            tvdb.setdefault(tvdb_id, []).append(
                AnimeEntry(
                    anidb_id,
                    _number(node.get("defaulttvdbseason")),
                    _number(node.get("episodeoffset")) or 0,
                    node.get("defaulttvdbseason") == "a",
                )
            )
        tmdb_id = _number(node.get("tmdbtv"))
        if tmdb_id is not None and tmdb_id > 0:
            tmdb.setdefault(tmdb_id, []).append(
                AnimeEntry(
                    anidb_id,
                    _number(node.get("tmdbseason")),
                    _number(node.get("tmdboffset")) or 0,
                    node.get("tmdbseason") == "a",
                )
            )
    return AnimeLookup(
        {k: tuple(v) for k, v in tvdb.items()}, {k: tuple(v) for k, v in tmdb.items()}
    )


class AnimeLists:
    """The list kept in *data_dir*: ``refresh`` fetches it when due, ``lookup`` reads it."""

    def __init__(
        self,
        data_dir: str | os.PathLike[str],
        *,
        http: SafeHTTPClient | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._file = Path(data_dir) / _FILE_NAME
        self._state_file = Path(data_dir) / _STATE_NAME
        self._http = http or SafeHTTPClient(default_timeout=_TIMEOUT_S)
        self._clock = clock
        self._failed_at: float | None = None
        self._warned = False
        # the file's (mtime, size, inode) and what parsing it gave; None when it did not parse
        self._parsed: tuple[tuple[int, int, int], AnimeLookup | None] | None = None

    def lookup(self) -> AnimeLookup:
        """The list on disk, parsed once per version of the file; empty (with one warning)
        when it is missing or corrupt."""
        try:
            lookup = self._load()
        except OSError as exc:
            self._warn(f"anime list unavailable ({type(exc).__name__}); anime mapping is empty")
            return AnimeLookup({}, {})
        if lookup is None:
            self._warn("anime list unavailable (ValueError); anime mapping is empty")
            return AnimeLookup({}, {})
        return lookup

    def _load(self) -> AnimeLookup | None:
        """The parsed file, None when it does not parse (remembered per version of the file,
        so a corrupt copy is not parsed again on every lookup); raises OSError when unreadable."""
        stat = self._file.stat()
        version = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        if self._parsed is None or self._parsed[0] != version:
            data = self._file.read_bytes()
            try:
                self._parsed = (version, parse(data))
            except ValueError:
                self._parsed = (version, None)
        return self._parsed[1]

    def _have_good_copy(self) -> bool:
        try:
            return self._load() is not None
        except OSError:
            return False

    def refresh(self) -> bool:
        """Fetch the list when it is a week old (or absent); True when the file on disk is
        current afterwards. A failure keeps the last good copy and is never raised."""
        state = self._read_state()
        now = self._clock()
        have = self._have_good_copy()
        checked = state.get("checked_at")
        if have and isinstance(checked, int | float) and 0 <= now - checked < REFRESH_AFTER_S:
            return True
        if self._failed_at is not None and 0 <= now - self._failed_at < RETRY_AFTER_S:
            return False
        headers = {"User-Agent": _USER_AGENT}
        etag, modified = state.get("etag"), state.get("last_modified")
        if have and isinstance(etag, str):
            headers["If-None-Match"] = etag
        if have and isinstance(modified, str):
            headers["If-Modified-Since"] = modified
        try:
            response = self._http.get(
                _URL,
                headers=headers,
                max_bytes=_MAX_BYTES,
                follow_redirects=True,
                total_timeout=_TOTAL_TIMEOUT_S,
            )
            body = response.content
            parse(body)
            self._write(body)
            self._write_state(
                {
                    "checked_at": now,
                    "etag": response.headers.get("ETag"),
                    "last_modified": response.headers.get("Last-Modified"),
                }
            )
        except SafeHTTPError as exc:
            if exc.status_code == 304 and have:
                self._write_state({**state, "checked_at": now})
                return True
            return self._failed(f"HTTP {exc.status_code}", now)
        except (SSRFRefused, requests.RequestException, ValueError, OSError) as exc:
            return self._failed(type(exc).__name__, now)
        return True

    def _failed(self, why: str, now: float) -> bool:
        self._failed_at = now
        self._warn(f"anime list could not be refreshed ({why}); keeping the last copy")
        return False

    def _warn(self, message: str) -> None:
        if not self._warned:
            self._warned = True
            logger.warning(message)

    def _read_state(self) -> dict[str, object]:
        try:
            state = json.loads(self._state_file.read_text())
        except (OSError, ValueError):
            return {}
        return state if isinstance(state, dict) else {}

    def _write_state(self, state: dict[str, object]) -> None:
        self._write(json.dumps(state).encode(), self._state_file)

    def _write(self, content: bytes, path: Path | None = None) -> None:
        """Write atomically: a temp file beside the target, then a rename."""
        path = path or self._file
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
            os.replace(temp, path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise
