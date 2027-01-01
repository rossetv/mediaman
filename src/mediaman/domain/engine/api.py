"""The engine as the rest of mediaman sees it: one ``Engine`` with every operation pages, jobs
and mails need to find, fetch, track and remove titles, and the values it takes and gives.

A title is named by its kind and TMDB id (``TitleKey``); a download or a search by an opaque
``ref`` string that callers keep and hand back, never parse. Times are timezone-aware UTC.
Callers catch the errors below and no others: an implementation maps its store's own refusals
(such as ``state.GrabRefused``, raised when a grab overlaps an active one) to them.

Rules every implementation keeps, and every caller may rely on:

- Evicted media is never wanted again until a person asks for it. ``forget_files`` evicts;
  only ``set_wanted(..., True)``, called on a person's press, clears it. Adding the title again,
  ``search_now``, a grab, an import, new episodes airing, retries and upgrades all leave an
  evicted movie or season unwanted. Evicting a whole show evicts with it every season and
  episode the metadata source adds later, until a person wants the whole show again.
- An eviction stops an import. A download already being imported when its title or season is
  evicted is checked against the eviction before its file is placed or recorded, and stops
  there: nothing of it lands in the library.
- A file is never removed to make way for another before the new one is in place. With
  ``grab(..., replace_existing=True)`` the old file stays where it is while the new copy
  downloads and imports; it is removed only after the new file's import step is recorded. A
  download that fails or is cancelled leaves the old file untouched.
- A failed replacement (``grab(..., replace_existing=True)``) does not count toward the
  failure cap: a title that has its files never gives up, and never sends the "not found"
  mail, because swaps failed.
- Each download ends in exactly one imported, failed or cancelled event; stopping an active
  download, by ``cancel``, ``set_wanted(False)`` or ``forget_files``, ends it with cancelled.
- Per-title overrides (``set_overrides``) apply to every later search, grab and automatic
  pick for that title.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, Protocol

from mediaman.shared.format import seconds_to_fetch

if TYPE_CHECKING:
    from mediaman.domain.engine.problems import Problem
    from mediaman.domain.eviction.across import Lines

Kind = Literal["movie", "tv"]

#: ``events`` gives at least the events of this long before now; older ones are dropped.
EVENTS_KEPT = timedelta(days=30)
#: The problem ``health`` names for an indexer left alone after failing, given its name and
#: why it failed.
INDEXER_DOWN = "{name} can’t be used for now: {why}. It is tried again later."
#: How a health line ends that needs nobody: what it says passes by itself.
GOES_ON = "It goes on by itself after midnight UTC."
#: The health line of an indexer at a daily limit, of ``{what}``: searches or downloads.
DAILY_LIMIT = "{name} has used up its daily limit of {what}. " + GOES_ON
#: The health line of the library folders, ``{folders}``, whose upgrades have stopped for want of
#: room, and how it ends: it needs nobody either.
ROOM_GOES_ON = (
    "What is missing is still fetched, and better copies go on by themselves once there is room."
)
UPGRADES_WAIT = (
    "Better copies for {folders} wait: a disk they go through has no more free than mediaman"
    " keeps free. " + ROOM_GOES_ON
)
NOT_REMOVED = (
    "{title} was stopped to make room for something wanted, but the download client still has it,"
    " and its files still take up space. Remove it in the download client to get that space back."
)
#: What a download's ``attention`` says while it is held for want of room on its library disk;
#: the engine imports it once there is room.
NO_ROOM = "The library disk is full"
#: What the ``attention`` of a season still searched for says when all that was found of it are packs
#: left out for their videos' names.
UNNAMED_PACKS = "Only packs whose videos’ names don’t say their episodes were found"
#: The reason of a ``CANCELLED`` event of a download stopped as its title, or what it was for of
#: it, is no longer wanted.
UNWANTED = "no longer wanted"
#: The same of a download a person dropped with nothing fetched in its place; also why a release
#: so dropped is blocklisted, until a person wants the title again.
STOPPED = "stopped by request"
#: The same of a copy that waited for room, as another came in place of the file it was for.
ANOTHER_COPY = "another copy took its place"
#: The reason of a ``FAILED`` event of a copy that waited for room as long as one does.
NO_ROOM_CAME = "no room for it came in time"
#: The same of one there was room for, that could still not be fetched in that time.
NOT_FETCHED = "it could not be fetched in time"
#: The same of a download deleted by hand in the download client.
DELETED_BY_HAND = "the download was deleted in the download client"
#: The problem ``health`` names while the whole download client is paused.
#: What went wrong when an indexer was last asked. ``silent`` is no answer or a server error,
#: ``fault`` anything else.
IndexerFailure = Literal["key", "name", "refused", "path", "silent", "limited", "fault"]
CLIENT_PAUSED = (
    "The download client is paused, so nothing downloads. Resume downloads in the download client."
)
#: The problem ``health`` names while the download client does not answer.
CLIENT_NOT_ANSWERING = (
    "The download client is not answering, so nothing downloads or imports. Check that it is"
    " running and its address and login are right."
)


class EngineError(Exception):
    """Base of every error the engine raises on purpose."""


class UnknownTitle(EngineError, LookupError):
    """The title is not tracked, or for ``add_title``, not known to the metadata source."""


class HeldUnder(EngineError):
    """``add_title``, of a show: it is tracked already, under TMDB's other listing of it,
    *tmdb_id*. Nothing was added: ask again under that one."""

    def __init__(self, tmdb_id: int) -> None:
        super().__init__(f"the show is tracked already, as tmdb {tmdb_id}")
        self.tmdb_id = tmdb_id


class EngineUnavailable(EngineError):
    """No indexer or download client answered, so the engine cannot tell. Never read this as
    "no": a caller deciding whether something can be fetched again must treat it as unknown."""


class DailyLimitUsed(EngineUnavailable):
    """A search a person asked for was not made: every indexer is at a daily limit."""

    def __init__(self) -> None:
        super().__init__("Every indexer has used up its daily limit. Try again after midnight UTC.")


class PickNotServed(EngineUnavailable):
    """The indexer did not hand over the release a person waits for. The message says why in words
    for them."""


class TooManyGone(EngineUnavailable):
    """A release was not asked for: so many of the title's were just gone from its indexers."""


