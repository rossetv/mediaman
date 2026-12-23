"""The engine's media settings routes: gate, auth, deleting rules, libraries, roots, mappings
and the numbering review."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain.engine import config_store as cs
from mediaman.domain.engine import current
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.mover import Mover
from mediaman.domain.engine.importing.transfer import Failed, Failure, transfer
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.web.routes.settings import engine_media, router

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


REVIEW = "/api/engine/numbering-review"


def _answer(api, file, *, replace, kind="shows"):
    """The answer to the row of *file*, as the page sends it."""
    rows = api.get(REVIEW).json()["others"]
    shown = next((r["shown"] for r in rows if r["file_id"] == file), "")
    return api.post(f"/api/engine/other-{kind}/{file}", json={"replace": replace, "shown": shown})


def _say(api, answer, **more):
    """The answer to the one question about a show, as the page sends it."""
    [asked] = api.get(REVIEW).json()["shows"]
    body = {"answer": answer, "shown": asked["shown"], **more}
    return api.post(f"/api/engine/mixed-shows/{asked['file_id']}", json=body)


def _files(conn, *files, title="Harbour Lights", year=None):
    """A show with a file for each (season, number, state) of *files*."""
    series = store.add_series(conn, tmdb_id=1, title=title, now=NOW, year=year)
    return series, [
        store.add_episode_file(
            conn, [store.add_episode(conn, series, season, number)], f"{season}-{number}.mkv", NOW,
            other_show="Harbour Lights (2024)", other_show_state=how,
        )
        for season, number, how in files
    ]  # fmt: skip


def test_a_show_is_one_question_told_by_season_and_what_is_replaced_stays_a_row(api, conn):
    _files(
        conn, (1, 1, "lacks"), (1, 2, "lacks"), (1, 3, "unsure"), (1, 4, "replace"),
        (2, 1, "taken"), (0, 1, "outside"), year=2005,
    )  # fmt: skip
    got = api.get(REVIEW).json()
    [asked] = got["shows"]
    assert (asked["title"], asked["other"]) == ("Harbour Lights (2005)", "Harbour Lights (2024)")
    assert (asked["state"], asked["files"], asked["theirs"], asked["untold"]) == ("asks", 6, 4, 2)
    assert asked["reason"] == (
        "4 files here are Harbour Lights (2024), and mediaman can’t tell which show 2 are from."
    )
    assert [(s["name"], s["theirs_which"], s["untold_which"]) for s in asked["seasons"]] == [
        ("Season 1", "1–2 and 4", "3"),
        ("Season 2", "", "1"),
        ("Specials", "1", ""),
    ]
    assert [w["reason"] for s in asked["seasons"] for w in s["why"]] == ["unsure", "taken"]
    assert asked["move"] is None and asked["keep"] == {"files": 6}
    assert {k: v["files"] for k, v in asked["replace"].items() if k != "may_remove"} == {
        "theirs": 4, "untold": 2,
    }  # fmt: skip
    # Not even a file the other show has itself is replaced before a person says so.
    assert got["others"] == []
    [row] = _say(api, "replace", of="theirs").json()["others"][:1]
    assert "Looking for the right" in row["reason"] and not row["asks"]
    assert row["series_title"] == "Harbour Lights (2005)"


def test_a_question_says_how_many_files_it_is_about_and_none_of_another_question(api, conn):
    series, _ = _files(conn, (1, 1, "lacks"), (1, 2, "lacks"), (1, 3, "torn"), (1, 4, "beside"))
    conn.execute(
        "UPDATE engine_episode_files SET other_show = 'Harbour Lights (2015)'"
        " WHERE series_id = ? AND other_show_state = 'torn'",
        (series,),
    )
    conn.commit()
    asked = {q["other"]: q for q in api.get(REVIEW).json()["shows"]}
    third, main = asked["Harbour Lights (2015)"], asked["Harbour Lights (2024)"]
    assert third["reason"] == (
        "1 file here may be Harbour Lights (2015), and mediaman can’t tell for sure."
    )
    assert (third["files"], third["untold"], third["keep"]["files"]) == (1, 1, 1)
    assert (main["files"], main["theirs"], main["untold"]) == (3, 2, 1)
    assert [w["text"] for q in (third, main) for s in q["seasons"] for w in s["why"]] == [
        "The name has signs of Harbour Lights and of Harbour Lights (2015).",
        "Most of this season is Harbour Lights (2024), and nothing shows this is Harbour Lights.",
    ]


def test_a_part_of_a_show_is_replaced_and_the_rest_kept(api, conn):
    _, [sure, unsure] = _files(conn, (1, 1, "lacks"), (1, 2, "unsure"))
    # The answer is for the very files that were shown.
    stale = _say(api, "keep", shown="0123456789abcdef")
    assert (stale.status_code, stale.json()["error"]) == (409, "changed")
    # A question about a show is not answered a file at a time.
    old = api.post(f"/api/engine/other-shows/{sure}", json={"replace": True, "shown": ""})
    assert old.status_code == 404

    # No one press replaces what cannot be told with the rest.
    assert _say(api, "replace").status_code == 404
    got = _say(api, "replace", of="theirs").json()
    assert [r["file_id"] for r in got["others"]] == [sure]
    assert [s["file_id"] for s in got["shows"]] == [unsure]
    got = _say(api, "keep").json()
    assert (got["shows"], got["moves"]) == ([], [])
    assert [store.get_episode_file(conn, f)["other_show_state"] for f in (sure, unsure)] == [
        "asked",
        "kept",
    ]
    # What is being replaced can still be kept.
    assert _answer(api, sure, replace=False).status_code == 200
    assert api.get(REVIEW).json()["others"] == []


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
    _files(conn, (1, 1, how), year=year)
    [asked] = api.get(REVIEW).json()["shows"]
    assert asked["replace"]["may_remove"] is may


def test_each_card_of_a_show_with_two_others_of_its_name_adds_up_to_its_files(api, conn, tmp_path):
    series, files = _files(conn, *[(1, n, None) for n in range(1, 8)], year=2005)
    root = store.add_root_folder(conn, "tv", str(tmp_path), NOW)
    conn.execute(
        "UPDATE engine_series SET root_folder_id = ?, path = 'Harbour Lights' WHERE id = ?",
        (root, series),
    )
    others = {
        year: {
            "tmdb_id": year,
            "tvdb_id": None,
            "imdb_id": None,
            "title": "Harbour Lights",
            "year": year,
            "minutes": 45,
            "episodes": [[1, n, f"Tide {n}", None, 45] for n in range(1, last + 1)],
        }
        # The last file may be the one other show's by its number, and not the other's.
        for year, last in ((2015, 7), (2024, 6))
    }
    namesakes.learn(conn, series, list(others.values()), NOW)
    mark = "UPDATE engine_episode_files SET other_show = ?, other_show_state = ? WHERE id = ?"
    conn.executemany(
        mark,
        [
            ("Harbour Lights (2024)", "unsure", files[0]),
            ("Harbour Lights (2024)", "asked", files[1]),
            ("Harbour Lights (2015)", "torn", files[2]),
        ],
    )
    conn.execute(
        "UPDATE engine_episode_files SET release_title = 'Harbour.Lights.S01E04.1080p-GRP'"
        " WHERE id = ?",
        (files[3],),
    )
    conn.execute(
        "UPDATE engine_meta SET value = json_set(value, '$.read_through', 1)"
        " WHERE key LIKE 'namesakes:%'"
    )
    conn.commit()

    asked = {q["other"]: q for q in api.get(REVIEW).json()["shows"]}

    kinds = ("ours", "theirs", "untold", "kept", "replacing", "elsewhere")
    for card in asked.values():
        assert card["files"] == sum(card[k] for k in kinds) == len(files)
        assert sum(season["files"] for season in card["seasons"]) == len(files)
    main, third = asked["Harbour Lights (2024)"], asked["Harbour Lights (2015)"]
    # Nobody asks about the last file: it is this show's on both, and no other question's.
    assert main["ours"] == third["ours"] == 1
    assert (main["elsewhere"], third["elsewhere"]) == (1, 2)
    assert (main["replacing"], third["replacing"]) == (1, 0)


def test_a_show_that_is_in_the_library_is_not_said_to_be_outside_it(api, conn):
    _files(conn, (1, 1, "outside"), (1, 2, "outside"), year=2005)
    _say(api, "replace", of="theirs")
    [row] = api.get(REVIEW).json()["others"]
    assert "which isn’t in the library" in row["reason"]
    newer = store.add_series(conn, tmdb_id=2, title="Harbour Lights", now=NOW, year=2024)
    store.add_episode(conn, newer, 1, 1)
    namesakes.link(conn)
    conn.commit()

    [row] = api.get(REVIEW).json()["others"]

    assert "library" not in row["reason"]
    assert "seem to be Harbour Lights (2024), not Harbour Lights (2005)." in row["reason"]


@pytest.fixture
def two_shows(conn, tmp_path):
    """Three files of the newer of two shows lie under the older."""
    root = store.add_root_folder(conn, "tv", str(tmp_path), NOW)
    held = {}
    for tmdb, year, minutes in ((1, 2005, 23), (2, 2024, 55)):
        series = store.add_series(
            conn, tmdb_id=tmdb, title="Harbour Lights", now=NOW, year=year, runtime_minutes=minutes,
            root_folder_id=root, path=f"Harbour Lights ({year})",
        )  # fmt: skip
        held[year] = [store.add_episode(conn, series, 1, n, title=f"{year}-{n}") for n in (1, 2, 3)]
    folder = tmp_path / "Harbour Lights (2005)"
    folder.mkdir()
    for n, episode in enumerate(held[2005], 1):
        (folder / f"{n}.mkv").write_bytes(b"v" * 5500)
        store.add_episode_file(conn, [episode], f"{n}.mkv", NOW, size_bytes=5500)
    conn.commit()
    namesakes.look_over(conn, read=lambda _path: 3300.0)
    return folder


def test_a_file_a_move_would_refuse_is_said_to_stay_in_plain_words(api, conn, two_shows):
    # Its release says by now that it is the older show's after all.
    conn.execute(
        "UPDATE engine_episode_files SET release_title = 'Harbour.Lights.2005.S01E03.1080p-GRP'"
        " WHERE relative_path = '3.mkv'"
    )
    conn.commit()

    [asked] = api.get(REVIEW).json()["shows"]

    assert asked["move"]["files"] == 2
    assert asked["move"]["stays"] == [
        {
            "reason": "cleared",
            "files": 1,
            "text": "mediaman couldn’t tell for sure that it is Harbour Lights (2024).",
        }
    ]


def test_a_question_says_what_a_title_is_a_sign_of_and_where_a_file_goes_under_another_number(
    api, conn, two_shows
):
    def titles(older, newer):
        for show, called in ((1, older), (2, newer)):
            conn.executemany(
                "UPDATE engine_episodes SET title = ? WHERE episode_number = ? AND series_id ="
                " (SELECT id FROM engine_series WHERE tmdb_id = ?)",
                [(title, n, show) for n, title in enumerate(called, 1)],
            )

    titles(["Episode 1", "Episode 2", "Lost Oar"], ["Salt Lantern", "Copper Tide", "Grey Anchor"])
    for n, name in enumerate(
        ("S01E01.Salt.Lantern", "S01E02.Copper.Tide", "S01E02.Grey.Anchor"), 1
    ):
        conn.execute(
            "UPDATE engine_episode_files SET release_title = ? WHERE relative_path = ?",
            (f"Harbour.Lights.{name}.1080p.WEB-GRP", f"{n}.mkv"),
        )
    conn.commit()
    namesakes.look_over(conn, read=lambda _path: 3300.0)
    [asked] = api.get(REVIEW).json()["shows"]
    assert asked["reason"] == (
        "3 files here seem to be Harbour Lights (2024): 2 names carry titles of its episodes."
    )
    assert asked["seasons"][0]["goes_in_as"] == []

    titles(["Lost Oar"], ["Salt Lantern"])
    # Posted anew: its number and title are of the season the other show has it in.
    conn.execute(
        "UPDATE engine_episode_files SET release_title ="
        " 'Harbour.Lights.S02E01.Salt.Lantern.WEB-GRP' WHERE relative_path = '1.mkv'"
    )
    conn.execute(
        "UPDATE engine_episode_files SET release_title = 'Harbour.Lights.S01E03.Copper.Tide.WEB-GRP'"
        " WHERE relative_path = '3.mkv'"
    )
    conn.execute(
        "UPDATE engine_episode_files SET release_title = 'Harbour.Lights.S01E02.WEB-GRP'"
        " WHERE relative_path = '2.mkv'"
    )
    conn.execute("UPDATE engine_episodes SET season_number = 2 WHERE title = 'Salt Lantern'")
    conn.commit()
    [asked] = api.get(REVIEW).json()["shows"]
    assert asked["reason"] == "3 files here are Harbour Lights (2024)."
    [season] = asked["seasons"]
    assert season["goes_in_as"] == [{"which": "1", "as": "episode 1 of Season 2"}]


@pytest.mark.parametrize("known", [(), (1,), (1, 2, 3)])
def test_a_file_being_replaced_for_a_title_it_carries_is_not_said_to_be_the_other_shows(
    api, conn, two_shows, known
):
    """The guide here has titles of its own for those that are *known*."""
    names = ["Salt Lantern", "Copper Tide", "Grey Anchor"]
    for n, name in enumerate(names, 1):
        here = f"Lost Oar {n}00" if n in known else f"Episode {n}"
        for tmdb, title in ((1, here), (2, name)):
            conn.execute(
                "UPDATE engine_episodes SET title = ? WHERE episode_number = ? AND series_id ="
                " (SELECT id FROM engine_series WHERE tmdb_id = ?)",
                (title, n, tmdb),
            )
        conn.execute(
            "UPDATE engine_episode_files SET release_title = ? WHERE relative_path = ?",
            (f"Harbour.Lights.S01E0{n}.{name.replace(' ', '.')}.1080p.WEB-GRP", f"{n}.mkv"),
        )
    conn.commit()
    namesakes.look_over(conn, read=lambda _path: 3300.0)
    [row] = _say(api, "replace", of="theirs").json()["others"]
    told = {
        0: "These 3 episodes seem to be Harbour Lights (2024): their names carry titles of its episodes.",
        1: "These 3 episodes seem to be Harbour Lights (2024): 2 names carry titles of its episodes.",
        3: "3 episodes are Harbour Lights (2024), not Harbour Lights (2005).",
    }
    assert row["reason"].startswith(told[len(known)])

    # One alone.
    conn.execute("UPDATE engine_episode_files SET other_show_state = NULL WHERE id > 1")
    conn.commit()
    [row] = api.get(REVIEW).json()["others"]
    said = "seems to be Harbour Lights (2024): its name carries the title of one of its episodes."
    fact = "is Harbour Lights (2024), not Harbour Lights (2005)."
    assert row["reason"].startswith(f"This {fact if known else said}")


def _moving(api):
    [move] = api.get(REVIEW).json()["moves"]
    return move


def test_the_files_of_the_other_show_are_moved_there_and_the_missing_ones_fetched_only_when_asked(
    api, conn, two_shows, monkeypatch
):
    engine = MagicMock()
    monkeypatch.setattr(current, "engine", lambda: engine)
    [asked] = api.get(REVIEW).json()["shows"]
    assert asked["move"] == {
        "files": 3, "bytes": 16500, "adds_show": False, "copies": 0, "stays": [],
    }  # fmt: skip
    assert asked["replace"]["theirs"] == {"files": 3, "downloads": 3, "bytes": 6900}
    got = _say(api, "move").json()
    assert got["shows"] == []
    body = {"answer": "move", "shown": asked["shown"]}
    again = api.post(f"/api/engine/mixed-shows/{asked['file_id']}", json=body)
    assert (again.status_code, len(again.json()["moves"])) == (200, 1)
    move = _moving(api)
    assert (move["state"], move["to_go"], move["presses"]) == ("moving", 3, ["stop"])
    assert (move["stuck"], move["bare"], move["waiting"]) == ([], [], None)
    closed = api.post(f"/api/engine/show-moves/{move['id']}", json={"press": "close"})
    assert (closed.status_code, closed.json()["error"]) == (409, "not_now")

    nobody = PlayingNow(frozenset(), frozenset(), readable=True)
    now = [datetime(2026, 1, 1, 12, tzinfo=UTC)]
    mover = Mover(
        lambda: conn, add_show=MagicMock(), playing=lambda _c: nobody, request_scan=MagicMock(),
        clock=lambda: now[0].isoformat(),
    )  # fmt: skip
    now[0] += timedelta(minutes=6)
    mover.run()
    move = _moving(api)
    assert (move["state"], move["moved"], move["left_files"]) == ("moved", 3, [])
    assert move["lacks"] == {
        "episodes": 3, "which": "Season 1: 1–3", "not_wanted": 3, "bytes": 6900,
    }  # fmt: skip
    assert move["presses"] == ["move_back", "get_missing", "close"]
    engine.set_episodes_wanted.assert_not_called()

    url = f"/api/engine/show-moves/{move['id']}"
    assert api.post(url, json={"press": "get_missing"}).status_code == 200
    [key, episodes, wanted] = engine.set_episodes_wanted.call_args.args
    assert (key.tmdb_id, len(episodes), wanted) == (1, 3, True)
    assert api.post(url, json={"press": "stop"}).json()["error"] == "not_now"
    assert api.post(url, json={"press": "close"}).json()["moves"] == []
    assert api.post(url, json={"press": "move_back"}).status_code == 404


def test_only_what_was_shown_is_moved(api, conn, two_shows, monkeypatch):
    monkeypatch.setattr(current, "engine", MagicMock)
    theirs = store.list_episodes(conn, 2)[0]["id"]
    in_the_way = store.add_episode_file(conn, [theirs], "own.mkv", NOW)
    [asked] = api.get(REVIEW).json()["shows"]
    assert (asked["move"]["files"], asked["move"]["stays"][0]["reason"]) == (2, "has_file")
    conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE file_id = ?", (in_the_way,))
    conn.commit()
    body = {"answer": "move", "shown": asked["shown"]}
    stale = api.post(f"/api/engine/mixed-shows/{asked['file_id']}", json=body)
    assert (stale.status_code, stale.json()["error"]) == (409, "changed")
    assert api.get(REVIEW).json()["moves"] == []
    # Where a file would go changes nothing for one that stays.
    assert (
        api.post(
            f"/api/engine/mixed-shows/{asked['file_id']}", json={**body, "answer": "keep"}
        ).json()["shows"]
        == []
    )


def test_where_the_other_show_has_a_file_of_each_the_question_says_so(api, conn, two_shows):
    for n, episode in enumerate(store.list_episodes(conn, 2)):
        store.add_episode_file(conn, [episode["id"]], f"own {n}.mkv", NOW)
    [asked] = api.get(REVIEW).json()["shows"]
    assert asked["move"]["files"] == 0
    assert asked["move"]["stays"] == [
        {
            "reason": "has_file", "files": 3,
            "text": "Harbour Lights (2024) has a file of this episode already.",
        }
    ]  # fmt: skip


def _live(monkeypatch):
    """The real engine over the test's database, with no indexer and no download client."""
    pressed = []
    parts = RuntimeParts(
        mode="on", connect=lambda: engine_media.get_db(), runner=SimpleNamespace(press=pressed.append),
        grabber=None, watcher=None, workers=None, client_for=lambda: None, mapper=PathMapper([]),
        slots={},
    )  # fmt: skip
    monkeypatch.setattr(current, "engine", lambda: LiveEngine(parts))
    return pressed


