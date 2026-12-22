"""Match a finished download to its grab, and choose which of its files to import, for what.

A download is matched to its grab only by the tracking id mediaman gave the client when it
added the job. Names are never trusted for this: two releases can share one, and a job someone
else added has no tracking id at all.

Choosing the files is a pure decision over the files found and their runtimes. A file is
chosen only when it is clear what it holds; any doubt leaves it flagged for a person, since a
file filed as the wrong episode is worse than one not filed yet. Episode titles play no part,
so an episode still titled TBA is imported like any other.

The extras rules are adapted from Sonarr (https://github.com/Sonarr/Sonarr),
MediaFiles/DiskScanService.cs, Copyright (c) Team Sonarr, GPL-3.0.
"""

from __future__ import annotations

import os
import re
import sqlite3
import stat
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.importing.sample import (
    NotAVideo,
    RuntimeReader,
    SampleResult,
    detect_sample,
    read_runtime,
)
from mediaman.domain.engine.release.parse_tv import ParsedSeries, parse_series
from mediaman.domain.engine.release.parsed import parse_release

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
# "PT.5.1" is a language and its channels, not a part.
_PART = re.compile(
    r"(?<![a-z0-9])(?!pt\.\d\.[01](?![a-z0-9]))"
    r"(cd|disc|disk|part|pt)(?:[ ._-]?(\d{1,2})|[ ._-]([a-z]+))(?![a-z0-9])"
)
# What numbers the same thing under two names.
_KINDS = {"cd": "disc", "disk": "disc", "pt": "part"}
# A part number in the title's place, before the year.
_TITLE_PART = re.compile(
    r"(?<![a-z0-9])(?:part|pt)[ ._-]?[a-z0-9]+(?=[ ._(\[-]+(?:19|20)\d\d(?![a-z0-9]))"
)
_RESOLUTION = re.compile(r"(?<!\d)(?:480|576|720|1080|2160)[pi](?![a-z0-9])")
# 1of2, 2 of 3.
_OF = re.compile(r"(?<![a-z0-9])(\d{1,2})[ ._-]?of[ ._-]?(\d{1,2})(?![a-z0-9])")
# A bare a or b at the end of a name: film-a, film-b.
_LETTERED = re.compile(r"^(.*(?:[ ._()\[\]-]|\d))([ab])$")
_NUMBER_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_ROMAN = (
    "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x",
    "xi", "xii", "xiii", "xiv", "xv", "xvi", "xvii", "xviii", "xix", "xx",
)  # fmt: skip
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
    #: Every name a movie is known by.
    titles: tuple[str, ...] = ()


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
    #: One part of a split film or episode, which is never filed as the whole.
    PART = "part"
    #: One more copy of what is imported: it goes with the folder.
    DUPLICATE = "duplicate"
    #: A disc's image or files, or a large file of no known type: a video mediaman cannot place.
    DISC = "disc"
    #: Archives the client did not unpack.
    PACKED = "packed"


@dataclass(frozen=True)
class Chosen:
    file: VideoFile
    #: The episodes the file holds; several for a multi-episode file. Empty for a movie.
    episode_ids: tuple[int, ...] = ()
    movie_id: int | None = None


@dataclass(frozen=True)
class Left:
    file: VideoFile
    reason: Reason


@dataclass(frozen=True)
class Selection:
    chosen: tuple[Chosen, ...]
    #: Files left out that a person should look at.
    flagged: tuple[Left, ...]
    #: Samples and extras, left out as they should be.
    skipped: tuple[Left, ...]
    #: The files, chosen or not, that nothing shows to be a video.
    unchecked: frozenset[Path] = frozenset()


# === Job match ===