class ReleaseGone(EngineError):
    """The release is not, or no longer, offered by any indexer: search again."""


class Evicted(EngineError):
    """Part of what the grab covers was evicted. Only a person's ``set_wanted(..., True)``
    makes it wanted again."""


class GrabRefused(EngineError):
    """The grab is not taken: the release is rejected for this title (with
    ``replace_existing``, for more than the file already there), or a download already covers
    it. The message says which."""


class NamesNoEpisode(GrabRefused):
    """The release is a pack whose videos' names say nothing of their episodes, so it is not
    downloaded again, or at all. The message says so in words for a person."""


class AlreadyComing(GrabRefused):
    """Another copy of what was chosen is downloading: *release*, listed as *ref*."""

    def __init__(self, release: str, ref: str) -> None:
        super().__init__("Another copy of it is downloading. Stop that one first.")
        self.release, self.ref = release, ref


class NoRoom(GrabRefused):
    """There is no room for the chosen copy, and none can be made."""

    def __init__(self) -> None:
        super().__init__(
            "mediaman can’t make room for it: nothing may be removed, or not enough can be."
        )


class ChoiceWaits(GrabRefused):
    """A copy was chosen by hand for it and waits for room, so no other is taken."""


class SearchAgain(EngineError):
    """The id stands for no copy of what was asked that the engine still holds."""

    def __init__(self) -> None:
        super().__init__("That copy is not in the last search for this. Search again.")


class UnknownDownload(EngineError, LookupError):
    """No download has this ref: it was imported, cancelled or failed, or the ref is a search's."""


class AlreadyImporting(EngineError):
    """The download is being imported and can no longer be stopped; it lands unless an
    eviction stops it."""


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

    #: The profile to use in place of the library's; None keeps the library's.
    quality_profile_id: int | None = None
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
    #: The title's own folder, where its files are imported unless they are sent elsewhere.
    folder: str
    overrides: Overrides = Overrides()
    #: Of a movie, the day it can be had at home (the cinema date when no other is known);
    #: None when unknown, and of a show.
    release_date: date | None = None
    #: The Plex library it is in; None when that is not known.
    library_id: str | None = None
    #: The other folders that have files of it, on other disks.
    elsewhere: tuple[str, ...] = ()

    @property
    def folders(self) -> tuple[str, ...]:
        """Every folder that has files of it, its own first."""
        return tuple(folder for folder in (self.folder, *self.elsewhere) if folder)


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


class AddOutcome(StrEnum):
    #: It was not tracked; it is now, and wanted.
    ADDED = "added"
    #: It was tracked, and something asked for that was not wanted now is.
    WANTED_AGAIN = "wanted_again"
    #: It was tracked with everything asked for already wanted: nothing changed.
    ALREADY_TRACKED = "already_tracked"
    #: Some or all of what was asked for is evicted and stays unwanted until a person's
    #: ``set_wanted(..., True)``; anything else asked for is wanted.
    EVICTED = "evicted"


@dataclass(frozen=True)
class Added:
    title: Title
    outcome: AddOutcome
    #: This add is what has the seasons the metadata source adds later wanted.
    began_following: bool = False


@dataclass(frozen=True)
class SeasonState:
    number: int
    #: As it is set: the season, and its show, are switched on.
    wanted: bool
    evicted: bool
    episodes: int
    aired: int
    with_file: int
    #: Aired, wanted and without a file.
    missing: int
    next_airing: date | None
    #: Of a wanted season: aired episodes without a file that were stopped.
    stopped: int
    #: Wanted, and not given up: False where episodes were stopped and no other is to be had,
    #: now or later. What is told of a season being on its way goes by this.
    active: bool
    #: Not counted above: aired a while ago, without a file, and no longer listed by the source.
    unlisted: int = 0
    #: Those of them that are searched for all the same.
    sought: int = 0
    #: Of ``with_file``: those whose file is on a disk that is away.
    away: int = 0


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
    #: The title's year, None where its source gives none.
    year: int | None = None
    #: A file of it, the movie's or an episode's, is on a disk that is away.
    away: bool = False


