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
    r"|other|scenes|samples|shorts|trailers|theme[-_. ]music|backdrops)/",
    re.IGNORECASE,
)
_EXTRAS_FILE = re.compile(
    r"-(?:trailer|other|behindthescenes|deleted|featurette|interview|scene|short)\.[^.]+$",
    re.IGNORECASE,
)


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


# === Selection ===


def _is_extra(file: VideoFile) -> bool:
    return bool(_EXTRAS_FOLDER.search(file.relative) or _EXTRAS_FILE.search(file.path.name))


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


def _one_file(file: VideoFile, grab: GrabMatch, flagged: list[Left]) -> tuple[Chosen, ...]:
    """The only file of a one-episode grab holds that episode whatever its name, unless the
    name says other episodes."""
    episode_id = grab.episodes[0].id
    claim = _claim(parse_series(Path(file.path.name).stem, grab.series_type), grab.episodes)
    if claim is None or claim == (episode_id,):
        return (Chosen(file, episode_ids=(episode_id,)),)
    flagged.append(Left(file, claim if isinstance(claim, Reason) else Reason.NOT_IN_GRAB))
    return ()


def _each_file(
    files: Sequence[VideoFile], unknown: set[Path], grab: GrabMatch, flagged: list[Left]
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
        elif file.path in unknown:
            flagged.append(Left(file, Reason.UNKNOWN_RUNTIME))
        else:
            chosen.append(Chosen(file, episode_ids=claims[file.path]))
    return tuple(chosen)


def _main_movie(
    files: Sequence[VideoFile], unknown: set[Path], grab: GrabMatch, flagged: list[Left]
) -> tuple[Chosen, ...]:
    """The largest file, unless its runtime could not be read; the rest are flagged."""
    ordered = sorted(files, key=lambda f: f.size, reverse=True)
    main, rest = ordered[0], ordered[1:]
    for file in rest:
        flagged.append(
            Left(file, Reason.UNKNOWN_RUNTIME if file.path in unknown else Reason.NOT_MAIN)
        )
    if main.path in unknown:
        flagged.append(Left(main, Reason.UNKNOWN_RUNTIME))
        return ()
    return (Chosen(main, movie_id=grab.movie_id),)


def select_files(
    files: Sequence[VideoFile],
    grab: GrabMatch,
    *,
    runtime_min: int = 0,
    read: RuntimeReader = read_runtime,
) -> Selection:
    """Which of a finished job's *files* to import, and the episodes or movie each holds.

    *runtime_min* is how long one episode, or the movie, runs; 0 when not known. Samples are
    told by runtime and extras by name. Then:

    - a movie takes its largest file, whatever its name;
    - the one file left of a one-episode grab holds that episode, whatever its name, unless
      the name says other episodes;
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
    unknown: set[Path] = set()
    special = grab.kind == "tv" and all(e.season == 0 for e in grab.episodes)
    for file in files:
        if _is_extra(file):
            skipped.append(Left(file, Reason.EXTRA))
            continue
        result = detect_sample(file.path, runtime_min, special=special, read=read)
        if result is SampleResult.SAMPLE:
            skipped.append(Left(file, Reason.SAMPLE))
            continue
        if result is SampleResult.INDETERMINATE:
            unknown.add(file.path)
        kept.append(file)

    chosen: tuple[Chosen, ...] = ()
    if not kept:
        pass
    elif not (grab.episodes or grab.movie_id is not None):
        flagged += [Left(file, Reason.NOT_IN_GRAB) for file in kept]
    elif grab.kind == "movie":
        chosen = _main_movie(kept, unknown, grab, flagged)
    elif len(kept) == 1 and len(grab.episodes) == 1:
        if kept[0].path in unknown:
            flagged.append(Left(kept[0], Reason.UNKNOWN_RUNTIME))
        else:
            chosen = _one_file(kept[0], grab, flagged)
    else:
        chosen = _each_file(kept, unknown, grab, flagged)

    if not chosen:
        return Selection((), tuple(flagged + skipped), ())
    return Selection(chosen, tuple(flagged), tuple(skipped))
