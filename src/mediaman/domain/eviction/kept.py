"""Which titles are kept under another key, asked of many titles at once.

The rules stay ``is_kept_under_another_key``'s: only a live keep can make it answer yes, so it
is asked of the titles a live keep could reach and of no other. What could be reached is taken
wider than the rules (libraries, what was since removed), never narrower.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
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
    rows = conn.execute(
        "SELECT id, file_path, season_number, show_rating_key, tmdb_id, tvdb_id, last_tmdb_id,"
        " last_tvdb_id, tracked_files, episode_keys FROM media_items"
    ).fetchall()
    # Each title under all it can be found by, so that a keep is looked up, not compared.
    found_by: defaultdict[_Key, list[str]] = defaultdict(list)
    shows: defaultdict[str, list[str]] = defaultdict(list)
    show_of: dict[str, str] = {}
    for r in rows:
        scopes: list[object] = [("season", r["season_number"])]
        if show := r["show_rating_key"]:
            shows[show].append(r["id"])
            show_of[r["id"]] = show
            scopes += [_ANY_SHOW, ("show season", r["season_number"])]
        tvdb_id, tmdb_id = title_ids(r)
        marks: list[_Key] = [("file", f) for f in title_files(r)]
        if r["file_path"]:
            marks.append(("path", r["file_path"]))
        if tvdb_id is not None:
            marks.append(("tvdb", tvdb_id))
        if tmdb_id is not None:
            marks.append(("tmdb", tmdb_id))
            if tvdb_id is None:
                marks.append(("tmdb alone", tmdb_id))
        for scope in scopes:
            for mark in marks:
                found_by[scope, mark].append(r["id"])

    sought: set[_Key] = set()
    paths_of_kept_shows: set[_Key] = set()
    for r in rows:
        in_kept_show = r["show_rating_key"] in kept_shows
        if r["id"] not in kept and not in_kept_show:
            continue
        season = ("season", r["season_number"])
        ids = _sought_by_ids(title_ids(r))
        marks = [("file", f) for f in title_files(r)] + ids
        path = [("path", r["file_path"])] if r["file_path"] else []
        # A kept film or season: its path, its file or its ids, in the same season.
        if r["id"] in kept:
            sought.update((season, mark) for mark in marks + path)
        # A kept show: another key of one of its seasons, or of its show.
        if in_kept_show:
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
    for key in sought:
        reached.update(found_by.get(key, ()))
    # One at a kept show's season's path brings the rest of its show.
    beside = {i for key in paths_of_kept_shows for i in found_by.get(key, ())}
    reached |= beside
    for show in {show_of[i] for i in beside if i in show_of}:
        reached.update(shows[show])
    return reached


def _sought_by_ids(ids: Ids) -> list[_Key]:
    """What the titles ``ids_match`` says yes to are found by."""
    tvdb_id, tmdb_id = ids
    marks: list[_Key] = [] if tvdb_id is None else [("tvdb", tvdb_id)]
    if tmdb_id is not None:
        # Beside a TVDB id, the TMDB id counts only for a title that has none.
        marks.append(("tmdb" if tvdb_id is None else "tmdb alone", tmdb_id))
    return marks
