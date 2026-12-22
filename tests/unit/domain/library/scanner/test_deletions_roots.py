"""Tests for the deletion pass's root state and season boundary."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.scanner.deletions import DeletionExecutor, recover_stuck_deletions
from mediaman.platform.db import init_db
from mediaman.shared.delete_root_state import read_delete_root_state
from tests.helpers.factories import insert_media_item, insert_scheduled_action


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


def _track(conn, media_id, files):
    """Record *files* as the item's tracked files, sized as they are on disk."""
    tracked = [
        {"path": str(p), "size": os.path.getsize(p) if os.path.lexists(p) else 0} for p in files
    ]
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = ?", (json.dumps(tracked), media_id)
    )
    conn.commit()


def _item(conn, media_id, *, file_path, files, **fields):
    """Insert a due item tracking *files*; ``tmdb_id``/``tvdb_id`` go in after the factory."""
    ids = {k: fields.pop(k) for k in ("tmdb_id", "tvdb_id") if k in fields}
    insert_media_item(
        conn,
        id=media_id,
        title=media_id,
        plex_rating_key=media_id,
        file_path=str(file_path),
        **fields,
    )
    _track(conn, media_id, files)
    for column, value in ids.items():
        conn.execute(f"UPDATE media_items SET {column} = ? WHERE id = ?", (value, media_id))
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


def _audit(conn, media_id, action):
    return [
        r["detail"]
        for r in conn.execute(
            "SELECT detail FROM audit_log WHERE media_item_id = ? AND action = ? ORDER BY id",
            (media_id, action),
        )
    ]


def _status(conn, media_id):
    row = conn.execute(
        "SELECT delete_status FROM scheduled_actions WHERE media_item_id = ?", (media_id,)
    ).fetchone()
    return row["delete_status"] if row else None


@pytest.fixture
def movie(conn, tmp_path, monkeypatch):
    """A due movie at <root>/Film (2020)/film.mkv with TMDB id 603."""
    root = tmp_path / "movies"
    folder = root / "Film (2020)"
    folder.mkdir(parents=True)
    (root / "Other").mkdir()
    (root / "Other" / "other.mkv").write_bytes(b"x")
    video = folder / "film.mkv"
    video.write_bytes(b"data")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    _item(conn, "m1", file_path=video, files=[video], tmdb_id=603)
    return video


@pytest.fixture
def season(conn, tmp_path, monkeypatch):
    """Due season 1 at <root>/Show/Season 1 with TVDB id 81189."""
    root = tmp_path / "tv"
    folder = root / "Show" / "Season 1"
    folder.mkdir(parents=True)
    (root / "Other").mkdir()
    (root / "Other" / "o.mkv").write_bytes(b"x")
    episode = folder / "Show - s01e01.mkv"
    episode.write_bytes(b"x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    _item(
        conn,
        "s1",
        file_path=folder,
        files=[episode],
        media_type="tv_season",
        season_number=1,
        tvdb_id=81189,
    )
    return episode


