"""An in-memory ``Engine`` for tests: every rule of the contract, no database, network or disk.

The test plays the metadata source, the indexers and the download client through the methods
under "Driving it": it says which titles exist, which releases are offered, and how each
download goes. Searches asked for run when the test calls ``run_searches``. Offered releases
are ranked in the order they were offered; the fake makes no quality decisions of its own and
does not upgrade, so a release is rejected as ``EXISTING_FILE`` exactly when everything it
holds has a file.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from mediaman.domain.engine.api import (
    CLIENT_PAUSED,
    DELETED_BY_HAND,
    EVENTS_KEPT,
    HOME_RULES,
    INDEXER_DOWN,
    NO_ROOM,
    NO_ROOM_CAME,
    NOT_FETCHED,
    NOTHING_NEW,
    STOPPED,
    UNWANTED,
    Added,
    AddOutcome,
    AlreadyComing,
    AlreadyImporting,
    BlockedRelease,
    CalendarEntry,
    Choice,
    DiskUse,
    Engine,
    EngineUnavailable,
    EpisodeRef,
    EpisodeState,
    Event,
    EventKind,
    Evicted,
    GrabRefused,
    Health,
    Kind,
    Landing,
    LastChoice,
    MediaFile,
    NoRoom,
    Offers,
    Overrides,
    QueueItem,
    QueueStatus,
    Reason,
    Rejection,
    RejectionKind,
    Release,
    ReleaseGone,
    SearchAgain,
    SeasonState,
    TakenOut,
    Title,
    TitleIds,
    TitleKey,
    TitleState,
    TitleStatus,
    Unheard,
    UnknownDownload,
    UnknownTitle,
    Way,
)
from mediaman.domain.engine.importing.run import disk_is_away
from mediaman.domain.engine.problems import Problem
from mediaman.domain.engine.reasons import plain_reason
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
    titles: dict[EpisodeRef, str] = field(default_factory=dict)
    anime: bool = False


@dataclass
class _Search:
    since: datetime
    count: int = 0
    last: datetime | None = None
    looking: bool = False
    outcome: str = ""
    due: datetime | None = None
    sought: bool = False


@dataclass
class _Tracked:
    title: Title
    root: str
    wanted: set[Unit] = field(default_factory=set)
    evicted: set[Unit] = field(default_factory=set)
    #: Episodes of wanted seasons that are not wanted themselves; wanting or evicting their
    #: season as a whole clears them.
    unwanted: set[EpisodeRef] = field(default_factory=set)
    files: dict[Slot, MediaFile] = field(default_factory=dict)
    #: The (indexer id, guid) of the release each file came from.
    sources: dict[Slot, tuple[int, str]] = field(default_factory=dict)
    searches: dict[Unit, _Search] = field(default_factory=dict)
    #: Seasons the metadata source adds later are wanted.
    follow: bool = False
    #: The whole show was evicted: seasons the metadata source adds later are evicted too.
    evict_new: bool = False


@dataclass
class _Grab:
    ref: str
    release: Release
    replace_existing: bool
    status: QueueStatus
    remaining: int
    added_at: datetime
    attention: str = ""
    disk_away: bool = False
    speed: int = 0
    #: A person asked for this very download.
    asked: bool = False
    finishing: bool = False
    #: Chosen, and to be fetched once there is room.
    unfetched: bool = False

    @property
    def stoppable(self) -> bool:
        return self.status is not QueueStatus.IMPORTING or self.finishing

    @property
    def slots(self) -> tuple[Slot, ...]:
        return self.release.episodes if self.release.key.kind == "tv" else (None,)


def _outcome(ended: str) -> str:
    """How the queue tells the end of a search, as the live engine does."""
    return "none_taken" if ended == "all_left_out" else ended


class FakeEngine:
    def __init__(self, *, now: datetime, roots: Mapping[str, str] = DEFAULT_ROOTS) -> None:
        self._now = now
        self._roots = dict(roots)
        self._catalog: dict[TitleKey, _Meta] = {}
        self._titles: dict[TitleKey, _Tracked] = {}
        self._offers: list[Release] = []
        #: By id: each entry, with the (indexer id, guid) it refuses.
        self._blocklist: dict[int, tuple[BlockedRelease, int, str]] = {}
        self._ids = itertools.count(1)
        #: Row ids as ``ids_of`` gives them, made the first time each is asked for.
        self._row_ids: dict[tuple[str, object], int] = {}
        self._grabs: dict[str, _Grab] = {}
        self._events: list[Event] = []
        #: What was chosen by hand: of what, the release, when, its ref and the episodes it takes.
        self._chosen: list[
            tuple[tuple[TitleKey, int | None], str, datetime, str, tuple[int, ...]]
        ] = []
        self._next_seq = itertools.count(1)
        self._pending: list[TitleKey] = []
        self._failures: dict[tuple[TitleKey, Unit], int] = {}
        self._trouble: str | None = None
        self._client_paused = False
        self._room: int | None = None
        #: No room can be made for a copy larger than this; None for any.
        self._removable: int | None = None
        #: The indexers ``offers`` says it has no full answer from.
        self.unheard: tuple[Unheard, ...] = ()
        #: What ``offers`` last listed for each title, season and episode, by post, and when.
        self._looks: dict[
            tuple[TitleKey, int | None, int | None], tuple[datetime, set[tuple[int, str]]]
        ] = {}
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
        titles: Mapping[EpisodeRef, str] | None = None,
        anime: bool = False,
    ) -> None:
        """The metadata source knows this show: each season's episodes' air dates, from 1, and
        the titles of those that have one. Episodes it adds once the show is tracked come
        through ``add_episodes``."""
        episodes = {
            EpisodeRef(season, number): aired
            for season, dates in seasons.items()
            for number, aired in enumerate(dates, start=1)
        }
        meta = _Meta(name, year, tvdb_id, episodes=episodes, titles=dict(titles or {}), anime=anime)
        self._catalog[TitleKey("tv", tmdb_id)] = meta

    def add_episodes(self, tmdb_id: int, season: int, dates: Sequence[date | None]) -> None:
        """The metadata source adds episodes to a show's season, a new one or one it has."""
        key = TitleKey("tv", tmdb_id)
        episodes = self._catalog[key].episodes
        known = {e.season for e in episodes}
        first = 1 + max((e.number for e in episodes if e.season == season), default=0)
        for number, aired in enumerate(dates, start=first):
            episodes[EpisodeRef(season, number)] = aired
        tracked = self._titles.get(key)
        if tracked is None or season in known:
            return
        if tracked.evict_new:
            tracked.evicted.add(season)
        elif tracked.follow and season != 0:
            tracked.wanted.add(season)
            self._ask(key)

    def offer(self, release: Release) -> None:
        """An indexer now lists *release*, ranked below those offered before it. Of its rejections
        only what its release group posted before is kept: the fake tells the others itself."""
        kept = tuple(r for r in release.rejections if r.kind is RejectionKind.GROUP)
        self._offers.append(replace(release, rejections=kept))

    def run_searches(self) -> None:
        """Run the searches asked for since the last call."""
        pending, self._pending = self._pending, []
        for key in pending:
            tracked = self._titles[key]
            for release in self._picks(key):
                self._start(release, replace_existing=False)
            unfound = {_unit(s) for s in self._uncovered(key)}
            for unit, search in tracked.searches.items():
                search.looking, search.last = False, self._now
                if unit in unfound:
                    search.count += 1
                    search.sought = True

    def progress(self, ref: str, remaining_bytes: int, *, bytes_per_second: int = 0) -> None:
        grab = self._download(ref)
        grab.status, grab.remaining = QueueStatus.DOWNLOADING, remaining_bytes
        grab.speed = bytes_per_second

    def pause(self, ref: str) -> None:
        """The download client pauses this download by itself."""
        grab = self._download(ref)
        grab.status, grab.speed = QueueStatus.PAUSED, 0

    def pause_client(self) -> None:
        """The whole download client is paused: each download keeps its own status."""
        self._client_paused = True

    def downloaded(self, ref: str) -> None:
        """The download finished and its import began."""
        grab = self._download(ref)
        grab.status, grab.remaining, grab.speed = QueueStatus.IMPORTING, 0, 0
        grab.finishing = False

    def unpacking(self, ref: str) -> None:
        """All of it is fetched, and the download client is repairing or unpacking it."""
        self.downloaded(ref)
        self._grabs[ref].finishing = True

    def hold(self, ref: str, reason: str) -> None:
        grab = self._download(ref)
        grab.status, grab.speed = QueueStatus.NEEDS_ATTENTION, 0
        grab.attention = plain_reason(reason)
        grab.disk_away = disk_is_away("held", reason)

    def finish(self, ref: str) -> None:
        """The import runs to its end."""
        grab = self._grabs.pop(ref)
        self._import(grab)

    def fail(self, ref: str, reason: str) -> None:
        """The download failed for the release's fault."""
        grab = self._grabs.pop(ref)
        key = grab.release.key
        self._block_release(grab.release, reason)
        gave_up = False
        units = {_unit(s) for s in grab.slots}
        for unit in set() if grab.replace_existing else units:
            count = self._failures.get((key, unit), 0) + 1
            self._failures[(key, unit)] = count
            gave_up = gave_up or count == FAILURE_CAP
        # Nothing is grabbed in the place of a season or movie that has given up.
        stopped = {u for (k, u), n in self._failures.items() if k == key and n >= FAILURE_CAP}
        picks = [
            r
            for r in ([] if units <= stopped else self._picks(key))
            if not stopped & {_unit(s) for s in self._slots_of(r)}
        ]
        self._emit(EventKind.FAILED, grab, retrying=bool(picks), reason=reason)
        if gave_up:
            self._emit(EventKind.GAVE_UP, grab, reason=reason)
        for release in picks:
            self._start(release, replace_existing=False)

    def block(self, key: TitleKey, release_name: str, reason: str = "") -> int:
        """A release refused for the title, as if a download of it had failed; its id."""
        return self._add_block(key, release_name, -1, release_name, "", reason)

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
        self,
        key: TitleKey,
        seasons: frozenset[int] | None = None,
        *,
        follow: bool = False,
    ) -> Added:
        meta = self._catalog.get(key)
        if meta is None:
            raise UnknownTitle(f"no title {key}")
        units = self._units(key, seasons, specials=seasons is not None)
        tracked = self._titles.get(key)
        if tracked is None:
            root = self._roots["anime" if meta.anime else key.kind]
            folder = f"{root}/{meta.name}" + (f" ({meta.year})" if key.kind == "movie" else "")
            title = Title(key, meta.name, meta.year, meta.tvdb_id, meta.anime, folder,
                          release_date=meta.release_date)  # fmt: skip
            tracked = self._titles[key] = _Tracked(title, root)
            outcome = AddOutcome.ADDED
        elif units & tracked.evicted:
            outcome = AddOutcome.EVICTED
        elif units - tracked.wanted:
            outcome = AddOutcome.WANTED_AGAIN
        else:
            outcome = AddOutcome.ALREADY_TRACKED
        tracked.wanted |= units - tracked.evicted
        if outcome is not AddOutcome.ALREADY_TRACKED:
            self._unblock_stopped(key)
        self._clear_unwanted(tracked, units - tracked.evicted)
        followed = tracked.follow
        if follow:
            tracked.evict_new = False
        if (follow or seasons is None) and not tracked.evict_new:
            tracked.follow = True
        self._ask(key)
        began = key.kind == "tv" and tracked.follow and not followed
        return Added(tracked.title, outcome, began)

    def set_wanted(
        self,
        key: TitleKey,
        wanted: bool,
        seasons: frozenset[int] | None = None,
        *,
        search: bool = True,
    ) -> None:
        tracked = self._tracked(key)
        units = self._units(key, seasons, specials=not wanted or seasons is not None)
        if seasons is None:
            tracked.follow = wanted
        if wanted:
            if seasons is None:
                tracked.evicted.clear()
                tracked.evict_new = False
            tracked.evicted -= units
            tracked.wanted |= units
            self._clear_unwanted(tracked, units)
            for unit in units:
                self._failures.pop((key, unit), None)
                tracked.searches.pop(unit, None)
            self._unblock_stopped(key)
            if search:
                self._ask(key)
        else:
            tracked.wanted -= units
            self._clear_unwanted(tracked, units)
            self._stop(key, units, UNWANTED)

    def unfollow(self, key: TitleKey) -> None:
        self._tracked(key).follow = False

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
        named = [
            t
            for t in titles
            if (tmdb_id is not None and t.key.tmdb_id == tmdb_id)
            or (tvdb_id is not None and t.tvdb_id == tvdb_id)
        ]
        held = [
            t
            for t in titles
            if path is not None and (path == t.folder or path.startswith(t.folder + "/"))
        ]
        return next((t for t in named if t in held), next(iter(held or named), None))

    def titles_for(
        self, asks: Sequence[tuple[Kind, int | None, int | None, str | None]]
    ) -> tuple[Title | None, ...]:
        return tuple(
            self.title_for(kind, tmdb_id=tmdb_id, tvdb_id=tvdb_id, path=path)
            for kind, tmdb_id, tvdb_id, path in asks
        )

    def queue(self) -> tuple[QueueItem, ...]:
        items = self._items(self._grabs)
        for key, tracked in self._titles.items():
            by_unit: dict[Unit, list[EpisodeRef]] = {}
            for slot in self._uncovered(key):
                episodes = by_unit.setdefault(_unit(slot), [])
                if slot is not None:
                    episodes.append(slot)
            for unit, episodes in by_unit.items():
                search = tracked.searches.get(unit)
                ref = f"search-{key.kind}-{key.tmdb_id}" + ("" if unit is None else f"-s{unit}")
                items.append(
                    QueueItem(
                        ref=ref,
                        key=key,
                        title=tracked.title.name,
                        status=QueueStatus.SEARCHING,
                        episodes=tuple(episodes),
                        episode_titles=self._episode_titles(key, episodes),
                        searching_since=search.since if search else None,
                        searches=search.count if search else 0,
                        last_searched_at=search.last if search else None,
                        looking=search.looking if search else False,
                        outcome=_outcome(search.outcome) if search else "",
                        all_left_out=search is not None and search.outcome == "all_left_out",
                        next_search_at=search.due if search else None,
                        sought=search.sought if search else False,
                        gave_up=self._failures.get((key, unit), 0) >= FAILURE_CAP,
                        attention=NO_ROOM if search and search.outcome == "no_space" else "",
                    )
                )
        return tuple(items)

    def searched(
        self,
        key: TitleKey,
        season: int | None = None,
        *,
        outcome: str = "none_found",
        times: int = 1,
        looking: bool = False,
        due: datetime | None = None,
        sought: bool = False,
    ) -> None:
        """A film, or a season, has been searched for *times* times; *sought* when one of them before
        the last had ended with nothing."""
        self._tracked(key).searches[season] = _Search(
            self._now, times, self._now if times else None, looking, outcome, due, sought
        )

    def _items(self, grabs: Mapping[str, _Grab]) -> list[QueueItem]:
        return [
            QueueItem(
                ref=grab.ref,
                key=grab.release.key,
                title=self._titles[grab.release.key].title.name,
                status=grab.status,
                episodes=grab.release.episodes,
                episode_titles=self._episode_titles(grab.release.key, grab.release.episodes),
                release_name=grab.release.name,
                quality=grab.release.quality,
                size_bytes=grab.release.size_bytes,
                remaining_bytes=grab.remaining,
                bytes_per_second=grab.speed,
                added_at=grab.added_at,
                replaces_existing=grab.replace_existing
                and any(s in self._titles[grab.release.key].files for s in grab.slots),
                attention=grab.attention,
                disk_away=grab.disk_away,
                asked=grab.asked,
                finishing=grab.finishing,
                unfetched=grab.unfetched,
            )
            for grab in grabs.values()
        ]

    def events(
        self,
        after: int = 0,
        *,
        kinds: Collection[EventKind] | None = None,
        since: datetime | None = None,
    ) -> tuple[Event, ...]:
        kept_since = self._now - EVENTS_KEPT
        self._events = [e for e in self._events if e.at >= kept_since]
        return tuple(
            e
            for e in self._events
            if e.seq > after
            and (kinds is None or e.kind in kinds)
            and (since is None or e.at >= since)
        )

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
                if day and start <= day <= end and self._wants(tracked, episode):
                    named = meta.titles.get(episode, "")
                    entries.append(CalendarEntry(key, name, day, episode, named))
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

    def way_in(self, root: str, kind: str) -> tuple[Way, ...] | None:
        return (Way(root),)

    def temp_room(self) -> int | None:
        return None

    def take_back(self, ref: str) -> bool:
        return False

    def taken_out(self, ref: str) -> TakenOut:
        return "gone"

    def client_known(self) -> bool:
        return True

    def wishes(self) -> tuple[tuple[Landing, tuple[DiskUse, ...]], ...]:
        return ()

    def still_to_write(self) -> Mapping[str, tuple[DiskUse, ...] | None]:
        return {
            grab.ref: (
                DiskUse(
                    self._titles[grab.release.key].title.folder,
                    grab.release.size_bytes,
                    at_once=grab.release.size_bytes,
                ),
            )
            for grab in self._grabs.values()
        }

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
            judged = replace(release, rejections=self._rejections(release))
            found.append(self._with_takes(judged, season, episode))
        return tuple(found)

    def _with_takes(self, release: Release, season: int | None, episode: int | None) -> Release:
        """*release* with the episodes choosing it takes and the files that go for them."""
        files = self._titles[release.key].files
        if release.key.kind == "movie":
            return replace(release, replaces_film=None in files)
        takes = release.episodes
        if release.season_pack:
            of = [e for e in self._slots(release.key) if e is not None]
            its = [e for e in of if season in (None, e.season) and episode in (None, e.number)]
            if episode is None and any(e not in files for e in its):
                its = []  # no copy of the stand-in's betters a file that is there
            missing = [
                e
                for e in self._missing(release.key)
                if e is not None and season in (None, e.season)
            ]
            takes = tuple(e for e in takes if e in its or e in missing)
        there = tuple(e for e in takes if e in files)
        return replace(release, takes=takes, replaces=there)

    def offers(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> Offers:
        found = self._listed(key, season, episode)
        self._looks.pop((key, season, episode), None)
        if all(u.why == "day_used" for u in self.unheard):
            posts = {(r.indexer_id, r.guid) for r in found.releases}
            self._looks[key, season, episode] = self._now, posts
        return found

    def known_offers(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> Offers | None:
        self._answering()
        at, posts = self._looks.get((key, season, episode), (None, set()))
        if at is None or self._now - at >= timedelta(minutes=10):
            return None
        listed = self._listed(key, season, episode)
        releases = tuple(r for r in listed.releases if (r.indexer_id, r.guid) in posts)
        return replace(listed, releases=releases)

    def _listed(self, key: TitleKey, season: int | None, episode: int | None) -> Offers:
        found = []
        for release in self.search_releases(key, season, episode):
            said = tuple(r for r in release.rejections if r.reason is not Reason.NO_SPACE)
            lacks = len(said) < len(release.rejections)
            covered = self._covered(key) & set(release.episodes)
            if release.season_pack and episode is None and not release.takes and not covered:
                said = (*said, Rejection(RejectionKind.PROFILE, NOTHING_NEW, Reason.NOTHING_NEW))
            if lacks and not self._comes(release):
                said = (
                    *said,
                    Rejection(RejectionKind.ROOM, "no room can be made for it", Reason.NO_ROOM),
                )
                lacks = False
            waits = lacks and all(r.reason in HOME_RULES for r in said)
            found.append(replace(release, rejections=said, waits_for_room=waits))
        return Offers(tuple(found), self.unheard)

    def _comes(self, release: Release) -> bool:
        return self._removable is None or release.size_bytes <= self._removable

    def last_choice(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> LastChoice | None:
        if key.kind == "tv" and season is None:
            raise ValueError("a show needs its season")
        chosen = [
            (release, at, ref)
            for of, release, at, ref, held in reversed(self._chosen)
            if of == (key, season) and (episode is None or episode in held)
        ]
        if not chosen:
            return None
        ends = {e.ref: e for e in self._events if e.kind in (EventKind.IMPORTED, EventKind.FAILED)}
        release, at, ref = chosen[0]
        end = ends.get(ref)
        here = any(r in ends and ends[r].kind is EventKind.IMPORTED for _, _, r in chosen)
        failed = end is not None and end.kind is EventKind.FAILED
        return LastChoice(release, at, here, end.reason if end and failed else "")

    def choose(
        self,
        key: TitleKey,
        copy_id: str,
        season: int | None = None,
        episode: int | None = None,
        *,
        by: str | None = None,
    ) -> Choice:
        self._answering()
        tracked = self._tracked(key)
        offered = next(
            (r for r in self._listed(key, season, episode).releases if r.id == copy_id), None
        )
        if offered is None:
            self._looks = {part: look for part, look in self._looks.items() if part[0] != key}
            raise SearchAgain
        if key.kind == "tv" and offered.season_pack:
            offered = replace(offered, episodes=offered.takes)
        slots = self._slots_of(offered)
        post = (offered.indexer_id, offered.guid)
        theirs = [
            g for g in self._grabs.values() if g.release.key == key and set(g.slots) & set(slots)
        ]
        for grab in theirs:
            if (grab.release.indexer_id, grab.release.guid) == post:
                return Choice(
                    offered.name, grab.ref, grab.unfetched, offered.takes, offered.replaces,
                    offered.replaces_film,
                )  # fmt: skip
        if coming := next((g for g in theirs if not g.unfetched), None):
            raise AlreadyComing(coming.release.name, coming.ref)
        if any(_unit(s) in tracked.evicted for s in slots):
            raise Evicted(f"{tracked.title.name} was evicted")
        if any(r.reason is Reason.NOTHING_NEW for r in offered.rejections):
            raise GrabRefused(NOTHING_NEW)
        judged = self._judged(offered)
        if refused := [
            r
            for r in judged.rejections
            if r.kind is not RejectionKind.ROOM and r.reason not in HOME_RULES
        ]:
            raise GrabRefused("; ".join(r.text for r in refused))
        lacks = any(r.kind is RejectionKind.ROOM for r in judged.rejections)
        if lacks and not self._comes(offered):
            raise NoRoom
        for grab in theirs:
            del self._grabs[grab.ref]
        replaces = any(s in tracked.files for s in slots)
        ref = self._start(offered, replace_existing=replaces, asked=True)
        if lacks:
            grab = self._grabs[ref]
            grab.status, grab.attention = QueueStatus.NEEDS_ATTENTION, NO_ROOM
            grab.unfetched = True
        held = tuple(e.number for e in offered.episodes)
        self._chosen.append(((key, season), offered.name, self._now, ref, held))
        return Choice(
            offered.name, ref, lacks, offered.takes, offered.replaces, offered.replaces_film
        )

    def grab(
        self,
        release: Release,
        *,
        replace_existing: bool = False,
        pressed: bool = False,
        picked: bool = False,
        waits: bool = False,
    ) -> str:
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
        judged = self._judged(offered)
        if not judged.takeable(replace_existing=replace_existing, waits=waits, picked=picked):
            raise GrabRefused("; ".join(r.text for r in judged.rejections))
        if any(s in self._covered(release.key) for s in slots):
            raise GrabRefused("a download already covers it")
        ref = self._start(offered, replace_existing=replace_existing, asked=True)
        if not judged.takeable(replace_existing=replace_existing, picked=picked):
            grab = self._grabs[ref]
            grab.status, grab.attention = QueueStatus.NEEDS_ATTENTION, NO_ROOM
            grab.unfetched = True
        return ref

    def drop_unfetched(self, reason: str) -> None:
        """What waited for room waits no more, for *reason*."""
        kind = EventKind.FAILED if reason in (NO_ROOM_CAME, NOT_FETCHED) else EventKind.CANCELLED
        for ref, grab in list(self._grabs.items()):
            if grab.unfetched:
                del self._grabs[ref]
                self._emit(kind, grab, reason=reason)

    def make_room(self, bytes_free: int | None, *, removable: int | None = None) -> None:
        """There is room for a release of so many bytes from now on, None for any; each copy that
        waited for no more is fetched. None can be made for one larger than *removable*."""
        self._room, self._removable = bytes_free, removable
        for grab in self._grabs.values():
            if grab.unfetched and (bytes_free is None or grab.release.size_bytes <= bytes_free):
                grab.status, grab.attention = QueueStatus.QUEUED, ""
                grab.unfetched = False

    def indexer_answered(
        self, indexer_id: int, reason: str | None = None, retry_after: float | None = None
    ) -> None:
        """The fake keeps no status of an indexer."""

    def indexers_changed(self) -> None:
        """The fake reads no saved indexer."""

    def client_resumed(self) -> None:
        self._client_paused = False

    def client_read_at(self) -> datetime | None:
        return None

    def delete_in_client(self, ref: str) -> None:
        """The download's job deleted by hand in the download client."""
        grab = self._download(ref)
        del self._grabs[ref]
        self._emit(EventKind.CANCELLED, grab, reason=DELETED_BY_HAND)

    def cancel(self, ref: str) -> None:
        grab = self._stoppable(ref)
        del self._grabs[ref]
        self._emit(EventKind.CANCELLED, grab, reason="cancelled")

    def retry(self, ref: str, *, fetch_next: bool = True) -> str | None:
        self._answering()
        grab = self._stoppable(ref)
        del self._grabs[ref]
        if not fetch_next:
            self._emit(EventKind.CANCELLED, grab, reason=STOPPED)
            return None
        key = grab.release.key
        self._block_release(grab.release, "tried another release")
        self._emit(EventKind.CANCELLED, grab, reason="tried again with another release")
        if grab.replace_existing:
            started = [
                self._start(r, replace_existing=True, asked=True) for r in self._replacements(grab)
            ]
        else:
            started = [self._start(r, replace_existing=False, asked=True) for r in self._picks(key)]
        self._ask(key)
        return started[0] if started else None

    def resume(self, ref: str) -> bool:
        self._answering()
        grab = self._download(ref)
        if self._client_paused:
            raise EngineUnavailable("the whole download client is paused")
        if grab.status is not QueueStatus.PAUSED:
            return False
        started = grab.remaining < grab.release.size_bytes
        grab.status = QueueStatus.DOWNLOADING if started else QueueStatus.QUEUED
        return True

    def files_of(self, key: TitleKey, season: int | None = None) -> tuple[MediaFile, ...]:
        units = self._units(key, None if season is None else frozenset({season}), specials=True)
        files = self._tracked(key).files
        return tuple(sorted((f for s, f in files.items() if _unit(s) in units), key=_path))

    def forget_files(
        self, key: TitleKey, season: int | None = None, gone: Collection[str] | None = None
    ) -> tuple[MediaFile, ...]:
        tracked = self._tracked(key)
        units = self._units(key, None if season is None else frozenset({season}), specials=True)
        slots = [
            s
            for s, f in tracked.files.items()
            if _unit(s) in units and (gone is None or f.path in gone)
        ]
        forgotten = sorted((tracked.files.pop(s) for s in slots), key=_path)
        for slot in slots:
            tracked.sources.pop(slot, None)
        tracked.evicted |= units
        tracked.wanted -= units
        self._clear_unwanted(tracked, units)
        if season is None and key.kind == "tv":
            tracked.evict_new, tracked.follow = True, False
        self._stop(key, units, "evicted")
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
        names = (
            (sorted({r.indexer for r in self._offers}) or ["Every indexer"])
            if self._trouble
            else []
        )
        problems = tuple(INDEXER_DOWN.format(name=n, why=self._trouble) for n in names)
        if not self._client_paused:
            return Health(problems)
        paused = Problem("nzbget_paused", "stop", "get", "nzbget", CLIENT_PAUSED)
        return Health((*problems, CLIENT_PAUSED), (paused,))

    def can_redownload(self, key: TitleKey, season: int | None = None) -> bool:
        self._answering()
        self._tracked(key)
        units = self._units(key, None if season is None else frozenset({season}), specials=True)
        return any(
            self._judged(r).takeable(replace_existing=True)
            and any(_unit(s) in units for s in self._slots_of(r))
            for r in self._offers_for(key)
        )

    def episodes(self, key: TitleKey, season: int | None = None) -> tuple[EpisodeState, ...]:
        if key.kind == "movie":
            raise ValueError("a movie has no episodes")
        tracked = self._tracked(key)
        units = self._units(key, None if season is None else frozenset({season}), specials=True)
        meta = self._catalog[key]
        found = []
        for episode in sorted(meta.episodes):
            if episode.season not in units:
                continue
            file = tracked.files.get(episode)
            found.append(
                EpisodeState(
                    episode=episode,
                    title=meta.titles.get(episode, ""),
                    air_date=meta.episodes[episode],
                    wanted=self._wants(tracked, episode),
                    evicted=episode.season in tracked.evicted,
                    has_file=file is not None,
                    quality="" if file is None else file.quality,
                )
            )
        return tuple(found)

    def set_episodes_wanted(
        self,
        key: TitleKey,
        episodes: frozenset[EpisodeRef],
        wanted: bool,
        *,
        search: bool = True,
        copies: bool = True,
        for_season: bool = False,
    ) -> None:
        if key.kind == "movie":
            raise ValueError("a movie has no episodes")
        tracked = self._tracked(key)
        known = self._catalog[key].episodes
        if missing := episodes - set(known):
            raise ValueError(f"no episode {sorted(missing)} of {key}")
        if not episodes:
            return
        seasons = {e.season for e in episodes}
        if not wanted:
            tracked.unwanted |= episodes
            for ref, grab in list(self._grabs.items()):
                if grab.release.key != key or not grab.stoppable:
                    continue
                if set(grab.slots) & episodes and all(
                    not self._wants(tracked, s) for s in grab.slots if s is not None
                ):
                    del self._grabs[ref]
                    self._emit(EventKind.CANCELLED, grab, reason=UNWANTED)
            return
        if seasons & tracked.evicted:
            raise Evicted(f"a season of {tracked.title.name} asked for is evicted")
        for season in seasons - tracked.wanted:
            tracked.wanted.add(season)
            tracked.unwanted |= {e for e in known if e.season == season}
        tracked.unwanted -= episodes
        if for_season:
            tracked.unwanted -= {
                e.episode for n in seasons for e in self.episodes(key, n) if e.has_file
            }
        self._unblock_stopped(key)
        if search:
            self._ask(key)

    def blocklist(self, key: TitleKey) -> tuple[BlockedRelease, ...]:
        self._tracked(key)
        entries = [b for b, _, _ in self._blocklist.values() if b.key == key]
        return tuple(sorted(entries, key=lambda b: (b.blocked_at, b.id), reverse=True))

    def unblock(self, key: TitleKey, ids: frozenset[int] | None = None) -> int:
        self._tracked(key)
        gone = [
            i
            for i, (b, _, _) in self._blocklist.items()
            if b.key == key and (ids is None or i in ids)
        ]
        for i in gone:
            del self._blocklist[i]
        return len(gone)

    def ids_of(self, key: TitleKey) -> TitleIds:
        tracked = self._tracked(key)
        episodes = (
            {e: self._row_id("episode", (key, e)) for e in sorted(self._catalog[key].episodes)}
            if key.kind == "tv"
            else {}
        )
        files = {f.path: self._row_id("file", f.path) for f in tracked.files.values()}
        return TitleIds(self._row_id("title", key), episodes, files)

    # --- Inside ------------------------------------------------------------

    def _row_id(self, kind: str, of: object) -> int:
        return self._row_ids.setdefault((kind, of), next(self._ids))

    def _wants(self, tracked: _Tracked, slot: Slot) -> bool:
        """Whether the movie or episode is wanted: its season, and the episode itself."""
        return _unit(slot) in tracked.wanted and slot not in tracked.unwanted

    def _clear_unwanted(self, tracked: _Tracked, units: Collection[Unit]) -> None:
        tracked.unwanted = {e for e in tracked.unwanted if e.season not in units}

    def _unblock_stopped(self, key: TitleKey) -> None:
        self._blocklist = {
            i: entry
            for i, entry in self._blocklist.items()
            if (entry[0].key, entry[0].reason) != (key, STOPPED)
        }

    def _block_release(self, release: Release, reason: str) -> None:
        if self._blocked(release):
            return
        self._add_block(
            release.key, release.name, release.indexer_id, release.guid, release.indexer, reason
        )

    def _blocked(self, release: Release) -> bool:
        return any(
            (b.key, i, g) == (release.key, release.indexer_id, release.guid)
            for b, i, g in self._blocklist.values()
        )

    def _add_block(
        self, key: TitleKey, name: str, indexer_id: int, guid: str, indexer: str, reason: str
    ) -> int:
        entry_id = next(self._ids)
        entry = BlockedRelease(entry_id, key, name, indexer, reason, self._now)
        self._blocklist[entry_id] = (entry, indexer_id, guid)
        return entry_id

    def _tracked(self, key: TitleKey) -> _Tracked:
        tracked = self._titles.get(key)
        if tracked is None:
            raise UnknownTitle(f"{key} is not tracked")
        return tracked

    def _download(self, ref: str) -> _Grab:
        grab = self._grabs.get(ref)
        if grab is None:
            raise UnknownDownload(f"no download {ref}")
        return grab

    def _stoppable(self, ref: str) -> _Grab:
        grab = self._download(ref)
        if not grab.stoppable:
            raise AlreadyImporting(f"{ref} is being imported")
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
            s for s in self._slots(key) if self._wants(tracked, s) and self._aired(key, s)
        ]
        missing = [s for s in wanted_aired if s not in tracked.files]
        if wanted_aired and not missing:
            status = TitleStatus.IN_LIBRARY
        elif missing and len(missing) < len(wanted_aired) and key.kind == "tv":
            status = TitleStatus.PARTIAL
        elif grabs:
            held = all(g.status is QueueStatus.NEEDS_ATTENTION for g in grabs)
            status = TitleStatus.NEEDS_ATTENTION if held else TitleStatus.DOWNLOADING
        elif tracked.wanted if key.kind == "movie" else any(s.active for s in seasons):
            status = TitleStatus.QUEUED
        elif tracked.files:
            status = TitleStatus.IN_LIBRARY
        else:
            status = TitleStatus.NOT_WANTED
        return TitleState(key, status, bool(tracked.evicted), progress, seasons, tracked.title.year)

    def _season(self, key: TitleKey, number: int) -> SeasonState:
        tracked = self._titles[key]
        episodes = {e: d for e, d in self._catalog[key].episodes.items() if e.season == number}
        aired = [e for e in episodes if self._aired(key, e)]
        wanted = number in tracked.wanted
        left = [e for e in episodes if e not in tracked.files]
        stopped = sum(e in tracked.unwanted for e in aired if e in left) if wanted else 0
        upcoming = [d for e, d in episodes.items() if d is not None and not self._aired(key, e)]
        return SeasonState(
            number=number,
            wanted=wanted,
            evicted=number in tracked.evicted,
            episodes=len(episodes),
            aired=len(aired),
            with_file=sum(e in tracked.files for e in episodes),
            missing=sum(self._wants(tracked, e) and e not in tracked.files for e in aired),
            next_airing=min(upcoming, default=None),
            stopped=stopped,
            active=wanted and not (stopped and not any(self._wants(tracked, e) for e in left)),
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
        # A bare date gives no hour, so the episode counts as aired once that day is over.
        return day is not None and day < self._now.date()

    def _missing(self, key: TitleKey) -> list[Slot]:
        """Wanted, aired and without a file."""
        tracked = self._titles[key]
        return [
            s
            for s in self._slots(key)
            if self._wants(tracked, s) and self._aired(key, s) and s not in tracked.files
        ]

    def _covered(self, key: TitleKey) -> set[Slot]:
        return {s for g in self._grabs.values() if g.release.key == key for s in g.slots}

    def _uncovered(self, key: TitleKey) -> list[Slot]:
        """Missing, and no download covers it: still searched for."""
        covered = self._covered(key)
        return [s for s in self._missing(key) if s not in covered]

    def _episode_titles(self, key: TitleKey, episodes: Iterable[EpisodeRef]) -> tuple[str, ...]:
        titles = self._catalog[key].titles
        return tuple(titles.get(e, "") for e in episodes)

    def _offers_for(self, key: TitleKey) -> list[Release]:
        return [r for r in self._offers if r.key == key]

    def _rejections(self, release: Release) -> tuple[Rejection, ...]:
        found = [*release.rejections]
        if self._blocked(release):
            found.append(
                Rejection(
                    RejectionKind.BLOCKLISTED, "a download of it failed before", Reason.BLOCKLISTED
                )
            )
        tracked = self._titles[release.key]
        overrides = tracked.title.overrides
        if release.dolby_vision and overrides.dolby_vision_allowed is False:
            found.append(
                Rejection(
                    RejectionKind.OVERRIDE, "Dolby Vision is not allowed", Reason.DOLBY_VISION
                )
            )
        name = _words(release.name)
        found.extend(
            Rejection(
                RejectionKind.OVERRIDE, f"contains the refused term {term!r}", Reason.REFUSED_WORD
            )
            for term in overrides.refused_terms
            if _words(term) in name
        )
        if self._room is not None and release.size_bytes > self._room:
            found.append(
                Rejection(RejectionKind.ROOM, "not enough free space to import it", Reason.NO_SPACE)
            )
        if all(s in tracked.files for s in self._slots_of(release)):
            found.append(
                Rejection(
                    RejectionKind.EXISTING_FILE,
                    "everything it holds has a file already",
                    Reason.NOT_AN_UPGRADE,
                )
            )
        return tuple(found)

    def _judged(self, release: Release) -> Release:
        return replace(release, rejections=self._rejections(release))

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

    def _replacements(self, grab: _Grab) -> list[Release]:
        """The best release to take the place of the files *grab* was to replace, other than
        the releases they came from."""
        key = grab.release.key
        tracked = self._titles[key]
        covered = self._covered(key)
        for release in self._offers_for(key):
            slots = set(self._slots_of(release))
            if not slots & set(grab.slots) or slots & covered:
                continue
            if any(_unit(s) in tracked.evicted for s in slots):
                continue
            if any(tracked.sources.get(s) == (release.indexer_id, release.guid) for s in slots):
                continue
            if self._judged(release).takeable(replace_existing=True):
                return [release]
        return []

    def _start(self, release: Release, *, replace_existing: bool, asked: bool = False) -> str:
        ref = f"dl-{next(self._next_ref)}"
        grab = _Grab(
            ref,
            release,
            replace_existing,
            QueueStatus.QUEUED,
            release.size_bytes,
            self._now,
            asked=asked,
        )
        self._grabs[ref] = grab
        self._emit(EventKind.GRABBED, grab)
        return ref

    def _stop(self, key: TitleKey, units: set[Unit], reason: str) -> None:
        """No longer search for *units*, and cancel their downloads not yet importing."""
        tracked = self._titles[key]
        for unit in units:
            tracked.searches.pop(unit, None)
        for ref, grab in list(self._grabs.items()):
            if grab.release.key != key or not grab.stoppable:
                continue
            if any(_unit(s) in units for s in grab.slots):
                del self._grabs[ref]
                self._emit(EventKind.CANCELLED, grab, reason=reason)

    def _import(self, grab: _Grab) -> None:
        release = grab.release
        tracked = self._titles[release.key]
        size = release.size_bytes // len(grab.slots)
        placed: list[Slot] = []
        replaced = evicted = False
        for slot in grab.slots:
            # An eviction recorded while the download ran stops its import here.
            if _unit(slot) in tracked.evicted:
                evicted = True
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
                release.name,
                grabbed=True,
                indexer=release.indexer,
            )
            self._disk.add(new.path)
            tracked.files[slot] = new
            tracked.sources[slot] = (release.indexer_id, release.guid)
            # The old file goes only once the new one is recorded in its place.
            if old is not None and old.path != new.path:
                self._disk.discard(old.path)
                replaced = True
            placed.append(slot)
        if not placed:
            reason = "evicted" if evicted else "everything it holds has a file already"
            self._emit(EventKind.CANCELLED, grab, reason=reason)
            return
        for unit in {_unit(s) for s in placed}:
            self._failures.pop((release.key, unit), None)
        missing = {_unit(s) for s in self._missing(release.key)}
        for unit in set(tracked.searches) - missing:
            del tracked.searches[unit]
        episodes = tuple(s for s in placed if s is not None)
        self._emit(EventKind.IMPORTED, grab, episodes=episodes, replaced=replaced)

    def _ask(self, key: TitleKey) -> None:
        tracked = self._titles[key]
        for slot in self._missing(key):
            # What a person asks for counts as looked for from the press on.
            tracked.searches.setdefault(_unit(slot), _Search(self._now)).looking = True
        if key not in self._pending:
            self._pending.append(key)

    def _emit(
        self,
        kind: EventKind,
        grab: _Grab,
        *,
        episodes: tuple[EpisodeRef, ...] | None = None,
        replaced: bool = False,
        retrying: bool = False,
        reason: str = "",
    ) -> None:
        release = grab.release
        self._events.append(
            Event(
                seq=next(self._next_seq),
                at=self._now,
                kind=kind,
                ref=grab.ref,
                key=release.key,
                title=self._titles[release.key].title.name,
                episodes=release.episodes if episodes is None else episodes,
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
