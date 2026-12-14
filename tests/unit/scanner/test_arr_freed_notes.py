"""The notes of what Radarr/Sonarr took of an eviction, kept for the evictor to count."""

from __future__ import annotations

import sqlite3

from mediaman.scanner.repository.scheduled_actions import (
    note_arr_freed,
    schedule_eviction,
    take_arr_freed,
)
from tests.helpers.factories import insert_media_item

NOW = "2026-06-01T12:00:00+00:00"


def _evicting(conn, key: str) -> int:
    insert_media_item(conn, id=key, plex_rating_key=key, file_path=f"/media/{key}.mkv")
    action_id = schedule_eviction(conn, key, "keep_free:x", NOW)
    conn.commit()
    return action_id


def _as_is(path: str) -> str:
    return path


def test_a_note_written_while_the_notes_are_taken_is_not_lost(conn, db_path):
    first = _evicting(conn, "one")
    second = _evicting(conn, "two")
    note_arr_freed(conn, first, {"/media/one.mkv": 10})
    conn.commit()
    other = sqlite3.connect(db_path, timeout=0)
    other.row_factory = sqlite3.Row
    late: list[str] = []

    def write_late(sql: str) -> None:
        # Another connection notes a file the moment the notes have been read.
        if late or not sql.lstrip().upper().startswith(("DELETE", "UPDATE", "INSERT")):
            return
        late.append(sql)
        try:
            note_arr_freed(other, second, {"/media/two.mkv": 20})
            other.commit()
        except sqlite3.OperationalError:
            other.rollback()
            late.append("refused")

    conn.set_trace_callback(write_late)
    try:
        taken = take_arr_freed(conn, _as_is)
        conn.commit()
    finally:
        conn.set_trace_callback(None)
    if "refused" in late:
        # A writer locked out waits for the commit and writes then.
        note_arr_freed(other, second, {"/media/two.mkv": 20})
        other.commit()
    other.close()

    assert [path for path, _, _ in taken] == ["/media/one.mkv"]
    assert [path for path, _, _ in take_arr_freed(conn, _as_is)] == ["/media/two.mkv"]


def test_a_file_no_disk_is_found_for_stays_noted_until_one_is(conn):
    action_id = _evicting(conn, "one")
    note_arr_freed(conn, action_id, {"/media/one.mkv": 10, "/elsewhere/two.mkv": 20})
    conn.commit()

    first = take_arr_freed(conn, lambda path: "disk" if path.startswith("/media/") else None)
    conn.commit()
    later = take_arr_freed(conn, lambda path: "other")
    conn.commit()

    assert [(key, size) for key, _, size in first] == [("disk", 10)]
    assert [(key, size) for key, _, size in later] == [("other", 20)]
    assert take_arr_freed(conn, _as_is) == []