class TestRootState:
    def _drop_mount(self, root):
        """Empty *root* as an unmounted mount point leaves it."""
        for dirpath, dirnames, filenames in os.walk(root, topdown=False):
            for name in filenames:
                os.remove(os.path.join(dirpath, name))
            for name in dirnames:
                os.rmdir(os.path.join(dirpath, name))

    def test_items_waiting_on_an_empty_root_are_counted_and_cleared_when_it_returns(
        self, conn, tmp_path, monkeypatch
    ):
        root = tmp_path / "movies"
        root.mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        for name in ("a", "b"):
            path = root / name / f"{name}.mkv"
            _item(conn, name, file_path=path, files=[path])

        DeletionExecutor(conn=conn).execute()

        assert read_delete_root_state(conn) == {str(root): 2}
        assert _status(conn, "a") == "pending"

        (root / "keep.txt").write_text("mounted")
        DeletionExecutor(conn=conn).execute()

        assert read_delete_root_state(conn) == {}

    def test_a_dry_run_refreshes_the_state_and_touches_nothing_else(
        self, conn, tmp_path, monkeypatch
    ):
        root = tmp_path / "movies"
        root.mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        path = root / "a" / "a.mkv"
        _item(conn, "a", file_path=path, files=[path])
        dry_run = DeletionExecutor(conn=conn, dry_run=True, cleanup_snoozes=False)

        dry_run.execute()

        assert read_delete_root_state(conn) == {str(root): 1}
        assert _status(conn, "a") == "pending"
        assert _audit(conn, "a", "delete_root_unavailable") == []

        (root / "keep.txt").write_text("mounted")
        dry_run.execute()

        assert read_delete_root_state(conn) == {}

    def test_one_audit_row_per_unavailable_root_is_written_once_across_passes(
        self, conn, tmp_path, monkeypatch
    ):
        movies, tv = tmp_path / "movies", tmp_path / "tv"
        movies.mkdir()
        tv.mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", f"{movies}:{tv}")
        for name, root in (("a", movies), ("b", movies), ("c", tv)):
            path = root / name / f"{name}.mkv"
            _item(conn, name, file_path=path, files=[path])

        DeletionExecutor(conn=conn).execute()
        DeletionExecutor(conn=conn).execute()

        details = [
            r["detail"]
            for r in conn.execute(
                "SELECT detail FROM audit_log WHERE action = 'delete_root_unavailable' "
                "AND media_item_id NOT IN ('a', 'b', 'c')"
            )
        ]
        assert len(details) == 2
        movies_row = next(d for d in details if f"'{movies}'" in d)
        tv_row = next(d for d in details if f"'{tv}'" in d)
        assert "2 scheduled deletions" in movies_row and "1 scheduled deletion " in tv_row
        assert len(_audit(conn, "a", "delete_root_unavailable")) == 1

    def test_a_root_that_returns_and_drops_again_is_audited_each_time(
        self, conn, tmp_path, monkeypatch
    ):
        root = tmp_path / "movies"
        root.mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        path = root / "a" / "a.mkv"
        _item(conn, "a", file_path=path, files=[path])
        mounted = root / "keep.txt"

        DeletionExecutor(conn=conn).execute()
        mounted.write_text("mounted")
        DeletionExecutor(conn=conn).execute()
        DeletionExecutor(conn=conn).execute()
        mounted.unlink()
        DeletionExecutor(conn=conn).execute()

        rows = conn.execute(
            "SELECT action, detail FROM audit_log WHERE media_item_id = ? ORDER BY id",
            (f"_delete_root:{root}",),
        ).fetchall()
        assert [r["action"] for r in rows] == [
            "delete_root_unavailable",
            "delete_root_available",
            "delete_root_unavailable",
        ]
        assert all(str(root) in r["detail"] for r in rows)

    def test_a_root_left_empty_after_its_waiting_row_goes_is_not_said_to_have_content(
        self, conn, tmp_path, monkeypatch
    ):
        root = tmp_path / "movies"
        root.mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        path = root / "a" / "a.mkv"
        _item(conn, "a", file_path=path, files=[path])
        DeletionExecutor(conn=conn).execute()
        conn.execute("DELETE FROM scheduled_actions WHERE media_item_id = 'a'")
        conn.commit()

        DeletionExecutor(conn=conn).execute()

        [detail] = _audit(conn, f"_delete_root:{root}", "delete_root_available")
        assert str(root) in detail
        assert "content" not in detail

    def test_a_tracked_files_folder_decides_which_folder_is_unavailable(
        self, conn, tmp_path, monkeypatch
    ):
        # file_path still exists, but the tracked episodes sit on a dropped mount below the root.
        root = tmp_path / "tv"
        show = root / "Show"
        mount = show / "Season 1"
        mount.mkdir(parents=True)
        (show / "poster.jpg").write_bytes(b"x")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        episode = mount / "Show - s01e01.mkv"
        _item(
            conn,
            "s1",
            file_path=show,
            files=[episode],
            media_type="tv_season",
            season_number=1,
        )

        DeletionExecutor(conn=conn).execute()

        assert read_delete_root_state(conn) == {str(mount): 1}
        assert _status(conn, "s1") == "pending"
        assert str(mount) in _audit(conn, "s1", "delete_root_unavailable")[0]

    def test_file_path_decides_when_the_tracked_files_are_not_recorded(
        self, conn, tmp_path, monkeypatch
    ):
        root = tmp_path / "movies"
        root.mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        path = root / "a" / "a.mkv"
        _item(conn, "a", file_path=path, files=[])
        conn.execute("UPDATE media_items SET tracked_files = NULL WHERE id = 'a'")
        conn.commit()

        DeletionExecutor(conn=conn).execute()

        assert read_delete_root_state(conn) == {str(root): 1}


