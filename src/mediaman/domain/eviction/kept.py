"""Which titles are kept under another key, asked of many titles at once.

The rules stay ``is_kept_under_another_key``'s: only a live keep can make it answer yes, so it
is asked of the titles a live keep could reach and of no other. What could be reached is taken
wider than the rules (libraries, what was since removed), never narrower.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection

from mediaman.domain.library.scanner.repository.rekeyed import (
    ids_match,
    is_kept_under_another_key,
    title_files,
    title_ids,
)
from mediaman.shared.time import now_iso


def kept_under_another_key(conn: sqlite3.Connection, media_ids: Collection[str]) -> set[str]:
    """Those of *media_ids* that ``is_kept_under_another_key`` says yes to."""
    reached = _a_keep_could_reach(conn)
    return {i for i in media_ids if i in reached and is_kept_under_another_key(conn, i)}


def _a_keep_could_reach(conn: sqlite3.Connection) -> set[str]:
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
    files = {r["id"]: title_files(r) for r in rows}
    ids = {r["id"]: title_ids(r) for r in rows}
    of_kept_shows = [r for r in rows if r["show_rating_key"] in kept_shows]

    def same_file_or_ids(a: sqlite3.Row, b: sqlite3.Row) -> bool:
        return bool(files[a["id"]] & files[b["id"]]) or ids_match(ids[a["id"]], ids[b["id"]])

    def same_path(a: sqlite3.Row, b: sqlite3.Row) -> bool:
        return bool(a["file_path"]) and a["file_path"] == b["file_path"]

    reached: set[str] = set()
    # A kept film or season: its path, its file or its ids, in the same season.
    for keep in (r for r in rows if r["id"] in kept):
        reached.update(
            r["id"]
            for r in rows
            if r["season_number"] == keep["season_number"]
            and (same_path(r, keep) or same_file_or_ids(r, keep))
        )
    # A kept show: another key of one of its seasons, or of its show.
    for season in of_kept_shows:
        for r in rows:
            same_season = r["season_number"] == season["season_number"]
            if same_season and same_path(r, season):
                reached.add(r["id"])
                show = r["show_rating_key"]
                reached.update(o["id"] for o in rows if show and o["show_rating_key"] == show)
            if same_season and same_file_or_ids(r, season):
                reached.add(r["id"])
            if r["show_rating_key"] and ids_match(ids[r["id"]], ids[season["id"]]):
                reached.add(r["id"])
    # A kept show that had a season Plex no longer lists under its key.
    for gone in conn.execute(
        "SELECT show_rating_key, season_number, tmdb_id, tvdb_id FROM pruned_show_seasons"
    ).fetchall():
        if gone["show_rating_key"] not in kept_shows:
            continue
        had = title_ids({**dict(gone), "last_tmdb_id": None, "last_tvdb_id": None})
        reached.update(
            r["id"]
            for r in rows
            if r["show_rating_key"]
            and r["season_number"] == gone["season_number"]
            and ids_match(ids[r["id"]], had)
        )
    return reached
