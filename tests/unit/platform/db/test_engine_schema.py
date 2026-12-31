"""The engine tables: their constraints hold, and a new library has a profile to go by."""

from __future__ import annotations

import sqlite3

import pytest

from mediaman.domain.engine.decide.profiles import profile_from_row
from mediaman.domain.engine.release import quality
from mediaman.platform.db import init_db

ENGINE_TABLES = {
    "engine_root_folders",
    "engine_quality_profiles",
    "engine_library_settings",
    "engine_series",
    "engine_seasons",
    "engine_episodes",
    "engine_episode_files",
    "engine_movie_files",
    "engine_movies",
    "engine_title_aliases",
    "engine_indexers",
    "engine_indexer_status",
    "engine_download_clients",
    "engine_remote_path_mappings",
    "engine_search_jobs",
    "engine_release_candidates",
    "engine_grabs",
    "engine_grab_items",
    "engine_import_steps",
    "engine_blocklist",
    "engine_wanted_attempts",
    "engine_plex_scans",
    "engine_plex_credits",
    "engine_events",
    "engine_meta",
    "engine_disks",
    "engine_moves",
    "engine_parted_files",
}

NOW = "2026-01-01T12:00:00+00:00"


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {r[0] for r in rows}


def _series(conn: sqlite3.Connection, tmdb_id: int = 1) -> int:
    cur = conn.execute(
        "INSERT INTO engine_series (tmdb_id, title, added_at) VALUES (?, 'Show', ?)",
        (tmdb_id, NOW),
    )
    return int(cur.lastrowid or 0)


def _episode(conn: sqlite3.Connection, series_id: int, number: int = 1) -> int:
    cur = conn.execute(
        "INSERT INTO engine_episodes (series_id, season_number, episode_number) VALUES (?, 1, ?)",
        (series_id, number),
    )
    return int(cur.lastrowid or 0)


def _movie(conn: sqlite3.Connection, tmdb_id: int = 10) -> int:
    cur = conn.execute(
        "INSERT INTO engine_movies (tmdb_id, title, added_at) VALUES (?, 'Film', ?)",
        (tmdb_id, NOW),
    )
    return int(cur.lastrowid or 0)


def _grab(conn: sqlite3.Connection, tracking_id: str, state: str = "sending") -> int:
    cur = conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin,"
        " state, state_since, created_at, updated_at)"
        " VALUES (?, 'tv', 1, 'Show.S01E01', 'press', ?, ?, ?, ?)",
        (tracking_id, state, NOW, NOW, NOW),
    )
    return int(cur.lastrowid or 0)


def test_init_db_creates_every_engine_table(conn):
    assert _tables(conn) >= ENGINE_TABLES


def test_init_db_twice_keeps_engine_rows(db_path):
    first = init_db(str(db_path))
    _series(first)
    first.commit()
    first.close()

    second = init_db(str(db_path))
    try:
        assert second.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 1
    finally:
        second.close()


def test_second_active_grab_item_for_an_episode_is_refused(conn):
    ep = _episode(conn, _series(conn))
    g1, g2 = _grab(conn, "t1"), _grab(conn, "t2")
    conn.execute("INSERT INTO engine_grab_items (grab_id, episode_id) VALUES (?, ?)", (g1, ep))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO engine_grab_items (grab_id, episode_id) VALUES (?, ?)", (g2, ep))


def test_second_active_grab_item_for_a_movie_is_refused(conn):
    mv = _movie(conn)
    g1, g2 = _grab(conn, "t1"), _grab(conn, "t2")
    conn.execute("INSERT INTO engine_grab_items (grab_id, movie_id) VALUES (?, ?)", (g1, mv))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO engine_grab_items (grab_id, movie_id) VALUES (?, ?)", (g2, mv))


