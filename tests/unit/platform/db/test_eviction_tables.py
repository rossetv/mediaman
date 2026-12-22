"""The eviction tables exist on a new database and are added to an older one."""

from __future__ import annotations

import sqlite3

from mediaman.platform.db import init_db

_TABLES = {
    "eviction_days": {"disk_key", "day", "evicted_bytes", "allowed_bytes"},
    "eviction_notices": {
        "disk_key",
        "kind",
        "detail",
        "need_bytes",
        "for_title",
        "for_key",
        "updated_at",
        "reclaimable_bytes",
        "held",
        "free_bytes",
        "next_bytes",
    },
    "copy_checks": {"media_item_id", "checked_at", "found", "reason"},
    "eviction_meta": {"key", "value"},
}


def _columns(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def test_a_new_database_has_the_eviction_tables(tmp_path):
    conn = init_db(str(tmp_path / "new.db"))
    for table, cols in _TABLES.items():
        assert _columns(conn, table) == cols
    conn.close()


def test_an_older_database_gains_the_tables_and_keeps_its_rows(tmp_path):
    path = str(tmp_path / "old.db")
    init_db(path).close()
    old = sqlite3.connect(path)
    for table in _TABLES:
        old.execute(f"DROP TABLE {table}")
    old.execute("INSERT INTO settings (key, value, updated_at) VALUES ('dry_run', 'true', 'x')")
    old.commit()
    old.close()

    conn = init_db(path)
    for table, cols in _TABLES.items():
        assert _columns(conn, table) == cols
    assert conn.execute("SELECT value FROM settings WHERE key='dry_run'").fetchone()[0] == "true"
    conn.close()


def test_a_disk_has_one_row_per_day(tmp_path):
    conn = init_db(str(tmp_path / "d.db"))
    conn.execute("INSERT INTO eviction_days VALUES ('a', '2026-01-01', 1, 2)")
    try:
        conn.execute("INSERT INTO eviction_days VALUES ('a', '2026-01-01', 3, 4)")
    except sqlite3.IntegrityError:
        return
    raise AssertionError("a second row for the same disk and day was accepted")


def test_a_database_from_before_a_stop_recorded_more_gains_the_columns(tmp_path):
    path = str(tmp_path / "old.db")
    init_db(path).close()
    old = sqlite3.connect(path)
    old.execute("ALTER TABLE eviction_notices DROP COLUMN free_bytes")
    old.execute("ALTER TABLE eviction_facts DROP COLUMN evicted_title")
    old.commit()
    old.close()

    conn = init_db(path)

    assert "free_bytes" in _columns(conn, "eviction_notices")
    assert "evicted_title" in _columns(conn, "eviction_facts")
    conn.close()
