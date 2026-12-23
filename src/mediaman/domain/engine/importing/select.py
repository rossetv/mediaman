"""Match a finished download to its grab, and choose which of its files to import, for what.

A download is matched to its grab only by the tracking id mediaman gave the client when it
added the job. Names are never trusted for this: two releases can share one, and a job someone
else added has no tracking id at all.

Choosing the files is a pure decision over the files found and how long they run. A video is
the whole of a film or episode when it runs nearly as long as that does, whatever its name says,
and never when it runs far shorter, unless what is known of that is wrong (Videos.whole). In
between, and where no length can tell, its name and the files beside it count too, and any doubt
leaves it for a person: half a film filed as the film would replace a whole one. So does a name
that plainly says another title or episode (``named``), and a length about twice what is there.

The extras rules are adapted from Sonarr (https://github.com/Sonarr/Sonarr),
MediaFiles/DiskScanService.cs, Copyright (c) Team Sonarr, GPL-3.0.
"""

from __future__ import annotations

import functools
import json
import os
import re
import sqlite3
import stat
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache, cached_property
from pathlib import Path
from statistics import median

from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.decide.dated import (
    aired_then,
    gives_only_a_day,
    has_words,
    says_the_same,
)
from mediaman.domain.engine.decide.reading import Reading, read_series, scene_season
from mediaman.domain.engine.decide.types import Episode as ShowEpisode
from mediaman.domain.engine.decide.whose import (
    Place,
    Says,
    Show,
    Told,
    Whose,
    fits,
    goes_by_own_name,
    places_in,
    runs_as,
    same_words,
    together,
    twice,
    whose_name,
)
from mediaman.domain.engine.importing.named import (
    Named,
    Said,
    episode_in,
    film_named,
    is_pack,
    is_titled,
    show_named,
    titled_as,
)
from mediaman.domain.engine.importing.named import number as part_number
from mediaman.domain.engine.importing.sample import (
    NotAVideo,
    RuntimeReader,
    SampleResult,
    detect_sample,
    read_runtime,
)
from mediaman.domain.engine.library import store
from mediaman.domain.engine.library.dated import airs_daily, posted_by_date
from mediaman.domain.engine.library.namesakes import (
    DUBBED,
    NOT_THERE,
    NOT_THERE_SQL,
    load_show,
    marked,
    namesakes,
    numbers_of,
)
from mediaman.domain.engine.release.parse_tv import ParsedSeries, parse_series
from mediaman.domain.engine.release.parsed import ParsedRelease, names_an_extra, parse_release
from mediaman.domain.engine.release.quality import Kind, rank
from mediaman.domain.engine.state import NAMES

VIDEO_EXTENSIONS = frozenset(
    {
        ".3gp", ".asf", ".avi", ".divx", ".flv", ".m2ts", ".m4v", ".mkv", ".mov", ".mp4",
        ".mpeg", ".mpg", ".ogm", ".ogv", ".rmvb", ".ts", ".webm", ".wmv", ".xvid",
    }
)  # fmt: skip
#: Folders below the job folder that are looked into.
MAX_DEPTH = 4
#: Files and folders looked at in one job before it is refused.
MAX_ENTRIES = 5000
#: The share of a film's or episode's runtime that a video of the whole of it runs at least. An
#: episode's runtime is often its slot with the adverts, 60 minutes for 42; a half runs near 50%.
WHOLE = 0.65
#: The share from which a video is the whole whatever its name says.
SURE = 0.9
#: How near each other the lengths of two videos of the same thing are.
AGREES = 0.97
#: How many times its runtime a video runs that is not taken for it: a longer cut runs less.
FAR_LONGER = 1.8
#: How many times its runtime a video runs at most that fits it.
FITS = 1.15
#: Said of a video that only the library's file shows to be short, which a padded recording does.
SHORTER_THAN_LIBRARY = "less than the file in the library"

_SKIPPED_FOLDERS = frozenset({"@eadir", "plex versions"})
_EXTRAS_FOLDER = re.compile(
    r"(?:^|/)(?:extras|extrafanart|behind the scenes|deleted scenes|featurettes|interviews"
    r"|other|scenes|shorts|trailers|theme[-_. ]music|backdrops)/",
    re.IGNORECASE,
)
_EXTRAS_FILE = re.compile(
    r"-(?:trailer|other|behindthescenes|deleted|featurette|interview|scene|short)\.[^.]+$",
    re.IGNORECASE,
)


# RAR, ZIP and 7z archives, whole or split.
_ARCHIVE = re.compile(r"\.(?:rar|r\d{2}|zip|7z|\d{3})$", re.IGNORECASE)
# A sample is told by its name too, since its runtime is not always known: a folder named
# "sample" or "samples", or a file named "sample", or ending in "-sample" or ".sample".
_SAMPLE_FOLDER = re.compile(r"(?:^|/)samples?/", re.IGNORECASE)
_SAMPLE_FILE = re.compile(r"^(?:.*[-.])?sample\.[^.]+$", re.IGNORECASE)
# One part of a film or episode split over several files: cd1, disc 02, part one, pt.II.
# "PT.5.1" and "PT5.1" are a language and its channels, not a part.
_PART = re.compile(
    r"(?<![a-z0-9])(?!pt[ ._-]?\d\.[01](?![a-z0-9]))"
    r"(cd|disc|disk|part|pt)(?:[ ._-]?(\d{1,2})|[ ._-]([a-z]+))(?![a-z0-9])"
)
# What numbers the same thing under two names.
_KINDS = {"cd": "disc", "disk": "disc", "pt": "part"}
# 1of2, 2 of 3.
_OF = re.compile(r"(?<![a-z0-9])(\d{1,2})[ ._-]?of[ ._-]?(\d{1,2})(?![a-z0-9])")
# How an episode's title numbers its part: The Storm (1).
_TITLED = re.compile(r"\((\d{1,2}|[ivx]+)\)$")
# A disc's image, or the files of a disc: a video mediaman cannot place.
_DISC_IMAGES = frozenset({".bin", ".cue", ".evo", ".img", ".iso", ".mdf", ".mds", ".nrg", ".vob"})
_DISC_FOLDERS = frozenset({"bdmv", "video_ts"})
# What NZBGet adds to the name of a second file of one name.
_COPY = re.compile(r"[ ._-]duplicate\d+$")
# A later posting of the same file says so in its name.
_REPOSTED = re.compile(r"[ ._-](?:proper|repack|rerip)\d?(?![a-z0-9])")
# Files that are no video, however large.
_NO_VIDEO_TYPES = frozenset(
    {
        ".aac", ".ac3", ".ass", ".bmp", ".css", ".db", ".diz", ".dts", ".eac3", ".flac", ".gif",
        ".htm", ".html", ".idx", ".ini", ".jpeg", ".jpg", ".js", ".json", ".log", ".m3u", ".m4a",
        ".md5", ".mka", ".mks", ".mp3", ".nfo", ".nzb", ".ogg", ".par2", ".pdf", ".png", ".sfv",
        ".sha1", ".smi", ".srr", ".srs", ".srt", ".ssa", ".sub", ".sup", ".tbn", ".txt", ".url",
        ".vtt", ".wav", ".webp", ".xml",
    }
)  # fmt: skip
#: A file of a type not known here, a hidden one, or archives under this size hold no video.
SMALL_BYTES = 50 * 1024 * 1024
# Files that run something: no release of a video needs one.
_PROGRAM = re.compile(r"\.(?:apk|bat|cmd|com|exe|jar|lnk|msi|pif|ps1|scr|vbs)$", re.IGNORECASE)