def test_inactive_grab_items_may_repeat_for_one_episode(conn):
    ep = _episode(conn, _series(conn))
    g1, g2, g3 = _grab(conn, "t1"), _grab(conn, "t2"), _grab(conn, "t3")
    for g in (g1, g2):
        conn.execute(
            "INSERT INTO engine_grab_items (grab_id, episode_id, active) VALUES (?, ?, 0)",
            (g, ep),
        )
    conn.execute("INSERT INTO engine_grab_items (grab_id, episode_id) VALUES (?, ?)", (g3, ep))


def test_tracking_id_is_unique(conn):
    _grab(conn, "same")
    with pytest.raises(sqlite3.IntegrityError):
        _grab(conn, "same")


def test_grab_state_and_import_step_are_not_restricted_by_the_schema(conn):
    g = _grab(conn, "t1", state="a_state_added_later")
    conn.execute(
        "INSERT INTO engine_import_steps (grab_id, source_path, step, updated_at)"
        " VALUES (?, '/a', 'a_step_added_later', ?)",
        (g, NOW),
    )


@pytest.mark.parametrize("cols", [(None, None), (1, 1)])
def test_grab_item_needs_exactly_one_of_episode_or_movie(conn, cols):
    ep = _episode(conn, _series(conn))
    mv = _movie(conn)
    g = _grab(conn, "t1")
    episode_id, movie_id = (ep if cols[0] else None, mv if cols[1] else None)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO engine_grab_items (grab_id, episode_id, movie_id) VALUES (?, ?, ?)",
            (g, episode_id, movie_id),
        )


def test_deleting_a_series_removes_its_seasons_and_episodes(conn):
    sid = _series(conn)
    conn.execute("INSERT INTO engine_seasons (series_id, season_number) VALUES (?, 1)", (sid,))
    _episode(conn, sid)
    conn.execute("DELETE FROM engine_series WHERE id = ?", (sid,))
    assert conn.execute("SELECT COUNT(*) FROM engine_seasons").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM engine_episodes").fetchone()[0] == 0


def test_series_tmdb_id_is_unique_but_episode_tmdb_ids_may_repeat(conn):
    sid = _series(conn, tmdb_id=5)
    with pytest.raises(sqlite3.IntegrityError):
        _series(conn, tmdb_id=5)
    for n in (1, 2):
        conn.execute(
            "INSERT INTO engine_episodes (series_id, season_number, episode_number,"
            " tmdb_episode_id) VALUES (?, 1, ?, 99)",
            (sid, n),
        )


def test_inactive_grab_items_may_repeat_for_one_movie(conn):
    mv = _movie(conn)
    for tracking_id in ("t1", "t2"):
        conn.execute(
            "INSERT INTO engine_grab_items (grab_id, movie_id, active) VALUES (?, ?, 0)",
            (_grab(conn, tracking_id), mv),
        )
    conn.execute(
        "INSERT INTO engine_grab_items (grab_id, movie_id) VALUES (?, ?)", (_grab(conn, "t3"), mv)
    )


def test_active_flag_must_be_zero_or_one(conn):
    ep = _episode(conn, _series(conn))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO engine_grab_items (grab_id, episode_id, active) VALUES (?, ?, 2)",
            (_grab(conn, "t1"), ep),
        )


def _movie_file(conn: sqlite3.Connection, movie_id: int, grab_id: int | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO engine_movie_files (movie_id, relative_path, added_at, imported_from_grab_id)"
        " VALUES (?, 'Film.mkv', ?, ?)",
        (movie_id, NOW, grab_id),
    )
    return int(cur.lastrowid or 0)


