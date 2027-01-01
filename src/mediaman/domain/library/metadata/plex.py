"""Plex API client for library scanning and watch history.

plexapi parses Plex responses with the stdlib xml.etree, which is exposed to
billion-laughs and external-entity attacks. defusedxml.defuse_stdlib is installed at
import time (idempotent, global) so every plexapi call is protected.

The hardened session and the data types live in _plex_session and _plex_types.
"""

from __future__ import annotations

import base64
import logging
import re
import warnings as _warnings
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote_plus, urlencode

import defusedxml
import defusedxml.ElementTree as ET
import requests as http_requests
from plexapi.exceptions import BadRequest, NotFound, PlexApiException
from plexapi.server import PlexServer

# Replace the stdlib XML modules with their defusedxml shims so any
# in-process consumer (notably plexapi, which we cannot modify) inherits
# the hardened parser.  ``defuse_stdlib`` is idempotent and safe to call
# from a module import body.
#
# defusedxml itself emits a DeprecationWarning when ``cElementTree`` is
# imported from inside defuse_stdlib on Python 3.13+ (the stdlib
# ``cElementTree`` module is gone but defusedxml still ships a shim for
# backwards-compatibility).  The pytest config promotes warnings to
# errors, so we suppress this single deprecation locally.  All real
# stdlib calls still route through the hardened parser.
with _warnings.catch_warnings():
    _warnings.filterwarnings(
        "ignore",
        message=r".*cElementTree.*deprecated.*",
        category=DeprecationWarning,
    )
    defusedxml.defuse_stdlib()

from mediaman.domain.library.metadata._plex_session import (  # noqa: F401
    _PLEX_MAX_BYTES,
    _PLEX_TIMEOUT_SECONDS,
    _PLEX_TOKEN_RE,
    _PlexBodyTooLarge,
    _SafePlexSession,
    _scrub_plex_token,
)
from mediaman.domain.library.metadata._plex_types import (  # noqa: F401
    _HISTORY_MAX_BYTES,
    PlexFile,
    PlexLibrarySection,
    PlexListedSeason,
    PlexMatched,
    PlexMovieItem,
    PlexSeasonItem,
    PlexTrackedFile,
    PlexWatchEntry,
    _movie_to_item,
    _season_to_item,
    _to_utc,
)
from mediaman.domain.library.metadata._plex_types import (
    PlexRatedItem as PlexRatedItem,
)
from mediaman.platform.http import (
    SafeHTTPClient,
    SafeHTTPError,
    SSRFRefused,
    resolve_safe_outbound_url,
)
from mediaman.shared.format import log_snippet
from mediaman.shared.scrub_filter import ScrubFilter, register_secret

logger = logging.getLogger(__name__)


class PlexResponseTooLarge(ValueError):
    """Raised when a Plex API response body exceeds the size cap.

    Subclasses ValueError so ValueError handlers also catch it. The scanner's
    fetch catch-all includes it so body-cap events on watch-history fetches do not
    propagate uncaught.
    """


class PlexHistoryUnavailable(PlexApiException):
    """A library's watch history could not be read; each of its items fails with this."""


_HISTORY_PAGE_SIZE = 500
# Far more than any library holds; a read still going past it is not converging.
_HISTORY_MAX_PAGES = 1000

_LISTING_PAGE_SIZE = 500
# Everything Plex lets a listing leave out of an episode but its key and its season's: a
# twelfth of the bytes. One it adds later is only sent along.
_KEYS_ONLY = {
    "excludeElements": "Collection,Country,Director,Genre,Guid,Image,Label,Media,Producer,"
    "Rating,Role,UltraBlurColors,Writer",
    "excludeFields": "addedAt,alt,art,audienceRating,audienceRatingImage,chapterSource,"
    "contentRating,duration,grandparentArt,grandparentGuid,grandparentKey,"
    "grandparentRatingKey,grandparentSlug,grandparentTheme,grandparentThumb,grandparentTitle,"
    "guid,index,key,lastViewedAt,loudnessAnalysisVersion,mediaCount,mediaCountOptimized,"
    "originalTitle,originallyAvailableAt,parentGuid,parentIndex,parentKey,parentThumb,"
    "parentTitle,summary,thumb,title,titleSort,type,updatedAt,url,viewCount,viewOffset,year",
}
_LISTING_MAX_PAGES = 1000
# Full records asked for in one request.
_FULL_PAGE_SIZE = 50

