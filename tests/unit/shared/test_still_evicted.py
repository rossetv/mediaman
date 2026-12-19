"""still_evicted: a title mediaman evicted counts as evicted until something later removes it."""

from __future__ import annotations

from mediaman.shared.evicted import still_evicted


def _removal(
    conn, action, item, *, movie=True, tmdb=None, tvdb=None, season=None, at="2026-01-01T00:00:00Z"
):
    audit_id = conn.execute(
        "INSERT INTO audit_log (media_item_id, action, created_at) VALUES (?, ?, ?)",
        (item, action, at),
    ).lastrowid
    conn.execute(
        "INSERT INTO deleted_media (audit_id, media_type, tmdb_id, tvdb_id, season_number, title)"
        " VALUES (?, ?, ?, ?, ?, 'Title')",
        (audit_id, "movie" if movie else "tv_season", tmdb, tvdb, season),
    )
    conn.commit()


def test_a_title_evicted_and_not_removed_since_is_still_evicted(conn):
    _removal(conn, "evicted", "plex:1", tmdb=42)

    assert still_evicted(conn, movie=True, tmdb_id=42) is True


def test_a_title_an_admin_deleted_after_its_eviction_is_no_longer_evicted(conn):
    _removal(conn, "evicted", "plex:1", tmdb=42)
    _removal(conn, "deleted", "plex:1", tmdb=42)

    assert still_evicted(conn, movie=True, tmdb_id=42) is False


def test_a_show_deleted_under_another_item_but_the_same_tvdb_id_is_no_longer_evicted(conn):
    _removal(conn, "evicted", "plex:1", movie=False, tmdb=7, tvdb=99, season=1)
    _removal(conn, "deleted", "plex:2", movie=False, tvdb=99, season=1)

    assert still_evicted(conn, movie=False, tmdb_id=7, season_number=1) is False


def test_a_title_never_evicted_is_not_evicted(conn):
    assert still_evicted(conn, movie=True, tmdb_id=42) is False


def test_only_the_season_that_was_evicted_counts(conn):
    _removal(conn, "evicted", "plex:1", movie=False, tmdb=7, tvdb=99, season=2)

    assert still_evicted(conn, movie=False, tmdb_id=7, season_number=2) is True
    assert still_evicted(conn, movie=False, tmdb_id=7, season_number=1) is False


def test_deleting_another_season_leaves_an_evicted_season_evicted(conn):
    _removal(conn, "evicted", "plex:1", movie=False, tmdb=7, tvdb=99, season=2)
    _removal(conn, "deleted", "plex:3", movie=False, tmdb=7, tvdb=99, season=1)

    assert still_evicted(conn, movie=False, tmdb_id=7, season_number=2) is True