def _episode_file(conn: sqlite3.Connection, series_id: int, grab_id: int | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO engine_episode_files (series_id, relative_path, added_at,"
        " imported_from_grab_id) VALUES (?, 'S01E01.mkv', ?, ?)",
        (series_id, NOW, grab_id),
    )
    return int(cur.lastrowid or 0)


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def test_deleting_a_movie_whose_current_file_is_set_removes_it_and_its_files(conn):
    mv = _movie(conn)
    fid = _movie_file(conn, mv)
    conn.execute("UPDATE engine_movies SET file_id = ? WHERE id = ?", (fid, mv))
    conn.execute("DELETE FROM engine_movies WHERE id = ?", (mv,))
    assert _count(conn, "engine_movies") == 0
    assert _count(conn, "engine_movie_files") == 0


def test_deleting_a_movies_current_file_leaves_the_movie_without_one(conn):
    mv = _movie(conn)
    fid = _movie_file(conn, mv)
    conn.execute("UPDATE engine_movies SET file_id = ? WHERE id = ?", (fid, mv))
    conn.execute("DELETE FROM engine_movie_files WHERE id = ?", (fid,))
    assert (
        conn.execute("SELECT file_id FROM engine_movies WHERE id = ?", (mv,)).fetchone()[0] is None
    )


def test_deleting_an_episodes_current_file_leaves_the_episode_without_one(conn):
    sid = _series(conn)
    ep = _episode(conn, sid)
    fid = _episode_file(conn, sid)
    conn.execute("UPDATE engine_episodes SET file_id = ? WHERE id = ?", (fid, ep))
    conn.execute("DELETE FROM engine_episode_files WHERE id = ?", (fid,))
    assert (
        conn.execute("SELECT file_id FROM engine_episodes WHERE id = ?", (ep,)).fetchone()[0]
        is None
    )


def test_deleting_a_grab_keeps_the_files_it_produced(conn):
    sid = _series(conn)
    mv = _movie(conn)
    g = _grab(conn, "t1")
    _episode_file(conn, sid, g)
    _movie_file(conn, mv, g)
    conn.execute("DELETE FROM engine_grabs WHERE id = ?", (g,))
    assert _count(conn, "engine_episode_files") == 1
    assert _count(conn, "engine_movie_files") == 1
    for table in ("engine_episode_files", "engine_movie_files"):
        assert conn.execute(f"SELECT imported_from_grab_id FROM {table}").fetchone()[0] is None


def test_deleting_a_series_with_an_active_grab_item_removes_the_item_not_the_grab(conn):
    sid = _series(conn)
    ep = _episode(conn, sid)
    g = _grab(conn, "t1")
    conn.execute("INSERT INTO engine_grab_items (grab_id, episode_id) VALUES (?, ?)", (g, ep))
    conn.execute("DELETE FROM engine_series WHERE id = ?", (sid,))
    assert _count(conn, "engine_grab_items") == 0
    assert _count(conn, "engine_grabs") == 1


def _alias(conn, alias, season=None, source="tmdb", title_id=1):
    conn.execute(
        "INSERT INTO engine_title_aliases (kind, title_id, alias, alias_normalised,"
        " season_number, source) VALUES ('series', ?, ?, ?, ?, ?)",
        (title_id, alias, alias.lower(), season, source),
    )


@pytest.mark.parametrize("season", [None, 2])
def test_the_same_alias_twice_for_one_title_and_source_is_refused(conn, season):
    _alias(conn, "Show", season)
    with pytest.raises(sqlite3.IntegrityError):
        _alias(conn, "SHOW", season)


def test_an_alias_may_repeat_across_seasons_sources_and_titles(conn):
    _alias(conn, "Show")
    _alias(conn, "Show", season=1)
    _alias(conn, "Show", source="user")
    _alias(conn, "Show", title_id=2)


def test_a_refresh_can_upsert_an_alias(conn):
    _alias(conn, "Show")
    conn.execute(
        "INSERT INTO engine_title_aliases (kind, title_id, alias, alias_normalised, source)"
        " VALUES ('series', 1, 'SHOW', 'show', 'tmdb')"
        " ON CONFLICT (kind, title_id, alias_normalised, COALESCE(season_number, -1), source)"
        " DO UPDATE SET alias = excluded.alias"
    )
    assert [r[0] for r in conn.execute("SELECT alias FROM engine_title_aliases")] == ["SHOW"]


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("engine_grab_items", "episode_id"),
        ("engine_grab_items", "movie_id"),
        ("engine_episode_files", "imported_from_grab_id"),
        ("engine_movie_files", "imported_from_grab_id"),
        ("engine_movies", "file_id"),
        ("engine_blocklist", "release_title"),
    ],
)
def test_looking_up_rows_by_a_foreign_key_uses_an_index(conn, table, column):
    plan = conn.execute(f"EXPLAIN QUERY PLAN SELECT 1 FROM {table} WHERE {column} = 1").fetchall()
    assert any("USING" in row[-1] and "INDEX" in row[-1] for row in plan), plan


