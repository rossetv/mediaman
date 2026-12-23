"""An import step as the import writes it, for tests that start part-way."""

from __future__ import annotations

import sqlite3

from mediaman.domain.engine.importing import run


def begin_step(
    conn: sqlite3.Connection,
    grab_id: int,
    source_path: str,
    now: str,
    *,
    temp_path: str | None = None,
    target_path: str | None = None,
    old_file_id: int | None = None,
) -> int:
    old = [] if old_file_id is None else [old_file_id]
    run._begin_steps(conn, grab_id, [(source_path, target_path, temp_path, old, None)], now)
    [(step_id,)] = conn.execute("SELECT MAX(id) FROM engine_import_steps").fetchall()
    return int(step_id)
