"""The notes of what Radarr/Sonarr took of an eviction, kept for the evictor to count."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from mediaman.domain.library.scanner.repository import scheduled_actions
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    note_arr_freed,
    schedule_eviction,
    take_arr_freed,
)
from tests.helpers.factories import insert_media_item

NOW = "2026-06-01T12:00:00+00:00"
#: Long before any note these tests write, so nothing is dropped for its age.
LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)


def _evicting(conn, key: str) -> int:
    insert_media_item(conn, id=key, plex_rating_key=key, file_path=f"/media/{key}.mkv")
    action_id = schedule_eviction(conn, key, "keep_free:x", NOW)
    conn.commit()
    return action_id


def _as_is(path: str) -> str:
    return path


def test_a_note_added_to_the_same_eviction_while_the_notes_are_taken_is_not_lost(conn, db_path):
    first = _evicting(conn, "one")
    note_arr_freed(conn, first, {"/media/one.mkv": 10})
    conn.commit()
    other = sqlite3.connect(db_path, timeout=0)
    other.row_factory = sqlite3.Row
    late: list[str] = []

    def write_late(sql: str) -> None:
        # Another connection notes a later file of the same eviction the moment the notes
        # have been read, as a season's files seen gone over several passes are.
        if late or not sql.lstrip().upper().startswith(("DELETE", "UPDATE", "INSERT")):
            return
        late.append(sql)
        try:
            note_arr_freed(other, first, {"/media/three.mkv": 30})
            other.commit()
        except sqlite3.OperationalError:
            other.rollback()
            late.append("refused")

    conn.set_trace_callback(write_late)
    try:
        taken = take_arr_freed(conn, _as_is, LONG_AGO)
        conn.commit()
    finally:
        conn.set_trace_callback(None)
    if "refused" in late:
        # A writer locked out waits for the commit and writes then.
        note_arr_freed(other, first, {"/media/three.mkv": 30})
        other.commit()
    other.close()

    assert [path for path, _, _ in taken] == ["/media/one.mkv"]
    assert [path for path, _, _ in take_arr_freed(conn, _as_is, LONG_AGO)] == ["/media/three.mkv"]


def test_a_file_no_disk_is_found_for_stays_noted_until_one_is(conn):
    action_id = _evicting(conn, "one")
    note_arr_freed(conn, action_id, {"/media/one.mkv": 10, "/elsewhere/two.mkv": 20})
    conn.commit()

    first = take_arr_freed(
        conn, lambda path: "disk" if path.startswith("/media/") else None, LONG_AGO
    )
    conn.commit()
    later = take_arr_freed(conn, lambda path: "other", LONG_AGO)
    conn.commit()

    assert [(key, size) for key, _, size in first] == [("disk", 10)]
    assert [(key, size) for key, _, size in later] == [("other", 20)]
    assert take_arr_freed(conn, _as_is, LONG_AGO) == []


def test_a_file_no_disk_is_found_for_is_dropped_once_seen_gone_before_what_is_kept(
    conn, monkeypatch
):
    action_id = _evicting(conn, "one")
    monkeypatch.setattr(scheduled_actions, "now_iso", lambda: NOW)
    note_arr_freed(conn, action_id, {"/elsewhere/one.mkv": 10})
    conn.commit()
    seen = datetime.fromisoformat(NOW)

    take_arr_freed(conn, lambda path: None, seen - timedelta(seconds=1))
    conn.commit()
    assert _noted(conn) == 1
    take_arr_freed(conn, lambda path: None, seen + timedelta(seconds=1))
    conn.commit()
    assert _noted(conn) == 0


def _noted(conn) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM eviction_meta WHERE key LIKE 'arr_freed:%'"
    ).fetchone()[0]
