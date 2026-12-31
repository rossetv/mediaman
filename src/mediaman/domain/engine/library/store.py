"""Titles the engine tracks: series, seasons, episodes, movies, their files and paths.

Plain SQL over the ``engine_`` tables. Value lists the schema does not check (kind,
series type, monitor_new) are checked here before anything is written. Every function
takes the connection first and uses ``sqlite3.Row`` rows; writes run in one transaction.

A title's path is relative to its root folder, and a file's relative_path is relative to
the title's folder.
"""

from __future__ import annotations

import contextlib
import json
import logging
import posixpath
import re
import sqlite3
from collections.abc import Collection, Iterable, Mapping
from datetime import date, timedelta
from typing import Any

from mediaman.domain.engine.library import plex_paths
from mediaman.domain.engine.state import IMPORT_STEPS, own_transaction
from mediaman.platform.db import write_transaction
from mediaman.platform.storage import folded

logger = logging.getLogger(__name__)

ROOT_KINDS = frozenset({"movie", "tv", "anime"})
SERIES_TYPES = frozenset({"standard", "anime"})
MONITOR_NEW = frozenset({"all", "future", "none"})

ALIAS_SOURCES = frozenset({"tmdb", "xem", "migrated", "user", "original", "country"})
# The kinds of root folder a title of each kind may live under.
_ROOT_KINDS_FOR = {"series": frozenset({"tv", "anime"}), "movie": frozenset({"movie"})}

_SERIES_FIELDS = frozenset(
    {
        "tvdb_id", "imdb_id", "tvmaze_id", "year", "original_language", "status",
        "numbering_source", "plex_library_id", "root_folder_id", "path", "profile_id",
        "profile_overrides", "monitored", "runtime_minutes",
    }
)  # fmt: skip
_MOVIE_FIELDS = frozenset(
    {
        "imdb_id", "year", "original_language", "plex_library_id", "root_folder_id",
        "path", "profile_id", "profile_overrides", "monitored", "runtime_minutes",
        "release_date",
    }
)  # fmt: skip
_EPISODE_FIELDS = frozenset(
    {
        "absolute_number", "scene_season", "scene_episode", "scene_absolute", "tmdb_episode_id",
        "tvdb_episode_id", "title", "air_date_utc", "aired_on", "runtime_minutes", "monitored",
    }
)  # fmt: skip

_TITLE_TABLES = {"series": "engine_series", "movie": "engine_movies"}
_FILE_FIELDS = (
    "size_bytes",
    "quality_source",
    "quality_resolution",
    "quality_modifier",
    "quality_name",
    "revision_version",
    "revision_real",
    "quality_known",
    "root_folder_id",
    "folder",
    "dolby_vision",
    "hdr",
    "languages",
    "release_group",
    "release_title",
    "imported_from_grab_id",
    "other_show",
    "other_show_state",
)


#: By the kind of a file: its table, that of what it is the file of, and the kind of its grabs.
_FILE_TABLES = {
    "episode": ("engine_episode_files", "engine_episodes", "tv"),
    "movie": ("engine_movie_files", "engine_movies", "movie"),
}


class TitleEvicted(Exception):
    """The movie, or a season of the episodes, a file is for was evicted."""


def _check(value: str, allowed: frozenset[str], what: str) -> str:
    if value not in allowed:
        raise ValueError(f"unknown {what}: {value!r}")
    return value


def _table(kind: str) -> str:
    try:
        return _TITLE_TABLES[kind]
    except KeyError:
        raise ValueError(f"unknown title kind: {kind!r}") from None


_FIXED_PROFILE_FIELDS = frozenset({"id", "name", "kind"})


def check_profile_overrides(conn: sqlite3.Connection, overrides: str | None) -> str | None:
    """Return *overrides* if it is empty or a JSON object of profile fields, else raise ValueError.

    The same rules the wanted-list read applies: an object, naming only profile fields
    other than id, name and kind.
    """
    if not overrides:
        return overrides
    try:
        changes = json.loads(overrides)
    except (TypeError, ValueError):
        raise ValueError(f"profile overrides are not valid JSON: {overrides!r}") from None
    if not isinstance(changes, dict):
        raise ValueError(f"profile overrides must be an object: {overrides!r}")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(engine_quality_profiles)")}
    unknown = set(changes) - (columns - _FIXED_PROFILE_FIELDS)
    if unknown:
        raise ValueError(f"unknown profile override fields: {sorted(unknown)}")
    return overrides


def _only(fields: Mapping[str, Any], allowed: frozenset[str]) -> None:
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"unknown fields: {sorted(unknown)}")


def _one(conn: sqlite3.Connection, sql: str, *params: Any) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(sql, params).fetchone()
    return row


def _insert(conn: sqlite3.Connection, table: str, values: Mapping[str, Any]) -> int:
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(values.values()))
    return int(cur.lastrowid or 0)


# --- Paths ---------------------------------------------------------------


def _has_control(text: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in text)


