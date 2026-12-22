"""The deletion pass run for one eviction: only its row, booked as evicted."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.scanner.deletions import DeletionExecutor, recover_stuck_deletions
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    drop_unstarted_eviction,
    forget_finished_evictions,
    schedule_eviction,
)
from mediaman.shared.time import now_iso
from tests.helpers.factories import insert_media_item, insert_scheduled_action


@pytest.fixture(autouse=True)
def _engine_on(monkeypatch):
    """A delete needs the running engine; this one holds no title, so only Plex's files go."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(
        current, "_published", [FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))]
    )


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / "keep.txt").write_text("x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    return tmp_path


def _film(conn, root, key):
    path = root / f"{key}.mkv"
    path.write_bytes(b"x" * 100)
    insert_media_item(
        conn,
        id=key,
        title=key,
        plex_rating_key=key,
        file_path=str(path),
        file_size_bytes=100,
    )
    conn.execute(
        "UPDATE media_items SET tracked_files = ?, tmdb_id = 603 WHERE id = ?",
        (json.dumps([{"path": str(path), "size": 100}]), key),
    )
    conn.execute(
        "INSERT OR IGNORE INTO settings (key, value, updated_at) "
        "VALUES ('plex_libraries', '[\"1\"]', '2026-01-01')"
    )
    conn.commit()
    return path


def _evict(conn, key, detail="for:Brightwater"):
    action_id = schedule_eviction(conn, key, detail, now_iso())
    conn.commit()
    return action_id


def _removals(conn):
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT media_item_id, action, detail, space_reclaimed_bytes FROM audit_log "
            "WHERE action IN ('evicted', 'deleted') ORDER BY id"
        )
    ]


def test_the_pass_takes_only_the_rows_it_is_given(conn, root):
    victim = _film(conn, root, "victim")
    other = _film(conn, root, "other")
    insert_scheduled_action(
        conn, media_item_id="other", action="scheduled_deletion", execute_at="2020-01-01"
    )
    action_id = _evict(conn, "victim")

    result = DeletionExecutor(conn=conn).execute(only={action_id})

    assert result == {"deleted": 1, "reclaimed_bytes": 100}
    assert not victim.exists()
    assert other.exists()


def test_an_eviction_is_booked_evicted_with_what_the_room_was_for(conn, root):
    _film(conn, root, "film")
    action_id = _evict(conn, "film", "keep_free:/media/movies")

    DeletionExecutor(conn=conn).execute(only={action_id})

    assert _removals(conn) == [("film", "evicted", "keep_free:/media/movies", 100)]
    audit_id = conn.execute("SELECT id FROM audit_log WHERE action = 'evicted'").fetchone()[0]
    assert conn.execute("SELECT audit_id FROM deleted_media").fetchone()[0] == audit_id


def test_an_eviction_cut_off_by_a_crash_is_still_booked_evicted(conn, root):
    path = _film(conn, root, "film")
    action_id = _evict(conn, "film")
    path.unlink()
    conn.execute(
        "UPDATE scheduled_actions SET delete_status = 'deleting', removed_files = ? WHERE id = ?",
        (json.dumps({"paths": [str(path)], "bytes": 100}), action_id),
    )
    conn.commit()

    recover_stuck_deletions(conn)

    assert _removals(conn) == [("film", "evicted", "for:Brightwater", 100)]


def test_a_deletion_not_lined_up_by_the_evictor_is_still_booked_deleted(conn, root):
    _film(conn, root, "film")
    action_id = insert_scheduled_action(
        conn, media_item_id="film", action="scheduled_deletion", execute_at="2020-01-01"
    )

    DeletionExecutor(conn=conn).execute(only={action_id})

    assert [r[1] for r in _removals(conn)] == ["deleted"]


def test_a_part_done_eviction_stays_and_the_next_eviction_finishes_it(conn, root):
    _film(conn, root, "film")
    first = _evict(conn, "film")
    conn.execute(
        "UPDATE scheduled_actions SET removed_files = ? WHERE id = ?",
        (json.dumps({"paths": ["/elsewhere"], "bytes": 5}), first),
    )
    drop_unstarted_eviction(conn, first)

    assert _evict(conn, "film", "for:Another") == first


def test_an_eviction_that_took_nothing_is_dropped_with_its_note(conn, root):
    _film(conn, root, "film")
    action_id = _evict(conn, "film")

    drop_unstarted_eviction(conn, action_id)
    forget_finished_evictions(conn)

    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0
    # The table also holds the start-up record that setup was checked, which is not an eviction's.
    notes = conn.execute(
        "SELECT COUNT(*) FROM eviction_meta WHERE key != 'setup_finished_checked'"
    ).fetchone()[0]
    assert notes == 0