class JobTooLarge(Exception):
    """The job folder holds more files or deeper folders than a download should."""


class UnsafeJobPath(Exception):
    """The job path is a symlink, or neither a file nor a folder; it is not read."""


@dataclass(frozen=True)
class Episode:
    """One episode a grab is for, with every number a file name may give it by."""

    id: int
    season: int
    number: int
    absolute: int | None = None
    scene_season: int | None = None
    scene_number: int | None = None
    scene_absolute: int | None = None
    title: str | None = None
    #: How long it runs, in minutes; None when not known.
    minutes: int | None = None


@dataclass(frozen=True)
class GrabMatch:
    grab_id: int
    kind: str
    title_id: int
    release_title: str
    state: str
    #: The episodes of a tv grab, in season and episode order; empty for a movie.
    episodes: tuple[Episode, ...] = ()
    movie_id: int | None = None
    series_type: str = "standard"
    #: Every name the movie or show is known by.
    titles: tuple[str, ...] = ()
    #: How long the movie runs, in minutes; None when not known.
    minutes: int | None = None
    #: The other shows known by the show's name and, where there are any, the show itself, with
    #: what tells their episodes apart.
    namesakes: tuple[Show, ...] = ()
    show: Show | None = None
    #: The year of the movie, or those the show began in and aired the seasons the grab is for.
    years: frozenset[int] = frozenset()
    #: Every episode of the seasons the grab is for, but for those the source has dropped.
    season: tuple[Episode, ...] = ()
    #: The episodes, or the movie, that have a file which is to stay unless this one is right.
    filled: frozenset[int] = frozenset()
    #: A person picked this very release, and so said that it is the title's.
    picked: bool = False
    #: They said so of what it holds, which names and lengths left in doubt.
    used: bool = False
    #: The videos, by ``VideoFile.relative``, they said so of though told that each runs shorter than
    #: is listed.
    whole: frozenset[str] = frozenset()
    #: The show's own title, and every episode it has, which a season said by a name is read in.
    name: str = ""
    show_episodes: tuple[ShowEpisode, ...] = ()
    #: What is known of every episode of the show, for a file named by the day it aired.
    told: Mapping[Place, Told] = field(default_factory=dict, compare=False)
    #: Whether the show's releases are named by it.
    by_date: bool = False
    #: Whether it is news, a talk show or on most days of the week.
    daily: bool = False


@dataclass(frozen=True)
class VideoFile:
    path: Path
    #: The path below the job folder, with "/" between folders.
    relative: str
    size: int


class Reason(StrEnum):
    # Skipped: nothing to import.
    SAMPLE = "sample"
    EXTRA = "extra"
    # Flagged: a person should look.
    UNKNOWN_RUNTIME = "unknown_runtime"
    #: ffmpeg found no video in it: nothing for a person to look at either.
    NOT_A_VIDEO = "not_a_video"
    UNPARSED = "unparsed"
    NOT_IN_GRAB = "not_in_grab"
    AMBIGUOUS = "ambiguous"
    SAME_EPISODE = "same_episode"
    NOT_MAIN = "not_main"
    #: Not the whole of a film or episode, or it may not be: never filed as the whole.
    PART = "part"
    #: One more copy of what is imported: it goes with the folder.
    DUPLICATE = "duplicate"
    #: A disc's image or files, or a large file of no known type: a video mediaman cannot place.
    DISC = "disc"
    #: Archives the client did not unpack.
    PACKED = "packed"
    #: Shown by its length to be of another show of the same name: it goes with the folder.
    OTHER_SHOW = "other_show"
    #: It may be of another show of the same name.
    WHOSE = "whose"
    #: It runs as long as two episodes, and as one of another show of the same name.
    TWICE = "twice"
    #: What it would replace is to stay.
    SPARED = "spared"


@dataclass(frozen=True)
class Chosen:
    file: VideoFile
    #: The episodes the file holds; several for a multi-episode file. Empty for a movie.
    episode_ids: tuple[int, ...] = ()
    movie_id: int | None = None
    #: How long it runs; None when that cannot be read.
    seconds: float | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Left:
    file: VideoFile
    reason: Reason
    #: What a person is told of it, as "it runs 50 of 100 minutes"; empty for none.
    detail: str = ""
    #: It is left as it may be another title, or another episode, than what was asked for.
    in_doubt: bool = False


@dataclass(frozen=True)
class Selection:
    chosen: tuple[Chosen, ...]
    #: Files left out that a person should look at.
    flagged: tuple[Left, ...]
    #: Samples and extras, left out as they should be.
    skipped: tuple[Left, ...]
    #: The files, chosen or not, that nothing shows to be a video.
    unchecked: frozenset[Path] = frozenset()
    #: The chosen files that may be another show's of the same name, for all their names and
    #: lengths say.
    unproved: frozenset[Path] = frozenset()


# === Job match ===


def find_grab(conn: sqlite3.Connection, job: DownloadJob) -> GrabMatch | None:
    """The grab *job* was added for, by its tracking id; None for a job mediaman did not add."""
    row = conn.execute(
        "SELECT id, kind, title_id, release_title, state, picked, used,"
        " CASE WHEN used THEN json_extract(kept_file, '$.by_length') END AS whole"
        " FROM engine_grabs"
        " WHERE tracking_id = ?",
        (job.tracking_id,),
    ).fetchone()
    if row is None:
        return None
    grab_id = int(row["id"])
    kind, table = (
        ("movie", "engine_movies") if row["kind"] == "movie" else ("series", "engine_series")
    )
    titles = tuple(
        r[0]
        for r in conn.execute(
            f"SELECT title FROM {table} WHERE id = ? UNION SELECT alias FROM engine_title_aliases"
            " WHERE kind = ? AND title_id = ?",
            (row["title_id"], kind, row["title_id"]),
        )
    )
    if kind == "movie":
        item = conn.execute(
            "SELECT movie_id FROM engine_grab_items WHERE grab_id = ? AND movie_id IS NOT NULL",
            (grab_id,),
        ).fetchone()
        movie = store.get_movie(conn, row["title_id"])
        file = None if movie is None else movie["file_id"]
        there = file is not None and marked(conn, films=True).get(file) not in NOT_THERE
        return GrabMatch(
            grab_id,
            "movie",
            row["title_id"],
            row["release_title"],
            row["state"],
            movie_id=None if item is None else int(item["movie_id"]),
            titles=titles,
            minutes=store.runtime_minutes(conn, "movie", row["title_id"]),
            years=frozenset([movie["year"]] if movie and movie["year"] else []),
            filled=frozenset([movie["id"]] if movie and there else []),
            picked=bool(row["picked"]),
            used=bool(row["used"]),
            whole=frozenset(json.loads(row["whole"] or "[]")),
        )
    episodes = conn.execute(
        "SELECT e.id, e.season_number, e.episode_number, e.absolute_number, e.scene_season,"
        " e.scene_episode, e.scene_absolute, e.title, e.runtime_minutes,"
        # One replaced for its language is a good file until then.
        f" e.file_id IS NOT NULL AND e.file_id NOT IN ({NOT_THERE_SQL}"
        f" AND COALESCE(other_show_why, '') != '{DUBBED}') AS filled"
        " FROM engine_grab_items i"
        " JOIN engine_episodes e ON e.id = i.episode_id WHERE i.grab_id = ?"
        " ORDER BY e.season_number, e.episode_number",
        (grab_id,),
    ).fetchall()
    series = conn.execute(
        "SELECT id, series_type, year FROM engine_series WHERE id = ?", (row["title_id"],)
    ).fetchone()
    season = conn.execute(
        "SELECT id, season_number, episode_number, title, air_date_utc FROM engine_episodes"
        " WHERE series_id = ? AND gone_from_source_at IS NULL AND season_number IN"
        " (SELECT e.season_number FROM engine_grab_items i"
        " JOIN engine_episodes e ON e.id = i.episode_id WHERE i.grab_id = ?)",
        (row["title_id"], grab_id),
    ).fetchall()
    dates = [e["air_date_utc"] or "" for e in season]
    aired = {int(date[:4]) for date in dates if date[:4].isdigit()}
    began = {series["year"]} if series and series["year"] else set()
    others, show = namesakes(conn, row["title_id"]), load_show(conn, row["title_id"])
    rows = store.list_episodes(conn, row["title_id"])
    daily = series is not None and airs_daily(conn, series, rows)
    grabbed = {e["id"] for e in episodes}
    return GrabMatch(
        grab_id,
        "tv",
        row["title_id"],
        row["release_title"],
        row["state"],
        episodes=tuple(
            Episode(
                id=e["id"],
                season=e["season_number"],
                number=e["episode_number"],
                absolute=e["absolute_number"],
                scene_season=e["scene_season"],
                scene_number=e["scene_episode"],
                scene_absolute=e["scene_absolute"],
                title=e["title"],
                # A special runs any length, so its show's says nothing of it.
                minutes=store.runtime_minutes(conn, "series", row["title_id"], e["id"])
                if e["season_number"]
                else e["runtime_minutes"],
            )
            for e in episodes
        ),
        series_type="standard" if series is None else series["series_type"],
        titles=titles,
        namesakes=others,
        show=show if others else None,
        season=tuple(
            Episode(e["id"], e["season_number"], e["episode_number"], title=e["title"])
            for e in season
        ),
        # A show whose first year is not known may have begun in any.
        years=frozenset(began | aired if began else ()),
        filled=frozenset(e["id"] for e in episodes if e["filled"]),
        picked=bool(row["picked"]),
        used=bool(row["used"]),
        whole=frozenset(json.loads(row["whole"] or "[]")),
        told=show.episodes if show else {},
        by_date=series is not None and posted_by_date(conn, series, daily=daily),
        daily=daily,
        name=show.title if show else "",
        show_episodes=numbers_of(
            e for e in rows if e["gone_from_source_at"] is None or e["id"] in grabbed
        ),
    )