class TestRecoveryAfterOwnWalk:
    def test_a_folder_mediaman_emptied_itself_is_not_taken_for_a_dropped_mount(
        self, conn, tmp_path, monkeypatch
    ):
        root = tmp_path / "media"
        library = root / "Films"
        library.mkdir(parents=True)
        (root / "Other").mkdir()
        (root / "Other" / "o.mkv").write_bytes(b"x")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        video = library / "Film (2020)" / "film.mkv"
        _item(conn, "m1", file_path=video, files=[video])
        # The removal and its folder walk ran, leaving the library folder empty.
        conn.execute(
            "UPDATE scheduled_actions SET delete_status = 'deleting', removed_files = ?",
            (json.dumps({"paths": [str(video)], "bytes": 4}),),
        )
        conn.commit()

        booked = recover_stuck_deletions(conn)

        assert [row.media_item_id for row in booked] == ["m1"]
        assert _audit(conn, "m1", "delete_root_unavailable") == []


class TestSeasonFolderBoundary:
    def test_a_season_stored_in_its_show_folder_never_removes_the_folder_above(
        self, conn, tmp_path, monkeypatch
    ):
        root = tmp_path / "media"
        show = root / "tv" / "Show"
        show.mkdir(parents=True)
        (root / "movies").mkdir()
        (root / "movies" / "film.mkv").write_bytes(b"x")
        episode = show / "Show - s01e01.mkv"
        episode.write_bytes(b"x")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        _item(
            conn,
            "s1",
            file_path=show,
            files=[episode],
            media_type="tv_season",
            season_number=1,
        )

        result = DeletionExecutor(conn=conn).execute()

        assert result["deleted"] == 1
        assert not show.exists()
        assert (root / "tv").is_dir()

    def test_a_bare_season_folder_takes_its_bare_show_folder_with_it(self, conn, tmp_path, season):
        DeletionExecutor(conn=conn).execute()

        assert not season.parent.parent.exists()
        assert (tmp_path / "tv").is_dir()

    def test_a_season_folder_inside_a_folder_named_like_a_season_never_climbs_above_it(
        self, conn, tmp_path, monkeypatch
    ):
        # "Series 2" may be the show, or a season folder holding a show stored without its own.
        root = tmp_path / "media"
        above = root / "Shows" / "Series 2"
        folder = above / "Season 1"
        folder.mkdir(parents=True)
        (root / "movies").mkdir()
        (root / "movies" / "film.mkv").write_bytes(b"x")
        episode = folder / "Show - s01e01.mkv"
        episode.write_bytes(b"x")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        _item(
            conn,
            "s1",
            file_path=folder,
            files=[episode],
            media_type="tv_season",
            season_number=1,
        )

        result = DeletionExecutor(conn=conn).execute()

        assert result["deleted"] == 1
        assert not folder.exists()
        assert above.is_dir()

    def test_files_sharing_a_folder_walk_only_as_far_as_the_lower_boundary_allows(
        self, conn, tmp_path, monkeypatch
    ):
        # One folder holds two seasons' episodes: it is season 1's folder, not season 2's.
        root = tmp_path / "tv"
        show = root / "Show"
        folder = show / "Season 1"
        folder.mkdir(parents=True)
        (root / "Other").mkdir()
        (root / "Other" / "o.mkv").write_bytes(b"x")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        for media_id, number in (("s2", 2), ("s1", 1)):
            episode = folder / f"Show - s0{number}e01.mkv"
            episode.write_bytes(b"x")
            _item(
                conn,
                media_id,
                file_path=folder,
                files=[episode],
                media_type="tv_season",
                season_number=number,
            )

        result = DeletionExecutor(conn=conn).execute()

        assert result["deleted"] == 2
        assert not folder.exists()
        assert show.is_dir()
