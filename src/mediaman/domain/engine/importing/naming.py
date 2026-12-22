"""Where an imported file goes, and what it is called.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
src/NzbDrone.Core/Organizer/FileNameBuilder.cs, Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.

The names follow these formats:

* episode ``{Series Title}/Season {season}/{Series Title} - S{season:00}E{episode:00} -
  {Episode Title} {Quality Full}``, with a multi-episode file as ``S01E01-E03`` and a season 0 folder
  called ``Specials``; the year is in no episode name;
* movie ``{Movie Title} ({Release Year})/{Movie Title} {Release Year}``.

Characters a file system or a share refuses are replaced as Sonarr and Radarr replace them, a colon as ``-`` or
`` - ``, and every path component is cut to 255 bytes without splitting a UTF-8 character. The
part that gives way first is the title, so an episode's quality stays in its name.

A title that already has a folder (one migrated from Sonarr or Radarr) keeps it: the folder, and
a season folder already used, are taken as given and only checked to stay inside the root.

Everything here is pure: paths come back relative to the root folder as text, and no folder is
created or read. An episode whose title is still TBA is named with TBA and flagged
``rename_later`` so that it can be renamed once the title is known.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from mediaman.domain.engine.release.quality import Quality, Revision

#: Longest a file or folder name may be, in bytes, on the file systems that count bytes.
MAX_COMPONENT_BYTES = 255

_TBA = "TBA"
_ILLEGAL = str.maketrans(
    {"\\": "+", "/": "+", "<": "", ">": "", "?": "!", "*": "-", "|": "", '"': ""}
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SPACES = re.compile(r" {2,}")
#: A trailing "(2)", "Part 2" or "Pt. 2", which a two-part episode adds to a shared title.
_PART = re.compile(r"\s*(?:\(\d+\)|(?:Part|Pt\.?)\s?\d+)$", re.IGNORECASE)
_YEAR_SUFFIX = re.compile(r"\(\d{4}\)$")


class UnsafeFolder(ValueError):
    """A kept folder would leave the root folder, or is not a usable folder name."""


@dataclass(frozen=True)
class NamedEpisode:
    season: int
    number: int
    #: None or empty while the title is not known.
    title: str | None = None


@dataclass(frozen=True)
class Target:
    #: The title's folder below the root folder: the kept one, or the one built from the title.
    folder: str
    #: The file's path below the root folder, with "/" between components.
    relative_path: str
    #: True when the name holds TBA where an episode title is not yet known.
    rename_later: bool = False


def clean(name: str) -> str:
    """Replace what a path cannot hold, as Sonarr and Radarr do (a colon followed by a space is
    " - ")."""
    name = name.replace(": ", " - ").replace(":", "-").translate(_ILLEGAL)
    name = _SPACES.sub(" ", _CONTROL.sub("", name))
    return name.strip(" .")


def cut(text: str, limit: int = MAX_COMPONENT_BYTES) -> str:
    """The longest start of ``text`` that fits ``limit`` bytes in UTF-8, whole characters only."""
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def _fit(head: str, flex: str, tail: str, limit: int) -> str:
    """``head + flex + tail``, in ``limit`` bytes: ``flex`` is cut first, then the whole."""
    budget = limit - len(head.encode("utf-8")) - len(tail.encode("utf-8"))
    if budget < 1:
        return cut(head + flex + tail, limit).rstrip(" .") or "_"
    return head + cut(flex, budget).rstrip(" .") + tail


def _title_year(title: str, year: int | None) -> tuple[str, int | None]:
    """The cleaned title and the year to add to it, None when there is none or it is shown."""
    name = clean(title) or "_"
    if year is None or _YEAR_SUFFIX.search(name):
        return name, None
    return name, year


def _kept(path: str, *, single: bool = False) -> str:
    parts = path.split("/")
    while len(parts) > 1 and parts[-1] == "":
        parts.pop()
    bad = (
        path.startswith("/")
        or "\x00" in path
        or any(p in ("", ".", "..") for p in parts)
        or (single and len(parts) != 1)
    )
    if bad:
        raise UnsafeFolder(f"not a folder below the root: {path!r}")
    return "/".join(parts)


def _extension(extension: str) -> str:
    if "/" in extension or "\\" in extension or "\x00" in extension or len(extension) > 16:
        raise ValueError(f"not a file extension: {extension!r}")
    if extension and not extension.startswith("."):
        return "." + extension
    return extension


def _quality_full(quality: Quality, revision: Revision) -> str:
    if revision.is_repack:
        return f"{quality.name} Repack"
    if revision.version > 1:
        return f"{quality.name} Proper"
    return quality.name


def title_folder(title: str, year: int | None, tmdb_id: int) -> str:
    """The folder a new title gets, ``Title (Year) {tmdb-id}``: Plex reads the id in braces, and
    so takes the title for no other of its name."""
    base = " ".join(_UNSAFE.sub(" ", title).split()).strip(" .") or f"tmdb-{tmdb_id}"
    shown = f" ({year})" if year and not base.endswith(f"({year})") else ""
    tail = f"{shown} {{tmdb-{tmdb_id}}}"
    return cut(base, MAX_COMPONENT_BYTES - len(tail)).rstrip(" .") + tail


def series_folder(title: str) -> str:
    """The folder a new series gets, its title."""
    return _fit("", clean(title) or "_", "", MAX_COMPONENT_BYTES)


def movie_folder(title: str, year: int | None) -> str:
    """The folder a new movie gets, ``Title (Year)``."""
    name, shown = _title_year(title, year)
    return _fit("", name, "" if shown is None else f" ({shown})", MAX_COMPONENT_BYTES)


def season_folder_name(season: int) -> str:
    return "Specials" if season == 0 else f"Season {season}"


def _episode_code(episodes: Sequence[NamedEpisode]) -> str:
    first, last = episodes[0], episodes[-1]
    code = f"S{first.season:02d}E{first.number:02d}"
    return code if len(episodes) == 1 else f"{code}-E{last.number:02d}"


def _episode_title(titles: Sequence[str | None]) -> tuple[str, bool]:
    """The title for a file's episodes, and whether any of them is still unknown."""
    known = [t.strip() for t in titles if t and t.strip() and t.strip().upper() != _TBA]
    unknown = len(known) < len(titles)
    if not known:
        return _TBA, True
    parts = [_PART.sub("", t).strip() for t in known]
    if parts[0] and len(set(parts)) == 1:
        return parts[0], unknown
    return " + ".join(dict.fromkeys(known)), unknown