class QueueStatus(StrEnum):
    #: Wanted and searched for; no release taken yet.
    SEARCHING = "searching"
    #: Handed to the download client, waiting its turn.
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    #: Paused in the download client by itself; ``resume`` goes on with it.
    PAUSED = "paused"
    #: Downloaded; being moved into the library.
    IMPORTING = "importing"
    NEEDS_ATTENTION = "needs_attention"


@dataclass(frozen=True)
class Asks:
    """A library folder mediaman could not write to when it was chosen."""

    #: What it holds, as said of it: "films", "TV" or "anime".
    folder: str
    #: The page of Settings where it is chosen again.
    page: str


@dataclass(frozen=True)
class QueueItem:
    """A download, or what is still searched for of one movie or one season: each season of a
    show is searched for, and listed, on its own."""

    ref: str
    key: TitleKey
    title: str
    status: QueueStatus
    #: What it is for; empty for a movie.
    episodes: tuple[EpisodeRef, ...] = ()
    #: Each episode's title, in the order of ``episodes``; "" where the source has none.
    episode_titles: tuple[str, ...] = ()
    #: The release's name and quality; empty while searching.
    release_name: str = ""
    quality: str = ""
    size_bytes: int = 0
    remaining_bytes: int = 0
    #: How fast it downloads now; 0 when it is not downloading.
    bytes_per_second: int = 0
    #: When the download was taken; None while searching.
    added_at: datetime | None = None
    #: The new file will take the place of one the title has.
    replaces_existing: bool = False
    #: What is wrong, in plain words, when it needs attention; while searching, ``NO_ROOM`` when
    #: the last search found a release the disk has no room for, ``UNNAMED_PACKS`` when what was
    #: found is left out for that.
    attention: str = ""
    #: Held only while a disk is away: it goes on by itself once that is back.
    disk_away: bool = False
    #: Set where mediaman could not write to its library's folder when it was chosen.
    asks: Asks | None = None
    #: While searching: since when, how many searches found nothing, and the last one.
    searching_since: datetime | None = None
    searches: int = 0
    last_searched_at: datetime | None = None
    #: A person asked for this very download.
    asked: bool = False
    #: While searching: a search waits or runs now; how the last one ended, in the engine's
    #: words ("" where none has since the last download, "another" while a person's other copy
    #: is looked for); when the next is due; and whether it has been given up on, and is looked
    #: for rarely. ``sought``: a search has really ended with nothing since the last download, not
    #: only been put off, however the last one ended.
    looking: bool = False
    outcome: str = ""
    sought: bool = False
    next_search_at: datetime | None = None
    gave_up: bool = False
    #: Shown as importing, but it is the download client that still repairs or unpacks it.
    finishing: bool = False
    #: While importing: which step it is at (``queued``, ``checking``, ``repairing``,
    #: ``unpacking``, ``finishing`` or ``adding``), and how far in percent; "" and None where not
    #: known.
    step: str = ""
    step_percent: int | None = None
    #: Shown as importing, but it waits, as for someone to stop watching what it replaces.
    waits: bool = False
    #: A copy a person chose that is not fetched yet: it is once there is room for it.
    unfetched: bool = False
    #: Of an unfetched one: no title goes for it, as it would replace a file marked for
    #: replacement and nobody picked it.
    costs_none: bool = False
    #: While searching: all the last search found is of release groups left out, as too many of
    #: their downloads never arrived. ``outcome`` says "none_taken" of it.
    all_left_out: bool = False

    @property
    def stoppable(self) -> bool:
        """Whether it can still be stopped: only once it is being imported it cannot."""
        return self.status is not QueueStatus.IMPORTING or self.finishing or self.waits

    @property
    def progress(self) -> int:
        """Percent downloaded."""
        if self.size_bytes <= 0:
            return 0
        done = self.size_bytes - min(max(self.remaining_bytes, 0), self.size_bytes)
        return done * 100 // self.size_bytes

    @property
    def seconds_left(self) -> int | None:
        """Time left at the speed it downloads now; None when it is not downloading."""
        if self.status is not QueueStatus.DOWNLOADING:
            return None
        return seconds_to_fetch(self.remaining_bytes, self.bytes_per_second)


class EventKind(StrEnum):
    GRABBED = "grabbed"
    IMPORTED = "imported"
    FAILED = "failed"
    #: The retry cap was reached: the engine stops looking often, and the requester is told.
    GAVE_UP = "gave_up"
    #: The download stopped before it was imported: cancelled, retried, no longer wanted, or
    #: evicted (an eviction stops an import too).
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Event:
    """Something that happened to one download. Each download ends in exactly one
    ``IMPORTED``, ``FAILED`` or ``CANCELLED`` event."""

    #: Increases with every event, across restarts, and is never reused; hand the last one
    #: seen to ``events`` to read on.
    seq: int
    at: datetime
    kind: EventKind
    #: The download's, as ``grab`` returned it and ``queue`` lists it.
    ref: str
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
    #: The episode's name; "" for a movie or where the source has none.
    episode_title: str = ""


@dataclass(frozen=True)
class Landing:
    """A download that will put ``bytes`` into ``folder`` when it is imported."""

    ref: str
    key: TitleKey
    title: str
    folder: str
    bytes: int
    #: A better copy of files there that nobody asked for, or one that may be another title's: no
    #: title goes for its room.
    unasked: bool = False