# === File walk ===


def _hidden(name: str) -> bool:
    return name.startswith(".") or name.lower() in _SKIPPED_FOLDERS


def video_files(root: Path) -> list[VideoFile]:
    """The video files of the job at *root*, a folder or a single file, by relative path.

    Symlinks are never followed, and hidden files and folders are left out, as are a disc's
    (unplaceable_files). An empty list means the job holds no video file; a path that cannot be
    read raises instead (OSError, or UnsafeJobPath for a *root* that is a symlink), since that
    is a fault of ours, not the release's. Raises JobTooLarge past MAX_ENTRIES entries or
    MAX_DEPTH folders down, so a cut-short list is never taken for the whole job.
    """
    return [f for f in _files(root) if _is_video(f.relative)]


def unplaceable_files(root: Path) -> list[VideoFile]:
    """The files of the job at *root* that may hold a video mediaman cannot place: disc images,
    what VIDEO_TS and BDMV folders hold, and what is hidden or of no known type and large enough
    to be a video. Raises as video_files does."""
    return [f for f in _files(root) if _may_hide_a_video(f)]


def _is_video(relative: str) -> bool:
    return (
        os.path.splitext(relative)[1].lower() in VIDEO_EXTENSIONS
        and not _on_disc(relative)
        and not any(map(_hidden, relative.split("/")))
    )


def _may_hide_a_video(file: VideoFile) -> bool:
    if _is_video(file.relative):
        return False
    if _on_disc(file.relative) and not any(map(_hidden, file.relative.split("/"))):
        return True
    name = file.relative.lower()
    harmless = os.path.splitext(name)[1] in _NO_VIDEO_TYPES
    return (
        file.size >= SMALL_BYTES
        and not harmless
        and not _ARCHIVE.search(name)
        and not _PROGRAM.search(name)
    )


def _on_disc(relative: str) -> bool:
    *folders, name = relative.lower().split("/")
    return os.path.splitext(name)[1] in _DISC_IMAGES or not _DISC_FOLDERS.isdisjoint(folders)


def _files(root: Path) -> list[VideoFile]:
    """Every plain file of the job at *root*, by relative path."""
    info = os.lstat(root)
    if stat.S_ISREG(info.st_mode):
        return [VideoFile(root, root.name, info.st_size)]
    if not stat.S_ISDIR(info.st_mode):
        raise UnsafeJobPath(f"{root} is not a plain file or folder")
    found: list[VideoFile] = []
    seen = 0
    folders: list[tuple[Path, int]] = [(root, 0)]
    while folders:
        folder, depth = folders.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                seen += 1
                if seen > MAX_ENTRIES:
                    raise JobTooLarge(f"more than {MAX_ENTRIES} entries in {root}")
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    if depth >= MAX_DEPTH:
                        raise JobTooLarge(f"folders more than {MAX_DEPTH} deep in {root}")
                    folders.append((path, depth + 1))
                elif entry.is_file(follow_symlinks=False):
                    size = entry.stat(follow_symlinks=False).st_size
                    found.append(VideoFile(path, path.relative_to(root).as_posix(), size))
    return sorted(found, key=lambda f: f.relative)


def archive_bytes(root: Path) -> int:
    """The size of the archives of the job at *root*, told by name; *root* was walked by
    video_files, so it is no larger than a job may be."""
    return sum(
        os.lstat(os.path.join(folder, name)).st_size
        for folder, _below, files in os.walk(root)
        for name in files
        if _ARCHIVE.search(name)
    )


def has_program(root: Path) -> bool:
    """Whether the job at *root*, walked by video_files, holds a file that runs something."""
    return any(_PROGRAM.search(name) for _folder, _below, files in os.walk(root) for name in files)


# === Parts and copies ===


def copy_name(file: VideoFile) -> str:
    """The file's path below the job folder as its copies share it."""
    return _COPY.sub("", os.path.splitext(file.relative.lower())[0])


def same_name(file: VideoFile) -> str:
    """copy_name, without what marks a later posting."""
    return _REPOSTED.sub("", copy_name(file))


def _markers(name: str) -> list[tuple[str, str]]:
    """What in the lower-case *name* numbers a part, as (the marker, its number)."""
    found = [
        (_KINDS.get(kind, kind), number)
        for kind, digits, word in _PART.findall(name)
        if (number := part_number(digits or word))
    ]
    return found + [
        ("of", str(int(n))) for n, of in _OF.findall(name) if 0 < int(n) <= int(of) and int(of) > 1
    ]


def part_numbers(file: VideoFile) -> tuple[str, ...]:
    return tuple(number for _kind, number in _markers(copy_name(file)))


def same_size(one: int, other: int) -> bool:
    """Whether two sizes are the same, or within a twentieth of each other."""
    return min(one, other) * 20 >= max(one, other) * 19


# === How long each runs ===


@dataclass(frozen=True)
class Elsewhere:
    """How long the same film, or the same episodes, run elsewhere, in seconds."""

    #: In the library, by the episodes; None when it has none, or that cannot be told.
    library: Callable[[tuple[int, ...]], float | None] = lambda _ids: None
    #: In the library and in other downloads, for a file and the episodes it is taken to hold.
    lengths: Callable[[VideoFile, tuple[int, ...]], Iterable[float]] = lambda _file, _ids: ()
    #: Of another episode of the show; None for a film, or where nothing tells.
    usual: Callable[[], float | None] = lambda: None
    #: Whether a video of the episodes at those places, which runs as the other show does and so
    #: many seconds, runs as the show itself does (runs_so_itself).
    itself: Callable[[Collection[Place], Show, float], bool] = lambda *_: False


