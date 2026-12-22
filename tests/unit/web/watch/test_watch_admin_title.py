"""A library title's size, dates, deletion and keeps, for admins only."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import catalog_api
from tests.helpers.factories import (
    insert_admin_user,
    insert_kept_show,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)

GIB = 1024**3


@pytest.fixture
def library(conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    insert_settings(conn, plex_libraries='["1"]', eviction_mode="on")
    insert_media_item(
        conn, id="100", plex_rating_key="100", title="The Glasshouse", file_size_bytes=4 * GIB
    )
    for season, key in ((1, "501"), (2, "502")):
        insert_media_item(
            conn,
            id=key,
            plex_rating_key=key,
            title=f"Season {season}",
            show_title="Glass Coast",
            media_type="tv_season",
            season_number=season,
            show_rating_key="500",
            file_size_bytes=GIB,
        )
    insert_media_item(conn, id="900", plex_rating_key="900", title="Hidden", plex_library_id=9)
    return conn


def _client(app_factory, conn, role):
    insert_admin_user(conn, username=role, role=role)
    client = TestClient(app_factory(catalog_api.router, conn=conn))
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, role))
    return client


@pytest.fixture
def admin(app_factory, library):
    return _client(app_factory, library, "admin")


def _facts(client, ref):
    resp = client.get(f"/api/watch/admin/title/{ref}")
    assert resp.status_code == 200
    return resp.json()


def test_a_viewer_is_refused(app_factory, library):
    viewer = _client(app_factory, library, "viewer")

    resp = viewer.get("/api/watch/admin/title/movie-100")

    assert resp.status_code == 403
    assert "size" not in resp.text


@pytest.mark.parametrize("ref", ["movie-900", "tmdb-movie-12", "rec-1", "movie-x", "show-100"])
def test_a_title_not_in_the_scanned_libraries_or_not_a_library_ref_is_404(admin, ref):
    assert admin.get(f"/api/watch/admin/title/{ref}").status_code == 404


def test_a_movie_not_kept_can_be_deleted_and_says_nothing_of_leaving(admin, library):
    insert_scheduled_action(library, media_item_id="100")

    body = _facts(admin, "movie-100")

    assert body["size_bytes"] == 4 * GIB
    assert body["size"].startswith("4")
    assert (body["deletion"], body["deletions"]) == (None, [])
    assert body["keep"]["state"] == "none"
    assert body["actions"]["delete"] == {"kind": "movie", "id": "100", "title": "The Glasshouse"}
    assert body["actions"]["keep_wrapper"]["id"] == "100"


def test_a_kept_movie_offers_no_delete(admin, library):
    later = (datetime.now(UTC) + timedelta(days=20)).isoformat()
    insert_scheduled_action(library, media_item_id="100", action="snoozed", execute_at=later)

    body = _facts(admin, "movie-100")

    assert body["keep"]["state"] == "kept"
    assert body["actions"]["delete"] is None


def test_the_keep_control_is_given_the_keep_as_read_to_send_it_back(admin, library):
    later = (datetime.now(UTC) + timedelta(days=20)).isoformat()
    made = datetime(2026, 11, 1, tzinfo=UTC).isoformat()
    assert _facts(admin, "movie-100")["actions"]["keep_wrapper"]["keep"] is None

    insert_scheduled_action(library, media_item_id="100", action="snoozed", execute_at=later)
    library.execute("UPDATE scheduled_actions SET snoozed_at = ?", (made,))
    library.commit()

    keep = _facts(admin, "movie-100")["actions"]["keep_wrapper"]["keep"]
    assert keep == {"action": "snoozed", "execute_at": later, "kept_at": made}


def test_a_keep_made_as_the_title_is_read_is_not_taken_for_the_one_shown(
    admin, db_path, monkeypatch
):
    title_facts = catalog_api.lib.title_facts

    def then_kept(*args, **kwargs):
        found = title_facts(*args, **kwargs)
        with sqlite3.connect(db_path) as other:
            other.execute(
                "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, token_used) "
                "VALUES ('100', 'protected_forever', '2026-11-24T12:00:00+00:00', 0)"
            )
        return found

    monkeypatch.setattr(catalog_api.lib, "title_facts", then_kept)

    body = _facts(admin, "movie-100")

    assert body["keep"]["state"] == "none"
    assert body["actions"]["keep_wrapper"]["keep"] is None


def test_a_show_sums_its_seasons_and_deletes_through_the_season_picker(admin):
    body = _facts(admin, "show-500")

    assert body["size_bytes"] == 2 * GIB
    assert body["deletion"] is None
    assert body["actions"]["delete"] == {
        "kind": "seasons",
        "show_rk": "500",
        "title": "Glass Coast",
    }
    assert body["actions"]["keep_wrapper"]["is_tv"] is True
    assert body["actions"]["keep_wrapper"]["seasons"] == 2
    assert body["actions"]["keep_wrapper"]["has_keeps"] is False


def test_a_show_kept_as_a_whole_reads_show_kept(admin, library):
    insert_kept_show(
        library, show_rating_key="500", show_title="Glass Coast", action="protected_forever"
    )

    body = _facts(admin, "show-500")

    assert body["keep"]["state"] == "show_kept"
    assert body["actions"]["keep_wrapper"]["has_keeps"] is True
    assert body["actions"]["delete"] is None


def test_a_show_with_some_seasons_kept_is_not_kept(admin, library):
    insert_scheduled_action(library, media_item_id="501", action="protected_forever", token="t-501")

    body = _facts(admin, "show-500")

    assert body["keep"] == {"state": "none", "label": "1 of 2 seasons kept"}
    assert body["actions"]["keep_wrapper"]["has_keeps"] is True
    assert body["actions"]["delete"] is not None


def test_a_show_says_no_season_leaves_on_a_date(admin, library):
    now = datetime.now(UTC)
    for key, days in (("501", 9), ("502", 4)):
        insert_scheduled_action(
            library,
            media_item_id=key,
            execute_at=(now + timedelta(days=days)).isoformat(),
            token=f"t-{key}",
        )

    body = _facts(admin, "show-500")

    assert (body["deletion"], body["deletions"]) == (None, [])


def _evict_film(conn, key: str, tmdb_id: int) -> None:
    audit_id = log_audit(conn, key, "evicted", "for:Quiet Engines", space_bytes=14 * GIB)
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie",
        tmdb_id=tmdb_id,
        tvdb_id=None,
        season_number=None,
        title="The Lantern Keepers",
    )
    conn.commit()


def test_a_movie_not_kept_is_reclaimable_only_when_its_disk_needs_room(admin):
    assert _facts(admin, "movie-100")["cleanup"] == {
        "label": "Reclaimable",
        "sub": "only if its disk needs room",
    }


def _no_copy(conn, key: str, reason: str = "none_found", *, days_ago: int = 1) -> None:
    conn.execute(
        "INSERT INTO copy_checks (media_item_id, checked_at, found, reason) VALUES (?, ?, 0, ?)",
        (key, (datetime.now(UTC) - timedelta(days=days_ago)).isoformat(), reason),
    )
    conn.commit()


def test_a_movie_with_no_copy_to_download_again_is_not_evicted(admin, library):
    _no_copy(library, "100")

    assert _facts(admin, "movie-100")["cleanup"] == {
        "label": "Not evicted",
        "sub": "no copy to download again",
    }


def test_a_movie_with_no_copy_is_reclaimable_once_any_title_may_be_evicted(admin, library):
    _no_copy(library, "100")
    insert_settings(library, evict_only_recoverable="false")

    assert _facts(admin, "movie-100")["cleanup"]["label"] == "Reclaimable"


def test_a_copy_check_older_than_a_week_no_longer_holds_the_movie(admin, library):
    _no_copy(library, "100", days_ago=8)

    assert _facts(admin, "movie-100")["cleanup"]["label"] == "Reclaimable"


def test_an_earlier_season_with_no_copy_leaves_the_show_reclaimable(admin, library):
    _no_copy(library, "501")

    assert _facts(admin, "show-500")["cleanup"]["label"] == "Reclaimable"


def test_a_show_whose_latest_season_has_no_copy_is_not_evicted(admin, library):
    # Every earlier season stays with the latest one, as the evictor keeps them.
    _no_copy(library, "502", "not_in_arr")

    assert _facts(admin, "show-500")["cleanup"] == {
        "label": "Not evicted",
        "sub": "no copy to download again",
    }


@pytest.mark.parametrize(
    ("in_the_way", "why"),
    [
        ("eviction off", "eviction is off"),
        ("downloads off", "downloads are switched off"),
        ("not moved in", "the library isn\u2019t brought in yet"),
        ("shared", "another title uses its file"),
    ],
)
def test_a_movie_eviction_could_not_take_is_not_called_reclaimable(
    admin, library, monkeypatch, in_the_way, why
):
    if in_the_way == "eviction off":
        library.execute("UPDATE settings SET value = 'off' WHERE key = 'eviction_mode'")
    elif in_the_way == "downloads off":
        monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    elif in_the_way == "not moved in":
        insert_settings(library, radarr_url="http://radarr", radarr_api_key="k")
    else:
        _track(library, "100", "900")
    library.commit()

    assert _facts(admin, "movie-100")["cleanup"] == {"label": "Not evicted", "sub": why}


def _track(conn, *keys: str) -> None:
    """One file, tracked by each of the items *keys*."""
    conn.execute(
        'UPDATE media_items SET tracked_files = \'[{"path": "/films/a.mkv"}]\''
        f" WHERE id IN ({','.join('?' * len(keys))})",
        keys,
    )


@pytest.mark.parametrize(("season", "label"), [("502", "Not evicted"), ("501", "Reclaimable")])
def test_a_show_is_held_by_a_shared_file_of_its_latest_season_alone(admin, library, season, label):
    _track(library, season, "900")
    library.commit()

    assert _facts(admin, "show-500")["cleanup"]["label"] == label


def test_a_kept_movie_is_never_evicted(admin, library):
    insert_scheduled_action(library, media_item_id="100", action="protected_forever")

    assert _facts(admin, "movie-100")["cleanup"]["label"] == "Never evicted"


def test_a_movie_that_arrived_today_stays_at_least_a_day(admin, library):
    library.execute(
        "UPDATE media_items SET added_at = ?, tmdb_id = 12 WHERE id = '100'",
        ((datetime.now(UTC) - timedelta(hours=2)).isoformat(),),
    )
    library.commit()

    assert _facts(admin, "movie-100")["cleanup"] == {
        "label": "Stays at least a day",
        "sub": "arrived today",
    }

    _evict_film(library, "old-100", 12)
    library.execute(
        "UPDATE media_items SET added_at = ? WHERE id = '100'",
        ((datetime.now(UTC) - timedelta(minutes=5)).isoformat(),),
    )
    library.commit()

    assert _facts(admin, "movie-100")["cleanup"]["sub"] == "downloaded again today"


def test_an_evicted_film_says_its_size_then_and_when_it_was_evicted(admin, library):
    _evict_film(library, "201", 77)
    library.execute(
        "INSERT INTO watch_progress (username, rating_key, media_item_id, position_s,"
        " duration_s, watched, updated_at) VALUES ('admin', '201', '201', 2460, 6720, 0,"
        " '2026-11-21T20:00:00+00:00')"
    )
    library.commit()

    body = _facts(admin, "tmdb-movie-77")

    assert (body["size_bytes"], body["last_watched"]) == (14 * GIB, "2026-11-21T20:00:00+00:00")
    assert (body["last_watched_by_you"], body["last_watched_place"]) == (True, 2460)
    assert body["evicted"]["at"]
    assert (body["cleanup"], body["actions"]["delete"], body["actions"]["keep_wrapper"]) == (
        None,
        None,
        None,
    )


def _progress(conn, username, position_s, updated_at):
    conn.execute(
        "INSERT INTO watch_progress (username, rating_key, media_item_id, position_s,"
        " duration_s, watched, updated_at) VALUES (?, '100', '100', ?, 6720, 0, ?)",
        (username, position_s, updated_at),
    )
    conn.commit()


def test_a_film_watched_in_a_plex_app_says_when_plex_saw_it(admin, library):
    library.execute("UPDATE media_items SET last_watched_at = '2026-11-30T20:00:00+00:00'")
    library.commit()

    body = _facts(admin, "movie-100")

    assert body["last_watched"] == "2026-11-30T20:00:00+00:00"
    assert body["last_watched_by_you"] is False


def test_the_later_of_plexs_date_and_the_saved_progress_is_the_last_watched(admin, library):
    library.execute("UPDATE media_items SET last_watched_at = '2026-11-30T20:00:00+00:00'")
    _progress(library, "admin", 2460, "2026-11-21T20:00:00+00:00")

    older = _facts(admin, "movie-100")
    library.execute("UPDATE watch_progress SET updated_at = '2026-12-02T20:00:00+00:00'")
    library.commit()
    newer = _facts(admin, "movie-100")

    # Plex's later date is nobody's in particular: neither "by you" nor a place goes with it.
    assert (older["last_watched"], older["last_watched_by_you"], older["last_watched_place"]) == (
        "2026-11-30T20:00:00+00:00",
        False,
        None,
    )
    assert (newer["last_watched"], newer["last_watched_by_you"], newer["last_watched_place"]) == (
        "2026-12-02T20:00:00+00:00",
        True,
        2460,
    )


def _set_aside(conn, username, position_s, updated_at, *, tmdb_id=77, watched=0):
    conn.execute(
        "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s,"
        " duration_s, watched, updated_at, file_path, pruned_at, tmdb_id) VALUES"
        " (?, 'old', 'old-100', ?, 6720, ?, ?, '/f', '2026-12-11T03:00:00+00:00', ?)",
        (username, position_s, watched, updated_at, tmdb_id),
    )
    conn.commit()


def test_a_returned_film_says_who_last_watched_it_and_how_far_from_the_place_set_aside(
    admin, library
):
    library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '100'")
    _set_aside(library, "admin", 2460, "2026-11-21T20:00:00+00:00")

    body = _facts(admin, "movie-100")

    assert body["last_watched"] == "2026-11-21T20:00:00+00:00"
    assert (body["last_watched_by_you"], body["last_watched_place"]) == (True, 2460)


def test_a_returned_film_names_another_viewer_who_left_a_place_without_giving_theirs(
    admin, library
):
    library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '100'")
    library.commit()
    insert_admin_user(library, username="bob", role="viewer")
    _set_aside(library, "bob", 2460, "2026-11-21T20:00:00+00:00")

    body = _facts(admin, "movie-100")

    assert body["last_watched"] == "2026-11-21T20:00:00+00:00"
    assert (body["last_watched_by_you"], body["last_watched_place"]) == (False, None)


def test_a_watch_after_the_place_was_set_aside_is_the_last_one_of_a_returned_film(admin, library):
    library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '100'")
    library.commit()
    insert_admin_user(library, username="bob", role="viewer")
    _set_aside(library, "bob", 2460, "2026-11-21T20:00:00+00:00")
    _progress(library, "admin", 600, "2026-12-12T20:00:00+00:00")

    body = _facts(admin, "movie-100")

    assert body["last_watched"] == "2026-12-12T20:00:00+00:00"
    assert (body["last_watched_by_you"], body["last_watched_place"]) == (True, 600)


def test_a_place_set_aside_for_another_film_is_not_a_returned_film_s_last_watch(admin, library):
    library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '100'")
    _set_aside(library, "admin", 2460, "2026-11-21T20:00:00+00:00", tmdb_id=78)

    assert _facts(admin, "movie-100")["last_watched"] is None
