# rationale: the pieces
# (state constants, state computation, cache builders, LazyArrClients, and the
# attach_download_states orchestrator) are tightly coupled around the ArrCaches
# shape, and attach_download_states cannot move to web/repository without
# inverting the dependency graph (the arr package sits below web). Splitting now
# would scatter one cohesive concern across files with no navigability win.
"""Compute Radarr/Sonarr download state for a media item.

States:
- ``in_library`` — movie has a file, OR the TV show is ready: see
  ``series_ready``.
- ``partial`` — TV only; the show is not ready, but a monitored season
  that has aired has files.
- ``downloading`` — none of these, and item is in the Arr download queue.
- ``queued`` — none of these, and item is set to be fetched (an
  unmonitored one is not).
- ``None`` — item is not tracked at all, or will not be fetched.

``ACTION_*`` constants are the canonical strings used as the ``action``
column value in ``compute_download_state``.  Import these instead of
repeating the string literals so a future rename touches one place.
"""

from __future__ import annotations

import contextvars
import logging
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from typing import TYPE_CHECKING, Any, Final, Literal, NotRequired, TypedDict

import requests

from mediaman.services.arr._transport import ArrError, SearchUnanswered
from mediaman.services.arr._types import (
    ArrQueueItem,
    ArrSeason,
    ArrSeasonStatistics,
    RadarrMovie,
    SonarrSeries,
)
from mediaman.services.infra import SafeHTTPError

if TYPE_CHECKING:
    from mediaman.services.arr.base import ArrClient

logger = logging.getLogger(__name__)

# Caches are built on _READS and wait on their queue reads, so those need a pool of their own.
_READS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="arr-read")
_QUEUE_READS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="arr-queue")

#: Item has every file present.
ACTION_IN_LIBRARY: Final = "in_library"
#: TV item has *some* episode files but not all aired episodes.
ACTION_PARTIAL: Final = "partial"
#: Item is currently in the Arr download queue.
ACTION_DOWNLOADING: Final = "downloading"
#: Item is tracked by Arr but has no files and is not in the queue.
ACTION_QUEUED: Final = "queued"
#: Item is in the queue, but Radarr or Sonarr will not bring it in without a person.
ACTION_NEEDS_ATTENTION: Final = "needs_attention"


class RadarrCaches(TypedDict):
    radarr_movies: dict[int, RadarrMovie]
    radarr_queue_tmdb_ids: set[int]
    #: tmdbId -> download percentage 0-100; absent in hand-built caches.
    radarr_queue_progress: NotRequired[dict[int, int]]
    #: tmdbIds whose queued downloads need a person, none still coming in; absent in hand-built ones.
    radarr_queue_attention: NotRequired[set[int]]
    #: tmdbIds whose queued downloads wait their turn, none begun, as the downloads page says
    #: "Queued"; absent in hand-built ones.
    radarr_queue_waiting: NotRequired[set[int]]


class SonarrCaches(TypedDict):
    sonarr_series: dict[int, SonarrSeries]
    sonarr_queue_tmdb_ids: set[int]
    sonarr_queue_progress: NotRequired[dict[int, int]]
    sonarr_queue_attention: NotRequired[set[int]]
    #: tmdbIds whose queued downloads wait their turn, none begun; absent in hand-built ones.
    sonarr_queue_waiting: NotRequired[set[int]]


class ArrCaches(RadarrCaches, SonarrCaches):
    pass


def series_has_files(series_data: SonarrSeries) -> bool:
    """Return True if Sonarr reports at least one episode file is present.

    Assumes ``absent == 0`` for ``episodeFileCount``: the ``_types``
    TypedDicts are ``total=False`` and *arr omits *only* zero-valued integer
    counts (never a populated one), so a missing field is safely read as 0.
    Do not "fix" the ``.get(..., 0)`` into a strict subscript — that would
    KeyError on the legitimate zero-count case.
    """
    return (series_data.get("statistics") or {}).get("episodeFileCount", 0) > 0


def _season_stats(season: ArrSeason) -> ArrSeasonStatistics:
    """Return a season's ``statistics`` dict, or an empty one if absent/malformed.

    Assumes ``absent == 0`` for every count read off the returned dict
    (``episodeFileCount`` / ``episodeCount``): *arr omits only zero-valued
    counts, so the ``.get(..., 0)`` reads at the call sites are correct.
    """
    stats = season.get("statistics")
    return stats if isinstance(stats, dict) else ArrSeasonStatistics()


