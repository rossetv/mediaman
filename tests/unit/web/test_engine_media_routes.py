"""The engine's media settings routes: gate, auth, profiles, libraries, roots, mappings,
numbering review and naming."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain.engine import config_store as cs
from mediaman.domain.engine.library import store
from mediaman.web.routes.settings import router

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
    return authed_client(app_factory(router, conn=conn), conn, with_reauth=True)


@pytest.fixture
def api_no_reauth(app_factory, authed_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    return authed_client(app_factory(router, conn=conn), conn, with_reauth=False)


def _profile(api, **kw):
    resp = api.post("/api/engine/profiles", json={**PROFILE, **kw})
    assert resp.status_code == 201, resp.text
    return resp.json()["profile"]


def test_every_route_is_absent_while_the_engine_is_off(
    app_factory, authed_client, conn, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    client = authed_client(app_factory(router, conn=conn), conn)
    assert client.get("/api/engine/profiles").status_code == 404
    assert client.post("/api/engine/profiles", json=PROFILE).status_code == 404
    assert client.get("/api/engine/naming").status_code == 404
    assert client.get("/api/engine/numbering-review").status_code == 404


def test_a_visitor_without_a_session_is_refused(app_factory, conn, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    client = TestClient(app_factory(router, conn=conn))
    assert client.get("/api/engine/profiles").status_code == 401


# --- profiles ---


def test_a_profile_is_added_listed_and_changed(api):
    created = _profile(api, refused_terms=["cam"], dolby_vision_allowed=False)
    assert created["dolby_vision_allowed"] is False
    assert created["refused_terms"] == ["cam"]
    assert _profile(api, name="Other")["dolby_vision_allowed"] is True

    resp = api.put(f"/api/engine/profiles/{created['id']}", json={"upgrades_allowed": False})
    assert resp.json()["profile"]["upgrades_allowed"] is False
    assert resp.json()["profile"]["refused_terms"] == ["cam"]

    listed = api.get("/api/engine/profiles").json()
    assert [p["name"] for p in listed["profiles"]] == ["HD", "Other"]
    assert "WEBDL-1080p" in listed["qualities"]["tv"]
    assert "Unknown" not in listed["qualities"]["tv"]
    ranks = listed["quality_ranks"]["tv"]
    assert ranks["WEBRip-1080p"] == ranks["WEBDL-1080p"] < ranks["Bluray-1080p"]


def test_a_size_limit_can_be_cleared_with_null(api):
    created = _profile(api, min_mb_per_min=2.0)
    resp = api.put(f"/api/engine/profiles/{created['id']}", json={"min_mb_per_min": None})
    assert resp.json()["profile"]["min_mb_per_min"] is None


@pytest.mark.parametrize(
    "bounds",
    [
        {"min_quality": "Bluray-1080p", "max_quality": "HDTV-720p"},
        {"min_quality": "Unknown"},
        {"cutoff_quality": "Made-Up"},
        {"max_quality": "Raw-HD"},
    ],
)
def test_a_profile_with_bad_bounds_is_refused(api, bounds):
    resp = api.post("/api/engine/profiles", json={**PROFILE, **bounds})
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_profile"
    assert api.get("/api/engine/profiles").json()["profiles"] == []


def test_a_movie_quality_is_checked_against_the_movie_ladder(api):
    resp = api.post(
        "/api/engine/profiles",
        json={**PROFILE, "kind": "movie", "min_quality": "CAM", "cutoff_quality": "DVD"},
    )
    assert resp.status_code == 201
    resp = api.post(
        "/api/engine/profiles", json={**PROFILE, "name": "TV CAM", "min_quality": "CAM"}
    )
    assert resp.status_code == 400


def test_changing_a_profile_checks_the_bounds_as_they_will_stand(api):
    created = _profile(api)
    resp = api.put(f"/api/engine/profiles/{created['id']}", json={"max_quality": "SDTV"})
    assert resp.status_code == 400


def test_a_second_profile_with_a_name_is_refused(api):
    _profile(api)
    resp = api.post("/api/engine/profiles", json=PROFILE)
    assert resp.status_code == 409
    assert resp.json()["error"] == "name_taken"


def test_a_missing_profile_is_a_404(api):
    assert api.put("/api/engine/profiles/9", json={"name": "x"}).status_code == 404
    assert api.delete("/api/engine/profiles/9").status_code == 404


def test_a_profile_a_library_uses_is_not_deleted(api, conn):
    pid = _profile(api)["id"]
    assert (
        api.put("/api/engine/libraries/1", json={"kind": "tv", "profile_id": pid}).status_code
        == 200
    )
    resp = api.delete(f"/api/engine/profiles/{pid}")
    assert resp.status_code == 409
    assert resp.json()["error"] == "in_use"
    assert cs.get_profile(conn, pid) is not None


def test_a_profile_a_title_uses_is_not_deleted(api, conn):
    pid = _profile(api)["id"]
    store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW, profile_id=pid)
    assert api.delete(f"/api/engine/profiles/{pid}").status_code == 409


def test_a_profile_in_use_keeps_its_kind_but_may_change_otherwise(api, conn):
    pid = _profile(api)["id"]
    api.put("/api/engine/libraries/1", json={"kind": "tv", "profile_id": pid})

    resp = api.put(f"/api/engine/profiles/{pid}", json={"kind": "movie"})

    assert resp.status_code == 409
    assert resp.json()["error"] == "in_use"
    assert cs.get_profile(conn, pid)["kind"] == "tv"
    assert (
        api.put(f"/api/engine/profiles/{pid}", json={"kind": "tv", "name": "HD2"}).status_code
        == 200
    )


def test_a_profile_nothing_uses_may_change_its_kind(api):
    pid = _profile(api)["id"]
    resp = api.put(
        f"/api/engine/profiles/{pid}",
        json={"kind": "movie", "min_quality": "DVD", "cutoff_quality": "DVD", "max_quality": "DVD"},
    )
    assert resp.status_code == 200
    assert resp.json()["profile"]["kind"] == "movie"


def test_an_unused_profile_is_deleted(api, conn):
    pid = _profile(api)["id"]
    assert api.delete(f"/api/engine/profiles/{pid}").status_code == 200
    assert cs.get_profile(conn, pid) is None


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


def test_a_root_folder_a_library_uses_is_not_removed(api, tmp_path):
    root = api.post("/api/engine/roots", json={"kind": "tv", "path": str(tmp_path)}).json()["root"]
    api.put("/api/engine/libraries/2", json={"kind": "tv", "root_folder_id": root["id"]})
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


def test_libraries_join_plex_with_the_saved_settings(api, tmp_path):
    root = api.post("/api/engine/roots", json={"kind": "tv", "path": str(tmp_path)}).json()["root"]
    pid = _profile(api)["id"]
    body = {
        "kind": "anime", "profile_id": pid, "root_folder_id": root["id"],
        "series_type_default": "anime", "monitor_new": "future",
    }  # fmt: skip
    resp = api.put("/api/engine/libraries/2", json=body)
    assert resp.status_code == 200
    with _plex(
        [
            {"id": "1", "type": "movie", "title": "Films"},
            {"id": "2", "type": "show", "title": "Shows"},
        ]
    ):
        data = api.get("/api/engine/libraries").json()
    assert data["plex_available"] is True
    films, shows = data["libraries"]
    assert films["settings"] is None and films["suggested_kind"] == "movie"
    assert shows["title"] == "Shows" and shows["settings"] == body


def test_libraries_still_list_saved_settings_when_plex_is_out_of_reach(api):
    api.put("/api/engine/libraries/7", json={"kind": "movie"})
    with patch("mediaman.web.routes.settings.engine_media.build_plex_from_db", return_value=None):
        data = api.get("/api/engine/libraries").json()
    assert data["plex_available"] is False
    assert [(lib["plex_library_id"], lib["title"]) for lib in data["libraries"]] == [("7", None)]


def test_a_library_refuses_a_profile_or_root_of_the_wrong_kind(api, tmp_path):
    tv_profile = _profile(api)["id"]
    movie_root = api.post(
        "/api/engine/roots", json={"kind": "movie", "path": str(tmp_path)}
    ).json()["root"]["id"]
    for body, error in [
        ({"kind": "movie", "profile_id": tv_profile}, "wrong_profile"),
        ({"kind": "tv", "root_folder_id": movie_root}, "wrong_root"),
        ({"kind": "tv", "profile_id": 99}, "no_profile"),
        ({"kind": "tv", "root_folder_id": 99}, "no_root"),
    ]:
        resp = api.put("/api/engine/libraries/3", json=body)
        assert resp.status_code == 400 and resp.json()["error"] == error


# --- path mappings ---


def test_a_path_mapping_is_added_listed_and_removed(api, conn):
    client_id = cs.add_client(
        conn, "k" * 64, kind="nzbget", name="Downloader", url="http://dl:6789"
    )
    body = {"client_id": client_id, "remote_prefix": "/downloads", "local_prefix": "/data/dl"}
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
    assert api.get("/api/engine/path-mappings").json()["mappings"] == []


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


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/api/engine/profiles", PROFILE),
        ("put", "/api/engine/profiles/1", {"name": "Other"}),
        ("delete", "/api/engine/profiles/1", None),
        ("put", "/api/engine/libraries/lib1", {"kind": "tv"}),
        ("post", "/api/engine/numbering-review/1/accept", None),
        ("post", "/api/engine/other-shows/1", {"replace": True}),
    ],
)
def test_profile_library_and_numbering_writes_are_rate_limited(api, method, path, body):
    for _ in range(25):
        api.post("/api/engine/roots", json={"kind": "tv", "path": "nope"})
    resp = api.request(method.upper(), path, json=body)
    assert resp.status_code == 429


# --- numbering review ---


@pytest.fixture
def flagged(conn):
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    first = store.add_episode(conn, series, 1, 1)
    second = store.add_episode(conn, series, 1, 2)
    conn.execute(
        "UPDATE engine_episodes SET numbering_review = 1, review_reason = 'The source lists it"
        " as S02E01' WHERE id = ?",
        (first,),
    )
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE id = ?", (second,))
    conn.commit()
    return first, second


def test_the_review_lists_flagged_episodes_with_their_series_and_reason(api, flagged):
    first, second = flagged
    rows = api.get("/api/engine/numbering-review").json()["episodes"]
    assert [r["episode_id"] for r in rows] == [first, second]
    assert rows[0]["series_title"] == "Example Show"
    assert (rows[0]["season_number"], rows[0]["episode_number"]) == (1, 1)
    assert rows[0]["reason"] == "The source lists it as S02E01"
    assert rows[1]["reason"]


def test_keeping_a_show_settles_each_episode_that_can_stay(api, flagged, conn):
    first, second = flagged
    series = store.get_episode(conn, first)["series_id"]
    set_aside = store.add_episode(conn, series, 1, 3)
    store.add_episode(conn, series, 1, 3)
    conn.execute(
        "UPDATE engine_episodes SET numbering_review = 1, gone_from_source_at = ? WHERE id = ?",
        (NOW, set_aside),
    )
    conn.commit()
    unseen = store.add_episode(conn, series, 1, 4)
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE id = ?", (unseen,))
    conn.commit()
    url = f"/api/engine/numbering-review/series/{series}/keep"
    got = api.post(url, json={"episode_ids": [first, second, set_aside]}).json()
    assert (got["kept"], got["left"]) == ([first, second], 1)
    left = api.get("/api/engine/numbering-review").json()["episodes"]
    assert [r["episode_id"] for r in left] == [set_aside, unseen]


def test_accepting_an_episode_clears_it_from_the_review(api, flagged, conn):
    first, second = flagged
    assert api.post(f"/api/engine/numbering-review/{first}/accept").status_code == 200
    assert [
        r["episode_id"] for r in api.get("/api/engine/numbering-review").json()["episodes"]
    ] == [second]
    assert api.post(f"/api/engine/numbering-review/{first}/accept").status_code == 404


def test_accepting_with_a_number_moves_the_episode(api, flagged, conn):
    first, _ = flagged
    resp = api.post(
        f"/api/engine/numbering-review/{first}/accept",
        json={"season_number": 2, "episode_number": 1},
    )
    assert resp.status_code == 200
    row = store.get_episode(conn, first)
    assert (row["season_number"], row["episode_number"]) == (2, 1)


def test_accepting_onto_a_number_another_episode_holds_is_refused(api, flagged, conn):
    first, second = flagged
    resp = api.post(
        f"/api/engine/numbering-review/{first}/accept",
        json={"season_number": 1, "episode_number": 2},
    )
    assert resp.status_code == 409
    assert store.get_episode(conn, first)["numbering_review"] == 1


def test_accepting_with_only_one_number_is_refused(api, flagged):
    resp = api.post(f"/api/engine/numbering-review/{flagged[0]}/accept", json={"season_number": 2})
    assert resp.status_code == 422


# --- naming ---


def test_the_naming_formats_come_with_an_example(api):
    data = api.get("/api/engine/naming").json()
    assert data["episode"]["example"] == (
        "Example Show/Season 1/Example Show - S01E02 - Pilot WEBDL-1080p.mkv"
    )
    assert data["movie"]["example"] == "Example Movie (2001)/Example Movie 2001.mkv"
    assert "{Series Title}" in data["episode"]["format"]


def test_a_null_for_a_field_that_needs_a_value_leaves_it_as_it_is(api):
    created = _profile(api)
    resp = api.put(f"/api/engine/profiles/{created['id']}", json={"name": None, "kind": None})
    assert resp.status_code == 200
    assert resp.json()["profile"]["name"] == "HD"


def test_an_episode_noted_for_review_is_listed_and_can_be_settled(api, conn):
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    noted = store.add_episode(conn, series, 1, 1)
    conn.execute("UPDATE engine_episodes SET review_reason = ?", (store.CLAIMED,))
    conn.commit()
    listed = api.get("/api/engine/numbering-review").json()["episodes"]
    assert [r["episode_id"] for r in listed] == [noted]
    assert api.post(f"/api/engine/numbering-review/{noted}/accept").status_code == 200
    assert api.get("/api/engine/numbering-review").json()["episodes"] == []


# --- files of another show ---


@pytest.fixture
def others(conn):
    """The files of a show's first episodes, all another show's of the same name, or maybe."""
    series = store.add_series(conn, tmdb_id=1, title="Harbour Lights (2005)", now=NOW)
    found = []
    for n, how in enumerate(
        ("replace", "lacks", "length", "runs", "unsure", "double", "outside"), 1
    ):
        episode = store.add_episode(conn, series, 1, n, title=f"Part {n}")
        file = store.add_episode_file(conn, [episode], f"{n}.mkv", NOW)
        conn.execute(
            "UPDATE engine_episode_files SET other_show = 'Harbour Lights (2024)',"
            " other_show_state = ? WHERE id = ?",
            (how, file),
        )
        found.append(file)
    conn.commit()
    return found


def test_an_admin_sees_which_files_are_another_shows_and_what_is_done(api, others):
    rows = api.get("/api/engine/numbering-review").json()["others"]
    assert [r["file_id"] for r in rows] == others
    assert rows[0]["reason"] == (
        "This is Harbour Lights (2024), not Harbour Lights. Looking for the right one."
    )
    assert [r["asks"] for r in rows] == [False] + [True] * 6
    # Each doubt is told apart.
    assert len({r["reason"] for r in rows}) == 7


def test_an_admin_settles_what_is_done_with_a_file_in_doubt(api, conn, others):
    _, lacks, length, *_ = others
    assert api.post(f"/api/engine/other-shows/{lacks}", json={"replace": True}).status_code == 200
    assert api.post(f"/api/engine/other-shows/{length}", json={"replace": False}).status_code == 200
    assert [store.get_episode_file(conn, f)["other_show_state"] for f in (lacks, length)] == [
        "asked",
        "kept",
    ]
    rows = api.get("/api/engine/numbering-review").json()["others"]
    assert [(r["file_id"], r["asks"]) for r in rows[:2]] == [(others[0], False), (lacks, False)]
    assert length not in {r["file_id"] for r in rows}
    assert api.post(f"/api/engine/other-shows/{length}", json={"replace": True}).status_code == 404
