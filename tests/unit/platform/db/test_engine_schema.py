"""The engine tables: created on every open, additive, and their constraints hold."""

from __future__ import annotations

import re
import sqlite3

import pytest

from mediaman.domain.engine.decide.profiles import profile_from_row
from mediaman.domain.engine.release import quality
from mediaman.platform.db import engine_schema, init_db
from mediaman.platform.db.engine_schema import (
    ENGINE_CONFIG_TABLES,
    ENGINE_SCHEMA_HASHES,
    ENGINE_SCHEMA_VERSION,
    EngineSchemaChangedError,
    engine_schema_hash,
)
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
    "engine_shadow_decisions",
    "engine_events",
    "engine_meta",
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


def test_categories_saved_before_downloads_went_to_them_become_the_ones_used(db_path):
    conn = init_db(str(db_path))
    # As a database from before: its downloads went to the default names whatever was saved.
    conn.execute("DELETE FROM engine_meta WHERE key = 'client_categories_in_use'")
    conn.execute(
        "INSERT INTO engine_download_clients (kind, name, url, category_movie, category_tv)"
        " VALUES ('nzbget', 'Box', 'http://nzb.example', 'films', '')"
    )
    conn.commit()
    conn.close()
    saved = "SELECT category_movie, category_tv, category_anime FROM engine_download_clients"

    conn = init_db(str(db_path))
    assert tuple(conn.execute(saved).fetchone()) == ("mm-movies", "", None)
    conn.execute("UPDATE engine_download_clients SET category_movie = 'films'")
    conn.commit()
    conn.close()

    # Only once: a name saved from then on is the one used, and stays.
    conn = init_db(str(db_path))
    try:
        assert conn.execute(saved).fetchone()[0] == "films"
    finally:
        conn.close()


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


# === Schema version ===


def _engine_rows_with_links(conn: sqlite3.Connection) -> None:
    sid = _series(conn)
    ep = _episode(conn, sid)
    mv = _movie(conn)
    g = _grab(conn, "t1")
    conn.execute("INSERT INTO engine_grab_items (grab_id, episode_id) VALUES (?, ?)", (g, ep))
    fid = conn.execute(
        "INSERT INTO engine_movie_files (movie_id, relative_path, added_at) VALUES (?, 'f.mkv', ?)",
        (mv, NOW),
    ).lastrowid
    conn.execute("UPDATE engine_movies SET file_id = ? WHERE id = ?", (fid, mv))


def _older_engine_db(db_path) -> None:
    """A database whose engine tables were built by a schema with no version stamp."""
    old = sqlite3.connect(db_path)
    old.executescript(SCHEMA)
    old.executescript(
        "CREATE TABLE engine_series (id INTEGER PRIMARY KEY, tmdb_id INTEGER, title TEXT,"
        " added_at TEXT, retired_column TEXT);"
        "INSERT INTO engine_series (tmdb_id, title, added_at) VALUES (1, 'Old', 'x');"
        "CREATE TABLE engine_plex_scans (id INTEGER PRIMARY KEY, folder TEXT);"
        "CREATE TABLE engine_retired_table (id INTEGER PRIMARY KEY);"
    )
    old.execute("INSERT INTO settings (key, value, updated_at) VALUES ('k', 'v', ?)", (NOW,))
    old.commit()
    old.close()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def test_engine_tables_from_an_unversioned_schema_are_rebuilt(db_path):
    _older_engine_db(db_path)
    conn = init_db(str(db_path))
    try:
        assert "retired_column" not in _columns(conn, "engine_series")
        assert "section_id" in _columns(conn, "engine_plex_scans")
        assert "engine_retired_table" not in _tables(conn)
        assert _count(conn, "engine_series") == 0
        assert conn.execute("SELECT value FROM settings WHERE key='k'").fetchone()[0] == "v"
        assert _meta(conn, "schema_version") == str(ENGINE_SCHEMA_VERSION)
    finally:
        conn.close()


def _meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row[0]