@dataclass(frozen=True)
class OldFile:
    """A file a download's import deletes once what it brings is in place."""

    path: str
    #: What it takes up on disk.
    bytes: int
    #: Why it may stay, or give no space back; "" where it goes.
    doubt: str = ""


#: What became of a stopped download's files: the client has yet to remove them, has, or answers
#: and does not.
TakenOut = Literal["not yet", "gone", "refused"]


@dataclass(frozen=True)
class DiskUse:
    """What a download still does to one disk, measured from its files."""

    #: A library root on the disk.
    folder: str
    #: The bytes it has still to write there.
    left: int
    #: The bytes of it there now that go by themselves, as it is unpacked, moved or copied on.
    leaving: int = 0
    #: What must be free at once for it to be written: more than ``left`` where a copy needs room
    #: to spare, less where something of it goes first.
    at_once: int = 0
    #: None of it stays there: the title's library is on another disk.
    passing: bool = False
    #: Some of what it has written cannot be seen, and is taken to be there already.
    guessed: bool = False
    #: Not begun: nothing of it is there until its turn comes, after those before it.
    waits: bool = False
    #: All of it is downloaded: it is being unpacked, or imported.
    fetched: bool = False
    #: Of the disk of its library: the files it replaces, there until all of it is.
    replaces: tuple[OldFile, ...] = ()


@dataclass(frozen=True)
class Way:
    """A disk a new download goes through, and what must be free there at once for one."""

    #: A library root on the disk, or with *apart* another folder there.
    folder: str
    #: How many times its size lies there at once: twice where its archives lie beside what is
    #: unpacked from them, or a finished download beside its copy.
    times: int = 1
    #: What a copy needs to spare.
    margin: int = 0
    #: None of it stays there: the title's library is on another disk.
    passing: bool = False
    #: Nobody tells whether the download client writes there.
    unsure: bool = False
    #: No library is on it.
    apart: bool = False


class RejectionKind(StrEnum):
    #: Only about the file the title already has (it is as good, or no upgrade is wanted): the
    #: release itself is fine, and a grab with ``replace_existing`` takes it.
    EXISTING_FILE = "existing_file"
    #: A download of it failed before.
    BLOCKLISTED = "blocklisted"
    #: The title's overrides refuse it: a refused term, or Dolby Vision.
    OVERRIDE = "override"
    #: A person's pick takes it: others of its release group, or for its season, were another
    #: title's, or its language or size is not what a copy of this title should have.
    GROUP = "group"
    #: The quality profile does not take it, or nothing would, whatever the profile.
    PROFILE = "profile"
    #: There is no room for it now.
    ROOM = "room"


class Reason(StrEnum):
    """Why a release is not taken: a stable code for each reason, finer than ``RejectionKind``."""

    UNPARSED = "unparsed"
    WRONG_TITLE = "wrong_title"
    NO_EPISODE = "no_episode"
    WRONG_SEASON = "wrong_season"
    PICTURE = "picture"
    UNKNOWN_PICTURE = "unknown_picture"
    CINEMA_RECORDING = "cinema_recording"
    RAW_DISC = "raw_disc"
    DOLBY_VISION = "dolby_vision"
    REFUSED_WORD = "refused_word"
    LANGUAGE = "language"
    #: Too large; one too small is ``TOO_SMALL``.
    SIZE = "size"
    TOO_SMALL = "too_small"
    SUBTITLE_PACK = "subtitle_pack"
    HARDCODED_SUBTITLES = "hardcoded_subtitles"
    THREE_D = "three_d"
    UPSCALED = "upscaled"
    PASSWORD = "password"
    PROGRAM = "program"
    EXTRAS = "extras"
    PART_SEASON = "part_season"
    SAMPLE = "sample"
    MULTI_SEASON = "multi_season"
    NOT_AIRED = "not_aired"
    #: A disc or streaming name long before the film is out at home.
    BEFORE_HOME = "before_home"
    #: Posted before the episode aired.
    BEFORE_AIRED = "before_aired"
    EVICTED = "evicted"
    NOT_WANTED = "not_wanted"
    QUEUED = "queued"
    CHOICE_WAITS = "choice_waits"
    #: These six are about the file already there (``kind`` EXISTING_FILE).
    NOT_AN_UPGRADE = "not_an_upgrade"
    SAME_RELEASE = "same_release"
    COPY_STOPPED = "copy_stopped"
    LESSER_COPY = "lesser_copy"
    MAY_BE_ANOTHER = "may_be_another"
    PASSED_OVER = "passed_over"
    #: Too many others of its release group were another title's.
    GROUP_DOUBT = "group_doubt"
    BLOCKLISTED = "failed_before"
    #: Only under another name, or for when it was posted, is it taken for one that failed.
    REPOST = "repost"
    #: Named as a download that was another title's, or posted before too many such came.
    LIKE_A_WRONG_ONE = "like_a_wrong_one"
    #: Too many downloads of its release group never arrived.
    DEAD_GROUP = "dead_group"
    NO_SPACE = "no_space"
    #: There is too little room that no title would go for, and none is to go for it.
    NO_SPARE_ROOM = "no_spare_room"
    #: Of a copy on offer to be chosen: there is no room for it, and none can be made.
    NO_ROOM = "no_room"
    #: Of one in ``offers``: choosing it would fetch nothing.
    NOTHING_NEW = "nothing_new"


