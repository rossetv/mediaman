"""Tests for delete-roots config parsing and two-phase delete / crash recovery."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from mediaman.domain.engine import current
from mediaman.domain.library.scanner.deletions import DeletionExecutor
from mediaman.platform.db import init_db
from mediaman.platform.storage import DeletionRefused, TrackedFilesResult
from tests.helpers.factories import (
    insert_media_item,
    insert_scheduled_action,
    scheduled_ids,
)
from tests.helpers.fake_engine import FakeEngine


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


class TestTwoPhaseDelete:
    """Deletions must mark a 'deleting' status before the rm so a
    crash mid-way can be recovered by recover_stuck_deletions."""

    @pytest.fixture(autouse=True)
    def _engine_on(self, monkeypatch):
        """A delete needs the running engine."""
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        monkeypatch.setattr(current, "_published", [FakeEngine(now=datetime.now(UTC))])

    def _insert_item(self, conn, item_id, file_path, size=1_000_000):
        insert_media_item(
            conn,
            id=item_id,
            title=f"t-{item_id}",
            plex_rating_key=item_id,
            file_path=file_path,
            file_size_bytes=size,
        )
        conn.execute(
            "UPDATE media_items SET tracked_files = ? WHERE id = ?",
            (json.dumps([{"path": file_path, "size": size}]), item_id),
        )
        conn.commit()

    def _due_file(self, conn, monkeypatch, tmp_path, item_id):
        """An item whose one file is on disk inside the delete folder."""
        file = tmp_path / "film.mkv"
        file.write_bytes(b"x")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
        self._insert_item(conn, item_id, file_path=str(file), size=1)

    def _insert_sched(self, conn, item_id, past, *, status="pending"):
        insert_scheduled_action(
            conn,
            media_item_id=item_id,
            action="scheduled_deletion",
            token=f"tok-{item_id}",
            execute_at=past,
            token_used=False,
            delete_status=status,
        )

    @pytest.mark.usefixtures("removal_on_this_thread")
    def test_marks_deleting_before_rm_and_deletes_row_after(
        self,
        conn,
        monkeypatch,
        freezer,
        tmp_path,
    ):
        """Happy path: row flips through 'deleting' then is removed."""
        now = datetime.now(UTC)
        past = (now - timedelta(seconds=1)).isoformat()
        self._due_file(conn, monkeypatch, tmp_path, "d1")
        self._insert_sched(conn, "d1", past)

        seen: dict[str, str | None] = {}

        def fake_delete(tracked, **kwargs):
            row = conn.execute(
                "SELECT delete_status FROM scheduled_actions WHERE media_item_id='d1'"
            ).fetchone()
            seen["status_during_rm"] = row["delete_status"]
            return TrackedFilesResult(removed=[], bytes_freed=0, not_found=[])

        with patch(
            "mediaman.domain.library.scanner.deletions.delete_tracked_files",
            side_effect=fake_delete,
        ):
            executor = DeletionExecutor(conn=conn)
            result = executor.execute(only=scheduled_ids(conn))

        assert seen["status_during_rm"] == "deleting"
        assert result["deleted"] == 1
        row = conn.execute("SELECT * FROM scheduled_actions WHERE media_item_id='d1'").fetchone()
        assert row is None

    def test_rollback_on_value_error(self, conn, monkeypatch, freezer, tmp_path):
        """When the removal refuses, the marker must roll back to pending
        so a later run can retry."""
        now = datetime.now(UTC)
        past = (now - timedelta(seconds=1)).isoformat()
        self._due_file(conn, monkeypatch, tmp_path, "d2")
        self._insert_sched(conn, "d2", past)

        with patch(
            "mediaman.domain.library.scanner.deletions.delete_tracked_files",
            side_effect=DeletionRefused("outside allowed roots"),
        ) as removal:
            executor = DeletionExecutor(conn=conn)
            executor.execute(only=scheduled_ids(conn))

        removal.assert_called_once()

        row = conn.execute(
            "SELECT delete_status FROM scheduled_actions WHERE media_item_id='d2'"
        ).fetchone()
        assert row is not None
        assert row["delete_status"] == "pending"

    def test_recover_file_still_present_resets_to_pending(
        self,
        conn,
        tmp_path,
    ):
        """Recovery: a 'deleting' row whose file is still on disk is
        reset to 'pending' so the next run retries it."""
        from mediaman.domain.library.scanner.deletions import recover_stuck_deletions

        live = tmp_path / "live.mkv"
        live.write_bytes(b"x")
        self._insert_item(conn, "r1", file_path=str(live))
        self._insert_sched(
            conn,
            "r1",
            "2026-01-01T00:00:00+00:00",
            status="deleting",
        )

        recover_stuck_deletions(conn)

        row = conn.execute(
            "SELECT delete_status FROM scheduled_actions WHERE media_item_id='r1'"
        ).fetchone()
        assert row["delete_status"] == "pending"

    def test_recover_file_absent_completes_cleanup(self, conn, tmp_path, monkeypatch):
        """Recovery: a 'deleting' row whose file is already gone — but whose
        path is within the configured delete roots — gets its audit entry
        written and the row removed."""
        from mediaman.domain.library.scanner.deletions import recover_stuck_deletions

        root = tmp_path / "library"
        root.mkdir()
        (root / "other.mkv").write_bytes(b"x")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        self._insert_item(conn, "r2", file_path=str(root / "x.mkv"))
        self._insert_sched(
            conn,
            "r2",
            "2026-01-01T00:00:00+00:00",
            status="deleting",
        )
        conn.execute(
            "UPDATE scheduled_actions SET removed_files = ? WHERE media_item_id='r2'",
            (json.dumps({"paths": [str(root / "x.mkv")], "bytes": 0}),),
        )
        conn.commit()

        recover_stuck_deletions(conn)

        row = conn.execute("SELECT * FROM scheduled_actions WHERE media_item_id='r2'").fetchone()
        assert row is None
        audit = conn.execute("SELECT action FROM audit_log WHERE media_item_id='r2'").fetchone()
        assert audit is not None
        assert audit["action"] == "deleted"

    def test_recover_file_absent_without_removal_record_stays_pending(
        self, conn, tmp_path, monkeypatch
    ):
        """An absent file with no removal record proves nothing: the row goes back to pending."""
        from mediaman.domain.library.scanner.deletions import recover_stuck_deletions

        root = tmp_path / "library"
        root.mkdir()
        (root / "other.mkv").write_bytes(b"x")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        self._insert_item(conn, "r2b", file_path=str(root / "x.mkv"))
        self._insert_sched(conn, "r2b", "2026-01-01T00:00:00+00:00", status="deleting")

        recover_stuck_deletions(conn)

        row = conn.execute(
            "SELECT delete_status FROM scheduled_actions WHERE media_item_id='r2b'"
        ).fetchone()
        assert row["delete_status"] == "pending"
        audit = conn.execute("SELECT action FROM audit_log WHERE media_item_id='r2b'").fetchall()
        assert "deleted" not in [a["action"] for a in audit]