NOWHERE = Elsewhere()


class Videos:
    """The videos *files* of the download of *grab*, each read once, and what each may be."""

    def __init__(
        self,
        files: Sequence[VideoFile],
        grab: GrabMatch,
        read: RuntimeReader,
        elsewhere: Elsewhere = NOWHERE,
    ) -> None:
        self.files, self._grab, self._elsewhere = files, grab, elsewhere
        self._kind: Kind = "movie" if grab.kind == "movie" else "tv"
        release = parse_release(grab.release_title, self._kind, grab.series_type).series
        held = None if release is None else self._read_as(release).series
        #: The release is a season's, whatever number of its episodes the grab is for.
        self.is_pack = held is not None and (held.is_full_season or held.is_multi_season)
        self._read = read
        self._read_already: dict[Path, float | NotAVideo | None] = {}
        self.whole = cache(self._whole)
        self.check = cache(self._check)
        self.claim = cache(self._claim_of)
        self.whose = cache(self._whose_of)
        self.named = cache(self._named)
        self._parsed = cache(self._parse)
        self._reading = cache(self._read_name)
        self._series = cache(lambda name: self._reading(name).series)

    def _length_of(self, path: Path) -> float | None:
        if path not in self._read_already:
            try:
                self._read_already[path] = self._read(path)
            except NotAVideo as exc:
                self._read_already[path] = exc
        found = self._read_already[path]
        if isinstance(found, NotAVideo):
            raise found
        return found

    def length(self, file: VideoFile) -> float | None:
        """How long *file* runs, in seconds; None when that cannot be read."""
        try:
            return self._length_of(file.path) or None
        except NotAVideo:
            return None

    # --- Whose it is, where shows share a name ---

    def other_show(self, file: VideoFile) -> Left | None:
        """*file* as left out, when it is another show's of the same name or may well be: by its
        own name or, where that says nothing, by the release's, and by how long it runs. A length
        alone says nothing while another video, of an episode of the grab, runs as this show's
        does, or where the show's own files of the season run so. One that goes by the show's own
        name is a person's to judge by its length, and never refused."""
        ours = self._grab.show
        if ours is None:
            return None
        said = self.whose(file)
        runs = f"it runs {round((self.length(file) or 0) / 60)} minutes"
        if said.says is Says.OURS:
            for lacking in said.among:
                if self._runs_as(file, ours, lacking) is Says.OTHER:
                    why = f"its name says {ours.label}, but {runs}, as {lacking.label} does"
                    return Left(file, Reason.WHOSE, why)
            return None
        if said.says is Says.OTHER and (other := said.other):
            by_length = self._runs_as(file, ours, other, named=True)
            if (said.loose or said.common) and by_length is Says.OURS:
                return None
            if said.titled or (by_length is Says.OTHER and not said.sign):
                return Left(file, Reason.OTHER_SHOW, f"{other.label}, not {ours.label}")
            told = "and nothing else tells"
            if by_length is not Says.NOTHING:
                told = f"but {runs}, as this does" if by_length is Says.OURS else f"and {runs}"
            return Left(file, Reason.WHOSE, f"{NAMES}{other.label}, {told}")
        if said.torn and (
            said.titled or self._runs_as(file, ours, said.torn, named=True) is not Says.OURS
        ):
            why = f"its name has signs of {said.torn.label} and of {ours.label}"
            return Left(file, Reason.WHOSE, why)
        length, (mine, _) = self.length(file), self._places(file, said.other or ours)
        if said.other and length and mine and not fits(length, ours, mine):
            # The name has a title of that show, though this one gives it an episode as well.
            return Left(file, Reason.WHOSE, f"its name may say {said.other.label}, and {runs}")
        beside = [f for f in self.files if f != file and self.episodes(f)]
        for other in said.among:
            if any(self._runs_as(f, ours, other) is Says.OURS for f in beside):
                continue
            if self._runs_itself(file, other):
                continue
            if self._runs_as(file, ours, other) is Says.OTHER:
                if self._by_own_name(other):
                    return Left(file, Reason.WHOSE, f"{runs}, as {other.label} does")
                return Left(file, Reason.OTHER_SHOW, f"{other.label}, not {ours.label}")
            mine, theirs = self._places(file, other)
            if twice(self.length(file), ours, mine) and fits(self.length(file), other, theirs):
                why = f"{runs}, so it may hold two episodes, or be {other.label}"
                return Left(file, Reason.TWICE, why)
        return None

    def unproved(self, file: VideoFile) -> bool:
        """Whether neither the names nor the length show *file* to be this show's, where another
        has its name. That the season runs so itself shows nothing: the other show may as well. Nor
        does a length where the names contradict themselves."""
        ours, said = self._grab.show, self.whose(file)
        if said.torn is not None:
            return True
        return ours is not None and not all(
            self._runs_as(file, ours, other) is Says.OURS for other in said.among
        )

    def runs_as_named(self, file: VideoFile) -> bool:
        """Whether *file* goes by the show's own name and runs as its season does, or its length
        settles what its names contradict: enough to ask no person about one that takes no file's
        place."""
        ours, said = self._grab.show, self.whose(file)
        if said.says is Says.OURS:
            return True
        if ours is not None and said.torn is not None:
            return self._runs_as(file, ours, said.torn, named=True) is Says.OURS
        return all(
            self._by_own_name(other) and self._runs_itself(file, other) for other in said.among
        )

    def _by_own_name(self, other: Show) -> bool:
        """Whether the release goes by the show's own name, and *other* only by it as well."""
        ours, release = self._grab.show, self._series(self._grab.release_title)
        return ours is not None and not ours.film and goes_by_own_name(release.title, ours, other)

    def _runs_itself(self, file: VideoFile, other: Show) -> bool:
        """Whether *file* runs as the show's own files of its season do, whatever the guide says."""
        length, (mine, _) = self.length(file), self._places(file, other)
        if not length or not mine or self._kind == "movie":
            return False
        return self._elsewhere.itself(mine, other, length)

    def _places(self, file: VideoFile, other: Show) -> tuple[list[Place], Collection[Place]]:
        """Where the episodes *file* is taken to hold are in the show, and where *other* has
        those the names give. One that is none of the grab's is where its own name says; where that
        says nothing it may be any episode, and its length tells nothing."""
        own, release = self._series(file.path.name), self._series(self._grab.release_title)
        ids = self.episodes(file)
        mine = [(e.season, e.number) for e in self._grab.episodes if e.id in ids] or [
            (s, n) for s in own.seasons for n in own.episodes
        ]
        return mine, places_in(other, (own, release), mine)

    def _whose_of(self, file: VideoFile) -> Whose:
        ours, others = self._grab.show, self._grab.namesakes
        if ours is None:
            return Whose()
        ids = self.episodes(file)
        places = [(e.season, e.number) for e in self._grab.episodes if not ids or e.id in ids]
        release = self._series(self._grab.release_title)
        said = Whose(Says.NOTHING, among=others)
        if not release.unparsed:
            said = whose_name(release, ours, places, others)
        named = self._series(file.path.name)
        if not named.unparsed:
            said = together(said, whose_name(named, ours, places, others))
        return said

    def _runs_as(self, file: VideoFile, ours: Show, other: Show, *, named: bool = False) -> Says:
        mine, theirs = self._places(file, other)
        return runs_as(self.length(file), ours, mine, other, theirs, named=named)

    # --- Whether it is what was asked for ---

    @cached_property
    def _release(self) -> ParsedRelease:
        return parse_release(self._grab.release_title, self._kind, self._grab.series_type)

    @cached_property
    def _posted_as(self) -> tuple[str, ...]:
        """The titles the release goes by."""
        if movie := self._release.movie:
            return tuple(t for t in (movie.title, *movie.alternative_titles) if t)
        series = self._release.series
        return (series.title,) if series and series.title else ()

    @cached_property
    def _known(self) -> tuple[str, ...]:
        """Every name of the title, with the release's own: that was taken for it."""
        return (*self._grab.titles, *self._posted_as)

    @cached_property
    def _is_pack(self) -> bool:
        return self._kind == "movie" and is_pack(self._grab.release_title, self._grab.titles)

    def _named(self, file: VideoFile) -> Said:
        """What the file's name says of the title it is of."""
        if not self._known:
            return Said(Named.NOTHING)  # nothing to tell another title from
        movie, series, years = self._release.movie, self._release.series, set(self._grab.years)
        if self._kind == "movie":
            if episode := episode_in(file.relative, self._known):
                return Said(Named.APART, episode)
            # The year of a pack may be any of its films'.
            if movie and movie.year and not self._is_pack:
                years.add(movie.year)
            group = movie.release_group if movie else ""
            return film_named(file.relative, self._known, years, group)
        group = (series.release_group if series else None) or ""
        ids, parsed = self.episodes(file), self._series(file.path.stem)
        # An episode's title may stand first, alone or after the show's.
        own = [e.title for e in self._grab.episodes if e.id in ids and e.title]
        known = (*self._known, *own, *(f"{k} {title}" for k in self._known for title in own))
        if self.claim(file) is None:
            said = film_named(file.path.name, known, (), group)
            if said.named in (Named.OTHER, Named.APART):
                return said._replace(named=Named.DOUBT)
            return said
        if years and series and series.year:
            years.add(series.year)
        return show_named(parsed.title, parsed.year, known, years, group)

    def _at_risk(self, file: VideoFile) -> bool:
        """Whether a good file would go for *file*, which no person picked."""
        ids = self.episodes(file) or (self._grab.movie_id,)
        return not self._grab.picked and not self._grab.filled.isdisjoint(ids)

    def _in_its_language(self, file: VideoFile, said: Said) -> bool:
        """Whether the title *said* may be this one's in a language it is not known in: the release
        has the title's name and says another language, and the year or the length fits."""
        languages = {*self._release.languages, *self._parsed(file).languages}
        if languages <= {"en", "unknown"} or not same_words(self._posted_as, self._grab.titles):
            return False
        expected, length = self._expected(file), self.length(file)
        fits = expected and length and length <= FITS * expected and self.whole(file)
        return said.dated or bool(fits)

    def other_title(self, file: VideoFile) -> Left | None:
        """*file* as left out, when its own name says it is another title or another episode, or
        may be another and there is a good file it would replace."""
        if self.unread(file) is not None:
            return None
        said, risk = self.named(file), self._at_risk(file)
        if (
            said.named is Named.APART
            or (said.named is Named.DOUBT and risk)
            or (said.named is Named.OTHER and (risk or not self._in_its_language(file, said)))
        ):
            return Left(file, Reason.NOT_MAIN, f"its name says {said.title}", in_doubt=True)
        ids, parsed = self.episodes(file), self._series(file.path.stem)
        titles = [e.title or "" for e in self._grab.episodes if e.id in ids]
        own = " ".join(filter(is_titled, titles))
        if ids and self.claim(file) is not None and names_an_extra(parsed, own):
            return Left(file, Reason.NOT_MAIN, "its name says it is an extra of the episode")
        # Words the release has too were judged when it was fetched.
        if not ids or says_the_same(parsed, self._series(self._grab.release_title)):
            return None
        numbered = self.claim(file) is not None
        after = parsed.after.removesuffix(f"-{parsed.release_group}")
        held = [e.title or "" for e in self._grab.episodes if e.id in ids]
        if parsed.air_date and has_words(after, held):
            return None  # one of a night's guests, who may have had another night alone
        named = titled_as(
            (after, parsed.title) if numbered else (file.path.stem,),
            {e.id: e.title for e in self._grab.season},
            ids,
            self._known,
            numbered=numbered,
        )
        for e in self._grab.season:
            if e.id == named:
                where = f"episode {e.number} of season {e.season}"
                why = f"its name says {e.title}, which is {where}"
                return Left(file, Reason.AMBIGUOUS, why, in_doubt=True)
        return None

    def far_longer(self, file: VideoFile) -> Left | None:
        """*file* as left out, when it runs about twice as long as what it would replace. With no
        file there to lose it is taken, as the runtime may as well be what is wrong, and so is one
        a person picked. Where another title has the name, the import weighs the lengths."""
        listed, expected, length = self._minutes(file), self._expected(file), self.length(file)
        if self._grab.namesakes or not (self._at_risk(file) and listed and expected and length):
            return None
        # The release may say it is a double, of which one episode is wanted.
        told, ids = self._series(self._grab.release_title).episodes, self.episodes(file)
        if length < FAR_LONGER * expected * max(1, len(told) / max(1, len(ids))):
            return None
        there = self._in_library(file)
        than = f"and the file there {round(there / 60)}" if there else f"not the {listed} listed"
        why = f"it runs {round(length / 60)} minutes, {than}"
        return Left(file, Reason.NOT_MAIN, why, in_doubt=True)

    def _claim_of(self, file: VideoFile) -> tuple[int, ...] | Reason | None:
        """The grab's episodes the file's name gives (see _claim); None for a film's.

        A season said beside a number that may count through the show is read as the search reads
        an anime's, among all the show's episodes."""
        if self._kind == "movie":
            return None
        read = self._reading(Path(file.path.name).stem)
        series = read.series
        if series.air_date:
            return self._aired_claim(series)
        if not (
            read.season is not None
            and series.absolute_episodes
            # "105 (S02E05)" gives the season's number apart.
            and (not series.seasons or series.episodes == series.absolute_episodes)
        ):
            return _claim(series, self._grab.episodes)
        if read.unsure:
            # A special is none of the episodes, though the grab holds only one.
            return Reason.NOT_IN_GRAB if series.is_special else self._settled(read.season)
        ids = read.episode_ids
        if ids and set(ids) <= {e.id for e in self._grab.episodes}:
            return ids
        return Reason.NOT_IN_GRAB

    def _read_name(self, name: str) -> Reading:
        return self._read_as(parse_series(name, self._grab.series_type))

    def _read_as(self, series: ParsedSeries) -> Reading:
        return read_series(
            series,
            names=(self._grab.name,),
            aliases=self._grab.titles,
            episodes=self._grab.show_episodes,
            # "S2 - 05" is so read whatever the show is called.
            anime=self._grab.series_type == "anime"
            or bool(series.seasons and series.absolute_episodes),
        )

    def _settled(self, season: int) -> tuple[int, ...] | Reason:
        """What a file whose number says too little holds: the grab's one episode, where it is
        of the season the name says and the download has one video to be it."""
        episodes = self._grab.episodes
        held = {e.id for e in episodes}
        if not any(scene_season(e) == season for e in self._grab.show_episodes if e.id in held):
            return Reason.NOT_IN_GRAB
        videos = [f.size for f in self.files if _named_aside(f) is None]
        largest = max(videos, default=0)
        if len(episodes) == 1 and sum(size * 3 >= largest for size in videos) == 1:
            return (episodes[0].id,)
        return Reason.AMBIGUOUS

    def _aired_claim(self, parsed: ParsedSeries) -> tuple[int, ...] | Reason | None:
        """The same for a name that gives the day it aired. A file that says no more than the day
        its release does is what the release was taken for, as is one of several episodes of that
        day. A day on which nothing aired names no episode, unless the release is named by its day
        too, which then is another."""
        day = self._series(self._grab.release_title).air_date
        alone = day is not None and len(self._grab.episodes) == 1
        if alone and parsed.air_date == day and gives_only_a_day(parsed):
            return (self._grab.episodes[0].id,)
        found = aired_then(
            parsed, self._grab.told, by_date=self._grab.by_date, daily=self._grab.daily
        )
        ours = tuple(e.id for e in self._grab.episodes if (e.season, e.number) in found)
        if ours and (len(found) == 1 or alone):
            return ours
        if ours:
            return Reason.AMBIGUOUS
        return Reason.NOT_IN_GRAB if found or day else None

    def episodes(self, file: VideoFile) -> tuple[int, ...]:
        """The episodes the file is taken to hold: those its name gives, or the one episode of
        the grab where it names none, unless it is one of several such of a season's pack. Empty
        for a film's, and when that cannot be told."""
        claim = self.claim(file)
        if claim is None and len(self._grab.episodes) == 1 and not self._one_of_many():
            return (self._grab.episodes[0].id,)
        return claim if isinstance(claim, tuple) else ()

    @functools.cached_property
    def _unnamed(self) -> int:
        """How many videos name no episode, but for those far smaller than the largest."""
        found = {copy_name(f): f.size for f in self.files if self.claim(f) is None}
        largest = max(found.values(), default=0)
        return sum(size * 3 >= largest for size in found.values())

    def _one_of_many(self) -> bool:
        return self.is_pack and self._unnamed > 1

    def _minutes(self, file: VideoFile) -> int | None:
        """How long the film, or all the episodes the file is taken to hold, run together."""
        if self._kind == "movie":
            return self._grab.minutes
        ids = self.episodes(file)
        each = [e.minutes for e in self._grab.episodes if e.id in ids]
        known = [minutes for minutes in each if minutes]
        return sum(known) if known and len(known) == len(each) else None

    def _whole(self, file: VideoFile) -> bool | None:
        """Whether *file* runs as long as the whole of what it is taken to hold; None when nothing
        says how long that runs, or the file's length cannot be read.

        One far shorter than what the library has of it never is, as the stored runtime may be
        wrong. One that runs nearly the longer of the two is, whatever its name says. One that only
        runs most of that is unless something shows it to be a part (_may_be_whole): an episode
        without its adverts, or a disc of a longer cut. So is a shorter one that runs as long as
        the same thing does elsewhere."""
        expected, length = self._expected(file), self.length(file)
        if length and length < WHOLE * self._in_library(file):
            return False
        if not expected or not length:
            return None
        if length >= SURE * expected:
            return True
        ids = self.episodes(file)
        return self._may_be_whole(file) and (
            length >= WHOLE * expected
            or (file.relative in self._grab.whole and not self._beside_unmeasured(file))
            or any(
                min(length, other) >= AGREES * max(length, other)
                for other in self._elsewhere.lengths(file, ids)
            )
        )

    def _expected(self, file: VideoFile) -> float | None:
        """How long the whole of what *file* is taken to hold runs, in seconds: the longer of the
        stored runtime and the library's file of it, since either may be too short."""
        ids = self.episodes(file)
        had = self._elsewhere.library(ids) if ids or self._kind == "movie" else None
        return max((self._minutes(file) or 0) * 60.0, had or 0.0) or None

    def _in_library(self, file: VideoFile) -> float:
        """How long the library's files of what *file* is taken to hold run, in seconds: of each
        episode it has a file of alone, where it has not them all. 0 for none that can be read."""
        ids, library = self.episodes(file), self._elsewhere.library
        if self._kind == "movie":
            return library(ids) or 0.0
        return library(ids) or sum(library((episode,)) or 0.0 for episode in ids)

    def _may_be_whole(self, file: VideoFile) -> bool:
        """Whether nothing in the download shows a file whose length can be read to be a part: a
        part number no title has, or another video of the same thing that is far longer, or not
        far smaller, which may be its other half unless this is a later posting of it."""
        length, ids = self.length(file) or 0, self.episodes(file)

        def against(other: VideoFile) -> bool:
            if self.episodes(other) != ids or copy_name(other) == copy_name(file):
                return False
            if self.named(other).named in (Named.OTHER, Named.APART):
                return False
            return length < WHOLE * (self.length(other) or 0) or (
                other.size * 3 >= file.size
                and not self._parsed(other).revision < self._parsed(file).revision
            )

        parted = self._numbers_a_part(file) and not self._part_of_its_title(file)
        return not parted and not any(map(against, self.files))

    def lone_short(self, file: VideoFile) -> bool:
        """Whether *file* is left for its length alone, so that another of its length would show
        the stored runtime to be wrong."""
        return (
            self.whole(file) is False
            and self.check(file) is not SampleResult.SAMPLE
            and self.aside(file) is None
            and self._may_be_whole(file)
        )

    def listed_wrong(self, file: VideoFile) -> bool:
        """Whether the stored runtime alone speaks against *file*, and may be what is wrong: a
        person can tell. A file in the library that is far longer, or of no known length, is not
        given up for that."""
        return (
            self.lone_short(file)
            and _named_aside(file) is None
            and (self.length(file) or 0) >= WHOLE * self._in_library(file)
            and not self._beside_unmeasured(file)
            and self.other_title(file) is None
        )

    def short(self, file: VideoFile) -> str:
        """How *file* falls short of the whole, for a person; empty when nothing says it does."""
        if self.whole(file) is not False:
            return ""
        length = self.length(file) or 0
        had, stored = self._in_library(file), (self._minutes(file) or 0) * 60
        if length < WHOLE * had and length >= WHOLE * stored and not self._numbers_a_part(file):
            return (
                f"it runs {round(length / 60)} minutes, {SHORTER_THAN_LIBRARY}"
                f" ({round(had / 60)} minutes), which may be a recording with adverts or more"
                " around it"
            )
        expected = max(self._expected(file) or 0, had)
        part = ", so it may be only a part" if length >= WHOLE * expected else ""
        return f"it runs {round(length / 60)} of {round(expected / 60)} minutes{part}"

    def _check(self, file: VideoFile) -> SampleResult:
        """Whether *file* runs too short to be anything the grab is for, or is no video."""
        if self.whole(file):
            return SampleResult.NOT_SAMPLE
        ids = self.episodes(file)
        episodes = [e for e in self._grab.episodes if e.id in ids] or self._grab.episodes
        known = [e.minutes for e in episodes if e.minutes]
        return detect_sample(
            file.path,
            self._minutes(file) or min(known, default=None),
            special=self._kind == "tv" and all(e.season == 0 for e in episodes),
            full_hd=parse_release(self._grab.release_title, self._kind).quality.resolution >= 1080,
            read=self._length_of,
        )

    def unread(self, file: VideoFile) -> Reason | None:
        """Why *file* cannot be taken for a video; None when it can."""
        return {
            SampleResult.INDETERMINATE: Reason.UNKNOWN_RUNTIME,
            SampleResult.NOT_A_VIDEO: Reason.NOT_A_VIDEO,
        }.get(self.check(file))

    def aside(self, file: VideoFile) -> Reason | None:
        """SAMPLE or EXTRA for a file named as one beside a good video more than twice its size, and
        longer where both lengths can be read. A release whose only video is ``Sample.mkv``, or a
        film called ``the-interview.mkv``, is that release: what runs as long as the whole never
        is one, nor what names an episode unless the larger video names the same."""
        claim = self.claim(file)
        if (
            (named := _named_aside(file)) is None
            or isinstance(claim, Reason)
            or self.whole(file)
            or not any(
                other.size > 2 * file.size
                and self.unread(other) is None
                and (claim is None or self.claim(other) == claim)
                and not self._runs_like(file, other)
                for other in self.files
            )
        ):
            return None
        return named

    def _runs_like(self, one: VideoFile, other: VideoFile) -> bool:
        """Whether *one* is known to run about as long as *other*, or longer."""
        mine, theirs = self.length(one), self.length(other)
        return bool(mine and theirs) and (mine or 0) >= WHOLE * (theirs or 0)

    def _parse(self, file: VideoFile) -> ParsedRelease:
        return parse_release(file.path.name, self._kind)

    def _worth(self, file: VideoFile) -> tuple[object, ...]:
        """What orders videos that are each the whole: one that names its film or episode, then the
        later posting, one not in a folder of extras, the better quality, by the release's name
        where its own says none, and the larger."""
        parsed = self._parsed(file)
        release = parse_release(self._grab.release_title, self._kind)
        return (
            self.claim(file) is not None,
            self._kind == "movie" and self.named(file).named is Named.OURS,
            parsed.revision,
            not _EXTRAS_FOLDER.search(file.relative),
            rank(self._kind, parsed.quality) or rank(self._kind, release.quality) or 0,
            file.size,
        )

    def choose(self, group: Sequence[VideoFile]) -> tuple[VideoFile | None, list[Left]]:
        """Of *group*, videos that may each hold the same film or episode, the one to import, or
        None, and the rest with why each is left."""
        doubt = Left(group[0], Reason.NOT_MAIN)
        may_be = [f for f in group if not self._extra_by_its_folder(f)]
        if part := next(filter(self._part_for_unknown, group), None):
            # Nor is anything beside it, which may be less still.
            why = "its name says it is only a part, and how long the file there runs is not known"
            may_be, doubt = [], Left(part, Reason.NOT_MAIN, why)
        elif not may_be:
            doubt = Left(group[0], Reason.NOT_MAIN, "it is in a folder of extras")
        elif self._is_pack and len({copy_name(f) for f in group if not self.unread(f)}) > 1:
            may_be = [f for f in group if self.named(f).named is Named.OURS]
            if not may_be:
                why = "it holds several films, and no name says which is this one"
                doubt = Left(group[0], Reason.AMBIGUOUS, why)

        def stands(file: VideoFile) -> bool:
            """A far larger file that cannot be read may be the one, and *file* an extra of it. So
            may the parts of a film be, beside a long extra, and a file that names the episode
            where *file* does not."""
            if self.claim(file) is not None:
                if self.whole(file):
                    return True
            elif any(self.claim(f) and f.size * 2 >= file.size for f in group if not self.whole(f)):
                return False
            extra = _EXTRAS_FOLDER.search(file.relative)
            others = (f.size for f in may_be if self.unread(f) or (extra and not self.whole(f)))
            return file.size >= 0.75 * max(others, default=0)

        if whole := [f for f in may_be if self.whole(f)]:
            best = max(filter(stands, whole), key=self._worth, default=None)
        elif not may_be:
            best = None
        else:
            best, doubt = self._by_name(may_be)
            best = best if best is not None and stands(best) else None

        def left(file: VideoFile) -> Left:
            if (unread := self.unread(file)) is not None:
                return Left(file, unread)
            if short := self.short(file):
                return Left(file, Reason.PART, short)
            if best is None:
                return Left(file, doubt.reason, doubt.detail)
            again = (
                same_name(file) == same_name(best)
                and part_numbers(file) == part_numbers(best)
                and same_size(file.size, best.size)
            )
            return Left(file, Reason.DUPLICATE if again else Reason.NOT_MAIN)

        return best, [left(f) for f in group if f != best]

    def _extra_by_its_folder(self, file: VideoFile) -> bool:
        """Whether *file* lies in a folder of extras beside another video, runs longer than what is
        asked for is known to, and does not say by its name that it is the title all the same."""
        expected, length = self._expected(file), self.length(file)
        return bool(
            _EXTRAS_FOLDER.search(file.relative)
            and any(f != file and _named_aside(f) is None for f in self.files)
            and expected
            and length
            and length > FITS * expected
            and self.claim(file) is None
            and self.named(file).named is not Named.OURS
        )

    def _part_for_unknown(self, file: VideoFile) -> bool:
        """Whether *file* is named as a part, and would take the place of a file whose length cannot
        be read: the stored runtime may be far too short, and that file whole."""
        return self._beside_unmeasured(file) and self._numbers_a_part(file)

    def _beside_unmeasured(self, file: VideoFile) -> bool:
        """Whether the library has a file of what *file* holds whose length cannot be read."""
        ids = self.episodes(file)
        return 0.0 in [self._elsewhere.library(held) for held in (ids, *((one,) for one in ids))]

    def _by_name(self, group: Sequence[VideoFile]) -> tuple[VideoFile | None, Left]:
        """The one of *group* to take where no length says which is the whole, or None with why:
        the latest posting of the largest video, unless its name numbers a part, or another
        video nothing explains may as well be the one."""
        found = [f for f in group if self.whole(f) is None and self.unread(f) is None]
        # What nothing shows to be a video does not pass over what is one.
        found = [f for f in found if self.length(f)] or found
        nothing = Left(group[0], Reason.NOT_MAIN)
        if not found:
            return None, nothing
        longest = max(self.length(f) or 0 for f in found)
        found = [f for f in found if (self.length(f) or 0) >= WHOLE * longest]
        largest = max(f.size for f in found)
        best = max((f for f in found if f.size >= WHOLE * largest), key=self._worth)
        if self._numbers_a_part(best) and not self._part_of_its_title(best):
            return None, Left(best, Reason.PART, "its name says it is only a part")

        def rivals(other: VideoFile) -> bool:
            if copy_name(other) == copy_name(best) or self.unread(other) is Reason.NOT_A_VIDEO:
                return False
            if self.length(other) and self.length(best) and not self._runs_like(other, best):
                return other.size > best.size and same_name(other) != same_name(best)
            # A later posting explains the other, but not one much smaller than it.
            return best.size < WHOLE * other.size or (
                other.size * 2 >= best.size
                and self._parsed(other).revision == self._parsed(best).revision
            )

        if any(rivals(f) for f in group):
            return None, Left(best, Reason.AMBIGUOUS, "more than one video in it may be the one")
        return best, nothing

    def _part_of_its_title(self, file: VideoFile) -> bool:
        """Whether the "Part 1" or "1of2" in the name of *file* may be what its episode is called,
        for all that the title known here lacks it: the name gives the episode, and nothing says
        that it is half of one, as another part of it beside it, or how long it is known to run,
        else the show's other episodes do."""
        ids, length = self.episodes(file), self.length(file)
        if not isinstance(self.claim(file), tuple) or any(
            kind == "disc" for kind, _ in _markers(file.path.stem.lower())
        ):
            return False
        if any(
            part_numbers(f)
            for f in self.files
            if self.episodes(f) == ids and copy_name(f) != copy_name(file)
        ):
            return False
        had = self._elsewhere.library(ids)
        if had is not None and (not had or (length or 0) < SURE * had):
            return False  # nor does it take the place of a longer file, or of one not measured
        if not length:
            return True
        if not (whole := self._expected(file)):
            beside = [
                runs / len(held)
                for f in self.files
                if (held := self.episodes(f)) and held != ids and (runs := self.length(f))
            ]
            whole = (median(beside) if beside else self._elsewhere.usual() or 0) * len(ids)
        return length >= WHOLE * whole

    def _numbers_a_part(self, file: VideoFile) -> bool:
        """Whether the name of *file* numbers a part that no title of what it holds does."""
        ids = self.episodes(file)
        titled: Counter[tuple[str, str]] = Counter()
        for title in (
            *self._grab.titles,
            *(e.title for e in self._grab.episodes if e.id in ids and e.title),
        ):
            titled |= Counter(_markers(_TITLED.sub(r"part \1", title.lower())))
        # A season's folder may number a part of the season; a film's folder a part of the film.
        names = [file.path.stem.lower()] if self.claim(file) else copy_name(file).split("/")
        if self._kind == "movie":
            names.append(self._grab.release_title.lower())
        return any(Counter(_markers(name)) - titled for name in names)