def clean_relative_path(relative: str) -> str:
    """Return *relative* normalised, or raise ValueError if it could leave its root."""
    if not relative or "\\" in relative or _has_control(relative):
        raise ValueError(f"bad title path: {relative!r}")
    if relative.startswith("/") or re.match(r"^[A-Za-z]:", relative):
        raise ValueError(f"title path must be relative: {relative!r}")
    parts = [p for p in relative.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError(f"title path escapes its root: {relative!r}")
    return "/".join(parts)


def add_root_folder(conn: sqlite3.Connection, kind: str, path: str, now: str) -> int:
    _check(kind, ROOT_KINDS, "root folder kind")
    if not path.startswith("/") or "\\" in path or _has_control(path) or ".." in path.split("/"):
        raise ValueError(f"root folder must be an absolute path: {path!r}")
    clean = "/" + "/".join(p for p in path.split("/") if p not in ("", "."))
    inside = clean.rstrip("/") + "/"
    with write_transaction(conn):
        for (other,) in conn.execute("SELECT path FROM engine_root_folders"):
            around = other.rstrip("/") + "/"
            if inside.startswith(around) or around.startswith(inside):
                raise ValueError(f"root folder {clean!r} overlaps the root folder {other!r}")
        return _insert(conn, "engine_root_folders", {"kind": kind, "path": clean, "added_at": now})


class RootFolderInUse(ValueError):
    """A root folder is still used by a library setting or a title."""


def list_root_folders(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM engine_root_folders ORDER BY id").fetchall()


def remove_root_folder(conn: sqlite3.Connection, root_folder_id: int) -> None:
    """Remove a root folder no library setting and no title uses.

    Raises LookupError if there is none, RootFolderInUse while something uses it.
    """
    with write_transaction(conn):
        if _one(conn, "SELECT id FROM engine_root_folders WHERE id = ?", root_folder_id) is None:
            raise LookupError(f"no root folder {root_folder_id}")
        for table in (
            "engine_library_settings",
            "engine_series",
            "engine_movies",
            "engine_episode_files",
            "engine_movie_files",
        ):
            # rationale: the table name is one of the constants above, never a caller value.
            used = _one(conn, f"SELECT 1 FROM {table} WHERE root_folder_id = ?", root_folder_id)
            if used is not None:
                raise RootFolderInUse("A library or a title still uses this folder.")
        headed = _one(
            conn,
            "SELECT 1 FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
            " WHERE g.root_folder_id = ? AND i.active = 1",
            root_folder_id,
        )
        if headed is not None:
            raise RootFolderInUse("A download is still headed for this folder.")
        conn.execute("DELETE FROM engine_root_folders WHERE id = ?", (root_folder_id,))


def _check_root(conn: sqlite3.Connection, kind: str, root_folder_id: int) -> None:
    row = _one(conn, "SELECT kind FROM engine_root_folders WHERE id = ?", root_folder_id)
    if row is None:
        raise ValueError(f"no root folder {root_folder_id}")
    if row["kind"] not in _ROOT_KINDS_FOR[kind]:
        raise ValueError(f"a {kind} cannot live under a {row['kind']} root folder")


def _check_location(conn: sqlite3.Connection, kind: str, values: dict[str, Any]) -> None:
    """Check a new title's root folder and path, and store the path cleaned."""
    root = values.get("root_folder_id")
    if root is not None:
        _check_root(conn, kind, root)
    if values.get("path") is not None:
        if root is None:
            raise ValueError("a title path needs the root folder it is relative to")
        values["path"] = clean_relative_path(values["path"])


def set_title_path(
    conn: sqlite3.Connection, kind: str, title_id: int, root_folder_id: int, relative: str
) -> None:
    """Store the title's root folder and its path inside it, once, relative. Where either
    changes, the title's files and downloads under way that took the old one keep it."""
    table = _table(kind)
    clean = clean_relative_path(relative)
    with write_transaction(conn):
        _check_root(conn, kind, root_folder_id)
        _keep_places(conn, kind, title_id, root_folder_id, clean)
        cur = conn.execute(
            f"UPDATE {table} SET root_folder_id = ?, path = ? WHERE id = ?",
            (root_folder_id, clean, title_id),
        )
        if cur.rowcount == 0:
            raise LookupError(f"no {kind} {title_id}")


def _keep_places(
    conn: sqlite3.Connection, kind: str, title_id: int, root_folder_id: int, relative: str
) -> None:
    """Write the title's present root folder and path, where they are about to change, into its
    file rows and active downloads that have none: those would else point at the new place."""
    was = _one(conn, f"SELECT root_folder_id, path FROM {_table(kind)} WHERE id = ?", title_id)
    if was is None or (was["root_folder_id"], was["path"]) == (root_folder_id, relative):
        return
    files, owner = (
        ("engine_movie_files", "movie_id")
        if kind == "movie"
        else ("engine_episode_files", "series_id")
    )
    conn.execute(
        f"UPDATE {files} SET root_folder_id = COALESCE(root_folder_id, ?),"
        f" folder = COALESCE(folder, ?) WHERE {owner} = ?",
        (was["root_folder_id"], was["path"], title_id),
    )
    conn.execute(
        "UPDATE engine_grabs SET root_folder_id = ? WHERE root_folder_id IS NULL AND kind = ?"
        " AND title_id = ? AND id IN (SELECT grab_id FROM engine_grab_items WHERE active = 1)",
        (was["root_folder_id"], "movie" if kind == "movie" else "tv", title_id),
    )


def _letters(folder: str) -> str:
    """The letters and figures alone of a folder's name."""
    return re.sub(r"[\W_]+", "", folded(folder))


def free_folder(
    conn: sqlite3.Connection,
    kind: str,
    root_folder_id: int,
    folder: str,
    *,
    year: int | None,
    tmdb_id: int,
    tvdb_id: int | None = None,
) -> str:
    """*folder*, which a new title is to get, with the title's year and then its id where another
    title, tracked or only in the library, has that folder already: two shows of one name would
    share their files' names too, and one's could take the place of the other's. A title the
    library has in a folder of its name, however its marks are written, stays in it. A folder
    is free only where it is so on every disk of the library."""
    taken = [
        posixpath.join(row["root"], row["rel"])
        for table in ("engine_series", "engine_movies")
        for row in conn.execute(
            f"SELECT r.path AS root, t.path AS rel FROM {table} t"
            " JOIN engine_root_folders r ON r.id = t.root_folder_id WHERE t.path IS NOT NULL"
        )
    ]
    # A file may lie elsewhere than its title does.
    taken += [
        row["path"]
        for row in conn.execute("SELECT path FROM engine_file_places WHERE path IS NOT NULL")
    ]
    mine: list[str] = []
    mapped = plex_paths.stored_mapper(conn)
    for row in conn.execute(
        "SELECT file_path, tmdb_id, tvdb_id, media_type, CAST(plex_library_id AS TEXT) AS library"
        " FROM media_items"
    ):
        own = (row["media_type"] == "movie") == (kind == "movie") and (
            row["tmdb_id"] == tmdb_id or (tvdb_id is not None and row["tvdb_id"] == tvdb_id)
        )
        if row["file_path"]:
            (mine if own else taken).append(mapped(row["library"], row["file_path"]))
    # A disk may tell neither letter cases nor accents' spellings apart.
    held = [folded(posixpath.normpath(path)) + "/" for path in taken]
    roots = _library_roots(conn, root_folder_id)
    # Room for what is added, in a name a disk takes.
    base = folder.encode()[:200].decode(errors="ignore").rstrip(" .")
    dated = [f"{base} ({year})"] if year and not folder.endswith(f"({year})") else []
    named = folder.removesuffix(f" {{tmdb-{tmdb_id}}}")
    names = {_letters(named), _letters(named.removesuffix(f" ({year})"))} - {""}
    has = [
        posixpath.normpath(p).removeprefix(above).split("/")
        for above in (posixpath.normpath(root) + "/" for root in roots)
        for p in mine
        if p.startswith(above)
    ]
    # What a film lies in, or what a show's episodes do, which may be the show's own folder.
    least = 2 if kind == "movie" else 1
    before = sorted({path[0] for path in has if len(path) >= least and _letters(path[0]) in names})
    for choice in (*before, folder, *dated):
        spots = [folded(posixpath.normpath(posixpath.join(r, choice))) + "/" for r in roots]
        if not any(path.startswith(at) for at in spots for path in held):
            return choice
    return f"{base} {{tmdb-{tmdb_id}}}"


def _library_roots(conn: sqlite3.Connection, root_folder_id: int) -> list[str]:
    """The root folder, and every other one of the libraries it is one of."""
    rows = conn.execute(
        "WITH libraries(id) AS ("
        "  SELECT plex_library_id FROM engine_library_settings WHERE root_folder_id = :root"
        "  UNION SELECT plex_library_id FROM engine_root_folders"
        "  WHERE id = :root AND plex_library_id IS NOT NULL)"
        " SELECT path FROM engine_root_folders WHERE id = :root OR id IN"
        "  (SELECT root_folder_id FROM engine_library_settings WHERE plex_library_id IN libraries)"
        " OR (plex_library_id IN libraries"
        "  AND disk_id IN (SELECT id FROM engine_disks WHERE shared = 1))",
        {"root": root_folder_id},
    )
    return [row["path"] for row in rows]


def get_title_path(conn: sqlite3.Connection, kind: str, title_id: int) -> str | None:
    """The title's full path (root joined with the relative path), or None if not set."""
    row = conn.execute(
        f"SELECT r.path AS root, t.path AS rel FROM {_table(kind)} t "
        "JOIN engine_root_folders r ON r.id = t.root_folder_id WHERE t.id = ?",
        (title_id,),
    ).fetchone()
    if row is None or row["rel"] is None:
        return None
    return posixpath.join(row["root"], clean_relative_path(row["rel"]))


# --- Series, seasons, episodes -------------------------------------------


def add_series(
    conn: sqlite3.Connection,
    *,
    tmdb_id: int,
    title: str,
    now: str,
    series_type: str = "standard",
    monitor_new: str = "all",
    **fields: Any,
) -> int:
    """Add a series; *fields* may hold tvdb_id, imdb_id, year, profile_id and the like."""
    _check(series_type, SERIES_TYPES, "series type")
    _check(monitor_new, MONITOR_NEW, "monitor_new")
    _only(fields, _SERIES_FIELDS)
    check_profile_overrides(conn, fields.get("profile_overrides"))
    values = {
        **fields,
        "tmdb_id": tmdb_id,
        "title": title,
        "series_type": series_type,
        "monitor_new": monitor_new,
        "added_at": now,
    }
    with write_transaction(conn):
        _check_location(conn, "series", values)
        return _insert(conn, "engine_series", values)


def get_series(conn: sqlite3.Connection, series_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_series WHERE id = ?", series_id)


def show_evicted(conn: sqlite3.Connection, series_id: int) -> bool:
    """Whether the show was evicted as a whole and not wanted whole again."""
    return (
        _one(conn, "SELECT 1 FROM engine_series WHERE id = ? AND evicted_whole = 1", series_id)
        is not None
    )


#: In engine_meta, each season of which some episodes alone were wanted while it was off: the
#: prefix, the series' id and the season's number. None listed later is wanted for that.
ALONE = "episodes_alone:"
#: In ``engine_meta``, before the table and this of a row in it: whether it was wanted when it let
#: go of its file, as it is again once that is back.
WAS_WANTED = "parted:wanted:"
# In engine_meta, each episode no longer wanted only because somebody deleted its file from the
# disk: the prefix and the episode's id. It says nothing of the rest of its season.
_DELETED = "episode_file_deleted:"


def note_deleted(conn: sqlite3.Connection, file_id: int) -> None:
    """Note the wanted episodes of the file as ones whose file somebody deleted."""
    with own_transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO engine_meta (key, value)"
            " SELECT ? || id, '1' FROM engine_episodes WHERE file_id = ? AND monitored = 1",
            (_DELETED, file_id),
        )


def _with_file_deleted(conn: sqlite3.Connection, series_id: int) -> set[int]:
    """The show's episodes ``note_deleted`` noted, but for those wanted again since."""
    conn.execute(
        "DELETE FROM engine_meta WHERE key IN"
        " (SELECT ? || id FROM engine_episodes WHERE series_id = ? AND monitored = 1)",
        (_DELETED, series_id),
    )
    rows = conn.execute(
        "SELECT e.id FROM engine_episodes e JOIN engine_meta m ON m.key = ? || e.id"
        " WHERE e.series_id = ?",
        (_DELETED, series_id),
    )
    return {row["id"] for row in rows}


def add_season(
    conn: sqlite3.Connection,
    series_id: int,
    season_number: int,
    monitored: bool = True,
    *,
    now: str | None = None,
) -> None:
    """Add a season. Given *now*, a season the source adds to a show evicted as a whole is
    evicted at *now* too, so nothing of it is wanted until a person wants the whole show."""
    with write_transaction(conn):
        evicted_at = now if now is not None and show_evicted(conn, series_id) else None
        conn.execute(
            "INSERT OR IGNORE INTO engine_seasons (series_id, season_number, monitored, evicted_at)"
            " VALUES (?, ?, ?, ?)",
            (series_id, season_number, int(monitored and evicted_at is None), evicted_at),
        )


def get_seasons(conn: sqlite3.Connection, series_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM engine_seasons WHERE series_id = ? ORDER BY season_number", (series_id,)
    ).fetchall()


def add_episode(
    conn: sqlite3.Connection,
    series_id: int,
    season_number: int,
    episode_number: int,
    **fields: Any,
) -> int:
    """Add an episode; *fields* may hold tmdb_episode_id, tvdb_episode_id, title, monitored…"""
    _only(fields, _EPISODE_FIELDS)
    values = {
        **fields,
        "series_id": series_id,
        "season_number": season_number,
        "episode_number": episode_number,
    }
    with write_transaction(conn):
        series = get_series(conn, series_id)
        if series is None:
            raise LookupError(f"no series {series_id}")
        add_season(conn, series_id, season_number, series["monitor_new"] != "none")
        return _insert(conn, "engine_episodes", values)


def get_episode(conn: sqlite3.Connection, episode_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_episodes WHERE id = ?", episode_id)


def list_episodes(conn: sqlite3.Connection, series_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM engine_episodes WHERE series_id = ? ORDER BY season_number, episode_number, id",
        (series_id,),
    ).fetchall()


# --- Movies --------------------------------------------------------------


def add_movie(
    conn: sqlite3.Connection, *, tmdb_id: int, title: str, now: str, **fields: Any
) -> int:
    _only(fields, _MOVIE_FIELDS)
    check_profile_overrides(conn, fields.get("profile_overrides"))
    values = {**fields, "tmdb_id": tmdb_id, "title": title, "added_at": now}
    with write_transaction(conn):
        _check_location(conn, "movie", values)
        return _insert(conn, "engine_movies", values)


def get_movie(conn: sqlite3.Connection, movie_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_movies WHERE id = ?", movie_id)


def set_title_runtime(
    conn: sqlite3.Connection, kind: str, title_id: int, minutes: int | None
) -> None:
    """Store a series' or movie's runtime in minutes; None leaves the stored one."""
    table = _table(kind)
    if minutes is not None:
        with write_transaction(conn):
            conn.execute(
                f"UPDATE {table} SET runtime_minutes = ? WHERE id = ?", (minutes, title_id)
            )


def set_title_profile(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    profile_id: int | None,
    overrides: str | None,
) -> None:
    """Replace a title's own profile (None for its library's) and its profile overrides.

    ValueError for an unknown profile or overrides that are not valid; LookupError when the
    title is not there.
    """
    table = _table(kind)
    check_profile_overrides(conn, overrides)
    with write_transaction(conn):
        if (
            profile_id is not None
            and _one(conn, "SELECT 1 FROM engine_quality_profiles WHERE id = ?", profile_id) is None
        ):
            raise ValueError(f"no quality profile {profile_id}")
        cur = conn.execute(
            f"UPDATE {table} SET profile_id = ?, profile_overrides = ? WHERE id = ?",
            (profile_id, overrides or None, title_id),
        )
        if cur.rowcount == 0:
            raise LookupError(f"no {kind} {title_id}")


def set_episodes_monitored(
    conn: sqlite3.Connection, episode_ids: Iterable[int], monitored: bool
) -> None:
    """Want, or stop wanting, each of these episodes; the seasons and the series keep their own flags."""
    with write_transaction(conn):
        conn.executemany(
            "UPDATE engine_episodes SET monitored = ? WHERE id = ?",
            [(int(monitored), episode_id) for episode_id in episode_ids],
        )


def delete_title(conn: sqlite3.Connection, kind: str, title_id: int) -> None:
    """Remove a title with its seasons, episodes and files, as when adding it did not finish."""
    table = _table(kind)
    with write_transaction(conn):
        conn.execute(f"DELETE FROM {table} WHERE id = ?", (title_id,))
        conn.execute(
            "DELETE FROM engine_title_aliases WHERE kind = ? AND title_id = ?", (kind, title_id)
        )


def runtime_minutes(
    conn: sqlite3.Connection, kind: str, title_id: int, episode_id: int | None = None
) -> int | None:
    """The runtime in minutes of a grab's title: a movie's, or an episode's own else its
    series'. *kind* is a grab's ("movie" or "tv") or a title table's ("movie" or "series").
    None when none is stored."""
    if kind == "movie":
        row = _one(conn, "SELECT runtime_minutes FROM engine_movies WHERE id = ?", title_id)
    else:
        _check(kind, frozenset({"series", "tv"}), "title kind")
        row = _one(
            conn,
            "SELECT COALESCE(e.runtime_minutes, s.runtime_minutes) AS runtime_minutes"
            " FROM engine_series s LEFT JOIN engine_episodes e"
            " ON e.id = ? AND e.series_id = s.id WHERE s.id = ?",
            episode_id,
            title_id,
        )
    return row["runtime_minutes"] if row else None


# --- Files ---------------------------------------------------------------


def _file_values(relative_path: str, now: str, fields: Mapping[str, Any]) -> dict[str, Any]:
    unknown = set(fields) - set(_FILE_FIELDS)
    if unknown:
        raise ValueError(f"unknown file fields: {sorted(unknown)}")
    size = fields.get("size_bytes", 0)
    if not isinstance(size, int) or size < 0:
        raise ValueError(f"bad file size: {size!r}")
    values: dict[str, Any] = {
        "relative_path": clean_relative_path(relative_path),
        "added_at": now,
        **fields,
    }
    if values.get("folder") is not None:
        values["folder"] = clean_relative_path(values["folder"])
    # A file given no quality at all is of unknown quality.
    if "quality_known" not in values and not any(
        values.get(f) is not None for f in ("quality_source", "quality_resolution", "quality_name")
    ):
        values["quality_known"] = 0
    return values


def _episode_series(conn: sqlite3.Connection, episode_ids: list[int]) -> int:
    """The one series the episodes belong to; raises when one is missing or they are of two."""
    if not episode_ids:
        raise ValueError("a file holds at least one episode")
    series: set[int] = set()
    for episode_id in episode_ids:
        episode = get_episode(conn, episode_id)
        if episode is None:
            raise LookupError(f"no episode {episode_id}")
        series.add(episode["series_id"])
    if len(series) > 1:
        raise ValueError("a file holds the episodes of one series")
    return series.pop()


def _ids(episode_ids: int | Iterable[int]) -> list[int]:
    return [episode_ids] if isinstance(episode_ids, int) else list(dict.fromkeys(episode_ids))


def _store_episode_file(
    conn: sqlite3.Connection, episode_ids: list[int], relative_path: str, now: str, fields: Any
) -> int:
    series_id = _episode_series(conn, episode_ids)
    values = _file_values(relative_path, now, fields)
    file_id = _insert(conn, "engine_episode_files", {**values, "series_id": series_id})
    conn.executemany(
        "UPDATE engine_episodes SET file_id = ? WHERE id = ?", [(file_id, e) for e in episode_ids]
    )
    return file_id


def _store_movie_file(
    conn: sqlite3.Connection, movie_id: int, relative_path: str, now: str, fields: Any
) -> int:
    if get_movie(conn, movie_id) is None:
        raise LookupError(f"no movie {movie_id}")
    values = _file_values(relative_path, now, fields)
    file_id = _insert(conn, "engine_movie_files", {**values, "movie_id": movie_id})
    conn.execute("UPDATE engine_movies SET file_id = ? WHERE id = ?", (file_id, movie_id))
    return file_id


def add_episode_file(
    conn: sqlite3.Connection,
    episode_ids: int | Iterable[int],
    relative_path: str,
    now: str,
    **fields: Any,
) -> int:
    """Store a file for one episode or several (a multi-episode file), all of one series,
    and make it the current file of each."""
    ids = _ids(episode_ids)
    with write_transaction(conn):
        return _store_episode_file(conn, ids, relative_path, now, fields)


def add_movie_file(
    conn: sqlite3.Connection, movie_id: int, relative_path: str, now: str, **fields: Any
) -> int:
    """Store a file for the movie and make it the movie's current file."""
    with write_transaction(conn):
        return _store_movie_file(conn, movie_id, relative_path, now, fields)


def is_evicted(
    conn: sqlite3.Connection, *, episode_ids: Iterable[int] = (), movie_id: int | None = None
) -> bool:
    """Whether the movie, or the season of any of the episodes, is evicted."""
    if movie_id is not None:
        row = _one(conn, "SELECT evicted_at FROM engine_movies WHERE id = ?", movie_id)
        if row is not None and row["evicted_at"] is not None:
            return True
    for episode_id in episode_ids:
        row = _one(
            conn,
            "SELECT 1 FROM engine_episodes e JOIN engine_seasons n"
            " ON n.series_id = e.series_id AND n.season_number = e.season_number"
            " WHERE e.id = ? AND n.evicted_at IS NOT NULL",
            episode_id,
        )
        if row is not None:
            return True
    return False


def _mark_replaced(conn: sqlite3.Connection, kind: str, old: Collection[int], file_id: int) -> None:
    """Have the files *old* that nothing has as its current one any more wait to be deleted, for
    the one that took their place."""
    files, titles, _ = _FILE_TABLES[kind]
    conn.executemany(
        f"UPDATE {files} SET replaced_by = ?1 WHERE id = ?2 AND id != ?1"
        f" AND NOT EXISTS (SELECT 1 FROM {titles} WHERE file_id = ?2)",
        [(file_id, old_id) for old_id in old],
    )


def _step_naming(
    conn: sqlite3.Connection, kind: str, file_id: int, but: int | None = None
) -> int | None:
    """The open import step, *but* one, that is to replace the file."""
    row = conn.execute(
        "SELECT s.id FROM engine_import_steps s JOIN engine_grabs g ON g.id = s.grab_id"
        f" WHERE s.old_file_id = ? AND g.kind = ? AND s.id IS NOT ? AND s.step IN {IMPORT_STEPS[:-1]}",
        (file_id, _FILE_TABLES[kind][2], but),
    ).fetchone()
    return None if row is None else int(row["id"])


def let_go(conn: sqlite3.Connection, kind: str, file_id: int, step_id: int) -> None:
    """Have a file an eviction no longer tracks wait to be deleted, unless an open import step
    but *step_id* is to replace it."""
    with write_transaction(conn):
        if _step_naming(conn, kind, file_id, but=step_id) is None:
            conn.execute(
                f"UPDATE {_FILE_TABLES[kind][0]} SET replaced_by = 0 WHERE id = ?", (file_id,)
            )


def _recorded_before(
    conn: sqlite3.Connection, table: str, relative_path: str, fields: Mapping[str, Any]
) -> int | None:
    grab_id = fields.get("imported_from_grab_id")
    if grab_id is None:
        return None
    row = _one(
        conn,
        f"SELECT id FROM {table} WHERE imported_from_grab_id = ? AND relative_path = ?",
        grab_id,
        clean_relative_path(relative_path),
    )
    return None if row is None else int(row["id"])


def record_episode_file(
    conn: sqlite3.Connection,
    episode_ids: Iterable[int],
    relative_path: str,
    now: str,
    *,
    old: Collection[int] = (),
    **fields: Any,
) -> int:
    """Record an imported file for its episodes, as add_episode_file does, in a transaction
    of its own that is committed when this returns. The files *old* it took the place of then
    wait to be deleted (``_mark_replaced``).

    Raises TitleEvicted, writing nothing, when the season of any of the episodes is
    evicted, and OpenTransactionError when the caller has a transaction open. Recording
    the same grab's file at the same path again links the row already there, so an import
    resumed after a crash does not store the file twice.
    """
    ids = _ids(episode_ids)
    with own_transaction(conn):
        if is_evicted(conn, episode_ids=ids):
            raise TitleEvicted("a season of this file's episodes was evicted")
        found = _recorded_before(conn, "engine_episode_files", relative_path, fields)
        if found is None:
            found = _store_episode_file(conn, ids, relative_path, now, fields)
        else:
            _episode_series(conn, ids)
            conn.executemany(
                "UPDATE engine_episodes SET file_id = ? WHERE id = ?", [(found, e) for e in ids]
            )
        _mark_replaced(conn, "episode", old, found)
        return found


def record_movie_file(
    conn: sqlite3.Connection,
    movie_id: int,
    relative_path: str,
    now: str,
    *,
    old: Collection[int] = (),
    **fields: Any,
) -> int:
    """Record an imported file for the movie: record_episode_file's rules, for a movie."""
    with own_transaction(conn):
        if is_evicted(conn, movie_id=movie_id):
            raise TitleEvicted(f"movie {movie_id} was evicted")
        found = _recorded_before(conn, "engine_movie_files", relative_path, fields)
        if found is None:
            found = _store_movie_file(conn, movie_id, relative_path, now, fields)
        else:
            conn.execute("UPDATE engine_movies SET file_id = ? WHERE id = ?", (found, movie_id))
        _mark_replaced(conn, "movie", old, found)
        return found


def get_episode_file(conn: sqlite3.Connection, file_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_episode_files WHERE id = ?", file_id)


def get_movie_file(conn: sqlite3.Connection, file_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_movie_files WHERE id = ?", file_id)


def remove_file(conn: sqlite3.Connection, kind: str, file_id: int) -> None:
    """Delete a file row (kind ``"episode"`` or ``"movie"``) once it is no longer current; one
    a film or episode was parted from stays.

    A replaced file's row stays until the file is deleted on disk; this is the call that
    then drops the row. A file still linked as current is refused, and so is one an import
    not yet through still names as the file it replaces. What it replaced itself and is not
    deleted yet then waits for the file that replaced this one, if any.
    """
    if kind not in _FILE_TABLES:
        raise ValueError(f"unknown file kind: {kind!r}")
    files, titles, _ = _FILE_TABLES[kind]
    with write_transaction(conn):
        if conn.execute(f"SELECT 1 FROM {titles} WHERE file_id = ?", (file_id,)).fetchone():
            raise ValueError(f"file {file_id} is still the current file")
        if (step := _step_naming(conn, kind, file_id)) is not None:
            raise ValueError(f"file {file_id} is still named by import step {step}")
        parted = "SELECT 1 FROM engine_parted_files WHERE kind = ? AND file_id = ?"
        if conn.execute(parted, (kind, file_id)).fetchone():
            return
        conn.execute(
            f"UPDATE {files} SET replaced_by = COALESCE("
            f"(SELECT replaced_by FROM {files} WHERE id = ?1), 0) WHERE replaced_by = ?1",
            (file_id,),
        )
        conn.execute(f"DELETE FROM {files} WHERE id = ?", (file_id,))


def unknown_quality_at_cutoff(file_row: sqlite3.Row) -> bool:
    """True for a file whose quality is unknown: it counts as at cutoff, never upgraded."""
    return not file_row["quality_known"]


# --- Aliases -------------------------------------------------------------


def normalise_alias(alias: str) -> str:
    """The form aliases are matched by: lower case, letters and digits only."""
    return re.sub(r"[\W_]+", "", alias.casefold())


def add_alias(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    alias: str,
    source: str,
    season_number: int | None = None,
) -> None:
    """Add an alias for a series or movie; the same alias twice is kept once."""
    table = _table(kind)
    _check(source, ALIAS_SOURCES, "alias source")
    normalised = normalise_alias(alias)
    if not normalised:
        raise ValueError(f"alias has nothing to match on: {alias!r}")
    with write_transaction(conn):
        if _one(conn, f"SELECT 1 FROM {table} WHERE id = ?", title_id) is None:
            raise LookupError(f"no {kind} {title_id}")
        conn.execute(
            "INSERT OR IGNORE INTO engine_title_aliases"
            " (kind, title_id, alias, alias_normalised, season_number, source)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (kind, title_id, alias, normalised, season_number, source),
        )


# --- Refresh -------------------------------------------------------------

# What a source says about an episode's place in the numbering. Locked for every episode of
# a frozen series; an episode with a file only takes what it never had.
_NUMBER_FIELDS = (
    "absolute_number",
    "scene_season",
    "scene_episode",
    "scene_absolute",
)
_INFO_FIELDS = ("title", "air_date_utc", "aired_on", "runtime_minutes")
_ID_FIELDS = ("tvdb_episode_id", "tmdb_episode_id")
_ID_COLUMNS = ("tmdb_episode_id", "tvdb_episode_id")


_AT_NUMBER = "FROM engine_episodes WHERE series_id = ? AND season_number = ? AND episode_number = ?"


def _place(row: sqlite3.Row | Mapping[str, Any]) -> tuple[int, int]:
    return row["season_number"], row["episode_number"]


def _with_id(rows: Collection[sqlite3.Row], ep: Mapping[str, Any]) -> list[sqlite3.Row]:
    """The rows with the source item's TMDB id, else those with its TVDB id."""
    for column in _ID_COLUMNS:
        if ep.get(column) is not None and (found := [r for r in rows if r[column] == ep[column]]):
            return found
    return []


def _ids_in(items: Iterable[Mapping[str, Any]]) -> set[tuple[str, int]]:
    return {(c, ep[c]) for ep in items for c in _ID_COLUMNS if ep.get(c) is not None}


def _match_by_id(
    rows: list[sqlite3.Row], items: list[Mapping[str, Any]]
) -> tuple[list[tuple[sqlite3.Row, Mapping[str, Any]]], list[Mapping[str, Any]], set[int]]:
    """Pair each source item with a row by episode id; return (pairs, new items, ids of the rows
    the source has). Rows sharing an id are told apart by their season and episode number; one
    that cannot be told apart from another so is in no pair."""
    claimed: set[int] = set()
    pairs: list[tuple[sqlite3.Row, Mapping[str, Any]]] = []

    def pair(ep: Mapping[str, Any], *, same_number: bool) -> bool:
        """Whether *ep* has a row, which is told as well where it can be."""
        found = _with_id([r for r in rows if r["id"] not in claimed], ep)
        if same_number:
            found = [r for r in found if _place(r) == _place(ep)][:1]
        if len(found) == 1:
            claimed.add(found[0]["id"])
            pairs.append((found[0], ep))
        return bool(found)

    left = [ep for ep in items if not pair(ep, same_number=True)]
    new = [ep for ep in left if not pair(ep, same_number=False)]
    listed = _ids_in(items)
    return (
        pairs,
        new,
        claimed | {r["id"] for r in rows if any((c, r[c]) in listed for c in _ID_COLUMNS)},
    )


#: The numbers in the name an import gives a file: "Show - S01E02 - Title", "Show - S01E02-E03 - …".
_FILED_AS = re.compile(r" - S(\d+)E(\d+)(?:-E(\d+))? - ")


def _filed_as(file: sqlite3.Row) -> set[tuple[int, int]]:
    """The numbers *file* was imported for; none of one that was here before, whose name may follow
    another count than the source's."""
    named = _FILED_AS.search(posixpath.basename(file["relative_path"]))
    if file["imported_from_grab_id"] is None or named is None:
        return set()
    season, first = int(named[1]), int(named[2])
    return {(season, n) for n in range(first, int(named[3] or first) + 1)}


def _by_number(
    conn: sqlite3.Connection, series_id: int, held: set[int]
) -> tuple[list[sqlite3.Row], dict[tuple[int, int], sqlite3.Row]]:
    """The series' rows as they were, and the one of each number, with every file at the number it
    was imported for. Of two rows at one number the one with the better picture stays."""
    files = {
        f["id"]: f
        for f in conn.execute(
            "SELECT * FROM engine_episode_files WHERE series_id = ?", (series_id,)
        )
    }
    rows = list_episodes(conn, series_id)
    astray: dict[int, tuple[set[tuple[int, int]], int]] = {}
    for row in rows:
        numbers = _filed_as(files[row["file_id"]]) if row["file_id"] is not None else None
        if numbers and _place(row) not in numbers:
            astray[row["file_id"]] = numbers, row["monitored"]
            conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE id = ?", (row["id"],))
    for file_id, (numbers, monitored) in astray.items():
        for season, number in numbers - {_place(r) for r in rows if r["file_id"] == file_id}:
            home = add_episode(conn, series_id, season, number, monitored=monitored)
            conn.execute("UPDATE engine_episodes SET file_id = ? WHERE id = ?", (file_id, home))
    if astray:
        rows = list_episodes(conn, series_id)

    def worth(row: sqlite3.Row) -> tuple[bool, int, int, bool, bool]:
        file = files.get(row["file_id"])
        size = (file["quality_resolution"] or 0, file["size_bytes"] or 0) if file else (0, 0)
        return file is not None, *size, row["id"] in held, bool(row["monitored"])

    # Its step names one file alone of those it replaces: no other is lost track of meanwhile.
    importing = _one(
        conn,
        "SELECT 1 FROM engine_import_steps s JOIN engine_grabs g ON g.id = s.grab_id"
        f" WHERE g.kind = 'tv' AND g.title_id = ? AND s.step IN {IMPORT_STEPS[:-1]}",
        series_id,
    )
    at: dict[tuple[int, int], sqlite3.Row] = {}
    for row in sorted(rows, key=worth, reverse=True):
        best = at.setdefault(_place(row), row)
        if best is row:
            continue
        # Of two downloads under way for one number the first is as good as the other.
        conn.execute(
            "UPDATE engine_grab_items SET active = 0 WHERE episode_id = ?1 AND active = 1"
            " AND EXISTS (SELECT 1 FROM engine_grab_items WHERE episode_id = ?2 AND active = 1)",
            (row["id"], best["id"]),
        )
        _take_over(conn, row["id"], best["id"])
        if row["file_id"] is not None and importing is None:
            # Refused where another number has it too.
            with contextlib.suppress(ValueError):
                remove_file(conn, "episode", row["file_id"])
    return rows, at


def _reissue_key(title: str | None, air_date: str | None) -> tuple[str, str] | None:
    """What a reissued episode keeps: its title and air date. None when either is missing."""
    name = normalise_alias(title or "")
    day = (air_date or "")[:10]
    return (name, day) if name and day else None


def _was_reissued(key: tuple[str, str] | None, reissued: set[tuple[str, str]]) -> bool:
    """Whether *key* is one of *reissued*, a day either way counting as the same day: a stored
    UTC time and a source's local date for one airing can fall on different days."""
    if key is None:
        return False
    name, day = key
    try:
        at = date.fromisoformat(day)
    except ValueError:
        return key in reissued
    return any((name, (at + timedelta(days=d)).isoformat()) in reissued for d in (-1, 0, 1))


def _keeps_air_time(stored: str | None, given: str | None) -> bool:
    """Whether a stored air time outlives a bare date for about the same day.

    A bare date can only mean the source has no time of day to give, so it must not undo a
    time another source gave; a date more than a day from the stored time replaces it.
    """
    if not stored or not given or len(stored) <= len("YYYY-MM-DD") or len(given.strip()) != 10:
        return False
    return _within_a_day(stored, given)


def _within_a_day(one: str, other: str) -> bool:
    try:
        return (
            abs((date.fromisoformat(one[:10]) - date.fromisoformat(other.strip()[:10])).days) <= 1
        )
    except ValueError:
        return False


def _loses_its_night(stored: str | None, ep: Mapping[str, Any]) -> bool:
    """Whether the night an episode is stored to have aired no longer holds, where the source's
    item *ep* gives none: it aired on another day, or that night is only the day the source gives,
    which the item says is unsure."""
    given = ep.get("air_date_utc")
    if not stored or not given or ep.get("aired_on"):
        return False
    return not _within_a_day(stored, given) or ("aired_on" in ep and stored == given[:10])


#: On a row of a frozen series under the source's number, which its stored numbers do not lead to:
#: it is wanted as any other, and is no proof of how the series is numbered.
BESIDE = "numbered as the source has it, beside the stored numbers"


def _given(ep: Mapping[str, Any], names: Iterable[str]) -> dict[str, Any]:
    """The fields the source gave a value for; a None never overwrites a stored value."""
    return {f: ep[f] for f in names if ep.get(f) is not None}


def _details(known: sqlite3.Row | None, ep: Mapping[str, Any]) -> dict[str, Any]:
    """The source's *ep*, with what is stored of that episode, in *known*, where it gives no
    value."""
    fields = (*_INFO_FIELDS, *_ID_FIELDS, *_NUMBER_FIELDS)
    stored = dict.fromkeys(fields) if known is None else {f: known[f] for f in fields}
    given = _given(ep, fields)
    if _keeps_air_time(stored["air_date_utc"], given.get("air_date_utc")):
        del given["air_date_utc"]
    if _loses_its_night(stored["aired_on"], ep):
        given["aired_on"] = None
    return stored | given


def held_episodes(conn: sqlite3.Connection, series_id: int) -> set[int]:
    """The series' episodes a download is under way for, or waits to be imported."""
    return {
        r[0]
        for r in conn.execute(
            "SELECT i.episode_id FROM engine_grab_items i"
            " JOIN engine_episodes e ON e.id = i.episode_id"
            " WHERE i.active = 1 AND e.series_id = ?",
            (series_id,),
        )
    }


# The episodes of a series whose absolute numbers count. One the source lacks counts only where
# it matters what is downloaded or on disk.
_HOLDS_ABSOLUTE = (
    "series_id = ? AND season_number > 0 AND absolute_number IS NOT NULL"
    " AND (gone_from_source_at IS NULL OR file_id IS NOT NULL OR monitored = 1)"
)


def refresh_episodes(
    conn: sqlite3.Connection,
    series_id: int,
    episodes: Iterable[Mapping[str, Any]],
    now: str,
    *,
    untied: Collection[tuple[int, int]] | None = (),
) -> None:
    """Bring the series' episodes in line with the source's list.

    A number has one row, and its file and downloads never leave it: when the source moves an
    episode, the row at its new number is that episode's, and what was fetched for the old number
    is whichever episode's the source has there. An episode at a number with no row is new.

    An episode that moved is wanted if it was and, in another season, that is. In a season that is
    off it keeps its wish, which the season holds back, and has it again where it goes next.

    Each item carries season_number, episode_number and a tmdb_episode_id or tvdb_episode_id. A
    value the source leaves as None never replaces the one stored of that episode. Of two items at
    one number the first counts, one that is stored before one that is not.

    A frozen series' items are matched by those ids instead, and its numbers never change once
    given, but for those the plan marks ``renumbers``, which have no file and no download under
    way (where one has by now, none of them moves). Its refresh adds an item whose ids match no
    row only when it is marked ``frozen_new`` (plan_refresh marks a new episode that follows the
    stored ones) and no row holds its number.

    An item's ``disputed`` says whether a second source numbers it differently; it is kept, and
    holds nothing back. None (or missing) means they were not compared.

    A number the source no longer lists has gone_from_source_at set: it keeps its file, and is
    not looked for (see ``wanted``) unless the source has it again. It goes where its
    episode is listed elsewhere and nothing was fetched for it. One of *untied*, where the source's
    episode could be tied to no stored one, is listed; None says the source's answer may not be
    whole, and then none is found gone. A new episode with the title and air date of an unlisted
    episode of an evicted season is that episode reissued, and starts unmonitored, as does a new
    special (season 0).

    An empty list changes nothing: it is more likely a failed lookup than a series
    with no episodes left. A missing series raises LookupError.
    """
    items = list(episodes)
    for ep in items:
        if ep.get("tmdb_episode_id") is None and ep.get("tvdb_episode_id") is None:
            raise ValueError("a refreshed episode needs a tmdb or tvdb episode id")
    with write_transaction(conn):
        series = get_series(conn, series_id)
        if series is None:
            raise LookupError(f"no series {series_id}")
        if not items:
            return
        frozen = series["numbering_source"] == "frozen"
        evicted = {
            r["season_number"]
            for r in conn.execute(
                "SELECT season_number FROM engine_seasons WHERE series_id = ? AND evicted_at IS NOT NULL",
                (series_id,),
            )
        }
        held = held_episodes(conn, series_id)
        if frozen:
            rows = list_episodes(conn, series_id)
            pairs, new, seen = _match_by_id(rows, items)
        else:
            stored, at = _by_number(conn, series_id, held)
            rows = list(at.values())
            items = _one_a_number(rows, items)
            pairs = [(at[_place(ep)], ep) for ep in items if _place(ep) in at]
            new = [ep for ep in items if _place(ep) not in at]
            seen = {row["id"] for row, _ in pairs}
        # The plan gives a number that is freed to another: all of them move, or none does.
        renumbers = not any(
            ep.get("renumbers")
            and _place(row) != (ep["season_number"], ep["episode_number"])
            and (row["file_id"] is not None or row["id"] in held or row["numbering_settled"])
            for row, ep in pairs
        )

        def known(ep: Mapping[str, Any], row: sqlite3.Row | None = None) -> sqlite3.Row | None:
            """What is stored of the source's *ep*: in *row* if that has it, else in another."""
            if row is not None and _with_id([row], ep):
                return row
            # A number the source has no longer still tells of the episode that was there.
            others = [] if frozen else _with_id(stored, ep)
            return min(others, key=lambda r: r["gone_from_source_at"] is not None, default=None)

        def is_wanted(ep: Mapping[str, Any], season: int) -> bool:
            """Whether the show's own wish for new episodes takes in *ep*."""
            policy = series["monitor_new"]
            ahead = policy == "future" and (ep.get("air_date_utc") or "") > now
            return (policy == "all" or ahead) and season != 0 and season not in evicted

        switched_off = {
            r["season_number"]
            for r in conn.execute(
                "SELECT season_number FROM engine_seasons WHERE series_id = ? AND monitored = 0",
                (series_id,),
            )
        }
        deleted = _with_file_deleted(conn, series_id)
        unwanted = {
            r["season_number"] for r in rows if not r["monitored"] and r["id"] not in deleted
        }
        for row, item in pairs:
            ep = item
            if ep.get("renumbers") and not renumbers:
                season, number = _place(row)
                ep = {**ep, "season_number": season, "episode_number": number}
            season, number = ep["season_number"], ep["episode_number"]
            details = _details(known(ep, row), ep)
            sets: dict[str, Any] = {f: details[f] for f in _INFO_FIELDS}
            renumbered = False
            if frozen:
                # Filling in an id it lacks renumbers nothing, and ties it on later refreshes.
                # So does the absolute number an episode was added without.
                lacks = [f for f in (*_ID_FIELDS, "absolute_number") if row[f] is None]
                sets |= _given(ep, lacks)
                if renumbers and ep.get("renumbers"):
                    sets |= {"season_number": season, "episode_number": number}
                    sets["review_reason"] = None
                    add_season(conn, series_id, season, series["monitor_new"] != "none", now=now)
                    renumbered = _place(row) != (season, number)
            else:
                sets |= {f: details[f] for f in _ID_FIELDS}
                # What a download under way was fetched by stands until it is over.
                if row["id"] not in held:
                    sets |= {f: details[f] for f in _NUMBER_FIELDS}
            if ep.get("disputed") is not None:
                sets["source_disputed"] = bool(ep["disputed"])
            if (
                renumbered
                and row["season_number"] != season
                and (row["season_number"] in switched_off or season in evicted)
            ):
                # What a person wants of the season it was in, they want of it here.
                sets["monitored"] = 0
            sets["gone_from_source_at"] = None
            # Only what differs, so a long show's refresh does not write every row of it.
            sets = {k: v for k, v in sets.items() if row[k] != v}
            if sets:
                columns = ", ".join(f"{k} = ?" for k in sets)
                conn.execute(
                    f"UPDATE engine_episodes SET {columns} WHERE id = ?",
                    (*sets.values(), row["id"]),
                )
        for season in {row["season_number"] for row, ep in pairs if ep.get("renumbers")}:
            # The season of a number that was never one, with nothing left in it.
            conn.execute(
                "DELETE FROM engine_seasons WHERE series_id = ? AND season_number = ?"
                " AND evicted_at IS NULL AND NOT EXISTS (SELECT 1 FROM engine_episodes e"
                " WHERE e.series_id = engine_seasons.series_id"
                " AND e.season_number = engine_seasons.season_number)",
                (series_id, season),
            )
        reissued: set[tuple[str, str]] = set()
        unlisted = [row for row in rows if row["id"] not in seen]
        elsewhere = set() if frozen or untied is None else _ids_in(items)
        moves = 0 if frozen else sum(not _with_id([row], ep) for row, ep in pairs)
        for row in unlisted:
            if (
                row["file_id"] is None
                and row["id"] not in held
                and any((c, row[c]) in elsewhere for c in _ID_COLUMNS)
            ):
                conn.execute("DELETE FROM engine_episodes WHERE id = ?", (row["id"],))
            if _place(row) in (untied or ()):
                conn.execute(
                    "UPDATE engine_episodes SET gone_from_source_at = NULL WHERE id = ?",
                    (row["id"],),
                )
            elif row["gone_from_source_at"] is None and untied is not None:
                moves += not frozen
                # An earlier settling was of something else.
                conn.execute(
                    "UPDATE engine_episodes SET gone_from_source_at = ?, numbering_settled = 0"
                    " WHERE id = ?",
                    (now, row["id"]),
                )
            key = _reissue_key(row["title"], row["air_date_utc"])
            if row["season_number"] in evicted and key is not None:
                reissued.add(key)
        alone = {
            season
            for season in {ep["season_number"] for ep in items}
            if _one(conn, "SELECT 1 FROM engine_meta WHERE key = ?", f"{ALONE}{series_id}:{season}")
        }
        # Of a show whose later seasons nobody wants, a season wanted to its last episode still is
        # as it grows, but where only some episodes of it were asked for.
        seasons = {s["season_number"]: s["monitored"] for s in get_seasons(conn, series_id)}
        wanted_whole = {season for season, on in seasons.items() if on} & (
            {r["season_number"] for r in rows} - unwanted - alone - evicted
        )

        def is_off(season: int) -> bool:
            """Whether nothing of *season* is looked for, whatever its episodes say."""
            return not seasons.get(season, series["monitor_new"] != "none" and season != 0)

        def moves_wanted(was: sqlite3.Row, season: int) -> bool:
            """Whether an episode wanted as *was* is wanted in *season* too: moving turns nothing
            on that was off. One in a season that is off keeps its wish for when it leaves it."""
            if season == was["season_number"] or is_off(season) or is_off(was["season_number"]):
                return bool(was["monitored"])
            return bool(
                was["monitored"]
                and season not in alone
                and (series["monitor_new"] == "all" or season in wanted_whole)
            )

        def newcomer_wanted(ep: Mapping[str, Any]) -> bool:
            """Whether an episode the show never had is wanted."""
            season = ep["season_number"]
            grows = series["monitor_new"] == "none" and season in wanted_whole and season != 0
            return (
                (is_wanted(ep, season) or grows)
                and not is_off(season)
                and not _was_reissued(
                    _reissue_key(ep.get("title"), ep.get("air_date_utc")), reissued
                )
            )

        # The wish goes with the episode, and does not stay with the number.
        given = set() if frozen else _ids_in(items)
        for row, ep in pairs if given else ():
            was = known(ep, row)
            if was is row:
                continue
            if was is not None:
                wish = moves_wanted(was, row["season_number"])
            elif (
                row["file_id"] is None
                and row["id"] not in held
                and any((c, row[c]) in given for c in _ID_COLUMNS)
            ):
                wish = newcomer_wanted(ep)
            else:
                continue  # something was fetched for it, or it is the episode it was, listed anew
            conn.execute(
                "UPDATE engine_episodes SET monitored = ? WHERE id = ?", (int(wish), row["id"])
            )

        for ep in new:
            season = ep["season_number"]
            place = (series_id, season, ep["episode_number"])
            if frozen and (
                not ep.get("frozen_new") or _one(conn, f"SELECT 1 {_AT_NUMBER}", *place)
            ):
                continue
            was = known(ep)
            monitored = newcomer_wanted(ep) if was is None else moves_wanted(was, season)
            follows = series["monitor_new"] != "none" and season != 0
            add_season(conn, series_id, season, follows, now=now)
            episode_id = add_episode(
                conn,
                series_id,
                season,
                ep["episode_number"],
                monitored=int(monitored),
                **_details(was, ep),
            )
            if ep.get("disputed") is not None:
                conn.execute(
                    "UPDATE engine_episodes SET source_disputed = ? WHERE id = ?",
                    (int(bool(ep["disputed"])), episode_id),
                )
        if moves:
            logger.info("%s: the guide has moved or dropped %d numbers", series["title"], moves)
        if series["series_type"] == "anime":
            _part_absolutes(conn, series_id, {row["id"]: ep for row, ep in pairs})
        conn.execute(
            "UPDATE engine_series SET last_refreshed_at = ? WHERE id = ?", (now, series_id)
        )


def show_unplaced(
    conn: sqlite3.Connection,
    series_id: int,
    season_number: int,
    episode_number: int,
    now: str,
    **fields: Any,
) -> None:
    """Add a new episode the stored numbers of a frozen series do not lead to, under the source's
    number, unless another has that. *fields* are the new episode's, as ``add_episode`` takes
    them."""
    place = (series_id, season_number, episode_number)
    with write_transaction(conn):
        if _one(conn, f"SELECT 1 {_AT_NUMBER}", *place) is not None:
            return
        add_season(conn, series_id, season_number, now=now)
        evicted = _one(
            conn,
            "SELECT 1 FROM engine_seasons WHERE series_id = ? AND season_number = ?"
            " AND evicted_at IS NOT NULL",
            series_id,
            season_number,
        )
        episode_id = add_episode(conn, *place, monitored=int(evicted is None), **fields)
        conn.execute(
            "UPDATE engine_episodes SET review_reason = ? WHERE id = ?", (BESIDE, episode_id)
        )


def _one_a_number(
    rows: Iterable[sqlite3.Row], items: list[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """*items* with one for each number: the first, or the first whose episode is stored."""
    known = {(c, row[c]) for row in rows for c in _ID_COLUMNS}
    chosen: dict[tuple[int, int], Mapping[str, Any]] = {}
    for ep in sorted(items, key=lambda ep: known.isdisjoint(_given(ep, _ID_COLUMNS).items())):
        chosen.setdefault((ep["season_number"], ep["episode_number"]), ep)
    return list(chosen.values())


def _take_over(conn: sqlite3.Connection, old: int, new: int) -> None:
    """Delete the episode *old*, which *new* is now, with the grabs for it, held ones too, *new*'s."""
    conn.execute(
        "UPDATE engine_grab_items SET episode_id = ?1 WHERE episode_id = ?2"
        " AND grab_id NOT IN (SELECT grab_id FROM engine_grab_items WHERE episode_id = ?1)",
        (new, old),
    )
    conn.execute("DELETE FROM engine_episodes WHERE id = ?", (old,))


def _part_absolutes(
    conn: sqlite3.Connection, series_id: int, items: Mapping[int, Mapping[str, Any]]
) -> None:
    """Leave each absolute number with one episode: one a person settled, else the one the source
    gives it to, else one with a file, else the first. The others go by their season's number.

    A source that gives no number leaves the stored one, so a number one source gave can
    repeat one another source gives later.
    """
    holders: dict[int, list[sqlite3.Row]] = {}
    for row in conn.execute(
        f"SELECT * FROM engine_episodes WHERE {_HOLDS_ABSOLUTE}"
        " ORDER BY season_number, episode_number, id",
        (series_id,),
    ):
        holders.setdefault(row["absolute_number"], []).append(row)
    for number, held in holders.items():
        held.sort(
            key=lambda row: (
                not row["numbering_settled"],
                items.get(row["id"], {}).get("absolute_number") != number,
                row["file_id"] is None,
            )
        )
        conn.executemany(
            "UPDATE engine_episodes SET absolute_number = NULL WHERE id = ?",
            [(row["id"],) for row in held[1:] if not row["numbering_settled"]],
        )
