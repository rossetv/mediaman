"""Tests for the deletion executor's pass over the due deletions."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import ANY, patch

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.scanner.deletions import DeletionExecutor
from mediaman.platform.db import init_db
from mediaman.platform.storage import TrackedFilesResult
from tests.helpers.factories import insert_media_item, insert_scheduled_action


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.fixture(autouse=True)
def _running_engine(monkeypatch):
    """Nothing is deleted unless the download engine runs; these titles are not its own."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [FakeEngine(now=datetime.now(UTC))])


def _track(conn, item_id, path, size, tmdb_id=None, tvdb_id=None):
    conn.execute(
        "UPDATE media_items SET tracked_files = ?, tmdb_id = ?, tvdb_id = ? WHERE id = ?",
        (json.dumps([{"path": path, "size": size}]), tmdb_id, tvdb_id, item_id),
    )
    conn.commit()


def _removed(size=0):
    """What delete_tracked_files returns once every tracked file is gone."""
    return TrackedFilesResult(removed=[], bytes_freed=size, not_found=[])


class TestExecute:
    """Tests for DeletionExecutor.execute."""

    def _insert_item(self, conn, item_id, title, file_path="/tmp/fake", file_size=1_000_000):
        insert_media_item(
            conn,
            id=item_id,
            title=title,
            plex_rating_key=item_id,
            file_path=file_path,
            file_size_bytes=file_size,
        )
        _track(conn, item_id, file_path, file_size)

    def _insert_scheduled_deletion(self, conn, item_id, execute_at):
        insert_scheduled_action(
            conn,
            media_item_id=item_id,
            action="scheduled_deletion",
            token=f"tok-{item_id}",
            execute_at=execute_at,
            token_used=False,
        )

    def test_dry_run_does_not_delete_files(self, conn, freezer):
        """dry_run=True logs dry_run_skip but does not delete or remove the action row."""
        now = datetime.now(UTC)
        past = (now - timedelta(seconds=1)).isoformat()

        self._insert_item(conn, "700", "Dry Run Movie")
        self._insert_scheduled_deletion(conn, "700", past)

        with patch("mediaman.domain.library.scanner.deletions.delete_tracked_files") as mock_delete:
            executor = DeletionExecutor(conn=conn, dry_run=True, cleanup_snoozes=False)
            result = executor.execute()

        mock_delete.assert_not_called()
        assert result["deleted"] == 0

        row = conn.execute("SELECT * FROM scheduled_actions WHERE media_item_id='700'").fetchone()
        assert row is not None

        log = conn.execute("SELECT * FROM audit_log WHERE media_item_id='700'").fetchone()
        assert log is not None
        assert log["action"] == "dry_run_skip"

    def test_execute_deletes_past_due_items(self, conn, monkeypatch, tmp_path, freezer):
        """Items whose execute_at has passed are deleted and the action row removed."""
        now = datetime.now(UTC)
        past = (now - timedelta(seconds=1)).isoformat()

        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
        path = str(tmp_path / "fake")
        self._insert_item(conn, "800", "Deletable Movie", file_path=path, file_size=2_000_000)
        self._insert_scheduled_deletion(conn, "800", past)

        with patch(
            "mediaman.domain.library.scanner.deletions.delete_tracked_files",
            return_value=_removed(2_000_000),
        ) as mock_delete:
            executor = DeletionExecutor(conn=conn)
            result = executor.execute()

        mock_delete.assert_called_once_with(
            [{"path": path, "size": 2_000_000}],
            allowed_roots=[str(tmp_path)],
            protected_paths=set(),
            sweep_sidecars_of=set(),
            note=ANY,
        )
        assert result["deleted"] == 1
        assert result["reclaimed_bytes"] == 2_000_000

        row = conn.execute("SELECT * FROM scheduled_actions WHERE media_item_id='800'").fetchone()
        assert row is None

        log = conn.execute("SELECT * FROM audit_log WHERE media_item_id='800'").fetchone()
        assert log is not None
        assert log["action"] == "deleted"
        assert log["space_reclaimed_bytes"] == 2_000_000

    def test_future_deletions_not_executed(self, conn, freezer):
        """Items whose execute_at is in the future are not touched."""
        now = datetime.now(UTC)
        future = (now + timedelta(days=7)).isoformat()

        self._insert_item(conn, "900", "Future Movie")
        self._insert_scheduled_deletion(conn, "900", future)

        with patch("mediaman.domain.library.scanner.deletions.delete_tracked_files") as mock_delete:
            executor = DeletionExecutor(conn=conn)
            result = executor.execute()

        mock_delete.assert_not_called()
        assert result["deleted"] == 0

    def test_scanner_skips_deletion_when_no_allowed_roots_configured(
        self,
        conn,
        monkeypatch,
        caplog,
        freezer,
    ):
        """With no roots configured, the scheduled deletion is skipped and left
        intact so a later run (once the admin sets a root) can execute it."""
        now = datetime.now(UTC)
        past = (now - timedelta(seconds=1)).isoformat()

        monkeypatch.delenv("MEDIAMAN_DELETE_ROOTS", raising=False)
        self._insert_item(conn, "880", "No Roots Movie")
        self._insert_scheduled_deletion(conn, "880", past)

        with patch("mediaman.domain.library.scanner.deletions.delete_tracked_files") as mock_delete:
            executor = DeletionExecutor(conn=conn)
            with caplog.at_level("ERROR", logger="mediaman"):
                result = executor.execute()

        mock_delete.assert_not_called()
        assert result["deleted"] == 0

        row = conn.execute("SELECT * FROM scheduled_actions WHERE media_item_id='880'").fetchone()
        assert row is not None

        messages = " ".join(r.getMessage() for r in caplog.records)
        assert "delete_allowed_roots" in messages
        assert "MEDIAMAN_DELETE_ROOTS" in messages

    def test_scanner_continues_after_skip_when_one_item_has_bad_root(
        self,
        conn,
        monkeypatch,
        tmp_path,
        freezer,
    ):
        """If the allowlist is set but a single item's path is outside it,
        only that item is skipped — other deletions still proceed."""
        now = datetime.now(UTC)
        past = (now - timedelta(seconds=1)).isoformat()

        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
        self._insert_item(conn, "881", "Good Root", file_path=str(tmp_path / "fake"))
        self._insert_scheduled_deletion(conn, "881", past)
        self._insert_item(conn, "882", "Bad Root", file_path="/etc/passwd")
        self._insert_scheduled_deletion(conn, "882", past)

        def fake_delete(tracked, **kwargs):
            if tracked[0]["path"] == "/etc/passwd":
                raise ValueError("outside allowed roots")
            return _removed()

        with patch(
            "mediaman.domain.library.scanner.deletions.delete_tracked_files",
            side_effect=fake_delete,
        ):
            executor = DeletionExecutor(conn=conn)
            result = executor.execute()

        assert result["deleted"] == 1

    def test_expired_snoozes_are_cleaned_up(self, conn, freezer):
        """Snoozed rows with a past execute_at are deleted so items re-enter the pipeline."""
        now = datetime.now(UTC)
        past = (now - timedelta(seconds=1)).isoformat()

        self._insert_item(conn, "940", "Snoozed Item")
        insert_scheduled_action(
            conn, media_item_id="940", action="snoozed", execute_at=past, token="tok-snooze-940"
        )

        executor = DeletionExecutor(conn=conn)
        executor.execute()

        row = conn.execute("SELECT * FROM scheduled_actions WHERE media_item_id='940'").fetchone()
        assert row is None

    def test_future_snoozes_are_preserved(self, conn, freezer):
        """Active snoozes (execute_at in the future) are not cleaned up."""
        now = datetime.now(UTC)
        future = (now + timedelta(days=7)).isoformat()

        self._insert_item(conn, "950", "Active Snooze Item")
        insert_scheduled_action(
            conn, media_item_id="950", action="snoozed", execute_at=future, token="tok-snooze-950"
        )

        executor = DeletionExecutor(conn=conn)
        executor.execute()

        row = conn.execute("SELECT * FROM scheduled_actions WHERE media_item_id='950'").fetchone()
        assert row is not None