# What Plex's answer to a single request can fail with.
_REQUEST_ERRORS = (PlexApiException, http_requests.RequestException, SafeHTTPError, ET.ParseError)
# How much of a file Plex is asked to send to show that it can read it.
_PIECE_BYTES = 64 * 1024
_PART_KEY_RE = re.compile(r"/library/parts/[0-9]+/[0-9]+/file[\w.]*")

_HISTORY_READ_ERRORS = (
    PlexResponseTooLarge,
    http_requests.RequestException,
    PlexApiException,
    ET.ParseError,
)


def _history_entry(video: Any) -> PlexWatchEntry | None:
    """Return one history row as an entry, or None if it has no usable viewing."""
    viewed_at_ts = video.get("viewedAt")
    if not viewed_at_ts:
        return None
    # A single malformed ``viewedAt`` / ``accountID`` (non-numeric,
    # negative, garbage) would abort the entire history fetch
    # because both ``int(...)`` and ``datetime.fromtimestamp``
    # raise ``ValueError``/``OSError`` on bad input.  Skip the
    # offending row instead so a single corrupt record doesn't
    # silently zero out everyone's watch history.
    try:
        viewed_at = datetime.fromtimestamp(int(viewed_at_ts), tz=UTC)
        account_id = int(video.get("accountID", 0))
    except (ValueError, TypeError, OSError, OverflowError):
        logger.debug(
            "plex.history.skip_malformed viewedAt=%r accountID=%r",
            viewed_at_ts,
            video.get("accountID"),
        )
        return None
    return {"viewed_at": viewed_at, "account_id": account_id}


class _LibraryHistory:
    """One library's watch history, read from Plex once on first use.

    A failed read is kept and every lookup raises a fresh error chained to it, so each
    item of the library fails closed without the read being retried per item and without
    the stored error's traceback growing with every raise.
    """

    def __init__(self, client: PlexClient, library_id: str) -> None:
        self._client = client
        self.library_id = library_id
        self._loaded: tuple[dict[str, list[PlexWatchEntry]], dict[str, str]] | None = None
        self._error: Exception | None = None

    def load(self) -> tuple[dict[str, list[PlexWatchEntry]], dict[str, str]]:
        """Return the entries and the titles, each by item rating key."""
        if self._error is not None:
            raise PlexHistoryUnavailable(
                f"library {self.library_id} watch history unavailable: {self._error}"
            ) from self._error
        if self._loaded is None:
            try:
                self._loaded = self._client._read_library_history(self.library_id)
            except _HISTORY_READ_ERRORS as exc:
                self._error = exc
                raise
        return self._loaded


