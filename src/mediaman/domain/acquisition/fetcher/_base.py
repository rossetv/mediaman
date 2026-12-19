"""Shared types, helpers, and card factory for the arr_fetcher package.

The ``make_arr_card`` factory is the single card constructor used by both
the Radarr and Sonarr fetcher modules.  ``_make_radarr_card`` and
``_make_sonarr_card`` are one-line wrappers in those modules so that
tests can import them from there.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import TypedDict

import requests

from mediaman.domain.acquisition import ArrError
from mediaman.platform.http import SafeHTTPError

logger = logging.getLogger(__name__)


def _iter_still_searching[T](
    fetch_items: Callable[[], Iterable[T]],
    *,
    service_label: str,
    on_failure: Callable[[], None],
) -> Iterable[T]:
    """Yield items from *fetch_items*, swallowing transient HTTP failures.

    The Radarr and Sonarr fetchers each tail their queue with a
    "monitored items still searching" pass that calls
    ``client.get_movies`` / ``client.get_series``. Both treat a network
    blip as recoverable — we'd rather show partial cards than wipe out
    the queue cards we already collected. This helper centralises that
    pattern so both fetchers use the same exception list
    (``RequestException`` AND ``SafeHTTPError``, since SafeHTTPClient
    raises the latter for non-2xx responses) and the same log format.
    *on_failure* is called so the caller can tell "nothing searching" from
    "could not ask".

    The caller does its per-item filtering and card construction inside
    its own loop body — this helper only owns the outer try/except.
    """
    try:
        yield from fetch_items()
    except (requests.RequestException, SafeHTTPError, ArrError):
        logger.warning("Failed to check %s for searching items", service_label, exc_info=True)
        on_failure()


# What building a card of a record not of the shape Radarr or Sonarr documents can raise.
_BAD_RECORD = (TypeError, AttributeError, ValueError, KeyError)
# The lists that left out a record on their last read, logged once until a read leaves out none.
_reported: set[str] = set()


def _optional(value: object, kind: type | tuple[type, ...]) -> bool:
    return value is None or (isinstance(value, kind) and not isinstance(value, bool))


def well_formed(record: object, *parts: str) -> bool:
    """Whether a Radarr or Sonarr *record* has the shape a card is built from: an object whose
    title is text and sizes are numbers, and whose *parts*, such as its film, are each an object
    or absent, with a text title and a list of objects for images."""
    if not isinstance(record, dict):
        return False
    for name in parts:
        part = record.get(name)
        if part is None:
            continue
        if not isinstance(part, dict) or not _optional(part.get("title"), str):
            return False
        images = part.get("images")
        if not _optional(images, list) or not all(isinstance(i, dict) for i in images or []):
            return False
    return (
        _optional(record.get("title"), str)
        and _optional(record.get("images"), list)
        and all(_optional(record.get(k), (int, float)) for k in ("size", "sizeleft"))
    )


def each_record[T](
    records: Iterable[T], what: str, use: Callable[[T], object], *parts: str
) -> None:
    """Hand each of *records* that is ``well_formed`` with its *parts* to *use*, leaving out one
    that is not or that *use* cannot build from, so one bad record hides no other; that *what*
    left some out is logged once, until a read of it leaves out none."""
    skipped = 0
    for record in records:
        try:
            if not well_formed(record, *parts):
                raise TypeError("not of the documented shape")
            use(record)
        except _BAD_RECORD:
            skipped += 1
    if not skipped:
        _reported.discard(what)
    elif what not in _reported:
        _reported.add(what)
        logger.warning("arr_fetcher.bad_records list=%s skipped=%d", what, skipped)


def clamp_progress(size: int, sizeleft: int) -> int:
    """Compute integer progress percentage from size/sizeleft, clamped to [0, 100].

    Returns 0 when ``size`` is 0 (avoids division by zero and meaningless 100% on
    empty payloads). Only a download with nothing left is 100: the last part of one
    stays at 99, as 100 is read as done.
    """
    if size <= 0:
        return 0
    done = max(0, min(100, round((1 - sizeleft / size) * 100)))
    return min(done, 99) if sizeleft > 0 else done


def _format_size_fields(size: int, sizeleft: int) -> tuple[str, str]:
    """Return ``(size_str, done_str)`` formatted via ``format_bytes``.

    Both Radarr and Sonarr cards compute these fields identically; this helper
    keeps the formatting in one place so a future unit change touches one line.

    Args:
        size: Total download size in bytes.
        sizeleft: Remaining bytes to download.

    Returns:
        A ``(size_str, done_str)`` tuple, each a human-readable byte string.
    """
    from mediaman.shared.format import format_bytes

    return format_bytes(size), format_bytes(size - sizeleft)


@dataclass(frozen=True, slots=True)
class FetchResult:
    """Container returned by ``fetch_arr_queue_result``.

    ``cards`` is the list of download cards (same content as ``fetch_arr_queue``).
    ``errors`` is a list of human-readable error strings -- one per service that
    failed, with the cause.  Empty when all fetches succeeded.  ``unreachable``
    names every service whose list is missing or incomplete, for the page to show;
    ``refused`` those of them that answered 401 or 403, which refused their API key.
    ``stood_in`` names the services whose cards are their last answer, given for a fetch that
    failed, which may be out of date.
    """

    cards: list[ArrCard] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unreachable: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    stood_in: list[str] = field(default_factory=list)


class _ArrEpisodeRequired(TypedDict):
    size: int
    sizeleft: int
    label: str
    title: str
    progress: int
    size_str: str
    status: str
    download_id: str


class ArrEpisodeEntry(_ArrEpisodeRequired, total=False):
    """A single episode entry within an ``ArrCard`` (series cards only).

    The required fields in ``_ArrEpisodeRequired`` are always populated
    when the entry is first built.  Optional fields are added later during
    aggregation:

    * ``is_pack_episode`` — set by ``_aggregate_pack_episodes`` once all
      episodes in a series are known.
    * ``season_number`` — the raw season number from the Sonarr API payload;
      consumers should treat absent as 0. Avoids re-parsing the SxxExx label.
    """

    is_pack_episode: bool
    season_number: int
    # The queue entry's trackedDownloadState, which with its status says what it is doing.
    tracked_state: str
    # Its trackedDownloadStatus, and what Sonarr says is wrong with it, "" when nothing is.
    tracked_status: str
    attention: str
    # Sonarr's ids of the queue record and of its episode.
    queue_id: int
    episode_id: int
    # The release's name, and the folder its download is in as Sonarr sees it.
    release: str
    output_path: str
    # Whether the episode has a file already, which the download would replace.
    has_file: bool


class BaseArrCard(TypedDict):
    kind: str  # 'movie' or 'series'
    dl_id: str
    title: str
    source: str  # 'Radarr' or 'Sonarr'
    poster_url: str


class ArrCard(BaseArrCard, total=False):
    """A download card produced by ``fetch_arr_queue``.

    Both movie and series cards share this shape; series cards additionally
    carry an ``episodes`` list.  ``total=False`` allows partial construction
    as cards are built up incrementally. The five fields in ``BaseArrCard``
    are always present; all others are optional.
    """

    year: int | None
    progress: int
    size: int
    sizeleft: int
    size_str: str
    done_str: str
    timeleft: str
    status: str
    # A film's queue entry's trackedDownloadState, which with its status says what it is doing.
    tracked_state: str
    # Its trackedDownloadStatus, and what Radarr says is wrong with it, "" when nothing is.
    tracked_status: str
    attention: str
    # Of a queue entry: Radarr's ids of the record and its film, or Sonarr's of the series, and
    # the download client's id.
    queue_id: int
    movie_id: int
    series_id: int
    download_id: str
    # The folder a film's download is in, as Radarr sees it.
    output_path: str
    # The film's or show's own folder in Radarr or Sonarr, where its imports land.
    title_folder: str
    # Of a film's queue entry: whether the film has a file already, which the download would replace.
    has_file: bool
    is_upcoming: bool
    release_label: str
    arr_id: int
    # On a film's card always, and on a show's in the queue: that has no arr_id to look it up by.
    tmdb_id: int
    # On a show's card still searching, which the requests for it are matched by.
    tvdb_id: int
    # What to call a film whose title another in Radarr has too.
    label: str
    title_slug: str
    added_at: float
    # Epoch since which the title has been searching without a break. Absent while
    # it is not searching, or when that could not be read.
    searching_since: float
    # Earliest known release-date epoch (movies) or latest past airing epoch
    # (series). 0.0 means "release date unknown" — auto-abandon treats that
    # as a hard skip so it never abandons something whose age it can't
    # reason about.
    released_at: float
    release_names: list[str]
    # Series-only fields
    episodes: list[ArrEpisodeEntry]
    episode_count: int
    downloading_count: int
    has_pack: bool
    # Seasons Abandon can unmonitor, as {"number", "missing_episodes", "aired"}; only
    # on a series still searching, which has no queue episodes to read them from.
    stuck_seasons: list[dict[str, int]]
    # A download of it that would not import was removed and another copy is looked for.
    finding_copy: bool


def film_id(title: str, tmdb_id: int) -> str:
    """The dl_id of a film, which another of the same title does not share, and which stays
    with it when it is removed from Radarr and added again."""
    return f"radarr:{title}#{tmdb_id}"


def is_film_id(dl_id: str, title: str) -> bool:
    """Whether *dl_id* is a ``film_id`` of *title*."""
    number = dl_id.removeprefix(f"radarr:{title}#")
    return number != dl_id and number.isdecimal()


def film_tmdb_id(dl_id: str, title: str) -> int | None:
    """The TMDB id in a ``film_id`` of *title*, or None when *dl_id* is not one."""
    return int(dl_id.rpartition("#")[2]) if is_film_id(dl_id, title) else None


def make_arr_card(
    kind: str,
    title: str,
    *,
    source: str,
    year: int | None = None,
    poster_url: str = "",
    episodes: list[ArrEpisodeEntry] | None = None,
    episode_count: int = 0,
    downloading_count: int = 0,
    progress: int = 0,
    size: int = 0,
    sizeleft: int = 0,
    timeleft: str = "",
    status: str = "searching",
    is_upcoming: bool = False,
    release_label: str = "",
    arr_id: int = 0,
    title_slug: str = "",
    added_at: float = 0.0,
    released_at: float = 0.0,
    release_names: list[str] | None = None,
) -> ArrCard:
    """Build a download card for either a Radarr movie or a Sonarr series.

    This is the single card factory used directly by both fetcher modules.
    ``_make_radarr_card`` and ``_make_sonarr_card`` are one-line wrappers
    in their respective modules so tests can import them there.

    :param kind: ``"movie"`` or ``"series"``.
    :param title: Display title of the item.
    :param source: Human-readable service label, e.g. ``"Radarr"`` or
        ``"Sonarr"``.  Used in the ``source`` field and to prefix ``dl_id``.
    :param episodes: Episode entries — only meaningful for series cards.
    """
    size_str, done_str = _format_size_fields(size, sizeleft)
    dl_id = source.lower() + ":" + title
    card = ArrCard(
        kind=kind,
        dl_id=dl_id,
        title=title,
        source=source,
        poster_url=poster_url,
        year=year,
        progress=progress,
        size=size,
        sizeleft=sizeleft,
        size_str=size_str,
        done_str=done_str,
        timeleft=timeleft,
        status=status,
        is_upcoming=is_upcoming,
        release_label=release_label,
        arr_id=arr_id,
        title_slug=title_slug,
        added_at=added_at,
        released_at=released_at,
        release_names=release_names if release_names is not None else [],
    )
    if kind == "series":
        card["episodes"] = episodes if episodes is not None else []
        card["episode_count"] = episode_count
        card["downloading_count"] = downloading_count
    return card
