"""Titles the engine tracks: series, seasons, episodes, movies, their files and paths.

Plain SQL over the ``engine_`` tables. Value lists the schema does not check (kind,
series type, monitor_new) are checked here before anything is written. Every function
takes the connection first and uses ``sqlite3.Row`` rows; writes run in one transaction.
"""

from __future__ import annotations

import json
import posixpath
import re
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from mediaman.platform.db import write_transaction

ROOT_KINDS = frozenset({"movie", "tv", "anime"})
SERIES_TYPES = frozenset({"standard", "anime"})
MONITOR_NEW = frozenset({"all", "future", "none"})

_TITLE_TABLES = {"series": "engine_series", "movie": "engine_movies"}
_QUALITY_FIELDS = (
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
)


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


def _one(conn: sqlite3.Connection, sql: str, *params: Any) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(sql, params).fetchone()
    return row


def _insert(conn: sqlite3.Connection, table: str, values: Mapping[str, Any]) -> int:
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(values.values()))
    return int(cur.lastrowid or 0)


# --- Paths ---------------------------------------------------------------


def clean_relative_path(relative: str) -> str:
    """Return *relative* normalised, or raise ValueError if it could leave its root."""
    if not relative or "\x00" in relative or "\\" in relative:
        raise ValueError(f"bad title path: {relative!r}")
    if relative.startswith("/") or re.match(r"^[A-Za-z]:", relative):
        raise ValueError(f"title path must be relative: {relative!r}")
    parts = [p for p in relative.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError(f"title path escapes its root: {relative!r}")
    return "/".join(parts)


def add_root_folder(conn: sqlite3.Connection, kind: str, path: str, now: str) -> int:
    _check(kind, ROOT_KINDS, "root folder kind")
    if not posixpath.isabs(path) or ".." in path.split("/"):
        raise ValueError(f"root folder must be an absolute path: {path!r}")
    with write_transaction(conn):
        return _insert(
            conn,
            "engine_root_folders",
            {"kind": kind, "path": path.rstrip("/") or "/", "added_at": now},
        )


def set_title_path(
    conn: sqlite3.Connection, kind: str, title_id: int, root_folder_id: int, relative: str
) -> None:
    """Store the title's root folder and its path inside it, once, relative."""
    table = _table(kind)
    clean = clean_relative_path(relative)
    with write_transaction(conn):
        if (
            conn.execute(
                "SELECT 1 FROM engine_root_folders WHERE id = ?", (root_folder_id,)
            ).fetchone()
            is None
        ):
            raise ValueError(f"no root folder {root_folder_id}")
        conn.execute(
            f"UPDATE {table} SET root_folder_id = ?, path = ? WHERE id = ?",
            (root_folder_id, clean, title_id),
        )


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
        return _insert(conn, "engine_series", values)


def get_series(conn: sqlite3.Connection, series_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_series WHERE id = ?", series_id)


def add_season(
    conn: sqlite3.Connection, series_id: int, season_number: int, monitored: bool = True
) -> None:
    with write_transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO engine_seasons (series_id, season_number, monitored)"
            " VALUES (?, ?, ?)",
            (series_id, season_number, int(monitored)),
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
    values = {
        **fields,
        "series_id": series_id,
        "season_number": season_number,
        "episode_number": episode_number,
    }
    with write_transaction(conn):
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
    check_profile_overrides(conn, fields.get("profile_overrides"))
    values = {**fields, "tmdb_id": tmdb_id, "title": title, "added_at": now}
    with write_transaction(conn):
        return _insert(conn, "engine_movies", values)


def get_movie(conn: sqlite3.Connection, movie_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_movies WHERE id = ?", movie_id)


# --- Files ---------------------------------------------------------------


def _file_values(relative_path: str, now: str, quality: Mapping[str, Any]) -> dict[str, Any]:
    unknown = set(quality) - set(_QUALITY_FIELDS)
    if unknown:
        raise ValueError(f"unknown file fields: {sorted(unknown)}")
    values: dict[str, Any] = {
        "relative_path": clean_relative_path(relative_path),
        "added_at": now,
        **quality,
    }
    # A file given no quality at all is of unknown quality.
    if "quality_known" not in values and not any(
        values.get(f) is not None for f in ("quality_source", "quality_resolution", "quality_name")
    ):
        values["quality_known"] = 0
    return values


def add_episode_file(
    conn: sqlite3.Connection,
    episode_id: int,
    relative_path: str,
    now: str,
    **quality: Any,
) -> int:
    """Store a file for the episode and make it the episode's current file."""
    with write_transaction(conn):
        episode = get_episode(conn, episode_id)
        if episode is None:
            raise ValueError(f"no episode {episode_id}")
        values = _file_values(relative_path, now, quality)
        file_id = _insert(
            conn, "engine_episode_files", {**values, "series_id": episode["series_id"]}
        )
        conn.execute("UPDATE engine_episodes SET file_id = ? WHERE id = ?", (file_id, episode_id))
        return file_id


def add_movie_file(
    conn: sqlite3.Connection, movie_id: int, relative_path: str, now: str, **quality: Any
) -> int:
    """Store a file for the movie and make it the movie's current file."""
    with write_transaction(conn):
        values = _file_values(relative_path, now, quality)
        file_id = _insert(conn, "engine_movie_files", {**values, "movie_id": movie_id})
        conn.execute("UPDATE engine_movies SET file_id = ? WHERE id = ?", (file_id, movie_id))
        return file_id


def get_episode_file(conn: sqlite3.Connection, file_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_episode_files WHERE id = ?", file_id)


def get_movie_file(conn: sqlite3.Connection, file_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_movie_files WHERE id = ?", file_id)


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
    _table(kind)
    normalised = normalise_alias(alias)
    if not normalised:
        raise ValueError(f"alias has nothing to match on: {alias!r}")
    with write_transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO engine_title_aliases"
            " (kind, title_id, alias, alias_normalised, season_number, source)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (kind, title_id, alias, normalised, season_number, source),
        )


# --- Refresh -------------------------------------------------------------

_REFRESH_FIELDS = (
    "absolute_number",
    "scene_season",
    "scene_episode",
    "scene_absolute",
    "tvdb_episode_id",
    "tmdb_episode_id",
    "title",
    "air_date_utc",
)


def _find_episode(
    conn: sqlite3.Connection, series_id: int, ep: Mapping[str, Any]
) -> sqlite3.Row | None:
    for column in ("tmdb_episode_id", "tvdb_episode_id"):
        if ep.get(column) is not None:
            row = _one(
                conn,
                f"SELECT * FROM engine_episodes WHERE series_id = ? AND {column} = ? ORDER BY id",
                series_id,
                ep[column],
            )
            if row is not None:
                return row
    return None


def _reissue_key(title: str | None, air_date: str | None) -> tuple[str, str] | None:
    """What a reissued episode keeps: its title and air date. None when either is missing."""
    name = normalise_alias(title or "")
    day = (air_date or "")[:10]
    return (name, day) if name and day else None


def refresh_episodes(
    conn: sqlite3.Connection,
    series_id: int,
    episodes: Iterable[Mapping[str, Any]],
    now: str,
) -> None:
    """Bring the series' episodes in line with the source's list.

    Each item carries season_number, episode_number and a tmdb_episode_id or
    tvdb_episode_id; episodes are matched by those ids, never by number. An episode
    the source no longer lists is deleted only when it is monitored, has no file and
    no active grab; any other is kept with gone_from_source_at set (and flagged
    numbering_review when it has a file). An episode with a file is never renumbered.
    A new episode with the title and air date of a gone episode of an evicted season
    is that episode reissued, and starts unmonitored.

    An empty list changes nothing: it is more likely a failed lookup than a series
    with no episodes left.
    """
    items = list(episodes)
    if not items:
        return
    for ep in items:
        if ep.get("tmdb_episode_id") is None and ep.get("tvdb_episode_id") is None:
            raise ValueError("a refreshed episode needs a tmdb or tvdb episode id")
    with write_transaction(conn):
        series = get_series(conn, series_id)
        if series is None:
            raise ValueError(f"no series {series_id}")
        evicted = {
            r["season_number"]
            for r in conn.execute(
                "SELECT season_number FROM engine_seasons WHERE series_id = ? AND evicted_at IS NOT NULL",
                (series_id,),
            )
        }
        seen: set[int] = set()
        new: list[Mapping[str, Any]] = []
        for ep in items:
            season, number = ep["season_number"], ep["episode_number"]
            fields = {f: ep[f] for f in _REFRESH_FIELDS if f in ep}
            row = _find_episode(conn, series_id, ep)
            if row is None:
                new.append(ep)
                continue
            seen.add(row["id"])
            moved = (row["season_number"], row["episode_number"]) != (season, number)
            if row["file_id"] is not None and moved:
                sets: dict[str, Any] = {"numbering_review": 1}
            else:
                sets = {"season_number": season, "episode_number": number, "numbering_review": 0}
                add_season(conn, series_id, season, series["monitor_new"] != "none")
            sets = {**fields, **sets, "gone_from_source_at": None}
            conn.execute(
                f"UPDATE engine_episodes SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                (*sets.values(), row["id"]),
            )
        held = {
            r[0]
            for r in conn.execute(
                "SELECT i.episode_id FROM engine_grab_items i"
                " JOIN engine_episodes e ON e.id = i.episode_id"
                " WHERE i.active = 1 AND e.series_id = ?",
                (series_id,),
            )
        }
        reissued: set[tuple[str, str]] = set()
        for row in list_episodes(conn, series_id):
            if row["id"] in seen:
                continue
            if row["file_id"] is None and row["monitored"] and row["id"] not in held:
                conn.execute("DELETE FROM engine_episodes WHERE id = ?", (row["id"],))
                continue
            conn.execute(
                "UPDATE engine_episodes SET numbering_review = ?,"
                " gone_from_source_at = COALESCE(gone_from_source_at, ?) WHERE id = ?",
                (int(row["file_id"] is not None or row["numbering_review"]), now, row["id"]),
            )
            key = _reissue_key(row["title"], row["air_date_utc"])
            if row["season_number"] in evicted and key is not None:
                reissued.add(key)
        for ep in new:
            season = ep["season_number"]
            air: str = ep.get("air_date_utc") or ""
            policy = series["monitor_new"]
            monitored = (
                (policy == "all" or (policy == "future" and air > now))
                and season not in evicted
                and _reissue_key(ep.get("title"), air) not in reissued
            )
            add_season(conn, series_id, season, policy != "none")
            add_episode(
                conn,
                series_id,
                season,
                ep["episode_number"],
                monitored=int(monitored),
                **{f: ep[f] for f in _REFRESH_FIELDS if f in ep},
            )
        conn.execute(
            "UPDATE engine_series SET last_refreshed_at = ? WHERE id = ?", (now, series_id)
        )
