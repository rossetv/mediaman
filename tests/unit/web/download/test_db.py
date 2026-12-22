"""The recent_downloads table."""

from __future__ import annotations

import sqlite3

import pytest

from mediaman.platform.db import init_db


class TestRecentDownloadsTable:
    def test_recent_downloads_table_exists(self, db_path):
        """Migration v9 creates the recent_downloads table."""
        conn = init_db(str(db_path))
        tables = [
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        ]
        assert "recent_downloads" in tables

    def test_recent_downloads_columns(self, db_path):
        conn = init_db(str(db_path))
        cols = [r[1] for r in conn.execute("PRAGMA table_info(recent_downloads)").fetchall()]
        assert "dl_id" in cols
        assert "title" in cols
        assert "media_type" in cols
        assert "poster_url" in cols
        assert "completed_at" in cols

    def test_recent_downloads_unique_dl_id(self, db_path):
        """dl_id has a UNIQUE constraint — duplicate inserts fail."""
        conn = init_db(str(db_path))
        conn.execute(
            "INSERT INTO recent_downloads (dl_id, title, media_type) VALUES (?, ?, ?)",
            ("radarr:Dune", "Dune", "movie"),
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO recent_downloads (dl_id, title, media_type) VALUES (?, ?, ?)",
                ("radarr:Dune", "Dune", "movie"),
            )
