"""Tests that the due deletions of a library left out of Settings are cancelled."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.scanner import deletions
from mediaman.domain.library.scanner.deletions import DeletionExecutor
from mediaman.domain.library.scanner.repository import is_already_scheduled
from mediaman.platform.db import init_db
from tests.helpers.factories import insert_media_item, insert_scheduled_action


@pytest.fixture(autouse=True)
def _engine_on(monkeypatch):
    """A delete needs the running engine; this one holds no title, so only Plex's files go."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(
        current, "_published", [FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))]
    )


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
    return root


def _select(conn, value):
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, updated_at) "
        "VALUES ('plex_libraries', ?, '2026')",
        (value,),
    )
    conn.commit()


def _due(conn, media_id, file, *, library=1, path=None):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"data")
    insert_media_item(
        conn,
        id=media_id,
        title=media_id,
        plex_rating_key=media_id,
        plex_library_id=library,
        file_path=str(path or file),
    )
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = ?",
        (json.dumps([{"path": str(file), "size": 4}]), media_id),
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
    return file


def _schedule(conn, media_id, *, grace_days):
    insert_scheduled_action(
        conn,
        media_item_id=media_id,
        action="scheduled_deletion",
        token=f"new-{media_id}",
        execute_at=(datetime.now(UTC) + timedelta(days=grace_days)).isoformat(),
        token_used=False,
    )
    conn.commit()


def _status(conn, media_id):
    row = conn.execute(
        "SELECT delete_status FROM scheduled_actions WHERE media_item_id = ?", (media_id,)
    ).fetchone()
    return row[0] if row else None


def _audits(conn, media_id):
    return [
        r[0]
        for r in conn.execute(
            "SELECT action FROM audit_log WHERE media_item_id = ? ORDER BY id", (media_id,)
        )
    ]


@pytest.mark.parametrize("selected", [None, "", '["2"]', "[]", "not json", '{"1": "1"}'])
def test_a_due_deletion_of_an_unselected_library_is_cancelled(conn, root, selected):
    film = _due(conn, "m1", root / "Film" / "film.mkv")
    if selected is None:
        conn.execute("DELETE FROM settings WHERE key = 'plex_libraries'")
        conn.commit()
    else:
        _select(conn, selected)

    for _ in range(2):
        DeletionExecutor(conn=conn).execute()

    assert film.exists()
    assert _status(conn, "m1") is None
    assert _audits(conn, "m1") == ["delete_refused"]


@pytest.mark.parametrize("selected", ['["1"]', "[1]", '["2", "1"]'])
def test_a_due_deletion_of_a_selected_library_goes_ahead(conn, root, selected):
    film = _due(conn, "m1", root / "Film" / "film.mkv")
    _select(conn, selected)

    DeletionExecutor(conn=conn).execute()

    assert not film.exists()


def test_a_library_selected_again_starts_with_a_new_schedule(conn, root):
    film = _due(conn, "m1", root / "Film" / "film.mkv")
    _select(conn, "[]")
    DeletionExecutor(conn=conn).execute()
    _select(conn, '["1"]')

    DeletionExecutor(conn=conn).execute()
    assert film.exists()

    assert not is_already_scheduled(conn, "m1")
    _schedule(conn, "m1", grace_days=14)
    DeletionExecutor(conn=conn).execute()
    assert film.exists()


def test_a_library_selected_again_before_a_folder_is_set_starts_with_a_new_schedule(
    conn, root, monkeypatch
):
    film = _due(conn, "m1", root / "Film" / "film.mkv")
    other = _due(conn, "m2", root / "Other" / "other.mkv", library=2)
    _select(conn, '["2"]')
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", "")
    DeletionExecutor(conn=conn).execute()
    assert (_status(conn, "m1"), _status(conn, "m2")) == (None, "pending")

    _select(conn, '["1", "2"]')
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    DeletionExecutor(conn=conn).execute()

    assert film.exists()
    assert not other.exists()
    assert _audits(conn, "m1") == ["delete_refused"]