def test_files_that_are_stuck_and_what_was_left_beside_one_are_said_and_the_missing_wanted(
    api, conn, two_shows, monkeypatch
):
    pressed = _live(monkeypatch)
    for n in (1, 2):
        (two_shows / f"{n}.en.srt").write_text("words")
    assert _say(api, "move").status_code == 200
    nobody = PlayingNow(frozenset(), frozenset(), readable=True)
    now = [datetime(2026, 1, 1, 12, tzinfo=UTC)]

    def no_subtitles(src, dest, **kw):
        if src.endswith(".srt"):
            return Failed(Failure.PERMISSION_DENIED, "no")
        return transfer(src, dest, **kw)

    mover = Mover(
        lambda: conn, add_show=MagicMock(), playing=lambda _c: nobody, request_scan=MagicMock(),
        clock=lambda: now[0].isoformat(), move=no_subtitles,
    )  # fmt: skip
    now[0] += timedelta(minutes=6)
    mover.run()
    move = _moving(api)
    # Their videos are over there, so they count as moved; only what lies beside them waits.
    assert (move["state"], move["moved"], move["to_go"]) == ("moving", 3, 0)
    assert [s["which"] for s in move["stuck"]] == ["Season 1: 1", "Season 1: 2"]
    assert {s["reason"] for s in move["stuck"]} == {"trailing"}
    assert move["waiting"] == {k: move["stuck"][0][k] for k in ("reason", "text")}

    for _ in range(5):
        now[0] += timedelta(hours=2)
        mover.run()
    move = _moving(api)
    assert (move["state"], move["stuck"]) == ("moved", [])
    assert move["bare"] == ["Season 1: 1", "Season 1: 2"]
    assert (pressed, move["lacks"]["not_wanted"]) == ([], 3)

    url = f"/api/engine/show-moves/{move['id']}"
    [move] = api.post(url, json={"press": "get_missing"}).json()["moves"]
    assert (move["lacks"]["episodes"], move["lacks"]["not_wanted"]) == (3, 0)
    assert "get_missing" not in move["presses"]
    assert [(u.kind, u.title_id, u.season) for u in pressed] == [("tv", 1, 1)]