def _named_aside(file: VideoFile) -> Reason | None:
    """SAMPLE or EXTRA for a file named as one."""
    if _SAMPLE_FOLDER.search(file.relative) or _SAMPLE_FILE.search(file.path.name):
        return Reason.SAMPLE
    if _EXTRAS_FOLDER.search(file.relative) or _EXTRAS_FILE.search(file.path.name):
        return Reason.EXTRA
    return None


# === Selection ===


def _lookup(
    episodes: Sequence[Episode], key: Callable[[Episode], object], wanted: Iterable[object]
) -> tuple[int, ...] | None:
    """The ids of the episodes *key* gives each of *wanted* for, one each; else None."""
    ids: list[int] = []
    for value in wanted:
        found = [e.id for e in episodes if key(e) == value]
        if len(found) != 1:
            return None
        ids.append(found[0])
    return tuple(sorted(set(ids)))


def _claim(parsed: ParsedSeries, episodes: Sequence[Episode]) -> tuple[int, ...] | Reason | None:
    """The grab's episodes a parsed file name names; None when it names no episode at all.

    Every numbering the name could be read in is tried. Reason.NOT_IN_GRAB when none gives
    episodes of the grab, and Reason.AMBIGUOUS when two give different ones.
    """
    if parsed.unparsed or not (parsed.episodes or parsed.absolute_episodes):
        return None
    options: set[tuple[int, ...]] = set()
    if parsed.episodes and len(parsed.seasons) == 1:
        season = parsed.seasons[0]
        places = [(season, n) for n in parsed.episodes]
        for key in (lambda e: (e.season, e.number), lambda e: (e.scene_season, e.scene_number)):
            ids = _lookup(episodes, key, places)
            if ids:
                options.add(ids)
    if parsed.absolute_episodes:
        for key in (lambda e: e.absolute, lambda e: e.scene_absolute):
            ids = _lookup(episodes, key, parsed.absolute_episodes)
            if ids:
                options.add(ids)
    if not options:
        return Reason.NOT_IN_GRAB
    if len(options) > 1:
        return Reason.AMBIGUOUS
    return options.pop()