def test_a_version_change_before_switch_on_rebuilds_tables_with_linked_rows(db_path):
    conn = init_db(str(db_path))
    _engine_rows_with_links(conn)
    conn.execute("UPDATE engine_meta SET value = '0' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()

    conn = init_db(str(db_path))
    try:
        for table in ("engine_series", "engine_grabs", "engine_grab_items", "engine_movies"):
            assert _count(conn, table) == 0
        assert _meta(conn, "schema_version") == str(ENGINE_SCHEMA_VERSION)
    finally:
        conn.close()


def test_a_version_change_after_switch_on_is_refused_and_keeps_every_row(db_path):
    conn = init_db(str(db_path))
    _engine_rows_with_links(conn)
    conn.execute("INSERT INTO engine_meta (key, value) VALUES ('switched_on_at', ?)", (NOW,))
    conn.execute("UPDATE engine_meta SET value = '0' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()

    with pytest.raises(EngineSchemaChangedError, match="migration"):
        init_db(str(db_path))

    check = sqlite3.connect(db_path)
    try:
        assert _count(check, "engine_series") == 1
        assert _count(check, "engine_grab_items") == 1
        assert _meta(check, "schema_version") == "0"
    finally:
        check.close()


def test_a_switched_on_database_at_the_current_version_opens_and_keeps_rows(db_path):
    conn = init_db(str(db_path))
    _engine_rows_with_links(conn)
    conn.execute("INSERT INTO engine_meta (key, value) VALUES ('switched_on_at', ?)", (NOW,))
    conn.commit()
    conn.close()

    conn = init_db(str(db_path))
    try:
        assert _count(conn, "engine_series") == 1
    finally:
        conn.close()


def test_a_fresh_database_is_stamped_with_the_engine_version(conn):
    assert _meta(conn, "schema_version") == str(ENGINE_SCHEMA_VERSION)
    assert _meta(conn, "switched_on_at") is None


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


def _count_all(path, tables) -> dict[str, int]:
    check = sqlite3.connect(path)
    try:
        return {t: _count(check, t) for t in tables}
    finally:
        check.close()


def _downgrade_version(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE engine_meta SET value = '0' WHERE key = 'schema_version'")
    conn.commit()


def test_a_version_change_with_an_indexer_row_is_refused_and_keeps_every_row(db_path):
    conn = init_db(str(db_path))
    conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('Example Indexer', 'https://indexer.example', 'enc:abc', ?)",
        (NOW,),
    )
    _series(conn)
    _downgrade_version(conn)
    conn.close()
    before = _count_all(db_path, ("engine_indexers", "engine_series"))

    with pytest.raises(EngineSchemaChangedError, match="migration"):
        init_db(str(db_path))

    assert _count_all(db_path, ("engine_indexers", "engine_series")) == before
    assert before["engine_indexers"] == 1


@pytest.mark.parametrize("table", sorted(ENGINE_CONFIG_TABLES))
def test_a_row_in_any_config_table_counts_as_set_up(db_path, table):
    conn = init_db(str(db_path))
    conn.execute("PRAGMA foreign_keys=OFF")
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})") if r[3] and r[4] is None]
    values = {"kind": "movie", "min_quality": "a", "cutoff_quality": "a", "max_quality": "a"}
    row = [values.get(c, "1" if c != "id" else None) for c in cols if c != "id"]
    names = [c for c in cols if c != "id"]
    conn.execute(
        f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})", row
    )
    _downgrade_version(conn)
    conn.close()

    with pytest.raises(EngineSchemaChangedError):
        init_db(str(db_path))


def test_a_version_change_with_only_state_rows_rebuilds(db_path):
    conn = init_db(str(db_path))
    _engine_rows_with_links(conn)
    _downgrade_version(conn)
    conn.close()

    conn = init_db(str(db_path))
    try:
        assert _count(conn, "engine_series") == 0
        assert _meta(conn, "schema_version") == str(ENGINE_SCHEMA_VERSION)
    finally:
        conn.close()


def test_a_version_change_with_only_the_profiles_a_new_database_gets_rebuilds_them(db_path):
    conn = init_db(str(db_path))
    added = _profile_names(conn)
    _downgrade_version(conn)
    conn.close()

    conn = init_db(str(db_path))
    try:
        assert _meta(conn, "schema_version") == str(ENGINE_SCHEMA_VERSION)
        assert _profile_names(conn) == added
    finally:
        conn.close()


def test_the_engine_ddl_matches_the_hash_recorded_for_its_version():
    assert engine_schema_hash() == ENGINE_SCHEMA_HASHES.get(ENGINE_SCHEMA_VERSION), (
        "ENGINE_SCHEMA changed. Bump ENGINE_SCHEMA_VERSION and record the new hash"
        f" ({engine_schema_hash()}) in ENGINE_SCHEMA_HASHES. If the engine may already be"
        " switched on or configured, also write a migration step from the old version."
    )