def _profile_names(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    rows = conn.execute("SELECT kind, name FROM engine_quality_profiles ORDER BY kind, name")
    return [(r[0], r[1]) for r in rows]


def test_a_new_database_starts_with_a_profile_for_films_and_one_for_tv(conn):
    rows = {
        row["kind"]: profile_from_row(row)
        for row in conn.execute("SELECT * FROM engine_quality_profiles")
    }
    assert set(rows) == {"movie", "tv"} and len(_profile_names(conn)) == 2
    for profile in rows.values():
        # 1080p with upgrades, and never a remux of either height.
        assert profile.allows(quality.WEBDL_1080P) and profile.upgrades_allowed
        assert profile.cutoff == quality.BLURAY_1080P
        assert not profile.allows(quality.REMUX_1080P)
        assert not profile.allows(quality.WEBDL_2160P)
        assert profile.dolby_vision_allowed


def test_an_engine_never_switched_on_with_no_profile_is_given_them_and_its_libraries_too(db_path):
    conn = init_db(str(db_path))
    conn.execute("DELETE FROM engine_quality_profiles")
    for plex_library, kind in (("1", "movie"), ("2", "anime")):
        conn.execute(
            "INSERT INTO engine_library_settings (plex_library_id, kind) VALUES (?, ?)",
            (plex_library, kind),
        )
    conn.commit()
    conn.close()

    conn = init_db(str(db_path))
    try:
        given = conn.execute(
            "SELECT p.kind FROM engine_library_settings s JOIN engine_quality_profiles p"
            " ON p.id = s.profile_id ORDER BY s.plex_library_id"
        ).fetchall()
        assert [r[0] for r in given] == ["movie", "tv"]
    finally:
        conn.close()


def test_an_engine_that_was_switched_on_keeps_exactly_its_own_profiles(db_path):
    conn = init_db(str(db_path))
    conn.execute("DELETE FROM engine_quality_profiles")
    conn.execute("INSERT INTO engine_meta (key, value) VALUES ('switched_on_at', '2026')")
    conn.commit()
    conn.close()

    conn = init_db(str(db_path))
    try:
        assert _profile_names(conn) == []
    finally:
        conn.close()


def test_every_set_null_foreign_key_column_has_an_index(conn):
    missing = []
    for (table,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE name LIKE 'engine\\_%' ESCAPE '\\' AND type = 'table'"
    ).fetchall():
        for fk in conn.execute(f"PRAGMA foreign_key_list({table})").fetchall():
            if fk["on_delete"] != "SET NULL":
                continue
            indexed = any(
                conn.execute(f"PRAGMA index_info({ix['name']})").fetchall()[0]["name"] == fk["from"]
                for ix in conn.execute(f"PRAGMA index_list({table})").fetchall()
            )
            if not indexed:
                missing.append((table, fk["from"]))
    assert missing == []


def test_events_are_numbered_without_reuse_after_the_newest_is_deleted(conn):
    insert = (
        "INSERT INTO engine_events (at, kind, ref, title_kind, tmdb_id, title)"
        " VALUES (?, 'failed', 'r', 'tv', 1, 'Example')"
    )
    conn.execute(insert, (NOW,))
    conn.execute("DELETE FROM engine_events")
    assert conn.execute(insert, (NOW,)).lastrowid == 2