def missing_episodes(season: ArrSeason) -> int:
    """Return how many aired, monitored episodes a season without files misses.

    Sonarr's ``episodeCount`` leaves out those still to air. Abandon stops chasing a season
    only when this is above zero; Specials it leaves alone.
    """
    return _season_stats(season).get("episodeCount", 0)


def _season_has_aired(season: ArrSeason) -> bool:
    """Return True if Sonarr signals at least one episode of *season* has aired.

    Sonarr v3 exposes this as ``previousAiring`` on the season's
    statistics.  Older Sonarr versions used ``previousAiringDate`` on
    the season payload itself; we accept either so a freshly-upgraded
    Sonarr (or a downgrade) doesn't silently report every season as
    unaired.
    """
    stats = _season_stats(season)
    if stats.get("previousAiring"):
        return True
    return bool(season.get("previousAiringDate") or stats.get("previousAiringDate"))


def season_on_disk(season: ArrSeason) -> bool:
    """Whether Sonarr has every episode of *season* it should have by now.

    ``episodeCount`` leaves out an unmonitored episode with no file, so it says nothing of
    a season that is not monitored: there only the total does. A season just aired shortly
    counts no episode at all, and is not on disk.
    """
    stats = _season_stats(season)
    wanted = stats.get("episodeCount") or 0
    if not season.get("monitored"):
        wanted = max(wanted, stats.get("totalEpisodeCount") or 0)
    return (stats.get("episodeFileCount") or 0) >= wanted > 0


def _wanted_by_now(season: ArrSeason) -> bool:
    """Whether a season is monitored and has aired, so that all its aired episodes are wanted."""
    return bool(season.get("monitored", True)) and _season_has_aired(season)


def _is_whole(season: ArrSeason) -> bool:
    """Whether every episode of a season is there, aired, monitored or not."""
    if not season.get("monitored", True):
        return season_on_disk(season)
    stats = _season_stats(season)
    return (stats.get("episodeFileCount") or 0) >= (stats.get("totalEpisodeCount") or 0) > 0


def _judged_seasons(series: SonarrSeries) -> list[ArrSeason]:
    """The seasons a show is judged by: not Specials, none skipped with nothing there, and none
    still to air of which a file came early.
    """
    return [
        s
        for s in series.get("seasons") or []
        if s.get("seasonNumber", 0) > 0
        and (
            _wanted_by_now(s)
            or _is_whole(s)
            or (not s.get("monitored", True) and _season_stats(s).get("episodeCount"))
        )
    ]


def series_ready(series: SonarrSeries, season_number: int | None = None) -> bool:
    """Whether all there should be of a show by now is there, or of its one season.

    ``episodeCount`` counts the aired episodes that are monitored, one by one or with their
    season, and those with a file, so in any season it is above ``episodeFileCount`` while
    something is wanted. Right after a season airs it is 0 for a moment, which is not ready
    either. What is left of a season not wanted does not make a show ready: a season wanted
    does, or one that is there whole.
    """
    if season_number is not None:
        return any(
            season_on_disk(s)
            for s in series.get("seasons") or []
            if s.get("seasonNumber") == season_number
        )
    judged = _judged_seasons(series)
    return all(_wanted_is_there(s) for s in judged) and any(
        _wanted_by_now(s) or _is_whole(s) for s in judged
    )


def series_still_to_air(
    series: SonarrSeries, season_number: int | None = None
) -> tuple[bool, str | None]:
    """Whether nothing of a show, or of its one season, has aired yet, and when the first of it
    does as Sonarr says it (None when it does not say)."""
    seasons = [
        s
        for s in series.get("seasons") or []
        if s.get("seasonNumber", 0) > 0
        and s.get("monitored", True)
        and season_number in (None, s.get("seasonNumber"))
    ]
    if not seasons or any(
        _season_has_aired(s) or _season_stats(s).get("episodeFileCount") for s in seasons
    ):
        return False, None
    airings = [airing for s in seasons if (airing := _season_stats(s).get("nextAiring"))]
    upcoming = str(series.get("status") or "").lower() == "upcoming"
    return bool(airings) or upcoming, min(airings, default=None)


def _wanted_is_there(season: ArrSeason) -> bool:
    stats = _season_stats(season)
    return (stats.get("episodeFileCount") or 0) >= (stats.get("episodeCount") or 0) > 0


