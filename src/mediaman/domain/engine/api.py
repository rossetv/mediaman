"""The engine as the rest of mediaman sees it: one ``Engine`` with every operation pages, jobs
and mails need to find, fetch, track and remove titles, and the values it takes and gives.

A title is named by its kind and TMDB id (``TitleKey``); a download or a search by an opaque
``ref`` string that callers keep and hand back, never parse. Times are timezone-aware UTC.

Rules every implementation keeps, and every caller may rely on:

- Evicted media is never wanted again until a person asks for it. ``forget_files`` evicts;
  only ``set_wanted(..., True)``, called on a person's press, clears it. Adding the title again,
  ``search_now``, a grab, an import, new episodes airing, retries and upgrades all leave an
  evicted movie or season unwanted.
- An eviction stops an import. A download already being imported when its title or season is
  evicted is checked against the eviction before its file is placed or recorded, and stops
  there: nothing of it lands in the library.
- A file is never removed to make way for another before the new one is in place. With
  ``grab(..., replace_existing=True)`` the old file stays where it is while the new copy
  downloads and imports; it is removed only after the new file's import step is recorded. A
  download that fails or is cancelled leaves the old file untouched.
- Per-title overrides (``set_overrides``) apply to every later search, grab and automatic
  pick for that title.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Literal, Protocol

Kind = Literal["movie", "tv"]


class EngineError(Exception):
    """Base of every error the engine raises on purpose."""


class UnknownTitle(EngineError, LookupError):
    """The title is not tracked, or for ``add_title``, not known to the metadata source."""


class EngineUnavailable(EngineError):
    """No indexer or download client answered, so the engine cannot tell. Never read this as
    "no": a caller deciding whether something can be fetched again must treat it as unknown."""


class ReleaseGone(EngineError):
    """The release is not, or no longer, offered by any indexer: search again."""


class Evicted(EngineError):
    """Part of what the grab covers was evicted. Only a person's ``set_wanted(..., True)``
    makes it wanted again."""


class GrabRefused(EngineError):
    """The grab is not taken: the release is rejected for this title, a download already
    covers it, or everything it covers has a file and ``replace_existing`` was not given.
    The message says which."""


@dataclass(frozen=True)
class TitleKey:
    kind: Kind
    tmdb_id: int


@dataclass(frozen=True, order=True)
class EpisodeRef:
    season: int
    number: int


@dataclass(frozen=True)
class Overrides:
    """Per-title changes to the quality profile, named as the profile names them."""

    refused_terms: tuple[str, ...] = ()
    #: None keeps the profile's setting. False is the fallback for a title whose Dolby
    #: Vision file would not play.
    dolby_vision_allowed: bool | None = None


@dataclass(frozen=True)
class Title:
    key: TitleKey
    name: str
    year: int | None
    tvdb_id: int | None
    anime: bool
    #: The title's own folder, where its files are imported.
    folder: str
    overrides: Overrides = Overrides()


class TitleStatus(StrEnum):
    #: A movie with its file, a show with every wanted aired episode there, or a title with
    #: files and nothing wanted.
    IN_LIBRARY = "in_library"
    #: A show with some wanted aired episodes there and some missing.
    PARTIAL = "partial"
    DOWNLOADING = "downloading"
    #: A download of it cannot go on without a person.
    NEEDS_ATTENTION = "needs_attention"
    #: Wanted and searched for, nothing downloading yet.
    QUEUED = "queued"
    #: Tracked, but nothing is wanted and nothing is there.
    NOT_WANTED = "not_wanted"


@dataclass(frozen=True)
class SeasonState:
    number: int
    wanted: bool
    evicted: bool
    episodes: int
    aired: int
    with_file: int
    #: Aired, wanted and without a file.
    missing: int
    next_airing: date | None


@dataclass(frozen=True)
class TitleState:
    key: TitleKey
    status: TitleStatus
    #: Of a movie, whether it was evicted; of a show, whether any season was.
    evicted: bool
    #: Percent done of what is downloading for it, None when nothing is.
    progress: int | None
    #: Empty for a movie.
    seasons: tuple[SeasonState, ...] = ()


class QueueStatus(StrEnum):
    #: Wanted and searched for; no release taken yet.
    SEARCHING = "searching"
    #: Handed to the download client, waiting its turn.
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    #: Downloaded; being moved into the library.
    IMPORTING = "importing"
    NEEDS_ATTENTION = "needs_attention"


@dataclass(frozen=True)
class QueueItem:
    ref: str
    key: TitleKey
    title: str
    status: QueueStatus
    #: What it is for; empty for a movie.
    episodes: tuple[EpisodeRef, ...] = ()
    #: The release's name and quality; empty while searching.
    release_name: str = ""
    quality: str = ""
    size_bytes: int = 0
    remaining_bytes: int = 0
    #: The new file will take the place of one the title has.
    replaces_existing: bool = False
    #: What is wrong, in plain words, when it needs attention.
    attention: str = ""
    #: While searching: since when, how many searches found nothing, and the last one.
    searching_since: datetime | None = None
    searches: int = 0
    last_searched_at: datetime | None = None

    @property
    def progress(self) -> int:
        """Percent downloaded."""
        if self.size_bytes <= 0:
            return 0
        done = self.size_bytes - min(max(self.remaining_bytes, 0), self.size_bytes)
        return done * 100 // self.size_bytes


class EventKind(StrEnum):
    GRABBED = "grabbed"
    IMPORTED = "imported"
    FAILED = "failed"
    #: The retry cap was reached: the engine stops looking often, and the requester is told.
    GAVE_UP = "gave_up"


@dataclass(frozen=True)
class Event:
    #: Increases with every event; hand the last one seen to ``events`` to read on.
    seq: int
    at: datetime
    kind: EventKind
    key: TitleKey
    title: str
    episodes: tuple[EpisodeRef, ...] = ()
    release_name: str = ""
    quality: str = ""
    #: Of an import: it took the place of an older file.
    replaced: bool = False
    #: Of a failure: another release is already being fetched in its place.
    retrying: bool = False
    reason: str = ""


@dataclass(frozen=True)
class CalendarEntry:
    key: TitleKey
    title: str
    #: An episode's air date, or a movie's release date.
    date: date
    episode: EpisodeRef | None = None


@dataclass(frozen=True)
class Landing:
    """A download that will put ``bytes`` into ``folder`` when it is imported."""

    ref: str
    key: TitleKey
    title: str
    folder: str
    bytes: int


@dataclass(frozen=True)
class Release:
    """A release an indexer offers. ``rejections`` says why the engine would not take it for
    this title on its own; empty means it would."""

    key: TitleKey
    guid: str
    indexer_id: int
    indexer: str
    name: str
    quality: str
    size_bytes: int
    age_days: int
    #: Empty for a movie; every episode it holds for a show.
    episodes: tuple[EpisodeRef, ...] = ()
    languages: tuple[str, ...] = ()
    dolby_vision: bool = False
    season_pack: bool = False
    rejections: tuple[str, ...] = ()


@dataclass(frozen=True)
class MediaFile:
    path: str
    size_bytes: int
    quality: str
    imported_at: datetime
    #: Empty for a movie.
    episodes: tuple[EpisodeRef, ...] = ()


@dataclass(frozen=True)
class Health:
    #: Each in plain words, for an admin; empty when all is well.
    problems: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.problems


class Engine(Protocol):
    """A method given a title raises ``UnknownTitle`` when it is not tracked (``add_title``:
    not known), and ``ValueError`` for seasons given for a movie or a season the title does
    not have. ``seasons=None`` means the whole title."""

    def add_title(
        self, key: TitleKey, seasons: frozenset[int] | None = None, *, anime: bool = False
    ) -> Title:
        """Track a title a person asked for, want it, and start searching for it at once.

        For a show, ``None`` wants every season but Specials. Idempotent: adding a tracked
        title wants the seasons asked for, except evicted ones, and returns the same title.
        """
        ...

    def set_wanted(
        self, key: TitleKey, wanted: bool, seasons: frozenset[int] | None = None
    ) -> None:
        """Want it again or stop wanting it.

        ``True`` is a person redownloading: it is the one call that clears an eviction, it
        forgets past failed searches, and it starts searching at once. Call it only on a
        person's press. ``False`` stops searching and upgrading and cancels its downloads not
        yet importing; files stay and nothing is evicted.
        """
        ...

    def states(self, keys: Iterable[TitleKey]) -> Mapping[TitleKey, TitleState]:
        """The state of each tracked title of *keys*; an untracked one is left out."""
        ...

    def title_for(
        self,
        kind: Kind,
        *,
        tmdb_id: int | None = None,
        tvdb_id: int | None = None,
        path: str | None = None,
    ) -> Title | None:
        """The tracked title a library item is: the one whose folder holds *path* first, else
        the one with the id. None when none is."""
        ...

    def queue(self) -> tuple[QueueItem, ...]:
        """Every download not yet imported, and every wanted title still being searched for."""
        ...

    def events(self, after: int = 0) -> tuple[Event, ...]:
        """Events with a ``seq`` above *after*, oldest first."""
        ...

    def calendar(self, start: date, end: date) -> tuple[CalendarEntry, ...]:
        """Wanted episodes airing, and wanted movies released, from *start* to *end*
        inclusive, by date."""
        ...

    def landing_by_disk(self) -> Mapping[str, tuple[Landing, ...]]:
        """By root folder, the downloads that will land there once imported. Each needs its
        whole size free on that folder's disk, with any file it replaces still there."""
        ...

    def search_now(self, key: TitleKey, seasons: frozenset[int] | None = None) -> bool:
        """Search at once for what is wanted and missing; False when nothing is."""
        ...

    def search_releases(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> tuple[Release, ...]:
        """What the indexers offer for the title, or one season or episode of it, best first,
        each with its rejections. Grabs nothing. Raises ``EngineUnavailable``."""
        ...

    def grab(self, release: Release, *, replace_existing: bool = False) -> str:
        """Fetch *release* and return the download's ref.

        Without ``replace_existing`` the download fills only episodes, or a movie, with no
        file; with it, its file takes the place of the one there (see the rules above).
        Raises ``ReleaseGone``, ``Evicted``, ``GrabRefused`` and ``EngineUnavailable``.
        """
        ...

    def files_of(self, key: TitleKey, season: int | None = None) -> tuple[MediaFile, ...]:
        """The title's files, or one season's, by path."""
        ...

    def forget_files(self, key: TitleKey, season: int | None = None) -> tuple[MediaFile, ...]:
        """Evict: record the movie, or the seasons, as evicted and not wanted, cancel their
        downloads not yet importing, and forget their files. Returns those files, which are
        still on disk for the caller to delete; call it before deleting, so a crash between
        the two cannot bring them back."""
        ...

    def imported_at(self) -> Mapping[str, datetime]:
        """When each file the engine tracks was imported, by path."""
        ...

    def set_overrides(self, key: TitleKey, overrides: Overrides) -> None:
        """Replace the title's overrides."""
        ...

    def health(self) -> Health: ...

    def can_redownload(self, key: TitleKey, season: int | None = None) -> bool:
        """Whether a search finds a release the engine would take for it, evicted or not.
        Raises ``EngineUnavailable`` when no indexer answered."""
        ...