def test_adding_a_column_without_a_bump_changes_the_hash(monkeypatch):
    before = engine_schema_hash()
    monkeypatch.setattr(
        engine_schema,
        "ENGINE_SCHEMA",
        engine_schema.ENGINE_SCHEMA.replace(
            "path TEXT NOT NULL UNIQUE,", "path TEXT NOT NULL UNIQUE,\n    note TEXT,", 1
        ),
    )
    assert engine_schema_hash() != before
    assert engine_schema_hash() != ENGINE_SCHEMA_HASHES[ENGINE_SCHEMA_VERSION]


def test_editing_only_whitespace_or_comments_keeps_the_hash(monkeypatch):
    before = engine_schema_hash()
    monkeypatch.setattr(
        engine_schema,
        "ENGINE_SCHEMA",
        engine_schema.ENGINE_SCHEMA.replace("(\n    key TEXT", "(  -- a note\n\n  key   TEXT", 1),
    )
    assert engine_schema_hash() == before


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


def _drop_series_evicted_whole(conn: sqlite3.Connection) -> None:
    # SQLite up to at least 3.50 drops a last column by cutting back to the nearest comma
    # in the raw text, here one inside the comment above it, so the table is rebuilt.
    # Foreign keys go off first, or dropping the old table would cascade to the seasons.
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'engine_series'").fetchone()[0]
    indexes = [
        r[0]
        for r in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index'"
            " AND tbl_name = 'engine_series' AND sql IS NOT NULL"
        )
    ]
    sql = re.sub(r"--[^\n]*", "", sql)
    sql = sql[: sql.index(",", sql.rindex("last_refreshed_at"))] + "\n)"
    columns = ", ".join(r[1] for r in conn.execute("PRAGMA table_info(engine_series)"))
    columns = columns.replace(", evicted_whole", "")
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        with conn:
            conn.execute(sql.replace("engine_series", "engine_series_v5", 1))
            conn.execute(
                f"INSERT INTO engine_series_v5 ({columns}) SELECT {columns} FROM engine_series"
            )
            conn.execute("DROP TABLE engine_series")
            conn.execute("ALTER TABLE engine_series_v5 RENAME TO engine_series")
            for index in indexes:
                conn.execute(index)
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def _undo_version_6(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE engine_events")
    conn.execute("DROP INDEX idx_engine_episodes_air_date")
    conn.execute("ALTER TABLE engine_movies DROP COLUMN release_date")
    _drop_series_evicted_whole(conn)


def _undo_version_7(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE engine_episodes DROP COLUMN aired_on")


def _as_version_4(conn: sqlite3.Connection) -> None:
    """Make the open database look as the last release before the shadow table left it."""
    conn.execute("DROP TABLE engine_shadow_decisions")
    _undo_version_7(conn)
    _undo_version_6(conn)
    conn.execute("UPDATE engine_meta SET value = '4' WHERE key = 'schema_version'")
    conn.commit()


def test_a_configured_version_4_database_is_migrated_and_keeps_its_settings(db_path):
    conn = init_db(str(db_path))
    conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('Example Indexer', 'https://indexer.example', 'enc:abc', ?)",
        (NOW,),
    )
    _as_version_4(conn)
    conn.close()

    conn = init_db(str(db_path))
    try:
        assert _meta(conn, "schema_version") == str(ENGINE_SCHEMA_VERSION)
        assert _count(conn, "engine_indexers") == 1
        conn.execute(
            "INSERT INTO engine_shadow_decisions (kind, title_id, title, release_title, guid,"
            " indexer_id, quality, size_bytes, reason, origin, first_decided_at, decided_at)"
            " VALUES ('movie', 1, 'Example', 'Example.2020', 'g', 1, 'q', 1, 'r', 'o', ?, ?)",
            (NOW, NOW),
        )
    finally:
        conn.close()


def test_a_version_older_than_the_oldest_step_is_still_refused_when_configured(db_path):
    conn = init_db(str(db_path))
    conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('Example Indexer', 'https://indexer.example', 'enc:abc', ?)",
        (NOW,),
    )
    conn.execute("UPDATE engine_meta SET value = '3' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()

    with pytest.raises(EngineSchemaChangedError, match="migration"):
        init_db(str(db_path))


def _as_version_5(conn: sqlite3.Connection) -> None:
    """Make the open database look as the last release before the events table left it."""
    _undo_version_7(conn)
    _undo_version_6(conn)
    conn.execute("UPDATE engine_meta SET value = '5' WHERE key = 'schema_version'")
    conn.commit()


def test_a_configured_version_5_database_is_migrated_and_keeps_its_data(db_path):
    conn = init_db(str(db_path))
    conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('Example Indexer', 'https://indexer.example', 'enc:abc', ?)",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO engine_shadow_decisions (kind, title_id, title, release_title, guid,"
        " indexer_id, quality, size_bytes, reason, origin, first_decided_at, decided_at)"
        " VALUES ('movie', 1, 'Example', 'Example.2020', 'g', 1, 'q', 1, 'r', 'o', ?, ?)",
        (NOW, NOW),
    )
    _movie(conn)
    _as_version_5(conn)
    conn.close()

    conn = init_db(str(db_path))
    try:
        assert _meta(conn, "schema_version") == str(ENGINE_SCHEMA_VERSION)
        assert _count(conn, "engine_indexers") == 1
        assert _count(conn, "engine_shadow_decisions") == 1
        assert conn.execute("SELECT release_date FROM engine_movies").fetchall()[0][0] is None
        assert "idx_engine_episodes_air_date" in {
            r[1] for r in conn.execute("PRAGMA index_list(engine_episodes)")
        }
        conn.execute(
            "INSERT INTO engine_events (at, kind, ref, title_kind, tmdb_id, title)"
            " VALUES (?, 'failed', 'r', 'tv', 1, 'Example')",
            (NOW,),
        )
        names = {r[1] for r in conn.execute("PRAGMA index_list(engine_events)")}
        assert {"idx_engine_events_at", "idx_engine_events_title"} <= names
    finally:
        conn.close()