def _compute_series_state(series: SonarrSeries, tmdb_id: int, caches: ArrCaches) -> str | None:
    """Return the download state for a tracked Sonarr *series*.

    *series* is the already-resolved cache entry (never ``None``).
    """
    if series_ready(series):
        return ACTION_IN_LIBRARY
    # What is left of a season nobody wants must not hide that another is on its way.
    if any(
        _wanted_by_now(s) and (_season_stats(s).get("episodeFileCount") or 0) > 0
        for s in _judged_seasons(series)
    ):
        return ACTION_PARTIAL

    if tmdb_id in caches["sonarr_queue_tmdb_ids"]:
        return ACTION_DOWNLOADING
    return ACTION_QUEUED if _sonarr_will_fetch(series) else None


def _sonarr_will_fetch(series: SonarrSeries) -> bool:
    """Whether Sonarr, as set, is going to fetch something for *series*.

    Sonarr picks episodes, not seasons: a season left unmonitored can still
    hold single monitored episodes. So in any season, a monitored episode
    without a file (``episodeCount`` above ``episodeFileCount``) or one still
    to air (``nextAiring``) is something to fetch. An unmonitored series, or
    one with nothing of either kind, will never be fetched, so "queued" would
    be false. A monitored season that does not show itself complete, and a
    series that lists no seasons, stay queued.
    """
    if series.get("monitored") is False:
        return False
    seasons = series.get("seasons")
    if not isinstance(seasons, list) or not seasons:
        return True
    for season in seasons:
        stats = _season_stats(season)
        total = stats.get("episodeCount", 0)
        files = stats.get("episodeFileCount", 0)
        if total > files or stats.get("nextAiring"):
            return True
        if season.get("monitored", True) is not False and not (total > 0 and files >= total):
            return True
    return False


def compute_download_state(media_type: str, tmdb_id: int, caches: ArrCaches) -> str | None:
    """Return the download state for an item, or ``None`` if untracked.

    Args:
        media_type: Either ``"movie"`` or ``"tv"``.
        tmdb_id: The TMDB identifier for the item.
        caches: Pre-fetched Radarr/Sonarr data keyed by TMDB ID.

    Returns:
        One of ``"in_library"``, ``"partial"``, ``"downloading"``,
        ``"queued"``, or ``None``.
    """
    if media_type == "movie":
        movie = caches["radarr_movies"].get(tmdb_id)
        if movie is None:
            return None
        if movie.get("hasFile"):
            return ACTION_IN_LIBRARY
        if tmdb_id in caches["radarr_queue_tmdb_ids"]:
            return ACTION_DOWNLOADING
        # An unmonitored Radarr entry is the residue of a previous abandon
        # (manual or auto). Reporting it as ``queued`` would surface a
        # disabled "Queued" button that wedges the user — they can't
        # re-download a movie they abandoned. Treat it as untracked here
        # and let the search/download endpoint re-monitor on click.
        if not movie.get("monitored", True):
            return None
        return ACTION_QUEUED

    series = caches["sonarr_series"].get(tmdb_id)
    if series is None:
        return None
    return _compute_series_state(series, tmdb_id, caches)


def download_state(
    media_type: str, tmdb_id: int, caches: ArrCaches
) -> tuple[str | None, int | None]:
    """(download state, percent done) of an item, as every page and the newsletter say it: the
    percent only while queued or downloading, and one in the queue that Radarr or Sonarr will not
    bring in without a person needs attention, not downloading."""
    state = compute_download_state(media_type, tmdb_id, caches)
    if state not in (ACTION_QUEUED, ACTION_DOWNLOADING):
        return state, None
    if media_type == "movie":
        progress = caches.get("radarr_queue_progress", {})
        held = caches.get("radarr_queue_attention", set())
    else:
        progress = caches.get("sonarr_queue_progress", {})
        held = caches.get("sonarr_queue_attention", set())
    if state == ACTION_DOWNLOADING and tmdb_id in held:
        return ACTION_NEEDS_ATTENTION, None
    return state, progress.get(tmdb_id, 0)


