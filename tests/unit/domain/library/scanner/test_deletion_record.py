"""Tests that what a deletion removed is always booked, whatever happens to its row first."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from mediaman.domain.library.scanner import deletions
from mediaman.domain.library.scanner.deletions import DeletionExecutor, recover_stuck_deletions
from mediaman.domain.library.scanner.engine import ScanEngine
from mediaman.domain.library.scanner.repository import (
    clear_pending_deletions,
    delete_show_scheduled_deletions,
)
from mediaman.platform.db import init_db, start_scan_run
from mediaman.platform.storage import DeletionRefused
from mediaman.platform.storage import deletion as storage
from mediaman.web.repository.delete_intents import reconcile_pending_delete_intents
from mediaman.web.repository.kept import delete_protections, set_protected_state
from mediaman.web.repository.library_api import (
    MediaDeleteSnapshot,
    apply_keep_in_tx,
    finalise_delete_in_tx,
)
from tests.helpers.factories import insert_kept_show, insert_media_item, insert_scheduled_action
from tests.helpers.plex_library import PlexLibrary

_ADDED = datetime(2020, 1, 1, tzinfo=UTC)


class _Died(BaseException):
    pass


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.fixture
def root(tmp_path, monkeypatch):
    root = tmp_path / "movies"
    root.mkdir()
    (root / "other.mkv").write_bytes(b"x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    monkeypatch.setattr("mediaman.domain.library.scanner.engine._send_newsletter", lambda **k: None)
    monkeypatch.setattr(
        "mediaman.domain.library.scanner.engine._drop_adult_picks", lambda *a, **k: None
    )
    return root


def _due(conn, media_id, path, *files):
    """Insert a due deletion of a movie at *path* whose tracked *files* hold 4 bytes each."""
    for file in files:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"data")
    insert_media_item(conn, id=media_id, title="Film", plex_rating_key=media_id, file_path=path)
    conn.execute(
        "UPDATE media_items SET tmdb_id = 10, tracked_files = ? WHERE id = ?",
        (json.dumps([{"path": str(file), "size": 4} for file in files]), media_id),
    )
    insert_scheduled_action(
        conn,
        media_item_id=media_id,
        action="scheduled_deletion",
        token=f"tok-{media_id}",
        execute_at="2020-01-01",
        token_used=False,
        delete_status="pending",
    )
    conn.commit()


@pytest.fixture
def film(conn, root):
    film = root / "Film (2020)" / "film.mkv"
    _due(conn, "m1", str(film), film)
    return film


@pytest.fixture
def two_parts(conn, root):
    cd1, cd2 = root / "Free" / "film - cd1.mkv", root / "Locked" / "film - cd2.mkv"
    _due(conn, "m1", str(cd1), cd1, cd2)
    return cd1, cd2


def _die_before_booking(conn, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(deletions, "_remove_bare_folders", MagicMock(side_effect=_Died))
        with pytest.raises(_Died):
            DeletionExecutor(conn=conn).execute()
    conn.rollback()


def _remove_all_but(conn, monkeypatch, suffix):
    """Run a pass that cannot remove the files whose name ends in *suffix*."""
    real = storage._unlink_regular_file

    def unlink(path, roots):
        if path.name.endswith(suffix):
            raise PermissionError("read-only")
        return real(path, roots)

    with monkeypatch.context() as m:
        m.setattr(storage, "_unlink_regular_file", unlink)
        DeletionExecutor(conn=conn).execute()


def _scan(conn, root, *, radarr=None, listed=()):
    """Return an engine whose Plex lists five other movies, kept, and *listed*."""
    plex = PlexLibrary()
    plex.get_watch_history.return_value = []
    plex.get_movie_items.return_value = [
        {
            "plex_rating_key": key,
            "title": key,
            "added_at": _ADDED,
            "file_path": str(root / f"{key}.mkv"),
            "file_size_bytes": 1,
            "tracked_files": [{"path": str(root / f"{key}.mkv"), "size": 1}],
        }
        for key in (*(f"o{i}" for i in range(5)), *listed)
    ]
    for i in range(5):
        if not conn.execute("SELECT 1 FROM media_items WHERE id = ?", (f"o{i}",)).fetchone():
            insert_media_item(conn, id=f"o{i}", plex_rating_key=f"o{i}", file_path="")
            insert_scheduled_action(
                conn,
                media_item_id=f"o{i}",
                action="protected_forever",
                token=f"tok-o{i}",
                execute_at=None,
                token_used=True,
                delete_status="pending",
            )
    conn.commit()
    return ScanEngine(
        conn=conn,
        plex_client=plex,
        library_ids=["1"],
        library_types={"1": "movie"},
        secret_key="0123456789abcdef" * 4,
        radarr_client=radarr,
    )


def _scan_then_delete(conn, root, *, radarr=None):
    """Run a scan, which prunes what Plex lists no more, and then the deletion pass."""
    _scan(conn, root, radarr=radarr).run_scan()
    DeletionExecutor(conn=conn, radarr_client=radarr).execute()


def _booked(conn, media_id="m1"):
    """Return the bytes of each deletion booked with its identity row."""
    return [
        row[0]
        for row in conn.execute(
            "SELECT space_reclaimed_bytes FROM audit_log a JOIN deleted_media d "
            "ON d.audit_id = a.id WHERE a.media_item_id = ? AND a.action = 'deleted'",
            (media_id,),
        )
    ]


def _action(conn, media_id="m1"):
    row = conn.execute(
        "SELECT action, delete_status FROM scheduled_actions WHERE media_item_id = ?", (media_id,)
    ).fetchone()
    return tuple(row) if row else None


class TestPlexDropsAnUnbookedItem:
    @pytest.mark.parametrize("boot", [True, False])
    def test_a_removal_the_process_died_in_is_booked_and_unmonitored(
        self, conn, root, film, monkeypatch, boot
    ):
        _die_before_booking(conn, monkeypatch)
        if boot:
            recover_stuck_deletions(conn, book=False)
        radarr = MagicMock()
        radarr.get_movies.return_value = []
        radarr.get_movie_by_tmdb.return_value = {
            "id": 7,
            "tmdbId": 10,
            "path": str(film.parent),
            "hasFile": False,
        }
        _scan(conn, root).sync_library()

        _scan_then_delete(conn, root, radarr=radarr)

        assert _booked(conn) == [4]
        radarr.unmonitor_movie.assert_called_once_with(7)

    def test_a_removal_whose_sidecar_stayed_is_booked(self, conn, root, film, monkeypatch):
        sidecar = film.with_suffix(".srt")
        sidecar.write_bytes(b"s")
        _remove_all_but(conn, monkeypatch, ".srt")

        _scan_then_delete(conn, root)

        assert _booked(conn) == [5]
        assert not sidecar.exists()

    @pytest.mark.parametrize("still_there", [True, False])
    def test_a_part_removal_is_booked_and_the_other_file_left_alone(
        self, conn, root, two_parts, monkeypatch, still_there
    ):
        _remove_all_but(conn, monkeypatch, "cd2.mkv")
        if not still_there:
            two_parts[1].unlink()

        _scan_then_delete(conn, root)

        assert two_parts[1].exists() is still_there
        assert _booked(conn) == [4]
        assert _action(conn) is None

    def test_the_item_goes_once_its_removal_is_booked(self, conn, root, film, monkeypatch):
        _die_before_booking(conn, monkeypatch)
        _scan_then_delete(conn, root)

        _scan(conn, root).sync_library()

        assert conn.execute("SELECT 1 FROM media_items WHERE id = 'm1'").fetchone() is None

    def test_a_removal_running_now_keeps_its_row(self, conn, root, film):
        conn.execute("UPDATE scheduled_actions SET delete_status = 'deleting'")
        conn.commit()

        _scan(conn, root).sync_library()

        assert _action(conn) == ("scheduled_deletion", "deleting")

    def test_a_deletion_that_removed_nothing_goes_with_its_item(self, conn, root, film):
        _scan(conn, root).sync_library()

        assert _action(conn) is None
        assert film.exists()


class TestRecordWriteFails:
    def test_a_record_write_that_fails_twice_is_tried_again(self, conn, film, monkeypatch):
        real, failures = deletions.record_removed_files, [1, 2]

        def flaky(*args, **kwargs):
            if failures:
                failures.pop()
                raise sqlite3.OperationalError("database is locked")
            real(*args, **kwargs)

        monkeypatch.setattr(deletions, "record_removed_files", flaky)
        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]


def _refused(conn, media_id="m1"):
    return conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE media_item_id = ? AND action = 'delete_refused'",
        (media_id,),
    ).fetchone()[0]


def _lose_the_record(conn, monkeypatch):
    """Run a pass that removes files and can record none of it, then let the process die."""
    with monkeypatch.context() as m:
        m.setattr(
            deletions,
            "record_removed_files",
            MagicMock(side_effect=sqlite3.OperationalError("disk I/O error")),
        )
        with pytest.raises(sqlite3.OperationalError):
            DeletionExecutor(conn=conn).execute()
    conn.rollback()


def _die_at_the_removal(conn, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(deletions, "delete_tracked_files", MagicMock(side_effect=_Died))
        with pytest.raises(_Died):
            DeletionExecutor(conn=conn).execute()
    conn.rollback()


def _lost(conn):
    return conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE media_item_id = 'm1' "
        "AND action = 'delete_incomplete' AND detail LIKE '%cut off%'"
    ).fetchone()[0]


def _cut_off(conn):
    """Return how each history line of a cut-off removal of the film begins."""
    said = conn.execute(
        "SELECT detail FROM audit_log WHERE media_item_id = 'm1' AND detail LIKE '%cut off%'"
    )
    return [row[0].partition(":")[0] for row in said]


class TestRemovalWithNoRecordedOutcome:
    @pytest.mark.parametrize("recovered_at_startup", [True, False])
    @pytest.mark.parametrize("name", ["film.mkv", "Film 2160p.mkv"])
    def test_a_new_copy_is_not_deleted_under_the_old_row(
        self, conn, film, monkeypatch, name, recovered_at_startup
    ):
        _lose_the_record(conn, monkeypatch)
        assert not film.exists()
        new_copy = film.with_name(name)
        if recovered_at_startup:
            recover_stuck_deletions(conn, book=False)
        new_copy.parent.mkdir(exist_ok=True)
        new_copy.write_bytes(b"data")
        conn.execute(
            "UPDATE media_items SET tracked_files = ?",
            (json.dumps([{"path": str(new_copy), "size": 4}]),),
        )
        conn.commit()
        radarr = MagicMock()

        for _ in range(2):
            DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert new_copy.exists()
        assert _action(conn) is None
        if recovered_at_startup:
            assert _booked(conn) == [None]
        elif name == film.name:
            assert _booked(conn) == []
        assert radarr.mock_calls == []

    def test_a_new_copy_put_there_with_the_old_times_is_told_apart(self, conn, film, monkeypatch):
        old = film.stat()
        _lose_the_record(conn, monkeypatch)
        film.parent.mkdir(exist_ok=True)
        film.write_bytes(b"data")
        os.utime(film, ns=(old.st_atime_ns, old.st_mtime_ns))

        DeletionExecutor(conn=conn).execute()

        assert film.exists()

    def test_a_removal_is_booked_and_unmonitored(self, conn, film, monkeypatch):
        _lose_the_record(conn, monkeypatch)
        radarr = MagicMock()
        radarr.get_movies.return_value = []
        radarr.get_movie_by_tmdb.return_value = {
            "id": 5,
            "tmdbId": 10,
            "path": str(film.parent),
            "hasFile": False,
        }

        DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert _booked(conn) == [None]
        assert _action(conn) is None
        radarr.unmonitor_movie.assert_called_once_with(5)

    @pytest.mark.parametrize("change", ["chmod", "hardlink", "inode"])
    def test_a_file_still_there_is_not_booked_as_deleted(
        self, conn, film, monkeypatch, tmp_path, change
    ):
        _die_at_the_removal(conn, monkeypatch)
        if change == "chmod":
            film.chmod(0o600)
        elif change == "hardlink":
            os.link(film, tmp_path / "seed.mkv")
        else:
            conn.execute(
                "UPDATE scheduled_actions SET removed_files = "
                "json_set(removed_files, '$.intent.\"' || ? || '\"[0]', 1)",
                (str(film),),
            )
            conn.commit()
        radarr = MagicMock()

        for _ in range(2):
            DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert film.exists()
        assert _booked(conn) == []
        assert _action(conn) is None
        assert _refused(conn) == 1
        assert radarr.mock_calls == []

    @pytest.mark.parametrize("moved", ["folder", "file"])
    def test_a_file_moved_away_is_not_booked_and_waits_for_a_scan(
        self, conn, root, film, monkeypatch, moved
    ):
        _die_at_the_removal(conn, monkeypatch)
        if moved == "folder":
            new = film.parent.rename(root / "Film (2020) {tmdb-10}") / film.name
        else:
            new = film.rename(film.with_name("Film [1080p].mkv"))
        radarr = MagicMock()

        DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert _booked(conn) == []
        assert _action(conn) == ("scheduled_deletion", "pending")

        conn.execute(
            "UPDATE media_items SET tracked_files = ?",
            (json.dumps([{"path": str(new), "size": 4}]),),
        )
        conn.commit()
        for _ in range(2):
            DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert new.exists()
        assert _booked(conn) == []
        assert _action(conn) is None
        assert radarr.mock_calls == []

    def test_a_file_whose_folder_cannot_be_read_is_not_booked(self, conn, film, monkeypatch):
        _lose_the_record(conn, monkeypatch)
        with monkeypatch.context() as m:
            m.setattr(deletions.os, "scandir", MagicMock(side_effect=PermissionError))
            recover_stuck_deletions(conn)

        assert _booked(conn) == []
        assert _action(conn) == ("scheduled_deletion", "pending")

    def test_an_item_plex_drops_goes_though_its_removal_is_unsettled(
        self, conn, root, film, monkeypatch
    ):
        _die_at_the_removal(conn, monkeypatch)
        film.unlink()
        film.parent.rmdir()
        recover_stuck_deletions(conn)

        _scan(conn, root).sync_library()

        assert not conn.execute("SELECT 1 FROM media_items WHERE id = 'm1'").fetchone()

    def test_a_removal_that_never_ran_is_carried_out_by_the_next_pass(
        self, conn, film, monkeypatch
    ):
        _die_at_the_removal(conn, monkeypatch)
        assert film.exists()

        DeletionExecutor(conn=conn).execute()

        assert not film.exists()
        assert _booked(conn) == [4]

    def test_the_rest_of_a_removal_cut_off_half_way_is_removed(self, conn, two_parts, monkeypatch):
        cd1, cd2 = two_parts
        _die_at_the_removal(conn, monkeypatch)
        cd1.unlink()

        DeletionExecutor(conn=conn).execute()

        assert not cd2.exists()
        assert _booked(conn) == [4]
        assert _action(conn) is None

    def test_a_row_is_held_while_its_mount_is_down_and_spares_what_comes_back(
        self, conn, root, film, monkeypatch
    ):
        _lose_the_record(conn, monkeypatch)
        away = root.rename(root.with_name("away"))

        recover_stuck_deletions(conn)
        assert _booked(conn) == []
        # The mount returns after recovery looked, with a new copy on it.
        away.rename(root)
        film.parent.mkdir(exist_ok=True)
        film.write_bytes(b"data")
        with monkeypatch.context() as m:
            m.setattr(deletions, "recover_stuck_deletions", lambda conn: [])
            DeletionExecutor(conn=conn).execute()
        assert film.exists()

        DeletionExecutor(conn=conn).execute()

        assert film.exists()
        assert _action(conn) is None

    def test_a_row_claimed_with_another_is_told_apart_too(self, conn, root, film, monkeypatch):
        inner = film.with_name("extra.mkv")
        _due(conn, "m2", str(inner), inner)
        conn.execute("UPDATE media_items SET file_path = ? WHERE id = 'm1'", (str(film.parent),))
        conn.commit()
        _lose_the_record(conn, monkeypatch)
        assert not inner.exists()
        inner.parent.mkdir(exist_ok=True)
        inner.write_bytes(b"data")

        DeletionExecutor(conn=conn).execute()

        assert inner.exists()
        assert _action(conn, "m2") is None

    def test_a_refused_removal_leaves_nothing_to_take_a_later_upgrade_for(
        self, conn, film, monkeypatch
    ):
        with monkeypatch.context() as m:
            m.setattr(
                deletions, "delete_tracked_files", MagicMock(side_effect=DeletionRefused("no"))
            )
            DeletionExecutor(conn=conn).execute()
        film.unlink()
        film.write_bytes(b"more")

        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]

    def test_bytes_credited_before_stay_when_a_later_removal_takes_nothing(
        self, conn, film, monkeypatch
    ):
        conn.execute(
            "UPDATE scheduled_actions SET removed_files = ?",
            (json.dumps({"paths": [], "bytes": 3}),),
        )
        conn.commit()
        with monkeypatch.context() as m:
            m.setattr(
                deletions, "delete_tracked_files", MagicMock(side_effect=DeletionRefused("no"))
            )
            DeletionExecutor(conn=conn).execute()

        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [3 + 4]

    def test_a_refused_removal_leaves_no_record_where_nothing_was_freed(
        self, conn, film, monkeypatch
    ):
        monkeypatch.setattr(
            deletions, "delete_tracked_files", MagicMock(side_effect=DeletionRefused("no"))
        )
        DeletionExecutor(conn=conn).execute()

        assert conn.execute("SELECT removed_files FROM scheduled_actions").fetchone()[0] is None

    def test_recovery_reads_the_disk_with_no_write_lock(self, conn, film, monkeypatch):
        _lose_the_record(conn, monkeypatch)
        files = [{"path": str(film.with_name(name)), "size": 4} for name in (film.name, "cd2.mkv")]
        conn.execute("UPDATE media_items SET tracked_files = ?", (json.dumps(files),))
        conn.commit()
        locked = []

        def reading(read):
            real = getattr(deletions, read)
            monkeypatch.setattr(
                deletions, read, lambda *args: locked.append(conn.in_transaction) or real(*args)
            )

        reading("path_within_delete_roots")
        reading("_first_unavailable")
        recover_stuck_deletions(conn)

        assert len(locked) >= 3
        assert not any(locked)

    @pytest.mark.parametrize(
        "lost", ["pruned", "cleared", "show kept", "unticked", "kept", "parked"]
    )
    def test_one_dropped_with_its_row_is_told(self, conn, root, film, monkeypatch, lost):
        _die_at_the_removal(conn, monkeypatch)
        film.unlink()
        film.parent.rmdir()
        recover_stuck_deletions(conn)
        if lost == "pruned":
            _scan(conn, root).sync_library()
        elif lost == "cleared":
            clear_pending_deletions(conn)
        elif lost == "show kept":
            conn.execute("UPDATE media_items SET show_rating_key = 'show'")
            delete_show_scheduled_deletions(conn, "show")
        else:
            if lost == "parked":
                conn.execute("UPDATE media_items SET file_path = ''")
            elif lost == "unticked":
                conn.execute("DELETE FROM settings WHERE key = 'plex_libraries'")
            else:
                conn.execute("UPDATE media_items SET show_rating_key = 'show'")
                insert_kept_show(conn, show_rating_key="show", action="protected_forever")
            conn.commit()
            DeletionExecutor(conn=conn).execute()

        assert _action(conn) is None
        assert _lost(conn) == 1

    @pytest.mark.parametrize(
        "lost", ["keep removed", "keep replaced", "snooze ran out", "deleted by a person"]
    )
    def test_one_dropped_with_the_row_of_a_keep_or_of_a_title_a_person_deletes_is_told(
        self, conn, film, monkeypatch, lost
    ):
        _die_at_the_removal(conn, monkeypatch)
        film.unlink()
        film.parent.rmdir()
        recover_stuck_deletions(conn)
        if lost == "deleted by a person":
            snapshot = MediaDeleteSnapshot(
                title="Film",
                media_type="movie",
                file_path=str(film),
                file_size_bytes=4,
                radarr_id=None,
                sonarr_id=None,
                season_number=None,
                plex_rating_key="m1",
                show_rating_key=None,
                tmdb_id=10,
                tvdb_id=None,
                tracked_files=None,
            )
            intent = conn.execute(
                "INSERT INTO delete_intents (media_item_id, target_kind, target_id, started_at) "
                "VALUES ('m1', 'radarr', '1', '2026')"
            )
            conn.commit()
            finalise_delete_in_tx(
                conn,
                snapshot,
                media_id="m1",
                intent_id=intent.lastrowid,
                audit_detail="Deleted: Film",
                actor="admin",
            )
        elif lost == "snooze ran out":
            conn.execute("UPDATE scheduled_actions SET action = 'snoozed', token_used = 0")
            conn.commit()
            DeletionExecutor(conn=conn).execute()
        else:
            _keep_item(conn)
            action_id = conn.execute("SELECT id FROM scheduled_actions").fetchone()[0]
            with conn:
                if lost == "keep removed":
                    delete_protections(conn, "m1")
                else:
                    set_protected_state(conn, to_update=[], to_insert=[], to_delete=[action_id])

        assert _action(conn) is None
        assert _lost(conn) == 1
        if lost == "deleted by a person":
            assert _cut_off(conn) == ["Removal cut off"]

    def test_one_dropped_with_an_older_row_a_new_keep_replaces_is_told(
        self, conn, film, monkeypatch
    ):
        _die_at_the_removal(conn, monkeypatch)
        film.unlink()
        film.parent.rmdir()
        recover_stuck_deletions(conn)
        insert_scheduled_action(
            conn,
            media_item_id="m1",
            action="snoozed",
            token="newer",
            execute_at="2099-01-01",
            token_used=True,
        )

        _keep_item(conn)

        left = conn.execute("SELECT action FROM scheduled_actions WHERE media_item_id = 'm1'")
        assert [row[0] for row in left] == ["protected_forever"]
        assert _lost(conn) == 1

    @pytest.mark.parametrize("new_copy", [False, True])
    def test_one_dropped_as_radarr_is_found_to_have_deleted_the_title_is_told(
        self, conn, film, monkeypatch, new_copy
    ):
        _die_at_the_removal(conn, monkeypatch)
        film.unlink()
        film.parent.rmdir()
        recover_stuck_deletions(conn)
        if new_copy:
            film.parent.mkdir()
            film.write_bytes(b"new")
        conn.execute(
            "INSERT INTO delete_intents "
            "(media_item_id, target_kind, target_id, started_at, confirmed_at) "
            "VALUES ('m1', 'radarr', '1', '2026', '2026')"
        )
        conn.commit()

        assert reconcile_pending_delete_intents(conn) == 1

        assert _action(conn) is None
        assert _cut_off(conn) == ["Removal cut off"]

    @pytest.mark.parametrize("copy_back", [False, True])
    def test_one_booked_with_what_went_before_is_told(self, conn, two_parts, copy_back):
        cd1, cd2 = two_parts
        record = {"paths": [str(cd1)], "bytes": 4, "intent": {str(cd2): [1, 1, 1]}}
        conn.execute("UPDATE scheduled_actions SET removed_files = ?", (json.dumps(record),))
        conn.execute(
            "UPDATE media_items SET tracked_files = ?",
            (json.dumps([{"path": str(cd2 if copy_back else cd1), "size": 4}]),),
        )
        conn.commit()
        cd2.unlink()
        cd2.parent.rmdir()
        if not copy_back:
            cd1.unlink()

        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]
        assert _lost(conn) == 1
        said = conn.execute(
            "SELECT detail FROM audit_log WHERE media_item_id = 'm1' AND detail LIKE '%cut off%'"
        ).fetchone()
        assert not said[0].startswith("Not deleted")

    def test_a_show_keep_leaves_a_removal_begun_untold_with_its_row(self, conn, film, monkeypatch):
        _die_at_the_removal(conn, monkeypatch)
        conn.execute("UPDATE media_items SET show_rating_key = 'show'")
        conn.commit()

        with conn:
            delete_show_scheduled_deletions(conn, "show")

        assert _action(conn) is not None
        assert _lost(conn) == 0

    def test_one_dropped_for_an_unticked_library_is_not_told_as_not_deleted_beside_what_it_removed(
        self, conn, two_parts
    ):
        cd1, cd2 = two_parts
        record = {"paths": [str(cd1)], "bytes": 4, "intent": {str(cd2): [1, 1, 1]}}
        conn.execute("UPDATE scheduled_actions SET removed_files = ?", (json.dumps(record),))
        conn.execute("DELETE FROM settings WHERE key = 'plex_libraries'")
        conn.commit()
        cd1.unlink()
        cd2.unlink()
        cd2.parent.rmdir()

        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]
        assert _cut_off(conn) == ["Removal cut off"]

    def test_one_whose_record_goes_as_what_went_before_is_booked_is_told(self, conn, two_parts):
        cd1, cd2 = two_parts
        record = {"paths": [str(cd1)], "bytes": 4, "intent": {str(cd2): [1, 1, 1]}}
        conn.execute("UPDATE scheduled_actions SET removed_files = ?", (json.dumps(record),))
        conn.execute("UPDATE media_items SET show_rating_key = 'show'")
        conn.commit()

        with conn:
            delete_show_scheduled_deletions(conn, "show")

        assert _booked(conn) == [4]
        assert _cut_off(conn) == ["Removal cut off"]

    @pytest.mark.parametrize("ticked", [True, False])
    def test_a_row_dropped_with_no_removal_begun_is_not_told(self, conn, film, ticked):
        if ticked:
            clear_pending_deletions(conn)
        else:
            conn.execute("DELETE FROM settings WHERE key = 'plex_libraries'")
            conn.commit()
            DeletionExecutor(conn=conn).execute()

        assert _action(conn) is None
        assert _lost(conn) == 0

    @pytest.mark.parametrize("scan", ["running", "died", "none"])
    def test_a_removal_cleared_as_it_began_is_told_as_lost_unless_a_scan_is_running(
        self, conn, film, monkeypatch, scan
    ):
        if scan != "none":
            assert start_scan_run(conn)
        _die_at_the_removal(conn, monkeypatch)
        if scan == "died":
            conn.execute("UPDATE scan_runs SET heartbeat_at = '2020-01-01T00:00:00+00:00'")
            conn.commit()

        clear_pending_deletions(conn)

        assert _action(conn) is None
        assert _lost(conn) == (0 if scan == "running" else 1)

    def test_a_removal_cleared_as_it_began_is_not_lost_while_an_eviction_pass_runs(
        self, conn, film, monkeypatch
    ):
        from mediaman.domain.eviction.run import PASS_LOCK

        _die_at_the_removal(conn, monkeypatch)

        with PASS_LOCK:
            clear_pending_deletions(conn)

        assert _lost(conn) == 0

    @pytest.mark.parametrize(
        ("mount_down", "action"),
        [(False, "delete_awaiting_scan"), (True, "delete_root_unavailable")],
    )
    def test_one_not_settled_is_told_once(
        self, conn, root, film, monkeypatch, caplog, mount_down, action
    ):
        _die_at_the_removal(conn, monkeypatch)
        if mount_down:
            root.rename(root.with_name("away"))
        else:
            film.unlink()
            film.parent.rmdir()

        for _ in range(2):
            caplog.clear()
            DeletionExecutor(conn=conn).execute()

        about = [r for r in caplog.records if r.getMessage().startswith("engine.delete")]
        assert len(about) == 1
        told = conn.execute("SELECT action FROM audit_log WHERE media_item_id = 'm1'").fetchall()
        assert [row[0] for row in told] == [action]


def test_a_file_changed_after_the_claim_is_left_and_told_once(conn, film, monkeypatch, caplog):
    real = deletions._stamps
    calls = []

    def stamps(rows):
        calls.append(rows)
        found = real(rows)
        return found if len(calls) % 2 else {path: [0, 0, 0] for path in found}

    monkeypatch.setattr(deletions, "_stamps", stamps)
    for _ in range(2):
        caplog.clear()
        DeletionExecutor(conn=conn).execute()

    assert film.exists()
    assert _action(conn) == ("scheduled_deletion", "pending")
    assert sum("files_changed_after_claim" in r.getMessage() for r in caplog.records) == 1
    told = conn.execute("SELECT action FROM audit_log WHERE media_item_id = 'm1'").fetchall()
    assert [row[0] for row in told] == ["delete_incomplete"]


class TestNothingLeftToRemove:
    def test_a_removed_item_is_booked_though_another_item_holds_its_folder(
        self, conn, root, film, monkeypatch
    ):
        folder = film.parent
        conn.execute("UPDATE media_items SET file_path = ? WHERE id = 'm1'", (str(folder),))
        _die_before_booking(conn, monkeypatch)
        recover_stuck_deletions(conn, book=False)
        insert_media_item(conn, id="m2", plex_rating_key="m2", file_path=str(folder / "new.mkv"))
        conn.commit()

        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]
        assert _action(conn) is None

    @pytest.mark.parametrize("lost", ["file_path = ''", "tracked_files = NULL"])
    def test_a_removed_item_plex_lists_with_no_files_is_booked(self, conn, film, monkeypatch, lost):
        _die_before_booking(conn, monkeypatch)
        recover_stuck_deletions(conn, book=False)
        conn.execute(f"UPDATE media_items SET {lost}")
        conn.commit()

        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]
        assert _action(conn) is None

    @pytest.mark.parametrize("roots_left", [True, False])
    def test_a_removed_item_is_booked_though_its_root_is_no_longer_one(
        self, conn, root, film, tmp_path, monkeypatch, roots_left
    ):
        _die_before_booking(conn, monkeypatch)
        recover_stuck_deletions(conn, book=False)
        (other := tmp_path / "tv").mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(other) if roots_left else "")

        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]
        assert _action(conn) is None

    def test_a_removal_the_process_died_in_is_recovered_though_its_root_is_no_longer_one(
        self, conn, film, tmp_path, monkeypatch
    ):
        _die_before_booking(conn, monkeypatch)
        (other := tmp_path / "tv").mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(other))

        recover_stuck_deletions(conn)

        assert _booked(conn) == [4]

    def test_a_part_removed_item_whose_root_is_no_longer_one_is_not_booked(
        self, conn, two_parts, tmp_path, monkeypatch
    ):
        _remove_all_but(conn, monkeypatch, "cd2.mkv")
        (other := tmp_path / "tv").mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(other))

        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == []
        assert two_parts[1].exists()


class TestKeptBeforeBooked:
    def test_a_show_kept_after_the_files_went_still_books_their_removal(
        self, conn, film, monkeypatch
    ):
        _die_before_booking(conn, monkeypatch)
        recover_stuck_deletions(conn, book=False)
        conn.execute("UPDATE media_items SET show_rating_key = 'show' WHERE id = 'm1'")
        insert_kept_show(conn, show_rating_key="show", action="protected_forever")
        conn.commit()

        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]
        assert _action(conn) is None


def _keep_item(conn):
    apply_keep_in_tx(
        conn,
        media_id="m1",
        action="protected_forever",
        execute_at=None,
        now_iso="2026",
        snooze_label="forever",
        new_token="new",
        audit_detail="Kept",
        actor="admin",
    )


def _keep_season(conn):
    action_id = conn.execute("SELECT id FROM scheduled_actions").fetchone()[0]
    with conn:
        set_protected_state(
            conn,
            to_update=[("protected_forever", None, "2026", "forever", action_id)],
            to_insert=[],
        )


def _keep_show(conn):
    with conn:
        conn.execute("UPDATE media_items SET show_rating_key = 'show' WHERE id = 'm1'")
        insert_kept_show(conn, show_rating_key="show", action="protected_forever")
        delete_show_scheduled_deletions(conn, "show")


class TestKeptOnceFilesAreGone:
    @pytest.mark.parametrize("keep", [_keep_item, _keep_season, _keep_show])
    def test_a_fully_removed_item_kept_before_it_is_booked_books_its_removal_once(
        self, conn, film, monkeypatch, keep
    ):
        _die_before_booking(conn, monkeypatch)
        recover_stuck_deletions(conn, book=False)

        keep(conn)
        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]

    @pytest.mark.parametrize("keep", [_keep_item, _keep_season, _keep_show])
    def test_a_partly_removed_item_that_is_kept_books_what_went_and_keeps_the_rest(
        self, conn, two_parts, monkeypatch, keep
    ):
        _remove_all_but(conn, monkeypatch, "cd2.mkv")

        keep(conn)
        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]
        assert two_parts[1].exists()

    def test_the_keep_itself_stays(self, conn, film, monkeypatch):
        _die_before_booking(conn, monkeypatch)
        recover_stuck_deletions(conn, book=False)

        _keep_item(conn)
        DeletionExecutor(conn=conn).execute()

        assert _action(conn) == ("protected_forever", "pending")

    def _kept_while_removed(self, conn, monkeypatch):
        _die_before_booking(conn, monkeypatch)
        _keep_item(conn)
        recover_stuck_deletions(conn, book=False)

    def test_an_item_kept_during_its_removal_is_booked_by_the_next_pass(
        self, conn, film, monkeypatch
    ):
        self._kept_while_removed(conn, monkeypatch)

        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]
        assert _action(conn) == ("protected_forever", "pending")

    def test_its_removal_is_booked_when_the_keep_is_taken_off_first(self, conn, film, monkeypatch):
        self._kept_while_removed(conn, monkeypatch)

        with conn:
            delete_protections(conn, "m1")

        assert _booked(conn) == [4]
        assert _action(conn) is None

    def test_it_outlives_plex_dropping_it(self, conn, root, film, monkeypatch):
        self._kept_while_removed(conn, monkeypatch)

        _scan_then_delete(conn, root)

        assert _booked(conn) == [4]

    def test_a_clear_leaves_the_keep_alone(self, conn, film, monkeypatch):
        self._kept_while_removed(conn, monkeypatch)

        assert clear_pending_deletions(conn) == (0, 0)

        assert _action(conn) == ("protected_forever", "pending")


class TestClear:
    @pytest.mark.parametrize("status", ["pending", "deleting"])
    def test_a_fully_removed_item_is_not_cleared_but_left_to_be_booked(
        self, conn, film, monkeypatch, status
    ):
        _die_before_booking(conn, monkeypatch)
        conn.execute("UPDATE scheduled_actions SET delete_status = ?", (status,))
        conn.commit()

        assert clear_pending_deletions(conn) == (0, 1)
        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4]

    @pytest.mark.parametrize(("status", "counts"), [("pending", (1, 0)), ("deleting", (0, 1))])
    def test_a_partly_removed_item_is_cleared_and_books_what_went(
        self, conn, two_parts, monkeypatch, status, counts
    ):
        _remove_all_but(conn, monkeypatch, "cd2.mkv")
        conn.execute("UPDATE scheduled_actions SET delete_status = ?", (status,))
        conn.commit()

        assert clear_pending_deletions(conn) == counts
        DeletionExecutor(conn=conn).execute()

        assert two_parts[1].exists()
        assert _booked(conn) == [4]
        assert _action(conn) is None

    def test_a_clear_during_the_last_removal_credits_each_byte_once(
        self, conn, db_path, two_parts, monkeypatch
    ):
        _remove_all_but(conn, monkeypatch, "cd2.mkv")
        other, real = init_db(str(db_path)), storage._unlink_regular_file

        def unlink(path, roots):
            clear_pending_deletions(other)
            return real(path, roots)

        monkeypatch.setattr(storage, "_unlink_regular_file", unlink)
        DeletionExecutor(conn=conn).execute()

        assert _booked(conn) == [4, 4]

    def test_a_clear_during_a_removal_that_partly_fails_books_what_went(
        self, conn, db_path, two_parts, monkeypatch
    ):
        other, real = init_db(str(db_path)), storage._unlink_regular_file

        def unlink(path, roots):
            clear_pending_deletions(other)
            if path == two_parts[1]:
                raise PermissionError("read-only")
            return real(path, roots)

        monkeypatch.setattr(storage, "_unlink_regular_file", unlink)
        radarr = MagicMock()
        DeletionExecutor(conn=conn, radarr_client=radarr).execute()

        assert _booked(conn) == [4]
        assert _action(conn) is None
        # Asked before the removal whether it holds the film; never told of the deletion.
        assert [name for name, *_ in radarr.mock_calls] == ["get_movie_by_tmdb"]

    def test_a_clear_once_a_part_removal_is_recorded_credits_its_bytes_once(
        self, conn, db_path, two_parts, monkeypatch
    ):
        other, real = init_db(str(db_path)), deletions._remove_bare_folders

        def clear_then_remove(*args):
            clear_pending_deletions(other)
            real(*args)

        monkeypatch.setattr(deletions, "_remove_bare_folders", clear_then_remove)
        _remove_all_but(conn, monkeypatch, "cd2.mkv")

        assert two_parts[1].exists()
        assert _booked(conn) == [4]


class TestRowsSharingAFolder:
    def test_a_row_part_removed_with_another_closes_later_in_the_same_pass(
        self, conn, root, monkeypatch
    ):
        outer, inner1, inner2 = (
            root / "Films" / "a.mkv",
            root / "Films" / "b" / "b1.mkv",
            root / "Films" / "c" / "b2.mkv",
        )
        _due(conn, "m1", str(root / "Films"), outer)
        _due(conn, "m2", str(inner1), inner1, inner2)
        real, locked = storage._unlink_regular_file, [inner2]

        def unlink(path, roots):
            if path in locked:
                locked.remove(path)
                raise PermissionError("busy")
            return real(path, roots)

        monkeypatch.setattr(storage, "_unlink_regular_file", unlink)
        DeletionExecutor(conn=conn).execute()

        assert not inner2.exists()
        assert _booked(conn, "m1") == [8]
        assert _booked(conn, "m2") == [4]
        assert _action(conn, "m2") is None


def test_a_removal_under_way_is_told_cut_off_only_once_no_eviction_pass_holds_the_lock(
    conn, two_parts
):
    from mediaman.domain.eviction.run import PASS_LOCK
    from mediaman.domain.library.scanner.repository.scheduled_actions import audit_lost_removals

    cd1, cd2 = two_parts
    record = {"paths": [str(cd1)], "bytes": 4, "intent": {str(cd2): [1, 1, 1]}}
    conn.execute(
        "UPDATE scheduled_actions SET delete_status = 'deleting', removed_files = ?",
        (json.dumps(record),),
    )
    conn.commit()

    with PASS_LOCK:
        audit_lost_removals(conn, "media_item_id = 'm1'", booked=True)
    assert _lost(conn) == 0

    audit_lost_removals(conn, "media_item_id = 'm1'", booked=True)
    assert _lost(conn) == 1
