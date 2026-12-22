"""The scheduled deletion pass never removes what plays, and leaves evictions to the evictor."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.eviction import playing
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.library.scanner.deletions import DeletionExecutor
from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction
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


def _due(conn, root, key, *, show_key=None, season=None):
    path = root / f"{key}.mkv"
    path.write_bytes(b"x" * 100)
    insert_media_item(
        conn,
        id=key,
        title=key,
        plex_rating_key=key,
        media_type="tv" if season else "movie",
        season_number=season,
        show_rating_key=show_key,
        file_path=str(path),
        file_size_bytes=100,
    )
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = ?",
        (json.dumps([{"path": str(path), "size": 100}]), key),
    )
    conn.execute(
        "INSERT OR IGNORE INTO settings (key, value, updated_at) "
        "VALUES ('plex_libraries', '[\"1\"]', '2026-01-01')"
    )
    insert_scheduled_action(
        conn,
        media_item_id=key,
        action="scheduled_deletion",
        execute_at="2020-01-01",
        token=f"tok-{key}",
    )
    conn.commit()
    return path


def _session(**keys: str) -> PlexSession:
    return PlexSession("ann", "tv", "tv", "t", False, True, 0.0, **keys)


def _pending(conn, key):
    return conn.execute(
        "SELECT delete_status FROM scheduled_actions WHERE media_item_id = ?", (key,)
    ).fetchone()


def test_a_film_playing_on_plex_is_not_deleted(conn, root):
    film = _due(conn, root, "film")
    other = _due(conn, root, "other")

    result = DeletionExecutor(
        conn=conn, read_sessions=lambda: [_session(rating_key="film")]
    ).execute()

    assert film.exists()
    assert _pending(conn, "film")["delete_status"] in (None, "pending")
    assert not other.exists()
    assert result["deleted"] == 1


def test_a_season_is_not_deleted_while_another_season_of_its_show_plays(conn, root):
    season = _due(conn, root, "s1", show_key="show", season=1)

    DeletionExecutor(conn=conn, read_sessions=lambda: [_session(show_key="show")]).execute()

    assert season.exists()


def test_a_film_playing_on_mediamans_own_player_is_not_deleted(conn, root, monkeypatch):
    film = _due(conn, root, "film")

    class _Players:
        def playing_keys(self):
            return {"film"}

    monkeypatch.setattr(playing, "get_players", lambda: _Players())

    DeletionExecutor(conn=conn, read_sessions=lambda: []).execute()

    assert film.exists()


def test_nothing_is_deleted_while_plex_cannot_say_what_plays(conn, root):
    film = _due(conn, root, "film")

    def broken():
        raise ConnectionError("plex is down")

    result = DeletionExecutor(conn=conn, read_sessions=broken).execute()

    assert film.exists()
    assert _pending(conn, "film")["delete_status"] in (None, "pending")
    assert result == {"deleted": 0, "reclaimed_bytes": 0}


def test_a_set_up_plex_with_no_way_to_read_it_deletes_nothing(conn, root):
    film = _due(conn, root, "film")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES "
        "('plex_url', 'http://plex.invalid', '2026-01-01'), "
        "('plex_token', 'tok', '2026-01-01')"
    )
    conn.commit()

    DeletionExecutor(conn=conn).execute()

    assert film.exists()


def test_the_scheduled_pass_leaves_an_eviction_to_the_evictor(conn, root):
    film = _due(conn, root, "film")
    action_id = schedule_eviction(conn, "film", "for:Brightwater", now_iso())
    conn.commit()

    DeletionExecutor(conn=conn).execute()

    assert film.exists()
    assert _pending(conn, "film") is not None

    DeletionExecutor(conn=conn).execute(only={action_id})

    assert not film.exists()
