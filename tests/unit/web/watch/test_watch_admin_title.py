"""What an admin is told of a title on its page: its size, dates and keeps, what the engine holds of
it, and what a download of it would take."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, Overrides, Release, TitleKey
from mediaman.domain.engine.library import store
from mediaman.domain.engine.search import space
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.library import catalog
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import title_admin
from tests.helpers.factories import (
    insert_admin_user,
    insert_kept_show,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)
from tests.helpers.fake_engine import FakeEngine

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
    client = TestClient(app_factory(title_admin.router, conn=conn))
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


@pytest.mark.parametrize("ref", ["movie-900", "rec-1", "movie-x", "show-100"])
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


def test_a_kept_movie_says_so_and_can_be_deleted(admin, library):
    later = (datetime.now(UTC) + timedelta(days=20)).isoformat()
    insert_scheduled_action(library, media_item_id="100", action="snoozed", execute_at=later)

    body = _facts(admin, "movie-100")

    assert body["keep"]["state"] == "kept"
    assert body["actions"]["delete"]["id"] == "100"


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
    title_facts = title_admin.lib.title_facts

    def then_kept(*args, **kwargs):
        found = title_facts(*args, **kwargs)
        with sqlite3.connect(db_path) as other:
            other.execute(
                "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, token_used) "
                "VALUES ('100', 'protected_forever', '2026-11-24T12:00:00+00:00', 0)"
            )
        return found

    monkeypatch.setattr(title_admin.lib, "title_facts", then_kept)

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
    assert body["actions"]["delete"]["show_rk"] == "500"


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


def test_a_show_whose_latest_season_arrived_today_stays_at_least_a_day_too(admin, library):
    def arrived_today(season: str) -> str:
        library.execute(
            "UPDATE media_items SET added_at = '2020-01-01' WHERE media_type != 'movie'"
        )
        library.execute(
            "UPDATE media_items SET added_at = ? WHERE id = ?",
            ((datetime.now(UTC) - timedelta(hours=2)).isoformat(), season),
        )
        library.commit()
        return _facts(admin, "show-500")["cleanup"]["label"]

    assert [arrived_today("502"), arrived_today("501")] == ["Stays at least a day", "Reclaimable"]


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


def test_the_later_of_plexs_date_and_the_saved_progress_is_the_last_watched(admin, library):
    library.execute("UPDATE media_items SET last_watched_at = '2026-11-30T20:00:00+00:00'")
    _progress(library, "admin", 2460, "2026-11-21T20:00:00+00:00")

    older = _facts(admin, "movie-100")
    library.execute("UPDATE watch_progress SET updated_at = '2026-12-02T20:00:00+00:00'")
    library.commit()
    newer = _facts(admin, "movie-100")

    assert (older["last_watched"], newer["last_watched"]) == (
        "2026-11-30T20:00:00+00:00",
        "2026-12-02T20:00:00+00:00",
    )


def _set_aside(conn, username, position_s, updated_at, *, tmdb_id=77, watched=0):
    conn.execute(
        "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s,"
        " duration_s, watched, updated_at, file_path, pruned_at, tmdb_id) VALUES"
        " (?, 'old', 'old-100', ?, 6720, ?, ?, '/f', '2026-12-11T03:00:00+00:00', ?)",
        (username, position_s, watched, updated_at, tmdb_id),
    )
    conn.commit()


def test_a_returned_film_s_last_watch_counts_the_place_set_aside(admin, library):
    library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '100'")
    _set_aside(library, "admin", 2460, "2026-11-21T20:00:00+00:00")

    body = _facts(admin, "movie-100")

    assert body["last_watched"] == "2026-11-21T20:00:00+00:00"


def test_a_returned_film_s_last_watch_counts_another_viewer_s_place_set_aside(admin, library):
    library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '100'")
    library.commit()
    insert_admin_user(library, username="bob", role="viewer")
    _set_aside(library, "bob", 2460, "2026-11-21T20:00:00+00:00")

    body = _facts(admin, "movie-100")

    assert body["last_watched"] == "2026-11-21T20:00:00+00:00"


def test_a_watch_after_the_place_was_set_aside_is_the_last_one_of_a_returned_film(admin, library):
    library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '100'")
    library.commit()
    insert_admin_user(library, username="bob", role="viewer")
    _set_aside(library, "bob", 2460, "2026-11-21T20:00:00+00:00")
    _progress(library, "admin", 600, "2026-12-12T20:00:00+00:00")

    body = _facts(admin, "movie-100")

    assert body["last_watched"] == "2026-12-12T20:00:00+00:00"


def test_a_place_set_aside_for_another_film_is_not_a_returned_film_s_last_watch(admin, library):
    library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '100'")
    _set_aside(library, "admin", 2460, "2026-11-21T20:00:00+00:00", tmdb_id=78)

    assert _facts(admin, "movie-100")["last_watched"] is None


NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = date(2026, 2, 1)
SHOW = TitleKey("tv", 601)


@pytest.fixture
def engine(library, monkeypatch):
    """Season 1 of Glass Coast here, season 2 in the library alone, and season 3, not here, two
    of whose three episodes are out."""
    fake = FakeEngine(now=NOW)
    fake.know_show(
        601, "Glass Coast", tvdb_id=9601, seasons={1: [PAST], 3: [PAST, PAST, date(2999, 1, 1)]}
    )
    fake.add_title(SHOW)
    fake.offer(
        Release(SHOW, "a", 1, "Example Index", "Glass.Coast.S01", "WEBDL-1080p", 9, 1,
                (EpisodeRef(1, 1),))
    )  # fmt: skip
    fake.run_searches()
    fake.finish(next(i.ref for i in fake.queue() if i.release_name))
    monkeypatch.setattr(current, "_published", [fake])
    library.execute("UPDATE media_items SET tmdb_id = 601 WHERE show_rating_key = '500'")
    library.execute(
        "INSERT INTO engine_quality_profiles (id, name, kind, min_quality, cutoff_quality,"
        " max_quality, upgrades_allowed) VALUES"
        " (41, 'Shows HD', 'tv', 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p', 1),"
        " (42, 'Shows small', 'tv', 'HDTV-720p', 'WEBDL-720p', 'WEBDL-1080p', 0),"
        " (43, 'Films HD', 'movie', 'HDTV-720p', 'Bluray-1080p', 'Bluray-1080p', 1)"
    )
    for library_id, kind, profile_id in (("1", "tv", 41), ("7", "movie", 43)):
        root = store.add_root_folder(library, kind, f"/library/{kind}", NOW.isoformat())
        library.execute(
            "INSERT INTO engine_library_settings (plex_library_id, kind, profile_id,"
            " root_folder_id) VALUES (?, ?, ?, ?)",
            (library_id, kind, profile_id, root),
        )
    library.execute("DELETE FROM engine_quality_profiles WHERE id < 41")
    library.commit()
    return fake


def test_the_card_lists_every_season_the_library_or_the_engine_has(admin, library, engine):
    insert_scheduled_action(library, media_item_id="501", action="protected_forever", token="t-501")

    told = _facts(admin, "show-500")["engine"]

    assert [(s["number"], s["wanted"], s["id"], s["bytes"]) for s in told["seasons"]] == [
        (1, True, "501", GIB),
        (2, False, "502", GIB),
        (3, True, None, None),
    ]
    keeps = [s["keep"] for s in told["seasons"]]
    assert keeps[1:] == [None, None]
    assert {"action", "execute_at", "kept_at"} <= keeps[0].keys()
    assert (keeps[0]["action"], keeps[0]["label"]) == ("protected_forever", "Kept forever")
    assert told["files"] == 1


def _highest(told):
    return [rules["max_quality"] for rules in told["engine"]["quality"]]


def test_every_title_says_its_quality_before_it_is_asked_for_too(admin, library, engine):
    film = _facts(admin, "tmdb-movie-88")
    assert (_highest(film), film["engine"]["quality_page"]) == (["Bluray-1080p"], None)
    assert _highest(_facts(admin, "tmdb-tv-70")) == ["Bluray-1080p"]
    # Only its asking settles whether a show goes with the anime.
    library.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, profile_id, root_folder_id)"
        " SELECT '8', 'anime', 42, root_folder_id FROM engine_library_settings WHERE kind = 'tv'"
    )
    library.commit()
    genres = {"genres": ["Animation"], "tmdb_seasons": []}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(catalog, "held_details", lambda *_a: genres)
        told = _facts(admin, "tmdb-tv-70")
    assert _highest(told) == ["Bluray-1080p", "WEBDL-1080p"]


def test_the_card_says_the_quality_a_title_gets_and_where_it_is_set(admin, library, engine):
    told = _facts(admin, "show-500")
    assert told["engine"]["quality"] == [
        {"min_quality": "HDTV-720p", "cutoff_quality": "WEBDL-1080p",
         "max_quality": "Bluray-1080p", "upgrades_allowed": True}
    ]  # fmt: skip
    assert told["engine"]["quality_page"] == "settings/libraries/title-tv-601"
    assert told["engine"]["own_quality"] is False

    engine.set_overrides(TitleKey("tv", 601), Overrides(quality_profile_id=42))
    told = _facts(admin, "show-500")
    assert (_highest(told), told["engine"]["own_quality"]) == (["WEBDL-1080p"], True)

    engine.set_overrides(TitleKey("tv", 601), Overrides())
    library.execute("UPDATE engine_library_settings SET profile_id = NULL")
    library.commit()
    told = _facts(admin, "show-500")
    assert (_highest(told), told["engine"]["quality_page"]) == (
        [],
        "settings/libraries/title-tv-601",
    )


@pytest.mark.parametrize(
    ("overrides", "own"),
    [
        # Its library's own rules by name, or what they say already, change nothing.
        (Overrides(quality_profile_id=41), False),
        (Overrides(dolby_vision_allowed=True), False),
        (Overrides(dolby_vision_allowed=False), True),
        (Overrides(refused_terms=("dubbed",)), True),
    ],
)
def test_a_quality_is_the_titles_own_where_it_differs_from_its_librarys(
    admin, library, engine, overrides, own
):
    library.execute("UPDATE engine_quality_profiles SET dolby_vision_allowed = 1")
    library.commit()
    engine.set_overrides(TitleKey("tv", 601), overrides)

    told = _facts(admin, "show-500")

    assert (_highest(told), told["engine"]["own_quality"]) == (["Bluray-1080p"], own)


def test_seasons_of_a_show_whose_title_is_this_shows_key_are_not_offered(admin, library, engine):
    insert_media_item(
        library, id="777", plex_rating_key="777", title="Season 1", show_title="500",
        media_type="tv_season", season_number=9, show_rating_key=None,
    )  # fmt: skip

    assert "777" not in [s["id"] for s in _facts(admin, "show-500")["engine"]["seasons"]]


def test_a_copy_that_came_since_the_library_was_read_gives_its_size_everywhere(
    admin, library, engine
):
    film = TitleKey("movie", 88)
    engine.know_movie(88, "The Glasshouse", year=2024)
    engine.add_title(film)
    engine.offer(Release(film, "f", 1, "Example Index", "Glasshouse", "WEBDL-1080p", 2 * GIB, 1))
    engine.run_searches()
    engine.finish(next(i.ref for i in engine.queue() if i.release_name == "Glasshouse"))
    folder = engine.title_for("movie", tmdb_id=88).folder
    before = (NOW - timedelta(hours=1)).isoformat()
    for item, path in (("100", f"{folder}/old.mkv"), ("501", "/library/tv/Glass Coast/Season 01")):
        library.execute(
            "UPDATE media_items SET last_scanned_at = ?, file_path = ? WHERE id = ?",
            (before, path, item),
        )
    library.execute("UPDATE media_items SET tmdb_id = 88 WHERE id = '100'")
    library.commit()

    assert _facts(admin, "movie-100")["size_bytes"] == 2 * GIB
    show = _facts(admin, "show-500")
    assert [s["bytes"] for s in show["engine"]["seasons"]] == [9, GIB, None]
    assert show["size_bytes"] == 9 + GIB
    # A delete is held to the size that was shown, which it reads for itself.
    sizes = library.execute("SELECT id, file_size_bytes FROM media_items ORDER BY id").fetchall()
    assert dict(map(tuple, sizes)) | {"100": 2 * GIB, "501": 9} == dict(map(tuple, sizes))

    # Read from Plex since, the library's own size holds.
    library.execute("UPDATE media_items SET file_size_bytes = 7, last_scanned_at = '2999-01-01'")
    library.commit()
    assert _facts(admin, "movie-100")["size_bytes"] == 7


def test_a_title_on_its_way_has_a_card_with_nothing_of_the_library(admin, engine):
    body = _facts(admin, "tmdb-tv-601")

    assert (body["size"], body["keep"], body["actions"]) == (None, None, {})
    assert [(s["number"], s["id"]) for s in body["engine"]["seasons"]] == [(1, None), (3, None)]


@pytest.mark.parametrize("why", ["off", "starting"])
def test_without_the_engine_a_library_title_still_has_its_facts(
    admin, library, engine, monkeypatch, why
):
    if why == "off":
        monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    else:
        monkeypatch.setattr(current, "_published", [None])

    body = _facts(admin, "show-500")

    assert (body["engine"], body["size_bytes"]) == (None, 2 * GIB)
    outside = admin.get("/api/watch/admin/title/tmdb-tv-601").status_code
    assert outside == (404 if why == "off" else 200)


def test_a_library_title_the_engine_does_not_track_can_still_be_deleted(admin, engine):
    body = _facts(admin, "movie-100")

    assert body["actions"]["delete"]["id"] == "100"
    assert (body["engine"]["files"], body["engine"]["seasons"]) == (0, [])


@pytest.fixture
def held(monkeypatch):
    """What TMDB answered before of each title; it is asked nothing."""
    answers: dict[tuple[str, int], dict] = {}
    monkeypatch.setattr(catalog, "held_details", lambda kind, tmdb_id: answers.get((kind, tmdb_id)))
    free = {"/library/tv": 400 * GIB, "/library/movie": 90 * GIB}
    monkeypatch.setattr(space, "room_in", lambda _conn, root: free.get(root))
    return answers


def _size(client, ref, seasons=""):
    resp = client.get(f"/api/watch/admin/title/{ref}/size", params={"seasons": seasons})
    assert resp.status_code == 200
    return tuple(resp.json()[k] for k in ("low", "high", "spare"))


MB = 1024 * 1024


def test_a_film_usually_takes_its_rules_quality_for_its_running_time(admin, library, engine, held):
    held[("movie", 88)] = {"runtime_min": 100}

    assert _size(admin, "tmdb-movie-88") == (100 * 40 * MB, 100 * 125 * MB, 70 * GIB)
    library.execute("UPDATE engine_quality_profiles SET max_mb_per_min = 60 WHERE id = 43")
    library.commit()
    assert _size(admin, "tmdb-movie-88") == (100 * 40 * MB, 100 * 60 * MB, 70 * GIB)


@pytest.mark.parametrize(
    ("free", "mode", "reclaimable", "told"),
    [
        (25, "on", 60, (5, True)),
        (18, "on", 60, (0, True)),
        # Nothing goes while eviction is off, or where there is too little to go.
        (5, "off", 60, (5, False)),
        (25, "on", 2, (5, False)),
        (90, "on", 60, (70, False)),
    ],
)
def test_what_is_kept_free_is_never_offered_as_room(
    admin, library, engine, held, monkeypatch, free, mode, reclaimable, told
):
    held[("movie", 88)] = {"runtime_min": 100}
    library.execute("UPDATE settings SET value = ? WHERE key = 'eviction_mode'", (mode,))
    library.commit()
    disk = LibraryDisk("/library/movie", ("7",), ("/library/movie",), 900 * GIB, 0, True)
    figures = SimpleNamespace(reclaimable_bytes=reclaimable * GIB)
    monkeypatch.setattr(space, "room_in", lambda *_a: free * GIB)
    monkeypatch.setattr(title_admin, "library_disks", lambda _conn: [disk])
    monkeypatch.setattr(title_admin, "reclaimable_by_disk", lambda *_a, **_k: [figures])

    size = admin.get("/api/watch/admin/title/tmdb-movie-88/size").json()

    assert (size["spare"], size["evicts"]) == (told[0] * GIB, told[1])


@pytest.mark.parametrize("tracked", [True, False])
def test_room_on_another_disk_of_the_library_is_the_films_to_go_to(
    admin, library, engine, held, monkeypatch, tmp_path, tracked
):
    held[("movie", 88)] = {"runtime_min": 100}
    engine.know_movie(88, "The Glasshouse", year=2024)
    if tracked:
        engine.add_title(TitleKey("movie", 88))
    roots = {}
    for name in ("Media", "Garage"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "kept").touch()
        disk = library.execute(
            "INSERT INTO engine_disks (name, path, shared, added_at) VALUES (?, ?, 1, ?)",
            (name, str(folder), NOW.isoformat()),
        ).lastrowid
        roots[name] = store.add_root_folder(library, "movie", str(folder), NOW.isoformat())
        library.execute(
            "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = '7' WHERE id = ?",
            (disk, roots[name]),
        )
    if tracked:
        store.add_movie(
            library, tmdb_id=88, title="The Glasshouse", now=NOW.isoformat(),
            plex_library_id="7", root_folder_id=roots["Media"], path="The Glasshouse",
        )  # fmt: skip
    library.execute(
        "UPDATE engine_library_settings SET root_folder_id = ? WHERE plex_library_id = '7'",
        (roots["Media"],),
    )
    library.commit()
    monkeypatch.setattr(
        space.Rooms, "into", lambda _rooms, root, *_: 0 if root.endswith("Media") else 90 * GIB
    )

    size = admin.get("/api/watch/admin/title/tmdb-movie-88/size").json()

    assert size["evicts"] is False
    assert size["spare"] == 90 * GIB


def test_seasons_take_what_is_out_and_not_here(admin, engine, held):
    held[("tv", 601)] = {"runtime_min": 50, "tmdb_seasons": []}

    # Of season 1 nothing is missing, and of season 3 one episode is yet to air.
    assert _size(admin, "show-500", "1,3") == (2 * 50 * 25 * MB, 2 * 50 * 75 * MB, 380 * GIB)
    assert _size(admin, "show-500", "1") == (None, None, 380 * GIB)


def test_a_show_not_tracked_goes_by_the_seasons_tmdb_lists(admin, engine, held):
    held[("tv", 70)] = {
        "runtime_min": 30,
        "genres": [],
        "tmdb_seasons": [
            {"number": 1, "episode_count": 4, "air_date": "2020-01-01"},
            {"number": 2, "episode_count": 8, "air_date": "2999-01-01"},
        ],
    }

    assert _size(admin, "tmdb-tv-70") == (4 * 30 * 25 * MB, 4 * 30 * 75 * MB, 380 * GIB)


def test_no_size_is_made_up_without_a_running_time(admin, engine, held):
    held[("movie", 88)] = {"runtime_min": None}

    assert _size(admin, "tmdb-movie-88") == (None, None, 70 * GIB)
    assert _size(admin, "tmdb-movie-89") == (None, None, 70 * GIB)


def test_the_size_answers_an_admin_alone_and_only_for_seasons(app_factory, library, admin, engine):
    url = "/api/watch/admin/title/show-500/size"

    assert admin.get(url, params={"seasons": "1;2"}).status_code == 400
    assert _client(app_factory, library, "viewer").get(url).status_code == 403