def test_a_version_5_show_evicted_as_a_whole_is_marked_so_by_the_migration(db_path):
    conn = init_db(str(db_path))
    for tmdb_id, policy, evicted in ((1, "none", NOW), (2, "none", None), (3, "all", NOW)):
        series = conn.execute(
            "INSERT INTO engine_series (tmdb_id, title, monitor_new, added_at)"
            " VALUES (?, 'Show', ?, ?)",
            (tmdb_id, policy, NOW),
        ).lastrowid
        conn.execute(
            "INSERT INTO engine_seasons (series_id, season_number, evicted_at) VALUES (?, 1, ?)",
            (series, evicted),
        )
    _as_version_5(conn)
    conn.close()

    conn = init_db(str(db_path))
    try:
        rows = conn.execute("SELECT tmdb_id, evicted_whole FROM engine_series ORDER BY 1")
        assert [tuple(r) for r in rows] == [(1, 1), (2, 0), (3, 0)]
    finally:
        conn.close()


def test_the_migrated_tables_are_the_ones_a_new_database_gets(db_path, tmp_path):
    migrated = init_db(str(db_path))
    _as_version_5(migrated)
    migrated.close()
    migrated = init_db(str(db_path))
    fresh = init_db(str(tmp_path / "fresh.db"))
    try:

        def shape(c, table):
            return [tuple(r) for r in c.execute(f"PRAGMA table_info({table})")]

        for table in ("engine_events", "engine_movies", "engine_series", "engine_episodes"):
            assert shape(migrated, table) == shape(fresh, table)
    finally:
        migrated.close()
        fresh.close()


def test_a_configured_version_6_database_is_migrated_and_keeps_its_episodes(db_path):
    conn = init_db(str(db_path))
    conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('Example Indexer', 'https://indexer.example', 'enc:abc', ?)",
        (NOW,),
    )
    _episode(conn, _series(conn))
    _undo_version_7(conn)
    conn.execute("UPDATE engine_meta SET value = '6' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()

    conn = init_db(str(db_path))
    try:
        assert _meta(conn, "schema_version") == str(ENGINE_SCHEMA_VERSION)
        assert [r["aired_on"] for r in conn.execute("SELECT * FROM engine_episodes")] == [None]
    finally:
        conn.close()


def test_events_are_numbered_without_reuse_after_the_newest_is_deleted(conn):
    insert = (
        "INSERT INTO engine_events (at, kind, ref, title_kind, tmdb_id, title)"
        " VALUES (?, 'failed', 'r', 'tv', 1, 'Example')"
    )
    conn.execute(insert, (NOW,))
    conn.execute("DELETE FROM engine_events")
    assert conn.execute(insert, (NOW,)).lastrowid == 2
