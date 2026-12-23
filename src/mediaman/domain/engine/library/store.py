"""Titles the engine tracks: series, seasons, episodes, movies, their files and paths.

Plain SQL over the ``engine_`` tables. Value lists the schema does not check (kind,
series type, monitor_new) are checked here before anything is written. Every function
takes the connection first and uses ``sqlite3.Row`` rows; writes run in one transaction.

A title's path is relative to its root folder, and a file's relative_path is relative to
the title's folder.
"""

from __future__ import annotations

import json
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

ROOT_KINDS = frozenset({"movie", "tv", "anime"})
SERIES_TYPES = frozenset({"standard", "anime"})
MONITOR_NEW = frozenset({"all", "future", "none"})

ALIAS_SOURCES = frozenset({"tmdb", "xem", "migrated", "user"})
# The kinds of root folder a title of each kind may live under.
_ROOT_KINDS_FOR = {"series": frozenset({"tv", "anime"}), "movie": frozenset({"movie"})}

_SERIES_FIELDS = frozenset(
    {
        "tvdb_id", "imdb_id", "tvmaze_id", "sort_title", "year", "original_language", "status",
        "numbering_source", "plex_library_id", "root_folder_id", "path", "profile_id",
        "profile_overrides", "monitored", "added_by", "runtime_minutes",
    }
)  # fmt: skip
_MOVIE_FIELDS = frozenset(
    {
        "imdb_id", "sort_title", "year", "original_language", "plex_library_id", "root_folder_id",
        "path", "profile_id", "profile_overrides", "monitored", "added_by", "runtime_minutes",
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
    "dolby_vision",
    "hdr",
    "languages",
    "release_group",
    "release_title",
    "imported_from_grab_id",
    "other_show",
    "other_show_state",
)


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
        for table in ("engine_library_settings", "engine_series", "engine_movies"):
            # rationale: the table name is one of the constants above, never a caller value.
            used = _one(conn, f"SELECT 1 FROM {table} WHERE root_folder_id = ?", root_folder_id)
            if used is not None:
                raise RootFolderInUse("A library or a title still uses this folder.")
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
    """Store the title's root folder and its path inside it, once, relative."""
    table = _table(kind)
    clean = clean_relative_path(relative)
    with write_transaction(conn):
        _check_root(conn, kind, root_folder_id)
        cur = conn.execute(
            f"UPDATE {table} SET root_folder_id = ?, path = ? WHERE id = ?",
            (root_folder_id, clean, title_id),
        )
        if cur.rowcount == 0:
            raise LookupError(f"no {kind} {title_id}")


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
    library has in a folder of its name, however its marks are written, stays in it."""
    taken = [
        posixpath.join(row["root"], row["rel"])
        for table in ("engine_series", "engine_movies")
        for row in conn.execute(
            f"SELECT r.path AS root, t.path AS rel FROM {table} t"
            " JOIN engine_root_folders r ON r.id = t.root_folder_id WHERE t.path IS NOT NULL"
        )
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
    root = conn.execute(
        "SELECT path FROM engine_root_folders WHERE id = ?", (root_folder_id,)
    ).fetchone()["path"]
    # Room for what is added, in a name a disk takes.
    base = folder.encode()[:200].decode(errors="ignore").rstrip(" .")
    dated = [f"{base} ({year})"] if year and not folder.endswith(f"({year})") else []
    named = folder.removesuffix(f" {{tmdb-{tmdb_id}}}")
    names = {_letters(named), _letters(named.removesuffix(f" ({year})"))} - {""}
    above = posixpath.normpath(root) + "/"
    has = (
        posixpath.normpath(p).removeprefix(above).split("/") for p in mine if p.startswith(above)
    )
    # What a film lies in, or what a show's episodes do, which may be the show's own folder.
    least = 2 if kind == "movie" else 1
    before = sorted({path[0] for path in has if len(path) >= least and _letters(path[0]) in names})
    for choice in (*before, folder, *dated):
        at = folded(posixpath.normpath(posixpath.join(root, choice))) + "/"
        if not any(path.startswith(at) for path in held):
            return choice
    return f"{base} {{tmdb-{tmdb_id}}}"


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
    **fields: Any,
) -> int:
    """Record an imported file for its episodes, as add_episode_file does, in a transaction
    of its own that is committed when this returns.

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
            return _store_episode_file(conn, ids, relative_path, now, fields)
        _episode_series(conn, ids)
        conn.executemany(
            "UPDATE engine_episodes SET file_id = ? WHERE id = ?", [(found, e) for e in ids]
        )
        return found


def record_movie_file(
    conn: sqlite3.Connection, movie_id: int, relative_path: str, now: str, **fields: Any
) -> int:
    """Record an imported file for the movie: record_episode_file's rules, for a movie."""
    with own_transaction(conn):
        if is_evicted(conn, movie_id=movie_id):
            raise TitleEvicted(f"movie {movie_id} was evicted")
        found = _recorded_before(conn, "engine_movie_files", relative_path, fields)
        if found is None:
            return _store_movie_file(conn, movie_id, relative_path, now, fields)
        conn.execute("UPDATE engine_movies SET file_id = ? WHERE id = ?", (found, movie_id))
        return found


def get_episode_file(conn: sqlite3.Connection, file_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_episode_files WHERE id = ?", file_id)


def get_movie_file(conn: sqlite3.Connection, file_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_movie_files WHERE id = ?", file_id)


#: In engine_meta, by the kind of grab, by file and by episode or film: whether it was wanted, and
#: its file open to upgrades, when a person stopped the file's replacement.
BEFORE_STOP = "before_stop:"


def remove_file(conn: sqlite3.Connection, kind: str, file_id: int) -> None:
    """Delete a file row (kind ``"episode"`` or ``"movie"``) once it is no longer current.

    A replaced file's row stays until the import has deleted the file on disk; this is
    the call that then drops the row. A file still linked as current is refused, and so
    is one an import that has not yet removed it still names as the file it replaces.
    """
    if kind == "episode":
        files, titles, grab_kind = "engine_episode_files", "engine_episodes", "tv"
    elif kind == "movie":
        files, titles, grab_kind = "engine_movie_files", "engine_movies", "movie"
    else:
        raise ValueError(f"unknown file kind: {kind!r}")
    with write_transaction(conn):
        if conn.execute(f"SELECT 1 FROM {titles} WHERE file_id = ?", (file_id,)).fetchone():
            raise ValueError(f"file {file_id} is still the current file")
        open_steps = ", ".join(f"'{s}'" for s in IMPORT_STEPS[: IMPORT_STEPS.index("old_removed")])
        held = conn.execute(
            "SELECT s.id FROM engine_import_steps s JOIN engine_grabs g ON g.id = s.grab_id"
            f" WHERE s.old_file_id = ? AND g.kind = ? AND s.step IN ({open_steps})",
            (file_id, grab_kind),
        ).fetchone()
        if held is not None:
            raise ValueError(f"file {file_id} is still named by import step {held['id']}")
        conn.execute(f"DELETE FROM {files} WHERE id = ?", (file_id,))
        stopped = f"{BEFORE_STOP}{grab_kind}:{file_id}"
        conn.execute(
            "DELETE FROM engine_meta WHERE key > ? AND key < ?", (f"{stopped}:", f"{stopped};")
        )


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


def _place(row: sqlite3.Row) -> tuple[int, int]:
    return row["season_number"], row["episode_number"]


def _match_episodes(
    rows: list[sqlite3.Row], items: list[Mapping[str, Any]]
) -> tuple[list[tuple[sqlite3.Row, Mapping[str, Any]]], list[Mapping[str, Any]], set[int]]:
    """Pair each source item with a row by episode id; return (pairs, new items, ambiguous ids).

    Rows sharing an id are told apart by their season and episode number. A row that
    cannot be told apart from another, or that shares an id the source lists for
    another row, is ambiguous: it is flagged for review and left as it is.
    """
    claimed: set[int] = set()
    pairs: list[tuple[sqlite3.Row, Mapping[str, Any]]] = []
    done: set[int] = set()

    def with_id(ep: Mapping[str, Any]) -> list[sqlite3.Row]:
        found = []
        for column in _ID_COLUMNS:
            if ep.get(column) is not None:
                found += [r for r in rows if r[column] == ep[column] and r["id"] not in claimed]
                if found:
                    break
        return found

    for n, ep in enumerate(items):
        same = [r for r in with_id(ep) if _place(r) == (ep["season_number"], ep["episode_number"])]
        if same:
            claimed.add(same[0]["id"])
            pairs.append((same[0], ep))
            done.add(n)
    new: list[Mapping[str, Any]] = []
    ambiguous: set[int] = set()
    for n, ep in enumerate(items):
        if n in done:
            continue
        found = with_id(ep)
        if not found:
            new.append(ep)
        elif len(found) == 1:
            claimed.add(found[0]["id"])
            pairs.append((found[0], ep))
        else:
            claimed.update(r["id"] for r in found)
            ambiguous.update(r["id"] for r in found)
    listed = {(c, ep[c]) for ep in items for c in _ID_COLUMNS if ep.get(c) is not None}
    for row in rows:
        if row["id"] not in claimed and any((c, row[c]) in listed for c in _ID_COLUMNS):
            ambiguous.add(row["id"])
    return pairs, new, ambiguous


# Titles a source gives an episode it has no title for.
_NO_TITLE = re.compile(r"episode\d+|tba|tbd")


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


def _told(ep: Mapping[str, Any] | sqlite3.Row) -> tuple[str, str]:
    """An episode's title and air day, "" for one it does not have or a placeholder title."""
    given = dict(ep)
    name = normalise_alias(given.get("title") or "")
    day = (given.get("air_date_utc") or "")[:10]
    return "" if _NO_TITLE.fullmatch(name) else name, day


def _reissues(row: sqlite3.Row, ep: Mapping[str, Any]) -> bool:
    """Whether a source's item at a filed row's number is that row's episode: by title and air
    date, or, where the item leaves one of them out, by the other."""
    name, day = _told(ep)
    had_name, had_day = _told(row)
    if name and day:
        return _was_reissued(_reissue_key(row["title"], row["air_date_utc"]), {(name, day)})
    if name:
        return name == had_name
    return bool(day and had_day) and _was_reissued(("", had_day), {("", day)})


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


def _flag_by_refresh(conn: sqlite3.Connection, reason: str, where: str, *params: Any) -> None:
    """Flag the episodes *where* picks for review, remembering a refresh set the flag and why.

    A flag a person set keeps its own reason.
    """
    conn.execute(
        "UPDATE engine_episodes SET"
        " review_reason = CASE WHEN numbering_review = 0 OR review_set_by_refresh = 1"
        " THEN ? ELSE review_reason END,"
        " review_set_by_refresh = CASE WHEN numbering_review = 0 THEN 1"
        " ELSE review_set_by_refresh END,"
        f" numbering_review = 1 WHERE {where}",
        (reason, *params),
    )


def _number(place: tuple[int, int]) -> str:
    return f"S{place[0]:02d}E{place[1]:02d}"


_DISPUTED = "the sources number this episode differently"
# Flags that say only that the source lacks an episode, which holds nothing back.
_ABSENCE_ONLY = (
    "the source no longer lists this episode",
    "the picked episode group leaves this episode out",
)
_TAKEN = "the source now gives this number to another episode"
_WAS_TAKEN = "the source gave this number to another episode, which no longer has it"
# Whether another episode has the number of episode k: a listed one, stored or numbered there
# by the source, or one with a file, so that two files never share a number unasked.
_CONTESTED = (
    "EXISTS (SELECT 1 FROM engine_episodes o WHERE o.series_id = k.series_id AND o.id != k.id"
    " AND ((o.season_number = k.season_number AND o.episode_number = k.episode_number"
    " AND (o.gone_from_source_at IS NULL OR o.file_id IS NOT NULL))"
    " OR (o.gone_from_source_at IS NULL AND o.source_season = k.season_number"
    " AND o.source_episode = k.episode_number)))"
)
#: Why a row that was added only to be shown is flagged: it is no proof of any numbering.
NOT_PLACED = "a new episode the stored numbering cannot place"
CLAIMED = "the source lists a new episode at this number that the stored numbering cannot place"
#: The SQL condition of an episode whose number a person is to settle.
IN_DOUBT = f"(numbering_review = 1 OR review_reason = '{CLAIMED}')"
_HELD = "the source lists an episode at this number that the stored numbering cannot place"
_WAS_HELD = "the source listed an episode at this number that the stored numbering could not place"


def _given(ep: Mapping[str, Any], names: Iterable[str]) -> dict[str, Any]:
    """The fields the source gave a value for; a None never overwrites a stored value."""
    return {f: ep[f] for f in names if ep.get(f) is not None}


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


def _fill_numbers(conn: sqlite3.Connection, row: sqlite3.Row, ep: Mapping[str, Any]) -> None:
    """Give a filed episode the numbers of the source's that it has none of. The scene ones only
    where it has none of the three, so that no scene number is made of two answers; the absolute
    one only where no episode holds it, as two that do are both flagged."""
    absolute, *scene = _NUMBER_FIELDS
    names = []
    if row[absolute] is None and ep.get(absolute) is not None:
        holder = f"SELECT 1 FROM engine_episodes WHERE {_HOLDS_ABSOLUTE} AND absolute_number = ?"
        if _one(conn, holder, row["series_id"], ep[absolute]) is None:
            names.append(absolute)
    if all(row[f] is None for f in scene):
        names += scene
    sets = _given(ep, names)
    if sets:
        conn.execute(
            f"UPDATE engine_episodes SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
            (*sets.values(), row["id"]),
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

    Each item carries season_number, episode_number and a tmdb_episode_id or
    tvdb_episode_id; episodes are matched by those ids, never by number, except that
    rows sharing an id are told apart by number. Rows that still cannot be told apart
    are flagged numbering_review and otherwise left alone: nothing is merged or deleted
    for them. A value the source leaves as None never replaces a stored one.

    Numbers (season, episode, absolute, scene) of an episode with a file never change,
    and a moved one is flagged numbering_review. An absolute number it never had, and scene
    numbers where it has none, are filled in once the source gives them at its own place,
    undisputed, and an absolute one only if no episode holds it. A frozen series' numbers
    never change at all, but for those the plan marks ``renumbers``, which have no file and
    no download under way (where one has by now, none of them moves); only titles and air
    dates follow the source, and its refresh never deletes an episode. An item whose ids
    match no row of a frozen series is added only when it is marked ``frozen_new``
    (plan_refresh marks a new episode that follows the stored
    ones) and no row holds its number; otherwise it only flags the row at its number.
    A flag a refresh set is cleared by a later refresh that resolves it, one set
    otherwise is not.

    An item's ``disputed`` is True when two sources number it differently, False when
    they agree, and None (or missing) when they were not compared. A disputed episode is
    flagged, with the item's ``dispute`` as the reason, and its flag is kept while it
    stays disputed; one not compared keeps the last comparison's verdict, so a refresh
    that could not cross-check neither clears a dispute nor raises one. An episode a
    person settled (see accept_source_numbering) is not flagged again until its number,
    or the number the source gives it, changes; that holds for rows sharing an id too.

    An episode the source no longer lists has gone_from_source_at set, which holds nothing
    back: it keeps its number and is wanted as before. One the source has at a number of
    *untied*, where it could be tied to no stored one, is listed; None says the source's
    answer may not be whole, and then none is found gone. Where a series that is not frozen
    adds an episode at the number of a wanted one with no file, or has the same one there,
    that takes the wish and the downloads over (see _take_over). An unlisted one is flagged only when
    another episode has its number (see _flag_conflicts). An item marked ``unplaced`` (an
    episode the picked episode group leaves out) is not added, and the row it matches is left
    alone. A filed episode reissued under other ids at its number, with its title and air
    date, takes those ids and keeps its file. A new episode with the title and air date of an
    unlisted episode of an evicted season is that episode reissued, and starts unmonitored, as
    does a new special (season 0).

    An empty list changes nothing: it is more likely a failed lookup than a series
    with no episodes left. A missing series raises LookupError.
    """
    listed = list(episodes)
    for ep in listed:
        if ep.get("tmdb_episode_id") is None and ep.get("tvdb_episode_id") is None:
            raise ValueError("a refreshed episode needs a tmdb or tvdb episode id")
    items = [ep for ep in listed if not ep.get("unplaced")]
    left_out = {(c, ep[c]) for ep in listed if ep.get("unplaced") for c in _ID_COLUMNS if ep.get(c)}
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
        rows = list_episodes(conn, series_id)
        pairs, new, ambiguous = _match_episodes(rows, items)
        held = held_episodes(conn, series_id)
        replaced = _pair_reissued(rows, pairs, new, ambiguous, held)
        for blank, filed in replaced:
            _take_over(conn, blank["id"], filed["id"])
            season = blank["season_number"]
            # On such a show only a person leaves one unwanted: that stop goes with it.
            wants_all = series["monitor_new"] == "all" and season != 0 and season not in evicted
            if wants_all and not blank["monitored"]:
                conn.execute(
                    "UPDATE engine_episodes SET monitored = 0 WHERE id = ?", (filed["id"],)
                )
        # The plan gives a number that is freed to another: all of them move, or none does.
        renumbers = not any(
            ep.get("renumbers")
            and _place(row) != (ep["season_number"], ep["episode_number"])
            and (row["file_id"] is not None or row["id"] in held or row["numbering_settled"])
            for row, ep in pairs
        )
        gone = {blank["id"] for blank, _ in replaced}
        rows = [row for row in rows if row["id"] not in gone]
        seen = {row["id"] for row, _ in pairs} | ambiguous
        # The numbers of filed episodes the source no longer lists under their ids.
        unlisted_files = {
            _place(row) for row in rows if row["id"] not in seen and row["file_id"] is not None
        }
        unnumbered: list[tuple[sqlite3.Row, Mapping[str, Any]]] = []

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
                ep = {**ep, "season_number": season, "episode_number": number, "disputed": None}
            season, number = ep["season_number"], ep["episode_number"]
            moved = _place(row) != (season, number)
            sets: dict[str, Any] = _given(ep, _INFO_FIELDS)
            if _keeps_air_time(row["air_date_utc"], sets.get("air_date_utc")):
                del sets["air_date_utc"]
            if _loses_its_night(row["aired_on"], ep):
                sets["aired_on"] = None
            # renumbered: the row takes the source's number now; kept: it keeps its own.
            renumbered = kept = False
            if frozen:
                # Filling in an id it lacks renumbers nothing, and ties it on later refreshes.
                sets |= {k: v for k, v in _given(ep, _ID_FIELDS).items() if row[k] is None}
                if renumbers and ep.get("renumbers"):
                    sets |= {"season_number": season, "episode_number": number}
                    add_season(conn, series_id, season, series["monitor_new"] != "none", now=now)
                    renumbered = moved
            else:
                sets |= _given(ep, _ID_FIELDS)
                if row["file_id"] is None:
                    sets |= _given(ep, _NUMBER_FIELDS)
                    sets |= {"season_number": season, "episode_number": number}
                    add_season(conn, series_id, season, series["monitor_new"] != "none", now=now)
                    renumbered = moved
                else:
                    kept = moved
            if (
                renumbered
                and row["monitored"]
                and row["season_number"] not in switched_off | evicted
            ):
                was = row["season_number"]
                alone = f"{ALONE}{series_id}:{was}"
                whole = was not in unwanted and not _one(
                    conn, "SELECT 1 FROM engine_meta WHERE key = ?", alone
                )
                _want_in(conn, row, season, whole=whole)
            # A row no refresh has seen yet holds the number the source gave it.
            last = row["source_season"], row["source_episode"]
            changed = renumbered or (_place(row) if last[0] is None else last) != (season, number)
            sets |= {"source_season": season, "source_episode": number}
            if changed:
                sets["numbering_settled"] = 0
            settled = bool(row["numbering_settled"]) and not changed
            verdict = ep.get("disputed")
            if verdict is None:
                disputed = bool(row["source_disputed"])
            else:
                disputed = sets["source_disputed"] = bool(verdict)
            if not (frozen or row["file_id"] is None or kept or disputed):
                unnumbered.append((row, ep))
            if (
                renumbered
                and ep.get("renumbers")
                and row["season_number"] != season
                and (row["season_number"] in switched_off or season in evicted)
            ):
                # What a person wants of the season it was in, they want of it here.
                sets["monitored"] = 0
            wanted = bool(sets.get("monitored", row["monitored"]))
            # One that was only shown for want of a place has one now. It stays in review where it
            # is on, though the show asks for none that aired before.
            placed = bool(
                renumbers
                and ep.get("renumbers")
                and row["review_reason"] == NOT_PLACED
                and (is_wanted(ep, season) or not wanted)
            )
            if not (disputed or kept) or settled:
                if row["review_set_by_refresh"] or placed:
                    sets |= {"numbering_review": 0, "review_set_by_refresh": 0}
                    sets["review_reason"] = None
            elif not row["numbering_review"] or row["review_set_by_refresh"] or placed:
                if verdict:
                    reason = ep.get("dispute") or _DISPUTED
                elif kept:
                    reason = f"the source numbers this filed episode {_number((season, number))}"
                else:
                    reason = row["review_reason"] or _DISPUTED
                sets |= {"numbering_review": 1, "review_set_by_refresh": 1, "review_reason": reason}
            # A show that wants only new episodes could not tell that one with no date, at a
            # filed one's number, was new.
            if (
                series["monitor_new"] == "future"
                and (season, number) in unlisted_files
                and season != 0
                and season not in evicted
                and row["file_id"] is None
                and not row["air_date_utc"]
                and (ep.get("air_date_utc") or "") > now
            ):
                sets["monitored"] = 1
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
        for row in rows:
            if row["id"] in ambiguous:
                _flag_shared(conn, row, items)
        reissued: set[tuple[str, str]] = set()
        unlisted = [row for row in rows if row["id"] not in seen]
        old = {row["id"] for row in unlisted}
        stored = {row["id"] for row in rows}
        for row in unlisted:
            if _place(row) in (untied or ()):
                conn.execute(
                    "UPDATE engine_episodes SET gone_from_source_at = NULL WHERE id = ?",
                    (row["id"],),
                )
            elif row["gone_from_source_at"] is None and untied is not None:
                # An earlier settling was of something else.
                conn.execute(
                    "UPDATE engine_episodes SET gone_from_source_at = ?, numbering_settled = 0"
                    " WHERE id = ?",
                    (now, row["id"]),
                )
            key = _reissue_key(row["title"], row["air_date_utc"])
            if row["season_number"] in evicted and key is not None:
                reissued.add(key)
        # Said anew below of each number where an item is still held.
        conn.execute(
            "UPDATE engine_episodes SET review_reason = ? WHERE series_id = ? AND review_reason = ?",
            (_WAS_HELD, series_id, _HELD),
        )
        # Of a show whose later seasons nobody wants, a season wanted to its last episode still is
        # as it grows, but where only some episodes of it were asked for.
        wanted_whole = {
            s["season_number"]
            for s in get_seasons(conn, series_id)
            if s["monitored"]
            and _one(
                conn,
                "SELECT 1 FROM engine_meta WHERE key = ?",
                f"{ALONE}{series_id}:{s['season_number']}",
            )
            is None
        } & ({r["season_number"] for r in rows} - unwanted)
        for ep in new:
            season = ep["season_number"]
            place = (series_id, season, ep["episode_number"])
            if frozen and (
                not ep.get("frozen_new") or _one(conn, f"SELECT 1 {_AT_NUMBER}", *place)
            ):
                where = f"numbering_settled = 0 AND id IN (SELECT id {_AT_NUMBER})"
                _flag_by_refresh(conn, _HELD, where, *place)
                continue
            air: str = ep.get("air_date_utc") or ""
            policy = series["monitor_new"]
            grows = policy == "none" and season in wanted_whole and season not in evicted
            monitored = (is_wanted(ep, season) or (grows and season != 0)) and not _was_reissued(
                _reissue_key(ep.get("title"), air), reissued
            )
            add_season(conn, series_id, season, policy != "none" and season != 0, now=now)
            episode_id = add_episode(
                conn,
                series_id,
                season,
                ep["episode_number"],
                monitored=int(monitored),
                **_given(ep, (*_NUMBER_FIELDS, *_ID_FIELDS, *_INFO_FIELDS)),
            )
            if ep.get("disputed") is not None:
                conn.execute(
                    "UPDATE engine_episodes SET source_disputed = ? WHERE id = ?",
                    (int(bool(ep["disputed"])), episode_id),
                )
            if ep.get("disputed"):
                _flag_by_refresh(conn, ep.get("dispute") or _DISPUTED, "id = ?", episode_id)
        for row in unlisted:
            if (
                frozen
                or untied is None
                or row["file_id"] is not None
                or not row["monitored"]
                or row["season_number"] in evicted
                or any((c, row[c]) in left_out for c in _ID_COLUMNS)
                or (row["gone_from_source_at"] is not None and row["numbering_settled"])
            ):
                continue
            at_number = conn.execute(f"SELECT * {_AT_NUMBER}", (series_id, *_place(row)))
            there = next((r for r in at_number.fetchall() if r["id"] not in old), None)
            if there is None:
                continue
            same = _reissues(row, dict(there))
            # Another episode with a choice of its own keeps it, and a download under way for one
            # that is not the same is left alone: a person is asked about the number.
            if (same or there["monitored"] or there["id"] not in stored) and (
                row["id"] not in held or (same and there["id"] not in held)
            ):
                conn.execute(
                    "UPDATE engine_episodes SET monitored = 1 WHERE id = ? AND file_id IS NULL",
                    (there["id"],),
                )
                _take_over(conn, row["id"], there["id"])
        # Only now does every other episode hold the number this refresh leaves it with.
        for row, ep in unnumbered:
            _fill_numbers(conn, row, ep)
        _flag_conflicts(conn, series_id)
        if series["series_type"] == "anime":
            _flag_repeated_absolutes(conn, series_id)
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
    """Put a new episode a frozen series cannot place before a person: as a flagged row of its
    own where no episode has its number, else as a note on the one that does, which lists it
    for review and stops no search for it. *fields* are the new episode's, as ``add_episode``
    takes them."""
    place = (series_id, season_number, episode_number)
    with write_transaction(conn):
        if _one(conn, f"SELECT 1 {_AT_NUMBER}", *place) is None:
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
                "UPDATE engine_episodes SET numbering_review = 1, review_reason = ? WHERE id = ?",
                (NOT_PLACED, episode_id),
            )
        else:
            # A flag there already lists it, with a reason of its own.
            conn.execute(
                "UPDATE engine_episodes SET review_reason = ? WHERE series_id = ?"
                " AND season_number = ? AND episode_number = ? AND numbering_review = 0",
                (CLAIMED, *place),
            )


def _pair_reissued(
    rows: list[sqlite3.Row],
    pairs: list[tuple[sqlite3.Row, Mapping[str, Any]]],
    new: list[Mapping[str, Any]],
    ambiguous: set[int],
    held: set[int],
) -> list[tuple[sqlite3.Row, sqlite3.Row]]:
    """Pair a new item with the filed row it reissues under other ids: the same number, title
    and air date. Left apart, the file it already has would be fetched again.

    A row added for an item with neither title nor date does not say which episode it is, so
    its item is asked about again until it gives one. Returns each row so replaced, for the
    caller to delete, with the filed row that took its place."""
    taken = {row["id"] for row, _ in pairs} | ambiguous
    nameless: list[tuple[sqlite3.Row | None, Mapping[str, Any]]] = [
        (row, ep)
        for row, ep in pairs
        if row["file_id"] is None and row["id"] not in held and _told(row) == ("", "")
    ]
    replaced: list[tuple[sqlite3.Row, sqlite3.Row]] = []
    for blank, ep in [*nameless, *((None, ep) for ep in new)]:
        for row in rows:
            if (
                row["id"] not in taken
                and row["file_id"] is not None
                and _place(row) == (ep["season_number"], ep["episode_number"])
                and _reissues(row, ep)
            ):
                if blank is None:
                    new.remove(ep)
                else:
                    pairs.remove((blank, ep))
                    replaced.append((blank, row))
                pairs.append((row, ep))
                taken.add(row["id"])
                break
    return replaced


def _take_over(conn: sqlite3.Connection, old: int, new: int) -> None:
    """Delete the episode *old*, which *new* is now, with the grabs for it, held ones too, *new*'s."""
    conn.execute(
        "UPDATE engine_grab_items SET episode_id = ?1 WHERE episode_id = ?2"
        " AND grab_id NOT IN (SELECT grab_id FROM engine_grab_items WHERE episode_id = ?1)",
        (new, old),
    )
    conn.execute("DELETE FROM engine_episodes WHERE id = ?", (old,))


def _want_in(conn: sqlite3.Connection, row: sqlite3.Row, season: int, *, whole: bool) -> None:
    """Want *season* for the wanted episode *row* that moves there, where nobody wanted it yet:
    nothing else of it, as if a person had asked for that episode alone, unless the whole of the
    season it was in is wanted."""
    place = (row["series_id"], season)
    turned_on = conn.execute(
        "UPDATE engine_seasons SET monitored = 1 WHERE series_id = ? AND season_number = ?"
        " AND monitored = 0 AND evicted_at IS NULL",
        place,
    )
    if not turned_on.rowcount:
        return
    others = conn.execute(
        "UPDATE engine_episodes SET monitored = 0 WHERE series_id = ? AND season_number = ?"
        " AND id != ?",
        (*place, row["id"]),
    )
    if others.rowcount or not whole:
        conn.execute(
            "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, '1')",
            (f"{ALONE}{row['series_id']}:{season}",),
        )


def _flag_conflicts(conn: sqlite3.Connection, series_id: int | None = None) -> None:
    """Hold back, of one series or of all, only the unlisted episodes that are in conflict.

    Clears the flags that say no more than that the source lacks an episode, then flags
    each unlisted one whose number another has. One flagged for that before stays so until a
    person settles it, saying that the number was taken where nothing has it now.
    """
    scope = "1" if series_id is None else "series_id = ?"
    params = () if series_id is None else (series_id,)
    conn.execute(
        "UPDATE engine_episodes SET numbering_review = COALESCE(source_disputed, 0),"
        " review_set_by_refresh = COALESCE(source_disputed, 0),"
        " review_reason = CASE WHEN source_disputed = 1 THEN ? END"
        f" WHERE review_set_by_refresh = 1 AND review_reason IN (?, ?) AND {scope}",
        (_DISPUTED, *_ABSENCE_ONLY, *params),
    )
    conn.execute(
        "UPDATE engine_episodes AS k SET review_reason = ?"
        f" WHERE review_set_by_refresh = 1 AND review_reason = ? AND {scope} AND NOT {_CONTESTED}",
        (_WAS_TAKEN, _TAKEN, *params),
    )
    contested = conn.execute(
        "SELECT id FROM engine_episodes k WHERE gone_from_source_at IS NOT NULL"
        f" AND {scope} AND {_CONTESTED}",
        params,
    ).fetchall()
    for (row_id,) in contested:
        # An earlier settling was of something else: the number was this episode's then.
        conn.execute("UPDATE engine_episodes SET numbering_settled = 0 WHERE id = ?", (row_id,))
        _flag_by_refresh(conn, _TAKEN, "id = ?", row_id)


def release_unlisted_episodes(conn: sqlite3.Connection) -> int:
    """Give back the episodes held only because the source lacked them, without waiting for
    their series' next refresh; returns how many are no longer held."""
    count = "SELECT COUNT(*) FROM engine_episodes WHERE numbering_review = 1"
    with write_transaction(conn):
        before: int = conn.execute(count).fetchone()[0]
        _flag_conflicts(conn)
        after: int = conn.execute(count).fetchone()[0]
    return before - after


def _flag_repeated_absolutes(conn: sqlite3.Connection, series_id: int) -> None:
    """Flag the regular episodes that share an absolute number, unless a person settled one.

    A source that gives no number leaves the stored one, so a number one source gave can
    repeat one another source gives later.
    """
    repeated = conn.execute(
        f"SELECT absolute_number FROM engine_episodes WHERE {_HOLDS_ABSOLUTE}"
        " GROUP BY absolute_number HAVING COUNT(*) > 1",
        (series_id,),
    ).fetchall()
    for (number,) in repeated:
        _flag_by_refresh(
            conn,
            f"absolute number {number} is held by more than one episode",
            f"{_HOLDS_ABSOLUTE} AND absolute_number = ? AND numbering_settled = 0",
            series_id,
            number,
        )


def _flag_shared(
    conn: sqlite3.Connection, row: sqlite3.Row, items: list[Mapping[str, Any]]
) -> None:
    """Flag a row that shares an id with another and cannot be told apart from it.

    The number the source gives the shared id is recorded, so a row a person settled is
    flagged again when the source moves that id. Where the source lists the id more than
    once, the lowest of its numbers is the one recorded.
    """
    places = sorted(
        (ep["season_number"], ep["episode_number"])
        for ep in items
        if any(ep.get(c) is not None and ep[c] == row[c] for c in _ID_COLUMNS)
    )
    if not places:
        return
    source = places[0]
    # Nothing recorded yet is only recorded: there is no earlier number to differ from.
    last = row["source_season"], row["source_episode"]
    changed = last[0] is not None and last != source
    conn.execute(
        "UPDATE engine_episodes SET source_season = ?, source_episode = ?,"
        " numbering_settled = CASE WHEN ? THEN 0 ELSE numbering_settled END WHERE id = ?",
        (*source, int(changed), row["id"]),
    )
    reason = f"another episode shares this one's id, which the source lists at {_number(source)}"
    _flag_by_refresh(conn, reason, "id = ? AND numbering_settled = 0", row["id"])


def accept_source_numbering(
    conn: sqlite3.Connection,
    episode_id: int,
    season_number: int | None = None,
    episode_number: int | None = None,
) -> None:
    """A person settles an episode's numbering: its review flag is cleared and it is wanted
    again as usual. A refresh does not flag it again until its number, or the number the
    source gives it, changes.

    Given the source's season and episode, the episode moves there; a file it has stays
    linked. A move onto a number another episode of the series holds (with a file or
    not, listed by the source or gone) is refused with ValueError, and nothing changes.

    An unlisted episode whose number another has must take a new one: keeping it where it
    is is refused with ValueError.
    """
    if (season_number is None) != (episode_number is None):
        raise ValueError("give both the season and the episode number, or neither")
    if (
        season_number is not None
        and episode_number is not None
        and (season_number < 0 or episode_number < 1)
    ):
        raise ValueError(f"bad episode number: S{season_number}E{episode_number}")
    with write_transaction(conn):
        row = get_episode(conn, episode_id)
        if row is None:
            raise LookupError(f"no episode {episode_id}")
        sets: dict[str, Any] = {
            "numbering_review": 0,
            "review_set_by_refresh": 0,
            "review_reason": None,
            "numbering_settled": 1,
        }
        if season_number is None and row["gone_from_source_at"] is not None:
            contested = f"SELECT 1 FROM engine_episodes k WHERE k.id = ? AND {_CONTESTED}"
            if _one(conn, contested, episode_id) is not None:
                raise ValueError(f"another episode has {_number(_place(row))}")
        if season_number is not None:
            holder = _one(
                conn,
                "SELECT id FROM engine_episodes WHERE series_id = ? AND season_number = ?"
                " AND episode_number = ? AND id != ?",
                row["series_id"],
                season_number,
                episode_number,
                episode_id,
            )
            if holder is not None:
                raise ValueError(
                    f"episode {holder['id']} already holds S{season_number}E{episode_number}"
                )
            series = get_series(conn, row["series_id"])
            assert series is not None  # the episode's foreign key keeps its series
            add_season(conn, row["series_id"], season_number, series["monitor_new"] != "none")
            sets |= {"season_number": season_number, "episode_number": episode_number}
        conn.execute(
            f"UPDATE engine_episodes SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
            (*sets.values(), episode_id),
        )


def episodes_for_review(
    conn: sqlite3.Connection, series_id: int | None = None
) -> list[sqlite3.Row]:
    """Episodes for a person to settle, of one series or of all: those flagged numbering_review,
    and those noted as having the number a new episode claims.

    One with no file and not wanted is left out: its number changes nothing that is
    downloaded or where a file sits. review_reason says why a refresh listed one; it is
    None for a flag a person set.
    """
    where, params = ("AND series_id = ?", (series_id,)) if series_id is not None else ("", ())
    return conn.execute(
        f"SELECT * FROM engine_episodes WHERE {IN_DOUBT}"
        f" AND (file_id IS NOT NULL OR monitored = 1) {where}"
        " ORDER BY series_id, season_number, episode_number, id",
        params,
    ).fetchall()
