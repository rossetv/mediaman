"""A database a v36 mediaman wrote opens as a fresh one is, with every row it held."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mediaman.platform.db import connection
from tests.helpers.opened_dbs import close_opened_dbs  # noqa: F401

_V36_SCHEMA = Path(__file__).parents[3] / "fixtures" / "db" / "schema_v36.sql"
_T = "2026-05-10T10:00:00+00:00"
_F = "2026-06-10T10:00:00+00:00"
# One or two rows in every v36 table, foreign keys pointing at real rows.
_ROWS = {
    "settings": [
        {"key": "plex_url", "value": "http://plex:32400", "encrypted": 0, "updated_at": _T},
        {"key": "dry_run", "value": "false", "encrypted": 0, "updated_at": _T},
    ],
    "admin_users": [
        {"username": "owner", "password_hash": "$2b$h", "created_at": _T, "email": "o@x.org"},
        {
            "username": "second",
            "password_hash": "$2b$h2",
            "created_at": _T,
            "must_change_password": 1,
            "email": "second@x.org",
        },
    ],
    "admin_sessions": [
        {
            "token": "h1",
            "username": "owner",
            "created_at": _T,
            "expires_at": _F,
            "token_hash": "h1",
        },
    ],
    "media_items": [
        {
            "id": "100",
            "title": "Film",
            "media_type": "movie",
            "plex_library_id": 1,
            "plex_rating_key": "100",
            "radarr_id": 7,
            "added_at": _T,
            "file_path": "/media/movies/Film (2020)",
            "file_size_bytes": 1000,
        },
        {
            "id": "200",
            "title": "Season 1",
            "media_type": "season",
            "show_title": "Show",
            "season_number": 1,
            "plex_library_id": 2,
            "plex_rating_key": "200",
            "sonarr_id": 9,
            "show_rating_key": "199",
            "added_at": _T,
            "file_path": "/media/tv/Show/Season 1",
            "file_size_bytes": 2000,
            "last_watched_at": _T,
        },
    ],
    "scheduled_actions": [
        {
            "media_item_id": "100",
            "action": "scheduled_deletion",
            "scheduled_at": _T,
            "execute_at": _F,
            "notified": 1,
            "delete_status": "pending",
            "token_hash": "th1",
        },
        {
            "media_item_id": "200",
            "action": "protected_forever",
            "scheduled_at": _T,
            "token_used": 1,
            "delete_status": "pending",
            "token_hash": "th2",
        },
    ],
    "kept_shows": [
        {
            "show_rating_key": "199",
            "show_title": "Show",
            "action": "snoozed",
            "execute_at": _F,
            "snooze_duration": "30 days",
            "created_at": _T,
        },
    ],
    "audit_log": [
        {
            "media_item_id": "100",
            "action": "scheduled_deletion",
            "detail": "Scheduled",
            "created_at": _T,
        },
        {
            "media_item_id": "300",
            "action": "deleted",
            "detail": "Deleted: Old",
            "space_reclaimed_bytes": 5000,
            "created_at": _T,
            "actor": "owner",
        },
    ],
    "suggestions": [
        {
            "title": "Pick",
            "year": 2021,
            "media_type": "movie",
            "category": "personal",
            "tmdb_id": 55,
            "created_at": _T,
            "batch_id": "b1",
        },
    ],
    "ratings_cache": [
        {"tmdb_id": 55, "media_type": "movie", "imdb_rating": "7.1", "fetched_at": _T},
    ],
    "download_notifications": [
        {
            "email": "o@x.org",
            "title": "Pick",
            "media_type": "movie",
            "tmdb_id": 55,
            "service": "radarr",
            "notified": 0,
            "created_at": _T,
        },
    ],
    "recent_downloads": [
        {
            "dl_id": "radarr:55",
            "title": "Pick",
            "media_type": "movie",
            "poster_url": "",
            "completed_at": _T,
        },
    ],
    "login_failures": [{"username": "owner", "failure_count": 2, "first_failure_at": _T}],
    "keep_tokens_used": [{"token_hash": "kt1", "used_at": _T}],
    "used_download_tokens": [{"token_hash": "dt1", "expires_at": _F, "used_at": _T}],
    "scan_runs": [{"started_at": _T, "finished_at": _T, "status": "done", "owner_id": "x"}],
    "refresh_runs": [{"started_at": _T, "status": "running", "owner_id": "x", "heartbeat_at": _T}],
    "newsletter_deliveries": [
        {"scheduled_action_id": 1, "recipient": "s@x.org", "sent_at": _T, "attempted_at": _T},
    ],
    "reauth_tickets": [
        {"session_token_hash": "h1", "username": "owner", "granted_at": _T, "expires_at": _F},
    ],
    "delete_intents": [
        {"media_item_id": "100", "target_kind": "radarr", "target_id": "7", "started_at": _T},
    ],
}


# The guest list a v36 database held, which an upgrade drops: owner's address had left it,
# second's was still on it.
_GUESTS = [("O@x.org", 0), ("second@x.org", 1), ("guest@x.org", 1)]


def _v36_database(path: Path) -> dict[str, list[tuple]]:
    """Write a v36 database at *path* and return each table's rows as stored."""
    conn = sqlite3.connect(path)
    conn.executescript(_V36_SCHEMA.read_text())
    conn.execute("PRAGMA foreign_keys = ON")
    for table, rows in _ROWS.items():
        for row in rows:
            conn.execute(
                f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                tuple(row.values()),
            )
    conn.executemany(
        "INSERT INTO subscribers (email, active, created_at) VALUES (?, ?, ?)",
        [(email, active, _T) for email, active in _GUESTS],
    )
    conn.execute(
        "INSERT INTO arr_search_throttle (key, last_triggered_at, search_count)"
        " VALUES ('radarr:55', ?, 3)",
        (_T,),
    )
    conn.commit()
    stored = {
        table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in _ROWS
    }
    conn.close()
    return stored


