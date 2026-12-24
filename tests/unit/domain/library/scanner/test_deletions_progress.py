"""Tests for a deletion that takes more than one pass, and for what proves a file was removed."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mediaman.domain.engine import current
from mediaman.domain.library.scanner import deletions, repository
from mediaman.domain.library.scanner.deletions import DeletionExecutor, recover_stuck_deletions
from mediaman.platform.db import init_db
from mediaman.platform.storage import deletion as storage
from mediaman.web.repository import seen_titles, watch_library
from mediaman.web.repository.ratings import RatedTitle, find_user_id
from mediaman.web.repository.watch_progress import MarkTarget, mark_watched
from tests.helpers.factories import (
    insert_admin_user,
    insert_media_item,
    insert_scheduled_action,
    scheduled_ids,
)
from tests.helpers.fake_engine import FakeEngine

NOW = datetime(2026, 1, 25, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _engine_on(monkeypatch):
    """A delete needs the running engine; this one holds no title, so only Plex's files go."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(
        current, "_published", [FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))]
    )


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


def _actions(conn, action):
    return conn.execute(
        "SELECT detail, space_reclaimed_bytes FROM audit_log WHERE media_item_id = 'm1' "
        "AND action = ? ORDER BY id",
        (action,),
    ).fetchall()


def _status(conn):
    row = conn.execute(
        "SELECT delete_status FROM scheduled_actions WHERE media_item_id = 'm1'"
    ).fetchone()
    return row["delete_status"] if row else None


@pytest.fixture
def two_parts(conn, tmp_path, monkeypatch):
    """A due movie whose two parts sit in two folders: cd1 (4 bytes) and cd2 (1 byte)."""
    root = tmp_path / "movies"
    free, locked = root / "Free", root / "Locked"
    free.mkdir(parents=True)
    locked.mkdir()
    cd1, cd2 = free / "Movie - cd1.mkv", locked / "Movie - cd2.mkv"
    cd1.write_bytes(b"x" * 4)
    cd2.write_bytes(b"x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    insert_media_item(conn, id="m1", title="Movie", plex_rating_key="m1", file_path=str(cd1))
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = 'm1'",
        (json.dumps([{"path": str(cd1), "size": 4}, {"path": str(cd2), "size": 1}]),),
    )
    insert_scheduled_action(
        conn,
        media_item_id="m1",
        action="scheduled_deletion",
        token="tok-m1",
        execute_at="2020-01-01",
        token_used=False,
        delete_status="pending",
    )
    conn.commit()
    return cd1, cd2


def _pass_with_cd2_stuck(conn, cd2, monkeypatch):
    """A pass in which cd2 fails as it is removed, which no check before the removal can tell."""
    real = storage._unlink_regular_file

    def unlink(target, roots):
        if target == cd2:
            raise OSError("device busy")
        return real(target, roots)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "_unlink_regular_file", unlink)
        return DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))


class TestRemovalOverTwoPasses:
    def test_a_file_removed_by_an_earlier_pass_counts_as_removed_and_the_item_closes(
        self, conn, two_parts, monkeypatch
    ):
        cd1, cd2 = two_parts
        _pass_with_cd2_stuck(conn, cd2, monkeypatch)
        assert not cd1.exists() and _status(conn) == "pending"

        result = DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

        assert not cd2.exists()
        assert result["deleted"] == 1
        assert _status(conn) is None
        assert len(_actions(conn, "deleted")) == 1

    def test_the_deleted_row_carries_the_bytes_of_every_pass_and_the_incomplete_row_none(
        self, conn, two_parts, monkeypatch
    ):
        _, cd2 = two_parts
        first = _pass_with_cd2_stuck(conn, cd2, monkeypatch)
        second = DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

        assert (first["reclaimed_bytes"], second["reclaimed_bytes"]) == (4, 1)
        assert [r["space_reclaimed_bytes"] for r in _actions(conn, "deleted")] == [5]
        assert [r["space_reclaimed_bytes"] for r in _actions(conn, "delete_incomplete")] == [None]

    def test_a_crash_inside_the_removal_keeps_the_record_of_the_files_already_gone(
        self, conn, two_parts, monkeypatch
    ):
        # Resolving cd2's folder fails after cd1 is unlinked.
        cd1, cd2 = two_parts
        real_unlink, real_resolve = storage._unlink_regular_file, Path.resolve
        armed = []

        def unlink(target, roots):
            armed.append(target)
            return real_unlink(target, roots)

        def resolve(self, strict=False):
            if armed and self == cd2.parent:
                raise OSError("stale handle")
            return real_resolve(self, strict=strict)

        with monkeypatch.context() as patch:
            patch.setattr(storage, "_unlink_regular_file", unlink)
            patch.setattr(Path, "resolve", resolve)
            DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

        assert not cd1.exists() and cd2.exists()
        assert _actions(conn, "delete_failed_permanent") == []

        DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

        assert _status(conn) is None
        assert [r["space_reclaimed_bytes"] for r in _actions(conn, "deleted")] == [5]