#: Why a pack that would fetch nothing is refused.
NOTHING_NEW = "it holds nothing that is missing, and is no better than what is here"


#: The home's own rules: a copy a person chooses by hand is taken though these refuse it. Every
#: reason not listed here refuses that one too.
HOME_RULES = frozenset(
    {
        Reason.PICTURE,
        Reason.UNKNOWN_PICTURE,
        Reason.CINEMA_RECORDING,
        Reason.DOLBY_VISION,
        Reason.REFUSED_WORD,
        Reason.LANGUAGE,
        Reason.SIZE,
        Reason.TOO_SMALL,
        Reason.UPSCALED,
        Reason.NOT_WANTED,
        Reason.NOT_AN_UPGRADE,
        Reason.SAME_RELEASE,
        Reason.COPY_STOPPED,
        Reason.LESSER_COPY,
        Reason.MAY_BE_ANOTHER,
        Reason.PASSED_OVER,
        Reason.GROUP_DOUBT,
        Reason.DEAD_GROUP,
        Reason.REPOST,
        Reason.LIKE_A_WRONG_ONE,
        Reason.BEFORE_HOME,
        Reason.BEFORE_AIRED,
    }
)


#: Each reason in a few words, for a button that counts the copies it refuses.
_SHORT = {
    Reason.UNPARSED: "Unreadable name",
    Reason.WRONG_TITLE: "Another title",
    Reason.NO_EPISODE: "No episode",
    Reason.WRONG_SEASON: "Another season",
    Reason.PICTURE: "Quality",
    Reason.UNKNOWN_PICTURE: "Unknown quality",
    Reason.CINEMA_RECORDING: "Cinema recording",
    Reason.RAW_DISC: "Raw disc",
    Reason.DOLBY_VISION: "Dolby Vision",
    Reason.REFUSED_WORD: "Refused word",
    Reason.LANGUAGE: "Wrong language",
    Reason.SIZE: "Too large",
    Reason.TOO_SMALL: "Too small",
    Reason.SUBTITLE_PACK: "Subtitles only",
    Reason.HARDCODED_SUBTITLES: "Burnt-in subtitles",
    Reason.THREE_D: "3D copy",
    Reason.UPSCALED: "Upscaled picture",
    Reason.PASSWORD: "Needs password",
    Reason.PROGRAM: "A program",
    Reason.EXTRAS: "Extras only",
    Reason.PART_SEASON: "Part season",
    Reason.SAMPLE: "Only a sample",
    Reason.MULTI_SEASON: "Several seasons",
    Reason.NOT_AIRED: "Not aired yet",
    Reason.BEFORE_HOME: "Not out yet",
    Reason.BEFORE_AIRED: "Posted too early",
    Reason.EVICTED: "Removed on purpose",
    Reason.NOT_WANTED: "Not looked for",
    Reason.QUEUED: "Already coming",
    Reason.CHOICE_WAITS: "Another chosen",
    Reason.NOT_AN_UPGRADE: "No better",
    Reason.SAME_RELEASE: "Same copy",
    Reason.COPY_STOPPED: "Copy stopped",
    Reason.LESSER_COPY: "Lesser copy",
    Reason.MAY_BE_ANOTHER: "Maybe another title",
    Reason.PASSED_OVER: "Passed over",
    Reason.GROUP_DOUBT: "Doubtful group",
    Reason.BLOCKLISTED: "Failed before",
    Reason.DEAD_GROUP: "Failing group",
    Reason.REPOST: "Posted again",
    Reason.LIKE_A_WRONG_ONE: "Suspect copy",
    Reason.NO_SPACE: "No room",
    Reason.NO_SPARE_ROOM: "No spare room",
    Reason.NO_ROOM: "No room",
    Reason.NOTHING_NEW: "Nothing new",
}


#: How the History line of a copy chosen by hand ends: the ref of its download and, of a show,
#: the numbers of the episodes the choice takes.
CHOICE_TAG = re.compile(r" \[ref:(?P<ref>[^\]\s]+)(?: e:(?P<episodes>[\d,]+))?\]$")


@dataclass(frozen=True)
class LastChoice:
    """The copy chosen by hand last, of a film or a season."""

    release: str
    at: datetime
    #: A file there now, of what was asked, came from a copy chosen by hand.
    here: bool
    #: Why that last copy could not be had; "" while it comes or waits, and once it is in.
    no_good: str = ""


@dataclass(frozen=True)
class Rejection:
    kind: RejectionKind
    #: In plain words, for a person; it may quote words from outside, so it is never HTML.
    text: str
    reason: Reason | None = None
    #: Words of this home's in place of the reason's own ``short``.
    own_short: str = ""

    @property
    def short(self) -> str:
        return self.own_short or (_SHORT[self.reason] if self.reason else "")