def _build_arr_index(
    client: ArrClient,
    *,
    items_getter: str,
    cache_name: str,
) -> dict[int, RadarrMovie] | dict[int, SonarrSeries]:
    """Fetch all library items and build a ``{tmdbId: item}`` index.

    Shared implementation for ``build_radarr_cache`` and
    ``build_sonarr_cache``, which were ~90% identical; the
    ``_ArrLibraryIndex`` helper in ``completion/_verification.py`` builds the
    same tmdbId-keyed dict.

    Args:
        client: Configured ``ArrClient`` (never ``None`` — callers guard).
        items_getter: Name of the method to call to fetch all items
            (``"get_movies"`` or ``"get_series"``).
        cache_name: Human-readable name for warning messages (``"build_radarr_cache"``
            or ``"build_sonarr_cache"``).

    Warns on duplicate ``tmdbId`` values in the library — takes the later entry,
    matching dict-update semantics.
    """
    index: dict[int, RadarrMovie] | dict[int, SonarrSeries] = {}
    for item in getattr(client, items_getter)():
        tid = item.get("tmdbId")
        if not tid:
            continue
        if tid in index:
            logger.warning(
                "%s: duplicate tmdbId=%s in library "
                "(existing=%r, new=%r) — keeping the later entry; "
                "disambiguation by tmdb_id may be unreliable for this title",
                cache_name,
                tid,
                index[tid].get("title"),
                item.get("title"),
            )
        index[tid] = item
    return index


def _queue_progress(
    queue: Sequence[Mapping[str, Any]], media_key: str
) -> tuple[dict[int, int], set[int], set[int]]:
    """Return ``{tmdbId: pct}`` for queue entries, summing ``size``/``sizeleft`` per item
    so a series with several queued episodes reports one overall percentage, the tmdbIds
    whose entries need a person, and those whose entries all wait their turn, as the
    downloads page reads them. An entry the downloads page shows as still searched for is
    left out.
    """
    from mediaman.services.arr.fetcher._base import clamp_progress
    from mediaman.services.downloads.download_format import (
        attention_reason,
        map_episode_state,
        map_queue_state,
    )

    totals: dict[int, list[int]] = {}
    states: dict[int, list[dict[str, object]]] = {}
    for q in queue:
        tid = (q.get(media_key) or {}).get("tmdbId")
        if not tid:
            continue
        size, left = q.get("size") or 0, q.get("sizeleft") or 0
        status = q.get("status") or q.get("trackedDownloadStatus") or "queued"
        entry = {"size": size, "sizeleft": left, "progress": clamp_progress(size, left)}
        if map_episode_state({**entry, "status": status}) == "searching":
            continue
        acc = totals.setdefault(tid, [0, 0])
        acc[0] += size
        acc[1] += left
        states.setdefault(tid, []).append(
            {
                "status": q.get("status") or "",
                "tracked_state": q.get("trackedDownloadState") or "",
                "tracked_status": q.get("trackedDownloadStatus") or "",
                "attention": attention_reason(q),
            }
        )
    progress = {tid: clamp_progress(size, left) for tid, (size, left) in totals.items()}
    mapped = {tid: map_queue_state(each) for tid, each in states.items()}
    held = {tid for tid, state in mapped.items() if state == ACTION_NEEDS_ATTENTION}
    waiting = {tid for tid, state in mapped.items() if state == ACTION_QUEUED}
    return progress, held, waiting


def _index_and_queue(
    client: ArrClient, *, items_getter: str, cache_name: str
) -> tuple[dict[int, RadarrMovie] | dict[int, SonarrSeries], list[ArrQueueItem]]:
    """The library index and the queue, read together. The queue read ends before this returns,
    even when the library read fails: left running it would read on after its caller has gone."""
    # Each read keeps the time its caller has for Radarr and Sonarr (see ``answer_within``).
    queue_read = _QUEUE_READS.submit(contextvars.copy_context().run, client.get_queue)
    try:
        index = _build_arr_index(client, items_getter=items_getter, cache_name=cache_name)
    except BaseException:
        if not queue_read.cancel():
            wait([queue_read])
        raise
    return index, queue_read.result()


def build_radarr_cache(client: ArrClient | None) -> RadarrCaches:
    """Build the per-request Radarr cache fragment. Returns a partial
    ``ArrCaches`` containing only the Radarr keys; combine with
    ``build_sonarr_cache`` via dict-spread to get a full ``ArrCaches``.
    ``client`` may be ``None``.

    Two movies in the Radarr library can in principle share a ``tmdbId``
    (typically because the operator added a release through manual TMDB
    lookup for a duplicate entry). The dict comprehension would silently
    keep only the second one, hiding the duplicate. We log a warning so
    the operator can clean up the library — taking the last entry is
    deliberate (matches dict-update semantics) and stable across calls.
    """
    if client is None:
        return {
            "radarr_movies": {},
            "radarr_queue_tmdb_ids": set(),
            "radarr_queue_progress": {},
        }
    movies, queue = _index_and_queue(
        client, items_getter="get_movies", cache_name="build_radarr_cache"
    )
    progress, held, waiting = _queue_progress(queue, "movie")
    return {
        "radarr_movies": movies,  # type: ignore[typeddict-item]
        "radarr_queue_tmdb_ids": set(progress),
        "radarr_queue_progress": progress,
        "radarr_queue_attention": held,
        "radarr_queue_waiting": waiting,
    }