class TestFolderCleanupFailure:
    def test_a_failure_removing_bare_folders_still_books_the_removed_files(
        self, conn, two_parts, monkeypatch
    ):
        def broken(*args, **kwargs):
            raise OSError("folder busy")

        monkeypatch.setattr(
            "mediaman.domain.library.scanner.deletions.remove_empty_folders", broken
        )

        result = DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

        assert result == {"deleted": 1, "reclaimed_bytes": 5}
        assert _status(conn) is None
        assert _actions(conn, "delete_failed_permanent") == []
        assert "folder busy" in _actions(conn, "delete_folders_failed")[0]["detail"]


class TestRecoveryProof:
    def _stuck(self, conn, two_parts):
        conn.execute("UPDATE scheduled_actions SET delete_status = 'deleting'")
        conn.commit()

    def test_files_gone_without_a_record_of_removing_them_are_not_booked_deleted(
        self, conn, two_parts, tmp_path
    ):
        # Both parts moved away while the row was stuck; the folders still hold other files.
        for part in two_parts:
            os.rename(part, tmp_path / part.name)
            (part.parent / "other.mkv").write_bytes(b"x")
        self._stuck(conn, two_parts)

        booked = recover_stuck_deletions(conn)

        assert booked == []
        assert _status(conn) == "pending"
        assert _actions(conn, "deleted") == []
        assert len(_actions(conn, "delete_awaiting_scan")) == 1

    def test_files_this_deletion_recorded_removing_are_booked_with_the_recorded_bytes(
        self, conn, two_parts, monkeypatch
    ):
        cd1, cd2 = two_parts
        _pass_with_cd2_stuck(conn, cd2, monkeypatch)
        cd2.unlink()
        (cd2.parent / "poster.jpg").write_bytes(b"p")
        conn.execute(
            "UPDATE scheduled_actions SET removed_files = json_set(removed_files, '$.paths',"
            " json_array(?, ?)), delete_status = 'deleting'",
            (str(cd1), str(cd2)),
        )
        conn.commit()

        recover_stuck_deletions(conn)

        assert _status(conn) is None
        assert [r["space_reclaimed_bytes"] for r in _actions(conn, "deleted")] == [4]


class _Crash(Exception):
    pass


class TestCrashAfterRemoval:
    def test_a_crash_after_every_file_is_removed_books_the_item_with_its_bytes(
        self, conn, two_parts, monkeypatch
    ):
        cd1, cd2 = two_parts
        root = cd1.parent.parent
        (root / "other.mkv").write_bytes(b"x")

        def crash(*args, **kwargs):
            raise _Crash

        with monkeypatch.context() as patch:
            patch.setattr(DeletionExecutor, "_settle", crash)
            with pytest.raises(_Crash):
                DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))
        # The process dies: whatever it had not committed is lost.
        conn.rollback()
        assert not cd1.exists() and not cd2.exists()

        DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

        assert _status(conn) is None
        assert [r["space_reclaimed_bytes"] for r in _actions(conn, "deleted")] == [5]


def _crash_before_booking(conn, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(DeletionExecutor, "_settle", lambda *a, **k: (_ for _ in ()).throw(_Crash))
        with pytest.raises(_Crash):
            DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))
    conn.rollback()