class PlexClient:
    def __init__(
        self,
        url: str,
        token: str,
        *,
        allowed_hosts: frozenset[str] | None = None,
    ) -> None:
        """Connect to Plex, revalidating the URL against the SSRF rules.

        A URL persisted before the checks tightened, or a host that now resolves to an
        internal address, is refused here with SSRFRefused; the caller should surface it
        as a configuration error.

        allowed_hosts is an optional SSRF allowlist applied to every outbound call
        (PINNED_EXTERNAL_HOSTS are always allowed). None keeps deny-list-only behaviour.
        """
        # Construction-time validation: cheap, and catches a stale or
        # newly-malicious Plex URL before any token-bearing request goes
        # out. Per-call validation in _SafePlexSession catches
        # rebinding attempts that happen between construction and use.
        # ``allowed_hosts`` is only forwarded when supplied so that test
        # monkeypatches of ``resolve_safe_outbound_url`` taking ``url``
        # alone are accepted.
        if allowed_hosts is None:
            safe, _hostname, _ip = resolve_safe_outbound_url(url)
        else:
            safe, _hostname, _ip = resolve_safe_outbound_url(url, allowed_hosts=allowed_hosts)
        if not safe:
            # Use a generic message — the URL itself may be sensitive
            # (LAN hostname / port topology) but we still want operators
            # to see the failure at startup.
            raise SSRFRefused(
                "Refusing to construct PlexClient: configured plex_url "
                "failed the SSRF guard. Verify the URL points to a "
                "reachable Plex server and is not an internal admin / "
                "metadata endpoint."
            )

        # Attach log scrubbing for the token so it is never emitted in
        # DEBUG output from urllib3, requests, or mediaman itself.
        # Idempotent — safe to call at construction time; repeated calls
        # with the same token do not stack filters.
        ScrubFilter.attach("urllib3.connectionpool", secrets=[token])
        register_secret(token)

        # Hardened session for everything plexapi does internally —
        # library enumeration, section scanning, raw queries. Without
        # this, plexapi's own ``requests.Session`` would not enforce
        # SSRF re-validation, redirect refusal, or body caps.
        self._safe_session = _SafePlexSession(allowed_hosts=allowed_hosts)
        self.server = PlexServer(url, token, session=self._safe_session)  # type: ignore[no-untyped-call]  # rationale: plexapi has no stubs
        # Raw HTTP calls that bypass plexapi (e.g. /status/sessions/history)
        # still route through SafeHTTPClient so the same controls apply
        # to those endpoints too.
        self._http = SafeHTTPClient(
            default_max_bytes=_HISTORY_MAX_BYTES,
            allowed_hosts=allowed_hosts,
        )
        # What the last listing of each library promised its watch history lookups: a
        # movie's key, a season's key with its episodes' keys, each with the library's
        # history, which is read in one go instead of once per item.
        self._movie_histories: dict[str, _LibraryHistory] = {}
        self._season_histories: dict[str, tuple[_LibraryHistory, list[str]]] = {}

    def _sections(self) -> list[Any]:
        """Return every library Plex has now."""
        # plexapi reads the list once and keeps it as long as the client lives.
        self.server.library.__dict__.pop("_loadSections", None)
        return list(self.server.library.sections())

    def get_libraries(self, *, counts: bool = False) -> list[PlexLibrarySection]:
        """Every library; with *counts*, each with how many titles it holds, one request each.

        A library whose count cannot be read is listed without one.
        """
        libraries: list[PlexLibrarySection] = []
        for section in self._sections():
            library: PlexLibrarySection = {
                "id": str(section.key),
                "type": section.type,
                "title": section.title,
            }
            folders = [str(f) for f in getattr(section, "locations", None) or () if f]
            if folders:
                library["folders"] = folders
            # Not getattr: a section built by hand may answer any name.
            uuid = vars(section).get("uuid")
            if isinstance(uuid, str) and uuid:
                library["uuid"] = uuid
            if counts:
                try:
                    library["count"] = int(section.totalSize)
                except (PlexApiException, http_requests.RequestException, TypeError, ValueError):
                    logger.warning("plex.library_count_failed library=%s", section.key)
            libraries.append(library)
        return libraries

    def get_movie_items(self, library_id: str) -> list[PlexMovieItem]:
        section = self.server.library.sectionByID(int(library_id))
        movies = [_movie_to_item(movie) for movie in section.all()]
        history = _LibraryHistory(self, library_id)
        self._movie_histories = {
            key: h for key, h in self._movie_histories.items() if h.library_id != library_id
        }
        for movie in movies:
            self._movie_histories[movie["plex_rating_key"]] = history
        return movies

    def get_show_seasons(self, library_id: str, *, specials: bool = False) -> list[PlexSeasonItem]:
        """Return all seasons across every show in a TV library, season 0 only with *specials*.

        The season directory is the parent of the first episode's file; its added date
        is the newest of the season's own addedAt and its episodes' addedAt.
        """
        section = self.server.library.sectionByID(int(library_id))
        history = _LibraryHistory(self, library_id)
        self._season_histories = {
            key: listed
            for key, listed in self._season_histories.items()
            if listed[0].library_id != library_id
        }
        results = []
        for show in self._in_full(section.all()):
            for season in show.seasons():
                if season.index == 0 and not specials:
                    continue
                item = _season_to_item(show, season)
                results.append(item)
                self._season_histories[item["plex_rating_key"]] = (
                    history,
                    [ep["key"] for ep in item["episodes"]],
                )
        return results

    def _in_full(self, listed: Sequence[Any]) -> Iterator[Any]:
        """Yield each title of a listing as its full record, read a page at a time.

        A listing gives only two genres a title, too few to tell an anime by.
        """
        for start in range(0, len(listed), _FULL_PAGE_SIZE):
            page = listed[start : start + _FULL_PAGE_SIZE]
            read = self._read_by_keys([str(title.ratingKey) for title in page])
            full = {str(title.ratingKey): title for title in read}
            for title in page:
                key = str(title.ratingKey)
                # One the page leaves out is asked for alone, never judged by its short record;
                # Plex raises for one it no longer has.
                yield full[key] if key in full else self.server.fetchItem(int(key))  # type: ignore[no-untyped-call]  # rationale: plexapi has no stubs

    def get_watch_history(self, rating_key: str) -> list[PlexWatchEntry]:
        """Return watch history for one item via /status/sessions/history/all, which is
        more reliable than plexapi's .history().

        A movie from get_movie_items is answered from its library's history, read once
        for all of them; any other key costs one request.
        """
        history = self._movie_histories.get(rating_key)
        if history is not None:
            return history.load()[0].get(rating_key, [])
        root = self._history_root({"metadataItemID": rating_key, "sort": "viewedAt:desc"})
        entries = (_history_entry(v) for v in root.findall(".//Video"))
        return [e for e in entries if e is not None]

    def _history_root(self, params: dict[str, str | int]) -> Any:
        """Fetch /status/sessions/history/all with *params* and return the parsed XML."""
        base_url = self.server._baseurl
        token = self.server._token
        # Use params= so values are properly URL-encoded and cannot
        # be manipulated via a crafted rating_key containing query separators.
        url = f"{base_url}/status/sessions/history/all"
        try:
            resp = self._http.get(
                url,
                params=params,
                headers={"X-Plex-Token": token},
                max_bytes=_HISTORY_MAX_BYTES,
            )
        except SafeHTTPError as exc:
            if "cap" in exc.body_snippet.lower() or "too large" in exc.body_snippet.lower():
                # Body-cap events surface as a domain exception so callers can
                # distinguish them from generic errors. PlexResponseTooLarge
                # inherits from ValueError, preserving compatibility with any
                # catcher that already uses ``except ValueError``.
                raise PlexResponseTooLarge(
                    log_snippet(_scrub_plex_token(exc.body_snippet))
                ) from exc
            raise http_requests.HTTPError(
                _scrub_plex_token(f"Plex history returned {exc.status_words}")
            ) from exc
        body = resp.content
        resp.close()
        return ET.fromstring(body)

    def _read_library_history(
        self, library_id: str
    ) -> tuple[dict[str, list[PlexWatchEntry]], dict[str, str]]:
        """Read every viewing in one library, newest first, page by page.

        Returns the entries and the titles, each by the rating key of the movie or
        episode watched.
        """
        entries: dict[str, list[PlexWatchEntry]] = {}
        titles: dict[str, str] = {}
        for v in self._library_history_rows(library_id, None):
            key = v.get("ratingKey")
            entry = _history_entry(v)
            if key and entry is not None:
                entries.setdefault(key, []).append(entry)
                titles[key] = v.get("title", "")
        return entries, titles

    def _library_history_rows(self, library_id: str, since: datetime | None) -> Iterator[Any]:
        """Yield each viewing in one library, newest first, from *since* on when given."""
        seen: set[tuple[str | None, str | None, str | None]] = set()
        start = 0
        for _ in range(_HISTORY_MAX_PAGES):
            params: dict[str, str | int] = {
                "librarySectionID": library_id,
                "sort": "viewedAt:desc",
                "X-Plex-Container-Start": start,
                "X-Plex-Container-Size": _HISTORY_PAGE_SIZE,
            }
            if since is not None:
                # The spelling plexapi's own history read uses.
                params["viewedAt>"] = int(since.timestamp())
            root = self._history_root(params)
            videos = root.findall(".//Video")
            rows = {(v.get("ratingKey"), v.get("viewedAt"), v.get("accountID")) for v in videos}
            if videos and rows <= seen:
                raise PlexHistoryUnavailable(
                    f"library {library_id} history paging made no progress at {start}"
                )
            seen |= rows
            yield from videos
            start += len(videos)
            total = root.get("totalSize")
            try:
                done = start >= int(total) if total else len(videos) < _HISTORY_PAGE_SIZE
            except ValueError as exc:
                raise PlexHistoryUnavailable(f"bad totalSize {total!r}") from exc
            if not videos or done:
                return
        raise PlexHistoryUnavailable(
            f"library {library_id} history exceeds {_HISTORY_MAX_PAGES} pages"
        )

    def latest_views(
        self, library_id: str, *, since: datetime | None = None
    ) -> tuple[dict[str, datetime], dict[str, str]]:
        """When each film or episode of a library was last watched, from *since* on when given.

        Returns those times by rating key, and the show of each episode watched by its key.
        Holds one time per title however many times it was watched.
        """
        latest: dict[str, datetime] = {}
        show_of: dict[str, str] = {}
        for v in self._library_history_rows(library_id, since):
            key = v.get("ratingKey")
            entry = _history_entry(v)
            if not key or entry is None:
                continue
            at = entry["viewed_at"]
            latest[key] = max(at, latest.get(key, at))
            show = v.get("grandparentRatingKey") or (v.get("grandparentKey") or "").rsplit("/")[-1]
            if show:
                show_of[key] = show
        return latest, show_of

    def _listing(self, library_id: str, params: dict[str, str | int]) -> Iterator[Any]:
        """Yield each element a library's listing gives for *params*, read page by page."""
        query = f"/library/sections/{int(library_id)}/all?{urlencode(params)}"
        start = 0
        for _ in range(_LISTING_MAX_PAGES):
            root = self.server.query(  # type: ignore[no-untyped-call]  # rationale: plexapi has no stubs
                query,
                headers={
                    "X-Plex-Container-Start": str(start),
                    "X-Plex-Container-Size": str(_LISTING_PAGE_SIZE),
                },
            )
            children = list(root) if root is not None else []
            yield from children
            start += len(children)
            total = root.get("totalSize") if root is not None else None
            done = start >= int(total) if total else len(children) < _LISTING_PAGE_SIZE
            if not children or done:
                return
        raise PlexApiException(f"library {library_id} listing exceeds {_LISTING_MAX_PAGES} pages")

    def count_movies(self, library_id: str) -> int:
        """How many films a library holds, read without listing any."""
        root = self.server.query(  # type: ignore[no-untyped-call]  # rationale: plexapi has no stubs
            f"/library/sections/{int(library_id)}/all?type=1",
            headers={"X-Plex-Container-Start": "0", "X-Plex-Container-Size": "0"},
        )
        total = root.get("totalSize") if root is not None else None
        if total is None:
            raise ValueError(f"library {library_id} gave no count")
        return int(total)

    def list_movie_keys(self, library_id: str) -> Iterator[str]:
        """Yield the key of each film of a library."""
        for element in self._listing(library_id, {"type": 1}):
            if key := element.get("ratingKey"):
                yield key

    def some_files(self, library_id: str, *, shows: bool) -> Iterator[PlexTrackedFile]:
        """Yield the file of each film, or episode, of a library as its listing gives it."""
        for element in self._listing(library_id, {"type": 4 if shows else 1}):
            for part in element.iter("Part"):
                if path := part.get("file"):
                    yield {"path": path, "size": int(part.get("size") or 0)}

    def list_seasons(self, library_id: str) -> Iterator[PlexListedSeason]:
        """Yield each season of a TV library but the specials, as its listing of seasons gives it."""
        for element in self._listing(library_id, {"type": 3}):
            key = element.get("ratingKey")
            if not key or element.get("index") == "0":
                continue
            updated = element.get("updatedAt")
            yield PlexListedSeason(
                key=key,
                show_key=element.get("parentRatingKey") or "",
                updated_at=datetime.fromtimestamp(int(updated), tz=UTC) if updated else None,
            )

    def list_episode_keys(self, library_id: str) -> Iterator[tuple[str, str]]:
        """Yield the key of each episode of a TV library with the key of its season."""
        for element in self._listing(library_id, {"type": 4, **_KEYS_ONLY}):
            key, season = element.get("ratingKey"), element.get("parentRatingKey")
            if key and season:
                yield key, season

    def changed_keys(self, library_id: str, *, shows: bool, since: datetime) -> set[str]:
        """The keys of the films, or of the shows, of a library added or changed after *since*.

        A show is changed when an episode of it is. Raises BadRequest when Plex
        does not take the filter.
        """
        stamp = int(since.timestamp())
        keys: set[str | None] = set()
        for field in ("updatedAt", "addedAt"):
            # The spelling plexapi sends for its "after" filter on a date.
            params: dict[str, str | int] = {"type": 4 if shows else 1, f"{field}>>": stamp}
            attribute = "grandparentRatingKey" if shows else "ratingKey"
            keys |= {e.get(attribute) for e in self._listing(library_id, params)}
        if shows:
            listing = self._listing(library_id, {"type": 2, "updatedAt>>": stamp})
            keys |= {e.get("ratingKey") for e in listing}
        return {key for key in keys if key}

    def _read_by_keys(self, keys: Sequence[str]) -> list[Any]:
        ids = [key for key in keys if key.isdecimal()]
        if not ids:
            return []
        path = f"/library/metadata/{','.join(ids)}?includeGuids=1"
        return list(self.server.fetchItems(path))  # type: ignore[no-untyped-call]  # rationale: plexapi has no stubs

    def read_movies(self, library_id: str, keys: Sequence[str]) -> list[PlexMovieItem]:
        """Read the films of *keys* in one request; one Plex no longer has is left out."""
        return [_movie_to_item(m) for m in self._read_by_keys(keys) if m.type == "movie"]

    def read_shows(self, library_id: str, keys: Sequence[str]) -> list[PlexSeasonItem]:
        """Read every season but the specials of the shows of *keys*, two requests a show."""
        seasons: list[PlexSeasonItem] = []
        for show in self._read_by_keys(keys):
            if show.type != "show":
                continue
            by_season: dict[str, list[Any]] = {}
            for episode in show.episodes():
                by_season.setdefault(str(episode.parentRatingKey), []).append(episode)
            for season in show.seasons():
                if season.index == 0:
                    continue
                episodes = by_season.get(str(season.ratingKey), [])
                seasons.append(_season_to_item(show, season, episodes))
        return seasons

    def read_match(self, key: str) -> PlexMatched | None:
        """What the film or show *key* is matched to now; None when Plex no longer has it."""
        path = f"/library/metadata/{int(key)}"
        try:
            item = self._ask(f"{path}?includeGuids=1")[0]
            listed = self._ask(f"{path}/allLeaves") if item.get("type") == "show" else item
        except (NotFound, IndexError):
            return None
        year = item.get("year") or ""
        return PlexMatched(
            guid=item.get("guid") or "",
            title=item.get("title") or "",
            year=int(year) if year.isdecimal() else None,
            ids=frozenset(g.get("id") or "" for g in item.findall("Guid")),
            files=frozenset(p.get("file") or "" for p in listed.iter("Part")),
            title_typed=any(f.get("name") == "title" for f in item.findall("Field")),
        )

    def match_candidates(self, key: str, term: str) -> dict[str, tuple[str, str]]:
        """What Plex would match the film or show *key* to for *term*, such as ``tmdb-603``: the
        name and the year, by guid."""
        asked = urlencode({"manual": 1, "title": term})
        found = self._ask(f"/library/metadata/{int(key)}/matches?{asked}")
        return {
            g: (e.get("name") or "", e.get("year") or "") for e in found if (g := e.get("guid"))
        }

    def has_match(self, library_id: str, guid: str, *, but: str) -> bool:
        """Whether a film or show of the library other than *but* is matched to *guid*."""
        asked = urlencode({"guid": guid})
        found = self._ask(f"/library/sections/{int(library_id)}/all?{asked}")
        return any(item.get("ratingKey") != but for item in found)

    def set_match(self, key: str, guid: str, name: str, year: str) -> None:
        """Match the film or show *key* to *guid*. Its key and what was watched of it stay, unless
        its library has another item of that match: Plex then merges the two at once."""
        # Plex refuses an empty year.
        asked = urlencode({"guid": guid, "name": name, **({"year": year} if year else {})})
        self.server.query(  # type: ignore[no-untyped-call]  # rationale: plexapi has no stubs
            f"/library/metadata/{int(key)}/match?{asked}", method=self._safe_session.put
        )

    def items_of_file(self, library_id: str, path: str, *, shows: bool) -> list[tuple[str, str]]:
        """The key and the guid of each film, or episode, of a library that has the file *path*."""
        # Plex lists every item whose path contains it.
        listed = self._listing(library_id, {"type": 4 if shows else 1, "file": path})
        return [
            (key, item.get("guid") or "")
            for item in listed
            if (key := item.get("ratingKey"))
            and any(part.get("file") == path for part in item.iter("Part"))
        ]

    def ask_for_credits(self, key: str) -> None:
        """Have Plex look for the credits of the film or episode *key*, unless it has them."""
        self._ask_to_detect(key, "credits")

    def ask_for_intros(self, key: str) -> None:
        """Have Plex look for the intros of the season of the episode *key* that it lacks."""
        self._ask_to_detect(key, "intro")

    def _ask_to_detect(self, key: str, what: str) -> None:
        try:
            self.server.query(  # type: ignore[no-untyped-call]  # rationale: plexapi has no stubs
                f"/library/metadata/{int(key)}/{what}?force=0", method=self._safe_session.put
            )
        except BadRequest as exc:
            # Plex answers 202 once the work is queued, which plexapi takes for an error.
            if not str(exc).startswith("(202)"):
                raise

    def _ask(self, path: str) -> Any:
        found = self.server.query(path)  # type: ignore[no-untyped-call]  # rationale: plexapi has no stubs
        return ET.fromstring("<MediaContainer/>") if found is None else found

    def _put(self, path: str) -> None:
        self.server.query(path, method=self._safe_session.put)  # type: ignore[no-untyped-call]  # rationale: plexapi has no stubs

    def _section_node(self, section: str) -> Any:
        for node in self._ask("/library/sections"):
            if node.get("key") == str(section):
                return node
        raise NotFound(f"Plex has no library {int(section)}")

    def folders(self, section: str) -> list[str]:
        """The folders the library is kept in, as Plex sees them."""
        locations = self._section_node(section).findall("Location")
        return [path for location in locations if (path := location.get("path"))]

    def set_folders(self, section: str, paths: Sequence[str]) -> None:
        """Make *paths* the library's folders; one left out is taken from it. No scan follows.

        Not plexapi's ``edit``, which refuses while a folder cannot be reached.
        """
        if not paths or not all(paths):
            raise ValueError("a library is never left without its folders")
        agent = self._section_node(section).get("agent")
        if not agent:
            raise PlexApiException(f"Plex names no agent for library {int(section)}")
        asked = urlencode([("agent", agent), *(("location", path) for path in paths)])
        self._put(f"/library/sections/{int(section)}?{asked}")
        kept = {path.rstrip("/\\") for path in self.folders(section)}
        if kept != {path.rstrip("/\\") for path in paths}:
            raise PlexApiException(f"Plex did not take the folders of library {int(section)}")

    def finds_folder(self, path: str) -> bool:
        """Whether Plex lists the folder *path* in the one above it."""
        folder = path.rstrip("/\\")
        cut = max(folder.rfind("/"), folder.rfind("\\"))
        # The top of a tree keeps its separator: "/" and "C:\".
        above = folder[:cut] if cut > 0 and folder[cut - 1] != ":" else folder[: cut + 1]
        encoded = base64.b64encode(above.encode()).decode()
        try:
            listed = self._ask(f"/services/browse/{encoded}?includeFiles=0")
        except (NotFound, BadRequest):
            return False
        return any((e.get("path") or "").rstrip("/\\") == folder for e in listed.findall("Path"))

    def scan(self, section: str, path: str) -> None:
        """Have Plex look for what is new, or gone, in one folder of the library."""
        self.server.query(f"/library/sections/{int(section)}/refresh?path={quote_plus(path)}")  # type: ignore[no-untyped-call]  # rationale: plexapi has no stubs

    def scanning(self, section: str) -> bool:
        """Whether Plex is scanning the library now."""
        return bool(self._section_node(section).get("refreshing") == "1")

    def empty_trash(self, section: str) -> None:
        """Drop what the library's scans marked as gone."""
        self._put(f"/library/sections/{int(section)}/emptyTrash")

    def join(self, original: str, new: str) -> None:
        """Make one title of two: *original* keeps its match and history, and takes the files."""
        self._put(f"/library/metadata/{int(original)}/merge?ids={int(new)}")

    def trash_stays(self) -> bool:
        """Whether Plex keeps what a scan finds gone, turning its automatic emptying off where it
        is on. False where Plex does not answer.

        With it on, a scan of the folder a title's file left drops the title, another file or not.
        """
        try:
            if not self._empties_trash():
                return True
            self._put("/:/prefs?autoEmptyTrash=0")
            return not self._empties_trash()
        except _REQUEST_ERRORS as exc:
            logger.warning("plex.trash_setting_failed error=%s", type(exc).__name__)
            return False

    def _empties_trash(self) -> bool:
        for setting in self._ask("/:/prefs"):
            if setting.get("id") == "autoEmptyTrash":
                return setting.get("value") not in ("0", "false")
        # Not seen to be off.
        return True

    def files_of(self, key: str) -> list[PlexFile]:
        """The files of the film or episode *key*; none when Plex no longer has it."""
        try:
            item = self._ask(f"/library/metadata/{int(key)}?checkFiles=1")
        except NotFound:
            return []
        return [
            PlexFile(
                part.get("file") or "",
                int(part.get("size") or 0),
                part.get("exists") == "1" and part.get("accessible") == "1",
            )
            for part in item.iter("Part")
        ]

    def reads(self, key: str, path: str) -> bool:
        """Whether Plex sends a piece from the middle of the file *path* of the item *key*.

        ``checkFiles`` may answer from memory for a disk that was pulled. Raises when Plex does
        not answer for the item.
        """
        try:
            item = self._ask(f"/library/metadata/{int(key)}")
        except NotFound:
            return False
        part = next((p for p in item.iter("Part") if p.get("file") == path), None)
        if part is None:
            return False
        size, where = int(part.get("size") or 0), part.get("key") or ""
        if size <= 0 or not _PART_KEY_RE.fullmatch(where):
            return False
        first = max(size // 2 - _PIECE_BYTES // 2, 0)
        last = min(first + _PIECE_BYTES, size) - 1
        try:
            resp = self._http.get(
                f"{self.server._baseurl}{where}",
                headers={"X-Plex-Token": self.server._token, "Range": f"bytes={first}-{last}"},
                max_bytes=_PIECE_BYTES,
                retry=False,
            )
        except (SafeHTTPError, http_requests.RequestException):
            return False
        sent = len(resp.content)
        resp.close()
        return sent == last - first + 1

    def get_season_watch_history(self, season_rating_key: str) -> list[PlexWatchEntry]:
        """Aggregate watch history across all episodes in a season.

        If any episode's history cannot be fetched, the whole season aborts by
        re-raising, so the scanner records it as skipped and protects it from orphan
        removal instead of building a partial history that could read as fully watched
        or never watched.

        A season from get_show_seasons is answered from its library's history, read
        once for all of them; any other key costs a request per episode.
        """
        listed = self._season_histories.get(season_rating_key)
        if listed is not None:
            history, episode_keys = listed
            by_key, titles = history.load()
            return [
                {**entry, "episode_title": titles[key]}
                for key in episode_keys
                for entry in by_key.get(key, [])
            ]
        season = self.server.fetchItem(int(season_rating_key))  # type: ignore[no-untyped-call]  # rationale: plexapi has no stubs
        entries: list[PlexWatchEntry] = []
        for ep in season.episodes():
            try:
                ep_history = self.get_watch_history(str(ep.ratingKey))
            except (PlexResponseTooLarge, http_requests.RequestException, PlexApiException) as exc:
                # One bad episode must not crash the aggregation loop, but a
                # partial season history is unsafe — abort the whole season so
                # fetch.py marks it skipped (conservative; never misclassify).
                logger.debug(
                    "plex.season_history.episode_fetch_failed season=%s episode=%s — "
                    "aborting season aggregation to avoid a partial history: %s: %s",
                    season_rating_key,
                    getattr(ep, "ratingKey", "?"),
                    type(exc).__name__,
                    log_snippet(_scrub_plex_token(str(exc))),
                )
                raise
            for h in ep_history:
                h["episode_title"] = ep.title
                entries.append(h)
        return entries

    def get_user_ratings(self) -> list[PlexRatedItem]:
        """Return all user-rated items across movie and TV libraries.

        Filters on the server (userRating>>0) instead of iterating every item, which was
        O(library size) per refresh. Plex's 0-10 ratings are converted to 1-5 stars,
        rounded to the nearest half.
        """
        rated: list[PlexRatedItem] = []
        for section in self._sections():
            if section.type not in ("movie", "show"):
                continue
            try:
                items = section.search(filters={"userRating>>": 0})
            except (PlexApiException, http_requests.RequestException):
                # Older Plex servers may reject the filter — fall back to
                # the slow path so the recommendation flow still works.
                logger.warning(
                    "plex.user_ratings.filter_unsupported section=%s — falling back to "
                    "full enumeration",
                    section.title,
                    exc_info=True,
                )
                items = section.all()
            entry_type: Literal["movie", "tv"] = "movie" if section.type == "movie" else "tv"
            for item in items:
                if not item.userRating:
                    continue
                rated.append(
                    {
                        "title": item.title,
                        "type": entry_type,
                        "stars": round(item.userRating / 2, 1),
                    }
                )
        return rated

    def is_reachable(self) -> bool:
        """Return True if the Plex server responds and lists at least one library.

        Catches only API and transport errors, not the broad Exception, so SystemExit,
        KeyboardInterrupt and programming errors are not swallowed.
        """
        try:
            self._sections()
            return True
        except (PlexApiException, http_requests.RequestException):
            return False