def find_grab(conn: sqlite3.Connection, job: DownloadJob) -> GrabMatch | None:
    """The grab *job* was added for, by its tracking id; None for a job mediaman did not add."""
    row = conn.execute(
        "SELECT id, kind, title_id, release_title, state FROM engine_grabs WHERE tracking_id = ?",
        (job.tracking_id,),
    ).fetchone()
    if row is None:
        return None
    grab_id = int(row["id"])
    if row["kind"] == "movie":
        item = conn.execute(
            "SELECT movie_id FROM engine_grab_items WHERE grab_id = ? AND movie_id IS NOT NULL",
            (grab_id,),
        ).fetchone()
        return GrabMatch(
            grab_id,
            "movie",
            row["title_id"],
            row["release_title"],
            row["state"],
            movie_id=None if item is None else int(item["movie_id"]),
            titles=tuple(
                r[0]
                for r in conn.execute(
                    "SELECT title FROM engine_movies WHERE id = ? UNION SELECT alias FROM"
                    " engine_title_aliases WHERE kind = 'movie' AND title_id = ?",
                    (row["title_id"], row["title_id"]),
                )
            ),
        )
    episodes = conn.execute(
        "SELECT e.id, e.season_number, e.episode_number, e.absolute_number, e.scene_season,"
        " e.scene_episode, e.scene_absolute FROM engine_grab_items i"
        " JOIN engine_episodes e ON e.id = i.episode_id WHERE i.grab_id = ?"
        " ORDER BY e.season_number, e.episode_number",
        (grab_id,),
    ).fetchall()
    series = conn.execute(
        "SELECT series_type FROM engine_series WHERE id = ?", (row["title_id"],)
    ).fetchone()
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
            )
            for e in episodes
        ),
        series_type="standard" if series is None else series["series_type"],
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


def _number(word: str) -> str | None:
    """The number *word* writes in figures, words or roman numerals; None for any other."""
    if word.isdigit():
        return str(int(word)) if int(word) else None
    for names in (_NUMBER_WORDS, _ROMAN):
        if word in names:
            return str(names.index(word) + 1)
    return None


def _markers(name: str) -> list[tuple[str, str]]:
    """What in the lower-case *name* numbers a part, as (the marker, its number)."""
    found = [
        (_KINDS.get(kind, kind), number)
        for kind, digits, word in _PART.findall(name)
        if (number := _number(digits or word))
    ]
    return found + [
        ("of", str(int(n))) for n, of in _OF.findall(name) if 0 < int(n) <= int(of) and int(of) > 1
    ]


def part_numbers(file: VideoFile) -> tuple[str, ...]:
    return tuple(number for _kind, number in _markers(copy_name(file)))


def _unnumbered(name: str) -> str:
    """*name* without its part numbers: what the parts of one video share."""
    name = _PART.sub(lambda m: m[1] if _number(m[2] or m[3]) else m[0], name)
    return _OF.sub(r"of\2", name)


def _is_split(file: VideoFile, files: Sequence[VideoFile]) -> bool:
    """Another file of the job has this one's name with another part number."""
    numbers = part_numbers(file)
    key = _unnumbered(copy_name(file))
    return bool(numbers) and any(
        _unnumbered(copy_name(other)) == key and part_numbers(other) != numbers for other in files
    )


def _other_half(file: VideoFile, files: Sequence[VideoFile]) -> VideoFile | None:
    """The file of the job that differs from this one only in a last a or b."""
    found = _LETTERED.match(copy_name(file))
    if found is None:
        return None
    name = found[1] + ("b" if found[2] == "a" else "a")
    return next((other for other in files if copy_name(other) == name), None)


def _length(file: VideoFile, read: RuntimeReader) -> float | None:
    try:
        return read(file.path)
    except NotAVideo:
        return None


def _about_as_long(one: VideoFile, other: VideoFile, read: RuntimeReader) -> bool:
    """Whether two videos run about as long as each other, told by size where a runtime cannot
    be read."""
    lengths = [_length(one, read), _length(other, read)]
    known = [length for length in lengths if length is not None]
    if len(known) < 2:
        known = [one.size, other.size]
    return min(known) >= 0.75 * max(known)