def build_sonarr_cache(client: ArrClient | None) -> SonarrCaches:
    """Build the per-request Sonarr cache fragment. Returns a partial
    ``ArrCaches`` containing only the Sonarr keys; combine with
    ``build_radarr_cache`` via dict-spread to get a full ``ArrCaches``.
    ``client`` may be ``None``.

    See ``build_radarr_cache`` for the duplicate-tmdb-id handling.
    """
    if client is None:
        return {
            "sonarr_series": {},
            "sonarr_queue_tmdb_ids": set(),
            "sonarr_queue_progress": {},
        }
    series, queue = _index_and_queue(
        client, items_getter="get_series", cache_name="build_sonarr_cache"
    )
    progress, held, waiting = _queue_progress(queue, "series")
    return {
        "sonarr_series": series,  # type: ignore[typeddict-item]
        "sonarr_queue_tmdb_ids": set(progress),
        "sonarr_queue_progress": progress,
        "sonarr_queue_attention": held,
        "sonarr_queue_waiting": waiting,
    }


def _start_cache[Cache](
    name: str,
    build_cache: Callable[[ArrClient | None], Cache],
    build_client: Callable[[sqlite3.Connection, str], ArrClient | None],
    conn: sqlite3.Connection,
    secret_key: str,
    started: list[Future[Any]],
) -> Callable[[], Cache]:
    """Start reading one service's cache, adding the read to *started*; the returned call waits
    for it. A failure is logged and gives the cache of a service that is not set up."""
    errors = (requests.RequestException, SafeHTTPError, ArrError, sqlite3.Error)

    def failed() -> Cache:
        logger.warning(
            "%s cache build failed; search results will not reflect %s state",
            name,
            name,
            exc_info=True,
        )
        return build_cache(None)

    try:
        read = _READS.submit(
            contextvars.copy_context().run, build_cache, build_client(conn, secret_key)
        )
    except errors:
        return failed
    started.append(read)

    def result() -> Cache:
        try:
            return read.result()
        except errors:
            return failed()

    return result


def annotate_download_states(
    results: list[dict[str, object]],
    conn: sqlite3.Connection,
    secret_key: str,
) -> None:
    """Stamp ``download_state`` onto each result dict in *results*, in place; queued and
    downloading items also get ``download_pct`` (0-100, 0 when not yet in the queue).

    Builds the Radarr and Sonarr caches from DB settings, then walks
    *results* and calls ``compute_download_state`` for each item that
    has a ``tmdb_id`` and ``media_type``.  Failures to build either cache
    are logged and treated as empty (the item receives ``download_state=None``).

    This is a service function — route handlers call it instead of
    inlining the cache-build + iteration loop.

    Args:
        results: List of normalised TMDB result dicts to annotate in place.
        conn:  Open SQLite connection.
        secret_key: Application secret for decrypting Arr settings.
    """
    from mediaman.services.arr.build import build_radarr_from_db, build_sonarr_from_db

    # Each client is built here, on this thread's connection; the two services are read together.
    started: list[Future[Any]] = []
    try:
        radarr = _start_cache(
            "Radarr", build_radarr_cache, build_radarr_from_db, conn, secret_key, started
        )
        sonarr = _start_cache(
            "Sonarr", build_sonarr_cache, build_sonarr_from_db, conn, secret_key, started
        )
        radarr_cache, sonarr_cache = radarr(), sonarr()
    except BaseException:
        # An error nothing here handles must not leave the other read running after the request.
        for read in started:
            read.cancel()
        wait(started)
        raise

    caches: ArrCaches = {**radarr_cache, **sonarr_cache}
    for r in results:
        tmdb_id = r.get("tmdb_id")
        if tmdb_id and isinstance(tmdb_id, int):
            state, pct = download_state(str(r["media_type"]), tmdb_id, caches)
            r["download_state"] = state
            if pct is not None:
                r["download_pct"] = pct