def _grouped(
    videos: Videos, files: Sequence[VideoFile], grab: GrabMatch, flagged: list[Left]
) -> list[list[VideoFile]]:
    """*files* as groups that may each hold the same film or episodes, with those that hold
    nothing of the grab's, or cannot be told, flagged."""
    if grab.kind == "movie":
        return [list(files)]
    groups: dict[tuple[int, ...], list[VideoFile]] = defaultdict(list)
    for file in files:
        claim = videos.claim(file)
        if ids := videos.episodes(file):
            groups[ids].append(file)
        else:
            unread = videos.unread(file) if claim is None else None
            why = unread if unread is Reason.NOT_A_VIDEO else Reason.UNPARSED
            flagged.append(Left(file, claim if isinstance(claim, Reason) else why))
    if len(grab.episodes) == 1 and groups:
        # The largest names other episodes and none names this one: the job is for another.
        [fits] = groups.values()
        if max(files, key=lambda f: f.size) not in fits and not any(map(videos.claim, fits)):
            flagged += [Left(f, Reason.NOT_MAIN) for f in fits]
            return []
    return list(groups.values())


def select_files(
    files: Sequence[VideoFile],
    grab: GrabMatch,
    *,
    read: RuntimeReader = read_runtime,
    elsewhere: Elsewhere = NOWHERE,
) -> Selection:
    """Which of a finished job's *files* to import, and the episodes or movie each holds.

    A movie or a one-episode grab takes one file, whatever its name, but for one that names other
    episodes. Otherwise each file must name its episodes, and is flagged when it does not, when
    they are not the grab's, or when two files name some of the same ones; a multi-episode
    release whose one file names no episode is flagged, as the release name alone cannot tell
    one double episode from a pack cut short. Of the files that may each hold the same thing,
    Videos.choose takes one. One that could not be opened is chosen like any other where no
    runtime is known, but named in ``unchecked``.

    Where a person said that what it holds is the title's, no name or length speaks against that.

    When nothing is chosen, the samples and extras are flagged too, so a job never ends
    with nothing imported and nothing to look at.
    """
    videos = Videos(files, grab, read, elsewhere)
    skipped: list[Left] = []
    flagged: list[Left] = []
    kept: list[VideoFile] = []
    others: list[Left] = []
    said = grab.used
    for file in files:
        if other := None if said else videos.other_show(file):
            flagged.append(other)
        elif aside := videos.aside(file):
            skipped.append(Left(file, aside))
        elif videos.check(file) is SampleResult.SAMPLE:
            skipped.append(Left(file, Reason.SAMPLE))
        elif other := None if said else videos.other_title(file):
            others.append(other)
        elif longer := None if said else videos.far_longer(file):
            flagged.append(longer)
        else:
            kept.append(file)
    if grab.kind == "movie" or len(grab.episodes) == 1:
        # The largest is another title's and this one has no name: the job is for that other.
        largest = max((left.file.size for left in others), default=0)
        beside = [
            f
            for f in kept
            if f.size < largest and not videos.claim(f) and videos.named(f).named is Named.NOTHING
        ]
        flagged += [Left(f, Reason.NOT_MAIN) for f in beside]
        kept = [f for f in kept if f not in beside]
    flagged += others

    best: list[VideoFile] = []
    if not (grab.episodes or grab.movie_id is not None):
        flagged += [Left(file, Reason.NOT_IN_GRAB) for file in kept]
    elif kept:
        for group in _grouped(videos, kept, grab, flagged):
            one, rest = videos.choose(group)
            flagged += rest
            best += [one] if one is not None else []
    held = Counter(episode for file in best for episode in videos.episodes(file))
    twice = [f for f in best if any(held[e] > 1 for e in videos.episodes(f))]
    flagged += [Left(f, Reason.SAME_EPISODE) for f in twice]
    chosen = tuple(
        Chosen(
            f,
            videos.episodes(f),
            grab.movie_id if grab.kind == "movie" else None,
            videos.length(f),
        )
        for f in best
        if f not in twice
    )
    if not chosen:
        return Selection((), tuple(flagged + skipped), ())
    unchecked = (f.path for f in best if videos.check(f) is SampleResult.UNCHECKED)
    unproved = (f.path for f in best if videos.unproved(f))
    return Selection(
        chosen, tuple(flagged), tuple(skipped), frozenset(unchecked), frozenset(unproved)
    )
