"""An in-memory ``Engine`` for tests: every rule of the contract, no database, network or disk.

The test plays the metadata source, the indexers and the download client through the methods
under "Driving it": it says which titles exist, which releases are offered, and how each
download goes. Searches asked for run when the test calls ``run_searches``. Offered releases
are ranked in the order they were offered; the fake makes no quality decisions of its own and
does not upgrade.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from mediaman.domain.engine.api import (
    CalendarEntry,
    Engine,
    EngineUnavailable,
    EpisodeRef,
    Event,
    EventKind,
    Evicted,
    GrabRefused,
    Health,
    Kind,
    Landing,
    MediaFile,
    Overrides,
    QueueItem,
    QueueStatus,
    Release,
    ReleaseGone,
    SeasonState,
    Title,
    TitleKey,
    TitleState,
    TitleStatus,
    UnknownTitle,
)
from mediaman.domain.engine.state import FAILURE_CAP

#: An episode, or None for a movie's one file.
Slot = EpisodeRef | None
#: A season number, or None for a movie: what is wanted and evicted as one.
Unit = int | None

DEFAULT_ROOTS: Mapping[str, str] = {
    "movie": "/library/movies",
    "tv": "/library/tv",
    "anime": "/library/anime",
}


def _unit(slot: Slot) -> Unit:
    return None if slot is None else slot.season


def _words(text: str) -> str:
    return " " + " ".join(re.split(r"[\s._-]+", text.lower())).strip() + " "


@dataclass
class _Meta:
    name: str
    year: int | None
    tvdb_id: int | None = None
    release_date: date | None = None
    episodes: dict[EpisodeRef, date | None] = field(default_factory=dict)


@dataclass
class _Tracked:
    title: Title
    root: str
    wanted: set[Unit] = field(default_factory=set)
    evicted: set[Unit] = field(default_factory=set)
    files: dict[Slot, MediaFile] = field(default_factory=dict)
    searching_since: datetime | None = None
    searches: int = 0
    last_searched_at: datetime | None = None


@dataclass
class _Grab:
    ref: str
    release: Release
    replace_existing: bool
    status: QueueStatus
    remaining: int
    attention: str = ""

    @property
    def slots(self) -> tuple[Slot, ...]:
        return self.release.episodes if self.release.key.kind == "tv" else (None,)


class FakeEngine:
    def __init__(self, *, now: datetime, roots: Mapping[str, str] = DEFAULT_ROOTS) -> None:
        self._now = now
        self._roots = dict(roots)
        self._catalog: dict[TitleKey, _Meta] = {}
        self._titles: dict[TitleKey, _Tracked] = {}
        self._offers: list[Release] = []
        self._blocklist: set[tuple[TitleKey, int, str]] = set()
        self._grabs: dict[str, _Grab] = {}
        self._events: list[Event] = []
        self._pending: list[TitleKey] = []
        self._failures: dict[tuple[TitleKey, Unit], int] = {}
        self._trouble: str | None = None
        self._disk: set[str] = set()
        self._next_ref = itertools.count(1)

    # --- Driving it --------------------------------------------------------

    def know_movie(
        self, tmdb_id: int, name: str, *, year: int, release_date: date | None = None
    ) -> None:
        """The metadata source knows this movie."""
        self._catalog[TitleKey("movie", tmdb_id)] = _Meta(name, year, release_date=release_date)

    def know_show(
        self,
        tmdb_id: int,
        name: str,
        *,
        tvdb_id: int,
        seasons: Mapping[int, Sequence[date | None]],
        year: int | None = None,
    ) -> None:
        """The metadata source knows this show: each season's episodes' air dates, from 1."""
        episodes = {
            EpisodeRef(season, number): aired
            for season, dates in seasons.items()
            for number, aired in enumerate(dates, start=1)
        }
        self._catalog[TitleKey("tv", tmdb_id)] = _Meta(name, year, tvdb_id, episodes=episodes)

    def offer(self, release: Release) -> None:
        """An indexer now lists *release*, ranked below those offered before it."""
        self._offers.append(replace(release, rejections=()))

    def run_searches(self) -> None:
        """Run the searches asked for since the last call."""
        pending, self._pending = self._pending, []
        for key in pending:
            tracked = self._titles[key]
            tracked.last_searched_at = self._now
            if not self._grab_picks(key) and self._missing(key):
                tracked.searches += 1

    def progress(self, ref: str, remaining_bytes: int) -> None:
        grab = self._active(ref)
        grab.status, grab.remaining = QueueStatus.DOWNLOADING, remaining_bytes

    def downloaded(self, ref: str) -> None:
        """The download finished and its import began."""
        grab = self._active(ref)
        grab.status, grab.remaining = QueueStatus.IMPORTING, 0

    def hold(self, ref: str, reason: str) -> None:
        grab = self._active(ref)
        grab.status, grab.attention = QueueStatus.NEEDS_ATTENTION, reason

    def finish(self, ref: str) -> None:
        """The import runs to its end."""
        grab = self._grabs.pop(ref)
        self._import(grab)

    def fail(self, ref: str, reason: str) -> None:
        """The download failed for the release's fault."""
        grab = self._grabs.pop(ref)
        key = grab.release.key
        self._blocklist.add((key, grab.release.indexer_id, grab.release.guid))
        gave_up = False
        for unit in {_unit(s) for s in grab.slots}:
            count = self._failures.get((key, unit), 0) + 1
            self._failures[(key, unit)] = count
            gave_up = gave_up or count == FAILURE_CAP
        picks = [] if gave_up else self._picks(key)
        self._emit(EventKind.FAILED, grab.release, retrying=bool(picks), reason=reason)
        if gave_up:
            self._emit(EventKind.GAVE_UP, grab.release, reason=reason)
        for release in picks:
            self._start(release, replace_existing=False)

    def set_trouble(self, problem: str | None) -> None:
        """No indexer or download client answers while *problem* is set."""
        self._trouble = problem

    def advance(self, delta: timedelta) -> None:
        self._now += delta

    def disk(self) -> frozenset[str]:
        """The paths the engine has placed and not removed."""
        return frozenset(self._disk)

    # --- Engine ------------------------------------------------------------

    def add_title(
        self, key: TitleKey, seasons: frozenset[int] | None = None, *, anime: bool = False
    ) -> Title:
        meta = self._catalog.get(key)
        if meta is None:
            raise UnknownTitle(f"no title {key}")
        units = self._units(key, seasons, specials=seasons is not None)
        tracked = self._titles.get(key)
        if tracked is None:
            root = self._roots["anime" if anime else key.kind]
            folder = f"{root}/{meta.name}" + (f" ({meta.year})" if key.kind == "movie" else "")
            title = Title(key, meta.name, meta.year, meta.tvdb_id, anime, folder)
            tracked = self._titles[key] = _Tracked(title, root)
        tracked.wanted |= units - tracked.evicted
        self._ask(key)
        return tracked.title

    def set_wanted(
        self, key: TitleKey, wanted: bool, seasons: frozenset[int] | None = None
    ) -> None:
        tracked = self._tracked(key)
        units = self._units(key, seasons, specials=not wanted or seasons is not None)
        if wanted:
            tracked.evicted -= units
            tracked.wanted |= units
            for unit in units:
                self._failures.pop((key, unit), None)
            self._ask(key)
        else:
            tracked.wanted -= units
            self._cancel(key, units)

    def states(self, keys: Iterable[TitleKey]) -> Mapping[TitleKey, TitleState]:
        return {key: self._state(key) for key in keys if key in self._titles}

    def title_for(
        self,
        kind: Kind,
        *,
        tmdb_id: int | None = None,
        tvdb_id: int | None = None,
        path: str | None = None,
    ) -> Title | None:
        titles = [t.title for key, t in self._titles.items() if key.kind == kind]
        if path is not None:
            for title in titles:
                if path == title.folder or path.startswith(title.folder + "/"):
                    return title
        for title in titles:
            if (tmdb_id is not None and title.key.tmdb_id == tmdb_id) or (
                tvdb_id is not None and title.tvdb_id == tvdb_id
            ):
                return title
        return None

    def queue(self) -> tuple[QueueItem, ...]:
        items = [
            QueueItem(
                ref=grab.ref,
                key=grab.release.key,
                title=self._titles[grab.release.key].title.name,
                status=grab.status,
                episodes=grab.release.episodes,
                release_name=grab.release.name,
                quality=grab.release.quality,
                size_bytes=grab.release.size_bytes,
                remaining_bytes=grab.remaining,
                replaces_existing=grab.replace_existing
                and any(s in self._titles[grab.release.key].files for s in grab.slots),
                attention=grab.attention,
            )
            for grab in self._grabs.values()
        ]
        for key, tracked in self._titles.items():
            covered = self._covered(key)
            missing = [s for s in self._missing(key) if s not in covered]
            if missing:
                items.append(
                    QueueItem(
                        ref=f"search-{key.kind}-{key.tmdb_id}",
                        key=key,
                        title=tracked.title.name,
                        status=QueueStatus.SEARCHING,
                        episodes=tuple(s for s in missing if s is not None),
                        searching_since=tracked.searching_since,
                        searches=tracked.searches,
                        last_searched_at=tracked.last_searched_at,
                    )
                )
        return tuple(items)

    def events(self, after: int = 0) -> tuple[Event, ...]:
        return tuple(e for e in self._events if e.seq > after)

    def calendar(self, start: date, end: date) -> tuple[CalendarEntry, ...]:
        entries: list[CalendarEntry] = []
        for key, tracked in self._titles.items():
            meta = self._catalog[key]
            name = tracked.title.name
            if key.kind == "movie":
                day = meta.release_date
                if day and start <= day <= end and None in tracked.wanted:
                    entries.append(CalendarEntry(key, name, day))
                continue
            for episode, day in meta.episodes.items():
                if day and start <= day <= end and episode.season in tracked.wanted:
                    entries.append(CalendarEntry(key, name, day, episode))
        entries.sort(key=lambda e: (e.date, e.title, e.episode or EpisodeRef(0, 0)))
        return tuple(entries)

    def landing_by_disk(self) -> Mapping[str, tuple[Landing, ...]]:
        by_root: dict[str, list[Landing]] = {}
        for grab in self._grabs.values():
            tracked = self._titles[grab.release.key]
            landing = Landing(
                grab.ref,
                grab.release.key,
                tracked.title.name,
                tracked.title.folder,
                grab.release.size_bytes,
            )
            by_root.setdefault(tracked.root, []).append(landing)
        return {root: tuple(landings) for root, landings in by_root.items()}

    def search_now(self, key: TitleKey, seasons: frozenset[int] | None = None) -> bool:
        self._tracked(key)
        units = self._units(key, seasons, specials=True)
        if not any(_unit(s) in units for s in self._missing(key)):
            return False
        self._ask(key)
        return True

    def search_releases(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> tuple[Release, ...]:
        self._answering()
        self._tracked(key)
        if episode is not None and season is None:
            raise ValueError("an episode needs its season")
        units = self._units(key, None if season is None else frozenset({season}), specials=True)
        found = []
        for release in self._offers_for(key):
            slots = self._slots_of(release)
            if episode is not None:
                if EpisodeRef(season or 0, episode) not in slots:
                    continue
            elif not any(_unit(s) in units for s in slots):
                continue
            found.append(replace(release, rejections=self._rejections(release)))
        return tuple(found)

    def grab(self, release: Release, *, replace_existing: bool = False) -> str:
        self._answering()
        tracked = self._tracked(release.key)
        offered = next(
            (
                r
                for r in self._offers_for(release.key)
                if (r.indexer_id, r.guid) == (release.indexer_id, release.guid)
            ),
            None,
        )
        if offered is None:
            raise ReleaseGone(f"{release.name} is not offered")
        slots = self._slots_of(offered)
        if any(_unit(s) in tracked.evicted for s in slots):
            raise Evicted(f"{tracked.title.name} was evicted")
        rejections = self._rejections(offered)
        if rejections:
            raise GrabRefused("; ".join(rejections))
        if any(s in self._covered(release.key) for s in slots):
            raise GrabRefused("a download already covers it")
        if not replace_existing and all(s in tracked.files for s in slots):
            raise GrabRefused("everything it covers has a file")
        return self._start(offered, replace_existing=replace_existing)

    def files_of(self, key: TitleKey, season: int | None = None) -> tuple[MediaFile, ...]:
        units = self._units(key, None if season is None else frozenset({season}), specials=True)
        files = self._tracked(key).files
        return tuple(sorted((f for s, f in files.items() if _unit(s) in units), key=_path))

    def forget_files(self, key: TitleKey, season: int | None = None) -> tuple[MediaFile, ...]:
        tracked = self._tracked(key)
        units = self._units(key, None if season is None else frozenset({season}), specials=True)
        gone = [s for s in tracked.files if _unit(s) in units]
        forgotten = sorted((tracked.files.pop(s) for s in gone), key=_path)
        tracked.evicted |= units
        tracked.wanted -= units
        self._cancel(key, units)
        return tuple(forgotten)

    def imported_at(self) -> Mapping[str, datetime]:
        return {
            f.path: f.imported_at
            for tracked in self._titles.values()
            for f in tracked.files.values()
        }

    def set_overrides(self, key: TitleKey, overrides: Overrides) -> None:
        tracked = self._tracked(key)
        tracked.title = replace(tracked.title, overrides=overrides)

    def health(self) -> Health:
        return Health((self._trouble,) if self._trouble else ())

    def can_redownload(self, key: TitleKey, season: int | None = None) -> bool:
        self._answering()
        self._tracked(key)
        units = self._units(key, None if season is None else frozenset({season}), specials=True)
        return any(
            not self._rejections(r) and any(_unit(s) in units for s in self._slots_of(r))
            for r in self._offers_for(key)
        )

    # --- Inside ------------------------------------------------------------

    def _tracked(self, key: TitleKey) -> _Tracked:
        tracked = self._titles.get(key)
        if tracked is None:
            raise UnknownTitle(f"{key} is not tracked")
        return tracked

    def _active(self, ref: str) -> _Grab:
        grab = self._grabs.get(ref)
        if grab is None:
            raise LookupError(f"no download {ref}")
        return grab

    def _answering(self) -> None:
        if self._trouble:
            raise EngineUnavailable(self._trouble)

    def _units(self, key: TitleKey, seasons: frozenset[int] | None, *, specials: bool) -> set[Unit]:
        if key not in self._catalog:
            raise UnknownTitle(f"no title {key}")
        if key.kind == "movie":
            if seasons is not None:
                raise ValueError("a movie has no seasons")
            return {None}
        known: set[Unit] = {e.season for e in self._catalog[key].episodes}
        if seasons is None:
            return known if specials else known - {0}
        if not seasons <= known:
            raise ValueError(f"no season {sorted(seasons - known)} of {key}")
        return set(seasons)

    def _state(self, key: TitleKey) -> TitleState:
        tracked = self._titles[key]
        grabs = [g for g in self._grabs.values() if g.release.key == key]
        progress = None
        if grabs:
            size = sum(g.release.size_bytes for g in grabs)
            done = size - sum(g.remaining for g in grabs)
            progress = done * 100 // size if size > 0 else 0
        seasons: tuple[SeasonState, ...] = ()
        if key.kind == "tv":
            numbers = {e.season for e in self._catalog[key].episodes}
            seasons = tuple(self._season(key, n) for n in sorted(numbers))
        wanted_aired = [
            s for s in self._slots(key) if _unit(s) in tracked.wanted and self._aired(key, s)
        ]
        missing = [s for s in wanted_aired if s not in tracked.files]
        if wanted_aired and not missing:
            status = TitleStatus.IN_LIBRARY
        elif missing and len(missing) < len(wanted_aired) and key.kind == "tv":
            status = TitleStatus.PARTIAL
        elif grabs:
            held = all(g.status is QueueStatus.NEEDS_ATTENTION for g in grabs)
            status = TitleStatus.NEEDS_ATTENTION if held else TitleStatus.DOWNLOADING
        elif tracked.wanted:
            status = TitleStatus.QUEUED
        elif tracked.files:
            status = TitleStatus.IN_LIBRARY
        else:
            status = TitleStatus.NOT_WANTED
        return TitleState(key, status, bool(tracked.evicted), progress, seasons)

    def _season(self, key: TitleKey, number: int) -> SeasonState:
        tracked = self._titles[key]
        episodes = {e: d for e, d in self._catalog[key].episodes.items() if e.season == number}
        aired = [e for e in episodes if self._aired(key, e)]
        wanted = number in tracked.wanted
        today = self._now.date()
        upcoming = [d for d in episodes.values() if d is not None and d > today]
        return SeasonState(
            number=number,
            wanted=wanted,
            evicted=number in tracked.evicted,
            episodes=len(episodes),
            aired=len(aired),
            with_file=sum(e in tracked.files for e in episodes),
            missing=sum(wanted and e not in tracked.files for e in aired),
            next_airing=min(upcoming, default=None),
        )

    def _slots(self, key: TitleKey) -> tuple[Slot, ...]:
        if key.kind == "movie":
            return (None,)
        return tuple(sorted(self._catalog[key].episodes))

    def _slots_of(self, release: Release) -> tuple[Slot, ...]:
        return release.episodes if release.key.kind == "tv" else (None,)

    def _aired(self, key: TitleKey, slot: Slot) -> bool:
        if slot is None:
            return True
        day = self._catalog[key].episodes.get(slot)
        return day is not None and day <= self._now.date()

    def _missing(self, key: TitleKey) -> list[Slot]:
        """Wanted, aired and without a file."""
        tracked = self._titles[key]
        return [
            s
            for s in self._slots(key)
            if _unit(s) in tracked.wanted and self._aired(key, s) and s not in tracked.files
        ]

    def _covered(self, key: TitleKey) -> set[Slot]:
        return {s for g in self._grabs.values() if g.release.key == key for s in g.slots}

    def _offers_for(self, key: TitleKey) -> list[Release]:
        return [r for r in self._offers if r.key == key]

    def _rejections(self, release: Release) -> tuple[str, ...]:
        found = []
        if (release.key, release.indexer_id, release.guid) in self._blocklist:
            found.append("blocklisted after a failed download")
        overrides = self._titles[release.key].title.overrides
        if release.dolby_vision and overrides.dolby_vision_allowed is False:
            found.append("Dolby Vision is not allowed")
        name = _words(release.name)
        found.extend(
            f"contains the refused term {term!r}"
            for term in overrides.refused_terms
            if _words(term) in name
        )
        return tuple(found)

    def _picks(self, key: TitleKey) -> list[Release]:
        """The releases a search takes: best first, each filling something missing."""
        tracked = self._titles[key]
        covered = self._covered(key)
        missing = set(self._missing(key))
        picks = []
        for release in self._offers_for(key):
            slots = self._slots_of(release)
            if self._rejections(release) or any(s in covered for s in slots):
                continue
            if any(_unit(s) in tracked.evicted for s in slots) or not missing & set(slots):
                continue
            picks.append(release)
            covered |= set(slots)
        return picks

    def _grab_picks(self, key: TitleKey) -> list[str]:
        return [self._start(r, replace_existing=False) for r in self._picks(key)]

    def _start(self, release: Release, *, replace_existing: bool) -> str:
        ref = f"dl-{next(self._next_ref)}"
        self._grabs[ref] = _Grab(
            ref, release, replace_existing, QueueStatus.QUEUED, release.size_bytes
        )
        self._emit(EventKind.GRABBED, release)
        return ref

    def _cancel(self, key: TitleKey, units: set[Unit]) -> None:
        for ref, grab in list(self._grabs.items()):
            if grab.release.key != key or grab.status is QueueStatus.IMPORTING:
                continue
            if any(_unit(s) in units for s in grab.slots):
                del self._grabs[ref]

    def _import(self, grab: _Grab) -> None:
        release = grab.release
        tracked = self._titles[release.key]
        size = release.size_bytes // len(grab.slots)
        placed: list[Slot] = []
        replaced = False
        for slot in grab.slots:
            # An eviction recorded while the download ran stops its import here.
            if _unit(slot) in tracked.evicted:
                continue
            old = tracked.files.get(slot)
            if old is not None and not grab.replace_existing:
                continue
            new = MediaFile(
                _file_path(tracked.title.folder, release.name, slot),
                size,
                release.quality,
                self._now,
                () if slot is None else (slot,),
            )
            self._disk.add(new.path)
            tracked.files[slot] = new
            # The old file goes only once the new one is recorded in its place.
            if old is not None and old.path != new.path:
                self._disk.discard(old.path)
                replaced = True
            placed.append(slot)
        if not placed:
            return
        for unit in {_unit(s) for s in placed}:
            self._failures.pop((release.key, unit), None)
        if not self._missing(release.key):
            tracked.searching_since = None
        episodes = tuple(s for s in placed if s is not None)
        self._emit(EventKind.IMPORTED, replace(release, episodes=episodes), replaced=replaced)

    def _ask(self, key: TitleKey) -> None:
        tracked = self._titles[key]
        if tracked.searching_since is None and self._missing(key):
            tracked.searching_since = self._now
        if key not in self._pending:
            self._pending.append(key)

    def _emit(
        self,
        kind: EventKind,
        release: Release,
        *,
        replaced: bool = False,
        retrying: bool = False,
        reason: str = "",
    ) -> None:
        self._events.append(
            Event(
                seq=len(self._events) + 1,
                at=self._now,
                kind=kind,
                key=release.key,
                title=self._titles[release.key].title.name,
                episodes=release.episodes,
                release_name=release.name,
                quality=release.quality,
                replaced=replaced,
                retrying=retrying,
                reason=reason,
            )
        )


def _path(file: MediaFile) -> str:
    return file.path


def _file_path(folder: str, name: str, slot: Slot) -> str:
    if slot is None:
        return f"{folder}/{name}.mkv"
    return f"{folder}/Season {slot.season:02d}/{name} - S{slot.season:02d}E{slot.number:02d}.mkv"


_CONFORMS: type[Engine] = FakeEngine