def is_series_already_tracked(sonarr_client: ArrClient, tvdb_id: int) -> bool:
    """Return True if Sonarr already tracks the series with *tvdb_id*.

    Asks Sonarr for that one ``tvdbId`` rather than reading its whole library.
    This is a service-layer function so route handlers are not responsible
    for reading external-service payloads.

    Args:
        sonarr_client: A configured Sonarr ``ArrClient``.
        tvdb_id: The TVDB ID to look up.

    Raises:
        SafeHTTPError: On a non-2xx response from Sonarr.
        requests.RequestException: On transport failures.

    Returns:
        ``True`` when the series is already tracked; ``False`` otherwise.
    """
    return sonarr_client.get_series_by_tvdb(tvdb_id) is not None


def radarr_holds_movie(radarr_client: ArrClient, tmdb_id: int) -> bool:
    """Whether Radarr holds *tmdb_id*; an unreadable answer counts as no.

    For telling a refused add (Radarr answers 400, not 409, for a movie it
    holds) from one that failed for another reason.
    """
    try:
        return radarr_client.get_movie_by_tmdb(tmdb_id) is not None
    except (SafeHTTPError, requests.RequestException, ArrError):
        return False


def sonarr_tracks_series(sonarr_client: ArrClient, tvdb_id: int) -> bool:
    """Whether Sonarr tracks *tvdb_id*; an unreadable answer counts as no."""
    try:
        return is_series_already_tracked(sonarr_client, tvdb_id)
    except (SafeHTTPError, requests.RequestException, ArrError):
        return False


def radarr_fetches_movie(radarr_client: ArrClient, tmdb_id: int) -> bool:
    """Whether Radarr holds *tmdb_id* and will have it: monitored, or already with a file."""
    try:
        movie = radarr_client.get_movie_by_tmdb(tmdb_id)
    except (SafeHTTPError, requests.RequestException, ArrError):
        return False
    return movie is not None and bool(movie.get("monitored") or movie.get("hasFile"))


def sonarr_fetches_series(sonarr_client: ArrClient, tvdb_id: int) -> bool:
    """Whether Sonarr tracks *tvdb_id* and is going to fetch something for it."""
    try:
        series = sonarr_client.get_series_by_tvdb(tvdb_id)
    except (SafeHTTPError, requests.RequestException, ArrError):
        return False
    return series is not None and _sonarr_will_fetch(series)


MovieAddOutcome = Literal["added", "remonitored", "already_tracked", "bad_entry"]


class ExistingMovieError(ArrError):
    """Radarr refused to be read or re-monitored for a movie it holds.

    Kept apart from a failed add: Radarr's 409, 422 and 400 on an add mean
    "already there", but on these calls they mean nothing of the kind.
    """


def add_or_remonitor_movie(
    radarr_client: ArrClient, tmdb_id: int, title: str, *, keep_filed: bool = False
) -> MovieAddOutcome:
    """Get a movie wanted in Radarr: add it, or re-monitor the entry it already holds.

    A monitored entry is genuinely tracked (``"already_tracked"``), so a
    double-click does not churn it. An unmonitored one is the residue of an
    abandon: re-monitoring it (which also searches) is what pressing Download
    again means. An entry with no usable id is ``"bad_entry"``. With
    *keep_filed* an entry that already has its file is left alone too. A search that got
    no answer, and may be running, still counts as ``"remonitored"``.

    Raises:
        SafeHTTPError: On a non-2xx response to the add only.
        ExistingMovieError: On a non-2xx response reading or re-monitoring the entry.
        requests.RequestException: On transport failures.
        ArrError: On configuration failures.
    """
    try:
        existing = radarr_client.get_movie_by_tmdb(tmdb_id)
    except SafeHTTPError as exc:
        raise ExistingMovieError(f"Radarr lookup failed: HTTP {exc.status_code}") from exc
    if existing is None:
        radarr_client.add_movie(tmdb_id, title)
        return "added"
    if existing.get("monitored") or (keep_filed and existing.get("hasFile")):
        return "already_tracked"
    movie_id = existing.get("id")
    if not isinstance(movie_id, int) or movie_id <= 0:
        logger.warning(
            "unmonitored radarr entry has bad id=%r for tmdb=%s",
            movie_id,
            tmdb_id,
        )
        return "bad_entry"
    try:
        radarr_client.remonitor_movie(movie_id)
    except SearchUnanswered:
        # Monitored, and the search may be running: as good as asked, so left monitored.
        logger.warning("radarr search for tmdb=%s got no answer", tmdb_id)
    except (SafeHTTPError, requests.RequestException, ArrError) as exc:
        # The monitor may have landed before the search failed. Left monitored the
        # movie would read as already tracked, and the same press could never search it.
        _put_back_unmonitored(radarr_client, movie_id)
        if isinstance(exc, SafeHTTPError):
            raise ExistingMovieError(f"Radarr re-monitor failed: HTTP {exc.status_code}") from exc
        raise
    return "remonitored"