def copy_id(indexer_id: int, guid: str) -> str:
    """``Release.id``."""
    return hashlib.sha256(f"{indexer_id} {guid}".encode()).hexdigest()[:16]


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
    rejections: tuple[Rejection, ...] = ()
    #: The indexer did not say when it was posted: ``age_days`` is 0 then.
    age_unknown: bool = False
    #: Of one in ``offers``: chosen, it comes once older titles were removed to make room.
    waits_for_room: bool = False
    #: Of a copy on offer to be chosen: the episodes of a show that choosing it would fetch, and
    #: those of them with a file here that would go; of a film, whether its file would.
    takes: tuple[EpisodeRef, ...] = ()
    replaces: tuple[EpisodeRef, ...] = ()
    replaces_film: bool = False

    @property
    def id(self) -> str:
        """Stands for this post in every search; its guid, often a web address, stays inside."""
        return copy_id(self.indexer_id, self.guid)

    @property
    def can_choose(self) -> bool:
        """Whether only the home's own rules keep it from being taken."""
        return all(r.reason in HOME_RULES for r in self.rejections)

    def takeable(
        self, *, replace_existing: bool = False, waits: bool = False, picked: bool = False
    ) -> bool:
        """Whether ``grab`` takes it: with no rejection, or with ``replace_existing`` and
        rejections only about the file already there; with *waits*, want of room is none, and
        with *picked*, as a person chose it, nor is that others like it were another title's."""
        passes = {
            *([RejectionKind.EXISTING_FILE] if replace_existing else []),
            *([RejectionKind.ROOM] if waits else []),
            *([RejectionKind.GROUP] if picked else []),
        }
        return all(r.kind in passes for r in self.rejections)


@dataclass(frozen=True)
class Unheard:
    """An indexer a look for copies has no full answer from."""

    name: str
    #: ``no_answer``, or ``day_used`` where it is at a daily limit.
    why: Literal["no_answer", "day_used"]


@dataclass(frozen=True)
class Offers:
    """What is on offer for what was asked: what would be taken first, best first, then the rest,
    each with every rejection."""

    releases: tuple[Release, ...] = ()
    unheard: tuple[Unheard, ...] = ()


@dataclass(frozen=True)
class Choice:
    """A copy chosen by hand that is on its way."""

    release: str
    #: What ``queue`` calls it.
    ref: str
    waits_for_room: bool = False
    #: As ``Release`` has them, of what is on its way.
    takes: tuple[EpisodeRef, ...] = ()
    replaces: tuple[EpisodeRef, ...] = ()
    replaces_film: bool = False


@dataclass(frozen=True)
class MediaFile:
    path: str
    size_bytes: int
    quality: str
    imported_at: datetime
    #: Empty for a movie.
    episodes: tuple[EpisodeRef, ...] = ()
    #: The release it was imported from; empty where that is not known, as of a file taken
    #: over from before the engine.
    release_name: str = ""
    #: The engine downloaded it, so ``imported_at`` is the day it arrived and not the day it was
    #: taken over.
    grabbed: bool = False
    #: The indexer it was downloaded from; "" when it was not, or the indexer is gone.
    indexer: str = ""


@dataclass(frozen=True)
class EpisodeState:
    episode: EpisodeRef
    title: str
    air_date: date | None
    #: Searched for when missing: the show, its season and the episode are wanted and the
    #: season is not evicted.
    wanted: bool
    #: Its season is evicted.
    evicted: bool
    has_file: bool
    #: Of the file; "" without one.
    quality: str = ""