def test_nothing_is_moved_while_downloads_are_not_running_or_the_show_is_being_read(
    api, conn, two_shows
):
    [asked] = api.get(REVIEW).json()["shows"]
    assert _say(api, "move").status_code == 503
    assert api.get(REVIEW).json()["shows"] == [asked]

    conn.execute(
        "UPDATE engine_meta SET value = json_remove(value, '$.read_through')"
        " WHERE key LIKE 'namesakes:%'"
    )
    conn.commit()
    [reading] = api.get(REVIEW).json()["shows"]
    assert (reading["state"], reading["reading"]) == ("reading", {"read": 3, "of": 3})
    assert _say(api, "keep").json()["error"] == "reading"


def test_a_viewer_is_neither_asked_nor_heard(app_factory, viewer_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    _files(conn, (1, 1, "lacks"))
    client = viewer_client(app_factory(router, conn=conn), conn)
    answer, press = {"answer": "keep", "shown": "x"}, {"press": "stop"}
    assert client.get(REVIEW).status_code == 403
    assert client.post("/api/engine/mixed-shows/1", json=answer).status_code == 403
    assert client.post("/api/engine/show-moves/1", json=press).status_code == 403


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


def _dubs(conn, *languages, wanted=True):
    """A show in English with a file marked for each of *languages*, and one that is not."""
    profile = _profile(conn)
    series = store.add_series(
        conn, tmdb_id=1, title="Harbour Lights", now=NOW, year=2005, original_language="en",
        profile_id=profile,
    )  # fmt: skip
    files = []
    for n, code in enumerate(languages, 1):
        episode = store.add_episode(conn, series, 1, n)
        files.append(
            store.add_episode_file(
                conn,
                [episode],
                f"1-{n}.mkv",
                NOW,
                languages=f'["{code}"]',
                size_bytes=n * 10**9,
                other_show_state="dubbed" if code != "en" else None,
                release_title=f"{n} {code}",
            )
        )
    if not wanted:
        conn.execute("UPDATE engine_episodes SET monitored = 0")
        conn.commit()
    return files


def test_files_in_languages_nobody_asked_for_are_one_row_that_says_which(api, conn):
    files = _dubs(conn, "da", "de", "en", "da")
    got = api.get(REVIEW).json()
    [row] = got["others"]
    assert got["shows"] == []
    assert (row["asks"], row["which"], row["episodes"]) == (True, "Season 1: 1–2 and 4", 3)
    assert row["reason"] == (
        "These 3 files are in Danish or German, going by their release names. The show’s own"
        " language is English. Replace them, or keep them?"
    )
    assert row["dubbed"] == {"files": 3, "downloads": 3, "bytes": 7 * 10**9}
    assert api.get("/api/engine/quality-files").json()["doubts"]["files_to_check"] == 1

    # A yes for what was shown is of nothing that has changed since.
    conn.execute("UPDATE engine_episode_files SET other_show_state = NULL WHERE id = ?", files[:1])
    conn.commit()
    url = f"/api/engine/other-shows/{files[1]}"
    old = {"replace": True, "shown": row["shown"]}
    assert api.post(url, json=old).json()["error"] == "changed"
    [row] = api.get(REVIEW).json()["others"]
    said = api.post(url, json={"replace": True, "shown": row["shown"]}).json()
    assert said["looked_for"]
    [row] = said["others"]
    assert not row["asks"] and "Looking for the right ones" in row["reason"]
    assert "Danish or German" in row["reason"]


def test_files_kept_in_their_language_are_gone_from_the_page(api, conn):
    files = _dubs(conn, "da", "da")
    assert _answer(api, files[0], replace=False).json()["others"] == []
    assert api.get(REVIEW).json()["others"] == []


def test_a_question_says_how_many_of_the_files_no_replace_is_of(api, conn):
    files = _dubs(conn, "da", "da", "de")
    conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE file_id = ?", files[:1])
    conn.commit()
    [row] = api.get(REVIEW).json()["others"]
    assert row["dubbed"] == {"files": 3, "downloads": 2, "bytes": 5 * 10**9}
    assert "1 of them isn’t wanted, and can only be kept." in row["reason"]
    # The one nobody wants is asked about still.
    said = _answer(api, files[0], replace=True).json()
    assert [(r["asks"], r["episodes"]) for r in said["others"]] == [(True, 1), (False, 2)]
    assert said["looked_for"] and "Looking for the right ones" in said["reason"]


def test_dubs_of_episodes_nobody_wants_can_only_be_kept(api, conn):
    files = _dubs(conn, "da", wanted=False)
    [row] = api.get(REVIEW).json()["others"]
    assert row["dubbed"]["downloads"] == 0 and "no other copy is looked for" in row["reason"]
    assert _answer(api, files[0], replace=True).status_code == 404