def _put_back_unmonitored(radarr_client: ArrClient, movie_id: int) -> None:
    """Best effort: a failure here is logged, so the error being raised is not hidden."""
    try:
        radarr_client.unmonitor_movie(movie_id, max_retries=1)
    except (SafeHTTPError, requests.RequestException, ValueError, ArrError):
        logger.exception("Could not put radarr movie_id=%s back to unmonitored", movie_id)


class LazyArrClients:
    """Request-scoped Radarr/Sonarr client pair built lazily from DB settings.

    Each client is built at most once per ``LazyArrClients`` instance.
    Call ``radarr`` / ``sonarr`` to obtain the client (or ``None``
    when the service is not configured).

    Args:
        conn: Open SQLite connection with ``row_factory`` set to
            ``sqlite3.Row``.
        secret_key: Application secret used to decrypt encrypted settings.
    """

    def __init__(self, conn: sqlite3.Connection, secret_key: str) -> None:
        self._conn = conn
        self._secret_key = secret_key
        self._radarr: ArrClient | None = None
        self._radarr_built: bool = False
        self._sonarr: ArrClient | None = None
        self._sonarr_built: bool = False

    def radarr(self) -> ArrClient | None:
        if not self._radarr_built:
            from mediaman.services.arr.build import build_radarr_from_db

            self._radarr = build_radarr_from_db(self._conn, self._secret_key)
            self._radarr_built = True
        return self._radarr

    def sonarr(self) -> ArrClient | None:
        if not self._sonarr_built:
            from mediaman.services.arr.build import build_sonarr_from_db

            self._sonarr = build_sonarr_from_db(self._conn, self._secret_key)
            self._sonarr_built = True
        return self._sonarr


def _build_radarr_cache_resilient(client: ArrClient | None) -> tuple[RadarrCaches, bool]:
    """Build the Radarr cache, degrading to empty if Radarr is unreachable.

    Returns ``(cache, configured)``. On an expected upstream failure —
    ``SafeHTTPError`` (transport) or ``ArrError`` and subclasses (domain) — we
    log a WARNING and return an empty cache with ``configured=False`` so the
    recommendations page renders without Radarr badges instead of 500ing, and a
    down Radarr never wipes a freshly-optimistic ``downloaded_at`` flag.
    Programming errors (``KeyError``/``TypeError``/…) are not caught.
    """
    from mediaman.services.arr import ArrError
    from mediaman.services.infra import SafeHTTPError

    try:
        return build_radarr_cache(client), client is not None
    except (SafeHTTPError, ArrError):
        logger.warning(
            "attach_download_states: Radarr unavailable; recommendations will "
            "render without Radarr download state",
            exc_info=True,
        )
        return build_radarr_cache(None), False


def _build_sonarr_cache_resilient(client: ArrClient | None) -> tuple[SonarrCaches, bool]:
    """Build the Sonarr cache, degrading to empty if Sonarr is unreachable.

    Mirror of ``_build_radarr_cache_resilient`` for Sonarr. Sonarr fails
    independently of Radarr: a down Sonarr must not hide Radarr state.
    """
    from mediaman.services.arr import ArrError
    from mediaman.services.infra import SafeHTTPError

    try:
        return build_sonarr_cache(client), client is not None
    except (SafeHTTPError, ArrError):
        logger.warning(
            "attach_download_states: Sonarr unavailable; recommendations will "
            "render without Sonarr download state",
            exc_info=True,
        )
        return build_sonarr_cache(None), False


def clear_stale_downloaded_at(conn: sqlite3.Connection, ids: Sequence[object]) -> None:
    """Clear ``downloaded_at`` on the suggestions *ids* that Radarr/Sonarr no longer track.

    Runs in one transaction so a locked database rolls back cleanly on a render path.
    """
    if not ids:
        return
    placeholders = ",".join("?" * len(ids))
    with conn:
        # rationale: placeholders is purely "?" * len(ids) — no user value ever enters the SQL text
        conn.execute(  # nosec B608
            f"UPDATE suggestions SET downloaded_at = NULL WHERE id IN ({placeholders})",
            list(ids),
        )