def _names_a_part(file: VideoFile, names: Sequence[str], *, full: bool) -> bool:
    """Whether a film's file says it is one part of it. A number the release's name or one of
    the film's titles carries, by the same kind of marker, is the film's, once; a disc's never
    is. So is a part number before the year in a file that is *full*, as long as the film."""
    titled: Counter[tuple[str, str]] = Counter()
    for text in names:
        titled |= Counter(m for m in _markers(text.lower()) if m[0] != "disc")
    # A folder and the file in it may both carry the film's name.
    for name in copy_name(file).split("/"):
        if full:
            name = _TITLE_PART.sub("", name)
        if Counter(_markers(name)) - titled:
            return True
    return False


def _is_whole(
    file: VideoFile,
    files: Sequence[VideoFile],
    grab: GrabMatch,
    runtime_min: int | None,
    read: RuntimeReader,
) -> bool:
    """Whether *file* is the whole of the film or episode it was chosen for, not one part of it.
    What cannot be told apart from a part is not the whole: half a film filed as the film would
    replace a whole one."""
    if _is_split(file, files):
        return False
    length = _length(file, read)
    expected = (runtime_min or 0) * 60
    timed = length is not None and expected > 0
    full = timed and length is not None and length >= 0.8 * expected
    half = _other_half(file, files)
    if half is not None and (not full or _about_as_long(file, half, read)):
        return False
    if grab.kind != "movie":
        # An episode's title may number a part, but never a disc, nor after the resolution.
        name = file.path.stem.lower()
        numbered = _markers(name)
        short = timed and length is not None and length < 0.65 * expected
        return not (
            any(kind == "disc" for kind, _n in numbered)
            or any(map(_markers, _RESOLUTION.split(name)[1:]))
            or (numbered and short)
        )
    if _names_a_part(file, (grab.release_title, *grab.titles), full=full):
        return False
    # Too short for the film, beside another video of its length, or of none that can be read: two parts of no known name.
    return not (
        timed
        and not full
        and any(
            same_name(other) != same_name(file)
            and other.size * 2 >= file.size
            and (_length(other, read) is None or _about_as_long(file, other, read))
            for other in files
        )
    )


def same_size(one: int, other: int) -> bool:
    """Whether two sizes are the same, or within a twentieth of each other."""
    return min(one, other) * 20 >= max(one, other) * 19


def _best_of(
    main: VideoFile, files: Sequence[VideoFile], unread: dict[Path, Reason], unchecked: set[Path]
) -> tuple[VideoFile, list[Left]]:
    """Of *main* and the files of *files* that go by its name, the one to import, a later
    posting before any other and then the largest, and the rest with why each is left. One of
    about the same size is a copy. Another name may be another cut."""
    found = [main] + [
        f
        for f in files
        if f != main
        and f.path not in unread
        and (f.path not in unchecked or main.path in unchecked)
        and part_numbers(f) == part_numbers(main)
        and same_name(f) == same_name(main)
    ]
    best = max(found, key=lambda f: (parse_release(f.path.name, "tv").revision, f.size))
    return best, [
        Left(f, Reason.DUPLICATE if same_size(f.size, best.size) else Reason.NOT_MAIN)
        for f in found
        if f != best
    ]


# === Selection ===


def is_named_sample(file: VideoFile, files: Sequence[VideoFile]) -> bool:
    """Named like a sample, beside a video more than twice its size to be the main one: a release
    whose only video is called ``Sample.mkv`` is that release."""
    named = _SAMPLE_FOLDER.search(file.relative) or _SAMPLE_FILE.search(file.path.name)
    return bool(named) and any(other.size > 2 * file.size for other in files)


def is_extra(file: VideoFile, files: Sequence[VideoFile]) -> bool:
    """Named like an extra, beside a video more than twice its size, as for a sample: a film may
    be called ``the-interview.mkv``."""
    named = _EXTRAS_FOLDER.search(file.relative) or _EXTRAS_FILE.search(file.path.name)
    return bool(named) and any(other.size > 2 * file.size for other in files)


