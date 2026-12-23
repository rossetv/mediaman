"""Which titles are kept under another key, asked of many titles at once.

The rules stay ``is_kept_under_another_key``'s: only a live keep can make it answer yes, so it
is asked of the titles a live keep could reach and of no other. What could be reached is taken
wider than the rules (libraries, what was since removed), never narrower.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Hashable

from mediaman.domain.library.scanner.repository.rekeyed import (
    Ids,
    is_kept_under_another_key,
    title_files,
    title_ids,
)
from mediaman.shared.time import now_iso

_Key = tuple[Hashable, ...]
_ANY_SHOW = "any show"


def kept_under_another_key(
    conn: sqlite3.Connection, media_ids: Collection[str], could_reach: set[str] | None = None
) -> set[str]:
    """Those of *media_ids* that ``is_kept_under_another_key`` says yes to. *could_reach* is
    ``a_keep_could_reach`` where it was read already."""
    reached = a_keep_could_reach(conn) if could_reach is None else could_reach
    return {i for i in media_ids if i in reached and is_kept_under_another_key(conn, i)}


def a_keep_could_reach(conn: sqlite3.Connection) -> set[str]:
    """The ids of the titles a live keep could make ``is_kept_under_another_key`` say yes to."""
    if conn.in_transaction:
        return _reached(conn)
    # One state of the library for every select: a scan between two could move a kept title.
    conn.execute("BEGIN")
    try:
        return _reached(conn)
    finally:
        conn.rollback()


def _reached(conn: sqlite3.Connection) -> set[str]:
    now = now_iso()
    kept = {
        r[0]
        for r in conn.execute(
            "SELECT media_item_id FROM scheduled_actions WHERE action = 'protected_forever'"
            " OR (action = 'snoozed' AND execute_at >= ?)",
            (now,),
        )
    }
    kept_shows = {
        r[0]
        for r in conn.execute(
            "SELECT show_rating_key FROM kept_shows"
            " WHERE action = 'protected_forever' OR execute_at > ?",
            (now,),
        )
    }
    if not kept and not kept_shows:
        return set()
    columns = (
        "id, file_path, season_number, show_rating_key, tmdb_id, tvdb_id, last_tmdb_id,"
        " last_tvdb_id, tracked_files, episode_keys"
    )
    # What the keeps look for is collected first, so that only that is held of the library.
    sought: set[_Key] = set()
    paths_of_kept_shows: set[_Key] = set()
    # rationale: only the fixed column list is interpolated; every value is bound
    for r in conn.execute(
        f"SELECT {columns} FROM media_items WHERE id IN (SELECT value FROM json_each(?))"  # nosec B608
        " OR show_rating_key IN (SELECT value FROM json_each(?))",
        (json.dumps(list(kept)), json.dumps(list(kept_shows))),
    ):
        season = ("season", r["season_number"])
        ids = _sought_by_ids(title_ids(r))
        marks = [("file", f) for f in title_files(r)] + ids
        path = [("path", r["file_path"])] if r["file_path"] else []
        # A kept film or season: its path, its file or its ids, in the same season.
        if r["id"] in kept:
            sought.update((season, mark) for mark in marks + path)
        # A kept show: another key of one of its seasons, or of its show.
        if r["show_rating_key"] in kept_shows:
            sought.update((season, mark) for mark in marks)
            sought.update((_ANY_SHOW, mark) for mark in ids)
            paths_of_kept_shows.update((season, mark) for mark in path)
    # A kept show that had a season Plex no longer lists under its key.
    for gone in conn.execute(
        "SELECT show_rating_key, season_number, tmdb_id, tvdb_id FROM pruned_show_seasons"
    ).fetchall():
        if gone["show_rating_key"] not in kept_shows:
            continue
        had = title_ids({**dict(gone), "last_tmdb_id": None, "last_tvdb_id": None})
        scope = ("show season", gone["season_number"])
        sought.update((scope, mark) for mark in _sought_by_ids(had))

    reached: set[str] = set()
    beside_shows: set[str] = set()
    for r in conn.execute(f"SELECT {columns} FROM media_items"):  # nosec B608
        scopes: list[object] = [("season", r["season_number"])]
        if show := r["show_rating_key"]:
            scopes += [_ANY_SHOW, ("show season", r["season_number"])]
        tvdb_id, tmdb_id = title_ids(r)
        marks = [("file", f) for f in title_files(r)]
        if r["file_path"]:
            marks.append(("path", r["file_path"]))
        if tvdb_id is not None:
            marks.append(("tvdb", tvdb_id))
        if tmdb_id is not None:
            marks.append(("tmdb", tmdb_id))
            if tvdb_id is None:
                marks.append(("tmdb alone", tmdb_id))
        keys = [(scope, mark) for scope in scopes for mark in marks]
        # One at a kept show's season's path brings the rest of its show.
        if not paths_of_kept_shows.isdisjoint(keys):
            reached.add(r["id"])
            if show:
                beside_shows.add(show)
        elif not sought.isdisjoint(keys):
            reached.add(r["id"])
    if beside_shows:
        reached.update(
            r[0]
            for r in conn.execute(
                "SELECT id FROM media_items WHERE show_rating_key IN"
                " (SELECT value FROM json_each(?))",
                (json.dumps(list(beside_shows)),),
            )
        )
    return reached


def _sought_by_ids(ids: Ids) -> list[_Key]:
    """What the titles ``ids_match`` says yes to are found by."""
    tvdb_id, tmdb_id = ids
    marks: list[_Key] = [] if tvdb_id is None else [("tvdb", tvdb_id)]
    if tmdb_id is not None:
        # Beside a TVDB id, the TMDB id counts only for a title that has none.
        marks.append(("tmdb" if tvdb_id is None else "tmdb alone", tmdb_id))
    return marks