# NOTE: this module hosts several concepts — state constants, state
# computation, cache builders, LazyArrClients, and this recommendation-
# annotation orchestrator. ``attach_download_states`` arguably belongs nearer
# the recommendations service, but its ``suggestions``-table UPDATE cannot move
# into the ``mediaman.web.repository`` layer (the arr package sits below web in
# the dependency graph and must not import upward). Left here for that reason.
def attach_download_states(
    batches: list[dict[str, object]],
    arr: LazyArrClients,
    conn: sqlite3.Connection | None = None,
) -> dict[object, dict[str, object]]:
    """Annotate each recommendation with its Arr download state, in place.

    For each ``trending``/``personal`` item with a ``tmdb_id``, writes the
    ``compute_download_state`` result onto ``item["download_state"]`` when it is
    not ``None``.

    ``downloaded_at`` is stamped when a recommendation is added to
    Radarr/Sonarr and was never cleared when the media later left Arr; the
    templates show "Queued" from it when no live state exists, giving a phantom
    badge. So when the relevant client is configured *and* reports the item
    untracked, the stale flag is cleared in memory and in the DB (*conn*). An
    unconfigured or down client never clears it, so a fresh optimistic flag
    survives.

    The caches are built lazily via *arr*, at most once each and only when a
    movie / TV item is present. A page must not hard-depend on the arr stack:
    if building a cache raises ``SafeHTTPError`` or ``ArrError``, that service
    degrades to an empty cache and the page renders without its badges, each
    service independently. Programming errors propagate.

    Returns a ``{item["id"]: item}`` map of every item seen, so the caller
    can serialise the full set without re-walking the batches.
    """
    empty_radarr = build_radarr_cache(None)
    empty_sonarr = build_sonarr_cache(None)

    radarr_cache: RadarrCaches | None = None
    sonarr_cache: SonarrCaches | None = None
    radarr_configured = False
    sonarr_configured = False

    stale_flag_ids: list[object] = []

    all_recs: dict[object, dict[str, object]] = {}
    for batch in batches:
        trending = batch["trending"]
        personal = batch["personal"]
        if not isinstance(trending, list) or not isinstance(personal, list):
            continue
        for item in trending + personal:
            tmdb_id = item.get("tmdb_id")
            media_type = item.get("media_type")
            # media_type comes straight off the recommendation dict and feeds
            # compute_download_state, where anything that isn't "movie" is
            # treated as a TV series. Validate it explicitly so a malformed or
            # unexpected value (e.g. "anime", "tv " with whitespace) is
            # skipped+logged rather than silently misclassified as Sonarr.
            if tmdb_id and isinstance(tmdb_id, int) and media_type in ("movie", "tv"):
                if media_type == "movie":
                    if radarr_cache is None:
                        # Build at most once; degrade to empty (no badges) if
                        # Radarr is unreachable so the page never 500s. See
                        # _build_radarr_cache_resilient.
                        radarr_cache, radarr_configured = _build_radarr_cache_resilient(
                            arr.radarr()
                        )
                    caches: ArrCaches = {**radarr_cache, **empty_sonarr}
                    configured = radarr_configured
                else:
                    if sonarr_cache is None:
                        # Build at most once; Sonarr fails independently of
                        # Radarr. See _build_sonarr_cache_resilient.
                        sonarr_cache, sonarr_configured = _build_sonarr_cache_resilient(
                            arr.sonarr()
                        )
                    caches = {**empty_radarr, **sonarr_cache}
                    configured = sonarr_configured
                state = compute_download_state(media_type, tmdb_id, caches)
                if state is not None:
                    item["download_state"] = state
                elif configured and item.get("downloaded_at"):
                    # Arr is reachable and no longer tracks this item — the
                    # download_at flag is stale. Clear it so the badge heals.
                    item["downloaded_at"] = None
                    stale_flag_ids.append(item["id"])
            elif tmdb_id and isinstance(tmdb_id, int) and media_type is not None:
                # Has a usable tmdb_id but a media_type we can't classify —
                # don't silently treat it as a series. Skip and log so the bad
                # value surfaces rather than producing a wrong/None state.
                logger.warning(
                    "attach_download_states: skipping item id=%r tmdb_id=%s — "
                    "unrecognised media_type %r (expected 'movie' or 'tv')",
                    item.get("id"),
                    tmdb_id,
                    media_type,
                )

            all_recs[item["id"]] = item

    if conn is not None:
        clear_stale_downloaded_at(conn, stale_flag_ids)

    return all_recs