def check_runtime(
    file: VideoFile, grab: GrabMatch, runtime_min: int | None, read: RuntimeReader
) -> SampleResult:
    """Whether *file* runs too short to be what *grab* is for, or is no video (detect_sample)."""
    release = parse_release(grab.release_title, "movie" if grab.kind == "movie" else "tv")
    return detect_sample(
        file.path,
        runtime_min,
        special=grab.kind == "tv" and all(e.season == 0 for e in grab.episodes),
        full_hd=release.quality.resolution >= 1080,
        read=read,
    )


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


def claim_of(
    file: VideoFile, episodes: Sequence[Episode], series_type: str
) -> tuple[int, ...] | Reason | None:
    """The episodes of *episodes* the file's name gives (see _claim)."""
    return _claim(parse_series(Path(file.path.name).stem, series_type), episodes)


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


def _one_episode(
    files: Sequence[VideoFile],
    unread: dict[Path, Reason],
    unchecked: set[Path],
    grab: GrabMatch,
    flagged: list[Left],
) -> tuple[Chosen, ...]:
    """The largest file whose name does not name other episodes holds the grab's one episode,
    whatever else its name says; the rest are flagged. When the largest file of the job names
    other episodes and none names this one, the job is for another episode and nothing is taken."""
    episode_id = grab.episodes[0].id
    claims = {f.path: claim_of(f, grab.episodes, grab.series_type) for f in files}
    fits = [f for f in files if claims[f.path] in (None, (episode_id,))]
    named = any(claims[f.path] == (episode_id,) for f in files)
    for file in files:
        claim = claims[file.path]
        if file not in fits:
            flagged.append(Left(file, claim if isinstance(claim, Reason) else Reason.NOT_IN_GRAB))
    if not named and max(files, key=lambda f: f.size) not in fits:
        flagged += [Left(f, Reason.NOT_MAIN) for f in fits]
        return ()
    best = _main(fits, unread, unchecked, flagged)
    return () if best is None else (Chosen(best, episode_ids=(episode_id,)),)


def _each_file(
    files: Sequence[VideoFile],
    unread: dict[Path, Reason],
    unchecked: set[Path],
    grab: GrabMatch,
    flagged: list[Left],
) -> tuple[Chosen, ...]:
    """Each file mapped to the episodes its own name gives, among the grab's."""
    claims: dict[Path, tuple[int, ...]] = {}
    for file in files:
        claim = claim_of(file, grab.episodes, grab.series_type)
        if claim is None:
            flagged.append(Left(file, Reason.UNPARSED))
        elif isinstance(claim, Reason):
            flagged.append(Left(file, claim))
        else:
            claims[file.path] = claim
    alike: dict[tuple[int, ...], list[VideoFile]] = defaultdict(list)
    for file in files:
        if file.path in claims and file.path not in unread:
            alike[claims[file.path]].append(file)
    for same in alike.values():
        # A file nothing shows to be a video is not the one to compare a good one with.
        main = max(same, key=lambda f: (f.path not in unchecked, f.size))
        for left in _best_of(main, same, unread, unchecked)[1]:
            flagged.append(left)
            del claims[left.file.path]
    by_episode: dict[int, list[Path]] = defaultdict(list)
    for path, ids in claims.items():
        for episode_id in ids:
            by_episode[episode_id].append(path)
    shared = {p for paths in by_episode.values() if len(paths) > 1 for p in paths}
    chosen: list[Chosen] = []
    for file in files:
        if file.path not in claims:
            continue
        if file.path in shared:
            flagged.append(Left(file, Reason.SAME_EPISODE))
        elif file.path in unread:
            flagged.append(Left(file, unread[file.path]))
        else:
            chosen.append(Chosen(file, episode_ids=claims[file.path]))
    return tuple(chosen)


