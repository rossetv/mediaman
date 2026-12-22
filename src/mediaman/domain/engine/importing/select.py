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
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.importing.sample import (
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

    Symlinks are never followed and hidden files and folders are left out. An empty list
    means the job holds no video; a path that cannot be read raises instead (OSError, or
    UnsafeJobPath for a *root* that is a symlink), since that is a fault of ours, not the
    release's. Raises JobTooLarge past MAX_ENTRIES entries or MAX_DEPTH folders down, so a
    cut-short list is never taken for the whole job.
    """
    info = os.lstat(root)
    if stat.S_ISREG(info.st_mode):
        if root.suffix.lower() in VIDEO_EXTENSIONS and not _hidden(root.name):
            return [VideoFile(root, root.name, info.st_size)]
        return []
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
                if _hidden(entry.name):
                    continue
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    if depth >= MAX_DEPTH:
                        raise JobTooLarge(f"folders more than {MAX_DEPTH} deep in {root}")
                    folders.append((path, depth + 1))
                elif (
                    entry.is_file(follow_symlinks=False) and path.suffix.lower() in VIDEO_EXTENSIONS
                ):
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


# === Selection ===


def _is_named_sample(file: VideoFile, files: Sequence[VideoFile]) -> bool:
    """Named like a sample, with a larger video in the job to be the main one: a release
    whose only video is called ``Sample.mkv`` is that release."""
    named = _SAMPLE_FOLDER.search(file.relative) or _SAMPLE_FILE.search(file.path.name)
    return bool(named) and any(other.size > file.size for other in files)


def _is_extra(file: VideoFile, files: Sequence[VideoFile]) -> bool:
    """Named like an extra, with a larger video in the job, as for a sample: a film may be
    called ``the-interview.mkv``."""
    named = _EXTRAS_FOLDER.search(file.relative) or _EXTRAS_FILE.search(file.path.name)
    return bool(named) and any(other.size > file.size for other in files)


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


def _one_episode(
    files: Sequence[VideoFile], unread: dict[Path, Reason], grab: GrabMatch, flagged: list[Left]
) -> tuple[Chosen, ...]:
    """The largest file whose name does not name other episodes holds the grab's one episode,
    whatever else its name says; the rest are flagged. When the largest file of the job names
    other episodes and none names this one, the job is for another episode and nothing is taken."""
    episode_id = grab.episodes[0].id
    claims = {
        f.path: _claim(parse_series(Path(f.path.name).stem, grab.series_type), grab.episodes)
        for f in files
    }
    fits = [f for f in files if claims[f.path] in (None, (episode_id,))]
    named = any(claims[f.path] == (episode_id,) for f in files)
    for file in files:
        claim = claims[file.path]
        if file not in fits:
            flagged.append(Left(file, claim if isinstance(claim, Reason) else Reason.NOT_IN_GRAB))
    if not named and max(files, key=lambda f: f.size) not in fits:
        flagged += [Left(f, Reason.NOT_MAIN) for f in fits]
        return ()
    main = _largest(fits, unread, flagged)
    return () if main is None else (Chosen(main, episode_ids=(episode_id,)),)


def _each_file(
    files: Sequence[VideoFile], unread: dict[Path, Reason], grab: GrabMatch, flagged: list[Left]
) -> tuple[Chosen, ...]:
    """Each file mapped to the episodes its own name gives, among the grab's."""
    claims: dict[Path, tuple[int, ...]] = {}
    for file in files:
        claim = _claim(parse_series(Path(file.path.name).stem, grab.series_type), grab.episodes)
        if claim is None:
            flagged.append(Left(file, Reason.UNPARSED))
        elif isinstance(claim, Reason):
            flagged.append(Left(file, claim))
        else:
            claims[file.path] = claim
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


def _largest(
    files: Sequence[VideoFile], unread: dict[Path, Reason], flagged: list[Left]
) -> VideoFile | None:
    """The largest file, flagging the rest; None, with it flagged too, when its runtime could
    not be read or it is no video."""
    ordered = sorted(files, key=lambda f: f.size, reverse=True)
    main, rest = ordered[0], ordered[1:]
    for file in rest:
        flagged.append(Left(file, unread.get(file.path, Reason.NOT_MAIN)))
    if main.path in unread:
        flagged.append(Left(main, unread[main.path]))
        return None
    return main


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
    and extras by name. Then:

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
    special = grab.kind == "tv" and all(e.season == 0 for e in grab.episodes)
    full_hd = (
        parse_release(
            grab.release_title, "movie" if grab.kind == "movie" else "tv"
        ).quality.resolution
        >= 1080
    )
    for file in files:
        if _is_named_sample(file, files):
            skipped.append(Left(file, Reason.SAMPLE))
            continue
        if _is_extra(file, files):
            skipped.append(Left(file, Reason.EXTRA))
            continue
        result = detect_sample(file.path, runtime_min, special=special, full_hd=full_hd, read=read)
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
        if (main := _largest(kept, unread, flagged)) is not None:
            chosen = (Chosen(main, movie_id=grab.movie_id),)
    elif len(grab.episodes) == 1:
        chosen = _one_episode(kept, unread, grab, flagged)
    else:
        chosen = _each_file(kept, unread, grab, flagged)

    if not chosen:
        return Selection((), tuple(flagged + skipped), ())
    return Selection(chosen, tuple(flagged), tuple(skipped), frozenset(unchecked))
