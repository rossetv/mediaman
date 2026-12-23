"""The engine's media settings routes: gate, auth, deleting rules, libraries, roots, mappings
and the numbering review."""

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


def _profile(conn, **kw):
    return cs.add_profile(conn, rank=lambda _: 0, **{**PROFILE, **kw})


def test_every_route_is_absent_while_the_engine_is_off(
    app_factory, authed_client, conn, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    client = authed_client(app_factory(router, conn=conn), conn)
    assert client.delete("/api/engine/profiles/1").status_code == 404
    assert client.get("/api/engine/libraries").status_code == 404
    assert client.get("/api/engine/numbering-review").status_code == 404


def test_a_visitor_without_a_session_is_refused(app_factory, conn, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    client = TestClient(app_factory(router, conn=conn))
    assert client.get("/api/engine/libraries").status_code == 401


# --- deleting rules ---


def test_a_profile_a_library_or_a_title_uses_is_not_deleted(api, conn):
    for_library, for_title = _profile(conn), _profile(conn, name="Other")
    cs.set_library_settings(conn, "1", kind="tv", profile_id=for_library)
    store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW, profile_id=for_title)
    for pid in (for_library, for_title):
        resp = api.delete(f"/api/engine/profiles/{pid}")
        assert (resp.status_code, resp.json()["error"]) == (409, "in_use")
        assert cs.get_profile(conn, pid) is not None


def test_an_unused_profile_is_deleted(api, conn):
    pid = _profile(conn)
    assert api.delete(f"/api/engine/profiles/{pid}").status_code == 200
    assert cs.get_profile(conn, pid) is None
    assert api.delete(f"/api/engine/profiles/{pid}").status_code == 404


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


def test_deleting_rules_and_settling_a_file_are_rate_limited(api, conn):
    pid = _profile(conn)
    for _ in range(25):
        api.post("/api/engine/roots", json={"kind": "tv", "path": "nope"})
    assert api.delete(f"/api/engine/profiles/{pid}").status_code == 429
    assert cs.get_profile(conn, pid) is not None
    body = {"replace": True, "shown": ""}
    assert api.post("/api/engine/other-shows/1", json=body).status_code == 429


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
    store.add_episode(conn, series, 1, 2, title="Slack Tide")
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
    assert [r["taken_by"] for r in rows] == [None, "Slack Tide"]


def test_an_episode_noted_for_review_is_listed_and_can_be_settled(api, conn):
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    noted = store.add_episode(conn, series, 1, 1)
    conn.execute("UPDATE engine_episodes SET review_reason = ?", (store.CLAIMED,))
    conn.commit()
    listed = api.get("/api/engine/numbering-review").json()["episodes"]
    assert [r["episode_id"] for r in listed] == [noted]
    kept = {"shows": [{"series_id": series, "answers": [{"episode_id": noted}]}]}
    assert api.post("/api/engine/numbering-review/settle", json=kept).json()["settled"] == 1
    assert api.get("/api/engine/numbering-review").json()["episodes"] == []


# --- files of another show ---


@pytest.fixture
def others(conn):
    """The files of a show's first episodes, each another show's of the same name, or maybe."""
    series = store.add_series(conn, tmdb_id=1, title="Harbour Lights (2005)", now=NOW)
    found = []
    for n, how in enumerate(
        ("replace", "lacks", "length", "runs", "unsure", "double", "outside", "taken"), 1
    ):
        episode = store.add_episode(conn, series, 1, n, title=f"Part {n}")
        file = store.add_episode_file(conn, [episode], f"{n}.mkv", NOW)
        conn.execute(
            "UPDATE engine_episode_files SET other_show = ?, other_show_state = ? WHERE id = ?",
            (f"Harbour Lights (200{n})", how, file),
        )
        found.append(file)
    conn.commit()
    return found


def test_an_admin_sees_which_files_are_another_shows_and_what_is_done(api, others):
    rows = api.get("/api/engine/numbering-review").json()["others"]
    assert [r["file_id"] for r in rows] == others
    assert rows[0]["reason"] == (
        "This is Harbour Lights (2001), not Harbour Lights. Looking for the right one. It replaces"
        " this file once it is in."
    )
    assert [r["asks"] for r in rows] == [False] + [True] * 7
    # Each doubt is told apart.
    assert len({r["reason"] for r in rows}) == 8


def _answer(api, file, *, replace, kind="shows"):
    """The answer to the row of *file*, as the page sends it."""
    rows = api.get("/api/engine/numbering-review").json()["others"]
    shown = next((r["shown"] for r in rows if r["file_id"] == file), "")
    return api.post(f"/api/engine/other-{kind}/{file}", json={"replace": replace, "shown": shown})


def test_an_admin_settles_what_is_done_with_a_file_in_doubt(api, conn, others):
    _, lacks, length, *_ = others
    assert _answer(api, lacks, replace=True).status_code == 200
    assert _answer(api, length, replace=False).status_code == 200
    assert [store.get_episode_file(conn, f)["other_show_state"] for f in (lacks, length)] == [
        "asked",
        "kept",
    ]
    rows = api.get("/api/engine/numbering-review").json()["others"]
    assert [(r["file_id"], r["asks"]) for r in rows[:2]] == [(others[0], False), (lacks, False)]
    assert length not in {r["file_id"] for r in rows}
    assert _answer(api, length, replace=True).status_code == 404


def test_the_episodes_in_doubt_over_one_show_are_one_question_with_how_many_they_are(api, conn):
    series = store.add_series(conn, tmdb_id=1, title="Harbour Lights", now=NOW)
    for season, number in [(1, 1), (1, 2), (1, 3), (1, 5), (2, 1)]:
        episode = store.add_episode(conn, series, season, number)
        store.add_episode_file(
            conn, [episode], f"{season}-{number}.mkv", NOW, other_show="Harbour Lights (2024)",
            other_show_state="taken",
        )  # fmt: skip
    [row] = api.get("/api/engine/numbering-review").json()["others"]
    assert (row["episodes"], row["which"]) == (5, "Season 1: 1–3 and 5; Season 2: 1")
    assert "5 episodes may be from another show of the same name" in row["reason"]
    # The answer is for the very files that were shown.
    url = f"/api/engine/other-shows/{row['file_id']}"
    stale = api.post(url, json={"replace": True, "shown": "0123456789abcdef"})
    assert (stale.status_code, stale.json()["error"]) == (409, "changed")
    assert api.get("/api/engine/numbering-review").json()["others"] == [row]
    assert _answer(api, row["file_id"], replace=False).status_code == 200
    assert api.get("/api/engine/numbering-review").json()["others"] == []


def test_two_questions_of_one_show_each_say_why_and_are_one_title_to_check(api, conn):
    series = store.add_series(conn, tmdb_id=1, title="Harbour Lights", now=NOW)
    for n, how in enumerate(("taken", "taken", "lacks", "lacks"), 1):
        episode = store.add_episode(conn, series, 1, n)
        store.add_episode_file(
            conn, [episode], f"{n}.mkv", NOW, other_show="Harbour Lights (2024)",
            other_show_state=how,
        )  # fmt: skip
    plain, against = api.get("/api/engine/numbering-review").json()["others"]
    assert (plain["which"], against["which"]) == ("Season 1: 1–2", "Season 1: 3–4")
    assert "Keep also settles it for later episodes" in plain["reason"]
    assert against["reason"] == (
        "2 episodes are Harbour Lights (2024), not Harbour Lights. Harbour Lights (2024) has no"
        " files of them. Replace them all, or keep them?"
    )
    assert plain["title_id"] == against["title_id"] == series


def test_a_show_told_from_another_of_its_name_has_its_year_as_the_other_has(api, conn):
    series = store.add_series(conn, tmdb_id=1, title="Harbour Lights", now=NOW, year=2005)
    for season, numbers in ((1, (1,)), (2, (1, 2))):
        for number in numbers:
            episode = store.add_episode(conn, series, season, number)
            store.add_episode_file(
                conn, [episode], f"{season}-{number}.mkv", NOW, other_show="Harbour Lights (2024)",
                other_show_state="replace" if season == 2 else "lacks",
            )  # fmt: skip
    said = [r["reason"] for r in api.get("/api/engine/numbering-review").json()["others"]]
    assert any(
        s.startswith("These are Harbour Lights (2024), not Harbour Lights (2005).") for s in said
    )
    assert any(
        s.startswith("This is Harbour Lights (2024), not Harbour Lights (2005).") for s in said
    )


def test_what_is_replaced_still_says_what_is_known_of_it_and_what_keep_then_settles(api, conn):
    series = store.add_series(conn, tmdb_id=1, title="Harbour Lights", now=NOW)
    for n, how in enumerate(("taken", "taken", "lacks", "asked"), 1):
        episode = store.add_episode(conn, series, 1, n)
        store.add_episode_file(
            conn, [episode], f"{n}.mkv", NOW, other_show="Harbour Lights (2024)",
            other_show_state=how,
        )  # fmt: skip
    for row in api.get("/api/engine/numbering-review").json()["others"]:
        if row["asks"]:
            assert _answer(api, row["file_id"], replace=True).status_code == 200
    rows = api.get("/api/engine/numbering-review").json()["others"]
    looking = "Looking for the right one. It replaces this file once it is in."
    assert {r["which"] or f"{r['episode_number']}": r["reason"] for r in rows} == {
        "Season 1: 1–2": "2 episodes may be from another show of the same name, Harbour Lights"
        " (2024). Looking for the right ones. Each replaces its file once it is in. Keep also"
        " settles it for later episodes.",
        "3": "This is Harbour Lights (2024), not Harbour Lights. Harbour Lights (2024) has no file"
        f" of this episode. {looking}",
        # One a person had replaced before what was known of it was kept.
        "4": looking,
    }


@pytest.mark.parametrize(
    ("year", "how", "may"),
    [
        (2005, "lacks", True),
        # A file taken in doubt waits for spare room.
        (2005, "taken", False),
        # Where no year tells the two shows apart, every copy's name is in doubt.
        (2024, "lacks", False),
        (None, "lacks", False),
    ],
)
def test_a_question_says_titles_may_be_removed_only_where_they_may(api, conn, year, how, may):
    series = store.add_series(conn, tmdb_id=1, title="Harbour Lights", now=NOW, year=year)
    episode = store.add_episode(conn, series, 1, 1)
    store.add_episode_file(
        conn, [episode], "1.mkv", NOW, other_show="Harbour Lights (2024)", other_show_state=how
    )
    [row] = api.get("/api/engine/numbering-review").json()["others"]
    assert row["asks"]
    assert ("Titles may be removed to make room for the new copy." in row["reason"]) is may


def test_an_admin_sees_a_film_that_may_be_another_and_says_what_is_done(api, conn):
    film = store.add_movie(conn, tmdb_id=2, title="Lantern", now=NOW, year=2019)
    file = store.add_movie_file(
        conn, film, "a.mkv", NOW, other_show="Lantern (2019, 92 minutes)", other_show_state="taken"
    )
    [row] = api.get("/api/engine/numbering-review").json()["others"]
    assert (row["file_id"], row["film"], row["series_title"]) == (file, True, "Lantern (2019)")
    assert row["asks"] and "another film of the same name" in row["reason"]
    # No title ever goes for a film's copy.
    assert "removed" not in row["reason"]

    assert _answer(api, file, replace=True).status_code == 404
    said = _answer(api, file, replace=True, kind="films").json()
    [row] = api.get("/api/engine/numbering-review").json()["others"]
    assert not row["asks"] and "Looking for the right one" in row["reason"]
    # The page is told the same as a read would say.
    assert (said["others"], said["looked_for"]) == ([row], True)
    assert _answer(api, file, replace=False, kind="films").status_code == 200
    assert api.get("/api/engine/numbering-review").json()["others"] == []


def test_adding_an_empty_root_folder_does_not_mark_it(api, tmp_path):
    folder = tmp_path / "tv"
    folder.mkdir()

    resp = api.post("/api/engine/roots", json={"kind": "tv", "path": str(folder)})

    assert resp.status_code == 201
    assert not (folder / ".mediaman-root").exists()
