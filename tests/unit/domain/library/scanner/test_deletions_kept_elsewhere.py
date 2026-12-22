"""The removal keeps a title someone kept under another of its keys, whoever lined it up."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.scanner.deletions import DeletionExecutor
from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction
from mediaman.web.repository.library_api import apply_keep_in_tx
from tests.helpers.factories import insert_kept_show, insert_media_item, insert_settings

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def media(tmp_path, monkeypatch):
    root = tmp_path / "media"
    root.mkdir()
    # The delete root must have content, or the removal takes it for an unplugged disk.
    (root / "keep.txt").write_text("x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    # Without a running engine nothing is deleted at all, and these would pass for that.
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(
        current, "_published", [FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))]
    )
    return root


def _film(conn, media, key: str, folder: str, *, tmdb_id: int | None = None):
    path = media / folder / "film.mkv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 1024)
    insert_media_item(
        conn,
        id=key,
        title="film",
        plex_rating_key=key,
        added_at="2024-01-01T00:00:00+00:00",
        file_path=str(path),
        file_size_bytes=1024,
    )
    conn.execute(
        "UPDATE media_items SET tracked_files = ?, tmdb_id = ? WHERE id = ?",
        (json.dumps([{"path": str(path), "size": 1024}]), tmdb_id, key),
    )
    conn.commit()
    return path


def _keep(conn, media_id: str) -> None:
    apply_keep_in_tx(
        conn,
        media_id=media_id,
        action="protected_forever",
        execute_at=None,
        now_iso=NOW.isoformat(),
        snooze_label="forever",
        new_token=f"tok-{media_id}",
        audit_detail="Kept",
        actor="admin",
    )
    conn.commit()


def _evict(conn, media_id: str) -> None:
    action_id = schedule_eviction(conn, media_id, "keep_free:/media", NOW.isoformat())
    conn.commit()
    DeletionExecutor(conn=conn).execute(only={action_id})


def test_a_season_whose_show_is_kept_under_its_earlier_key_is_not_evicted(conn, media):
    insert_settings(conn, plex_libraries='["1"]')
    path = _film(conn, media, "s1", "Show/Season 1")
    _film(conn, media, "s1-before", "Show (old)/Season 1")
    for key, show in (("s1", "show-now"), ("s1-before", "show-before")):
        conn.execute(
            "UPDATE media_items SET media_type = 'season', season_number = 1, tvdb_id = 81189, "
            "show_title = 'Show', show_rating_key = ? WHERE id = ?",
            (show, key),
        )
    conn.commit()
    # Plex listed the show under another key before, and that is the one kept.
    insert_kept_show(
        conn, show_rating_key="show-before", show_title="Show", action="protected_forever"
    )
    conn.commit()

    _evict(conn, "s1")

    assert path.exists()
    evicted = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'evicted'").fetchone()
    assert evicted[0] == 0


def test_a_title_whose_kept_copy_has_another_key_is_not_evicted(conn, media):
    insert_settings(conn, plex_libraries='["1"]')
    path = _film(conn, media, "new", "Film", tmdb_id=603)
    _film(conn, media, "copy", "Film 4K", tmdb_id=603)
    _keep(conn, "copy")

    _evict(conn, "new")

    assert path.exists()