@dataclass(frozen=True)
class TitleIds:
    """The engine's own row ids, as kept in title_swaps and
    language_copies (arr_id, episode_id, episode_ids, old_file_id). For those rows alone;
    never parse elsewhere."""

    title: int
    episodes: Mapping[EpisodeRef, int] = field(default_factory=dict)
    #: By path, the title's files.
    files: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Health:
    #: Each in plain words, for an admin; empty when all is well.
    problems: tuple[str, ...] = ()
    #: Those of ``problems.judge``, each with its code; no other line has one.
    found: tuple[Problem, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.problems


class Engine(Protocol):
    """A method given a title raises ``UnknownTitle`` when it is not tracked (``add_title``:
    not known, and ``HeldUnder`` for the other listing of a show held), and ``ValueError`` for
    seasons given for a movie or a season the title does
    not have. ``seasons=None`` means the whole title."""

    def add_title(
        self,
        key: TitleKey,
        seasons: frozenset[int] | None = None,
        *,
        follow: bool = False,
    ) -> Added:
        """Track a title a person asked for, want it, and start searching for it at once.

        An anime goes to the anime library, or where none is set up to the TV one.
        For a show, ``None`` wants every season but Specials, and each season the metadata
        source adds later. Idempotent: adding a tracked title wants the seasons asked for,
        except evicted ones, and gives the same title; the outcome says which case it was.
        *follow*, with *seasons*: a person asked for the whole show and these are the seasons
        they may have, so those the source adds later are wanted too, after a whole-show
        eviction as well.
        """
        ...

    def set_wanted(
        self,
        key: TitleKey,
        wanted: bool,
        seasons: frozenset[int] | None = None,
        *,
        search: bool = True,
    ) -> None:
        """Want it again or stop wanting it.

        ``True`` is a person redownloading: it is the one call that clears an eviction, it
        forgets past failed searches, and it starts searching at once. Call it only on a
        person's press. Only ``seasons=None`` clears a whole-show eviction, so seasons added
        later are wanted again; given seasons, it clears theirs alone. It also lifts what a
        ``retry`` without ``fetch_next`` stopped. ``search=False`` leaves the searching to the
        caller. ``False`` stops searching and upgrading and cancels its downloads not yet
        importing; files stay and nothing is evicted.
        """
        ...

    def unfollow(self, key: TitleKey) -> None:
        """Stop wanting the seasons the metadata source adds later to a show; what is wanted
        of the seasons it has stays."""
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
        """The tracked title a library item is: one whose folder holds *path* first (of two
        titles in one folder, the one with an id given), else the one with the id. None when
        none is."""
        ...

    def titles_for(
        self, asks: Sequence[tuple[Kind, int | None, int | None, str | None]]
    ) -> tuple[Title | None, ...]:
        """``title_for`` of each (kind, tmdb_id, tvdb_id, path), in the order asked."""
        ...

    def queue(self) -> tuple[QueueItem, ...]:
        """Every download not yet imported, and every wanted title still being searched for."""
        ...

    def events(
        self,
        after: int = 0,
        *,
        kinds: Collection[EventKind] | None = None,
        since: datetime | None = None,
    ) -> tuple[Event, ...]:
        """Kept events (see ``EVENTS_KEPT``) with a ``seq`` above *after*, oldest first; of
        *kinds* alone and from *since* on, when given. ``after=0`` gives every kept event,
        not every event since the start."""
        ...

    def calendar(self, start: date, end: date) -> tuple[CalendarEntry, ...]:
        """Wanted episodes airing, and wanted movies released, from *start* to *end*
        inclusive, by date; those with their file too."""
        ...

    def landing_by_disk(self) -> Mapping[str, tuple[Landing, ...]]:
        """By root folder, the downloads that will land there once imported, each with its
        whole size: ``still_to_write`` says how much of it is to come."""
        ...

    def still_to_write(self) -> Mapping[str, tuple[DiskUse, ...] | None]:
        """By ref, what each download still does to each disk, measured now from its files;
        None where that cannot be told, and nothing where it has nothing to do. One not in it is
        changing just now. What is written meanwhile is taken off ``left`` already, so read a disk's free
        space before this; what goes meanwhile is off ``leaving``, so for that read it after."""
        ...

    def way_in(self, root: str, kind: str) -> tuple[Way, ...] | None:
        """Each disk a new download for the library folder *root* goes through, that of *root*
        first, but the one ``temp_room`` tells of; *kind* is the title's: movie, tv or anime.
        None where it cannot be told."""
        ...

    def temp_room(self) -> int | None:
        """What a new download may still take on the disk downloads are written to before they
        are finished elsewhere, when it is none of the library's; None where that is not known,
        0 where the disk does not answer."""
        ...

    def take_back(self, ref: str) -> bool:
        """Stop a better copy nobody asked for that is not downloaded yet, so that its room is
        there for something wanted; False when it is past that."""
        ...

    def taken_out(self, ref: str) -> TakenOut:
        """Whether the download client has removed the files of the stopped download *ref*."""
        ...

    def client_known(self) -> bool:
        """Whether the download client answers and has dealt with every download stopped before,
        or none is set up."""
        ...

    def wishes(self, lines: Lines | None = None) -> tuple[tuple[Landing, tuple[DiskUse, ...]], ...]:
        """The releases found for what is wanted that wait to be fetched for want of room
        alone, each with what must be free on each library disk before it is. The disk of several
        that room is to be made on goes by *lines*, the disks' own, read now unless given."""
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

    def offers(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> Offers:
        """What ``search_releases`` finds, for a person to choose from, with the indexers not
        heard. A copy that only lacks room ``waits_for_room``, or where none can be made is
        refused for ``Reason.NO_ROOM``. Raises ``EngineUnavailable``."""
        ...

    def known_offers(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> Offers | None:
        """What the last ``offers`` for the same found, judged anew as things stand now, without
        asking the indexers; None when it has to be asked: that was some minutes ago, a copy it
        listed was gone, or an indexer that may still answer had not been heard."""
        ...

    def choose(
        self,
        key: TitleKey,
        copy_id: str,
        season: int | None = None,
        episode: int | None = None,
        *,
        by: str | None = None,
    ) -> Choice:
        """Fetch the copy of ``offers`` whose ``Release.id`` is *copy_id*, over the home's own
        rules (``HOME_RULES``), for the season or episode given. One already coming is told as
        it is. Of a season pack it takes the episode or season asked for and the season's other
        missing episodes. Where only room is wanting it waits for it.

        Raises ``SearchAgain``, ``ReleaseGone``, ``AlreadyComing``, ``NoRoom``, ``Evicted``,
        ``GrabRefused`` (the rules that bend for nobody) and ``EngineUnavailable``; nothing is
        asked for then."""
        ...

    def grab(
        self,
        release: Release,
        *,
        replace_existing: bool = False,
        pressed: bool = False,
        picked: bool = False,
        waits: bool = False,
    ) -> str:
        """Fetch *release* and return the download's ref. With *waits*, one that only want of
        room keeps out is taken too: room is made for it by the usual rules, or is waited for, and
        it is listed as held for room and fetched under that ref once there is some.

        Pass ``replace_existing=True`` when the title or season already has files, an upgrade
        release with no rejection included: without it the download lands nothing.

        Without ``replace_existing`` the download fills only episodes, or a movie, with no
        file, and a release with any rejection is refused; with it, its file takes the place
        of the one there (see the rules above), and a release whose rejections are all
        ``EXISTING_FILE`` is taken. Raises ``ReleaseGone``, ``Evicted``, ``GrabRefused`` and
        ``EngineUnavailable``.

        *pressed* says a person waits for this copy: it is asked for even when so many of the
        title's releases were just gone that no other would be, and though its indexer is resting
        after a failure. Raises ``PickNotServed`` when the indexer does not hand it over. *picked*
        says the same, and that they chose this very release by hand, so that it is the title's:
        any other takes the place of a file only where its name and length show it to be this
        title's and not another's of the name, and is refused, or left for a person once down,
        where in doubt.
        """
        ...

    def cancel(self, ref: str) -> None:
        """Stop this download. What it was for stays wanted, and its release may be fetched
        again by a later search. To stop for good, use ``set_wanted(False)``. Raises ``UnknownDownload`` and ``AlreadyImporting``."""
        ...

    def retry(self, ref: str, *, fetch_next: bool = True) -> None:
        """Stop this download, blocklist its release and fetch the next one the engine would
        take for the same episodes or movie, as a replacement where the download was one;
        without *fetch_next* nothing is fetched in its place, its release is blocked only where
        it proved bad, and no search of the engine's own takes the place of the files it was to
        replace until a person wants them again.
        Not counted as a failed download. The next one may be fetched in the background. Raises
        ``UnknownDownload``, ``AlreadyImporting`` and ``EngineUnavailable``."""
        ...

    def resume(self, ref: str) -> bool:
        """Go on with a download paused in the download client; False when it was not paused. The
        client is told soon after: one that does not take it has it listed as paused again.
        When the whole client is paused, items keep their own status (not ``PAUSED``),
        ``health`` names the client pause (``CLIENT_PAUSED``) and this raises
        ``EngineUnavailable``, so it never reports success while nothing moves. Raises
        ``UnknownDownload`` and ``EngineUnavailable``."""
        ...

    def files_of(self, key: TitleKey, season: int | None = None) -> tuple[MediaFile, ...]:
        """The title's files, or one season's, by path."""
        ...

    def forget_files(
        self, key: TitleKey, season: int | None = None, gone: Collection[str] | None = None
    ) -> tuple[MediaFile, ...]:
        """Evict: record the movie, or the seasons, as evicted and not wanted, cancel their
        downloads not yet importing, and forget their files, or only those at the paths *gone*
        when given: any other, such as one imported meanwhile, stays on record. Returns the
        files it forgot. Call it after removing them from disk: a crash between the two leaves
        the title held with no files, and a later call forgets it, whereas files left behind a
        forgotten title are lost track of. A file still in use elsewhere (by an episode of
        another season, or an import replacing it) is kept and not returned."""
        ...

    def imported_at(self) -> Mapping[str, datetime]:
        """When each file the engine tracks was imported, by path."""
        ...

    def set_overrides(self, key: TitleKey, overrides: Overrides) -> None:
        """Replace the title's overrides."""
        ...

    def health(self) -> Health: ...

    def indexers_changed(self) -> None:
        """Take up the saved indexers now."""
        ...

    def indexer_answered(
        self, indexer_id: int, reason: str | None = None, retry_after: float | None = None
    ) -> None:
        """Keep how a check of an indexer went where its searches are kept: *reason* is why
        it failed, None for a pass. *retry_after* is the wait a rate limit asked for."""
        ...

    def client_resumed(self) -> None:
        """The download client's pause has been ended: read it again at once."""
        ...

    def client_read_at(self) -> datetime | None:
        """When the download client's queue was last read; None before the first read."""
        ...

    def episodes(self, key: TitleKey, season: int | None = None) -> tuple[EpisodeState, ...]:
        """Each episode of the show, or of one season, by season and number. ValueError for a
        movie."""
        ...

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
        """A person's press. ``True`` wants these episodes and, unless *search* is False,
        searches at once, lifting what was stopped as ``set_wanted`` does. An episode is
        searched for only when the show, its season and the episode are all wanted, so when
        their season was not wanted, every other episode of it is set unwanted first, then the
        season and show are marked wanted: only these become wanted. When the season was
        wanted, only these episodes' flags change. It raises ``Evicted``, changing nothing,
        when any is in an evicted season: only ``set_wanted(key, True, {season})`` clears that.
        With *copies*, a stopped download that was to bring one of them may again replace the
        files it was to replace beside: not for a viewer, whose press lifts no such stop.
        *for_season* says the season was asked for, of which these are what is missing: what is
        here of it is wanted too, never to be replaced where it was switched off, and so is
        what is listed later.
        ``False`` stops searching for them and cancels a download only when every episode it
        covers is now unwanted. ValueError for a movie or an episode the show does not have."""
        ...

    def ids_of(self, key: TitleKey) -> TitleIds:
        """See ``TitleIds``. Raises ``UnknownTitle``."""
        ...

    def last_choice(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> LastChoice | None:
        """The copy chosen by hand last for the film, or the season or one episode of it, a show
        needing its season; None where none was."""
        ...

    def can_redownload(self, key: TitleKey, season: int | None = None) -> bool:
        """Whether a search finds a release the engine would take for it, evicted or not, and
        with or without its file still there. Raises ``EngineUnavailable`` when no indexer
        answered."""
        ...