class TestNewCopyAfterAnUnbookedRemoval:
    @pytest.fixture
    def film(self, conn, two_parts):
        """The due movie as a single file, with another film beside its folder."""
        cd1, cd2 = two_parts
        cd2.unlink()
        (cd1.parent.parent / "other.mkv").write_bytes(b"x")
        self._track(conn, cd1)
        conn.execute("UPDATE media_items SET tmdb_id = 10")
        return cd1

    @staticmethod
    def _track(conn, *paths):
        conn.execute(
            "UPDATE media_items SET tracked_files = ? WHERE id = 'm1'",
            (json.dumps([{"path": str(p), "size": 4} for p in paths]),),
        )
        conn.commit()

    def _assert_booked_and_spared(self, conn, new_copy):
        assert new_copy.read_bytes() == b"a new copy"
        assert _status(conn) is None
        assert [r["space_reclaimed_bytes"] for r in _actions(conn, "deleted")] == [4]

    @pytest.mark.parametrize("status", ["deleting", "pending"])
    def test_a_film_downloaded_again_is_kept_and_its_old_removal_booked(
        self, conn, film, monkeypatch, status
    ):
        _crash_before_booking(conn, monkeypatch)
        conn.execute("UPDATE scheduled_actions SET delete_status = ?", (status,))
        film.parent.mkdir(exist_ok=True)
        film.write_bytes(b"a new copy")

        DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

        self._assert_booked_and_spared(conn, film)

    def test_a_film_downloaded_again_under_another_name_is_kept_too(self, conn, film, monkeypatch):
        _crash_before_booking(conn, monkeypatch)
        new_copy = film.with_name("Movie 2160p.mkv")
        new_copy.parent.mkdir(exist_ok=True)
        new_copy.write_bytes(b"a new copy")
        self._track(conn, new_copy)
        recover_stuck_deletions(conn, book=False)

        DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

        self._assert_booked_and_spared(conn, new_copy)

    def test_a_film_replaced_between_the_claim_s_read_and_the_removal_is_kept(
        self, conn, film, monkeypatch
    ):
        real = deletions.claim_due_deletion

        def claimed(*args):
            film.unlink()
            film.write_bytes(b"a new copy")
            return real(*args)

        monkeypatch.setattr(deletions, "claim_due_deletion", claimed)
        DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

        assert film.read_bytes() == b"a new copy"
        assert _status(conn) == "pending"
        assert conn.execute("SELECT removed_files FROM scheduled_actions").fetchone()[0] is None

    def test_a_film_that_comes_back_once_claimed_is_kept(self, conn, film, monkeypatch):
        _crash_before_booking(conn, monkeypatch)
        recover_stuck_deletions(conn, book=False)
        real = DeletionExecutor._cancel_if_kept

        def claimed(self, row, now_iso):
            film.parent.mkdir(exist_ok=True)
            film.write_bytes(b"a new copy")
            return real(self, row, now_iso)

        monkeypatch.setattr(DeletionExecutor, "_cancel_if_kept", claimed)
        DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))
        DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

        self._assert_booked_and_spared(conn, film)

    def test_a_folder_also_due_does_not_take_the_new_copy_inside_it(self, conn, film, monkeypatch):
        _crash_before_booking(conn, monkeypatch)
        recover_stuck_deletions(conn, book=False)
        root = film.parent.parent
        film.parent.mkdir(exist_ok=True)
        film.write_bytes(b"a new copy")
        insert_media_item(conn, id="m2", plex_rating_key="m2", file_path=str(root))
        conn.execute(
            "UPDATE media_items SET tracked_files = ? WHERE id = 'm2'",
            (json.dumps([{"path": str(root / "other.mkv"), "size": 1}]),),
        )
        insert_scheduled_action(
            conn,
            media_item_id="m2",
            action="scheduled_deletion",
            token="tok-m2",
            execute_at="2020-01-01",
            token_used=False,
            delete_status="pending",
        )
        conn.commit()

        DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

        self._assert_booked_and_spared(conn, film)


def test_what_a_person_marked_watched_outlives_the_deletion_of_the_title(
    conn, tmp_path, monkeypatch
):
    root = tmp_path / "movies"
    film = root / "Brightwater" / "Brightwater.mkv"
    film.parent.mkdir(parents=True)
    film.write_bytes(b"x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    insert_admin_user(conn, username="aoife", role="viewer")
    insert_media_item(conn, id="m1", plex_rating_key="m1", file_path=str(film))
    conn.execute(
        "UPDATE media_items SET tmdb_id = 603, tracked_files = ?",
        (json.dumps([{"path": str(film), "size": 1}]),),
    )
    conn.commit()
    mark_watched(conn, "aoife", [MarkTarget("m1", "m1", None, 0)], NOW)
    title = RatedTitle("movie", 603)
    seen_titles.mark(conn, find_user_id(conn, "aoife"), title, None, NOW, in_library=True)
    insert_scheduled_action(
        conn,
        media_item_id="m1",
        action="scheduled_deletion",
        token="tok-m1",
        execute_at="2020-01-01",
        delete_status="pending",
    )
    conn.commit()

    DeletionExecutor(conn=conn).execute(only=scheduled_ids(conn))

    assert not film.exists()
    repository.save_pruned_progress(conn, {"m1"})
    conn.execute("DELETE FROM scheduled_actions")
    repository.delete_media_items(conn, ["m1"])
    insert_media_item(conn, id="m2", plex_rating_key="m2", file_path=str(film))
    conn.execute("UPDATE media_items SET tmdb_id = 603")
    repository.restore_progress(conn)
    assert conn.execute("SELECT count(*) FROM watch_progress").fetchone()[0] == 0
    assert watch_library.seen_refs(conn, "aoife", ["1"]) == {"movie-m2"}
