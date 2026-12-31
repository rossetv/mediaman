"""The engine's media settings routes: gate, auth, deleting rules, libraries, roots
and mappings."""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain.engine import config_store as cs
from mediaman.domain.engine import nzbget_right
from mediaman.domain.engine.library import presence, store
from mediaman.web.routes.settings import router
from tests.helpers.factories import insert_media_item

NOW = "2026-01-01T12:00:00+00:00"
PROFILE = {
    "name": "HD", "kind": "tv", "min_quality": "HDTV-720p", "cutoff_quality": "WEBDL-1080p",
    "max_quality": "Bluray-1080p",
}  # fmt: skip


@pytest.fixture(autouse=True)
def _no_profiles_yet(conn):
    """Without the two a new database starts with: these tests are of what is added."""
    conn.execute("DELETE FROM engine_quality_profiles")
    conn.commit()


@pytest.fixture
def api(app_factory, authed_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(nzbget_right, "look", lambda *_args, **_how: None)
    return authed_client(app_factory(router, conn=conn), conn, with_reauth=True)


@pytest.fixture
def api_no_reauth(app_factory, authed_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    return authed_client(app_factory(router, conn=conn), conn, with_reauth=False)


def _profile(conn, **kw):
    return cs.add_profile(conn, rank=lambda _: 0, **{**PROFILE, **kw})


def test_every_route_is_absent_while_the_engine_is_off(
    app_factory, authed_client, conn, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    client = authed_client(app_factory(router, conn=conn), conn)
    assert client.get("/api/engine/roots").status_code == 404
    assert client.get("/api/engine/libraries").status_code == 404


def test_a_visitor_without_a_session_is_refused(app_factory, conn, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    client = TestClient(app_factory(router, conn=conn))
    assert client.get("/api/engine/libraries").status_code == 401


# --- roots ---


def test_a_root_folder_is_added_listed_and_removed(api, tmp_path):
    resp = api.post("/api/engine/roots", json={"kind": "tv", "path": str(tmp_path)})
    assert resp.status_code == 201
    root = resp.json()["root"]
    assert root["path"] == str(tmp_path) and root["exists"] is True
    assert [r["id"] for r in api.get("/api/engine/roots").json()["roots"]] == [root["id"]]
    assert api.delete(f"/api/engine/roots/{root['id']}").status_code == 200
    assert api.get("/api/engine/roots").json()["roots"] == []


def test_a_root_folder_must_be_an_absolute_existing_folder(api, tmp_path):
    a_file = tmp_path / "file.txt"
    a_file.write_text("x")
    for path, error in [
        ("relative/tv", "not_absolute"),
        (str(tmp_path / "missing"), "not_a_folder"),
        (str(a_file), "not_a_folder"),
    ]:
        resp = api.post("/api/engine/roots", json={"kind": "tv", "path": path})
        assert resp.status_code == 400 and resp.json()["error"] == error
    assert api.get("/api/engine/roots").json()["roots"] == []


def test_a_root_folder_inside_another_is_refused(api, tmp_path):
    (tmp_path / "sub").mkdir()
    api.post("/api/engine/roots", json={"kind": "tv", "path": str(tmp_path)})
    resp = api.post("/api/engine/roots", json={"kind": "tv", "path": str(tmp_path / "sub")})
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_root"


def test_a_root_folder_a_library_uses_is_not_removed(api, conn, tmp_path):
    root = api.post("/api/engine/roots", json={"kind": "tv", "path": str(tmp_path)}).json()["root"]
    cs.set_library_settings(conn, "2", kind="tv", root_folder_id=root["id"])
    resp = api.delete(f"/api/engine/roots/{root['id']}")
    assert resp.status_code == 409 and resp.json()["error"] == "in_use"
    assert api.delete("/api/engine/roots/99").status_code == 404


# --- libraries ---


def _plex(libraries):
    client = MagicMock()
    client.get_libraries.return_value = libraries
    return patch(
        "mediaman.web.routes.settings.engine_media.build_plex_from_db", return_value=client
    )


def test_libraries_join_plex_with_the_saved_settings_and_what_to_offer(api, conn, tmp_path):
    (tmp_path / "films").mkdir()
    (tmp_path / "shows").mkdir()
    root = store.add_root_folder(conn, "tv", str(tmp_path / "shows"), NOW)
    saved = {
        "kind": "anime", "profile_id": _profile(conn), "root_folder_id": root,
        "series_type_default": "anime", "monitor_new": "future",
    }  # fmt: skip
    cs.set_library_settings(conn, "2", **saved)
    with _plex(
        [
            {"id": "1", "type": "movie", "title": "Films", "folders": [str(tmp_path / "films")]},
            {"id": "2", "type": "show", "title": "Shows"},
            {"id": "3", "type": "artist", "title": "Music"},
        ]
    ):
        data = api.get("/api/engine/libraries").json()
    assert data["plex_available"] is True
    films, shows = data["libraries"]
    assert films["settings"] is None and films["suggested_kind"] == "movie"
    assert (films["guess_kind"], films["guess_path"]) == ("movie", str(tmp_path / "films"))
    assert shows["title"] == "Shows" and shows["settings"] == saved
    assert shows["guess_path"] is None


def test_libraries_still_list_saved_settings_when_plex_is_out_of_reach(api, conn):
    cs.set_library_settings(conn, "7", kind="movie")
    with patch("mediaman.web.routes.settings.engine_media.build_plex_from_db", return_value=None):
        data = api.get("/api/engine/libraries").json()
    assert data["plex_available"] is False
    assert [(lib["plex_library_id"], lib["title"]) for lib in data["libraries"]] == [("7", None)]


def test_each_library_is_told_with_its_own_titles_and_the_largest_first(api, conn):
    for item_id, library, size, more in (
        ("m1", 1, 5, {"title": "Small Film"}),
        ("m2", 1, 9, {"title": "Large Film"}),
        ("d1", 4, 7, {"title": "Documentary"}),
        ("s1", 2, 4, {"media_type": "tv_season", "show_rating_key": "900", "season_number": 1}),
        ("s2", 2, 4, {"media_type": "tv_season", "show_rating_key": "900", "season_number": 2}),
    ):
        insert_media_item(
            conn, id=item_id, plex_library_id=library, plex_rating_key=f"1{item_id[1]}{library}",
            file_size_bytes=size, **more,
        )  # fmt: skip
    with _plex(
        [
            {"id": "1", "type": "movie", "title": "Films"},
            {"id": "2", "type": "show", "title": "TV"},
            {"id": "3", "type": "movie", "title": "Empty"},
            {"id": "4", "type": "movie", "title": "Documentaries"},
        ]
    ):
        data = api.get("/api/engine/libraries").json()

    assert [(lib["titles"], lib["size_bytes"], lib["posters"]) for lib in data["libraries"]] == [
        (2, 14, ["/api/poster/121?w=300", "/api/poster/111?w=300"]),
        (1, 8, ["/api/poster/900?w=300"]),
        (0, 0, []),
        (1, 7, ["/api/poster/114?w=300"]),
    ]


# --- path mappings ---


def test_a_path_mapping_is_added_listed_and_removed(api, conn, tmp_path):
    client_id = cs.add_client(
        conn, "k" * 64, kind="nzbget", name="Downloader", url="http://dl:6789"
    )
    body = {"client_id": client_id, "remote_prefix": "/downloads", "local_prefix": str(tmp_path)}
    mapping = api.post("/api/engine/path-mappings", json=body).json()["mapping"]
    assert mapping["remote_prefix"] == "/downloads"
    assert len(api.get("/api/engine/path-mappings").json()["mappings"]) == 1
    assert api.delete(f"/api/engine/path-mappings/{mapping['id']}").status_code == 200
    assert api.get("/api/engine/path-mappings").json()["mappings"] == []
    assert api.delete(f"/api/engine/path-mappings/{mapping['id']}").status_code == 404


def test_a_path_mapping_needs_a_real_client_and_a_local_absolute_path(api, conn):
    body = {"client_id": 9, "remote_prefix": "/downloads", "local_prefix": "/data/dl"}
    assert api.post("/api/engine/path-mappings", json=body).status_code == 404
    client_id = cs.add_client(
        conn, "k" * 64, kind="nzbget", name="Downloader", url="http://dl:6789"
    )
    body = {"client_id": client_id, "remote_prefix": "/downloads", "local_prefix": "data/dl"}
    assert api.post("/api/engine/path-mappings", json=body).status_code == 400
    body["local_prefix"] = "/no/such/folder"
    assert api.post("/api/engine/path-mappings", json=body).json()["error"] == "not_a_folder"
    assert api.get("/api/engine/path-mappings").json()["mappings"] == []


def _map_to(api, conn, local):
    client_id = cs.add_client(
        conn, "k" * 64, kind="nzbget", name="Downloader", url="http://dl:6789"
    )
    body = {"client_id": client_id, "remote_prefix": "/downloads", "local_prefix": str(local)}
    return api.post("/api/engine/path-mappings", json=body)


def _incoming(media):
    return media / ".mediaman-incoming" / "mm-movies"


def test_the_folder_nzbget_will_download_into_is_made_like_the_one_above(api, conn, tmp_path):
    media = tmp_path / "films"
    media.mkdir()
    media.chmod(0o775)
    resp = _map_to(api, conn, _incoming(media))
    assert resp.status_code == 201
    assert "note" not in resp.json()
    for made in (media / ".mediaman-incoming", _incoming(media)):
        assert made.stat().st_mode & 0o777 == 0o775
        assert made.stat().st_gid == media.stat().st_gid


def test_nzbget_is_looked_at_as_soon_as_a_folder_is_told(api, conn, tmp_path, monkeypatch):
    looks = []
    monkeypatch.setattr(nzbget_right, "look", lambda _key, *, asked=False: looks.append(asked))

    assert _map_to(api, conn, tmp_path / "nowhere").status_code == 400
    assert looks == []

    assert _map_to(api, conn, tmp_path).status_code == 201
    assert looks == [True]


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write anywhere")
def test_where_mediaman_cannot_make_the_folder_the_name_is_taken_with_a_line(api, conn, tmp_path):
    media = tmp_path / "films"
    media.mkdir()
    media.chmod(0o555)
    try:
        resp = _map_to(api, conn, _incoming(media))
    finally:
        media.chmod(0o755)
    assert resp.status_code == 201
    assert "first download" in resp.json()["note"]
    assert len(cs.list_path_mappings(conn)) == 1
    assert list(media.iterdir()) == []


@pytest.mark.parametrize("typed", ["wrong/.mediaman-incoming/mm-movies", "films/mm-movies"])
def test_a_folder_missing_more_than_mediamans_own_part_is_refused(api, conn, tmp_path, typed):
    media = tmp_path / "media"
    (media / "films").mkdir(parents=True)
    resp = _map_to(api, conn, media / typed)
    assert resp.json()["error"] == "not_a_folder"
    assert list(media.rglob("*")) == [media / "films"]


def test_nothing_is_made_in_a_library_folder_whose_disk_is_away(api, conn, tmp_path):
    media = tmp_path / "films"
    media.mkdir()
    store.add_root_folder(conn, "movie", str(media), NOW)
    presence.note_seen(conn, lambda _: False)
    resp = _map_to(api, conn, _incoming(media))
    assert resp.json()["error"] == "not_a_folder"
    assert list(media.iterdir()) == []


def test_a_link_out_of_the_media_folder_is_not_followed_to_make_folders(api, conn, tmp_path):
    media, elsewhere = tmp_path / "films", tmp_path / "elsewhere"
    media.mkdir()
    elsewhere.mkdir()
    (media / ".mediaman-incoming").symlink_to(elsewhere)
    resp = _map_to(api, conn, _incoming(media))
    assert resp.json()["error"] == "not_a_folder"
    assert list(elsewhere.iterdir()) == []


def test_a_path_mapping_is_added_and_removed_only_after_a_recent_password_check(
    api_no_reauth, conn
):
    client_id = cs.add_client(
        conn, "k" * 64, kind="nzbget", name="Downloader", url="http://dl:6789"
    )
    body = {"client_id": client_id, "remote_prefix": "/downloads", "local_prefix": "/data/dl"}
    mapping_id = cs.add_path_mapping(conn, client_id, "/old", "/data/old")

    added = api_no_reauth.post("/api/engine/path-mappings", json=body)
    removed = api_no_reauth.delete(f"/api/engine/path-mappings/{mapping_id}")

    for resp in (added, removed):
        assert resp.status_code == 403
        assert resp.json()["error"] == "reauth_required"
    assert [m["id"] for m in cs.list_path_mappings(conn)] == [mapping_id]


def test_root_folder_writes_are_rate_limited(api, tmp_path):
    codes = [
        api.post("/api/engine/roots", json={"kind": "tv", "path": "nope"}).status_code
        for _ in range(25)
    ]
    assert codes[0] == 400 and codes[-1] == 429
    assert api.delete("/api/engine/roots/1").status_code == 429


def test_adding_an_empty_root_folder_marks_it(api, tmp_path):
    folder = tmp_path / "tv"
    folder.mkdir()

    resp = api.post("/api/engine/roots", json={"kind": "tv", "path": str(folder)})

    assert resp.status_code == 201
    assert (folder / ".mediaman-root").is_file()


def test_a_root_folder_added_is_put_on_a_disk(api, conn, tmp_path):
    resp = api.post("/api/engine/roots", json={"kind": "tv", "path": str(tmp_path)})

    assert resp.status_code == 201, resp.text
    [row] = conn.execute("SELECT disk_id FROM engine_root_folders").fetchall()
    assert row["disk_id"] is not None
