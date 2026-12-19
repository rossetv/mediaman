"""A viewer's place in a title evicted for room is kept for as long as it stays evicted."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.library.scanner import repository
from mediaman.platform.db import init_db
from mediaman.web.repository.watch_progress import save_progress
from tests.helpers.factories import insert_admin_user, insert_audit_log, insert_media_item

_NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
_LONG_AGO = _NOW + timedelta(days=100)
_FILM = "/media/movies/Brightwater/Brightwater.mkv"


@pytest.fixture
def conn(db_path, freezer):
    freezer.move_to(_NOW)
    db = init_db(str(db_path))
    insert_admin_user(db, username="aoife", role="viewer")
    return db


def _watch(conn, media_id, rating_key=None, *, position=600.0):
    save_progress(
        conn,
        username="aoife",
        rating_key=rating_key or media_id,
        media_item_id=media_id,
        show_rating_key=None,
        position_s=position,
        duration_s=6000.0,
        played_s=600.0,
        now=_NOW,
    )


def _remove(conn, media_id, action):
    """Remove a title the way a deletion does: audit it, set its progress aside, drop it."""
    insert_audit_log(conn, media_item_id=media_id, action=action, created_at=_NOW + timedelta(1))
    repository.save_pruned_progress(conn, {media_id})
    repository.delete_media_items(conn, [media_id])


def _set_aside(conn):
    return conn.execute("SELECT media_item_id FROM pruned_progress").fetchall()


def _progress(conn):
    return {
        r["media_item_id"]: r["position_s"] for r in conn.execute("SELECT * FROM watch_progress")
    }


def _film(conn, media_id):
    insert_media_item(conn, id=media_id, plex_rating_key=media_id, file_path=_FILM)
    conn.execute("UPDATE media_items SET tmdb_id = 603 WHERE id = ?", (media_id,))
    conn.commit()


def test_a_place_in_an_evicted_film_outlasts_the_ninety_days_and_returns_with_the_film(
    conn, freezer
):
    _film(conn, "old")
    _watch(conn, "old", position=1234.0)
    _remove(conn, "old", "evicted")

    freezer.move_to(_LONG_AGO)
    repository.save_pruned_progress(conn, set())
    _film(conn, "new")
    repository.restore_progress(conn)

    assert _progress(conn) == {"new": 1234.0}
    assert _set_aside(conn) == []


def test_a_place_in_a_film_removed_by_an_admin_is_dropped_after_ninety_days(conn, freezer):
    _film(conn, "old")
    _watch(conn, "old")
    # Another title sits at the path, so the admin's deletion does not skip the place.
    insert_media_item(conn, id="other", plex_rating_key="other", file_path=_FILM)
    insert_audit_log(conn, media_item_id="old", action="deleted", created_at=_NOW)
    repository.save_pruned_progress(conn, {"old"})
    repository.delete_media_items(conn, ["old"])
    assert len(_set_aside(conn)) == 1

    freezer.move_to(_LONG_AGO)
    repository.save_pruned_progress(conn, set())

    assert _set_aside(conn) == []


def test_a_place_is_kept_for_an_evicted_film_even_when_the_deletion_is_audited_too(conn):
    _film(conn, "old")
    _watch(conn, "old")
    insert_audit_log(conn, media_item_id="old", action="deleted", created_at=_NOW + timedelta(1))

    _remove(conn, "old", "evicted")

    assert len(_set_aside(conn)) == 1


def test_a_place_in_a_film_an_admin_deleted_is_not_set_aside(conn):
    _film(conn, "old")
    _watch(conn, "old")

    _remove(conn, "old", "deleted")

    assert _set_aside(conn) == []


def _season(conn, media_id, episodes):
    insert_media_item(
        conn,
        id=media_id,
        plex_rating_key=media_id,
        media_type="season",
        show_title="Brightwater",
        season_number=1,
        file_path="/media/tv/Brightwater/Season 1",
    )
    conn.execute(
        "UPDATE media_items SET tmdb_id = 77, episode_keys = ? WHERE id = ?",
        (json.dumps(episodes), media_id),
    )
    conn.commit()


def _episode(key, number, path=None):
    return {
        "key": key,
        "number": number,
        "path": path or f"/media/tv/Brightwater/S01E{number:02d}.mkv",
    }


def test_an_episodes_place_returns_only_where_it_matches_one_episode_of_the_season(conn, freezer):
    _season(conn, "s-old", [_episode("e1", 1), _episode("e2", 2)])
    _watch(conn, "s-old", "e1", position=111.0)
    _watch(conn, "s-old", "e2", position=222.0)
    _remove(conn, "s-old", "evicted")

    freezer.move_to(_LONG_AGO)
    repository.save_pruned_progress(conn, set())
    # Returned: episode 1 has a single match, episode 2's number is shared by two files.
    _season(
        conn,
        "s-new",
        [_episode("n1", 1), _episode("n2", 2, "/a/E02.mkv"), _episode("n3", 2, "/b/E02.mkv")],
    )
    repository.restore_progress(conn)

    restored = {
        r["rating_key"]: r["position_s"] for r in conn.execute("SELECT * FROM watch_progress")
    }
    assert restored == {"n1": 111.0}


def test_a_place_is_dropped_after_ninety_days_when_an_admin_deleted_the_title_after_its_eviction(
    conn, freezer
):
    _film(conn, "old")
    _watch(conn, "old")
    _remove(conn, "old", "evicted")
    insert_audit_log(conn, media_item_id="old", action="deleted", created_at=_NOW + timedelta(2))

    freezer.move_to(_LONG_AGO)
    repository.save_pruned_progress(conn, set())

    assert _set_aside(conn) == []


def test_a_place_in_a_film_an_admin_deleted_after_an_earlier_eviction_is_not_set_aside(conn):
    _film(conn, "old")
    _watch(conn, "old")
    insert_audit_log(conn, media_item_id="old", action="evicted", created_at=_NOW + timedelta(1))

    _remove(conn, "old", "deleted")

    assert _set_aside(conn) == []


def test_a_film_played_again_before_the_scan_restores_its_place_keeps_the_newer_place(
    conn, freezer
):
    _film(conn, "old")
    _watch(conn, "old", position=1234.0)
    _remove(conn, "old", "evicted")
    freezer.move_to(_LONG_AGO)
    _film(conn, "new")
    save_progress(
        conn,
        username="aoife",
        rating_key="new",
        media_item_id="new",
        show_rating_key=None,
        position_s=300.0,
        duration_s=6000.0,
        played_s=300.0,
        now=_LONG_AGO,
    )

    repository.restore_progress(conn)

    assert _progress(conn) == {"new": 300.0}
    assert _set_aside(conn) == []
