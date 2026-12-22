"""Who may bring back a season mediaman removed: anyone for one it evicted, an admin for one an
admin deleted by hand."""

from __future__ import annotations

import pytest

from mediaman.web.repository.season_requests import ShowIds, season_refusals, season_standing
from tests.helpers.factories import insert_admin_user, insert_audit_log, insert_settings
from tests.unit.web.watch.test_title_seasons import _fill, _page, _sonarr_season, _view

SHOW = ShowIds(77, 5500, ("Glass Coast",))


def _removal(conn, season, *, media_item_id="502", action="deleted", actor=None, at="2026-01-01"):
    audit = insert_audit_log(
        conn, media_item_id=media_item_id, action=action, actor=actor, created_at=at
    )
    conn.execute(
        "INSERT INTO deleted_media (audit_id, media_type, tvdb_id, season_number, title)"
        " VALUES (?, 'tv_season', 5500, ?, 'Glass Coast')",
        (audit, season),
    )
    conn.commit()
    return audit


def _intent(conn, media_item_id):
    conn.execute(
        "INSERT INTO delete_intents (media_item_id, target_kind, target_id, started_at)"
        " VALUES (?, 'season', 'x', '2026-01-01')",
        (media_item_id,),
    )
    conn.commit()


def _sorted(conn):
    return season_refusals(conn, SHOW, {1, 2, 3}), season_standing(conn, SHOW, {1, 2, 3})[1]


def test_an_evicted_season_is_not_refused_to_anyone(conn):
    _removal(conn, 1, action="evicted")

    assert _sorted(conn) == ({}, {1})


def test_a_season_an_admin_deleted_by_hand_stays_refused(conn):
    _removal(conn, 2, actor="boss")

    assert _sorted(conn) == ({2: "removed"}, set())


def test_an_old_scheduled_deletion_counts_as_automatic(conn):
    _removal(conn, 3)

    assert _sorted(conn) == ({}, {3})


def test_an_admin_deletion_confirmed_later_with_no_actor_is_still_by_hand(conn):
    _intent(conn, "502")
    _removal(conn, 2)

    assert _sorted(conn) == ({2: "removed"}, set())


def test_the_latest_removal_decides_which_it_was(conn):
    _removal(conn, 1, actor="boss", media_item_id="a")
    _removal(conn, 1, action="evicted", media_item_id="b")
    _removal(conn, 2, action="evicted", media_item_id="c")
    _removal(conn, 2, actor="boss", media_item_id="d")

    assert _sorted(conn) == ({2: "removed"}, {1})


def test_an_evicted_season_downloaded_again_since_is_no_longer_evicted(conn):
    _removal(conn, 1, action="evicted")
    insert_audit_log(conn, media_item_id="tvdb:5500:s1", action="downloaded")
    conn.commit()

    assert _sorted(conn) == ({}, set())


@pytest.fixture
def people(conn):
    insert_admin_user(conn, username="amy", role="viewer")
    insert_settings(conn, plex_libraries='["1"]')
    return conn


def test_a_viewer_is_offered_an_evicted_season_though_the_last_scan_lists_it(people):
    _removal(people, 2, action="evicted")
    people.execute(
        "INSERT INTO media_items (id, title, media_type, show_title, season_number, tvdb_id,"
        " plex_library_id, unlisted, plex_rating_key, added_at, file_path, file_size_bytes)"
        " VALUES ('p2', 'Glass Coast', 'season', 'Glass Coast', 2, 5500, 1, 0, 'k2',"
        " '2020-01-01', '/x', 1)"
    )
    people.commit()

    found = _fill(people, _page(1, 2), _view(_sonarr_season(1, files=8), _sonarr_season(2)))

    assert found[2] == ("not_asked", False, True, None)


def test_a_show_whose_every_season_was_evicted_reads_download_again(people):
    _removal(people, 1, action="evicted")
    _removal(people, 2, action="evicted")
    page = _page(1, 2)

    _fill(people, page, _view(_sonarr_season(1), _sonarr_season(2)))

    assert page["download_again"] is True


def test_a_show_with_a_season_still_held_or_deleted_by_hand_is_not_download_again(people):
    _removal(people, 1, action="evicted")
    held = _page(1, 2, held=(2,))
    _fill(people, held, _view(_sonarr_season(1), _sonarr_season(2, files=8)))
    _removal(people, 2, actor="boss", media_item_id="x")
    byhand = _page(1, 2)
    _fill(people, byhand, _view(_sonarr_season(1), _sonarr_season(2)))

    assert (held["download_again"], byhand["download_again"]) == (False, False)


def test_a_show_sonarr_does_not_track_is_never_download_again(people):
    _removal(people, 1, action="evicted")
    page = _page(1)

    _fill(people, page, _view())

    assert page["download_again"] is False