def test_a_part_removed_deletion_of_an_unselected_library_is_booked_and_cancelled(conn, root):
    film = _due(conn, "m1", root / "Film" / "film.mkv")
    removed = json.dumps({"paths": [str(root / "gone.mkv")], "bytes": 4})
    conn.execute("UPDATE scheduled_actions SET removed_files = ?", (removed,))
    _select(conn, "[]")
    DeletionExecutor(conn=conn).execute()
    _select(conn, '["1"]')

    DeletionExecutor(conn=conn).execute()

    assert film.exists()
    assert _status(conn, "m1") is None
    assert _audits(conn, "m1") == ["deleted", "delete_refused"]
    freed = conn.execute(
        "SELECT space_reclaimed_bytes FROM audit_log WHERE action = 'deleted'"
    ).fetchone()[0]
    assert freed == 4


def test_a_dry_run_does_not_list_a_held_deletion(conn, root):
    _due(conn, "m1", root / "Film" / "film.mkv")
    _select(conn, "[]")

    DeletionExecutor(conn=conn, dry_run=True, cleanup_snoozes=False).execute()

    assert _audits(conn, "m1") == ["delete_awaiting_scan"]


def test_a_library_selected_again_after_dry_runs_alone_starts_with_a_new_schedule(conn, root):
    film = _due(conn, "m1", root / "Film" / "film.mkv")
    _select(conn, "[]")
    for _ in range(2):
        DeletionExecutor(conn=conn, dry_run=True, cleanup_snoozes=False).execute()
    assert _status(conn, "m1") == "pending"
    _select(conn, '["1"]')
    DeletionExecutor(conn=conn, dry_run=True, cleanup_snoozes=False).execute()

    DeletionExecutor(conn=conn).execute()

    assert film.exists()
    assert _audits(conn, "m1") == ["delete_awaiting_scan", "delete_refused"]
    _schedule(conn, "m1", grace_days=0)
    conn.commit()
    DeletionExecutor(conn=conn).execute()
    assert not film.exists()


def test_a_dry_run_does_not_list_the_deletions_of_a_library_plex_did_not_answer_for(conn, root):
    _due(conn, "m1", root / "Film" / "film.mkv")
    _due(conn, "m2", root / "Other" / "other.mkv", library=2)
    _select(conn, '["1", "2"]')

    DeletionExecutor(conn=conn, dry_run=True).execute(unread_libraries={"1"})

    assert (_audits(conn, "m1"), _audits(conn, "m2")) == ([], ["dry_run_skip"])


def test_an_unselected_librarys_film_inside_a_due_folder_holds_the_folder_back(conn, root):
    folder = root / "Films"
    outer = _due(conn, "m1", folder / "a.mkv", path=folder)
    inner = _due(conn, "m2", folder / "b" / "b.mkv", library=2)
    _select(conn, '["1"]')

    DeletionExecutor(conn=conn).execute()

    assert outer.exists()
    assert inner.exists()


def test_a_library_unselected_after_the_claim_keeps_its_files(conn, db_path, root, monkeypatch):
    film = _due(conn, "m1", root / "Film" / "film.mkv")
    _select(conn, '["1"]')
    other, real = init_db(str(db_path)), deletions._new_copy

    def unselect(row):
        if _status(other, "m1") == "deleting":
            _select(other, "[]")
        return real(row)

    monkeypatch.setattr(deletions, "_new_copy", unselect)
    DeletionExecutor(conn=conn).execute()

    assert film.exists()
    assert _status(conn, "m1") == "pending"


def test_a_removal_finished_before_its_library_was_unselected_is_booked(conn, root, monkeypatch):
    _due(conn, "m1", root / "Film" / "film.mkv")
    with monkeypatch.context() as m:
        m.setattr(deletions, "_remove_bare_folders", MagicMock(side_effect=_Died))
        with pytest.raises(_Died):
            DeletionExecutor(conn=conn).execute()
    deletions.recover_stuck_deletions(conn, book=False)
    _select(conn, "[]")

    DeletionExecutor(conn=conn).execute()

    assert _status(conn, "m1") is None
    assert _audits(conn, "m1") == ["deleted"]


def test_a_wait_seen_while_no_delete_folder_is_set_still_ends_the_notice(conn, root, monkeypatch):
    film = _due(conn, "m1", root / "Film" / "film.mkv")
    _select(conn, '["1"]')
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", "")
    DeletionExecutor(conn=conn).execute(gone_libraries=[1])
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))

    DeletionExecutor(conn=conn).execute()

    assert film.exists()
    assert _audits(conn, "m1") == ["delete_awaiting_scan", "delete_refused"]
