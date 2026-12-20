"""The engine tables: created on every open, additive, and their constraints hold."""

from __future__ import annotations

import sqlite3

import pytest

from mediaman.platform.db import init_db
from mediaman.platform.db.schema_definition import SCHEMA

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
        " state, created_at, updated_at) VALUES (?, 'tv', 1, 'Show.S01E01', 'press', ?, ?, ?)",
        (tracking_id, state, NOW, NOW),
    )
    return int(cur.lastrowid or 0)


def test_init_db_creates_every_engine_table(conn):
    assert _tables(conn) >= ENGINE_TABLES


def test_existing_db_without_engine_tables_gains_them_and_keeps_rows(db_path):
    old = sqlite3.connect(db_path)
    old.executescript(SCHEMA)
    old.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('k', 'v', ?)",
        (NOW,),
    )
    old.commit()
    assert not (ENGINE_TABLES & _tables(old))
    old.close()

    conn = init_db(str(db_path))
    try:
        assert _tables(conn) >= ENGINE_TABLES
        assert conn.execute("SELECT value FROM settings WHERE key='k'").fetchone()[0] == "v"
    finally:
        conn.close()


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


def test_unknown_grab_state_is_refused(conn):
    with pytest.raises(sqlite3.IntegrityError):
        _grab(conn, "t1", state="exploded")


def test_unknown_import_step_is_refused(conn):
    g = _grab(conn, "t1")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO engine_import_steps (grab_id, source_path, step, updated_at)"
            " VALUES (?, '/a', 'teleported', ?)",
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