def episode_target(
    series_title: str,
    episodes: Sequence[NamedEpisode],
    quality: Quality,
    revision: Revision,
    extension: str,
    *,
    folder: str | None = None,
    season_folder: str | None = None,
) -> Target:
    """Where a file holding ``episodes`` (one season, in order) goes.

    ``folder`` is the series' folder when it already has one, and ``season_folder`` the name its
    season's files already sit in; both are kept as they are.
    """
    if not episodes or len({e.season for e in episodes}) != 1:
        raise ValueError("a file holds the episodes of one season, and at least one")
    ext = _extension(extension)
    series_dir = _kept(folder) if folder else series_folder(series_title)
    season_dir = _kept(season_folder, single=True) if season_folder else None
    season_dir = season_dir or season_folder_name(episodes[0].season)

    title, rename_later = _episode_title([e.title for e in episodes])
    head = f"{clean(series_title) or '_'} - {_episode_code(episodes)} - "
    stem = _fit(head, clean(title) or _TBA, f" {_quality_full(quality, revision)}", _stem_room(ext))
    return Target(series_dir, f"{series_dir}/{season_dir}/{stem}{ext}", rename_later)


def movie_target(
    title: str,
    year: int | None,
    extension: str,
    *,
    folder: str | None = None,
) -> Target:
    """Where a movie's file goes, named by title and year; ``folder`` is its folder when it
    already has one."""
    ext = _extension(extension)
    movie_dir = _kept(folder) if folder else movie_folder(title, year)
    name, shown = _title_year(title, year)
    stem = _fit("", name, "" if shown is None else f" {shown}", _stem_room(ext))
    return Target(movie_dir, f"{movie_dir}/{stem}{ext}")


def _stem_room(extension: str) -> int:
    return MAX_COMPONENT_BYTES - len(extension.encode("utf-8"))