def _main(
    files: Sequence[VideoFile],
    unread: dict[Path, Reason],
    unchecked: set[Path],
    flagged: list[Left],
) -> VideoFile | None:
    """The largest file, or a later posting of it, flagging the rest; None, with it flagged too,
    when its runtime could not be read or it is no video."""
    ordered = sorted(files, key=lambda f: f.size, reverse=True)
    main, rest = ordered[0], ordered[1:]
    for file in rest:
        flagged.append(Left(file, unread.get(file.path, Reason.NOT_MAIN)))
    if main.path in unread:
        flagged.append(Left(main, unread[main.path]))
        return None
    best, others = _best_of(main, files, unread, unchecked)
    left = {best, *(other.file for other in others)}
    flagged[:] = [f for f in flagged if f.file not in left] + others
    return best


def select_files(
    files: Sequence[VideoFile],
    grab: GrabMatch,
    *,
    runtime_min: int | None = None,
    read: RuntimeReader = read_runtime,
) -> Selection:
    """Which of a finished job's *files* to import, and the episodes or movie each holds.

    *runtime_min* is how long one episode, or the movie, runs; None or 0 when not known, and
    then no file is taken for a sample by its runtime, and one that could not be opened is
    chosen like any other but named in ``unchecked``. Samples are told by name or runtime,
    and extras by name. Of files that go by one name the latest posting stands for all. One part
    of a split film or episode is never taken. Then:

    - a movie takes its largest file, whatever its name;
    - a one-episode grab takes its largest file that does not name other episodes as that
      episode, whatever its name, and flags the rest;
    - otherwise each file must name its episodes, and is flagged when it does not, when they
      are not the grab's, or when two files name the same one. A file that names several
      episodes holds them all. A multi-episode release whose one file names no episode is
      flagged: the release name alone cannot tell one double episode from a pack cut short.

    When nothing is chosen, the samples and extras are flagged too, so a job never ends
    with nothing imported and nothing to look at.
    """
    skipped: list[Left] = []
    flagged: list[Left] = []
    kept: list[VideoFile] = []
    unread: dict[Path, Reason] = {}
    unchecked: set[Path] = set()
    for file in files:
        if is_named_sample(file, files):
            skipped.append(Left(file, Reason.SAMPLE))
            continue
        if is_extra(file, files):
            skipped.append(Left(file, Reason.EXTRA))
            continue
        result = check_runtime(file, grab, runtime_min, read)
        if result is SampleResult.SAMPLE:
            skipped.append(Left(file, Reason.SAMPLE))
            continue
        if result is SampleResult.INDETERMINATE:
            unread[file.path] = Reason.UNKNOWN_RUNTIME
        elif result is SampleResult.UNCHECKED:
            unchecked.add(file.path)
        elif result is SampleResult.NOT_A_VIDEO:
            unread[file.path] = Reason.NOT_A_VIDEO
        kept.append(file)

    # A file that is no video beside a good one of about its size is what an earlier download
    # of the same name left in the folder: it must not stand for this release.
    good = [f.size for f in kept if f.path not in unread and f.path not in unchecked]
    stale = [
        f
        for f in kept
        if unread.get(f.path) is Reason.NOT_A_VIDEO and max(good, default=0) >= f.size * 3 // 4
    ]
    flagged += [Left(f, Reason.NOT_A_VIDEO) for f in stale]
    kept = [f for f in kept if f not in stale]

    chosen: tuple[Chosen, ...] = ()
    if not kept:
        pass
    elif not (grab.episodes or grab.movie_id is not None):
        flagged += [Left(file, Reason.NOT_IN_GRAB) for file in kept]
    elif grab.kind == "movie":
        if (best := _main(kept, unread, unchecked, flagged)) is not None:
            chosen = (Chosen(best, movie_id=grab.movie_id),)
    elif len(grab.episodes) == 1:
        chosen = _one_episode(kept, unread, unchecked, grab, flagged)
    else:
        chosen = _each_file(kept, unread, unchecked, grab, flagged)

    parts = [c for c in chosen if not _is_whole(c.file, files, grab, runtime_min, read)]
    flagged += [Left(c.file, Reason.PART) for c in parts]
    chosen = tuple(c for c in chosen if c not in parts)

    if not chosen:
        return Selection((), tuple(flagged + skipped), ())
    return Selection(chosen, tuple(flagged), tuple(skipped), frozenset(unchecked))