def _shape(conn: sqlite3.Connection) -> dict[str, object]:
    objects = conn.execute(
        "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    return {
        "objects": [tuple(o) for o in objects],
        "columns": {
            name: [tuple(c)[1:] for c in conn.execute(f"PRAGMA table_info({name})")]
            for kind, name in objects
            if kind == "table"
        },
    }


@pytest.fixture
def upgraded(tmp_path):
    path = tmp_path / "v36.db"
    stored = _v36_database(path)
    connection.check_schema_version(str(path))
    connection.init_db(str(path)).close()
    return connection.init_db(str(path)), stored


def test_an_upgraded_v36_database_has_the_schema_of_a_fresh_one(upgraded, tmp_path):
    conn, _ = upgraded

    fresh = connection.init_db(str(tmp_path / "fresh.db"))

    assert _shape(conn) == _shape(fresh)


# What an upgrade adds: an install that already had people has finished setup, and the
# check that found it is not made again.
_ADDED = {
    ("settings", "setup_finished"),
    ("settings", "setup_plex_address"),
    ("eviction_meta", "setup_finished_checked"),
}


def test_an_upgraded_v36_database_keeps_every_row_as_it_was(upgraded):
    conn, stored = upgraded

    for table, rows in stored.items():
        now = conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        now = [r for r in now if (table, dict(r).get("key")) not in _ADDED]
        assert [tuple(r)[: len(old)] for r, old in zip(now, rows, strict=True)] == rows, table


def test_an_upgraded_v36_database_with_people_has_finished_setup_and_nothing_else_is_added(
    upgraded,
):
    conn, stored = upgraded

    for table in ("settings", "eviction_meta"):
        before = {r["key"] for r in conn.execute(f"SELECT key FROM {table}")} - {
            key for t, key in _ADDED if t == table
        }
        had = {r[0] for r in stored.get(table, [])}
        assert before == had, table
    for table, key in _ADDED:
        assert conn.execute(f"SELECT 1 FROM {table} WHERE key = ?", (key,)).fetchone(), key
    setting = conn.execute("SELECT value FROM settings WHERE key = 'setup_finished'").fetchone()
    assert setting[0] == "true"


def test_an_upgraded_v36_database_is_sound(upgraded):
    conn, _ = upgraded

    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_an_upgrade_drops_the_guest_list_and_turns_off_the_weekly_email_it_kept_off(upgraded):
    conn, _ = upgraded

    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    weekly = dict(conn.execute("SELECT username, notify_weekly FROM admin_users").fetchall())
    assert "subscribers" not in tables
    assert weekly == {"owner": 0, "second": None}


def test_an_upgrade_drops_the_old_search_bookkeeping_and_keeps_the_id_map(upgraded):
    conn, _ = upgraded

    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "arr_search_throttle" not in tables
    assert "arr_id_map" in tables
